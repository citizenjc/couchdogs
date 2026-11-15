// Couchdogs' RTSP server (M6a Task 4): OPTIONS, DESCRIBE, SETUP, ANNOUNCE and
// PLAY over real sockets, and the StreamConfig an ANNOUNCE negotiates.
//
// The ANNOUNCE sample and the command expectations are ported from Wolf
// (games-on-whales/wolf, MIT) tests/testRTSP.cpp at dfbcda0 ("Commands (Payload
// matching)" and "Commands (IP Matching)"); changes: our server matches the
// device by the TCP peer address only, so the fake-IP and Host-header cases
// became peer-address cases, the ANNOUNCE Content-length is the real body length
// (Wolf's sample declared 1308 bytes for a shorter body and rebuilt the message
// from its own parser), Wolf's "Non valid payload" case is split into a refusal
// for a client field that is missing or not a number and a documented fallback
// for the rest, the DESCRIBE expectation keeps Wolf's HEVC sprop line (ours always
// advertises it, where Wolf made it conditional) and checks no AV1 line appears,
// and the AV1 refusal, the device lookup, the launch secrets in SETUP and the
// malformed-input cases are ours.

#include <catch2/catch_message.hpp>
#include <catch2/catch_test_macros.hpp>
#include <catch2/matchers/catch_matchers_string.hpp>

using Catch::Matchers::ContainsSubstring;
using Catch::Matchers::Equals;

#include <array>
#include <boost/asio.hpp>
#include <chrono>
#include <cstdint>
#include <mutex>
#include <optional>
#include <rtsp.hpp>
#include <rtsp/parser.hpp>
#include <string>
#include <string_view>
#include <sys/socket.h>
#include <sys/time.h>
#include <thread>
#include <utility>
#include <vector>

namespace asio = boost::asio;
using asio::ip::tcp;

using couchdogs::AnnounceError;
using couchdogs::Codec;
using couchdogs::StreamConfig;

namespace {

// --- The client side ---------------------------------------------------------

/// A blocking socket to the test server, with a 10 s receive timeout so a server
/// that never answers fails the test instead of hanging it.
tcp::socket connect_to(asio::io_context &io, int port) {
  tcp::socket socket(io);
  tcp::resolver resolver(io);
  asio::connect(socket, resolver.resolve("127.0.0.1", std::to_string(port)));
  const timeval timeout{.tv_sec = 10, .tv_usec = 0};
  setsockopt(socket.native_handle(), SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout));
  return socket;
}

/// Everything the peer sends until it closes. recv() directly, not asio's
/// synchronous read: asio waits in select() where SO_RCVTIMEO does not apply, so a
/// server that never closed would hang the test instead of failing it.
std::string read_until_closed(tcp::socket &socket) {
  std::string received;
  std::array<char, 256> chunk{};
  while (true) {
    const auto read = ::recv(socket.native_handle(), chunk.data(), chunk.size(), 0);
    if (read <= 0) {
      return received; // closed, reset, or the receive timeout
    }
    received.append(chunk.data(), static_cast<std::size_t>(read));
  }
}

/// Sends one request on a fresh connection and returns everything the server
/// sends back. Moonlight opens one connection per RTSP request and reads until
/// the server closes it, so the read ends at EOF.
std::string exchange(int port, std::string_view request, bool hang_up = false) {
  asio::io_context io;
  auto socket = connect_to(io, port);

  asio::write(socket, asio::buffer(request));
  if (hang_up) {
    // Half-close: this client has sent everything it ever will, like one whose
    // request was cut short mid-body.
    boost::system::error_code ignored;
    socket.shutdown(tcp::socket::shutdown_send, ignored);
  }

  const auto reply = read_until_closed(socket);
  boost::system::error_code ignored;
  socket.close(ignored);
  return reply;
}

/// The server's answer as a parsed packet, or nothing when it did not answer with
/// something `rtsp::parse` understands.
std::optional<rtsp::RTSP_PACKET> send_request(int port, std::string_view request) {
  const auto raw = exchange(port, request);
  auto parsed = rtsp::parse(raw);
  if (!parsed) {
    WARN("unparsable RTSP reply (" << raw.size() << " bytes): " << raw);
  }
  return parsed;
}

