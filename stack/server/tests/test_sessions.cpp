// Couchdogs' session layer (M6a Task 8): launch, announce, the client's pings,
// relaunch and cancel, with a fake runner, fake captures, fake encoders and real
// loopback UDP. Review focus 1 lives here: the handheld drops Wi-Fi and launches
// again while the old stream still runs.
//
// Ours, not copied: Wolf's session layer ran on its event bus and its own runner
// API (src/moonlight-server/sessions/moonlight.cpp at dfbcda0), so there is no
// upstream case to port.

#include <catch2/catch_test_macros.hpp>
#include <catch2/generators/catch_generators.hpp>

#include <array>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <filesystem>
#include <functional>
#include <future>
#include <iterator>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

#include <boost/json.hpp>
#include <server_http.hpp>

#include <runner_client.hpp>
#include <session_manager.hpp>
#include <sessions.hpp>
#include <stream.hpp>

#include "fake_stream.hpp"

using namespace std::chrono_literals;

namespace {

/// The runner without containers: it answers the screen the stream's fake capture
/// would connect to and records every call. A case can hold open_screen for one
/// device, the way a cold screen holds a launch inside the runner for up to 30 s.
class FakeRunner final : public couchdogs::RunnerClient {
public:
  struct Open {
    std::string device;
    int width = 0;
    int height = 0;
    int fps = 0;
    std::string name;
  };

  couchdogs::ScreenInfo open_screen(const std::string &device, int width, int height, int fps,
                                    const std::string &name) override {
    {
      std::lock_guard lock(mutex_);
      opens_.push_back({device, width, height, fps, name});
    }
    block_if_held(device);
    // Recorded after the hold: a case can tell open_screen's return from its
    // start, which is what dates a release against it.
    {
      std::lock_guard lock(mutex_);
      calls_.push_back("opened:" + device);
    }
    return {device, std::filesystem::path("/run/couchdogs-screens") / device / "run/pipewire-0"};
  }

  void release_screen(const std::string &device) override {
    std::lock_guard lock(mutex_);
    released_.push_back(device);
    calls_.push_back("released:" + device);
  }

  /// The screen the runner says the device's stream shows: unset is the
  /// runner's 404 (the device's own screen).
  std::optional<couchdogs::ScreenInfo> source(const std::string &device) override {
    std::lock_guard lock(mutex_);
    ++source_calls_;
    if (source_error_) {
      throw std::runtime_error("the runner is unreachable for /screens/" + device + "/source");
    }
    const auto it = sources_.find(device);
    if (it == sources_.end()) {
      return std::nullopt;
    }
    return it->second;
  }

  /// Makes the runner answer `screen` for the device (a join), or nothing.
  void set_source(const std::string &device, std::optional<couchdogs::ScreenInfo> screen) {
    std::lock_guard lock(mutex_);
    if (screen) {
      sources_[device] = *screen;
    } else {
      sources_.erase(device);
    }
  }

  /// Makes every source() call throw, like a runner that is down.
  void fail_sources(bool fail) {
    std::lock_guard lock(mutex_);
    source_error_ = fail;
  }

  int source_calls() const {
    std::lock_guard lock(mutex_);
    return source_calls_;
  }

  std::vector<Open> opens() const {
    std::lock_guard lock(mutex_);
    return opens_;
  }

  std::vector<std::string> released() const {
    std::lock_guard lock(mutex_);
    return released_;
  }

  /// The runner calls in the order they completed ("opened:<device>" after
  /// open_screen returned, "released:<device>" on release_screen).
  std::vector<std::string> calls() const {
    std::lock_guard lock(mutex_);
    return calls_;
  }

  /// Holds the next open_screen for `device` until release().
  void hold_open_of(const std::string &device) {
    std::lock_guard lock(mutex_);
    held_device_ = device;
    gate_open_ = false;
    blocked_ = false;
  }

  /// Whether a held open_screen has started, waiting up to `timeout`.
  bool wait_until_held(std::chrono::milliseconds timeout) {
    std::unique_lock lock(mutex_);
    return blocked_cv_.wait_for(lock, timeout, [&] { return blocked_; });
  }

