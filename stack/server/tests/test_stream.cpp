// Couchdogs' streams (M6a Task 8): what one stream does with the client's ping,
// its own threads and the pacer's ticks. Fake captures and encoders, loopback
// UDP, no GPU and no PipeWire (see fake_stream.hpp).
//
// Ours, not copied: Wolf's equivalent tests drove GStreamer pipelines, which ADR
// 0015 removes, so the cases are about the loop we wrote instead.

#include <catch2/catch_test_macros.hpp>

#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <functional>
#include <memory>
#include <random>
#include <string>
#include <thread>
#include <tuple>
#include <vector>

#include <stream.hpp>

#include "fake_stream.hpp"

using namespace std::chrono_literals;

namespace {

couchdogs::StreamSettings settings() {
  couchdogs::StreamSettings settings;
  settings.device = "dtest";
  settings.config.codec = couchdogs::Codec::H264;
  settings.config.width = 64;
  settings.config.height = 64;
  settings.config.fps = 30;
  settings.config.bitrate_kbps = 1000;
  settings.config.packet_size = 1392;
  // FEC off for these cases: one packet per frame, so the packet order is the
  // frame order and a case can say what the next datagram is.
  settings.config.fec_percentage = 0;
  settings.config.min_fec_packets = 0;
  settings.pipewire_socket = "/run/couchdogs-screens/dtest/run/pipewire-0";
  settings.screen_node = "gamescope";
  settings.render_node = "/dev/dri/renderD128";
  return settings;
}

/// A stream already asked for its first frame, with the first IDR datagram
/// consumed, so a case can look at what comes after it.
void require_first_idr(fake::ClientSocket &client) {
  REQUIRE(fake::readable(client.socket, 2s));
  CHECK(fake::frame_type(fake::receive_datagram(client.socket)) == 2);
}

/// A v2 notice frame with the menu's item boxes, the way overlay.py writes one
/// (notice_frame.hpp): a 2 x 2 red pill at the root's corner, then the items.
std::vector<std::uint8_t> menu_frame(
    int root_width, int root_height,
    const std::vector<std::tuple<std::string, int, int, int, int>> &items) {
  std::vector<std::uint8_t> out(couchdogs::kNoticeMagicV2, couchdogs::kNoticeMagicV2 + 8);
  const auto put32 = [&out](std::uint32_t value) {
    for (int i = 0; i < 4; ++i) {
      out.push_back(static_cast<std::uint8_t>(value >> (8 * i)));
    }
  };
  for (const std::uint32_t value : {static_cast<std::uint32_t>(root_width),
                                    static_cast<std::uint32_t>(root_height), 0u, 0u, 2u, 2u, 8u, 0u}) {
    put32(value);
  }
  for (int i = 0; i < 2; ++i) { // two rows of stride 8: 2 x 2 BGRA pixels
    out.insert(out.end(), {0, 0, 255, 255, 0, 0, 255, 255});
  }
  put32(static_cast<std::uint32_t>(items.size()));
  for (const auto &[id, x, y, width, height] : items) {
    std::array<std::uint8_t, 16> raw{};
    std::copy_n(id.begin(), std::min<std::size_t>(id.size(), raw.size()), raw.begin());
    out.insert(out.end(), raw.begin(), raw.end());
    for (const std::uint32_t value : {static_cast<std::uint32_t>(x), static_cast<std::uint32_t>(y),
                                      static_cast<std::uint32_t>(width),
                                      static_cast<std::uint32_t>(height)}) {
      put32(value);
    }
  }
  return out;
}

std::filesystem::path temp_run() {
  std::random_device random;
  const auto run = std::filesystem::temp_directory_path() / ("couchdogs-tap-" + std::to_string(random()));
  std::filesystem::create_directories(run);
  return run;
}

void write_notice(const std::filesystem::path &run, const std::vector<std::uint8_t> &bytes) {
  std::ofstream out(run / "next", std::ios::binary);
  out.write(reinterpret_cast<const char *>(bytes.data()), static_cast<std::streamsize>(bytes.size()));
  out.close();
  std::filesystem::rename(run / "next", run / couchdogs::kNoticeFileName);
}

} // namespace

TEST_CASE("a stream waits for its video ping and sends an IDR first", "[stream]") {
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  couchdogs::Stream stream(settings(), ports, parts.factory());
  fake::ClientSocket client;

  stream.start();
  // Nothing before the ping: Moonlight is not listening on the RTP port when it
  // SETUPs, it pings first (Wolf started its pipeline on the same ping).
  CHECK_FALSE(fake::readable(client.socket, 300ms));
  CHECK(parts.video->calls() == 0);

  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());

  require_first_idr(client);
  REQUIRE(parts.video->wait_for_calls(1, 2s));
  // The first frame after the ping is the IDR: a decoder that joins mid-stream
  // has no reference picture otherwise.
  CHECK(parts.video->first_force_idr());
  stream.stop();

  // After the stop the pacer's loop is gone, so the capture is not asked again.
  const auto calls = parts.latest->load();
  std::this_thread::sleep_for(100ms);
  CHECK(parts.latest->load() == calls);
}

TEST_CASE("a stopped stream sends nothing more", "[stream]") {
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  couchdogs::Stream stream(settings(), ports, parts.factory());
  fake::ClientSocket client;

  stream.start();
  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());
  require_first_idr(client);

  stream.stop();
  // What was already in the socket is a run in progress's last datagrams; after
  // them the stream must be silent, which at 30 fps is visible within a tick.
  while (fake::readable(client.socket, 50ms)) {
    (void)fake::receive_datagram(client.socket);
  }
  CHECK_FALSE(fake::readable(client.socket, 300ms));
}