// --- Requests ----------------------------------------------------------------

std::string options_request(std::string_view uri = "rtsp://127.0.0.1:48010") {
  return "OPTIONS " + std::string(uri) + " RTSP/1.0\r\nCSeq: 1\r\nX-GS-ClientVersion: 14\r\nHost: 0.0.0.0\r\n\r\n";
}

std::string describe_request() {
  return "DESCRIBE rtsp://127.0.0.1:48010 RTSP/1.0\n"
         "CSeq: 2\n"
         "X-GS-ClientVersion: 14\n"
         "Host: 127.0.0.1\n"
         "Accept: application/sdp\r\n\r\n";
}

std::string setup_request(std::string_view type, int seq) {
  return "SETUP streamid=" + std::string(type) + "/0/0 RTSP/1.0\n"
         "CSeq: " + std::to_string(seq) + "\n"
         "X-GS-ClientVersion: 14\n"
         "Host: 127.0.0.1\n"
         "Transport: unicast;X-GS-ClientPort=50000-50001\n"
         "If-Modified-Since: Thu, 01 Jan 1970 00:00:00 GMT\r\n\r\n";
}

std::string play_request() {
  return "PLAY rtsp://127.0.0.1:48010 RTSP/1.0\r\nCSeq: 7\r\nSession: DEADBEEFCAFE\r\n\r\n";
}

/// Wolf's captured ANNOUNCE SDP (tests/testRTSP.cpp, "ANNOUNCE control" at
/// dfbcda0) with `overrides` applied; an override with an empty value drops that
/// line, which is how a client that sends no field is simulated. `extra_lines`
/// are appended verbatim before the end of the SDP, for lines no builder makes,
/// and `target` is the request's uri (Moonlight's own form is a streamid).
std::string announce(const std::initializer_list<std::pair<std::string, std::string>> &overrides = {},
                     std::string_view extra_lines = {}, std::string_view target = "streamid=control/13/0") {
  std::vector<std::pair<std::string, std::string>> lines = {
      {"x-nv-video[0].clientViewportWd", "1920"},
      {"x-nv-video[0].clientViewportHt", "1080"},
      {"x-nv-video[0].maxFPS", "60"},
      {"x-nv-video[0].packetSize", "1024"},
      {"x-nv-video[0].rateControlMode", "4"},
      {"x-nv-video[0].timeoutLengthMs", "7000"},
      {"x-nv-video[0].framesWithInvalidRefThreshold", "0"},
      {"x-nv-video[0].initialBitrateKbps", "15500"},
      {"x-nv-video[0].initialPeakBitrateKbps", "15500"},
      {"x-nv-vqos[0].bw.minimumBitrateKbps", "15500"},
      {"x-nv-vqos[0].bw.maximumBitrateKbps", "15500"},
      {"x-nv-vqos[0].fec.enable", "1"},
      {"x-nv-vqos[0].videoQualityScoreUpdateTime", "5000"},
      {"x-nv-vqos[0].qosTrafficType", "0"},
      {"x-nv-aqos.qosTrafficType", "0"},
      {"x-nv-general.featureFlags", "167"},
      {"x-nv-general.useReliableUdp", "13"},
      {"x-nv-vqos[0].fec.minRequiredFecPackets", "2"},
      {"x-nv-vqos[0].drc.enable", "0"},
      {"x-nv-general.enableRecoveryMode", "0"},
      {"x-nv-video[0].videoEncoderSlicesPerFrame", "1"},
      {"x-nv-clientSupportHevc", "0"},
      {"x-nv-vqos[0].bitStreamFormat", "0"},
      {"x-nv-video[0].dynamicRangeMode", "0"},
      {"x-nv-video[0].maxNumReferenceFrames", "1"},
      {"x-nv-video[0].clientRefreshRateX100", "0"},
      {"x-nv-audio.surround.numChannels", "2"},
      {"x-nv-audio.surround.channelMask", "3"},
      {"x-nv-audio.surround.enable", "0"},
      {"x-nv-audio.surround.AudioQuality", "0"},
      {"x-nv-aqos.packetDuration", "5"},
      {"x-nv-video[0].encoderCscMode", "0"},
  };
  for (const auto &[name, value] : overrides) {
    bool found = false;
    for (auto &line : lines) {
      if (line.first == name) {
        line.second = value;
        found = true;
      }
    }
    if (!found) {
      lines.emplace_back(name, value);
    }
  }

  std::string sdp = "v=0\r\no=android 0 14 IN IPv4 0.0.0.0\r\ns=NVIDIA Streaming Client\r\n";
  for (const auto &[name, value] : lines) {
    if (!value.empty()) {
      sdp += "a=" + name + ":" + value + " \r\n";
    }
  }
  sdp += extra_lines;
  sdp += "t=0 0\r\nm=video 47998\r\n";

  return "ANNOUNCE " + std::string(target) +
         " RTSP/1.0\r\n"
         "CSeq: 6\r\n"
         "X-GS-ClientVersion: 14\r\n"
         "Host: 127.0.0.1\r\n"
         "Session: DEADBEEFCAFE\r\n"
         "Content-type: application/sdp\r\n"
         "Content-length: " +
         std::to_string(sdp.size()) + "\r\n\r\n" + sdp;
}