  void release() {
    {
      std::lock_guard lock(mutex_);
      gate_open_ = true;
    }
    blocked_cv_.notify_all();
  }

private:
  void block_if_held(const std::string &device) {
    std::unique_lock lock(mutex_);
    if (device != held_device_ || gate_open_) {
      return;
    }
    blocked_ = true;
    blocked_cv_.notify_all();
    blocked_cv_.wait(lock, [&] { return gate_open_; });
  }

  mutable std::mutex mutex_;
  std::condition_variable blocked_cv_;
  std::vector<Open> opens_;
  std::vector<std::string> released_;
  std::vector<std::string> calls_;
  std::map<std::string, couchdogs::ScreenInfo> sources_;
  bool source_error_ = false;
  int source_calls_ = 0;
  std::string held_device_;
  bool blocked_ = false;
  bool gate_open_ = true;
};

/// A session layer with everything faked, on ephemeral UDP ports so the cases
/// cannot collide with a running server.
struct Manager {
  fake::Parts parts;
  FakeRunner runner;
  couchdogs::SessionManager sessions;

  /// `keepalive` is the screen keepalive interval; the default is the server's
  /// five minutes, far longer than a case runs.
  /// `source_poll` is how often the server asks the runner which screen a stream
  /// shows; the default is the server's second.
  explicit Manager(std::chrono::milliseconds keepalive = std::chrono::minutes(5),
                   std::chrono::milliseconds source_poll = std::chrono::seconds(1))
      : sessions(settings(keepalive, source_poll), runner, parts.factory()) {
    sessions.start();
  }

  static couchdogs::SessionManager::Settings settings(std::chrono::milliseconds keepalive,
                                                      std::chrono::milliseconds source_poll) {
    couchdogs::SessionManager::Settings settings;
    // Only the RTSP url uses the base port; the two UDP sockets get their own
    // ephemeral ports below, because a test must not need a fixed one.
    settings.base_port = 47000;
    settings.video_port = 0;
    settings.audio_port = 0;
    settings.render_node = "/dev/dri/renderD128";
    settings.screen_keepalive = keepalive;
    settings.source_poll = source_poll;
    return settings;
  }
};

/// Waits until `done()` holds, for the work the session layer does on its own
/// thread (the screen keepalive and the releases it runs).
bool wait_until(const std::function<bool()> &done, std::chrono::milliseconds timeout = 5s) {
  const auto deadline = std::chrono::steady_clock::now() + timeout;
  while (std::chrono::steady_clock::now() < deadline) {
    if (done()) {
      return true;
    }
    std::this_thread::sleep_for(5ms);
  }
  return done();
}

couchdogs::LaunchRequest launch_request(const std::string &device = "dtest") {
  couchdogs::LaunchRequest request;
  request.device = device;
  request.width = 1280;
  request.height = 720;
  request.fps = 30;
  request.aes_key.fill(0x11);
  request.aes_key_id = 7;
  request.audio_channels = 2;
  request.client_ip = "127.0.0.1";
  request.server_ip = "127.0.0.1";
  request.name = "Living room handheld";
  return request;
}

couchdogs::StreamConfig stream_config() {
  couchdogs::StreamConfig config;
  config.codec = couchdogs::Codec::H264;
  config.width = 1280;
  config.height = 720;
  config.fps = 30;
  config.bitrate_kbps = 1000;
  config.packet_size = 1392;
  config.audio_channels = 2;
  // One packet per frame keeps the cases readable; FEC has its own tests.
  config.fec_percentage = 0;
  config.min_fec_packets = 0;
  return config;
}

} // namespace

