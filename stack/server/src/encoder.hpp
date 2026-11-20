// Couchdogs' encoders (M6a Task 7): one paced Frame becomes one H.264 or HEVC
// access unit, and 5 ms of PCM becomes one Opus packet.
//
// Ours, not copied: Wolf encoded through GStreamer pipelines typed into its
// config (vah264enc/vah265enc with vapostproc, and opusenc), which ADR 0015
// replaces with libavcodec; the options below are the ones Wolf's pipeline
// strings set (src/moonlight-server/state/default/config.v3.toml at dfbcda0),
// moved onto libavcodec's VAAPI encoder.

#pragma once

#include <cstdint>
#include <memory>
#include <optional>
#include <span>
#include <string>
#include <string_view>
#include <vector>

#include <capture.hpp>
#include <rtsp.hpp>

// Only the pointer is needed here: the tests and encoder.cpp include libavcodec
// themselves, so this header stays free of FFmpeg's.
struct AVCodecContext;

namespace couchdogs {

/// Which GPU API encodes (ADR 0023): VAAPI for AMD and Intel, NVENC for NVIDIA.
enum class GpuBackend { Vaapi, Nvenc };

/// The backend for a `GPU_VENDOR` value: `nvidia` (any case, surrounding spaces
/// ignored) is NVENC; empty, `amd` and `intel` are VAAPI; anything else is VAAPI
/// with one warning naming the value, so a typo is visible and the stream still
/// works on the GPUs that did before.
GpuBackend gpu_backend_from(std::string_view gpu_vendor);

/// One option for av_opt_set on the encoder context, as text so it reads like
/// the encoder's own documentation (`rc_mode=VBR`).
struct EncoderOption {
  std::string key;
  std::string value;
};

/// Everything the video encoder is built from, computed without a device so a
/// test can hold it: the codec choice, the libavfilter chain that converts the
/// captured BGRA/BGRx frame into NV12 (a VAAPI surface, or system memory for
/// NVENC, ADR 0023), and every encoder option
/// (ADR 0015 and 0017: VBR peaking at the negotiated bitrate, no B-frames, an
/// IDR only on request).
///
/// video_settings() fills it and VideoEncoder applies it, so the tests cover
/// exactly what ships.
struct VideoSettings {
  /// libavcodec's VAAPI encoder: `hevc_vaapi` or `h264_vaapi`. AV1 is never
  /// offered (ADR 0015).
  std::string encoder;
  /// The middle of the libavfilter graph:
  /// `hwupload,scale_vaapi=w=<width>:h=<height>:format=nv12:out_color_matrix=..:`
  /// `out_range=..:out_color_primaries=..:out_color_transfer=..`, which converts
  /// and scales on the GPU with the client's own colour matrix and range (without
  /// the out_* settings the video processor would use the driver's default while
  /// the encoder signals the client's). The two ends are created by name instead
  /// of being parsed from here, because the buffer source's arguments are not
  /// filter options.
  std::string filter;
  /// The buffer source's arguments: the captured frame's size, pixel format and
  /// time base.
  std::string buffer_args;
  /// The pixel format from the frame's DRM format ("bgr0" or "bgra"), also part
  /// of buffer_args; the encoder needs it for the AVFrame it wraps the pixels in.
  std::string pixel_format;
  /// What the encoder context takes in: `"vaapi"` (frames on the GPU, from the
  /// filter graph) or `"nv12"` (system memory, NVENC; ADR 0023). apply() sets
  /// AVCodecContext::pix_fmt from it.
  std::string encoder_pixel_format = "vaapi";
  /// Applied to the encoder context in order.
  std::vector<EncoderOption> options;
};

/// The settings for one `StreamConfig` and the frame's geometry. Throws
/// std::invalid_argument for a stream without a size, fps or bitrate (ANNOUNCE
/// validates those, so this only catches a caller's bug) and for a DRM format
/// the capture does not produce.
VideoSettings video_settings(const StreamConfig &config, const Frame &frame,
                             GpuBackend backend = GpuBackend::Vaapi);

/// Applies `settings` to a freshly allocated encoder context, throwing
/// std::runtime_error naming the option libavcodec refused. Public so the tests
/// can inspect a real context without a GPU.
void apply(const VideoSettings &settings, AVCodecContext *context);

/// The settings to retry a refused open with: the client's slice count lowered to
/// one, since a driver may support fewer slices than the client asked for, and a
/// stream with one slice beats no stream at all (vaapi_encode.c fails the open
/// otherwise). Nothing when there is no slice count left to lower, which is how
/// the caller knows the open failed for another reason. Pure, so the decision is
/// tested without a GPU.
std::optional<VideoSettings> retry_without_slices(const VideoSettings &settings);

/// The picture an HEVC access unit's SPS describes: the coded size, and the size
/// a decoder shows once the SPS's conformance window is cropped off.
struct HevcSize {
  int coded_width = 0;
  int coded_height = 0;
  int width = 0;
  int height = 0;
};

/// Reads `access_unit`'s SPS and first slice with libavcodec's HEVC parser.
/// Nothing when it holds no SPS the parser can read (only IDRs carry one here).
std::optional<HevcSize> hevc_size(std::span<const uint8_t> access_unit);

/// Writes a conformance window (`right`, `bottom` in luma samples, even for
/// 4:2:0) into every SPS of an HEVC stream, with libavcodec's hevc_metadata
/// filter. Needed because Mesa 25.0's HEVC encoder on some AMD GPUs writes its own
/// SPS: a 1920x1080 stream comes out coded as 1920x1088 with no crop, so a
/// client shows 8 rows of padding and squeezes the picture (H.264 on the same
/// driver carries the crop). Throws std::runtime_error if the filter is
/// missing or refuses the values.
class HevcCrop {
public:
  HevcCrop(int right, int bottom);
  ~HevcCrop();