/// Parses an ANNOUNCE built by `announce()`.
StreamConfig parse(const std::string &request) {
  const auto packet = rtsp::parse(request);
  REQUIRE(packet.has_value());
  return couchdogs::parse_announce(*packet);
}

// --- A running server --------------------------------------------------------

/// A base port whose RTSP port (base + 21) is free right now. The SETUP ports
/// (base + 111, +211 and +10) are only advertised, never bound here, so they need
/// no check.
int free_base_port() {
  asio::io_context io;
  tcp::acceptor probe(io, tcp::endpoint(tcp::v4(), 0));
  const int port = probe.local_endpoint().port();
  probe.close();
  return port - 21;
}

/// A server plus what its callbacks were told. The callbacks run on the server's
/// thread, hence the mutex.
class TestRtsp {
public:
  /// The launch secrets every target carries. Printable ASCII, as Task 8
  /// generates them and as Wolf does (ASCII 33 to 126): these bytes travel inside
  /// an RTSP header value, so a CR or LF would break the reply.
  static constexpr std::string_view kPingPayload = "0123456789abcdef";
  static constexpr std::uint32_t kConnectData = 0xDEADBEEF;

  /// The default deadline is Wolf's 2.5 s; the deadline cases pass something short
  /// so the test does not spend seconds waiting for each one.
  explicit TestRtsp(std::string device = "dev1", std::chrono::milliseconds read_timeout = std::chrono::milliseconds(2500))
      : base_(free_base_port()), device_(std::move(device)),
        rtsp_(base_, [this](const std::string &ip) { return device_for_ip(ip); },
              [this](const std::string &device, StreamConfig config) { on_announce(device, config); }, read_timeout) {
    rtsp_.start();
  }

  ~TestRtsp() {
    rtsp_.stop();
    rtsp_.wait();
  }

  TestRtsp(const TestRtsp &) = delete;
  TestRtsp &operator=(const TestRtsp &) = delete;

  int port() const { return rtsp_.rtsp_port(); }
  int base() const { return base_; }

  /// The peer addresses the server looked a device up for.
  std::vector<std::string> lookups() {
    const std::lock_guard lock(mutex_);
    return lookups_;
  }

  /// The ANNOUNCEs handed to the session layer.
  std::vector<std::pair<std::string, StreamConfig>> announces() {
    const std::lock_guard lock(mutex_);
    return announces_;
  }

private:
  std::optional<couchdogs::Rtsp::RtspTarget> device_for_ip(const std::string &ip) {
    const std::lock_guard lock(mutex_);
    lookups_.push_back(ip);
    if (device_.empty()) {
      return std::nullopt;
    }
    couchdogs::Rtsp::RtspTarget target;
    target.device = device_;
    for (std::size_t index = 0; index < target.ping_payload.size(); ++index) {
      target.ping_payload[index] = static_cast<std::uint8_t>(kPingPayload[index]);
    }
    target.connect_data = kConnectData;
    return target;
  }

  void on_announce(const std::string &device, StreamConfig config) {
    const std::lock_guard lock(mutex_);
    announces_.emplace_back(device, config);
  }

