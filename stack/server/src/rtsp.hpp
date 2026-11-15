// Couchdogs' RTSP server (M6a Task 4): the commands a Moonlight client sends
// before it streams, and the StreamConfig it negotiates in ANNOUNCE.
//
// Adapted from Wolf (games-on-whales/wolf, MIT) src/moonlight-server/rtsp/net.hpp
// and src/moonlight-server/rtsp/commands.hpp at dfbcda0; changes: the session is
// found by the TCP peer address alone (Wolf also matched the request's own uri and
// Host header, so a client-supplied empty stream uri took another client's
// session), every field the client sends is validated before use (Wolf threw
// std::stoi and optional::value() on client input and died), a request this server
// cannot serve is answered with an error status instead of ending the server,
// SETUP answers ports derived from the base port the caller gives and hands the
// client the launch's ping payload and connect data, and the negotiated video and
// audio settings become one StreamConfig handed to the session layer instead of two
// of Wolf's event-bus events.

#pragma once

#include <array>
#include <chrono>
#include <cstdint>
#include <functional>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>

#include <rtsp/parser.hpp>

namespace couchdogs {

/// The video codecs a Moonlight client can negotiate. AV1 is not one of them:
/// ADR 0015 encodes HEVC or H.264 with libavcodec and never advertises AV1, so a
/// client that asks for it is refused rather than sent frames it cannot decode.
enum class Codec { H264, HEVC };

/// What an ANNOUNCE asks the stream for: Wolf's fields, defaults and bitrate
/// arithmetic, in one struct (Wolf split the same numbers over a VideoSession and
/// an AudioSession fired at its event bus).
struct StreamConfig {
  Codec codec = Codec::H264;
  int width = 0;
  int height = 0;
  int fps = 0;
  /// The encoder's constant bitrate (ADR 0015: CBR at the negotiated bitrate).
  int bitrate_kbps = 0;
  /// RTP payload size the packetizer fills; Moonlight sends 1392 or 1024.
  int packet_size = 1392;
  /// Parity packets the client wants even for a one-packet frame.
  int min_fec_packets = 2;
  /// Fixed at 20, as in Wolf (its own TODO says it should be a setting).
  int fec_percentage = 20;
  /// Slices per encoded frame.
  int slices = 1;
  /// Colour range: true is full range (JPEG), false limited (MPEG).
  bool full_range = false;
  /// 0 BT.601, 1 BT.709, 2 BT.2020.
  int colorspace = 0;
  int audio_channels = 2;
  /// Opus frame length in ms.
  int audio_packet_ms = 5;
  bool encrypt_audio = false;
};

/// An ANNOUNCE this server will not serve: AV1, an unknown video format, or a
/// required field that is missing or out of range. The RTSP layer answers 400 and
/// keeps serving; Wolf let the same input throw out of its socket handlers.
class AnnounceError : public std::runtime_error {
public:
  using std::runtime_error::runtime_error;
};

/// Reads the client's SDP (ANNOUNCE) into a StreamConfig. Throws AnnounceError
/// for anything it cannot serve. A field Moonlight does not have to send, or one
/// whose value is not a number, falls back to Wolf's default with a log line, the
/// way Wolf's parse_arg_line did.
StreamConfig parse_announce(const rtsp::RTSP_PACKET &packet);

/// `::ffff:a.b.c.d`, which an IPv6 socket reports for an IPv4 peer, becomes
/// `a.b.c.d` so the client that launched over IPv4 is found again when RTSP comes
/// in on a dual-stack socket. Anything else is returned unchanged.
std::string normalize_peer_ip(std::string_view address);

/// The RTSP server: one request per TCP connection, answered, then closed (which
/// is what Moonlight expects; Wolf's server does the same). It never keeps state
/// between requests: the target comes from the peer address on every one.
///
/// The callbacks run on the server's thread, so the session layer behind them has
/// to be safe to call from it.
class Rtsp {
public:
  /// The device that owns an address, and the two secrets its launch generated.
  /// Moonlight learns both in the SETUP reply: it echoes `ping_payload` in its UDP
  /// pings and `connect_data` in its control (ENet) connect, so the session layer
  /// can recognise the stream even when the address is not enough (Wolf's
  /// sessions/moonlight.cpp matches the same way).
  struct RtspTarget {
    std::string device;
    /// The 16 bytes Moonlight sends back as the payload of its UDP ping (Wolf's
    /// SS_PING). Task 8 generates them at launch, as Wolf does, printable ASCII
    /// only: they travel inside an RTSP header value, so a CR, LF or NUL here
    /// would break the reply.
    std::array<std::uint8_t, 16> ping_payload{};
    /// Moonlight's ENet connect data, sent as a decimal (X-SS-Connect-Data).
    std::uint32_t connect_data = 0;
  };

  /// The target that owns `client_ip` (its device and the secrets of its launch),
  /// or nothing when no device launched from there: the request is then refused
  /// with 454 and nothing else happens.
  using DeviceForIp = std::function<std::optional<RtspTarget>(const std::string &client_ip)>;
  /// A complete ANNOUNCE for `device`: start (or replace) that device's stream.
  /// An exception from it becomes a 500 reply; the server keeps serving.
  using OnAnnounce = std::function<void(const std::string &device, StreamConfig config)>;

  /// `base_port` is the server's base port (BASE_PORT, 47989 by default). RTSP is
  /// served on base + 21, and SETUP advertises base + 111 (video), base + 211
  /// (audio) and base + 10 (control): Wolf's offsets.
  ///
  /// `read_timeout` bounds one whole request, from accept to its last byte (Wolf's
  /// single deadline, rtsp/net.hpp:139-148 at dfbcda0); a client that trickles a
  /// byte at a time does not get a fresh one. The default is Wolf's 2.5 s, and
  /// tests shrink it.
  Rtsp(int base_port, DeviceForIp device_for_ip, OnAnnounce on_announce,
       std::chrono::milliseconds read_timeout = std::chrono::milliseconds(2500));
  ~Rtsp();

  Rtsp(const Rtsp &) = delete;
  Rtsp &operator=(const Rtsp &) = delete;

  /// Binds base + 21 in the calling thread, so a busy port is an exception the
  /// caller sees rather than a thread dying on it, then serves on its own thread.
  /// Returns once the port is listening.
  void start();

  /// Stops accepting connections and closes the socket. Safe to call twice.
  void stop();

  /// Blocks until stop() has run and the serving thread is joined.
  void wait();

  int rtsp_port() const;
  int video_port() const;
  int audio_port() const;
  int control_port() const;

private:
  struct Impl;
  std::unique_ptr<Impl> impl_;
};

/// Serves RTSP until the process ends: RTSP on `base_port + 21`, video, audio and
/// control ports advertised from `base_port`, which is what run_http does for the
/// HTTP ports. Blocks; call it from a thread that is allowed to block.
void run_rtsp(int base_port, Rtsp::DeviceForIp device_for_ip, Rtsp::OnAnnounce on_announce);

} // namespace couchdogs
