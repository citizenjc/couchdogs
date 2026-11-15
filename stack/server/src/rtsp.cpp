// Couchdogs' RTSP server (M6a Task 4). See rtsp.hpp for what it is and what
// changed from Wolf.
//
// Adapted from Wolf (games-on-whales/wolf, MIT) src/moonlight-server/rtsp/net.hpp
// and src/moonlight-server/rtsp/commands.hpp at dfbcda0; changes: matched by peer
// address, every client field validated, errors answered instead of thrown, ports
// from the base port, one StreamConfig for the session layer.

#include <rtsp.hpp>

#include <algorithm>
#include <array>
#include <boost/asio.hpp>
#include <cctype>
#include <charconv>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <format>
#include <map>
#include <memory>
#include <thread>
#include <utility>
#include <vector>

#include <helpers/logger.hpp>

namespace asio = boost::asio;
using asio::ip::tcp;
using namespace std::chrono_literals;

namespace couchdogs {
namespace {

// Wolf's offsets from BASE_PORT (rtsp/servers.cpp at dfbcda0), the same ones the
// HTTP ports use.
constexpr int kRtspOffset = 21;
constexpr int kControlOffset = 10;
constexpr int kVideoOffset = 111;
constexpr int kAudioOffset = 211;

// Wolf's FEC percentage, which its own TODO says should be a setting.
constexpr int kFecPercentage = 20;

// A Moonlight ANNOUNCE is 1 to 2 KB of SDP. Wolf sized its read buffer at 2 KB
// and let boost's streambuf throw once a client sent more; a hard cap with an
// error reply keeps a client from making the server buffer without end.
constexpr std::size_t kMaxRequestBytes = 64 * 1024;
constexpr std::size_t kReadChunk = 4096;

// Wolf's read deadline: one per request, from accept to its last byte. A client
// that connects and stops talking must not hold a socket, and neither must one
// that trickles a byte at a time (a fresh deadline per read would let it).
constexpr auto kDefaultReadTimeout = 2500ms;

// How long the accept loop waits after a failed accept. Re-arming at once would
// spin this thread at 100% for as long as the failure lasts, and an accept fails
// when the process is out of descriptors - which the HTTP servers and the streams
// share. The retry returns at once when the acceptor has been closed by stop().
constexpr auto kAcceptRetryDelay = 250ms;

// --- Reading the client's SDP ------------------------------------------------

std::string_view trim(std::string_view text) {
  const auto blank = [](char character) {
    return character == ' ' || character == '\t' || character == '\r' || character == '\n';
  };
  while (!text.empty() && blank(text.front())) {
    text.remove_prefix(1);
  }
  while (!text.empty() && blank(text.back())) {
    text.remove_suffix(1);
  }
  return text;
}

/// A number at the start of `text`. Wolf read every SDP value with std::stoi,
/// which ignores trailing text ("1920 " reads as 1920, "60.0" as 60) and throws
/// on anything else; keep the tolerance, never throw.
std::optional<int> parse_number(std::string_view text) {
  text = trim(text);
  if (text.empty()) {
    return std::nullopt;
  }
  int value = 0;
  const auto [end, error] = std::from_chars(text.data(), text.data() + text.size(), value);
  if (error != std::errc{} || end == text.data()) {
    return std::nullopt;
  }
  return value;
}

using Args = std::map<std::string, int>;

/// Every `a=<name>:<number>` line of the client's SDP, which is where Moonlight
/// puts everything it tells the server (Wolf's parse_arg_line read the same
/// lines). Lines that are not of that shape are skipped, as Wolf skipped them.
Args announce_args(const rtsp::RTSP_PACKET &packet) {
  Args args;
  for (const auto &[key, line] : packet.payloads) {
    if (key != "a") {
      continue;
    }
    const auto colon = line.find(':');
    if (colon == std::string::npos) {
      continue;
    }
    const auto name = std::string(trim(std::string_view(line).substr(0, colon)));
    const auto value = parse_number(std::string_view(line).substr(colon + 1));
    if (!value) {
      // Wolf logged and moved on for a value it could not read; only the fields
      // in required() below are an error when they are missing or unusable.
      logs::log(logs::debug, "[RTSP] ignoring an SDP value that is not a number: {}", name);
      continue;
    }
    args[name] = *value;
  }
  return args;
}

int get(const Args &args, std::string_view name, int fallback) {
  const auto found = args.find(std::string(name));
  return found == args.end() ? fallback : found->second;
}

/// A field a stream cannot work without: missing is an error, and so is a value
/// outside the range this server can encode.
int required(const Args &args, std::string_view name, int minimum, int maximum) {
  const auto found = args.find(std::string(name));
  if (found == args.end()) {
    throw AnnounceError(std::format("ANNOUNCE has no {}", name));
  }
  if (found->second < minimum || found->second > maximum) {
    throw AnnounceError(std::format("ANNOUNCE {} is out of range", name));
  }
  return found->second;
}

/// An optional field: absent or outside its range falls back to Wolf's default,
/// with a log line, the way Wolf's own parsing behaved.
int optional(const Args &args, std::string_view name, int fallback, int minimum, int maximum) {
  const auto found = args.find(std::string(name));
  if (found == args.end()) {
    return fallback;
  }
  if (found->second < minimum || found->second > maximum) {
    logs::log(logs::debug, "[RTSP] SDP field {} is out of range, using {}", name, fallback);
    return fallback;
  }
  return found->second;
}

// --- DESCRIBE's audio advertisement ------------------------------------------

/// Wolf's speaker indices (audio/AudioMode in state/data-structures.hpp at
/// dfbcda0): the digits of an Opus channel mapping.
enum Speaker : int {
  kFrontLeft = 0,
  kFrontRight = 1,
  kFrontCenter = 2,
  kLowFrequency = 3,
  kBackLeft = 4,
  kBackRight = 5,
  kSideLeft = 6,
  kSideRight = 7,
};

/// One of Wolf's AUDIO_CONFIGURATIONS. Moonlight decodes Opus with the channel
/// mapping advertised here, so these are not ours to invent.
struct AudioConfig {
  int channels;
  int streams;
  int coupled_streams;
  std::array<int, 8> speakers;
};

constexpr std::array<AudioConfig, 3> kAudioConfigs{{
    {2, 1, 1, {kFrontLeft, kFrontRight}},
    {6, 4, 2, {kFrontLeft, kFrontRight, kFrontCenter, kLowFrequency, kBackLeft, kBackRight}},
    {8, 5, 3, {kFrontLeft, kFrontRight, kFrontCenter, kLowFrequency, kBackLeft, kBackRight, kSideLeft, kSideRight}},
}};

/// Wolf's surround-params line for one configuration, including its two
/// remappings, kept verbatim: opusenc re-maps 5.1 and 7.1 (see the gstopusenc
/// link in Wolf) and GFE advertised the mapping rotated, which Moonlight rotates
/// back, so the advertisement rotates it the other way.
std::string surround_params(const AudioConfig &config) {
  auto speakers = config.speakers;
  if (config.channels == 6) {
    speakers = {kFrontLeft, kFrontRight, kBackLeft, kBackRight, kFrontCenter, kLowFrequency};
  } else if (config.channels == 8) {
    speakers = {kFrontLeft, kFrontRight, kBackLeft, kBackRight, kSideLeft, kSideRight, kFrontCenter, kLowFrequency};
  }
  if (config.channels > 2) {
    const auto last = speakers.begin() + config.channels;
    std::rotate(speakers.begin() + 3, speakers.begin() + 4, last);
  }

  std::string mapping;
  mapping.reserve(static_cast<std::size_t>(config.channels));
  for (int index = 0; index < config.channels; ++index) {
    mapping.push_back(static_cast<char>('0' + speakers[static_cast<std::size_t>(index)]));
  }
  return std::format("fmtp:97 surround-params={}{}{}{}", config.channels, config.streams, config.coupled_streams,
                     mapping);
}

// --- Replies -----------------------------------------------------------------

rtsp::RTSP_PACKET response(unsigned short status, std::string_view message, int sequence_number) {
  rtsp::RTSP_PACKET packet;
  packet.type = rtsp::RESPONSE;
  packet.seq_number = sequence_number;
  packet.response.status_code = status;
  packet.response.msg = std::string(message);
  return packet;
}

rtsp::RTSP_PACKET ok(int sequence_number) {
  return response(200, "OK", sequence_number);
}

/// Wolf's DESCRIBE answer. The `sprop-parameter-sets` line is Wolf's server
/// capability (its `display_mode.hevc_supported`, rtsp/commands.hpp:46-48 at
/// dfbcda0), not the negotiated codec: this server always encodes HEVC when the
/// client asks (ADR 0015), and Moonlight drops to H.264 when the line is missing.
/// AV1 is never advertised.
rtsp::RTSP_PACKET describe(int sequence_number) {
  auto packet = ok(sequence_number);
  packet.payloads.emplace_back("", "sprop-parameter-sets=AAAAAU");
  for (const auto &config : kAudioConfigs) {
    packet.payloads.emplace_back("a", surround_params(config));
  }
  // Wolf advertises pen and controller touch events (FS_PEN_TOUCH_EVENTS |
  // FS_CONTROLLER_TOUCH_EVENTS); Moonlight reads this to decide what it sends.
  packet.payloads.emplace_back("a", "x-ss-general.featureFlags: 3");
  return packet;
}

struct Ports {
  int rtsp;
  int video;
  int audio;
  int control;
};

rtsp::RTSP_PACKET setup(const rtsp::RTSP_PACKET &request, const Ports &ports, const Rtsp::RtspTarget &target) {
  // Moonlight names the stream it wants in the SETUP target: "streamid=video/0/0".
  const auto &type = request.request.stream.type;
  int port = 0;
  if (type == "video") {
    port = ports.video;
  } else if (type == "audio") {
    port = ports.audio;
  } else if (type == "control") {
    port = ports.control;
  } else {
    logs::log(logs::warning, "[RTSP] SETUP for a stream we do not serve: {}", type);
    return response(404, "NOT FOUND", request.seq_number);
  }

  auto packet = ok(request.seq_number);
  // Wolf's fixed session id: no per-stream RTSP state is kept here, and Moonlight
  // only echoes it back.
  packet.options["Session"] = "DEADBEEFCAFE;timeout = 90";
  packet.options["Transport"] = std::format("server_port={}", port);
  if (type == "control") {
    // What Moonlight puts in its ENet connect, so the control channel is matched
    // to this device without trusting the address (Wolf rtsp/commands.hpp:132).
    packet.options["X-SS-Connect-Data"] = std::to_string(target.connect_data);
  } else {
    // The 16 bytes Moonlight echoes in its UDP ping on that port (Wolf
    // rtsp/commands.hpp:122/127, rtp/udp-ping.cpp). Secrets: never logged.
    packet.options["X-SS-Ping-Payload"] = std::string(
        reinterpret_cast<const char *>(target.ping_payload.data()), target.ping_payload.size());
  }
  return packet;
}

// --- One connection ----------------------------------------------------------

/// One RTSP connection: read a request, answer it, close. Moonlight opens a fresh
/// connection per request and reads until the FIN, which is what Wolf does too.
class Connection : public std::enable_shared_from_this<Connection> {
public:
  Connection(asio::io_context &io, Ports ports, Rtsp::DeviceForIp device_for_ip, Rtsp::OnAnnounce on_announce,
             std::chrono::milliseconds read_timeout)
      : socket_(io), deadline_(io), ports_(ports), device_for_ip_(std::move(device_for_ip)),
        on_announce_(std::move(on_announce)), read_timeout_(read_timeout) {}