TEST_CASE("request_idr makes the next frame an IDR", "[stream]") {
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  couchdogs::Stream stream(settings(), ports, parts.factory());
  fake::ClientSocket client;

  stream.start();
  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());
  require_first_idr(client);

  // Frames are one packet each here, so the next one is a P frame.
  REQUIRE(fake::readable(client.socket, 2s));
  CHECK(fake::frame_type(fake::receive_datagram(client.socket)) == 1);

  // What the control channel will do when a client's decoder lost the picture
  // (Wolf's IDRRequestEvent).
  const auto before = parts.video->calls();
  stream.request_idr();

  bool saw_idr = false;
  const auto deadline = std::chrono::steady_clock::now() + 2s;
  while (!saw_idr && std::chrono::steady_clock::now() < deadline) {
    if (!fake::readable(client.socket, 100ms)) {
      continue;
    }
    saw_idr = fake::frame_type(fake::receive_datagram(client.socket)) == 2;
  }
  CHECK(saw_idr);
  CHECK(parts.video->calls() > before);
  stream.stop();
}

// GPU reset survival (ADR 0016): a lost encoder or screen costs the client some
// picture, not its stream.

namespace {

couchdogs::StreamSettings recovering_settings(std::shared_ptr<std::atomic<int>> reopens) {
  auto s = settings();
  s.recovery.retry_delay = 20ms;
  s.recovery.max_encoder_failures = 3;
  s.recovery.screen_give_up = 500ms;
  s.reopen_screen = [reopens = std::move(reopens)] { reopens->fetch_add(1); };
  return s;
}

bool wait_until(const std::function<bool()> &done, std::chrono::milliseconds timeout) {
  const auto deadline = std::chrono::steady_clock::now() + timeout;
  while (std::chrono::steady_clock::now() < deadline) {
    if (done()) {
      return true;
    }
    std::this_thread::sleep_for(5ms);
  }
  return done();
}

} // namespace

TEST_CASE("a failed encoder is built again and the next frame is an IDR", "[stream][recovery]") {
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  auto reopens = std::make_shared<std::atomic<int>>(0);
  couchdogs::Stream stream(recovering_settings(reopens), ports, parts.factory());
  fake::ClientSocket client;

  stream.start();
  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());
  require_first_idr(client);
  REQUIRE(parts.video->wait_for_calls(3, 2s));

  // Two encodes fail in a row (the helper died on a GPU reset, then again while
  // the GPU was still coming back): under the limit of three.
  const auto before = parts.video->calls();
  parts.failing_encodes->store(2);
  REQUIRE(wait_until([&] { return parts.encoders->load() >= 3; }, 2s));
  REQUIRE(parts.video->wait_for_idr_after(before, 2s));
  REQUIRE(parts.video->wait_for_calls(before + 3, 2s));
  CHECK_FALSE(stream.failed());
  // An encoder problem is not a screen problem.
  CHECK(reopens->load() == 0);
  stream.stop();
}

TEST_CASE("an encoder that keeps failing ends the stream", "[stream][recovery]") {
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  auto reopens = std::make_shared<std::atomic<int>>(0);
  couchdogs::Stream stream(recovering_settings(reopens), ports, parts.factory());
  fake::ClientSocket client;

  stream.start();
  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());
  require_first_idr(client);

  parts.failing_encodes->store(1);
  parts.failing_encoder_builds->store(100);
  CHECK(wait_until([&] { return stream.failed(); }, 2s));
  stream.stop();
}

TEST_CASE("a lost screen is opened again and the stream goes on", "[stream][recovery]") {
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  auto reopens = std::make_shared<std::atomic<int>>(0);
  couchdogs::Stream stream(recovering_settings(reopens), ports, parts.factory());
  fake::ClientSocket client;

  stream.start();
  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());
  require_first_idr(client);
  REQUIRE(parts.video->wait_for_calls(2, 2s));
  const auto sources = parts.sources->load();
  const auto before = parts.video->calls();

  // Gamescope died with the GPU: its PipeWire daemon went away, the first two
  // tries to reach the new one find nothing yet.
  parts.refused_sources->store(2);
  parts.lose_screen();

  REQUIRE(wait_until([&] { return parts.sources->load() >= sources + 2; }, 2s));
  CHECK(reopens->load() >= 3);
  // The new capture starts with an IDR: a restarted screen may come back at
  // another size.
  REQUIRE(parts.video->wait_for_idr_after(before, 2s));
  const auto calls = parts.video->calls();
  REQUIRE(parts.video->wait_for_calls(calls + 3, 2s));
  CHECK_FALSE(stream.failed());
  stream.stop();
}

TEST_CASE("a screen that never comes back ends the stream", "[stream][recovery]") {
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  auto reopens = std::make_shared<std::atomic<int>>(0);
  couchdogs::Stream stream(recovering_settings(reopens), ports, parts.factory());
  fake::ClientSocket client;

  stream.start();
  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());
  require_first_idr(client);

  parts.refused_sources->store(1000);
  parts.lose_screen();
  CHECK(wait_until([&] { return stream.failed(); }, 2s));
  stream.stop();
}

TEST_CASE("stop does not wait for a screen that is coming back", "[stream][recovery]") {
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  auto reopens = std::make_shared<std::atomic<int>>(0);
  auto s = recovering_settings(reopens);
  s.recovery.retry_delay = 5s;
  s.recovery.screen_give_up = 60s;
  couchdogs::Stream stream(s, ports, parts.factory());
  fake::ClientSocket client;

  stream.start();
  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());
  require_first_idr(client);

  parts.refused_sources->store(1000);
  parts.lose_screen();
  REQUIRE(wait_until([&] { return reopens->load() >= 1; }, 2s));

  const auto started = std::chrono::steady_clock::now();
  stream.stop();
  CHECK(std::chrono::steady_clock::now() - started < 1s);
}

