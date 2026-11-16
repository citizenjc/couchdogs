// Couchdogs' video encoder in a child process (ADR 0016): the GPU encoder runs
// in a helper the server can lose and start again, so a GPU reset costs the
// client a second of picture instead of its whole session.
//
// Why a process: Mesa's amdgpu winsys calls abort() on a GPU reset for every
// context created without PIPE_CONTEXT_LOSE_CONTEXT_ON_RESET
// (src/gallium/winsys/amdgpu/drm/amdgpu_cs.cpp, amdgpu_ctx_set_sw_reset_status),
// and its VA-API frontend never asks for that flag. An encoder in the server's
// own process takes every stream, the RTSP and HTTP servers and the pairing
// state down with it. In a child, the abort ends the child; the stream sees an
// error from encode(), drops the encoder and builds a new one.
//
// Ours, not copied: Wolf encoded in GStreamer inside its own process and shared
// the same fate.

#pragma once

#include <chrono>
#include <functional>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>

#include <encoder.hpp>

namespace couchdogs {

/// The helper died, timed out or reported an error. A stream treats it like any
/// other encoder failure: drop this encoder, build a new one.
class EncoderLost : public std::runtime_error {
public:
  using std::runtime_error::runtime_error;
};

/// How long the parent waits for the helper before it calls it lost and kills it.
struct EncodeTimeouts {
  /// Opening the device and the encoder: VAAPI's first open can take a while.
  std::chrono::milliseconds open{10000};
  /// One frame. A healthy encode takes a few milliseconds; a GPU that hangs before
  /// its reset would otherwise hold the stream's thread for as long as it hangs.
  std::chrono::milliseconds frame{2000};
};

/// A VideoCodec whose encoder lives in a child process.
///
/// The constructor starts `helper` (argv; by default this binary's own
/// `encode-helper` command), hands it the config, render node and GPU backend, and waits for
/// it to open its encoder; it throws EncoderLost when the helper cannot. encode()
/// sends the frame's pixels over a socket pair and returns the access unit; it
/// throws EncoderLost when the helper died, did not answer in time or reported an
/// error, and kills the helper in the last two cases. After a throw the object is
/// spent: every later encode() throws too.
///
/// The pixels go over the socket rather than shared memory: the kernel copies a
/// 1080p frame in well under a millisecond, and a plain stream needs no fd passing
/// or mapping that a dying child could leave half done.
class ProcessVideoEncoder final : public VideoCodec {
public:
  ProcessVideoEncoder(const StreamConfig &config,
                      const std::string &render_node,
                      GpuBackend backend = GpuBackend::Vaapi,
                      std::vector<std::string> helper = default_helper(),
                      EncodeTimeouts timeouts = {});
  ~ProcessVideoEncoder() override;

  ProcessVideoEncoder(const ProcessVideoEncoder &) = delete;
  ProcessVideoEncoder &operator=(const ProcessVideoEncoder &) = delete;

  std::vector<uint8_t> encode(const Frame &frame, bool force_idr) override;

  /// The helper's process id, for tests that kill it.
  int pid() const noexcept;

  /// `/proc/self/exe encode-helper`.
  static std::vector<std::string> default_helper();

private:
  struct Impl;
  std::unique_ptr<Impl> impl_;
};

/// The helper side: reads the config from `fd`, builds the encoder with `make`,
/// then encodes frames until the parent closes the socket. Returns the process's
/// exit code (0 on a clean close). `make` is the real VideoEncoder in
/// `couchdogs-server encode-helper`, and a fake in the tests.
int run_encode_helper(int fd,
                      const std::function<std::unique_ptr<VideoCodec>(const StreamConfig &, const std::string &, GpuBackend)> &make);

/// The descriptor the helper finds its end of the socket pair on.
inline constexpr int kEncodeHelperFd = 3;

} // namespace couchdogs