  tcp::socket &socket() { return socket_; }

  void start() {
    // Non-throwing: a client that connected and reset before this ran leaves the
    // socket disconnected, and remote_endpoint() would throw ENOTCONN out of an
    // asio handler, which is how Wolf lost its whole RTSP server.
    boost::system::error_code error;
    const auto peer = socket_.remote_endpoint(error);
    if (error) {
      logs::log(logs::debug, "[RTSP] connection was gone before it began: {}", error.message());
      close();
      return;
    }
    // An IPv6 socket reports an IPv4 peer as ::ffff:a.b.c.d; the launch recorded
    // it dotted, so normalise before asking which device owns the address.
    client_ip_ = normalize_peer_ip(peer.address().to_string());
    logs::log(logs::trace, "[RTSP] connection from {}", client_ip_);

    // One deadline for the whole request, armed here and never restarted by a read
    // (Wolf's net.hpp:139-148): re-arming per chunk would let a client that sends
    // one byte every 2 s keep its socket until it reached the 64 KB cap.
    deadline_.expires_after(read_timeout_);
    deadline_.async_wait([self = shared_from_this()](const boost::system::error_code &error) {
      if (error) {
        return; // cancelled: the request arrived, or the connection is closing
      }
      // Wolf's guard: only a deadline that really has passed may end a connection
      // that the read path has already moved on.
      if (self->deadline_.expiry() > asio::steady_timer::clock_type::now()) {
        return;
      }
      logs::log(logs::debug, "[RTSP] no complete request from {} in time", self->client_ip_);
      self->close();
    });

    read();
  }

private:
  enum class Completeness { incomplete, complete, bad };

