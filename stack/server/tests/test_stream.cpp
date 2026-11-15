// Couchdogs' streams (M6a Task 8): what one stream does with the client's ping,
// its own threads and the pacer's ticks. Fake captures and encoders, loopback
// UDP, no GPU and no PipeWire (see fake_stream.hpp).
//
// Ours, not copied: Wolf's equivalent tests drove GStreamer pipelines, which ADR
// 0015 removes, so the cases are about the loop we wrote instead.

#include <catch2/catch_test_macros.hpp>

#include <cstddef>
#include <cstdint>
#include <memory>
#include <thread>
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
