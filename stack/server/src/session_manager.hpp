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
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <deque>
#include <filesystem>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <functional>
#include <span>
#include <string>
#include <thread>

#include <boost/asio/ip/udp.hpp>

#include <runner_client.hpp>
#include <rtsp.hpp>
#include <sessions.hpp>
#include <stream.hpp>

namespace couchdogs {

/// The serving side of Sessions: a launch asks the runner for the device's
/// screen, the ANNOUNCE builds the stream, and the client's pings start it.
///
/// It also owns screen lifetime: a device that leaves stops the session and the
/// session releases the screen, while a stream that runs asks the runner for its
/// screen again every few minutes so the runner's idle timer never stops a screen
/// somebody is playing on (see Settings::screen_keepalive).
///
/// Thread-safe: the HTTP, HTTPS, RTSP and ping threads all call in, plus its own
/// screen worker. Launches are serialised per device (the runner can take 30 s to
/// start a cold screen, and two streams for one device must never exist) and one
/// device's launch never waits for another's; everything else holds the member
/// lock only for map work.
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
    /// Which GPU API the encoder uses (GPU_VENDOR, ADR 0023).
    GpuBackend backend = GpuBackend::Vaapi;
    /// How often, while a device's stream runs, the server asks the runner for
    /// that device's screen again (Task 10's `/screens` is idempotent and clears
    /// the screen's idle deadline). The server owns screen lifetime: a device does
    /// not call /screens again while it streams, so after a runner restart the
    /// runner's own idle timer would stop a screen someone is playing on.
    /// Zero turns the keepalive off; the tests use a short interval.
    std::chrono::milliseconds screen_keepalive = std::chrono::minutes(5);
    /// How often, while a device's stream runs, the server asks the runner which
    /// screen that stream shows (M6c: the device's own, or the TV's once it
    /// joined), and swaps the capture when the answer changed. The runner owns
    /// joins; asking keeps a restarted server or runner in step within one poll.
    /// Zero turns the poll off.
    std::chrono::milliseconds source_poll = std::chrono::seconds(1);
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
  bool running(const std::string &device) override;
  /// Whether the device's launch has a working stream right now.
  bool streaming(const std::string &device);

  /// The launch from `client_ip` (normalised here): what RTSP's SETUP hands the
  /// client and its ANNOUNCE starts.
  std::optional<Rtsp::RtspTarget> target_for_ip(const std::string &client_ip) const;

  /// The callback for Rtsp (the socket's peer address arrives normalised).
  Rtsp::DeviceForIp device_for_ip();

  /// A complete ANNOUNCE for `device`: starts (or replaces) its stream. Throws
  /// when the device has no launch, which RTSP answers with 500.
  void announce(const std::string &device, const StreamConfig &config);

  /// What Task 9's control channel needs about a launched device: the key its
  /// client encrypted its input with, the stream to ask for an IDR, and the screen
  /// the stream shows now. `stream` is empty until the client's ANNOUNCE builds
  /// it.
  struct ControlTarget {
    std::string device;
    std::array<std::uint8_t, 16> aes_key{};
    std::shared_ptr<Stream> stream;
    /// The PipeWire socket of the screen the device watches: its own, or the one
    /// it joined (the source poll keeps it current). The input daemon's socket is
    /// beside it (ADR 0028), so this is what the channel's mouse, keyboard and
    /// touch datagrams travel to.
    std::filesystem::path screen_socket;
  };

  /// The launch whose Moonlight connect data is `connect_data`, or nothing. That
  /// data is generated per launch, so after a relaunch only the new launch
  /// matches.
  std::optional<ControlTarget> control_target(std::uint32_t connect_data) const;

  /// A hold on the device's own pads started (`down`) or ended: the stream that
  /// shows another screen grows the join ring into "Leave" while it lasts
  /// (marker.hpp, ADR 0033). Sent by padd over its server.sock, so the stream
  /// animates it locally; a device on its own screen ignores it, its own screen's
  /// overlay draws that Home progress instead.
  void set_hold(const std::string &device, bool down,
                std::chrono::milliseconds duration = std::chrono::milliseconds{1000});