TEST_CASE("stream starts only after the ping", "[sessions]") {
  Manager manager;
  REQUIRE(manager.sessions.launch(launch_request()) == "rtsp://127.0.0.1:47021");
  // A launch alone opens the screen; the stream waits for the ANNOUNCE.
  CHECK_FALSE(manager.sessions.streaming("dtest"));
  REQUIRE(manager.runner.opens().size() == 1);
  CHECK(manager.runner.opens()[0].device == "dtest");
  CHECK(manager.runner.opens()[0].width == 1280);
  CHECK(manager.runner.opens()[0].height == 720);
  CHECK(manager.runner.opens()[0].fps == 30);
  CHECK(manager.runner.opens()[0].name == "Living room handheld");

  manager.sessions.announce("dtest", stream_config());
  REQUIRE(manager.sessions.streaming("dtest"));

  fake::ClientSocket client;
  CHECK_FALSE(fake::readable(client.socket, 300ms));

  // Wolf's legacy 4-byte ping: a client that has no payload. Exactly one stream
  // waits from this address, so it is matched (Wolf also matched the port).
  const std::array<std::uint8_t, 4> legacy{0, 0, 0, 0};
  client.send_to(legacy, manager.sessions.video_port());

  REQUIRE(fake::readable(client.socket, 2s));
  CHECK(fake::frame_type(fake::receive_datagram(client.socket)) == 2);
}

TEST_CASE("a launch for one device does not wait for another device's", "[sessions]") {
  Manager manager;
  manager.runner.hold_open_of("dslow");

  // Device A's launch sits inside the runner, as a cold screen start does for up
  // to 30 s.
  std::optional<std::string> slow_url;
  std::thread slow([&] { slow_url = manager.sessions.launch(launch_request("dslow")); });
  REQUIRE(manager.runner.wait_until_held(5s));

  // Device B launches meanwhile. A single lock for all launches would make this
  // wait for A, which is what one device's cold start must not do.
  std::promise<std::optional<std::string>> fast_done;
  std::thread fast([&] { fast_done.set_value(manager.sessions.launch(launch_request("dfast"))); });
  auto fast_url = fast_done.get_future();
  const bool launched = fast_url.wait_for(5s) == std::future_status::ready;

  // Release A whatever happened, so a failing case still joins both threads, then
  // report what B got.
  manager.runner.release();
  slow.join();
  fast.join();

  REQUIRE(launched);
  CHECK(fast_url.get() == "rtsp://127.0.0.1:47021");
  REQUIRE(slow_url.has_value());
  CHECK(*slow_url == "rtsp://127.0.0.1:47021");
}

TEST_CASE("cancel during a launch waits and then releases", "[sessions]") {
  Manager manager;
  manager.runner.hold_open_of("dtest");

  // The client is cold-starting its screen, as backing out of Moonlight does.
  std::thread launching([&] { (void)manager.sessions.launch(launch_request()); });
  REQUIRE(manager.runner.wait_until_held(5s));

  std::promise<void> cancelled;
  std::thread cancelling([&] {
    manager.sessions.cancel("dtest");
    cancelled.set_value();
  });
  auto cancel_done = cancelled.get_future();
  // The cancel waits for the launch's device lock, so it cannot be done while
  // open_screen is still held.
  CHECK(cancel_done.wait_for(200ms) == std::future_status::timeout);

  manager.runner.release();
  launching.join();
  cancelling.join();

  // The launch finished, then the cancel stopped that launch and released its
  // screen: nothing is left behind for a client that already left.
  CHECK_FALSE(manager.sessions.streaming("dtest"));
  CHECK_FALSE(manager.sessions.target_for_ip("127.0.0.1").has_value());
  CHECK(manager.runner.calls() == std::vector<std::string>{"opened:dtest", "released:dtest"});
}

TEST_CASE("a ping with the wrong payload starts nothing", "[sessions]") {
  Manager manager;
  manager.sessions.launch(launch_request());
  manager.sessions.announce("dtest", stream_config());

  const auto target = manager.sessions.target_for_ip("127.0.0.1");
  REQUIRE(target.has_value());

  fake::ClientSocket client;
  auto wrong = target->ping_payload;
  wrong.fill('A');
  if (wrong == target->ping_payload) {
    wrong.fill('B');
  }
  client.send_to(fake::payload_ping(wrong), manager.sessions.video_port());
  CHECK_FALSE(fake::readable(client.socket, 300ms));

  // The launch's own payload starts it, which is what SETUP handed the client.
  client.send_to(fake::payload_ping(target->ping_payload), manager.sessions.video_port());
  REQUIRE(fake::readable(client.socket, 2s));
  CHECK(fake::frame_type(fake::receive_datagram(client.socket)) == 2);
}

