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
#include <optional>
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
  /// Whether an app (not the shell) is in front of that screen: the runner's
  /// optional `front` field. A touch-only device on its own screen gets the
  /// touch menu's badge only while it is true (ADR 0048).
  bool app_front = false;
};

/// The runner's screen API, behind an interface so the session layer's tests run
/// without a runner or containers.
class RunnerClient {
public:
  virtual ~RunnerClient() = default;

  /// Opens the device's screen at the resolution and rate the client asked for,
  /// or reuses the one that is still running. `name` (the paired client's, may
  /// be empty) titles the screen on the TV; a reused screen keeps its first. A new screen takes up to 30 s to
  /// come up, so a real implementation waits longer than that. Throws
  /// std::runtime_error when the runner refuses or does not answer.
  virtual ScreenInfo open_screen(const std::string &device, int width, int height, int fps,
                                 const std::string &name) = 0;

  /// Releases the device's screen: the runner stops it once it has been idle for
  /// its own time (Task 10), so a relaunch can reuse it.
  virtual void release_screen(const std::string &device) = 0;

  /// Which screen the device's stream shows now (M6c: its own, or the TV's once
  /// it joined). Nullopt when the runner does not know the device's screen (a
  /// runner that restarted): the stream then shows the device's own screen.
  /// Throws std::runtime_error when the runner refuses or does not answer; the
  /// caller then leaves the stream as it is. The default is for runners and
  /// fakes without joins.
  virtual std::optional<ScreenInfo> source(const std::string & /*device*/) { return std::nullopt; }

  /// The join ring's menu on a joined device (ADR 0033): an empty `item` opens
  /// it, "back", "leave", "close" or "dismiss" carries one out. Throws
  /// std::runtime_error when the runner refuses or does not answer; the caller
  /// runs it off its own thread, so nobody waits for the screen work behind it.
  /// The default is for runners and fakes without joins.
  virtual void menu(const std::string & /*device*/, const std::string & /*item*/) {}
};

/// Talks to the runner over HTTP: `POST {url}/screens` with the device and its
/// size, `POST {url}/screens/<device>/release` and `GET
/// {url}/screens/<device>/source`.
class HttpRunnerClient final : public RunnerClient {
public:
  /// `url` is RUNNER_URL, for example `http://runner:8980`. The default timeout
  /// is above the 30 s a cold screen can take to start.
  /// `source_timeout` bounds the once-a-second source poll, so a runner that
  /// hangs holds up the server's screen worker for that long, not for `timeout`.
  explicit HttpRunnerClient(std::string url,
                            std::chrono::milliseconds timeout = std::chrono::seconds(35),
                            std::chrono::milliseconds source_timeout = std::chrono::seconds(2));

  ScreenInfo open_screen(const std::string &device, int width, int height, int fps,
                         const std::string &name) override;
  void release_screen(const std::string &device) override;
  std::optional<ScreenInfo> source(const std::string &device) override;
  void menu(const std::string &device, const std::string &item) override;

private:
  struct Answer {
    /// Simple-Web-Server's status line, for example "200 OK".
    std::string status;
    std::string body;
  };

  /// One request, answering the status and body. Throws std::runtime_error on a
  /// refused connection or a timeout.
  Answer request(const std::string &method, const std::string &path, const std::string &body,
                 std::chrono::milliseconds timeout);

  /// One POST with a JSON body, answering the response body. Throws
  /// std::runtime_error as request() does, and on a status that is not 200.
  std::string post(const std::string &path, const std::string &body,
                   std::chrono::milliseconds timeout);

  /// The runner's base url without a trailing slash.
  std::string url_;
  /// The same url as `host:port`, which is what Simple-Web-Server's client takes.
  std::string host_port_;
  std::chrono::milliseconds timeout_;
  std::chrono::milliseconds source_timeout_;
};

} // namespace couchdogs
