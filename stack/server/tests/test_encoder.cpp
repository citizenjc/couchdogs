// Couchdogs' encoders (M6a Task 7): the cases the brief names, plus the surround
// header the dispatch asks for.
//
// The video cases inspect a real AVCodecContext instead of opening a device, so
// they run anywhere: the options and the codec choice checked here are the ones
// VideoEncoder hands the same context on a machine with a GPU (the settings come
// from one pure function, see encoder.hpp). Opening the device and encoding a
// picture is what `selftest-encode` does on the host (Task 11). The audio cases
// need no device, so the Opus path is covered completely here.

#include <catch2/catch_test_macros.hpp>

#include <array>
#include <cstdint>
#include <string>
#include <stdexcept>
#include <string_view>
#include <vector>

// FFmpeg's public headers are C: they carry no extern "C" guards, so a C++
// translation unit has to wrap them or every symbol comes out mangled.
extern "C" {
#include <libavcodec/avcodec.h>
#include <libavutil/opt.h>
}

#include <capture.hpp>
#include <encoder.hpp>
#include <rtsp.hpp>

#include "hevc_1088_sample.hpp"

namespace {

/// The stream a 1080p60 Moonlight client asks for: HEVC, 20 Mbit/s, two slices,
/// full range BT.709, so every option the encoder takes is exercised.
couchdogs::StreamConfig hevc_1080p60() {
  couchdogs::StreamConfig config;
  config.codec = couchdogs::Codec::HEVC;
  config.width = 1920;
  config.height = 1080;
  config.fps = 60;
  config.bitrate_kbps = 20000;
  config.slices = 2;
  config.full_range = true;
  config.colorspace = 1; // BT.709
  return config;
}

/// A captured 1080p BGRx frame: the pixels are irrelevant here, only the size,
/// the stride and the DRM format are read by video_settings.
couchdogs::Frame bgrx_frame(int width, int height) {
  couchdogs::Frame frame;
  frame.width = width;
  frame.height = height;
  frame.stride = width * 4;
  frame.drm_format = couchdogs::kDrmFormatXrgb8888;
  return frame;
}

/// The frame's samples for one Opus frame: a moving tone, so the encoder has
/// something to code rather than silence.
std::vector<int16_t> tone(int channels, std::size_t frames, int step) {
  std::vector<int16_t> pcm(channels * frames);
  for (std::size_t i = 0; i < frames; ++i) {
    const auto value = static_cast<int16_t>(8000 * ((static_cast<int>(i) + step) % 48 < 24 ? 1 : -1));
    for (int channel = 0; channel < channels; ++channel) {
      pcm[i * static_cast<std::size_t>(channels) + static_cast<std::size_t>(channel)] = value;
    }
  }
  return pcm;
}

} // namespace

TEST_CASE("opus encodes 5 ms stereo to one packet") {
  couchdogs::OpusEncoder encoder(2);
  // 5 ms at 48 kHz is 240 samples per channel, which is one Opus frame.
  constexpr std::size_t kFrames = 240;

  std::vector<std::size_t> sizes;
  for (int packet = 0; packet < 8; ++packet) {
    const auto pcm = tone(2, kFrames, packet * 24);
    const auto encoded = encoder.encode(pcm);
    // Exactly one packet per frame, and never an empty one: Task 8 sends one
    // Opus packet per RTP payload.
    REQUIRE_FALSE(encoded.empty());
    sizes.push_back(encoded.size());
  }

  // CBR: every packet is the same size, which the audio FEC in Task 5 needs to
  // shard packets evenly.
  for (const auto size : sizes) {
    CHECK(size == sizes.front());
  }

  // A frame that is not one Opus frame long is a bug in the caller, not a
  // packet to pad: the capture hands over exactly 5 ms.
  REQUIRE_THROWS_AS(encoder.encode(std::vector<int16_t>(479)), std::invalid_argument);
}