TEST_CASE("relaunch replaces the stream and keeps the screen", "[sessions]") {
  Manager manager;
  const auto request = launch_request();
  manager.sessions.launch(request);
  manager.sessions.announce("dtest", stream_config());

  const auto first = manager.sessions.target_for_ip("127.0.0.1");
  REQUIRE(first.has_value());

  // Let the first stream run against a client that is listening, so its silence
  // after the relaunch means it really ended.
  fake::ClientSocket client;
  client.send_to(fake::payload_ping(first->ping_payload), manager.sessions.video_port());
  REQUIRE(fake::readable(client.socket, 2s));
  CHECK(fake::frame_type(fake::receive_datagram(client.socket)) == 2);
  const auto captures_before = manager.parts.sources->load();

  // The handheld dropped Wi-Fi and launched again while the old stream still ran.
  REQUIRE(manager.sessions.launch(request) == "rtsp://127.0.0.1:47021");

  // The old stream ended before the new one exists. Its client gets no more
  // video; at 30 fps a still-running stream would send within a tick.
  while (fake::readable(client.socket, 50ms)) {
    (void)fake::receive_datagram(client.socket);
  }
  CHECK_FALSE(fake::readable(client.socket, 300ms));

  // The screen stayed open: the runner was asked for it again (and reuses the
  // running one, Task 10) and was not told to release it.
  CHECK_FALSE(manager.sessions.streaming("dtest"));
  REQUIRE(manager.runner.opens().size() == 2);
  CHECK(manager.runner.released().empty());

  // A new launch gets a fresh ping payload, so an old client's ping cannot start
  // the new stream.
  const auto second = manager.sessions.target_for_ip("127.0.0.1");
  REQUIRE(second.has_value());
  CHECK(second->ping_payload != first->ping_payload);

  manager.sessions.announce("dtest", stream_config());
  REQUIRE(manager.sessions.streaming("dtest"));
  // A new stream creates new captures (video and audio).
  CHECK(manager.parts.sources->load() == captures_before + 2);

  client.send_to(fake::payload_ping(first->ping_payload), manager.sessions.video_port());
  CHECK_FALSE(fake::readable(client.socket, 300ms));
  client.send_to(fake::payload_ping(second->ping_payload), manager.sessions.video_port());
  REQUIRE(fake::readable(client.socket, 2s));
  CHECK(fake::frame_type(fake::receive_datagram(client.socket)) == 2);
}

TEST_CASE("cancel stops the stream and releases the screen", "[sessions]") {
  Manager manager;
  manager.sessions.launch(launch_request());
  manager.sessions.announce("dtest", stream_config());

  const auto target = manager.sessions.target_for_ip("127.0.0.1");
  REQUIRE(target.has_value());
  fake::ClientSocket client;
  client.send_to(fake::payload_ping(target->ping_payload), manager.sessions.video_port());
  REQUIRE(fake::readable(client.socket, 2s));
  CHECK(fake::frame_type(fake::receive_datagram(client.socket)) == 2);

  manager.sessions.cancel("dtest");

  REQUIRE(manager.runner.released() == std::vector<std::string>{"dtest"});
  CHECK_FALSE(manager.sessions.streaming("dtest"));
  CHECK_FALSE(manager.sessions.target_for_ip("127.0.0.1").has_value());
  while (fake::readable(client.socket, 50ms)) {
    (void)fake::receive_datagram(client.socket);
  }
  CHECK_FALSE(fake::readable(client.socket, 300ms));
}