  int base_;
  std::string device_;
  std::mutex mutex_;
  std::vector<std::string> lookups_;
  std::vector<std::pair<std::string, StreamConfig>> announces_;
  couchdogs::Rtsp rtsp_;
};

} // namespace

// --- ANNOUNCE ----------------------------------------------------------------

TEST_CASE("announce parses HEVC 1920x1080x60", "[rtsp]") {
  SECTION("HEVC") {
    const auto config = parse(announce({{"x-nv-vqos[0].bitStreamFormat", "1"}, {"x-nv-clientSupportHevc", "1"}}));

    REQUIRE(config.codec == Codec::HEVC);
    REQUIRE(config.width == 1920);
    REQUIRE(config.height == 1080);
    REQUIRE(config.fps == 60);
    REQUIRE(config.packet_size == 1024);
    REQUIRE(config.bitrate_kbps == 15500); // maximumBitrateKbps, no configured one
    REQUIRE(config.min_fec_packets == 2);
    REQUIRE(config.fec_percentage == 20);
    REQUIRE(config.slices == 1);
    REQUIRE(config.full_range == false);
    REQUIRE(config.colorspace == 0);
    REQUIRE(config.audio_channels == 2);
    REQUIRE(config.audio_packet_ms == 5);
    // featureFlags 167 has bit 0x20: Moonlight asks for encrypted audio.
    REQUIRE(config.encrypt_audio == true);
  }

  SECTION("H.264") {
    const auto config = parse(announce());
    REQUIRE(config.codec == Codec::H264);
  }

  SECTION("colour range and space") {
    // Moonlight's encoderCscMode: bit 0 is full range, bits 1 and up the space.
    const auto config = parse(announce({{"x-nv-video[0].encoderCscMode", "5"}}));
    REQUIRE(config.full_range);
    REQUIRE(config.colorspace == 2);
  }

  SECTION("audio settings") {
    const auto config = parse(
        announce({{"x-nv-audio.surround.numChannels", "6"}, {"x-nv-aqos.packetDuration", "2"}, {"x-nv-general.featureFlags", "135"}}));
    REQUIRE(config.audio_channels == 6);
    REQUIRE(config.audio_packet_ms == 2);
    REQUIRE(config.encrypt_audio == false); // 135 has no 0x20 bit
  }
}

TEST_CASE("announce falls back to Wolf's defaults", "[rtsp]") {
  // Wolf's "Non valid payload" case (tests/testRTSP.cpp at dfbcda0) expects a 200
  // for fields it cannot read; ours keeps that for everything but the three
  // fields a stream cannot do without.
  const auto config =
      parse(announce({{"x-nv-vqos[0].fec.enable", "YES"},
                      {"x-nv-video[0].packetSize", "ABCD"},
                      {"x-nv-video[0].encoderCscMode", "9"},
                      {"x-nv-vqos[0].fec.minRequiredFecPackets", "not-a-number"}},
                     "a=x-nv-video[0].timeoutLengthM\r\n"));

  REQUIRE(config.width == 1920);
  REQUIRE(config.packet_size == 1392);
  REQUIRE(config.min_fec_packets == 2);
  REQUIRE(config.full_range == false);
  REQUIRE(config.colorspace == 0);
  // Trailing text is read as what it starts with, as Wolf's std::stoi did.
  REQUIRE(parse(announce({{"x-nv-video[0].maxFPS", "60.0"}})).fps == 60);
  // A channel count Moonlight never sends is decoded as stereo, as in Wolf.
  REQUIRE(parse(announce({{"x-nv-audio.surround.numChannels", "3"}})).audio_channels == 2);
}

TEST_CASE("announce bitrate follows Wolf's arithmetic", "[rtsp]") {
  // Wolf (rtsp/commands.hpp at dfbcda0): divide the configured bitrate by the
  // FEC overhead, subtract the audio channels' 96 kbit/s each (at most a fifth),
  // then 500 kbit/s for A/V overhead (at most a tenth).
  SECTION("configured 20000 with stereo audio") {
    // 20000 / 1.25 = 16000, - 192, - 500
    REQUIRE(parse(announce({{"x-ml-video.configuredBitrateKbps", "20000"}})).bitrate_kbps == 15308);
  }

  SECTION("configured 20000 with 5.1 audio") {
    // 20000 / 1.25 = 16000, - 576, - 500
    REQUIRE(parse(announce({{"x-ml-video.configuredBitrateKbps", "20000"},
                            {"x-nv-audio.surround.numChannels", "6"}}))
                .bitrate_kbps == 14924);
  }

  SECTION("no configured bitrate") {
    REQUIRE(parse(announce({{"x-nv-vqos[0].bw.maximumBitrateKbps", "40000"}})).bitrate_kbps == 40000);
  }
}

