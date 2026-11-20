// Couchdogs' encoders (M6a Task 7). See encoder.hpp for what they are.
//
// Ours, not copied: Wolf built GStreamer pipelines (vapostproc + vah264enc /
// vah265enc, opusenc) from its config; ADR 0015 replaces them with libavcodec,
// and the options here are the ones those pipeline strings set.

#include <encoder.hpp>

#include <algorithm>
#include <array>
#include <charconv>
#include <climits>
#include <cstring>
#include <format>
#include <memory>
#include <optional>
#include <span>
#include <stdexcept>
#include <string_view>
#include <utility>

#include <helpers/logger.hpp>

// FFmpeg's public headers are C: they carry no extern "C" guards, so a C++
// translation unit has to wrap them or every symbol comes out mangled.
extern "C" {
#include <libavcodec/avcodec.h>
#include <libavcodec/bsf.h>
#include <libavfilter/avfilter.h>
#include <libavfilter/buffersink.h>
#include <libavfilter/buffersrc.h>
#include <libavutil/error.h>
#include <libavutil/hwcontext.h>
#include <libavutil/opt.h>
#include <libavutil/pixdesc.h>
#include <libavutil/pixfmt.h>
}

namespace couchdogs {
namespace {

/// libav's error numbers as text. av_err2str is a C-only macro (a compound
/// literal), so the buffer is spelled out here.
std::string av_error(int error) {
  std::array<char, AV_ERROR_MAX_STRING_SIZE> buffer{};
  av_strerror(error, buffer.data(), buffer.size());
  return buffer.data();
}

/// The Opus bitrate for a channel count: Wolf's AUDIO_CONFIGURATIONS
/// (src/moonlight-server/state/data-structures.hpp:209-256 at dfbcda0). Wolf has
/// no high-quality table, so these are what "AudioQuality" means here.
int64_t opus_bitrate(int channels) {
  switch (channels) {
  case 2:
    return 96000;
  case 6:
    return 256000;
  case 8:
    return 450000;
  default:
    throw std::invalid_argument(std::format("opus: {} channels is not 2, 6 or 8", channels));
  }
}

/// The colour description for one of Moonlight's colourspaces. Wolf passed
/// `colorimetry=bt601|bt709|bt2020` to its GStreamer caps (its
/// streaming/streaming.cpp:76-92 at dfbcda0, from the client's SDP colorspace
/// field); GStreamer's bt601 is SMPTE 170M, and each standard carries its own
/// primaries and transfer, which libavcodec wants named separately. The names are
/// also what av_color_space_from_name and friends accept, so scale_vaapi takes
/// them unchanged (it parses them by name, vf_scale_vaapi.c).
struct ColourDescription {
  std::string_view colorspace;
  std::string_view primaries;
  std::string_view trc;
};

ColourDescription colour_description(int colorspace) {
  switch (colorspace) {
  case 0: // BT.601
    return {"smpte170m", "smpte170m", "smpte170m"};
  case 1: // BT.709
    return {"bt709", "bt709", "bt709"};
  case 2: // BT.2020, non-constant luminance; 8-bit SDR, so the 10-bit transfer
    return {"bt2020nc", "bt2020", "bt2020-10"};
  default:
    throw std::invalid_argument(std::format("encoder: colorspace {} is not 0, 1 or 2", colorspace));
  }
}

/// The matrix name vf_scale takes for a colourspace. Not the names the encoder
/// context takes (colour_description): vf_scale has bt601, bt709 and bt2020, and
/// no bt2020nc or smpte170m.
std::string_view scale_matrix(int colorspace) {
  switch (colorspace) {
  case 0:
    return "bt601";
  case 1:
    return "bt709";
  case 2:
    return "bt2020";
  default:
    throw std::invalid_argument(std::format("encoder: colorspace {} is not 0, 1 or 2", colorspace));
  }
}

/// The filter graph's device, for the filters that need one (hwupload). This is
/// what ffmpeg's own filter setup does for every filter carrying
/// AVFILTER_FLAG_HWDEVICE.
void attach_device(AVFilterGraph *graph, AVBufferRef *device) {
  for (unsigned int index = 0; index < graph->nb_filters; ++index) {
    AVFilterContext *filter = graph->filters[index];
    if ((filter->filter->flags & AVFILTER_FLAG_HWDEVICE) == 0) {
      continue;
    }
    av_buffer_unref(&filter->hw_device_ctx);
    filter->hw_device_ctx = av_buffer_ref(device);
  }
}

/// `access_unit` without its filler data NAL units (HEVC type 38). Mesa 25.0's
/// HEVC encoder writes one in every frame with no rbsp_trailing_bits (as little
/// as `4c 01`), which libavcodec's bitstream reader rejects, so hevc_metadata
/// fails the whole unit. Filler only pads for a constant-rate decoder buffer;
/// a VBR stream (ADR 0017) and Moonlight have no use for it.
std::vector<uint8_t> without_filler(std::span<const uint8_t> access_unit) {
  // Where each NAL unit's start code begins, widened by a zero that leads
  // "00 00 01" so a 4-byte start code goes with its unit.
  std::vector<std::size_t> starts;
  for (std::size_t i = 0; i + 2 < access_unit.size(); ++i) {
    if (access_unit[i] == 0 && access_unit[i + 1] == 0 && access_unit[i + 2] == 1) {
      starts.push_back(i > 0 && access_unit[i - 1] == 0 ? i - 1 : i);
      i += 2;
    }
  }
  std::vector<uint8_t> kept;
  kept.reserve(access_unit.size());
  const std::size_t first = starts.empty() ? access_unit.size() : starts.front();
  kept.insert(kept.end(), access_unit.begin(), access_unit.begin() + static_cast<std::ptrdiff_t>(first));
  for (std::size_t k = 0; k < starts.size(); ++k) {
    const std::size_t begin = starts[k];
    const std::size_t end = k + 1 < starts.size() ? starts[k + 1] : access_unit.size();
    const std::size_t header = begin + (access_unit[begin + 2] == 1 ? 3 : 4);
    if (header < end && ((access_unit[header] >> 1) & 0x3F) == 38) {
      continue;
    }
    kept.insert(kept.end(), access_unit.begin() + static_cast<std::ptrdiff_t>(begin),
                access_unit.begin() + static_cast<std::ptrdiff_t>(end));
  }
  return kept;
}

/// The free callback of the AVBufferRef that wraps a captured frame's pixels: it
/// releases the shared pointer that keeps the capture's copy alive. Keeping a ref
/// instead of copying the pixels means the encoder pays no second full-frame
/// copy per frame on the CPU.
void release_shared(void *opaque, uint8_t * /*data*/) {
  delete static_cast<std::shared_ptr<std::vector<uint8_t>> *>(opaque);
}

/// The slice count `settings` asks for, or 0 when it does not say (libavcodec's
/// "let the encoder choose").
int slices_of(const VideoSettings &settings) {
  for (const auto &option : settings.options) {
    if (option.key != "slices") {
      continue;
    }
    int slices = 0;
    const auto [end, error] =
        std::from_chars(option.value.data(), option.value.data() + option.value.size(), slices);
    if (error != std::errc{} || end != option.value.data() + option.value.size()) {
      return 0;
    }
    return slices;
  }
  return 0;
}

} // namespace

GpuBackend gpu_backend_from(std::string_view gpu_vendor) {
  const auto first = gpu_vendor.find_first_not_of(" \t\r\n");
  const auto last = gpu_vendor.find_last_not_of(" \t\r\n");
  std::string vendor(first == std::string_view::npos ? std::string_view{}
                                                      : gpu_vendor.substr(first, last - first + 1));
  std::transform(vendor.begin(), vendor.end(), vendor.begin(),
                 [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
  if (vendor == "nvidia") {
    return GpuBackend::Nvenc;
  }
  // `other` is what setup writes for a vendor it does not know: no warning.
  if (!vendor.empty() && vendor != "amd" && vendor != "intel" && vendor != "other") {
    logs::log(logs::warning, "encoder: GPU_VENDOR={} is not nvidia, amd or intel; using VAAPI", vendor);
  }
  return GpuBackend::Vaapi;
}

VideoSettings video_settings(const StreamConfig &config, const Frame &frame, GpuBackend backend) {
  if (config.width <= 0 || config.height <= 0 || config.fps <= 0 || config.bitrate_kbps <= 0) {
    throw std::invalid_argument("encoder: the stream needs a size, an fps and a bitrate");
  }
  if (frame.width <= 0 || frame.height <= 0) {
    throw std::invalid_argument("encoder: the captured frame has no size");
  }

  VideoSettings settings;
  const bool nvenc = backend == GpuBackend::Nvenc;
  const std::string_view suffix = nvenc ? "nvenc" : "vaapi";
  settings.encoder = std::format("{}_{}", config.codec == Codec::HEVC ? "hevc" : "h264", suffix);
  settings.encoder_pixel_format = nvenc ? "nv12" : "vaapi";

  // The capture hands over BGRx or BGRA in system memory (capture.hpp); the
  // buffer source names the same layout, and hwupload plus scale_vaapi turn it
  // into the NV12 surface the encoder takes, at the size the client negotiated.
  if (frame.drm_format == kDrmFormatXrgb8888) {
    settings.pixel_format = "bgr0";
  } else if (frame.drm_format == kDrmFormatArgb8888) {
    settings.pixel_format = "bgra";
  } else {
    throw std::invalid_argument(
        std::format("encoder: capture format {:#x} is neither BGRx nor BGRA", frame.drm_format));
  }
  settings.buffer_args = std::format("video_size={}x{}:pix_fmt={}:time_base=1/{}:pixel_aspect=1/1", frame.width,
                                     frame.height, settings.pixel_format, config.fps);
  // The RGB to YUV conversion happens in the GPU's video processor, so it has to
  // be told which matrix and range to use: scale_vaapi only overrides the output
  // frame's colour properties when these are set, and its conversion follows
  // them (vf_scale_vaapi.c). Without them the VPP uses the driver's default and
  // the pixels disagree with the VUI the encoder signals below: a BT.709 client
  // would decode BT.601 pixels, and a full-range client limited-range ones. This
  // is what Wolf's `colorimetry=` caps after vapostproc did.
  const auto colour = colour_description(config.colorspace);
  if (nvenc) {
    // NVENC takes NV12 from system memory: libswscale scales and converts on the
    // CPU with the client's matrix and range, because Debian's FFmpeg has no CUDA
    // scaler and this path is the same in every build (ADR 0023).
    settings.filter = std::format("scale=w={}:h={}:out_color_matrix={}:out_range={},format=nv12", config.width,
                                  config.height, scale_matrix(config.colorspace),
                                  config.full_range ? "full" : "limited");
  } else {
    settings.filter = std::format(
      "hwupload,scale_vaapi=w={}:h={}:format=nv12:out_color_matrix={}:out_range={}:out_color_primaries={}:"
      "out_color_transfer={}",
      config.width, config.height, colour.colorspace, config.full_range ? "full" : "limited",
      colour.primaries, colour.trc);
  }

  const int64_t bit_rate = static_cast<int64_t>(config.bitrate_kbps) * 1000;
  // One frame of VBV is the smallest buffer that still lets the encoder hold the
  // bitrate: a large one would build a queue of frames, which is latency.
  const int64_t vbv = std::max<int64_t>(1, bit_rate / config.fps);
  const int slices = std::max(1, config.slices);

  settings.options = {
      // No B-frames (the client would wait a frame for every picture), and a GOP
      // as long as the encoders like: 32767 frames is over nine minutes at 60
      // fps, and only a requested IDR starts a new one, as ADR 0015 says.
      //
      // INT16_MAX rather than INT_MAX: libavcodec hands gop_size to the driver as
      // intra_period and intra_idr_period, and Mesa does arithmetic on those that
      // overflows a huge value. Sunshine, the VAAPI-to-Moonlight server that has
      // shipped longest, caps its VAAPI encoders this way for the same reason
      // (src/video.cpp: the LIMITED_GOP_SIZE flag, "Some encoders don't like it
      // when you have an infinite GOP_SIZE. e.g. VAAPI", which sets gop_size to
      // std::numeric_limits<std::int16_t>::max()).
      {"bf", "0"},
      {"g", std::to_string(INT16_MAX)},
      // The negotiated bitrate as both target and peak, since the packetizer's
      // FEC and the client's buffer are sized from it.
      {"b", std::to_string(bit_rate)},
      {"maxrate", std::to_string(bit_rate)},
      {"bufsize", std::to_string(vbv)},
      {"slices", std::to_string(slices)},
      // The colour description the client decodes with; full range is JPEG,
      // limited is MPEG (Wolf's jpeg/mpeg2, streaming.cpp:79).
      {"color_range", config.full_range ? "pc" : "tv"},
      {"colorspace", std::string(colour.colorspace)},
      {"color_primaries", std::string(colour.primaries)},
      {"color_trc", std::string(colour.trc)},
  };
  if (nvenc) {
    // NVENC's own options: the fastest preset with the ultra low latency tune
    // (no lookahead, no B-frames), VBR as on VAAPI (ADR 0017), no output delay,
    // and forced-idr so a requested I picture becomes an IDR with parameter sets
    // in band, which is what Moonlight's IDR request needs. None of the VAAPI
    // options below exist on this encoder: av_opt_set would refuse them.
    settings.options.insert(settings.options.end(), {
                                                        {"preset", "p1"},
                                                        {"tune", "ull"},
                                                        {"rc", "vbr"},
                                                        {"zerolatency", "1"},
                                                        {"delay", "0"},
                                                        {"forced-idr", "1"},
                                                    });
    return settings;
  }
  settings.options.insert(settings.options.end(), {
      // The VAAPI encoder's own options: VBR rate control (ADR 0017: under CBR
      // a still screen after a busy scene stayed at the busy scene's quality,
      // 40 dB instead of 54, padded out with filler; VBR refines it and sends a
      // fifth of the bytes, with the same one-frame VBV), one frame in flight
      // (async_depth 2 would delay output by a frame), and an IDR interval that
      // never comes round: the GOP end at 32767 frames becomes a plain I frame,
      // never an IDR. INT_MAX - 1 because libavcodec stores it as
      // idr_interval + 1 in an int.
      {"rc_mode", "VBR"},
      {"async_depth", "1"},
      {"idr_interval", std::to_string(INT_MAX - 1)},
  });
  return settings;
}

std::optional<VideoSettings> retry_without_slices(const VideoSettings &settings) {
  // A client may ask for several slices as a decoder hint (Moonlight asks for more
  // on software decoders). The driver may refuse the count: vaapi_encode.c fails
  // the open when it supports no multi-slice mode or fewer slices than asked.
  // One slice is always allowed, and a picture with one slice is far better for
  // that client than no picture at all, so that is what an open retries with.
  if (slices_of(settings) <= 1) {
    return std::nullopt;
  }
  VideoSettings retry = settings;
  for (auto &option : retry.options) {
    if (option.key == "slices") {
      option.value = "1";
    }
  }
  return retry;
}

void apply(const VideoSettings &settings, AVCodecContext *context) {
  for (const auto &option : settings.options) {
    // AV_OPT_SEARCH_CHILDREN reaches the encoder's private options (rc_mode,
    // async_depth, idr_interval) as well as libavcodec's own (b, bf, g,
    // colorspace).
    const int error = av_opt_set(context, option.key.c_str(), option.value.c_str(), AV_OPT_SEARCH_CHILDREN);
    if (error < 0) {
      throw std::runtime_error(
          std::format("encoder: {}={} was refused: {}", option.key, option.value, av_error(error)));
    }
  }
  // VAAPI frames arrive from the filter graph already on the GPU; NVENC takes
  // NV12 from system memory.
  context->pix_fmt = settings.encoder_pixel_format == "nv12" ? AV_PIX_FMT_NV12 : AV_PIX_FMT_VAAPI;
}

// --- VideoEncoder ------------------------------------------------------------

struct VideoEncoder::Impl {
  StreamConfig config;
  std::string render_node;
  GpuBackend backend = GpuBackend::Vaapi;
  /// The VAAPI device (none for NVENC) both the filter graph and the encoder use.
  AVBufferRef *device = nullptr;
  AVFilterGraph *graph = nullptr;
  /// The graph's ends: the buffer source frames are pushed into, and the sink
  /// the converted VAAPI frames are pulled from.
  AVFilterContext *source = nullptr;
  AVFilterContext *sink = nullptr;
  AVCodecContext *encoder = nullptr;
  /// The geometry the graph and encoder were built for, so a changed screen
  /// rebuilds them. A width of 0 means nothing is built yet.
  Frame built_for;
  /// The buffer source's pixel format for that geometry ("bgr0" or "bgra").
  std::string pixel_format;
  /// Frame timestamps: libavcodec wants them to move forward, and nothing above
  /// uses them, so a counter is enough.
  int64_t pts = 0;
  /// The crop an HEVC stream needs because the driver wrote none (see HevcCrop),
  /// decided from the first access unit after each open.
  std::unique_ptr<HevcCrop> crop;
  bool crop_checked = false;

  ~Impl() {
    avcodec_free_context(&encoder);
    avfilter_graph_free(&graph);
    av_buffer_unref(&device);
  }

  void close() {
    avcodec_free_context(&encoder);
    avfilter_graph_free(&graph);
    source = nullptr;
    sink = nullptr;
    built_for = Frame{};
    crop.reset();
    crop_checked = false;
  }

  /// Looks at the first access unit's SPS once per open: if the stream would show
  /// a bigger picture than the client asked for, every later unit gets the crop.
  void check_crop(std::span<const uint8_t> access_unit) {
    if (config.codec != Codec::HEVC) {
      crop_checked = true;
      return;
    }
    const auto size = hevc_size(access_unit);
    if (!size) {
      return; // no SPS in this one: look again at the next
    }
    crop_checked = true;
    if (size->width == config.width && size->height == config.height) {
      return;
    }
    const int right = size->coded_width - config.width;
    const int bottom = size->coded_height - config.height;
    if (right < 0 || bottom < 0 || right % 2 != 0 || bottom % 2 != 0) {
      logs::log(logs::warning, "encoder: HEVC shows {}x{} (coded {}x{}), not {}x{}, and cannot be cropped to it",
                size->width, size->height, size->coded_width, size->coded_height, config.width, config.height);
      return;
    }
    crop = std::make_unique<HevcCrop>(right, bottom);
    logs::log(logs::info, "encoder: the driver's HEVC says {}x{} with no crop; cropping to {}x{}",
              size->coded_width, size->coded_height, config.width, config.height);
  }

  /// Opens the filter graph and the encoder for `frame`'s geometry, closing
  /// whatever was open. Throws std::runtime_error naming the libav error.
  void open(const Frame &frame) {
    close();
    const auto settings = video_settings(config, frame, backend);
    const bool nvenc = backend == GpuBackend::Nvenc;

    const AVFilter *buffer = avfilter_get_by_name("buffer");
    const AVFilter *buffersink = avfilter_get_by_name("buffersink");
    if (buffer == nullptr || buffersink == nullptr) {
      throw std::runtime_error("encoder: this libavfilter has no buffer/buffersink");
    }

    graph = avfilter_graph_alloc();
    if (graph == nullptr) {
      throw std::runtime_error("encoder: no filter graph");
    }
    int error = avfilter_graph_create_filter(&source, buffer, "couchdogs_frame", settings.buffer_args.c_str(),
                                             nullptr, graph);
    if (error < 0) {
      throw std::runtime_error(std::format("encoder: buffer source refused {}: {}", settings.buffer_args,
                                           av_error(error)));
    }
    error = avfilter_graph_create_filter(&sink, buffersink, "couchdogs_nv12", nullptr, nullptr, graph);
    if (error < 0) {
      throw std::runtime_error(std::format("encoder: buffersink failed: {}", av_error(error)));
    }

    // The middle of the chain is parsed from the setting, so the string the
    // tests check is the one that runs (hwupload,scale_vaapi=...).
    AVFilterInOut *inputs = nullptr;
    AVFilterInOut *outputs = nullptr;
    error = avfilter_graph_parse_ptr(graph, settings.filter.c_str(), &inputs, &outputs, nullptr);
    if (error >= 0) {
      if (inputs != nullptr) {
        error = avfilter_link(source, 0, inputs->filter_ctx, static_cast<unsigned int>(inputs->pad_idx));
      }
      if (error >= 0 && outputs != nullptr) {
        error = avfilter_link(outputs->filter_ctx, static_cast<unsigned int>(outputs->pad_idx), sink, 0);
      }
    }
    avfilter_inout_free(&inputs);
    avfilter_inout_free(&outputs);
    if (error < 0) {
      throw std::runtime_error(std::format("encoder: filter graph {} refused: {}", settings.filter,
                                           av_error(error)));
    }

    if (!nvenc) {
      attach_device(graph, device);
    }
    error = avfilter_graph_config(graph, nullptr);
    if (error < 0) {
      throw std::runtime_error(std::format("encoder: filter graph failed to configure: {}", av_error(error)));
    }

    // The encoder takes its frames in the format the graph produces: VAAPI
    // surfaces (a frames context to hand over), or system-memory NV12 for NVENC
    // (none).
    AVBufferRef *frames = nvenc ? nullptr : av_buffersink_get_hw_frames_ctx(sink);
    if (!nvenc && frames == nullptr) {
      throw std::runtime_error("encoder: the filter graph produced no VAAPI frames context");
    }

    // One retry at most: a driver that refuses the client's slice count still gets
    // the stream started with one slice (retry_without_slices returns nothing
    // once there is nothing left to lower). The line carries the count only, never
    // a frame.
    for (VideoSettings attempt = settings;;) {
      const int opened = open_encoder(frames, attempt);
      if (opened >= 0) {
        break;
      }
      const auto retry = retry_without_slices(attempt);
      if (!retry) {
        throw std::runtime_error(
            std::format("encoder: {} failed to open: {}", attempt.encoder, av_error(opened)));
      }
      logs::log(logs::warning, "encoder: the driver refused {} slices, retrying with 1",
                slices_of(attempt));
      avcodec_free_context(&encoder);
      attempt = *retry;
    }

    built_for.width = frame.width;
    built_for.height = frame.height;
    built_for.stride = frame.stride;
    built_for.drm_format = frame.drm_format;
    pixel_format = settings.pixel_format;
  }

  /// Opens `encoder` with `settings` against the graph's frames context. Returns
  /// libavcodec's error instead of throwing, so the caller can retry.
  int open_encoder(AVBufferRef *frames, const VideoSettings &settings) {
    const AVCodec *codec = avcodec_find_encoder_by_name(settings.encoder.c_str());
    if (codec == nullptr) {
      throw std::runtime_error(std::format("encoder: this libavcodec has no {} encoder", settings.encoder));
    }
    encoder = avcodec_alloc_context3(codec);
    if (encoder == nullptr) {
      throw std::runtime_error("encoder: no codec context");
    }
    encoder->width = config.width;
    encoder->height = config.height;
    encoder->time_base = AVRational{1, config.fps};
    encoder->framerate = AVRational{config.fps, 1};
    apply(settings, encoder);
    // Parameter sets travel in band with every IDR (no AV_CODEC_FLAG_GLOBAL_HEADER),
    // which is what Moonlight's decoder needs from the stream itself.
    encoder->flags &= ~AV_CODEC_FLAG_GLOBAL_HEADER;
    if (frames != nullptr) {
      encoder->hw_frames_ctx = av_buffer_ref(frames);
    }
    return avcodec_open2(encoder, codec, nullptr);
  }
};

VideoEncoder::VideoEncoder(const StreamConfig &config, std::string render_node, GpuBackend backend)
    : impl_(std::make_unique<Impl>()) {
  impl_->config = config;
  impl_->render_node = std::move(render_node);
  impl_->backend = backend;
  if (backend == GpuBackend::Nvenc) {
    // No device to create: the toolkit hands the container the GPU, and NVENC
    // opens it itself. What can be checked early is that this libavcodec has the
    // encoder at all (a build without NVENC headers does not).
    const char *name = config.codec == Codec::HEVC ? "hevc_nvenc" : "h264_nvenc";
    if (avcodec_find_encoder_by_name(name) == nullptr) {
      throw std::runtime_error(std::format("encoder: this libavcodec has no {} encoder", name));
    }
    return;
  }
  // Fail here, not on the first frame: a stream that cannot encode should never
  // get as far as answering RTSP.
  const int error = av_hwdevice_ctx_create(&impl_->device, AV_HWDEVICE_TYPE_VAAPI, impl_->render_node.c_str(),
                                           nullptr, 0);
  if (error < 0) {
    throw std::runtime_error(
        std::format("encoder: no VAAPI device at {}: {}", impl_->render_node, av_error(error)));
  }
}

VideoEncoder::~VideoEncoder() = default;

std::vector<uint8_t> VideoEncoder::encode(const Frame &frame, bool force_idr) {
  if (frame.data == nullptr) {
    throw std::invalid_argument("encoder: the frame has no pixels");
  }
  if (frame.stride <= 0 || frame.data->size() < static_cast<std::size_t>(frame.stride) *
                                                 static_cast<std::size_t>(frame.height)) {
    throw std::invalid_argument("encoder: the frame's pixels are shorter than its stride and height");
  }
  if (impl_->graph == nullptr || frame.width != impl_->built_for.width ||
      frame.height != impl_->built_for.height || frame.drm_format != impl_->built_for.drm_format) {
    impl_->open(frame);
  }

  // The AVFrame borrows the capture's pixels through an AVBufferRef that holds
  // the shared pointer, so no copy happens here; the filter graph releases it
  // when it is done.
  AVFrame *input = av_frame_alloc();
  if (input == nullptr) {
    throw std::runtime_error("encoder: no frame");
  }
  input->format = av_get_pix_fmt(impl_->pixel_format.c_str());
  input->width = frame.width;
  input->height = frame.height;
  input->sample_aspect_ratio = AVRational{1, 1};
  // The capture's pixels are RGB in the screen's full range; saying so lets the
  // VPP (or swscale on NVENC) pick the right conversion into the matrix and range the filter was
  // configured with.
  input->color_range = AVCOL_RANGE_JPEG;
  input->colorspace = AVCOL_SPC_RGB;
  input->pts = impl_->pts++;
  if (force_idr) {
    // libavcodec's VAAPI encoder turns an I picture into an IDR, parameter sets
    // in band (hw_base_encode.c: "frame->pict_type == AV_PICTURE_TYPE_I ->
    // force_idr", libavcodec 7.1). NVENC does the same because of `forced-idr`;
    // vf_scale copies pict_type to its output frame.
    input->pict_type = AV_PICTURE_TYPE_I;
  }
  auto *held = new std::shared_ptr<std::vector<uint8_t>>(frame.data);
  input->buf[0] = av_buffer_create(frame.data->data(), frame.data->size(), release_shared, held, 0);
  if (input->buf[0] == nullptr) {
    release_shared(held, nullptr);
    av_frame_free(&input);
    throw std::runtime_error("encoder: no buffer for the frame");
  }
  input->data[0] = frame.data->data();
  input->linesize[0] = frame.stride;

  int error = av_buffersrc_add_frame_flags(impl_->source, input, 0);
  // The source keeps its own reference; this only frees the AVFrame struct.
  av_frame_free(&input);
  if (error < 0) {
    throw std::runtime_error(std::format("encoder: the filter graph refused the frame: {}", av_error(error)));
  }

  AVFrame *uplinked = av_frame_alloc();
  if (uplinked == nullptr) {
    throw std::runtime_error("encoder: no frame");
  }
  error = av_buffersink_get_frame(impl_->sink, uplinked);
  if (error < 0) {
    av_frame_free(&uplinked);
    throw std::runtime_error(std::format("encoder: no converted frame: {}", av_error(error)));
  }

  error = avcodec_send_frame(impl_->encoder, uplinked);
  av_frame_free(&uplinked);
  if (error < 0) {
    throw std::runtime_error(std::format("encoder: the frame was refused: {}", av_error(error)));
  }

  AVPacket *packet = av_packet_alloc();
  if (packet == nullptr) {
    throw std::runtime_error("encoder: no packet");
  }
  error = avcodec_receive_packet(impl_->encoder, packet);
  if (error == AVERROR(EAGAIN)) {
    // The encoder kept the frame and will hand it back with the next one: no
    // access unit this tick is better than a stall.
    av_packet_free(&packet);
    return {};
  }
  if (error < 0) {
    av_packet_free(&packet);
    throw std::runtime_error(std::format("encoder: no access unit: {}", av_error(error)));
  }
  std::vector<uint8_t> access_unit(packet->data, packet->data + packet->size);
  av_packet_free(&packet);
  if (!impl_->crop_checked) {
    impl_->check_crop(access_unit);
  }
  if (impl_->crop) {
    // The crop only fixes how the picture is framed: if libavcodec cannot read
    // a unit, a stream with 8 extra rows beats no stream at all.
    try {
      access_unit = impl_->crop->apply(access_unit);
    } catch (const std::runtime_error &error) {
      logs::log(logs::warning, "{}; streaming on without the crop", error.what());
      impl_->crop.reset();
    }
  }
  return access_unit;
}

// --- HEVC crop ---------------------------------------------------------------

std::optional<HevcSize> hevc_size(std::span<const uint8_t> access_unit) {
  AVCodecParserContext *parser = av_parser_init(AV_CODEC_ID_HEVC);
  AVCodecContext *context = avcodec_alloc_context3(nullptr);
  if (parser == nullptr || context == nullptr) {
    av_parser_close(parser);
    avcodec_free_context(&context);
    throw std::runtime_error("encoder: this libavcodec has no HEVC parser");
  }
  // One whole access unit per call: without the flag the parser waits for the
  // next one to find where this ends.
  parser->flags |= PARSER_FLAG_COMPLETE_FRAMES;
  uint8_t *out = nullptr;
  int out_size = 0;
  av_parser_parse2(parser, context, &out, &out_size, access_unit.data(), static_cast<int>(access_unit.size()),
                   AV_NOPTS_VALUE, AV_NOPTS_VALUE, 0);
  std::optional<HevcSize> size;
  if (parser->coded_width > 0 && parser->coded_height > 0) {
    size = HevcSize{parser->coded_width, parser->coded_height, parser->width, parser->height};
  }
  av_parser_close(parser);
  avcodec_free_context(&context);
  return size;
}

struct HevcCrop::Impl {
  AVBSFContext *filter = nullptr;
  AVPacket *packet = nullptr;

  ~Impl() {
    av_packet_free(&packet);
    av_bsf_free(&filter);
  }
};

HevcCrop::HevcCrop(int right, int bottom) : impl_(std::make_unique<Impl>()) {
  const AVBitStreamFilter *metadata = av_bsf_get_by_name("hevc_metadata");
  if (metadata == nullptr) {
    throw std::runtime_error("encoder: this libavcodec has no hevc_metadata filter");
  }
  int error = av_bsf_alloc(metadata, &impl_->filter);
  if (error < 0) {
    throw std::runtime_error(std::format("encoder: hevc_metadata failed: {}", av_error(error)));
  }
  impl_->filter->par_in->codec_type = AVMEDIA_TYPE_VIDEO;
  impl_->filter->par_in->codec_id = AV_CODEC_ID_HEVC;
  // Left and top stay as the SPS has them (-1 means "leave it").
  error = av_opt_set_int(impl_->filter->priv_data, "crop_right", right, 0);
  if (error >= 0) {
    error = av_opt_set_int(impl_->filter->priv_data, "crop_bottom", bottom, 0);
  }
  if (error >= 0) {
    error = av_bsf_init(impl_->filter);
  }
  if (error < 0) {
    throw std::runtime_error(
        std::format("encoder: hevc_metadata refused a crop of {} right, {} bottom: {}", right, bottom, av_error(error)));
  }
  impl_->packet = av_packet_alloc();
  if (impl_->packet == nullptr) {
    throw std::runtime_error("encoder: no packet");
  }
}

HevcCrop::~HevcCrop() = default;

std::vector<uint8_t> HevcCrop::apply(std::span<const uint8_t> access_unit) {
  const std::vector<uint8_t> unit = without_filler(access_unit);
  AVPacket *packet = impl_->packet;
  int error = av_new_packet(packet, static_cast<int>(unit.size()));
  if (error < 0) {
    throw std::runtime_error(std::format("encoder: no packet for the crop: {}", av_error(error)));
  }
  std::memcpy(packet->data, unit.data(), unit.size());
  // hevc_metadata gives one unit back for each one in; send moves the packet's
  // data into the filter and receive fills the same packet again.
  error = av_bsf_send_packet(impl_->filter, packet);
  if (error >= 0) {
    error = av_bsf_receive_packet(impl_->filter, packet);
  }
  if (error < 0) {
    av_packet_unref(packet);
    throw std::runtime_error(std::format("encoder: the HEVC crop failed: {}", av_error(error)));
  }
  std::vector<uint8_t> cropped(packet->data, packet->data + packet->size);
  av_packet_unref(packet);
  return cropped;
}

// --- OpusEncoder -------------------------------------------------------------

struct OpusEncoder::Impl {
  AVCodecContext *encoder = nullptr;
  /// The frame handed to avcodec_send_frame: filled with the caller's samples.
  AVFrame *frame = nullptr;
  int channels = 0;

  ~Impl() {
    av_frame_free(&frame);
    avcodec_free_context(&encoder);
  }
};

OpusEncoder::OpusEncoder(int channels, int frame_ms) : impl_(std::make_unique<Impl>()) {
  if (frame_ms <= 0) {
    throw std::invalid_argument(std::format("opus: {} ms is not a frame length", frame_ms));
  }
  impl_->channels = channels;
  const int64_t bit_rate = opus_bitrate(channels);

  const AVCodec *codec = avcodec_find_encoder_by_name("libopus");
  if (codec == nullptr) {
    throw std::runtime_error("opus: this libavcodec has no libopus encoder");
  }
  impl_->encoder = avcodec_alloc_context3(codec);
  if (impl_->encoder == nullptr) {
    throw std::runtime_error("opus: no codec context");
  }
  AVCodecContext *encoder = impl_->encoder;
  encoder->sample_rate = 48000;
  encoder->sample_fmt = AV_SAMPLE_FMT_S16;
  encoder->time_base = AVRational{1, 48000};
  encoder->bit_rate = bit_rate;
  av_channel_layout_default(&encoder->ch_layout, channels);

  // Hard CBR: the audio FEC splits a frame into equal shards, so every packet
  // must be the same size. Low delay matches a stream that is being played as it
  // arrives, and 5 ms is Wolf's frame length and the one Moonlight's client
  // expects (its audio path has no jitter buffer beyond it).
  //
  // mapping_family stays at libavcodec's default (-1) on purpose, which is not
  // the family-1 multistream encoder Wolf's opusenc used. libopusenc.c's default
  // path encodes through opus_multistream_encoder_create with
  // libavcodec_libopus_channel_map (0,1,4,5,2,3 for 5.1) and writes family 1 into
  // OpusHead, so 5.1 lands as FL FR on coded 0,1, FC LFE on 2,3 and BL BR on 4,5:
  // the same slots Moonlight reads after it un-rotates the advertisement
  // rtsp.cpp's surround_params sends (Wolf's own remapping, kept verbatim). 7.1 is
  // the open question: the same map puts FC LFE on coded 6,7 and BL BR on 4,5,
  // while the advertisement points FC LFE at 4,5, so the positions may be
  // swapped. That is checked on a real 7.1 client on the TV, not here.
  const std::string duration = std::to_string(frame_ms);
  const std::array<std::pair<const char *, const char *>, 3> options{{
      {"vbr", "off"},
      {"frame_duration", duration.c_str()},
      {"application", "lowdelay"},
  }};
  for (const auto &[key, value] : options) {
    const int error = av_opt_set(encoder->priv_data, key, value, 0);
    if (error < 0) {
      throw std::runtime_error(std::format("opus: {}={} was refused: {}", key, value, av_error(error)));
    }
  }

  const int error = avcodec_open2(encoder, codec, nullptr);
  if (error < 0) {
    throw std::runtime_error(std::format("opus: libopus failed to open for {} channels: {}", channels,
                                         av_error(error)));
  }

  impl_->frame = av_frame_alloc();
  if (impl_->frame == nullptr) {
    throw std::runtime_error("opus: no frame");
  }
  impl_->frame->format = encoder->sample_fmt;
  impl_->frame->sample_rate = encoder->sample_rate;
  impl_->frame->nb_samples = encoder->frame_size;
  av_channel_layout_copy(&impl_->frame->ch_layout, &encoder->ch_layout);
  if (av_frame_get_buffer(impl_->frame, 0) < 0) {
    throw std::runtime_error("opus: no sample buffer");
  }
}

OpusEncoder::~OpusEncoder() = default;

int OpusEncoder::channels() const { return impl_->channels; }

std::size_t OpusEncoder::samples_per_packet() const {
  return static_cast<std::size_t>(impl_->frame->nb_samples) * static_cast<std::size_t>(impl_->channels);
}

std::vector<uint8_t> OpusEncoder::encode(std::span<const int16_t> pcm) {
  const auto expected = samples_per_packet();
  if (pcm.size() != expected) {
    throw std::invalid_argument(std::format("opus: {} samples, a frame is {}", pcm.size(), expected));
  }
  // The frame is ours alone, so its buffer is writable; av_frame_make_writable
  // would only cost a refcount check.
  std::memcpy(impl_->frame->data[0], pcm.data(), expected * sizeof(int16_t));

  int error = avcodec_send_frame(impl_->encoder, impl_->frame);
  if (error < 0) {
    throw std::runtime_error(std::format("opus: the frame was refused: {}", av_error(error)));
  }

  AVPacket *packet = av_packet_alloc();
  if (packet == nullptr) {
    throw std::runtime_error("opus: no packet");
  }
  error = avcodec_receive_packet(impl_->encoder, packet);
  if (error < 0) {
    av_packet_free(&packet);
    throw std::runtime_error(std::format("opus: no packet: {}", av_error(error)));
  }
  std::vector<uint8_t> out(packet->data, packet->data + packet->size);
  av_packet_free(&packet);
  return out;
}

std::span<const uint8_t> OpusEncoder::extradata() const {
  const AVCodecContext *encoder = impl_->encoder;
  if (encoder->extradata == nullptr || encoder->extradata_size <= 0) {
    return {};
  }
  return {encoder->extradata, static_cast<std::size_t>(encoder->extradata_size)};
}

} // namespace couchdogs