TEST_CASE("a device that leaves stops its stream and releases its screen", "[sessions]") {
  // Critical C1: a handheld that backs out of Moonlight (the default leave) or
  // loses Wi-Fi sends no TERMINATION packet, and Moonlight never sends one: its
  // control channel is simply disconnected. The stream must not keep encoding
  // for nobody on the household's shared GPU, and the screen must start its idle
  // timer.
  Manager manager;
  manager.sessions.launch(launch_request());
  manager.sessions.announce("dtest", stream_config());
  const auto target = manager.sessions.target_for_ip("127.0.0.1");
  REQUIRE(target.has_value());
  REQUIRE(manager.sessions.streaming("dtest"));

  fake::ClientSocket client;
  client.send_to(fake::payload_ping(target->ping_payload), manager.sessions.video_port());
  REQUIRE(fake::readable(client.socket, 2s));
  CHECK(fake::frame_type(fake::receive_datagram(client.socket)) == 2);

  manager.sessions.disconnected("dtest", target->connect_data);

  // Stopped before disconnected() returns: no more frames for a client nobody is
  // looking at.
  CHECK_FALSE(manager.sessions.streaming("dtest"));
  while (fake::readable(client.socket, 50ms)) {
    (void)fake::receive_datagram(client.socket);
  }
  CHECK_FALSE(fake::readable(client.socket, 300ms));
  REQUIRE(wait_until([&] { return !manager.runner.released().empty(); }));

  // The screen is released once, and the launch stays, so a /resume soon after
  // brings back the same screen (the runner's open_screen reuses it).
  CHECK(manager.sessions.target_for_ip("127.0.0.1").has_value());
  std::this_thread::sleep_for(300ms);
  CHECK(manager.runner.released() == std::vector<std::string>{"dtest"});

  // ENet reports a disconnect once per peer, and the client's own termination
  // packet may arrive too: neither releases the screen a second time.
  manager.sessions.disconnected("dtest", target->connect_data);
  std::this_thread::sleep_for(300ms);
  CHECK(manager.runner.released() == std::vector<std::string>{"dtest"});

  // The launch's screen comes back: a resume announces the same launch again.
  manager.sessions.announce("dtest", stream_config());
  REQUIRE(manager.sessions.streaming("dtest"));
}

TEST_CASE("the previous launch's disconnect releases nothing", "[sessions]") {
  // A relaunch ends the old peer, and that peer's disconnect arrives after the
  // new launch exists. Releasing then would stop the screen the new stream is
  // about to show (review focus 1: the app keeps running).
  Manager manager;
  const auto request = launch_request();
  manager.sessions.launch(request);
  const auto first = manager.sessions.target_for_ip("127.0.0.1");
  REQUIRE(first.has_value());
  manager.sessions.announce("dtest", stream_config());

  REQUIRE(manager.sessions.launch(request) == "rtsp://127.0.0.1:47021");
  const auto second = manager.sessions.target_for_ip("127.0.0.1");
  REQUIRE(second.has_value());
  CHECK(second->connect_data != first->connect_data);
  manager.sessions.announce("dtest", stream_config());

  manager.sessions.disconnected("dtest", first->connect_data);

  std::this_thread::sleep_for(300ms);
  CHECK(manager.runner.released().empty());
  CHECK(manager.sessions.streaming("dtest"));
}

TEST_CASE("a running stream keeps its screen alive", "[sessions]") {
  // Important I1: a runner restart finds a device screen in use and arms its
  // idle timer, and the device never calls /screens again because it is already
  // streaming. Thirty minutes later the runner would stop the game under the
  // player. The server re-asks for the screen while the stream runs, which pops
  // that deadline; it never stops the stream when the runner is unreachable.
  Manager manager(50ms);
  manager.sessions.launch(launch_request());
  manager.sessions.announce("dtest", stream_config());
  REQUIRE(manager.sessions.streaming("dtest"));

  REQUIRE(wait_until([&] { return manager.runner.opens().size() >= 3; }, 5s));
  // The same screen, at the size the launch asked for.
  const auto opens = manager.runner.opens();
  CHECK(opens.back().device == "dtest");
  CHECK(opens.back().width == 1280);
  CHECK(opens.back().height == 720);
  CHECK(opens.back().fps == 30);
  CHECK(opens.back().name == "Living room handheld");

  // A cancel ends the launch: no keepalive for a device nobody streams from.
  manager.sessions.cancel("dtest");
  const auto after_cancel = manager.runner.opens().size();
  std::this_thread::sleep_for(300ms);
  CHECK(manager.runner.opens().size() == after_cancel);
}