  struct ContentLength {
    bool bad = false;
    std::size_t bytes = 0;
  };

  void read() {
    socket_.async_read_some(asio::buffer(chunk_), [self = shared_from_this()](const boost::system::error_code &error,
                                                                             std::size_t bytes_read) {
      if (error) {
        // The peer hung up: a truncated request, or the deadline in start()
        // cancelled the read. There is nobody left to answer.
        logs::log(logs::debug, "[RTSP] reading from {} ended: {}", self->client_ip_, error.message());
        self->close();
        return;
      }

      self->received_.append(self->chunk_.data(), bytes_read);
      if (self->received_.size() > kMaxRequestBytes) {
        logs::log(logs::warning, "[RTSP] request from {} is over {} bytes, refusing it", self->client_ip_,
                  kMaxRequestBytes);
        self->answer(response(400, "BAD REQUEST", 0), true);
        return;
      }

      switch (self->complete()) {
      case Completeness::incomplete:
        self->read();
        return;
      case Completeness::bad:
        logs::log(logs::warning, "[RTSP] request from {} has an unusable Content-length", self->client_ip_);
        self->answer(response(400, "BAD REQUEST", 0), true);
        return;
      case Completeness::complete:
        break;
      }
      // The request arrived in time: the deadline has nothing left to guard. Drop it
      // before answering, so a slow write cannot be cut off by it.
      self->deadline_.cancel();
      self->handle();
    });
  }