TEST_CASE("opus surround header matches Moonlight's advertisement") {
  // The counts DESCRIBE advertises (rtsp.cpp kAudioConfigs, from Wolf's
  // AUDIO_CONFIGURATIONS at dfbcda0); a mismatch leaves a surround client with
  // the wrong number of Opus streams and no sound.
  struct Case {
    int channels;
    int streams;
    int coupled_streams;
  };
  constexpr std::array<Case, 3> kCases{{{2, 1, 1}, {6, 4, 2}, {8, 5, 3}}};

  for (const auto &expected : kCases) {
    INFO("channels: " << expected.channels);
    couchdogs::OpusEncoder encoder(expected.channels);
    const auto head = encoder.extradata();

    // OpusHead: magic, version, channels, pre-skip, rate, gain, mapping family,
    // then (family 1 only) stream count, coupled count and the mapping table.
    REQUIRE(head.size() >= 19);
    CHECK(std::string_view(reinterpret_cast<const char *>(head.data()), 8) == "OpusHead");
    CHECK(head[8] == 1); // version
    CHECK(head[9] == expected.channels);

    // libavcodec uses mapping family 0 for plain stereo, where the Opus spec
    // fixes one stream and one coupled stream, and family 1 above that. Either
    // way the stream counts are the ones Moonlight advertises.
    if (expected.channels == 2) {
      CHECK(head[18] == 0);
    } else {
      CHECK(head[18] == 1);
      REQUIRE(head.size() >= 21 + static_cast<std::size_t>(expected.channels));
      CHECK(head[19] == expected.streams);
      CHECK(head[20] == expected.coupled_streams);
    }
  }
}

TEST_CASE("video options for HEVC have no B-frames and infinite GOP") {
  const auto settings = couchdogs::video_settings(hevc_1080p60(), bgrx_frame(1920, 1080));
  CHECK(settings.encoder == "hevc_vaapi");

  // Apply them to a real context: this is exactly what VideoEncoder does before
  // avcodec_open2, so an option name or value libavcodec refuses fails here.
  const auto *codec = avcodec_find_encoder_by_name(settings.encoder.c_str());
  REQUIRE(codec != nullptr);
  AVCodecContext *context = avcodec_alloc_context3(codec);
  REQUIRE(context != nullptr);
  couchdogs::apply(settings, context);

  // No B-frames: they would add a frame of delay.
  CHECK(context->max_b_frames == 0);
  // Infinite GOP: a key frame interval far past any stream, so only a requested
  // force_idr starts a new one (periodic IDRs waste the client's bitrate). It is
  // INT16_MAX, not INT_MAX: libavcodec passes gop_size to the driver as
  // intra_period/intra_idr_period and Mesa overflows on a huge value there.
  CHECK(context->gop_size >= INT16_MAX);
  // Peak rate at the negotiated bitrate, with a VBV buffer of one frame's worth
  // for low latency.
  CHECK(context->bit_rate == 20000 * 1000);
  CHECK(context->rc_max_rate == 20000 * 1000);
  CHECK(context->rc_buffer_size == (20000 * 1000) / 60);
  CHECK(context->slices == 2);
  // The colour description Moonlight's client decodes with: full range BT.709
  // here, which is Wolf's jpeg + bt709 (streaming/streaming.cpp:79-92 at dfbcda0).
  CHECK(context->color_range == AVCOL_RANGE_JPEG);
  CHECK(context->colorspace == AVCOL_SPC_BT709);
  CHECK(context->color_primaries == AVCOL_PRI_BT709);
  CHECK(context->color_trc == AVCOL_TRC_BT709);

  // The VAAPI encoder's own options: a single frame in flight, VBR (ADR 0017),
  // and a key frame interval that never comes round.
  int64_t value = 0;
  REQUIRE(av_opt_get_int(context->priv_data, "async_depth", 0, &value) == 0);
  CHECK(value == 1);
  REQUIRE(av_opt_get_int(context->priv_data, "rc_mode", 0, &value) == 0);
  // libavcodec's VAAPI rc modes: 0 auto, 1 CQP, 2 CBR, 3 VBR. CBR stuck at
  // the quality of the last busy scene on a still screen (ADR 0017).
  CHECK(value == 3);
  REQUIRE(av_opt_get_int(context->priv_data, "idr_interval", 0, &value) == 0);
  CHECK(value >= 1'000'000); // 124 days of frames at 60 fps

  avcodec_free_context(&context);
}