TEST_CASE("a stream that lost its screen asks the runner for it again", "[sessions]") {
  // ADR 0016: a GPU reset kills the device's Gamescope. The stream asks the
  // runner to open the screen again, which starts it again, instead of ending.
  Manager manager;
  manager.sessions.launch(launch_request());
  manager.sessions.announce("dtest", stream_config());
  const auto target = manager.sessions.target_for_ip("127.0.0.1");
  REQUIRE(target.has_value());
  fake::ClientSocket client;
  client.send_to(fake::payload_ping(target->ping_payload), manager.sessions.video_port());
  REQUIRE(fake::readable(client.socket, 2s));
  const auto opens = manager.runner.opens().size();

  manager.parts.lose_screen();
  REQUIRE(wait_until([&] { return manager.runner.opens().size() > opens; }));
  const auto again = manager.runner.opens().back();
  CHECK(again.device == "dtest");
  CHECK(again.width == 1280);
  CHECK(again.height == 720);
  CHECK(again.fps == 30);
  CHECK(again.name == "Living room handheld");
  CHECK(manager.sessions.streaming("dtest"));
  manager.sessions.cancel("dtest");
}

TEST_CASE("a device that leaves while its screen comes back is let go at once", "[sessions]") {
  // The leave arrives on the control channel's single thread: waiting there for
  // the runner (up to 35 s on a cold screen) would freeze every other device's
  // pads. The same goes for a cancel, which a Moonlight client waits on.
  const bool leave = GENERATE(true, false);
  INFO((leave ? "disconnected" : "cancel"));
  Manager manager;
  manager.sessions.launch(launch_request());
  manager.sessions.announce("dtest", stream_config());
  const auto target = manager.sessions.target_for_ip("127.0.0.1");
  REQUIRE(target.has_value());
  fake::ClientSocket client;
  client.send_to(fake::payload_ping(target->ping_payload), manager.sessions.video_port());
  REQUIRE(fake::readable(client.socket, 2s));

  manager.runner.hold_open_of("dtest");
  manager.parts.lose_screen();
  REQUIRE(manager.runner.wait_until_held(2s));

  // A backstop, so a stop that does wait fails this case instead of hanging it.
  std::jthread backstop([&] {
    std::this_thread::sleep_for(3s);
    manager.runner.release();
  });
  const auto started = std::chrono::steady_clock::now();
  if (leave) {
    manager.sessions.disconnected("dtest", target->connect_data);
  } else {
    manager.sessions.cancel("dtest");
  }
  CHECK(std::chrono::steady_clock::now() - started < 500ms);
  CHECK_FALSE(manager.sessions.streaming("dtest"));

  manager.runner.release();
  REQUIRE(wait_until([&] { return !manager.runner.released().empty(); }));
  backstop.join();
}

TEST_CASE("the keepalive stops after the device left", "[sessions]") {
  Manager manager(50ms);
  manager.sessions.launch(launch_request());
  manager.sessions.announce("dtest", stream_config());
  const auto target = manager.sessions.target_for_ip("127.0.0.1");
  REQUIRE(target.has_value());
  REQUIRE(wait_until([&] { return manager.runner.opens().size() >= 2; }, 5s));

  manager.sessions.disconnected("dtest", target->connect_data);
  REQUIRE(wait_until([&] { return !manager.runner.released().empty(); }));
  const auto after_leave = manager.runner.opens().size();
  std::this_thread::sleep_for(300ms);
  CHECK(manager.runner.opens().size() == after_leave);
}