  /// Whether `received_` holds a whole request. The body is as long as the
  /// request's Content-length says, so half of one is waited for; Wolf found that
  /// header by hand and std::stoi'd it, which threw on anything that was not a
  /// number.
  Completeness complete() const {
    // Headers end at the first blank line, on either line ending (Moonlight uses
    // both, depending on the client).
    auto header_end = received_.find("\r\n\r\n");
    std::size_t terminator = 4;
    const auto bare_end = received_.find("\n\n");
    if (header_end == std::string::npos || (bare_end != std::string::npos && bare_end < header_end)) {
      header_end = bare_end;
      terminator = 2;
    }
    if (header_end == std::string::npos) {
      return Completeness::incomplete;
    }

    const auto declared = content_length(header_end);
    if (!declared) {
      return Completeness::complete; // no body: the request ends with its headers
    }
    if (declared->bad) {
      return Completeness::bad;
    }
    const auto expected = header_end + terminator + declared->bytes;
    if (expected > kMaxRequestBytes) {
      return Completeness::bad;
    }
    return received_.size() >= expected ? Completeness::complete : Completeness::incomplete;
  }

  /// The request's Content-length, when it has one. Only the header is searched,
  /// and only the prefix of its value is read.
  std::optional<ContentLength> content_length(std::size_t header_end) const {
    static constexpr std::string_view kHeader = "content-length:";
    const auto headers = std::string_view(received_).substr(0, header_end);
    // Case-insensitively: Moonlight sends "Content-length", other clients differ.
    std::string lowered(headers);
    std::transform(lowered.begin(), lowered.end(), lowered.begin(),
                   [](unsigned char character) { return static_cast<char>(std::tolower(character)); });

    const auto at = lowered.find(kHeader);
    if (at == std::string::npos) {
      return std::nullopt;
    }
    auto value = std::string_view(received_).substr(at + kHeader.size(), header_end - (at + kHeader.size()));
    if (const auto line_end = value.find_first_of("\r\n"); line_end != std::string_view::npos) {
      value = value.substr(0, line_end);
    }

    const auto declared = parse_number(value);
    ContentLength length;
    if (!declared || *declared < 0) {
      length.bad = true;
      return length;
    }
    length.bytes = static_cast<std::size_t>(*declared);
    return length;
  }