TEST_CASE("H264 asked gives h264_vaapi") {
  auto config = hevc_1080p60();
  config.codec = couchdogs::Codec::H264;

  const auto settings = couchdogs::video_settings(config, bgrx_frame(1920, 1080));
  CHECK(settings.encoder == "h264_vaapi");
  // Present in the libavcodec the server links, so the name is not just a string.
  CHECK(avcodec_find_encoder_by_name(settings.encoder.c_str()) != nullptr);
}

TEST_CASE("the filter graph converts with the client's colour matrix and range") {
  // A BT.601 limited-range client: the video processor must convert to SMPTE 170M
  // in the limited range, not leave the driver's default while the VUI says 601.
  auto bt601 = hevc_1080p60();
  bt601.colorspace = 0;
  bt601.full_range = false;
  auto settings = couchdogs::video_settings(bt601, bgrx_frame(1920, 1080));
  CHECK(settings.filter.find("out_color_matrix=smpte170m") != std::string::npos);
  CHECK(settings.filter.find("out_range=limited") != std::string::npos);
  CHECK(settings.filter.find("out_color_primaries=smpte170m") != std::string::npos);
  CHECK(settings.filter.find("out_color_transfer=smpte170m") != std::string::npos);

  // A full-range BT.709 client: both the full-range conversion and the matrix the
  // encoder's VUI then signals.
  auto bt709 = hevc_1080p60();
  bt709.colorspace = 1;
  bt709.full_range = true;
  settings = couchdogs::video_settings(bt709, bgrx_frame(1920, 1080));
  CHECK(settings.filter.find("out_color_matrix=bt709") != std::string::npos);
  CHECK(settings.filter.find("out_range=full") != std::string::npos);
  CHECK(settings.filter.find("out_color_primaries=bt709") != std::string::npos);
  CHECK(settings.filter.find("out_color_transfer=bt709") != std::string::npos);
}

TEST_CASE("a refused slice count retries with one slice") {
  auto config = hevc_1080p60();
  config.slices = 4;
  const auto settings = couchdogs::video_settings(config, bgrx_frame(1920, 1080));

  // The retry keeps everything else and only lowers the slice count.
  const auto retry = couchdogs::retry_without_slices(settings);
  REQUIRE(retry.has_value());
  const auto *codec = avcodec_find_encoder_by_name(retry->encoder.c_str());
  REQUIRE(codec != nullptr);
  AVCodecContext *context = avcodec_alloc_context3(codec);
  REQUIRE(context != nullptr);
  couchdogs::apply(*retry, context);
  CHECK(context->slices == 1);
  CHECK(context->bit_rate == 20000 * 1000);
  CHECK(retry->filter == settings.filter);
  avcodec_free_context(&context);

  // One slice is the end of the line: a second failure is a real failure.
  CHECK_FALSE(couchdogs::retry_without_slices(*retry).has_value());
}