TEST_CASE("the source poll moves a stream to the screen its device joined", "[sessions][switch]") {
  Manager manager(std::chrono::minutes(5), 30ms);
  // Tall enough for the "On the TV" marker to be readable at it (marker.hpp).
  manager.parts.frame_width = 640;
  manager.parts.frame_height = 360;
  manager.sessions.launch(launch_request());
  manager.sessions.announce("dtest", stream_config());
  const auto target = manager.sessions.target_for_ip("127.0.0.1");
  REQUIRE(target.has_value());
  fake::ClientSocket client;
  client.send_to(fake::payload_ping(target->ping_payload), manager.sessions.video_port());
  REQUIRE(fake::readable(client.socket, 2s));
  const std::filesystem::path own = "/run/couchdogs-screens/dtest/run/pipewire-0";
  const std::filesystem::path tv = "/run/couchdogs-tv/pipewire-0";
  REQUIRE(manager.parts.opened_sockets().back() == own);

  // Joined: the next poll captures the TV.
  manager.runner.set_source("dtest", couchdogs::ScreenInfo{"tv", tv});
  REQUIRE(wait_until([&] { return manager.parts.opened_sockets().back() == tv; }));

  // And the guest's picture is marked "On the TV" (marker.hpp): the pill in
  // the logo block's place top left (7 to 36 px down at 360p), past the glyph.
  const auto fill = std::array<std::uint8_t, 4>{0x20, 0x20, 0x20, 0x20};
  const auto marker = [&] {
    const auto picture = manager.parts.video->picture();
    return picture ? picture->pixel(60, 16) : fill;
  };
  REQUIRE(wait_until([&] { return marker() != fill; }));

  // A runner that errors leaves the stream on the TV.
  manager.runner.fail_sources(true);
  const auto opened = manager.parts.opened_sockets().size();
  const auto calls = manager.runner.source_calls();
  REQUIRE(wait_until([&] { return manager.runner.source_calls() >= calls + 3; }));
  CHECK(manager.parts.opened_sockets().size() == opened);
  CHECK(manager.sessions.streaming("dtest"));

  // Left (or a restarted runner that answers 404): back on its own screen, and
  // the marker is gone with it. Its own capture was parked, not closed, so no
  // new one is opened (stream.hpp, parked_video_).
  manager.runner.fail_sources(false);
  manager.runner.set_source("dtest", std::nullopt);
  REQUIRE(wait_until([&] { return marker() == fill; }));
  CHECK(manager.parts.opened_sockets().size() == opened);
  CHECK(manager.runner.opens().size() == 1);
  manager.sessions.cancel("dtest");
}

TEST_CASE("the source poll can be turned off", "[sessions][switch]") {
  Manager manager(std::chrono::minutes(5), 0ms);
  manager.sessions.launch(launch_request());
  manager.sessions.announce("dtest", stream_config());
  manager.runner.set_source("dtest", couchdogs::ScreenInfo{"tv", "/run/couchdogs-tv/pipewire-0"});
  std::this_thread::sleep_for(200ms);
  CHECK(manager.runner.source_calls() == 0);
  manager.sessions.cancel("dtest");
}

TEST_CASE("min_fec_packets 256 is clamped before the packetizer", "[sessions]") {
  Manager manager;
  manager.sessions.launch(launch_request());

  auto config = stream_config();
  // RTSP accepts up to 256, the packetizer refuses above 255: a client asking for
  // 256 must get a stream, not a 500.
  config.min_fec_packets = 256;
  REQUIRE_NOTHROW(manager.sessions.announce("dtest", config));

  const auto target = manager.sessions.target_for_ip("127.0.0.1");
  REQUIRE(target.has_value());
  fake::ClientSocket client;
  client.send_to(fake::payload_ping(target->ping_payload), manager.sessions.video_port());
  REQUIRE(fake::readable(client.socket, 2s));
  CHECK(fake::frame_type(fake::receive_datagram(client.socket)) == 2);
}

