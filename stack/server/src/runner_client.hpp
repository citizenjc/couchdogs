// Couchdogs' runner client (M6a Task 8): the session layer asks the runner for a
// device's screen through this, and the runner answers where its PipeWire socket
// is (Task 10's API).
//
// Ours, not copied: Wolf had no runner screen API (its runner started a session
// container from an event bus event, src/moonlight-server/sessions/moonlight.cpp
// at dfbcda0), so there is nothing to adapt. The HTTP client is Simple-Web-Server,
// the same fork Wolf pins for its servers.

#pragma once

#include <chrono>
#include <filesystem>
#include <string>

namespace couchdogs {

/// The screen the runner opened for a device: what the stream's capture connects
/// to.
struct ScreenInfo {
  /// The runner's screen id, which is the device id (Task 10 names the screen
  /// `<device>`).
  std::string screen;
  /// The screen's own PipeWire daemon socket, in the runtime dir the runner
  /// mounted for it.
  std::filesystem::path pipewire_socket;
};

/// The runner's screen API, behind an interface so the session layer's tests run
/// without a runner or containers.
class RunnerClient {
public:
  virtual ~RunnerClient() = default;

  /// Opens the device's screen at the resolution and rate the client asked for,
  /// or reuses the one that is still running. A new screen takes up to 30 s to
  /// come up, so a real implementation waits longer than that. Throws
  /// std::runtime_error when the runner refuses or does not answer.
  virtual ScreenInfo open_screen(const std::string &device, int width, int height, int fps) = 0;

  /// Releases the device's screen: the runner stops it once it has been idle for
  /// its own time (Task 10), so a relaunch can reuse it.
  virtual void release_screen(const std::string &device) = 0;
};

/// Talks to the runner over HTTP: `POST {url}/screens` with the device and its
/// size, and `POST {url}/screens/<device>/release`.
class HttpRunnerClient final : public RunnerClient {
public:
  /// `url` is RUNNER_URL, for example `http://runner:8980`. The default timeout
  /// is above the 30 s a cold screen can take to start.
  explicit HttpRunnerClient(std::string url, std::chrono::milliseconds timeout = std::chrono::seconds(35));

  ScreenInfo open_screen(const std::string &device, int width, int height, int fps) override;
  void release_screen(const std::string &device) override;

private:
  /// One POST with a JSON body, answering the response body. Throws
  /// std::runtime_error on a refused connection, a timeout or a status that is
  /// not 200.
  std::string post(const std::string &path, const std::string &body);

  /// The runner's base url without a trailing slash.
  std::string url_;
  /// The same url as `host:port`, which is what Simple-Web-Server's client takes.
  std::string host_port_;
  std::chrono::milliseconds timeout_;
};

} // namespace couchdogs