TEST_CASE("announce refuses what the server cannot serve", "[rtsp]") {
  SECTION("AV1") {
    REQUIRE_THROWS_AS(parse(announce({{"x-nv-vqos[0].bitStreamFormat", "2"}})), AnnounceError);
  }

  SECTION("an unknown video format") {
    REQUIRE_THROWS_AS(parse(announce({{"x-nv-vqos[0].bitStreamFormat", "7"}})), AnnounceError);
  }

  SECTION("a non-numeric viewport width") {
    REQUIRE_THROWS_AS(parse(announce({{"x-nv-video[0].clientViewportWd", "WIDE"}})), AnnounceError);
  }

  SECTION("a non-numeric fps") {
    REQUIRE_THROWS_AS(parse(announce({{"x-nv-video[0].maxFPS", "sixty"}})), AnnounceError);
  }

  SECTION("a viewport height that does not start with a number") {
    REQUIRE_THROWS_AS(parse(announce({{"x-nv-video[0].clientViewportHt", "HD"}})), AnnounceError);
  }

  SECTION("a missing viewport") {
    REQUIRE_THROWS_AS(parse(announce({{"x-nv-video[0].clientViewportWd", ""}})), AnnounceError);
  }

  SECTION("a missing fps") {
    REQUIRE_THROWS_AS(parse(announce({{"x-nv-video[0].maxFPS", ""}})), AnnounceError);
  }

  SECTION("an impossible resolution") {
    REQUIRE_THROWS_AS(parse(announce({{"x-nv-video[0].clientViewportWd", "0"}})), AnnounceError);
    REQUIRE_THROWS_AS(parse(announce({{"x-nv-video[0].clientViewportHt", "100000"}})), AnnounceError);
  }

  SECTION("no payload at all") {
    const auto packet = rtsp::parse("ANNOUNCE streamid=control/13/0 RTSP/1.0\r\nCSeq: 6\r\n\r\n");
    REQUIRE(packet.has_value());
    REQUIRE_THROWS_AS(couchdogs::parse_announce(*packet), AnnounceError);
  }
}

TEST_CASE("IPv4-mapped peer addresses are normalised", "[rtsp]") {
  // An IPv6 socket reports an IPv4 peer mapped; the launch recorded it dotted.
  REQUIRE(couchdogs::normalize_peer_ip("::ffff:198.51.100.227") == "198.51.100.227");
  REQUIRE(couchdogs::normalize_peer_ip("::ffff:127.0.0.1") == "127.0.0.1");
  REQUIRE(couchdogs::normalize_peer_ip("::FFFF:127.0.0.1") == "127.0.0.1");
  // Everything else is untouched.
  REQUIRE(couchdogs::normalize_peer_ip("198.51.100.227") == "198.51.100.227");
  REQUIRE(couchdogs::normalize_peer_ip("::1") == "::1");
  REQUIRE(couchdogs::normalize_peer_ip("2001:db8::5") == "2001:db8::5");
  REQUIRE(couchdogs::normalize_peer_ip("::ffff:not-an-address") == "::ffff:not-an-address");
  REQUIRE(couchdogs::normalize_peer_ip("") == "");
}

// --- The server --------------------------------------------------------------