TEST_CASE("a second lost screen is opened again too", "[stream][recovery]") {
  // The audio worker of a client that never sent an audio ping never takes the
  // capture a recovery leaves for it. That must not stop a later loss from being
  // recovered, or a second GPU reset freezes the picture for good.
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  auto reopens = std::make_shared<std::atomic<int>>(0);
  couchdogs::Stream stream(recovering_settings(reopens), ports, parts.factory());
  fake::ClientSocket client;

  stream.start();
  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());
  require_first_idr(client);

  for (int loss = 1; loss <= 2; ++loss) {
    INFO("loss " << loss);
    const auto sources = parts.sources->load();
    const auto before = parts.video->calls();
    parts.lose_screen();
    REQUIRE(wait_until([&] { return parts.sources->load() >= sources + 2; }, 2s));
    REQUIRE(parts.video->wait_for_idr_after(before, 2s));
    CHECK(reopens->load() == loss);
  }
  CHECK_FALSE(stream.failed());
  stream.stop();
}

// M6c: a device that joins the TV sees the TV's screen. The session layer tells
// the stream to capture another screen's PipeWire socket; the client stays
// connected and gets an IDR from the new screen.

TEST_CASE("switch_source captures the new screen and starts it with an IDR", "[stream][switch]") {
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  auto reopens = std::make_shared<std::atomic<int>>(0);
  auto s = recovering_settings(reopens);
  s.pipewire_socket = "/run/couchdogs-screens/dtest/run/pipewire-0";
  couchdogs::Stream stream(s, ports, parts.factory());
  fake::ClientSocket client;

  stream.start();
  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());
  require_first_idr(client);
  REQUIRE(parts.video->wait_for_calls(2, 2s));
  const auto before = parts.video->calls();

  CHECK(stream.switch_source("/run/couchdogs-tv/pipewire-0"));
  REQUIRE(parts.video->wait_for_idr_after(before, 2s));
  CHECK(parts.opened_sockets().back() == "/run/couchdogs-tv/pipewire-0");
  // The same screen again changes nothing.
  const auto sources = parts.sources->load();
  CHECK_FALSE(stream.switch_source("/run/couchdogs-tv/pipewire-0"));
  CHECK(parts.sources->load() == sources);
  // Back home reuses the capture parked when the stream left (no new one), and
  // the client still gets an IDR.
  const auto opened = parts.opened_sockets().size();
  const auto away = parts.video->calls();
  CHECK(stream.switch_source("/run/couchdogs-screens/dtest/run/pipewire-0"));
  REQUIRE(parts.video->wait_for_idr_after(away, 2s));
  CHECK(parts.opened_sockets().size() == opened);
  CHECK(reopens->load() == 0);
  CHECK_FALSE(stream.failed());
  stream.stop();
}

TEST_CASE("a home capture lost while the stream was away is opened again on return", "[stream][switch]") {
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  auto reopens = std::make_shared<std::atomic<int>>(0);
  auto s = recovering_settings(reopens);
  s.pipewire_socket = "/run/couchdogs-screens/dtest/run/pipewire-0";
  couchdogs::Stream stream(s, ports, parts.factory());
  fake::ClientSocket client;

  stream.start();
  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());
  require_first_idr(client);
  const auto before = parts.video->calls();
  REQUIRE(stream.switch_source("/run/couchdogs-tv/pipewire-0"));
  REQUIRE(parts.video->wait_for_idr_after(before, 2s));

  // The device's screen restarted while the stream showed the TV: the parked
  // capture of it is lost (the first two flags are the home captures).
  {
    std::lock_guard lock(parts.lost_mutex);
    parts.lost_flags[0]->store(true);
    parts.lost_flags[1]->store(true);
  }
  const auto opened = parts.opened_sockets().size();
  const auto away = parts.video->calls();
  CHECK(stream.switch_source("/run/couchdogs-screens/dtest/run/pipewire-0"));
  REQUIRE(parts.video->wait_for_idr_after(away, 2s));
  CHECK(parts.opened_sockets().size() == opened + 1);
  CHECK(parts.opened_sockets().back() == "/run/couchdogs-screens/dtest/run/pipewire-0");
  // The lost parked capture never started a recovery: it was not on screen.
  CHECK(reopens->load() == 0);
  CHECK_FALSE(stream.failed());
  stream.stop();
}

TEST_CASE("a switch to an unreachable screen keeps the current one", "[stream][switch]") {
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  auto reopens = std::make_shared<std::atomic<int>>(0);
  couchdogs::Stream stream(recovering_settings(reopens), ports, parts.factory());
  fake::ClientSocket client;

  stream.start();
  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());
  require_first_idr(client);

  parts.refused_sources->store(1);
  CHECK_THROWS(stream.switch_source("/run/couchdogs-tv/pipewire-0"));
  const auto calls = parts.video->calls();
  REQUIRE(parts.video->wait_for_calls(calls + 3, 2s));
  // The next poll tries again.
  CHECK(stream.switch_source("/run/couchdogs-tv/pipewire-0"));
  CHECK_FALSE(stream.failed());
  stream.stop();
}

TEST_CASE("a screen lost after a switch is recovered on the switched screen", "[stream][switch]") {
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  auto reopens = std::make_shared<std::atomic<int>>(0);
  couchdogs::Stream stream(recovering_settings(reopens), ports, parts.factory());
  fake::ClientSocket client;

  stream.start();
  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());
  require_first_idr(client);
  REQUIRE(stream.switch_source("/run/couchdogs-tv/pipewire-0"));
  const auto before = parts.video->calls();
  REQUIRE(parts.video->wait_for_idr_after(before, 2s));

  const auto sources = parts.sources->load();
  parts.lose_screen();
  REQUIRE(wait_until([&] { return parts.sources->load() >= sources + 2; }, 2s));
  CHECK(parts.opened_sockets().back() == "/run/couchdogs-tv/pipewire-0");
  CHECK_FALSE(stream.failed());
  stream.stop();
}

