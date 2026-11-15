// Couchdogs' session layer (M6a Task 8): launches, streams, the client's pings,
// relaunch and cancel, joined together behind the Sessions interface Task 3's
// endpoints call.
//
// Ours, not copied: Wolf kept all of this in its event bus and immer atoms
// (src/moonlight-server/sessions/moonlight.cpp at dfbcda0), so a launch was a
// chain of events no single file could follow. Here one class owns the launches
// and the streams, which is what makes "a relaunch ends the old stream and keeps
// the screen" a line instead of an event-bus invariant.

#pragma once

#include <array>
#include <cstdint>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <functional>
#include <span>
#include <string>

#include <boost/asio/ip/udp.hpp>

#include <runner_client.hpp>
#include <rtsp.hpp>
#include <sessions.hpp>
#include <stream.hpp>

namespace couchdogs {

/// The serving side of Sessions: a launch asks the runner for the device's
/// screen, the ANNOUNCE builds the stream, and the client's pings start it.
///
/// Thread-safe: the HTTP, HTTPS, RTSP and ping threads all call in. Launches are
/// serialised per device (the runner can take 30 s to start a cold screen, and two
/// streams for one device must never exist) and one device's launch never waits for
/// another's; everything else holds the member lock only for map work.
class SessionManager final : public Sessions {
public:
  struct Settings {
    /// The server's base port: the RTSP url points at base + 21, and the UDP
    /// sockets bind base + 111 (video) and base + 211 (audio), Wolf's offsets.
    int base_port = 47989;
    /// Overrides for the two UDP ports. 0 lets the kernel choose, which the tests
    /// use so they cannot collide with a running server.
    std::optional<int> video_port;
    std::optional<int> audio_port;
    /// The node the screen's Gamescope publishes inside its PipeWire daemon.
    std::string screen_node = "gamescope";
    /// The GPU's DRM render node the encoder runs on.
    std::string render_node = "/dev/dri/renderD128";
  };

  SessionManager(Settings settings, RunnerClient &runner, StreamFactory factory);
  ~SessionManager() override;

  SessionManager(const SessionManager &) = delete;
  SessionManager &operator=(const SessionManager &) = delete;

  /// Binds both UDP ports (which the constructor already does) and starts reading
  /// pings. Throws when a port is taken.
  void start();

  /// Stops every stream and keeps every screen open: a server restart must leave
  /// the screens and the apps in them running, and Task 10's idle timer stops an
  /// unused screen later. Safe to call twice.
  void stop_all();

  // Sessions
  std::string launch(const LaunchRequest &request) override;
  void cancel(const std::string &device) override;
  bool streaming(const std::string &device) override;

  /// The launch from `client_ip` (normalised here): what RTSP's SETUP hands the
  /// client and its ANNOUNCE starts.
  std::optional<Rtsp::RtspTarget> target_for_ip(const std::string &client_ip) const;

  /// The callback for Rtsp (the socket's peer address arrives normalised).
  Rtsp::DeviceForIp device_for_ip();

  /// A complete ANNOUNCE for `device`: starts (or replaces) its stream. Throws
  /// when the device has no launch, which RTSP answers with 500.
  void announce(const std::string &device, const StreamConfig &config);

  /// What Task 9's control channel needs about a launched device: the key its
  /// client encrypted its input with, and the stream to ask for an IDR. `stream`
  /// is empty until the client's ANNOUNCE builds it.
  struct ControlTarget {
    std::string device;
    std::array<std::uint8_t, 16> aes_key{};
    std::shared_ptr<Stream> stream;
  };

  /// The launch whose Moonlight connect data is `connect_data`, or nothing. That
  /// data is generated per launch, so after a relaunch only the new launch
  /// matches.
  std::optional<ControlTarget> control_target(std::uint32_t connect_data) const;

  /// Ends the device's stream but keeps its launch and screen: the client said
  /// goodbye on the control channel, and a later ANNOUNCE of the same launch may
  /// start a new stream.
  void stop_stream(const std::string &device);

  /// Runs when a launch leaves the session layer (relaunch, cancel, stop_all) and
  /// its stream has stopped: the control channel ends that launch's client and
  /// releases the pads padd was given for it. Called without the member lock.
  /// Replaces the previous handler; nothing detaches it.
  using OnLaunchEnded = std::function<void(const std::string &device, std::uint32_t connect_data)>;
  void on_launch_ended(OnLaunchEnded handler);

  int video_port() const { return ports_.video_port(); }
  int audio_port() const { return ports_.audio_port(); }

private:
  /// One launch: the secrets Moonlight learns at SETUP, the screen the runner
  /// opened, and the stream once the client announced.
  struct Launch {
    std::string device;
    /// The client that launched, normalised. RTSP's target and the legacy 4-byte
    /// ping's fallback match on it.
    std::string client_ip;
    /// Moonlight echoes these 16 bytes in its UDP ping (Wolf's SS_PING payload).
    /// Printable ASCII only: they travel in an RTSP header value.
    std::array<std::uint8_t, 16> ping_payload{};
    /// Moonlight's ENet connect data (Task 9 matches the control channel on it).
    std::uint32_t connect_data = 0;
    std::array<std::uint8_t, 16> aes_key{};
    std::uint32_t aes_key_id = 0;
    ScreenInfo screen;
    std::shared_ptr<Stream> stream;
  };

  /// Removes and returns the device's launch, so its stream can be stopped
  /// without holding the lock.
  std::shared_ptr<Launch> take(const std::string &device);

  /// The lock that serialises launches for one device. One device's cold screen
  /// start must not hold up another device's launch (or the whole house waits for
  /// a 30 s runner call), while two launches for the same device must not overlap:
  /// the second one has to see the first one's stream stopped before it starts its
  /// own. Locks are kept per device for the process's life: a household has a
  /// handful of devices, and throwing one away while a launch still holds it would
  /// make two launches for one device overlap again.
  std::shared_ptr<std::mutex> launch_lock(const std::string &device);

  /// Matches a ping to a launch and hands it to that stream. Requires no lock
  /// when called (it takes the member lock itself).
  void on_ping(RtpChannel channel,
               const boost::asio::ip::udp::endpoint &sender,
               std::span<const std::uint8_t> payload);

  StreamSettings stream_settings(const Launch &launch, const StreamConfig &config) const;

  /// Tells the launch-ended handler that `launch` is over. Called after its stream
  /// has stopped, and without the member lock (the handler ends a control peer).
  void ended(const std::shared_ptr<Launch> &launch);

  Settings settings_;
  RunnerClient &runner_;
  StreamFactory factory_;
  RtpPorts ports_;

  /// Serialises launches per device (see launch_lock).
  std::mutex launch_locks_mutex_;
  std::map<std::string, std::shared_ptr<std::mutex>> launch_locks_;
  mutable std::mutex mutex_;
  std::map<std::string, std::shared_ptr<Launch>> launches_;
  /// Guards only the handler: it is copied out before it runs, so a handler that
  /// calls back into the session layer cannot deadlock.
  std::mutex handler_mutex_;
  OnLaunchEnded on_launch_ended_;
};

} // namespace couchdogs