TEST_CASE("rtsp commands from a known device", "[rtsp]") {
  TestRtsp server;

  SECTION("OPTIONS") {
    const auto reply = send_request(server.port(), options_request());
    REQUIRE(reply.has_value());
    REQUIRE(reply->response.status_code == 200);
    REQUIRE(reply->seq_number == 1);
  }

  SECTION("PLAY") {
    const auto reply = send_request(server.port(), play_request());
    REQUIRE(reply.has_value());
    REQUIRE(reply->response.status_code == 200);
    REQUIRE(reply->seq_number == 7);
  }

  SECTION("DESCRIBE advertises the audio configurations") {
    const auto reply = send_request(server.port(), describe_request());
    REQUIRE(reply.has_value());
    REQUIRE(reply->response.status_code == 200);
    REQUIRE(reply->seq_number == 2);

    // Wolf's answer (tests/testRTSP.cpp, "DESCRIBE"): its HEVC line first, then the
    // audio configurations Moonlight decodes Opus with (channels, streams, coupled
    // streams and the speaker mapping), then the feature flags.
    REQUIRE(reply->payloads.size() == 5);
    // The line is written raw, as Wolf writes it (an empty key), so reading the
    // reply back splits it into the same key and value Wolf's own test expects.
    REQUIRE_THAT(reply->payloads[0].first, Equals("sprop-parameter-sets"));
    REQUIRE_THAT(reply->payloads[0].second, Equals("AAAAAU"));
    REQUIRE_THAT(reply->payloads[1].second, Equals("fmtp:97 surround-params=21101"));
    REQUIRE_THAT(reply->payloads[2].second, Equals("fmtp:97 surround-params=642014235"));
    REQUIRE_THAT(reply->payloads[3].second, Equals("fmtp:97 surround-params=85301467235"));
    REQUIRE_THAT(reply->payloads[4].second, Equals("x-ss-general.featureFlags: 3"));

    // AV1 is never advertised: the server encodes HEVC or H.264 (ADR 0015).
    for (const auto &payload : reply->payloads) {
      REQUIRE_THAT(payload.second, !ContainsSubstring("AV1/90000"));
    }
  }

  SECTION("an unknown command") {
    // TEARDOWN rather than GET_PARAMETER: Wolf's RTSP grammar has no underscore
    // in a command name, so GET_PARAMETER is a parse error (400), not a 404.
    const auto reply = send_request(server.port(), "TEARDOWN rtsp://127.0.0.1:48010 RTSP/1.0\r\nCSeq: 8\r\n\r\n");
    REQUIRE(reply.has_value());
    REQUIRE(reply->response.status_code == 404);
    REQUIRE(reply->seq_number == 8);
  }
}

TEST_CASE("setup advertises the base port offsets and the launch secrets", "[rtsp]") {
  TestRtsp server;

  const auto setup_for = [&](std::string_view type, int seq) {
    return send_request(server.port(), setup_request(type, seq));
  };

  SECTION("video") {
    const auto reply = setup_for("video", 3);
    REQUIRE(reply.has_value());
    REQUIRE(reply->response.status_code == 200);
    REQUIRE(reply->seq_number == 3);
    REQUIRE_THAT(reply->options.at("Session"), Equals("DEADBEEFCAFE;timeout = 90"));
    REQUIRE_THAT(reply->options.at("Transport"), Equals("server_port=" + std::to_string(server.base() + 111)));
    // The payload Moonlight sends back in its UDP ping, and nothing about control.
    REQUIRE_THAT(reply->options.at("X-SS-Ping-Payload"), Equals(std::string(TestRtsp::kPingPayload)));
    REQUIRE(reply->options.find("X-SS-Connect-Data") == reply->options.end());
  }

  SECTION("audio") {
    const auto reply = setup_for("audio", 4);
    REQUIRE(reply.has_value());
    REQUIRE(reply->response.status_code == 200);
    REQUIRE(reply->seq_number == 4);
    REQUIRE_THAT(reply->options.at("Transport"), Equals("server_port=" + std::to_string(server.base() + 211)));
    REQUIRE_THAT(reply->options.at("X-SS-Ping-Payload"), Equals(std::string(TestRtsp::kPingPayload)));
  }

  SECTION("control") {
    const auto reply = setup_for("control", 5);
    REQUIRE(reply.has_value());
    REQUIRE(reply->response.status_code == 200);
    REQUIRE(reply->seq_number == 5);
    REQUIRE_THAT(reply->options.at("Transport"), Equals("server_port=" + std::to_string(server.base() + 10)));
    // What Moonlight puts in its ENet connect, as Wolf sends it: a decimal.
    REQUIRE_THAT(reply->options.at("X-SS-Connect-Data"), Equals(std::to_string(TestRtsp::kConnectData)));
    REQUIRE(reply->options.find("X-SS-Ping-Payload") == reply->options.end());
  }

  SECTION("a stream Moonlight does not ask for") {
    const auto reply = setup_for("subtitle", 6);
    REQUIRE(reply.has_value());
    REQUIRE(reply->response.status_code == 404);
  }
}