TEST_CASE("a stream on the TV marks its frames and its own screen does not", "[stream][marker]") {
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  // A frame tall enough for the marker to be readable at it: 360p draws the pill
  // 244 x 36 from the corner (marker.hpp scales the 1080p art).
  parts.frame_width = 640;
  parts.frame_height = 360;
  couchdogs::StreamSettings stream_settings = settings();
  couchdogs::Stream stream(stream_settings, ports, parts.factory());
  fake::ClientSocket client;

  stream.start();
  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());
  require_first_idr(client);
  REQUIRE(parts.video->wait_for_calls(2, 2s));
  // Its own screen: the captured picture, byte for byte.
  const auto fill = std::array<std::uint8_t, 4>{0x20, 0x20, 0x20, 0x20};
  CHECK_FALSE(stream.on_tv());
  REQUIRE(parts.video->picture().has_value());
  CHECK(parts.video->picture()->pixel(60, 12) == fill);

  // Joined the TV: the pill, in the logo block's place top left. The TV's
  // own notices are not in its capture (ADR 0036), so the first row is free.
  const auto before = parts.video->calls();
  CHECK(stream.switch_source("/run/couchdogs-tv/pipewire-0", true, true));
  CHECK(stream.on_tv());
  REQUIRE(parts.video->wait_for_calls(before + 3, 2s));
  const auto joined = parts.video->picture();
  REQUIRE(joined.has_value());
  // (60, 12) is inside the pill, past the glyph, above the words.
  CHECK(joined->pixel(60, 12) != fill);
  CHECK(joined->pixel(60, 40) == fill); // below the pill: the picture
  // Outside the pill the picture is the capture's: the marker is drawn into the
  // guest's stream only, never into the screen.
  CHECK(joined->pixel(600, 300) == fill);
  CHECK(joined->pixel(2, 2) == fill); // above the block

  // Back on its own screen: nothing drawn again, the frame is the capture's.
  const auto second = parts.video->calls();
  CHECK(stream.switch_source("/run/couchdogs-screens/dtest/run/pipewire-0", false));
  CHECK_FALSE(stream.on_tv());
  REQUIRE(parts.video->wait_for_calls(second + 3, 2s));
  CHECK(parts.video->picture()->pixel(60, 12) == fill);
  CHECK_FALSE(stream.failed());
  stream.stop();
}

TEST_CASE("the marker's pill becomes the glyph after its words' time", "[stream][marker]") {
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  parts.frame_width = 640;
  parts.frame_height = 360;
  couchdogs::StreamSettings stream_settings = settings();
  // A second would make the case slow; the server's own default is kMarkerWords.
  stream_settings.marker_words = 200ms;
  couchdogs::Stream stream(stream_settings, ports, parts.factory());
  fake::ClientSocket client;

  stream.start();
  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());
  require_first_idr(client);
  CHECK(stream.switch_source("/run/couchdogs-tv/pipewire-0", true, true));
  REQUIRE(parts.video->wait_for_calls(2, 2s));
  const auto fill = std::array<std::uint8_t, 4>{0x20, 0x20, 0x20, 0x20};
  // The pill: above its words is marked, and the ring's circle too.
  REQUIRE(parts.video->picture().has_value());
  CHECK(parts.video->picture()->pixel(60, 12) != fill);
  // Inside the badge's circle (centre 19, 22 at 360p, radius 8): its charcoal.
  CHECK(parts.video->picture()->pixel(20, 22) != fill);

  std::this_thread::sleep_for(300ms);
  const auto before = parts.video->calls();
  REQUIRE(parts.video->wait_for_calls(before + 2, 2s));
  // The ring alone: the rest of the block is the picture again, the badge stays.
  REQUIRE(parts.video->picture().has_value());
  CHECK(parts.video->picture()->pixel(60, 12) == fill);
  // A 48 px badge at 1080p is 16 px across at 360p: x = 8 is the picture again.
  CHECK(parts.video->picture()->pixel(8, 21) == fill);
  CHECK(parts.video->picture()->pixel(20, 22) != fill);
  CHECK_FALSE(stream.failed());
  stream.stop();
}