  HevcCrop(const HevcCrop &) = delete;
  HevcCrop &operator=(const HevcCrop &) = delete;

  /// `access_unit` with its SPS (if any) rewritten; other NAL units pass as
  /// they are.
  std::vector<uint8_t> apply(std::span<const uint8_t> access_unit);

private:
  struct Impl;
  std::unique_ptr<Impl> impl_;
};

/// What a stream drives on the video side: VideoEncoder, or a test's fake, so the
/// stream's loop is tested with no GPU (M6a Task 8).
struct VideoCodec {
  virtual ~VideoCodec() = default;

  /// The contract is VideoEncoder::encode's below.
  virtual std::vector<uint8_t> encode(const Frame &frame, bool force_idr) = 0;
};

/// What a stream drives on the audio side, for the same reason.
struct AudioCodec {
  virtual ~AudioCodec() = default;

  /// The contract is OpusEncoder::encode's below.
  virtual std::vector<uint8_t> encode(std::span<const int16_t> pcm) = 0;
};

/// Encodes the screen's frames with the GPU's H.264 or HEVC encoder.
///
/// The filter graph and the encoder are built on the first frame and rebuilt
/// when a frame's size or DRM format changes (a screen can be resized under a
/// running stream); the client still gets the size it negotiated, because the
/// graph scales to `StreamConfig::width` x `height`.
///
/// `render_node` is the DRM render node holding the GPU (`/dev/dri/renderD128`
/// on the host) and is unused for NVENC, which finds its GPU through the
/// container toolkit. The constructor throws std::runtime_error when it cannot
/// open the device (VAAPI) or find the encoder (NVENC): on a machine without
/// the GPU API that is expected.
///
/// One thread calls encode() at a time (the stream's).
class VideoEncoder : public VideoCodec {
public:
  VideoEncoder(const StreamConfig &config, std::string render_node, GpuBackend backend = GpuBackend::Vaapi);
  ~VideoEncoder() override;

  VideoEncoder(const VideoEncoder &) = delete;
  VideoEncoder &operator=(const VideoEncoder &) = delete;

  /// The access unit for `frame`, or an empty vector when the encoder held the
  /// frame to encode it with the next one. A VAAPI encode is one picture in, one
  /// packet out, so in a working setup this is never empty; returning nothing
  /// rather than blocking keeps a stream from stalling on a driver that lags.
  ///
  /// `force_idr` makes this frame an IDR with its parameter sets in band, which
  /// is what Moonlight asks for when its decoder needs a fresh keyframe.
  std::vector<uint8_t> encode(const Frame &frame, bool force_idr) override;

private:
  struct Impl;
  std::unique_ptr<Impl> impl_;
};

/// Encodes the screen's audio as Opus, CBR, one packet per 5 ms.
///
/// Wolf streamed opusenc inside GStreamer with the channel configurations its
/// DESCRIBE advertises (src/moonlight-server/state/data-structures.hpp
/// AUDIO_CONFIGURATIONS at dfbcda0: 96, 256 and 450 kbit/s for 2, 6 and 8
/// channels). libavcodec's libopus wrapper builds an OpusHead with mapping family
/// 1 for surround, which the tests check against those numbers, and encodes the
/// samples through its own channel map rather than Wolf's multistream setup: that
/// map is what Moonlight reads after un-rotating the advertisement for 5.1, while
/// 7.1 still has to be listened to on a real client (see the comment at the
/// mapping_family setup in encoder.cpp).
///
/// One thread calls encode() at a time (the stream's).
class OpusEncoder : public AudioCodec {
public:
  /// `channels` is 2, 6 or 8: the counts DESCRIBE advertises. `frame_ms` is the
  /// Opus frame length (StreamConfig::audio_packet_ms); 5 unless a client asks
  /// for another length.
  explicit OpusEncoder(int channels, int frame_ms = 5);
  ~OpusEncoder() override;

  OpusEncoder(const OpusEncoder &) = delete;
  OpusEncoder &operator=(const OpusEncoder &) = delete;

  int channels() const;

  /// The samples one call takes: channels * 48 * frame_ms / 1000.
  std::size_t samples_per_packet() const;

  /// One packet from exactly samples_per_packet() interleaved 48 kHz samples.
  /// Throws std::invalid_argument for any other length (the capture hands over
  /// exactly one frame) and std::runtime_error when no packet came out.
  std::vector<uint8_t> encode(std::span<const int16_t> pcm) override;

  /// The OpusHead libavcodec wrote when the encoder opened: the identification
  /// header Moonlight's decoder needs for surround. 19 bytes for plain stereo
  /// (mapping family 0), 21 + channels for family 1.
  std::span<const uint8_t> extradata() const;

private:
  struct Impl;
  std::unique_ptr<Impl> impl_;
};

} // namespace couchdogs