TEST_CASE("rtsp matches the device by peer address only", "[rtsp]") {
  SECTION("a known peer gets served") {
    TestRtsp server{"living-room"};
    const auto reply = send_request(server.port(), options_request());
    REQUIRE(reply.has_value());
    REQUIRE(reply->response.status_code == 200);
    REQUIRE(server.lookups() == std::vector<std::string>{"127.0.0.1"});
  }

  SECTION("an unknown peer gets 454 and nothing else") {
    // No device launched from this address: the request is refused, however
    // plausible its own uri or Host header looks. Wolf matched those instead,
    // which is how an empty session ip took another client's ports (and the
    // server's memory with it, see docs/upstream-drafts/wolf-rtsp-empty-fake-ip.md).
    TestRtsp server{""};
    // The uri names another device; the peer address is what decides.
    const auto reply = send_request(server.port(), options_request("rtsp://198.51.100.227:48010"));
    REQUIRE(reply.has_value());
    REQUIRE(reply->response.status_code == 454);
    REQUIRE(reply->seq_number == 1);
    REQUIRE(server.announces().empty());
  }

  SECTION("an ANNOUNCE that names no uri from an unknown peer gets 454") {
    // Moonlight's own form: the target is a streamid, so the packet has no uri at
    // all. Wolf compared that empty uri against every session's fake ip, which is
    // how a session with an empty one took all of them.
    TestRtsp server{""};
    const auto reply = send_request(server.port(), announce());
    REQUIRE(reply.has_value());
    REQUIRE(reply->response.status_code == 454);
    REQUIRE(reply->seq_number == 6);
    REQUIRE(server.announces().empty());
  }

  SECTION("an ANNOUNCE with an empty uri from an unknown peer gets 454") {
    TestRtsp server{""};
    const auto reply = send_request(server.port(), announce({}, {}, "rtsp://:48010"));
    REQUIRE(reply.has_value());
    REQUIRE(reply->response.status_code == 454);
    REQUIRE(server.announces().empty());
  }
}

TEST_CASE("announce reaches the session layer", "[rtsp]") {
  TestRtsp server{"living-room"};

  const auto reply = send_request(server.port(),
                                  announce({{"x-nv-vqos[0].bitStreamFormat", "1"}, {"x-nv-clientSupportHevc", "1"}}));
  REQUIRE(reply.has_value());
  REQUIRE(reply->response.status_code == 200);
  REQUIRE(reply->seq_number == 6);

  const auto announces = server.announces();
  REQUIRE(announces.size() == 1);
  REQUIRE_THAT(announces[0].first, Equals("living-room"));
  REQUIRE(announces[0].second.codec == Codec::HEVC);
  REQUIRE(announces[0].second.width == 1920);
  REQUIRE(announces[0].second.height == 1080);
  REQUIRE(announces[0].second.fps == 60);
}