  void handle() {
    rtsp::RTSP_PACKET reply;
    try {
      reply = dispatch();
    } catch (const std::exception &error) {
      // Nothing a client sends may take the server down: Wolf died on a std::stoul
      // here in production, so every path out of a handler ends in a reply.
      logs::log(logs::error, "[RTSP] the request from {} failed: {}", client_ip_, error.what());
      reply = response(500, "INTERNAL SERVER ERROR", 0);
    } catch (...) {
      logs::log(logs::error, "[RTSP] the request from {} failed with an unknown exception", client_ip_);
      reply = response(500, "INTERNAL SERVER ERROR", 0);
    }
    answer(reply, true);
  }

  rtsp::RTSP_PACKET dispatch() {
    const auto request = rtsp::parse(received_);
    if (!request) {
      logs::log(logs::warning, "[RTSP] unparsable request from {}", client_ip_);
      return response(400, "BAD REQUEST", 0);
    }

    // The device is the one that owns this TCP peer address, never one the
    // request names itself: Wolf matched the request's uri and Host header too, so
    // any client could take a session whose ip was empty, and one bad client took
    // the server's memory with it (docs/upstream-drafts/wolf-rtsp-empty-fake-ip.md).
    if (!device_for_ip_) {
      logs::log(logs::error, "[RTSP] no device lookup is configured");
      return response(500, "INTERNAL SERVER ERROR", request->seq_number);
    }
    const auto target = device_for_ip_(client_ip_);
    if (!target) {
      logs::log(logs::warning, "[RTSP] {} from {}, which has not launched anything", request->request.cmd,
                client_ip_);
      return response(454, "SESSION NOT FOUND", request->seq_number);
    }

    const auto &command = request->request.cmd;
    if (command == "OPTIONS" || command == "PLAY") {
      return ok(request->seq_number);
    }
    if (command == "DESCRIBE") {
      return describe(request->seq_number);
    }
    if (command == "SETUP") {
      return setup(*request, ports_, *target);
    }
    if (command == "ANNOUNCE") {
      return announce(*request, target->device);
    }
    logs::log(logs::warning, "[RTSP] command {} is not one we serve", command);
    return response(404, "NOT FOUND", request->seq_number);
  }

  rtsp::RTSP_PACKET announce(const rtsp::RTSP_PACKET &request, const std::string &device) {
    StreamConfig config;
    try {
      config = parse_announce(request);
    } catch (const AnnounceError &error) {
      // The reason only, never the SDP: this is the path a client picks its own
      // input for, and the log is not the place for the body it sent.
      logs::log(logs::warning, "[RTSP] refusing the ANNOUNCE from {}: {}", client_ip_, error.what());
      return response(400, "BAD REQUEST", request.seq_number);
    }

    if (on_announce_) {
      try {
        on_announce_(device, config);
      } catch (const std::exception &error) {
        // Task 8 starts the stream here; a screen that will not open is the
        // device's failure, not the server's.
        logs::log(logs::error, "[RTSP] could not start a stream for {}: {}", device, error.what());
        return response(500, "INTERNAL SERVER ERROR", request.seq_number);
      }
    }

    logs::log(logs::info, "[RTSP] {} streams {} at {}x{}x{} from {}", device,
              config.codec == Codec::HEVC ? "HEVC" : "H.264", config.width, config.height, config.fps, client_ip_);
    return ok(request.seq_number);
  }