TEST_CASE("the filter graph converts the captured format at the stream size") {
  const auto config = hevc_1080p60();

  // The screen is 1440p and the client asked for 1080p: the graph converts and
  // scales, so the client never gets a size it did not ask for.
  const auto settings = couchdogs::video_settings(config, bgrx_frame(2560, 1440));
  CHECK(settings.buffer_args.find("video_size=2560x1440") != std::string::npos);
  CHECK(settings.buffer_args.find("pix_fmt=bgr0") != std::string::npos);
  CHECK(settings.filter.find("hwupload") != std::string::npos);
  CHECK(settings.filter.find("scale_vaapi=w=1920:h=1080:format=nv12") != std::string::npos);

  // ARGB8888 is the other format the capture offers; it carries alpha, so the
  // buffer must be told bgra, not bgr0.
  auto argb = bgrx_frame(1920, 1080);
  argb.drm_format = couchdogs::kDrmFormatArgb8888;
  CHECK(couchdogs::video_settings(config, argb).buffer_args.find("pix_fmt=bgra") != std::string::npos);

  // A format the capture never produces is a bug, not something to guess at.
  auto unknown = bgrx_frame(1920, 1080);
  unknown.drm_format = 0x34325230; // 'XR20', not one of the capture's two
  CHECK_THROWS_AS(couchdogs::video_settings(config, unknown), std::invalid_argument);
}

// --- NVIDIA (ADR 0023) -------------------------------------------------------
// Nothing here opens a GPU: the settings are pure, and apply() runs on a context
// that is never opened. Whether the NVENC options exist depends on this
// libavcodec having hevc_nvenc (a build without NVENC headers has none).

namespace {

bool has_option(const couchdogs::VideoSettings &settings, std::string_view key, std::string_view value) {
  for (const auto &option : settings.options) {
    if (option.key == key && option.value == value) {
      return true;
    }
  }
  return false;
}

bool has_key(const couchdogs::VideoSettings &settings, std::string_view key) {
  for (const auto &option : settings.options) {
    if (option.key == key) {
      return true;
    }
  }
  return false;
}

} // namespace

TEST_CASE("gpu_backend_from reads GPU_VENDOR") {
  using couchdogs::GpuBackend;
  CHECK(couchdogs::gpu_backend_from("nvidia") == GpuBackend::Nvenc);
  CHECK(couchdogs::gpu_backend_from("NVIDIA") == GpuBackend::Nvenc);
  CHECK(couchdogs::gpu_backend_from("  Nvidia \n") == GpuBackend::Nvenc);
  CHECK(couchdogs::gpu_backend_from("") == GpuBackend::Vaapi);
  CHECK(couchdogs::gpu_backend_from("amd") == GpuBackend::Vaapi);
  CHECK(couchdogs::gpu_backend_from("intel") == GpuBackend::Vaapi);
  // Anything else falls back to VAAPI (with a log line naming the value).
  CHECK(couchdogs::gpu_backend_from("other") == GpuBackend::Vaapi);
  CHECK(couchdogs::gpu_backend_from("matrox") == GpuBackend::Vaapi);
}

TEST_CASE("VAAPI settings name the vaapi pixel format") {
  const auto settings = couchdogs::video_settings(hevc_1080p60(), bgrx_frame(1920, 1080));
  CHECK(settings.encoder_pixel_format == "vaapi");
  const auto explicit_vaapi =
      couchdogs::video_settings(hevc_1080p60(), bgrx_frame(1920, 1080), couchdogs::GpuBackend::Vaapi);
  CHECK(explicit_vaapi.filter == settings.filter);
  CHECK(explicit_vaapi.encoder == settings.encoder);
}