TEST_CASE("bad requests are answered and the server keeps serving", "[rtsp]") {
  TestRtsp server;

  // The server was built on the assumption that its peer is a Moonlight client.
  // Wolf crashed on a std::stoul of client input in production, so each of these
  // is followed by a good request: the port must still answer.
  const auto still_serving = [&] {
    const auto reply = send_request(server.port(), options_request());
    REQUIRE(reply.has_value());
    REQUIRE(reply->response.status_code == 200);
  };

  SECTION("a non-numeric viewport width") {
    const auto reply = send_request(server.port(), announce({{"x-nv-video[0].clientViewportWd", "WIDE"}}));
    REQUIRE(reply.has_value());
    REQUIRE(reply->response.status_code == 400);
    REQUIRE(reply->seq_number == 6);
    REQUIRE(server.announces().empty());
    still_serving();
  }

  SECTION("an AV1 ANNOUNCE") {
    const auto reply = send_request(server.port(), announce({{"x-nv-vqos[0].bitStreamFormat", "2"}}));
    REQUIRE(reply.has_value());
    REQUIRE(reply->response.status_code == 400);
    REQUIRE(server.announces().empty());
    still_serving();
  }

  SECTION("garbage instead of a request") {
    // The bytes include a NUL, and a string literal read as string_view would stop
    // at it: keep the declared length so the server sees all of it.
    const std::string garbage("\xff\xfe\x00 this is not RTSP\r\n\r\n", 24);
    const auto reply = send_request(server.port(), garbage);
    REQUIRE(reply.has_value());
    REQUIRE(reply->response.status_code == 400);
    still_serving();
  }

  SECTION("an oversized request") {
    // A declared body larger than any SDP, without sending it: the server must
    // answer instead of buffering whatever the client cares to send.
    const std::string request =
        "ANNOUNCE streamid=control/13/0 RTSP/1.0\r\nCSeq: 6\r\nContent-type: application/sdp\r\nContent-length: "
        "99999999\r\n\r\nv=0\r\n";
    const auto reply = send_request(server.port(), request);
    REQUIRE(reply.has_value());
    REQUIRE(reply->response.status_code == 400);
    still_serving();
  }

  SECTION("a request cut short mid-body") {
    // The client sends half an ANNOUNCE and hangs up: the server must not treat the
    // partial body as a body.
    const auto reply = exchange(server.port(),
                                "ANNOUNCE streamid=control/13/0 RTSP/1.0\r\nCSeq: 6\r\nContent-type: application/sdp\r\n"
                                "Content-length: 500\r\n\r\nv=0\r\na=x-nv-video[0].clientViewportWd:1920\r\n",
                                true);
    INFO("reply to the truncated request: " << reply);
    REQUIRE(server.announces().empty());
    still_serving();
  }
}

TEST_CASE("rtsp closes a client that misses the read deadline", "[rtsp]") {
  // A short deadline keeps the test fast; Wolf's is 2.5 s.
  constexpr auto kDeadline = std::chrono::milliseconds(300);

  SECTION("a client that sends nothing") {
    TestRtsp server{"dev1", kDeadline};
    asio::io_context io;
    auto socket = connect_to(io, server.port());
    const auto started = std::chrono::steady_clock::now();

    // Connected and silent, with no half-close: only the server's deadline can end
    // this one, and it has to.
    REQUIRE(read_until_closed(socket).empty());
    const auto elapsed = std::chrono::steady_clock::now() - started;
    INFO("silent client closed after " << elapsed.count() / 1000000 << " ms");
    REQUIRE(elapsed >= kDeadline / 2);
    REQUIRE(elapsed < std::chrono::seconds(5));
    REQUIRE(server.announces().empty());
  }

  SECTION("a client that trickles one byte at a time") {
    TestRtsp server{"dev1", kDeadline};
    asio::io_context io;
    auto socket = connect_to(io, server.port());
    const auto started = std::chrono::steady_clock::now();

    // A byte every 100 ms is faster than the deadline, so a deadline that restarted
    // on every read would keep this connection alive until it filled the 64 KB
    // request cap (about an hour); one deadline per request closes it on time.
    boost::system::error_code error;
    for (int attempt = 0; attempt < 20 && !error; ++attempt) {
      asio::write(socket, asio::buffer("O", 1), error);
      std::this_thread::sleep_for(std::chrono::milliseconds(100));
    }
    const auto partial = read_until_closed(socket);
    const auto elapsed = std::chrono::steady_clock::now() - started;

    // Nothing was answered (it never sent a whole request), and the server stopped
    // us long before the loop was done trickling.
    REQUIRE(partial.empty());
    INFO("trickling client closed after " << elapsed.count() / 1000000 << " ms");
    REQUIRE(elapsed < std::chrono::seconds(2));
  }
}

TEST_CASE("rtsp server stops with no client connected", "[rtsp]") {
  // The pending accept completes with operation_aborted here. It must not retry,
  // and wait() has to return rather than leave a spinning thread behind.
  const auto started = std::chrono::steady_clock::now();
  {
    TestRtsp server;
  }
  REQUIRE(std::chrono::steady_clock::now() - started < std::chrono::seconds(2));
}