TEST_CASE("a touch-only device's own screen shows the menu badge and hides it for a pad",
          "[stream][marker]") {
  // ADR 0048: not joined, no pad, an app in front: "Menu" then the bars, and a
  // tap opens the menu. A pad arriving hides it; a pad leaving brings it back.
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  parts.frame_width = 640;
  parts.frame_height = 360;
  couchdogs::StreamSettings stream_settings = settings();
  stream_settings.marker_words = 200ms;
  const auto own = stream_settings.pipewire_socket;
  couchdogs::Stream stream(stream_settings, ports, parts.factory());
  fake::ClientSocket client;

  stream.start();
  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());
  require_first_idr(client);
  REQUIRE(parts.video->wait_for_calls(2, 2s));
  const auto fill = std::array<std::uint8_t, 4>{0x20, 0x20, 0x20, 0x20};
  // Its own home: no badge, and a tap is the home page's.
  REQUIRE(parts.video->picture().has_value());
  CHECK(parts.video->picture()->pixel(60, 12) == fill);
  CHECK(stream.tap_at(0.01, 0.01).kind == couchdogs::Tap::Kind::pass);

  // An app in front: the words pill first.
  auto calls = parts.video->calls();
  stream.switch_source(own, false, false, true);
  REQUIRE(parts.video->wait_for_calls(calls + 2, 2s));
  REQUIRE(parts.video->picture().has_value());
  CHECK(parts.video->picture()->pixel(60, 12) != fill);
  CHECK(stream.tap_at(0.01, 0.01).kind == couchdogs::Tap::Kind::open_menu);

  // After the words, the badge alone: the block is the picture again, the bars
  // stay where the join ring's hole would be.
  std::this_thread::sleep_for(300ms);
  calls = parts.video->calls();
  REQUIRE(parts.video->wait_for_calls(calls + 2, 2s));
  REQUIRE(parts.video->picture().has_value());
  CHECK(parts.video->picture()->pixel(60, 12) == fill);
  CHECK(parts.video->picture()->pixel(20, 22) != fill);

  // A pad arrives: the badge goes, and a tap is the app's again.
  calls = parts.video->calls();
  stream.set_pad(0, true);
  REQUIRE(parts.video->wait_for_calls(calls + 2, 2s));
  CHECK(parts.video->picture()->pixel(20, 22) == fill);
  CHECK(stream.tap_at(0.01, 0.01).kind == couchdogs::Tap::Kind::pass);

  // The pad leaves: the badge comes back, words and all.
  calls = parts.video->calls();
  stream.set_pad(0, false);
  REQUIRE(parts.video->wait_for_calls(calls + 2, 2s));
  CHECK(parts.video->picture()->pixel(60, 12) != fill);
  CHECK(stream.tap_at(0.01, 0.01).kind == couchdogs::Tap::Kind::open_menu);

  // Its home comes back in front: nothing to leave, so no badge.
  calls = parts.video->calls();
  stream.switch_source(own, false, false, false);
  REQUIRE(parts.video->wait_for_calls(calls + 2, 2s));
  CHECK(parts.video->picture()->pixel(60, 12) == fill);
  CHECK(stream.tap_at(0.01, 0.01).kind == couchdogs::Tap::Kind::pass);
  CHECK_FALSE(stream.failed());
  stream.stop();
}

TEST_CASE("a hold grows the join ring into Leave in the guest's stream", "[stream][marker]") {
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  parts.frame_width = 640;
  parts.frame_height = 360;
  couchdogs::StreamSettings stream_settings = settings();
  stream_settings.marker_words = 0ms; // straight to the ring, no words to wait for
  couchdogs::Stream stream(stream_settings, ports, parts.factory());
  fake::ClientSocket client;

  stream.start();
  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());
  require_first_idr(client);
  CHECK(stream.switch_source("/run/couchdogs-tv/pipewire-0", true, true));
  REQUIRE(parts.video->wait_for_calls(3, 2s));
  const auto fill = std::array<std::uint8_t, 4>{0x20, 0x20, 0x20, 0x20};
  // The ring alone ends at x = 27 at 360p (a 48 px badge): x = 40 is past it,
  // in the picture.
  REQUIRE(parts.video->picture().has_value());
  CHECK(parts.video->picture()->pixel(40, 12) == fill);

  // The hold started: the ring grows into the "Leave" pill, drawn locally from
  // one message (the stream picks a frame by the clock).
  stream.set_leave_hold(true, 500ms);
  // Long enough into the hold for the pill to have grown past x = 40 (the
  // ring alone ends at x = 27 at 360p).
  const auto before = parts.video->calls();
  REQUIRE(parts.video->wait_for_calls(before + 15, 2s));
  CHECK(parts.video->picture()->pixel(40, 12) != fill);
  CHECK(parts.video->picture()->pixel(2, 2) == fill); // never on the screen itself

  // Let go before the action: the ring is back at once.
  stream.set_leave_hold(false, 500ms);
  const auto after = parts.video->calls();
  REQUIRE(parts.video->wait_for_calls(after + 3, 2s));
  CHECK(parts.video->picture()->pixel(40, 12) == fill);

  // A hold whose cancel never comes (padd restarted mid-hold) ends by itself
  // a second past its duration, instead of leaving "Leave" on the picture.
  stream.set_leave_hold(true, 100ms);
  std::this_thread::sleep_for(1300ms);
  const auto lost = parts.video->calls();
  REQUIRE(parts.video->wait_for_calls(lost + 3, 2s));
  CHECK(parts.video->picture()->pixel(40, 12) == fill);
  CHECK_FALSE(stream.failed());
  stream.stop();
}

TEST_CASE("a still picture is marked once, not again on every repeated frame", "[stream][marker]") {
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  parts.frame_width = 640;
  parts.frame_height = 360;
  couchdogs::Stream stream(settings(), ports, parts.factory());
  fake::ClientSocket client;

  stream.start();
  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());
  require_first_idr(client);
  CHECK(stream.switch_source("/run/couchdogs-tv/pipewire-0", true, true));
  const auto before = parts.video->calls();
  REQUIRE(parts.video->wait_for_calls(before + 5, 2s));

  const auto first = parts.video->picture(before + 1);
  const auto later = parts.video->picture();
  REQUIRE(first.has_value());
  REQUIRE(later.has_value());
  // The fake capture publishes one frame, so the pacer repeats the same buffer:
  // the marked copy is built once and handed over again, not copied and blended
  // 30 times a second (which would also darken the translucent pill).
  CHECK(first->data.get() == later->data.get());
  CHECK(first->pixel(60, 12) == later->pixel(60, 12));
  CHECK(later->pixel(60, 12) != std::array<std::uint8_t, 4>{0x20, 0x20, 0x20, 0x20});
  stream.stop();
}