TEST_CASE("NVENC settings for HEVC at 1080p BT.709 limited") {
  auto config = hevc_1080p60();
  config.full_range = false;
  const auto settings = couchdogs::video_settings(config, bgrx_frame(1920, 1080), couchdogs::GpuBackend::Nvenc);
  CHECK(settings.encoder == "hevc_nvenc");
  CHECK(settings.filter == "scale=w=1920:h=1080:out_color_matrix=bt709:out_range=limited,format=nv12");
  CHECK(settings.encoder_pixel_format == "nv12");
  CHECK(settings.buffer_args.find("pix_fmt=bgr0") != std::string::npos);

  // The options both backends share.
  CHECK(has_option(settings, "bf", "0"));
  CHECK(has_option(settings, "g", std::to_string(INT16_MAX)));
  CHECK(has_option(settings, "b", "20000000"));
  CHECK(has_option(settings, "maxrate", "20000000"));
  CHECK(has_option(settings, "bufsize", std::to_string(20000000 / 60)));
  CHECK(has_option(settings, "slices", "2"));
  CHECK(has_option(settings, "color_range", "tv"));
  CHECK(has_option(settings, "colorspace", "bt709"));
  CHECK(has_option(settings, "color_primaries", "bt709"));
  CHECK(has_option(settings, "color_trc", "bt709"));
  // NVENC's own: lowest latency, VBR, no lookahead delay, a requested I is an IDR.
  CHECK(has_option(settings, "preset", "p1"));
  CHECK(has_option(settings, "tune", "ull"));
  CHECK(has_option(settings, "rc", "vbr"));
  CHECK(has_option(settings, "zerolatency", "1"));
  CHECK(has_option(settings, "delay", "0"));
  CHECK(has_option(settings, "forced-idr", "1"));
  // VAAPI-only options would be refused by the NVENC encoder.
  CHECK_FALSE(has_key(settings, "rc_mode"));
  CHECK_FALSE(has_key(settings, "async_depth"));
  CHECK_FALSE(has_key(settings, "idr_interval"));
}

TEST_CASE("NVENC asked for H.264 gives h264_nvenc") {
  auto config = hevc_1080p60();
  config.codec = couchdogs::Codec::H264;
  const auto settings = couchdogs::video_settings(config, bgrx_frame(1920, 1080), couchdogs::GpuBackend::Nvenc);
  CHECK(settings.encoder == "h264_nvenc");
  CHECK(settings.encoder_pixel_format == "nv12");
}

TEST_CASE("the NVENC filter converts with the client's matrix and range") {
  // vf_scale names the matrices bt601, bt709 and bt2020 (it has no bt2020nc).
  auto config = hevc_1080p60();
  config.colorspace = 0;
  config.full_range = true;
  CHECK(couchdogs::video_settings(config, bgrx_frame(2560, 1440), couchdogs::GpuBackend::Nvenc).filter ==
        "scale=w=1920:h=1080:out_color_matrix=bt601:out_range=full,format=nv12");
  config.colorspace = 2;
  config.full_range = false;
  CHECK(couchdogs::video_settings(config, bgrx_frame(1920, 1080), couchdogs::GpuBackend::Nvenc).filter ==
        "scale=w=1920:h=1080:out_color_matrix=bt2020:out_range=limited,format=nv12");
  // The encoder still signals the same colour description as on VAAPI.
  const auto settings = couchdogs::video_settings(config, bgrx_frame(1920, 1080), couchdogs::GpuBackend::Nvenc);
  CHECK(has_option(settings, "colorspace", "bt2020nc"));
  CHECK(has_option(settings, "color_primaries", "bt2020"));
  CHECK(has_option(settings, "color_trc", "bt2020-10"));
}

TEST_CASE("a refused slice count retries NVENC settings with one slice") {
  auto config = hevc_1080p60();
  config.slices = 4;
  const auto settings = couchdogs::video_settings(config, bgrx_frame(1920, 1080), couchdogs::GpuBackend::Nvenc);
  const auto retry = couchdogs::retry_without_slices(settings);
  REQUIRE(retry.has_value());
  CHECK(has_option(*retry, "slices", "1"));
  CHECK(retry->encoder_pixel_format == "nv12");
}

