// Couchdogs' PipeWire capture (M6a Task 6): the screen's video node and its sink
// monitor as the frames and samples the encoders of Task 7 consume.
//
// Ours, not copied: Wolf read both streams through GStreamer's pipewiresrc (its
// streaming pipelines in src/moonlight-server at dfbcda0), which ADR 0015
// removes with the rest of GStreamer. Here a pw_stream of our own hands us the
// buffers, so the server costs one copy per frame and one ring of audio, and
// nothing else.

#pragma once

#include <chrono>
#include <cstdint>
#include <filesystem>
#include <memory>
#include <optional>
#include <span>
#include <string>
#include <vector>

namespace couchdogs {

// The DRM fourcc values the frames carry, so Task 7's encoder can build its
// frame from the pixels without guessing from the size. Spelled out because the
// build has no libdrm headers (nothing else in the server needs them).
/// 32 bits per pixel, bytes in memory B, G, R, X: what SPA calls BGRx.
inline constexpr uint32_t kDrmFormatXrgb8888 = 0x34325258; // 'XR24'
/// 32 bits per pixel, bytes in memory B, G, R, A: what SPA calls BGRA.
inline constexpr uint32_t kDrmFormatArgb8888 = 0x34325241; // 'AR24'

/// One captured video frame: the pixels, and what the encoder needs to read them.
///
/// The data is a copy of the PipeWire buffer, shared with everyone the frame is
/// handed to (the pacer repeats a frame by handing out the same pointer, see
/// pacer.hpp), so nobody may write to it after it leaves the capture. `at` is
/// when the capture took the copy, not when it was sent: a repeated frame keeps
/// its original time.
struct Frame {
  int width = 0;
  int height = 0;
  /// Bytes per row. Always positive: a bottom-up PipeWire buffer (negative
  /// stride) would reach the encoder upside down, so the capture refuses it.
  int stride = 0;
  /// One of the kDrmFormat* values above.
  uint32_t drm_format = 0;
  std::shared_ptr<std::vector<uint8_t>> data;
  std::chrono::steady_clock::time_point at{};
  /// Frame pixels per screen pixel: below 1 when Gamescope shrank its capture
  /// to the stream's size (VideoCapture), so a move in the screen's pixels is
  /// this much smaller in the frame's.
  float scale = 1.0f;
};

/// What the pacer reads: the newest frame a capture has, or nothing before the
/// first one. An interface so the pacer can be tested without a PipeWire daemon.
struct FrameSource {
  virtual ~FrameSource() = default;

  /// The newest frame, not the next one: frames that arrived between two ticks
  /// are dropped rather than queued, because a client's decoder wants the newest
  /// picture and a backlog would only add latency. Returns the same frame again
  /// until a new one arrives; the caller decides to repeat it.
  virtual std::optional<Frame> latest() = 0;

  /// True once the source lost its screen for good (the PipeWire daemon went
  /// away) and will never deliver another frame; `latest()` keeps answering the
  /// last one. The stream then builds a new source.
  virtual bool lost() const { return false; }
};

/// The screen's video node as a source of frames.
///
/// Captures the node `node_name` (the screen's Gamescope node, "gamescope") from
/// the PipeWire daemon whose socket is `pipewire_socket` (the screen container's
/// own, in its runtime dir). Offers BGRx and BGRA in system memory: this GPU
/// reports no DRM format modifiers, so a DMA-BUF could not be imported into the
/// encoder's frames anyway, and a mapped buffer is one copy.
///
/// `max_width` x `max_height` is the size the stream sends. Gamescope takes it
/// as a requested size (its own format key) and renders the capture no bigger
/// than that on its GPU, keeping the aspect: a 1080p stream of a 4K screen then
/// copies a quarter of the bytes, which is what kept it from reaching 60 fps
/// (44 fps from a 4K source on the host, 60 from a 1080p one). 0 asks for the
/// screen's own size.
///
/// Throws std::runtime_error when the daemon cannot be reached. A missing node
/// cannot be reported that way (PipeWire connects the stream asynchronously), so
/// it is logged once and `latest()` stays empty, which is what the pacer sees as
/// a screen that has not drawn yet.
class VideoCapture final : public FrameSource {
public:
  VideoCapture(std::filesystem::path pipewire_socket, std::string node_name, int max_width = 0, int max_height = 0);
  ~VideoCapture() override;

  VideoCapture(const VideoCapture &) = delete;
  VideoCapture &operator=(const VideoCapture &) = delete;

  /// Thread-safe: the pacer calls this from its own thread while PipeWire
  /// delivers buffers on the capture's loop thread.
  std::optional<Frame> latest() override;

  /// The stream disconnected or failed after it had connected (the daemon is
  /// gone). Thread-safe.
  bool lost() const override;

private:
  struct Impl;
  std::unique_ptr<Impl> impl_;
};

/// The screen's default sink monitor as interleaved 16-bit samples, for Opus.
///
/// Captures the monitor of the daemon's default sink (the screen's own audio,
/// which is what the client hears) at 48 kHz in `channels` channels, in chunks of
/// 5 ms, which is the Opus frame Moonlight sends. The samples wait in a bounded
/// ring, half a second of audio, for the encoder, which drops the oldest audio if
/// it falls further behind than that rather than growing without end.

/// What a stream reads its audio from: AudioCapture, or a test's fake. The
/// interface exists so Task 8's stream runs its real thread with no PipeWire
/// daemon behind it.
struct AudioSource {
  virtual ~AudioSource() = default;

  /// The contract is AudioCapture::read's below.
  virtual bool read(std::span<int16_t> out, std::chrono::milliseconds timeout) = 0;

  /// As FrameSource::lost.
  virtual bool lost() const { return false; }
};

class AudioCapture final : public AudioSource {
public:
  /// Throws std::runtime_error when the daemon cannot be reached.
  AudioCapture(std::filesystem::path pipewire_socket, int channels);
  ~AudioCapture() override;

  AudioCapture(const AudioCapture &) = delete;
  AudioCapture &operator=(const AudioCapture &) = delete;

  /// Fills `out` completely with interleaved samples, waiting at most `timeout`
  /// for them. False when the timeout passed first, in which case nothing was
  /// consumed: the samples that did arrive are still there for the next call, so
  /// a short read never leaves a gap in the stream. `out` must be no longer than
  /// the ring (half a second of audio); anything longer throws
  /// std::invalid_argument, since it could never be filled.
  bool read(std::span<int16_t> out, std::chrono::milliseconds timeout) override;

  /// As VideoCapture::lost.
  bool lost() const override;

private:
  struct Impl;
  std::unique_ptr<Impl> impl_;
};

} // namespace couchdogs