  void answer(const rtsp::RTSP_PACKET &packet, bool then_close) {
    // The bytes have to outlive the write, and a reply the peer already reset on
    // is logged and dropped.
    auto raw = std::make_shared<const std::string>(rtsp::to_string(packet));
    logs::log(logs::trace, "[RTSP] answering {} with {} bytes", client_ip_, raw->size());
    asio::async_write(socket_, asio::buffer(*raw),
                      [self = shared_from_this(), raw, then_close](const boost::system::error_code &error,
                                                                   std::size_t /*written*/) {
                        if (error) {
                          logs::log(logs::debug, "[RTSP] the answer to {} did not arrive: {}", self->client_ip_,
                                    error.message());
                        }
                        if (then_close) {
                          self->close();
                        }
                      });
  }

  /// A graceful close: Moonlight reads until the FIN to know the reply is over,
  /// and closing a socket the peer already reset throws ENOTCONN on some systems
  /// (Wolf's net.hpp cites the Stack Overflow thread). Never throws from here.
  void close() {
    deadline_.cancel();
    boost::system::error_code ignored;
    socket_.shutdown(tcp::socket::shutdown_both, ignored);
    socket_.close(ignored);
  }

  tcp::socket socket_;
  asio::steady_timer deadline_;
  std::array<char, kReadChunk> chunk_{};
  std::string received_;
  std::string client_ip_;
  Ports ports_;
  Rtsp::DeviceForIp device_for_ip_;
  Rtsp::OnAnnounce on_announce_;
  std::chrono::milliseconds read_timeout_;
};

} // namespace

// --- The parsed ANNOUNCE -----------------------------------------------------

StreamConfig parse_announce(const rtsp::RTSP_PACKET &packet) {
  const auto args = announce_args(packet);

  StreamConfig config;

  // The viewport and frame rate are what the client's display asks for; without
  // them there is nothing to encode, so they are the three required fields.
  config.width = required(args, "x-nv-video[0].clientViewportWd", 1, 7680);
  config.height = required(args, "x-nv-video[0].clientViewportHt", 1, 4320);
  config.fps = required(args, "x-nv-video[0].maxFPS", 1, 480);

  // Moonlight's bitStreamFormat: 0 H.264, 1 HEVC, 2 AV1.
  switch (get(args, "x-nv-vqos[0].bitStreamFormat", 0)) {
  case 0:
    config.codec = Codec::H264;
    break;
  case 1:
    config.codec = Codec::HEVC;
    break;
  case 2:
    throw AnnounceError("ANNOUNCE asked for AV1, which this server does not encode");
  default:
    throw AnnounceError("ANNOUNCE asked for a video format this server does not know");
  }

  // Wolf's get_audio_mode: 2, 5.1 or 7.1, and anything else decoded as stereo with
  // a warning, because those are the Opus channel mappings Moonlight knows.
  const auto audio_channels = get(args, "x-nv-audio.surround.numChannels", 2);
  if (audio_channels == 6 || audio_channels == 8) {
    config.audio_channels = audio_channels;
  } else {
    if (audio_channels != 2) {
      logs::log(logs::warning, "[RTSP] Moonlight asked for {} audio channels, using stereo", audio_channels);
    }
    config.audio_channels = 2;
  }

  config.fec_percentage = kFecPercentage;
  config.packet_size = optional(args, "x-nv-video[0].packetSize", 1392, 16, 65535);
  // Moonlight clients always send minRequiredFecPackets=2 (moonlight-common-c's
  // SdpGenerator) so that a one-packet frame still gets parity packets.
  config.min_fec_packets = optional(args, "x-nv-vqos[0].fec.minRequiredFecPackets", 2, 0, 256);
  config.slices = optional(args, "x-nv-video[0].videoEncoderSlicesPerFrame", 1, 1, 32);
  config.audio_packet_ms = optional(args, "x-nv-aqos.packetDuration", 5, 1, 20);

  // Moonlight's encoderCscMode: bit 0 is the range, the rest is the colour space.
  const auto csc = optional(args, "x-nv-video[0].encoderCscMode", 0, 0, 5);
  config.full_range = (csc & 0x1) != 0;
  config.colorspace = csc >> 1;

  // Wolf's default feature flags are the ones Moonlight itself sends; bit 0x20
  // asks for encrypted audio.
  config.encrypt_audio = (get(args, "x-nv-general.featureFlags", 167) & 0x20) != 0;

  // Wolf's bitrate arithmetic (rtsp/commands.hpp at dfbcda0), kept as it is: when
  // the client sends the bitrate the user picked, divide it by the FEC overhead,
  // take off what the audio channels need (96 kbit/s each, at most a fifth) and
  // then 500 kbit/s for A/V overhead (at most a tenth).
  long bitrate = optional(args, "x-nv-vqos[0].bw.maximumBitrateKbps", 15500, 1, 1000000);
  if (const auto configured = args.find("x-ml-video.configuredBitrateKbps");
      configured != args.end() && configured->second > 0 && configured->second <= 1000000) {
    bitrate = configured->second;
    if (kFecPercentage <= 80) {
      bitrate /= 100.f / (100 - kFecPercentage);
    }
    const auto audio_adjustment = static_cast<std::int64_t>(96) * config.audio_channels;
    bitrate -= std::min<std::int64_t>(audio_adjustment, bitrate / 5);
    bitrate -= std::min<std::int64_t>(500, bitrate / 10);
    logs::log(logs::debug, "[RTSP] adjusted the video bitrate to {} kbit/s", bitrate);
  }
  config.bitrate_kbps = static_cast<int>(bitrate);
  return config;
}

std::string normalize_peer_ip(std::string_view address) {
  static constexpr std::string_view kMappedPrefix = "::ffff:";
  if (address.size() <= kMappedPrefix.size()) {
    return std::string(address);
  }
  bool mapped = true;
  for (std::size_t index = 0; index < kMappedPrefix.size(); ++index) {
    mapped = mapped && std::tolower(static_cast<unsigned char>(address[index])) == kMappedPrefix[index];
  }
  if (!mapped) {
    return std::string(address);
  }

  const auto rest = address.substr(kMappedPrefix.size());
  // Only a dotted quad is the IPv4 form; ::ffff:0:1 is a different address, and
  // asio prints it in its own way.
  const auto is_dotted_quad = std::count(rest.begin(), rest.end(), '.') == 3 &&
                              std::all_of(rest.begin(), rest.end(), [](char character) {
                                return std::isdigit(static_cast<unsigned char>(character)) || character == '.';
                              });
  return is_dotted_quad ? std::string(rest) : std::string(address);
}

// --- The server --------------------------------------------------------------

struct Rtsp::Impl {
  Impl(int base_port, DeviceForIp device_lookup, OnAnnounce announce_handler, std::chrono::milliseconds read_timeout)
      : ports{base_port + kRtspOffset, base_port + kVideoOffset, base_port + kAudioOffset, base_port + kControlOffset},
        device_for_ip(std::move(device_lookup)), on_announce(std::move(announce_handler)),
        read_timeout(read_timeout) {}