TEST_CASE("the device's own notices are drawn into its stream from its screen's frame file", "[stream][notice]") {
  // ADR 0036: a device screen's overlay maps no window (a guest watching that
  // screen must not read its notices) and writes the pill to a file instead.
  std::random_device random;
  const auto run = std::filesystem::temp_directory_path() / ("couchdogs-run-" + std::to_string(random()));
  std::filesystem::create_directories(run);
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  parts.frame_width = 640;
  parts.frame_height = 360;
  auto stream_settings = settings();
  stream_settings.pipewire_socket = run / "pipewire-0";
  couchdogs::Stream stream(stream_settings, ports, parts.factory());
  fake::ClientSocket client;
  const auto fill = std::array<std::uint8_t, 4>{0x20, 0x20, 0x20, 0x20};

  stream.start();
  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());
  require_first_idr(client);
  REQUIRE(parts.video->wait_for_calls(2, 2s));
  CHECK(parts.video->picture()->pixel(20, 10) == fill);

  // A 20 x 10 opaque red pill at (10, 5) on a 1280 x 720 root: half that in
  // the 640 x 360 capture, at (5, 2).
  std::vector<std::uint8_t> bytes(couchdogs::kNoticeMagic, couchdogs::kNoticeMagic + 8);
  for (const std::uint32_t value : {1280u, 720u, 10u, 5u, 20u, 10u, 80u, 0u}) {
    for (int i = 0; i < 4; ++i) {
      bytes.push_back(static_cast<std::uint8_t>(value >> (8 * i)));
    }
  }
  for (int i = 0; i < 20 * 10; ++i) {
    bytes.insert(bytes.end(), {0, 0, 255, 255});
  }
  const auto file = run / couchdogs::kNoticeFileName;
  {
    std::ofstream out(run / "next", std::ios::binary);
    out.write(reinterpret_cast<const char *>(bytes.data()), static_cast<std::streamsize>(bytes.size()));
  }
  std::filesystem::rename(run / "next", file);
  auto before = parts.video->calls();
  REQUIRE(parts.video->wait_for_calls(before + 3, 2s));
  const auto shown = parts.video->picture();
  REQUIRE(shown.has_value());
  CHECK(shown->pixel(8, 4) == std::array<std::uint8_t, 4>{0, 0, 255, 0x20}); // the frame's 4th byte is its own
  CHECK(shown->pixel(40, 12) == fill);

  // Gone with the file: the capture's picture again.
  std::filesystem::remove(file);
  before = parts.video->calls();
  REQUIRE(parts.video->wait_for_calls(before + 3, 2s));
  CHECK(parts.video->picture()->pixel(8, 4) == fill);
  CHECK_FALSE(stream.failed());
  stream.stop();
  std::filesystem::remove_all(run);
}

namespace {

/// Whether any pixel in a box differs from the fake capture's fill: where the
/// drawn pointer is, at 360p a box a little bigger than the arrow.
bool drawn_near(const fake::Snapshot &picture, int x, int y) {
  const auto fill = std::array<std::uint8_t, 4>{0x20, 0x20, 0x20, 0x20};
  for (int dy = 0; dy < 12; ++dy) {
    for (int dx = 0; dx < 8; ++dx) {
      if (picture.pixel(x + dx, y + dy) != fill) {
        return true;
      }
    }
  }
  return false;
}

} // namespace

TEST_CASE("a mouse move draws the pointer into the stream until it rests", "[stream][pointer]") {
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  parts.frame_width = 640;
  parts.frame_height = 360;
  auto stream_settings = settings();
  // Short, so the case does not wait the server's own kPointerIdle.
  stream_settings.pointer_idle = 400ms;
  couchdogs::Stream stream(stream_settings, ports, parts.factory());
  fake::ClientSocket client;

  stream.start();
  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());
  require_first_idr(client);
  REQUIRE(parts.video->wait_for_calls(2, 2s));
  // No mouse yet: the capture's picture, untouched.
  REQUIRE(parts.video->picture().has_value());
  CHECK_FALSE(drawn_near(*parts.video->picture(), 320, 180));

  // An absolute move puts the tip there, on the device's own screen too: the
  // screen's capture never has a pointer (Gamescope's PipeWire paint).
  stream.pointer_to(0.5, 0.5);
  auto before = parts.video->calls();
  REQUIRE(parts.video->wait_for_calls(before + 2, 2s));
  CHECK(drawn_near(*parts.video->picture(), 320, 180));
  CHECK_FALSE(drawn_near(*parts.video->picture(), 100, 100));

  // A relative move goes on from there in the frame's pixels.
  stream.pointer_by(-220, -80);
  before = parts.video->calls();
  REQUIRE(parts.video->wait_for_calls(before + 2, 2s));
  CHECK(drawn_near(*parts.video->picture(), 100, 100));
  CHECK_FALSE(drawn_near(*parts.video->picture(), 320, 180));

  // At rest it goes, and the frame is the capture's again.
  std::this_thread::sleep_for(500ms);
  before = parts.video->calls();
  REQUIRE(parts.video->wait_for_calls(before + 2, 2s));
  CHECK_FALSE(drawn_near(*parts.video->picture(), 100, 100));

  // A click shows it again where it was.
  stream.pointer_used();
  before = parts.video->calls();
  REQUIRE(parts.video->wait_for_calls(before + 2, 2s));
  CHECK(drawn_near(*parts.video->picture(), 100, 100));

  // A finger hides it: the finger is the pointer.
  stream.pointer_touched(0.25, 0.25);
  before = parts.video->calls();
  REQUIRE(parts.video->wait_for_calls(before + 2, 2s));
  CHECK_FALSE(drawn_near(*parts.video->picture(), 100, 100));
  CHECK_FALSE(drawn_near(*parts.video->picture(), 160, 90));
  CHECK_FALSE(stream.failed());
  stream.stop();
}