TEST_CASE("NVENC options apply to a real hevc_nvenc context") {
  const auto *codec = avcodec_find_encoder_by_name("hevc_nvenc");
  if (codec == nullptr) {
    SKIP("this libavcodec was built without hevc_nvenc, so its options cannot be checked");
  }
  const auto settings =
      couchdogs::video_settings(hevc_1080p60(), bgrx_frame(1920, 1080), couchdogs::GpuBackend::Nvenc);
  AVCodecContext *context = avcodec_alloc_context3(codec);
  REQUIRE(context != nullptr);
  couchdogs::apply(settings, context);
  CHECK(context->pix_fmt == AV_PIX_FMT_NV12);
  CHECK(context->max_b_frames == 0);
  CHECK(context->bit_rate == 20000 * 1000);
  CHECK(context->slices == 2);
  avcodec_free_context(&context);
}

TEST_CASE("an NVENC encoder cannot be built without the NVENC encoder") {
  if (avcodec_find_encoder_by_name("hevc_nvenc") != nullptr) {
    SKIP("this libavcodec has hevc_nvenc: the missing-encoder error cannot be provoked");
  }
  CHECK_THROWS_AS(couchdogs::VideoEncoder(hevc_1080p60(), "/dev/dri/renderD128", couchdogs::GpuBackend::Nvenc),
                  std::runtime_error);
}

TEST_CASE("hevc_size reads the driver's uncropped 1088 SPS") {
  const auto size = couchdogs::hevc_size(couchdogs::test::kHevc1088Idr);
  REQUIRE(size);
  CHECK(size->coded_width == 1920);
  CHECK(size->coded_height == 1088);
  CHECK(size->width == 1920);
  CHECK(size->height == 1088);
}

TEST_CASE("hevc_size finds nothing without an SPS") {
  const std::array<uint8_t, 6> not_hevc{0, 0, 0, 1, 0x02, 0x01};
  CHECK_FALSE(couchdogs::hevc_size(not_hevc));
}

TEST_CASE("HevcCrop makes the 1088 stream show 1080") {
  couchdogs::HevcCrop crop(0, 8);
  const auto cropped = crop.apply(couchdogs::test::kHevc1088Idr);
  const auto size = couchdogs::hevc_size(cropped);
  REQUIRE(size);
  CHECK(size->coded_width == 1920);
  CHECK(size->coded_height == 1088);
  CHECK(size->width == 1920);
  CHECK(size->height == 1080);
}

TEST_CASE("HevcCrop drops the driver's filler data, which libavcodec cannot read") {
  // Filler units as Mesa 25.0 writes them on the host GPU, captured from a real
  // stream: no rbsp_trailing_bits, sometimes no payload at all. hevc_metadata
  // failed the whole unit on these ("Failed to read unit 4 (type 38)").
  std::vector<uint8_t> unit(couchdogs::test::kHevc1088Idr.begin(), couchdogs::test::kHevc1088Idr.end());
  for (const std::vector<uint8_t> &filler : {std::vector<uint8_t>{0, 0, 0, 1, 0x4c, 0x01, 0xff, 0xff, 0xff, 0xff},
                                             std::vector<uint8_t>{0, 0, 1, 0x4c, 0x01}}) {
    unit.insert(unit.end(), filler.begin(), filler.end());
  }
  couchdogs::HevcCrop crop(0, 8);
  const auto cropped = crop.apply(unit);
  const auto size = couchdogs::hevc_size(cropped);
  REQUIRE(size);
  CHECK(size->height == 1080);
  // No NAL unit of type 38 is left.
  for (std::size_t i = 0; i + 3 < cropped.size(); ++i) {
    if (cropped[i] == 0 && cropped[i + 1] == 0 && cropped[i + 2] == 1) {
      CHECK(((cropped[i + 3] >> 1) & 0x3F) != 38);
    }
  }
}

TEST_CASE("HevcCrop refuses an odd crop for 4:2:0") {
  // hevc_metadata checks the crop unit when it rewrites an SPS, so the refusal
  // may come from either step.
  CHECK_THROWS_AS(
      [] {
        couchdogs::HevcCrop crop(0, 7);
        crop.apply(couchdogs::test::kHevc1088Idr);
      }(),
      std::runtime_error);
}