  void start() {
    bind_acceptor();
    accept();
    thread = std::thread([this] { serve(); });
    logs::log(logs::info, "RTSP server listening on port {}", ports.rtsp);
  }

  void stop() {
    // Closing the acceptor ends the accept loop and stopping the io_context drops
    // the pending reads, so the serving thread returns instead of waiting for a
    // client that may never come.
    boost::system::error_code ignored;
    acceptor.close(ignored);
    io.stop();
  }

  void wait() {
    if (thread.joinable()) {
      thread.join();
    }
  }

private:
  /// Binds base_port + 21 in the calling thread: a busy port has to reach the
  /// caller as an exception (as run_http does), because as a thread it would be
  /// std::terminate, and Wolf's version logged the failure and left the RTSP port
  /// dead until a restart.
  void bind_acceptor() {
    const auto port = static_cast<unsigned short>(ports.rtsp);
    boost::system::error_code error;

    // Dual stack first: a client reaches the server over either stack, and an
    // IPv4 peer then arrives as ::ffff:a.b.c.d (which normalize_peer_ip undoes).
    acceptor.open(tcp::v6(), error);
    if (!error) {
      acceptor.set_option(asio::ip::v6_only(false), error);
      if (!error) {
        acceptor.set_option(asio::socket_base::reuse_address(true), error);
      }
      if (!error) {
        acceptor.bind(tcp::endpoint(tcp::v6(), port), error);
      }
      if (error) {
        // A host with IPv6 switched off still serves every Moonlight client that
        // can reach the HTTP port, which listens on IPv4 only.
        logs::log(logs::debug, "[RTSP] no dual-stack listener ({}), serving IPv4 only", error.message());
        acceptor.close(error);
      }
    }
    if (!acceptor.is_open()) {
      acceptor.open(tcp::v4(), error);
      if (!error) {
        acceptor.set_option(asio::socket_base::reuse_address(true), error);
      }
      if (!error) {
        acceptor.bind(tcp::endpoint(tcp::v4(), port), error);
      }
    }
    if (error) {
      throw boost::system::system_error(error, std::format("RTSP cannot listen on port {}", ports.rtsp));
    }
    acceptor.listen(asio::socket_base::max_listen_connections, error);
    if (error) {
      throw boost::system::system_error(error, std::format("RTSP cannot listen on port {}", ports.rtsp));
    }
  }