TEST_CASE("a capture asks for the stream's size and a shrunk frame keeps the pointer's speed", "[stream][pointer]") {
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  // A 1280x720 screen Gamescope shrank to half for this stream.
  parts.frame_width = 640;
  parts.frame_height = 360;
  parts.frame_scale = 0.5f;
  auto stream_settings = settings();
  stream_settings.config.width = 640;
  stream_settings.config.height = 360;
  stream_settings.pointer_idle = 10s;
  couchdogs::Stream stream(stream_settings, ports, parts.factory());
  fake::ClientSocket client;

  stream.start();
  {
    std::lock_guard lock(parts.socket_mutex);
    REQUIRE(parts.video_sizes.size() == 1);
    CHECK(parts.video_sizes.front() == std::pair{640, 360});
  }
  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());
  require_first_idr(client);
  stream.pointer_to(0.5, 0.5);
  auto before = parts.video->calls();
  REQUIRE(parts.video->wait_for_calls(before + 2, 2s));
  CHECK(drawn_near(*parts.video->picture(), 320, 180));

  // XTest moves the screen's pointer 440x160 of its pixels: 220x80 in the frame.
  stream.pointer_by(-440, -160);
  before = parts.video->calls();
  REQUIRE(parts.video->wait_for_calls(before + 2, 2s));
  CHECK(drawn_near(*parts.video->picture(), 100, 100));
  CHECK_FALSE(stream.failed());
  stream.stop();
}

TEST_CASE("a touch device's finger-as-mouse draws no pointer, its trackpad does (ADR 0052)", "[stream][pointer]") {
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  parts.frame_width = 640;
  parts.frame_height = 360;
  auto stream_settings = settings();
  stream_settings.pointer_idle = 10s;
  stream_settings.touch_screen = true;
  couchdogs::Stream stream(stream_settings, ports, parts.factory());
  fake::ClientSocket client;

  stream.start();
  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());
  require_first_idr(client);

  // Moonlight Android's tap: an absolute move, then a click (ADR 0051).
  stream.pointer_to(0.5, 0.5);
  stream.pointer_used();
  auto before = parts.video->calls();
  REQUIRE(parts.video->wait_for_calls(before + 2, 2s));
  CHECK_FALSE(drawn_near(*parts.video->picture(), 320, 180));
  // The tap still put the pointer there, for a click that asks where it is.
  CHECK(stream.pointer_position() == std::pair{0.5, 0.5});

  // Trackpad mode sends relative moves: that pointer has to be seen.
  stream.pointer_by(-110, -40);
  before = parts.video->calls();
  REQUIRE(parts.video->wait_for_calls(before + 2, 2s));
  CHECK(drawn_near(*parts.video->picture(), 210, 140));

  // A finger again hides it, and its click does not bring it back.
  stream.pointer_to(0.25, 0.25);
  stream.pointer_used();
  before = parts.video->calls();
  REQUIRE(parts.video->wait_for_calls(before + 2, 2s));
  CHECK_FALSE(drawn_near(*parts.video->picture(), 160, 90));
  CHECK_FALSE(drawn_near(*parts.video->picture(), 210, 140));
  CHECK_FALSE(stream.failed());
  stream.stop();
}

TEST_CASE("the pointer waits for new mouse input after a switch", "[stream][pointer]") {
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  parts.frame_width = 640;
  parts.frame_height = 360;
  auto stream_settings = settings();
  couchdogs::Stream stream(stream_settings, ports, parts.factory());
  fake::ClientSocket client;

  stream.start();
  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());
  require_first_idr(client);
  stream.pointer_to(0.25, 0.25);
  auto before = parts.video->calls();
  REQUIRE(parts.video->wait_for_calls(before + 2, 2s));
  CHECK(drawn_near(*parts.video->picture(), 160, 90));

  // The joined screen's pointer is somewhere this stream never saw.
  CHECK(stream.switch_source("/run/couchdogs-tv/pipewire-0", true, true));
  before = parts.video->calls();
  REQUIRE(parts.video->wait_for_calls(before + 3, 2s));
  CHECK_FALSE(drawn_near(*parts.video->picture(), 160, 90));
  CHECK_FALSE(drawn_near(*parts.video->picture(), 320, 180));
  stream.stop();
}

TEST_CASE("a relative mouse first puts the screen's pointer where the drawn one is", "[stream][pointer]") {
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  auto stream_settings = settings();
  couchdogs::Stream stream(stream_settings, ports, parts.factory());
  fake::ClientSocket client;

  stream.start();
  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());
  require_first_idr(client);

  // X's pointer starts wherever the screen left it; the drawn one in the middle.
  auto sync = stream.pointer_sync();
  REQUIRE(sync);
  CHECK(sync->first == 0.5);
  CHECK(sync->second == 0.5);
  CHECK_FALSE(stream.pointer_sync());

  // After a switch the reckoning starts again in the middle of the other screen.
  stream.pointer_by(100, 0);
  CHECK(stream.switch_source("/run/couchdogs-tv/pipewire-0", true, true));
  sync = stream.pointer_sync();
  REQUIRE(sync);
  CHECK(sync->first == 0.5);
  CHECK(sync->second == 0.5);

  // An absolute move or a finger puts X's pointer itself.
  stream.pointer_touched(0.2, 0.3);
  CHECK_FALSE(stream.pointer_sync());
  stream.stop();
}

TEST_CASE("the stream asks the factory for the GPU backend in its settings", "[stream][gpu]") {
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  auto stream_settings = settings();
  stream_settings.backend = couchdogs::GpuBackend::Nvenc;
  couchdogs::Stream stream(stream_settings, ports, parts.factory());
  fake::ClientSocket client;

  stream.start();
  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());
  require_first_idr(client);
  CHECK(parts.last_backend->load() == static_cast<int>(couchdogs::GpuBackend::Nvenc));
}

// ADR 0033: a tap on the join ring opens its menu; a tap on an item does it; a
// tap elsewhere dismisses the menu and still reaches the app. The stream only
// matches boxes, the overlay draws them (notice_frame.hpp).