  /// The join ring's menu on a joined device's stream (ADR 0033): an empty `item`
  /// opens it, "back", "leave", "close" or "dismiss" carries one out. Returns at once:
  /// the runner call runs on its own short-lived thread, because a launch or a
  /// screen update can hold the runner for up to 30 s and the control channel
  /// must keep serving every other device's input.
  void menu(const std::string &device, std::string item);

  /// The control channel's client is gone: ENet disconnected it, or it timed out,
  /// or it sent Moonlight's termination packet. A Moonlight client ends a session
  /// with a plain disconnect, so this is the usual way a stream ends.
  ///
  /// When `connect_data` is still the device's current launch, the stream stops
  /// and the screen is released (its idle timer starts) once. A release for a
  /// launch that is already gone, or for an older peer of a relaunch, does
  /// nothing: our own relaunch and cancel end the stream and must not let an old
  /// peer release the screen the new stream is about to use.
  ///
  /// The launch record stays, so a /resume soon after brings back the same screen
  /// (its launch re-opens it). Called from the control channel's single ENet
  /// thread, so it stops the stream without waiting for it and queues the wait
  /// and the runner call rather than blocking that thread: pads of every other
  /// device travel through it.
  void disconnected(const std::string &device, std::uint32_t connect_data);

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
    /// The paired client's name, passed on every open_screen.
    std::string name;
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
    /// The size and rate the client asked for, so the screen keepalive asks the
    /// runner for the same screen.
    int width = 0;
    int height = 0;
    int fps = 0;
    ScreenInfo screen;
    std::shared_ptr<Stream> stream;
    /// The PipeWire socket of the screen the stream shows now: `screen`'s, or the
    /// one a join switched it to (see poll_sources_once). The input daemon's
    /// socket sits in that screen's runtime dir (ADR 0028).
    std::filesystem::path screen_socket;
    /// The device left on the control channel and its screen was released. Set
    /// once: a disconnect and the client's termination packet both arrive for the
    /// same peer, and the screen is released once.
    bool left = false;
    /// The last keepalive failed, so a failing streak is logged once.
    bool keepalive_failed = false;
    /// The last source poll failed, so a failing streak is logged once.
    bool source_failed = false;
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

  /// Releases the device's screen through the runner, logging instead of throwing:
  /// the client is gone either way, and the runner's idle timer is the backstop.
  void release_screen(const std::string &device);

  /// The one thread that talks to the runner about screens the server already
  /// owns: the periodic keepalive (screen_keepalive) and the releases a
  /// disconnect queued. One thread, because both must not overlap with each other
  /// or with a launch for the same device (each takes the device's launch lock).
  void screen_worker();

  /// One keepalive pass: re-calls open_screen for every device whose stream runs.
  void keepalive_once();

  /// One source pass: asks the runner which screen every running stream shows
  /// and switches the streams whose answer changed. A runner that errors leaves
  /// the stream as it is.
  void poll_sources_once();

  /// Stops `stream` without waiting for it, and hands the wait to the screen
  /// worker. For callers that must answer at once: a stream recovering its
  /// screen can be inside a runner call for the runner client's whole timeout.
  void retire(std::shared_ptr<Stream> stream);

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

  /// The screen worker: its own thread, the streams it waits for (retire), and
  /// the queue of devices whose screen a disconnect released (deduplicated, so a
  /// device waits once). Streams first, so a release follows its stream's end.
  std::mutex worker_mutex_;
  std::condition_variable worker_cv_;
  bool worker_stop_ = false;
  std::deque<std::shared_ptr<Stream>> retired_streams_;
  std::deque<std::string> pending_releases_;
  std::thread worker_thread_;
};

} // namespace couchdogs