  void accept() {
    if (!acceptor.is_open()) {
      return; // stopped
    }
    auto connection = std::make_shared<Connection>(io, ports, device_for_ip, on_announce, read_timeout);
    acceptor.async_accept(connection->socket(), [this, connection](const boost::system::error_code &error) {
      if (error) {
        if (error == asio::error::operation_aborted) {
          return; // stop() closed the acceptor
        }
        // A failed accept is usually the process being out of descriptors, which
        // the HTTP servers and the streams in this process share: re-arming at once
        // would spin this thread at 100% for as long as that lasts, taking the rest
        // of the server with it. Wait before trying again.
        logs::log(logs::warning, "[RTSP] accept failed: {}, retrying in {} ms", error.message(),
                  kAcceptRetryDelay.count());
        accept_retry_.expires_after(kAcceptRetryDelay);
        accept_retry_.async_wait([this](const boost::system::error_code &retry_error) {
          if (!retry_error) {
            accept();
          }
        });
        return;
      }
      // Re-arm before serving this connection, so whatever goes wrong in it cannot
      // stop the port from accepting the next one.
      accept();
      try {
        connection->start();
      } catch (const std::exception &serving_error) {
        logs::log(logs::warning, "[RTSP] error serving a connection: {}", serving_error.what());
      }
    });
  }

  void serve() {
    // One misbehaving handler must never end the RTSP port: log it and resume, as
    // Wolf's run_server does.
    while (true) {
      try {
        io.run();
        return; // stopped
      } catch (const std::exception &error) {
        logs::log(logs::warning, "[RTSP] a connection handler threw: {}", error.what());
      } catch (...) {
        logs::log(logs::warning, "[RTSP] a connection handler threw an unknown exception");
      }
    }
  }

public:
  Ports ports;
  DeviceForIp device_for_ip;
  OnAnnounce on_announce;
  std::chrono::milliseconds read_timeout;
  asio::io_context io;
  tcp::acceptor acceptor{io};
  asio::steady_timer accept_retry_{io};
  std::thread thread;
};

Rtsp::Rtsp(int base_port, DeviceForIp device_for_ip, OnAnnounce on_announce, std::chrono::milliseconds read_timeout)
    : impl_(std::make_unique<Impl>(base_port, std::move(device_for_ip), std::move(on_announce), read_timeout)) {}

Rtsp::~Rtsp() {
  impl_->stop();
  impl_->wait();
}

void Rtsp::start() {
  impl_->start();
}

void Rtsp::stop() {
  impl_->stop();
}

void Rtsp::wait() {
  impl_->wait();
}

int Rtsp::rtsp_port() const {
  return impl_->ports.rtsp;
}

int Rtsp::video_port() const {
  return impl_->ports.video;
}

int Rtsp::audio_port() const {
  return impl_->ports.audio;
}

int Rtsp::control_port() const {
  return impl_->ports.control;
}

void run_rtsp(int base_port, Rtsp::DeviceForIp device_for_ip, Rtsp::OnAnnounce on_announce) {
  Rtsp rtsp(base_port, std::move(device_for_ip), std::move(on_announce), kDefaultReadTimeout);
  rtsp.start();
  rtsp.wait();
}

} // namespace couchdogs