TEST_CASE("ring_tap_opens_menu: a tap on a joined stream's ring opens the menu", "[stream][tap]") {
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  parts.frame_width = 640;
  parts.frame_height = 360;
  auto stream_settings = settings();
  // Straight to the badge: the ring is what a settled join shows.
  stream_settings.marker_words = 0ms;
  couchdogs::Stream stream(stream_settings, ports, parts.factory());
  fake::ClientSocket client;

  stream.start();
  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());
  require_first_idr(client);
  REQUIRE(stream.switch_source("/run/couchdogs-tv/pipewire-0", true, true));
  const auto before = parts.video->calls();
  REQUIRE(parts.video->wait_for_calls(before + 3, 2s));

  // The ring is drawn at the frame's top left (marker.hpp): (6, 3) is inside it.
  const auto tap = stream.tap_at(0.01, 0.01);
  CHECK(tap.kind == couchdogs::Tap::Kind::open_menu);
  stream.stop();
}

TEST_CASE("own_screen_tap_passes: a tap on the device's own screen passes in its stream", "[stream][tap]") {
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  parts.frame_width = 640;
  parts.frame_height = 360;
  couchdogs::Stream stream(settings(), ports, parts.factory());
  fake::ClientSocket client;

  stream.start();
  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());
  require_first_idr(client);
  REQUIRE(parts.video->wait_for_calls(3, 2s));

  // Nothing of the join ring is drawn on a device's own picture.
  CHECK(stream.tap_at(0.01, 0.01).kind == couchdogs::Tap::Kind::pass);
  stream.stop();
}

TEST_CASE("item_tap: a tap inside a menu item does that item in the stream", "[stream][tap]") {
  const auto run = temp_run();
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  auto stream_settings = settings();
  stream_settings.pipewire_socket = run / "pipewire-0";
  write_notice(run, menu_frame(64, 64, {{"close", 20, 20, 20, 20}}));
  couchdogs::Stream stream(stream_settings, ports, parts.factory());
  fake::ClientSocket client;

  stream.start();
  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());
  require_first_idr(client);
  REQUIRE(parts.video->wait_for_calls(3, 2s));

  // (30, 30) of the 64 x 64 frame is inside the close box at 20..40.
  const auto tap = stream.tap_at(30.0 / 64.0, 30.0 / 64.0);
  CHECK(tap.kind == couchdogs::Tap::Kind::item);
  CHECK(tap.item == "close");
  stream.stop();
  std::filesystem::remove_all(run);
}

TEST_CASE("outside_tap_dismisses: a tap outside a shown menu dismisses it in the stream", "[stream][tap]") {
  const auto run = temp_run();
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  auto stream_settings = settings();
  stream_settings.pipewire_socket = run / "pipewire-0";
  write_notice(run, menu_frame(64, 64, {{"leave", 4, 4, 20, 20}}));
  couchdogs::Stream stream(stream_settings, ports, parts.factory());
  fake::ClientSocket client;

  stream.start();
  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());
  require_first_idr(client);
  REQUIRE(parts.video->wait_for_calls(3, 2s));

  // (57, 57) is past the leave box, so the press reaches the app after clearing
  // the menu (the control channel sends "dismiss" and the press on).
  CHECK(stream.tap_at(0.9, 0.9).kind == couchdogs::Tap::Kind::dismiss);
  stream.stop();
  std::filesystem::remove_all(run);
}

TEST_CASE("expired_menu_passes: a menu whose file is gone passes the tap in the stream", "[stream][tap]") {
  const auto run = temp_run();
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  auto stream_settings = settings();
  stream_settings.pipewire_socket = run / "pipewire-0";
  write_notice(run, menu_frame(64, 64, {{"close", 20, 20, 20, 20}}));
  couchdogs::Stream stream(stream_settings, ports, parts.factory());
  fake::ClientSocket client;

  stream.start();
  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());
  require_first_idr(client);
  REQUIRE(parts.video->wait_for_calls(3, 2s));
  REQUIRE(stream.tap_at(30.0 / 64.0, 30.0 / 64.0).kind == couchdogs::Tap::Kind::item);

  // The overlay removes its frame when the menu ends. A still screen may not
  // show the video worker's next poll for a while, so tap_at checks the file too.
  std::filesystem::remove(run / couchdogs::kNoticeFileName);
  CHECK(stream.tap_at(30.0 / 64.0, 30.0 / 64.0).kind == couchdogs::Tap::Kind::pass);
  stream.stop();
  std::filesystem::remove_all(run);
}

TEST_CASE("a ring snapshot after a leave passes a top-left tap in the stream", "[stream][tap]") {
  couchdogs::RtpPorts ports(0, 0);
  fake::Parts parts;
  parts.frame_width = 640;
  parts.frame_height = 360;
  auto stream_settings = settings();
  stream_settings.marker_words = 0ms;
  // Slow enough that the snapshot from before the leave is still what tap_at
  // reads when the tap arrives.
  stream_settings.config.fps = 2;
  couchdogs::Stream stream(stream_settings, ports, parts.factory());
  fake::ClientSocket client;

  stream.start();
  stream.on_ping(couchdogs::RtpChannel::video, client.endpoint());
  require_first_idr(client);
  REQUIRE(stream.switch_source("/run/couchdogs-tv/pipewire-0", true, true));
  const auto before = parts.video->calls();
  REQUIRE(parts.video->wait_for_calls(before + 2, 5s));
  // The live snapshot still says the ring is there.
  REQUIRE(stream.tap_at(0.01, 0.01).kind == couchdogs::Tap::Kind::open_menu);

  // The device leaves: joined_ is false at once, but the ring's box stays in the
  // snapshot until the next frame. A top-left tap must pass, not open a menu on
  // a screen the device no longer shows.
  REQUIRE(stream.switch_source("/run/couchdogs-screens/dtest/run/pipewire-0", false));
  CHECK(stream.tap_at(0.01, 0.01).kind == couchdogs::Tap::Kind::pass);
  stream.stop();
}