TEST_CASE("the runner client opens and releases a screen over HTTP", "[sessions]") {
  // A stand-in for Task 10's runner: the same two calls, answered with the same
  // JSON, on a loopback port.
  SimpleWeb::Server<SimpleWeb::HTTP> runner;
  runner.config.address = "127.0.0.1";
  runner.config.port = 0;
  runner.config.thread_pool_size = 1;

  std::mutex mutex;
  std::vector<std::string> paths;
  std::string open_body;
  runner.resource["^/screens$"]["POST"] = [&](auto response, auto request) {
    std::lock_guard lock(mutex);
    paths.push_back("POST /screens");
    open_body.assign(std::istreambuf_iterator<char>(request->content), {});
    response->write(SimpleWeb::StatusCode::success_ok,
                    R"({"screen":"dtest","pipewire":"/run/couchdogs-screens/dtest/run/pipewire-0"})",
                    {{"Content-Type", "application/json"}});
  };
  // M6c's source poll: dtest joined the TV, dgone is unknown (404), dbad errors.
  runner.resource["^/screens/([^/]+)/source$"]["GET"] = [&](auto response, auto request) {
    const auto device = request->path_match[1].str();
    if (device == "dtest") {
      response->write(SimpleWeb::StatusCode::success_ok,
                      R"({"screen":"tv","pipewire":"/run/couchdogs-tv/pipewire-0","front":"es-de"})",
                      {{"Content-Type", "application/json"}});
    } else if (device == "dgone") {
      response->write(SimpleWeb::StatusCode::client_error_not_found, R"({"error":"unknown screen"})");
    } else {
      response->write(SimpleWeb::StatusCode::server_error_internal_server_error, "{}");
    }
  };
  runner.resource["^/screens/([^/]+)/release$"]["POST"] = [&](auto response, auto request) {
    std::lock_guard lock(mutex);
    paths.push_back("POST /screens/" + request->path_match[1].str() + "/release");
    response->write(SimpleWeb::StatusCode::success_ok, R"({"released":true})");
  };

  std::promise<unsigned short> bound;
  std::thread serving([&runner, &bound] {
    runner.start([&bound](unsigned short port) { bound.set_value(port); });
  });
  // Ends the server and joins its thread however this case ends, so a failed
  // assertion reports the case instead of aborting the test binary.
  struct Guard {
    SimpleWeb::Server<SimpleWeb::HTTP> &server;
    std::thread &thread;
    ~Guard() {
      server.stop();
      if (thread.joinable()) {
        thread.join();
      }
    }
  } guard{runner, serving};

  auto port = bound.get_future();
  REQUIRE(port.wait_for(5s) == std::future_status::ready);

  couchdogs::HttpRunnerClient client("http://127.0.0.1:" + std::to_string(port.get()));
  std::optional<couchdogs::ScreenInfo> screen;
  std::string open_error;
  try {
    screen = client.open_screen("dtest", 1280, 720, 30, "Hand\"held\n<b>");
  } catch (const std::exception &error) {
    open_error = error.what();
  }
  INFO("open_screen failed: " << open_error);
  REQUIRE(screen.has_value());
  CHECK(screen->screen == "dtest");
  CHECK(screen->pipewire_socket == "/run/couchdogs-screens/dtest/run/pipewire-0");
  CHECK_FALSE(screen->app_front); // an answer without the optional field
  client.release_screen("dtest");

  const auto joined = client.source("dtest");
  REQUIRE(joined.has_value());
  CHECK(joined->screen == "tv");
  CHECK(joined->pipewire_socket == "/run/couchdogs-tv/pipewire-0");
  CHECK(joined->app_front); // ADR 0048: an app is in front of its own screen
  CHECK_FALSE(client.source("dgone").has_value());
  CHECK_THROWS_AS(client.source("dbad"), std::runtime_error);

  {
    std::lock_guard lock(mutex);
    REQUIRE(paths.size() == 2);
    CHECK(paths[0] == "POST /screens");
    CHECK(paths[1] == "POST /screens/dtest/release");
    const auto body = boost::json::parse(open_body);
    CHECK(body.at("device").as_string() == "dtest");
    CHECK(body.at("width").as_int64() == 1280);
    CHECK(body.at("height").as_int64() == 720);
    CHECK(body.at("fps").as_int64() == 30);
    // The paired client's name, escaped by the JSON writer.
    CHECK(body.at("name").as_string() == "Hand\"held\n<b>");
  }

  // No name (a pairing without one): the runner falls back to its own title.
  client.open_screen("dtest", 1280, 720, 30, "");
  {
    std::lock_guard lock(mutex);
    CHECK_FALSE(boost::json::parse(open_body).as_object().contains("name"));
  }
}
