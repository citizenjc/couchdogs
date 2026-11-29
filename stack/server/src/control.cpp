// Adapted from Wolf (games-on-whales/wolf, MIT) src/moonlight-server/control/control.cpp and src/moonlight-server/control/input_handler.cpp at dfbcda0; changes: matched on the connect data alone, pads handed to padd instead of to inputtino, mouse/keyboard/touch forwarded to the screen's input daemon instead of inputtino devices, launch endings told to the channel by the session layer instead of the event bus, every received size checked, pen and the rest dropped: see third_party/wolf/ORIGIN.
//
// Couchdogs' Moonlight control channel (M6a Task 9). See control.hpp for what it
// is and how it differs from Wolf's.

#include <control.hpp>

#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstring>
#include <filesystem>
#include <format>
#include <future>
#include <map>
#include <mutex>
#include <optional>
#include <set>
#include <stdexcept>
#include <string>
#include <string_view>
#include <thread>
#include <utility>
#include <vector>

#include <boost/endian/conversion.hpp>
#include <boost/json.hpp>
#include <crypto/crypto/crypto.hpp>
#include <enet/enet.h>
#include <helpers/logger.hpp>
#include <helpers/utils.hpp>

#include <key_hold.hpp>

namespace couchdogs {

// Moonlight's control packets, named once so the code below reads as the protocol
// does.
using moonlight::control::ControlEncryptedPacket;
using moonlight::control::ControlPacket;
using moonlight::control::ControlRumblePacket;
using moonlight::control::ControlTerminatePacket;
using moonlight::control::GCM_TAG_SIZE;
using moonlight::control::MAX_PAYLOAD_SIZE;
namespace pkts = moonlight::control::pkts;

namespace {

/// ENet connects for a household's devices and their pads; Wolf used 20.
constexpr std::size_t kMaxPeers = 20;
/// Moonlight's channels per peer (it uses two).
constexpr std::size_t kChannels = 2;
/// Moonlight numbers its controllers 0 to 3; padd's router only knows those.
constexpr int kMaxPad = 3;
/// Wolf's GCM IV is a 16-byte buffer with the sequence number's low byte first:
/// moonlight-common-c truncates its sequence into the first byte on purpose
/// ("it's what Nvidia does"), so this matches what a real client sends.
constexpr int kIvSize = 16;

/// The control packet a received buffer starts with, or nothing when it is too
/// short to hold one. Reading through a copy keeps a short packet from reaching
/// the struct's own fields.
std::optional<ControlPacket> packet_header(const void *data, std::size_t size) {
  if (size < sizeof(ControlPacket)) {
    return std::nullopt;
  }
  ControlPacket header{};
  std::memcpy(&header, data, sizeof(header));
  return header;
}

/// Moonlight's controller type as padd's face-button family (ADR 0046). An
/// unknown type, and a client that sends no arrival, reads as Xbox.
std::string controller_family(pkts::CONTROLLER_TYPE type) {
  switch (type) {
  case pkts::PS:
    return "playstation";
  case pkts::NINTENDO:
    return "nintendo";
  default:
    return "xbox";
  }
}

void init_enet() {
  static std::once_flag once;
  std::call_once(once, [] {
    if (enet_initialize() != 0) {
      throw std::runtime_error("ENet could not start");
    }
  });
}

/// Disconnects every peer and destroys the host (Wolf's free_host).
void free_host(ENetHost *host) {
  for (ENetPeer *peer = host->peers; peer != host->peers + host->peerCount; ++peer) {
    if (peer->state != ENET_PEER_STATE_DISCONNECTED) {
      enet_peer_disconnect_now(peer, 0);
    }
  }
  enet_host_destroy(host);
}

/// What the channel knows about one connected client. Only the service thread
/// touches it, so it needs no lock.
struct Peer {
  std::string device;
  std::array<std::uint8_t, 16> aes_key{};
  /// The launch this peer connected with (Moonlight's connect data, which is
  /// also what a launch-ended notification names).
  std::uint32_t connect_data = 0;
  /// Our own outgoing sequence number (rumble, termination): Moonlight reads it
  /// as the packet's IV.
  std::uint32_t sequence = 0;
  /// Pads padd has been told about, one bit per Moonlight pad number: what a
  /// leave must release.
  std::uint8_t known = 0;
  /// Input types already reported for this session, so a mouse or a keyboard
  /// costs one log line rather than one per event.
  std::set<int> reported_types;
  bool reported_unencrypted = false;
  /// The input daemon's socket this peer's mouse, keys and touch went to last.
  /// A join moves it to the joined screen, and the old one is told to let go
  /// before the new one is used (ADR 0028). Empty until the first event.
  std::filesystem::path input_socket;
  /// This client's keyboard, for a lone Escape held as Home (ADR 0033, amended):
  /// which keys it holds down, and when its Escape became a hold.
  KeyHold keys;
  /// A left press the join ring's menu took: its release is dropped and the flag
  /// cleared. The press and release arrive as separate packets and the stream's
  /// state may change between them, so the release never asks tap_at again.
  bool left_eaten = false;
  /// Touch fingers whose down the menu took: their moves, up and cancel are
  /// dropped until the finger leaves (a tap that opened the menu, or did an item,
  /// is not also a click in the app).
  std::set<std::uint32_t> eaten_touches;
};

/// Work for the service thread, queued by threads that must not touch ENet: a
/// launch that ended (any HTTP or signal thread) and a rumble (padd's reader).
struct Command {
  enum class Kind { terminate, rumble } kind = Kind::terminate;
  std::string device;
  /// terminate: the launch that ended, so a newer peer for the same device is
  /// left alone after a relaunch.
  std::uint32_t connect_data = 0;
  int pad = 0;
  std::uint16_t low = 0;
  std::uint16_t high = 0;
};

} // namespace

std::string encrypt_control_packet(const std::array<std::uint8_t, 16> &aes_key, std::uint32_t sequence,
                                   std::string_view payload) {
  std::array<std::uint8_t, kIvSize> iv{};
  iv[0] = static_cast<std::uint8_t>(sequence & 0xFF);
  if (payload.size() + sizeof(sequence) + GCM_TAG_SIZE > MAX_PAYLOAD_SIZE) {
    throw std::runtime_error("a control packet this large is not one Moonlight sends");
  }
  const auto key = std::string_view(reinterpret_cast<const char *>(aes_key.data()), aes_key.size());
  const auto iv_bytes = std::string_view(reinterpret_cast<const char *>(iv.data()), iv.size());
  auto [encrypted, tag] = crypto::aes_encrypt_gcm(payload, key, iv_bytes, kIvSize);

  ControlEncryptedPacket packet{};
  packet.header.type = pkts::ENCRYPTED;
  packet.header.length = boost::endian::native_to_little(
      static_cast<std::uint16_t>(sizeof(sequence) + GCM_TAG_SIZE + encrypted.size()));
  packet.seq = boost::endian::native_to_little(sequence);
  std::memcpy(packet.gcm_tag, tag.data(), GCM_TAG_SIZE);
  std::memcpy(packet.payload, encrypted.data(), encrypted.size());
  return {reinterpret_cast<const char *>(&packet), packet.full_size()};
}

std::string decrypt_control_packet(const ControlEncryptedPacket &packet,
                                   const std::array<std::uint8_t, 16> &aes_key) {
  std::array<std::uint8_t, kIvSize> iv{};
  iv[0] = static_cast<std::uint8_t>(boost::endian::little_to_native(packet.seq) & 0xFF);
  const auto key = std::string_view(reinterpret_cast<const char *>(aes_key.data()), aes_key.size());
  return crypto::aes_decrypt_gcm(packet.encrypted_msg(), key,
                                 std::string_view(packet.gcm_tag, GCM_TAG_SIZE),
                                 std::string_view(reinterpret_cast<const char *>(iv.data()), iv.size()), kIvSize);
}

struct Control::Impl {
  int port;
  SessionManager &sessions;
  PaddClient &padd;
  InputClient &input;
  std::chrono::milliseconds poll;
  ENetHost *host = nullptr;
  std::thread thread;
  std::atomic<bool> stopping{false};
  std::mutex stop_mutex;

  /// Connected clients, by ENet peer and by device (one connection per device).
  std::map<ENetPeer *, Peer> peers;
  std::map<std::string, ENetPeer *> by_device;

  std::mutex commands_mutex;
  std::vector<Command> commands;

  Impl(int port, SessionManager &sessions, PaddClient &padd, InputClient &input,
       std::chrono::milliseconds poll)
      : port(port), sessions(sessions), padd(padd), input(input), poll(poll) {}

  void queue(Command command) {
    std::lock_guard lock(commands_mutex);
    commands.push_back(std::move(command));
  }

  /// The datagrams and terminations queued by other threads, on this one: ENet is
  /// not thread-safe, so nothing else may write to a peer.
  void flush_commands() {
    std::vector<Command> pending;
    {
      std::lock_guard lock(commands_mutex);
      pending.swap(commands);
    }
    for (const auto &command : pending) {
      if (command.kind == Command::Kind::terminate) {
        end_launch(command.device, command.connect_data);
      } else {
        send_rumble(command);
      }
    }
  }

  void send_encrypted(ENetPeer *peer, Peer &state, std::string_view plaintext) {
    std::string bytes;
    try {
      bytes = encrypt_control_packet(state.aes_key, state.sequence, plaintext);
    } catch (const std::exception &error) {
      // Never the payload: it is a pad state or a termination, and the reason
      // (an OpenSSL error) is all that matters.
      logs::log(logs::warning, "[control {}] cannot encrypt an outgoing packet: {}", state.device, error.what());
      return;
    }
    ++state.sequence;
    auto *packet = enet_packet_create(bytes.data(), bytes.size(), ENET_PACKET_FLAG_RELIABLE);
    if (packet == nullptr) {
      return;
    }
    if (enet_peer_send(peer, 0, packet) < 0) {
      enet_packet_destroy(packet); // the peer is gone; its disconnect follows
    }
  }

  /// Tells padd every pad this peer had is gone: a held button must not stay held
  /// in the app nobody is looking at.
  void release_pads(Peer &state) {
    for (int pad = 0; pad <= kMaxPad; ++pad) {
      if ((state.known & (1u << pad)) != 0) {
        padd.leave(state.device, pad);
        state.known &= static_cast<std::uint8_t>(~(1u << pad));
        on_stream(state, [&](Stream &stream) { stream.set_pad(pad, false); });
      }
    }
  }

  /// The same for the input daemon: every button and key it holds for this device
  /// goes up, and a touch gesture is cancelled without a click.
  void release_input(Peer &state) {
    if (!state.input_socket.empty()) {
      input.release(state.input_socket, state.device);
      state.input_socket.clear();
    }
  }

  /// One input datagram for the screen the device is watching now (ADR 0028): its
  /// own, or the one it joined. A join moves it, and the screen that had the
  /// device's mouse and keys is told to let go first, so nothing stays held there.
  /// `delivery` is the retry the state-changing ops get: a dropped key up leaves
  /// Xwayland autorepeating in the app.
  void send_input(Peer &state, const boost::json::object &datagram,
                  InputDelivery delivery = InputDelivery::kDropWhenFull) {
    // Asked per event rather than cached at connect: a join changes the answer
    // within the source poll's second, and the lookup is a map read.
    const auto target = sessions.control_target(state.connect_data);
    if (!target) {
      return; // the launch ended: there is no screen to drive
    }
    const auto socket = input_socket_for(target->screen_socket);
    if (socket.empty()) {
      return;
    }
    if (state.input_socket != socket) {
      release_input(state);
      state.input_socket = socket;
    }
    // Every datagram names its device: two devices on one screen each keep their
    // own gesture, held keys and held buttons (M1). Copied because the caller's
    // object is const; this is one small object per event.
    auto with_device = datagram;
    with_device["dev"] = state.device;
    // Serialized here and never logged: it is a person's input.
    input.send(socket, boost::json::serialize(with_device), delivery);
  }

  /// Tells the device's stream about its mouse, so the stream draws the pointer
  /// Gamescope's capture leaves out (marker.hpp, ADR 0028). Nothing before the
  /// client's ANNOUNCE built a stream, or after the launch ended.
  template <typename Apply> void on_stream(Peer &state, Apply &&apply) {
    const auto target = sessions.control_target(state.connect_data);
    if (target && target->stream) {
      apply(*target->stream);
    }
  }

  /// An input op's JSON object: `{"op": name}` with the fields the daemon reads.
  static boost::json::object op(std::string_view name) {
    boost::json::object datagram;
    datagram["op"] = std::string(name);
    return datagram;
  }

  /// One key datagram for the screen's input daemon. A key up is retried while the
  /// daemon's queue is full: a dropped key up leaves Xwayland autorepeating in the
  /// app.
  void send_key(Peer &peer, int vk, bool down) {
    auto datagram = op("key");
    datagram["vk"] = static_cast<std::int64_t>(vk);
    datagram["down"] = down;
    send_input(peer, datagram, InputDelivery::kRetryWhenFull);
  }

  /// What a keyboard event asked for (key_hold.hpp): the device's Escape, then the
  /// event's own key, then what padd has to know about the hold. An Escape that
  /// was held back goes on before the key that ended its hold, so the app sees the
  /// order the client sent. padd gets the hold, never the keys: Home, Leave and the
  /// pill are its own, the same ones a pad's lone Back gets.
  void apply_keys(Peer &peer, int vk, const KeyHold::Actions &actions) {
    if (actions.escape_down) {
      send_key(peer, KeyHold::kEscape, true);
    }
    if (actions.escape_up) {
      send_key(peer, KeyHold::kEscape, false);
    }
    if (actions.key_down) {
      send_key(peer, vk, true);
    }
    if (actions.key_up) {
      send_key(peer, vk, false);
    }
    if (actions.hold_start) {
      padd.key_hold(peer.device, PaddClient::KeyHoldOp::start);
    }
    if (actions.hold_cancel) {
      padd.key_hold(peer.device, PaddClient::KeyHoldOp::cancel);
    }
    if (actions.home) {
      padd.key_hold(peer.device, PaddClient::KeyHoldOp::home);
    }
  }

  /// The holds' own timing (a progress notice, Home, a passed-on tap's release):
  /// the service loop is this channel's clock and runs every `poll`, so a still
  /// keyboard still reaches Home.
  void tick_keys() {
    const auto now = std::chrono::steady_clock::now();
    for (auto &entry : peers) {
      const auto actions = entry.second.keys.tick(now);
      if (actions.any()) {
        apply_keys(entry.second, KeyHold::kEscape, actions);
      }
    }
  }

  static double clamp01(double value) { return std::clamp(value, 0.0, 1.0); }

  void forget(ENetPeer *peer) {
    const auto it = peers.find(peer);
    if (it == peers.end()) {
      return;
    }
    release_pads(it->second);
    release_input(it->second);
    // A client that leaves mid hold never sends the release that ends it.
    apply_keys(it->second, KeyHold::kEscape, it->second.keys.drop());
    const auto device = it->second.device;
    peers.erase(it);
    const auto at = by_device.find(device);
    if (at != by_device.end() && at->second == peer) {
      by_device.erase(at);
    }
  }

  void drop_peer(ENetPeer *peer, std::string_view reason) {
    const auto it = peers.find(peer);
    if (it == peers.end()) {
      enet_peer_disconnect_now(peer, 0);
      return;
    }
    logs::log(logs::info, "[control {}] {}", it->second.device, reason);
    forget(peer);
    enet_peer_disconnect_now(peer, 0);
  }

  /// A launch left the session layer (relaunch, cancel, stop_all): Moonlight's
  /// termination packet back to that launch's client, then the peer goes and its
  /// pads are released. A newer peer for the same device has different connect
  /// data and is not touched.
  void end_launch(const std::string &device, std::uint32_t connect_data) {
    const auto at = by_device.find(device);
    if (at == by_device.end()) {
      return;
    }
    ENetPeer *peer = at->second;
    const auto it = peers.find(peer);
    if (it == peers.end() || it->second.connect_data != connect_data) {
      return;
    }
    logs::log(logs::info, "[control {}] the launch ended, terminating its client", device);
    const ControlTerminatePacket packet{};
    send_encrypted(peer, it->second, std::string_view(reinterpret_cast<const char *>(&packet), sizeof(packet)));
    // The termination has to arrive before the connection ends: a plain
    // disconnect_now() resets the peer and throws away what is still queued for
    // it, which lost the packet when the client read both in one wake-up. Asking
    // ENet to disconnect later sends the disconnect once the packet is acked.
    // The peer is forgotten here either way, so nothing more reaches padd for it.
    enet_host_flush(host);
    forget(peer);
    enet_peer_disconnect_later(peer, 0);
  }

  void send_rumble(const Command &command) {
    const auto at = by_device.find(command.device);
    if (at == by_device.end()) {
      return; // the device left: nothing to rumble
    }
    const auto it = peers.find(at->second);
    if (it == peers.end()) {
      return;
    }
    ControlRumblePacket packet{};
    packet.header.type = pkts::RUMBLE_DATA;
    packet.header.length = boost::endian::native_to_little(
        static_cast<std::uint16_t>(sizeof(ControlRumblePacket) - sizeof(ControlPacket)));
    packet.controller_number = boost::endian::native_to_little(static_cast<std::uint16_t>(command.pad));
    packet.low_freq = boost::endian::native_to_little(command.low);
    packet.high_freq = boost::endian::native_to_little(command.high);
    send_encrypted(at->second, it->second, std::string_view(reinterpret_cast<const char *>(&packet), sizeof(packet)));
  }

  void on_connect(const ENetEvent &event) {
    const auto target = sessions.control_target(event.data);
    if (!target) {
      // The connect data is the session match, so it is never logged, and the
      // client gets no reason either.
      logs::log(logs::warning, "[control] a client connected with data no launch owns: disconnecting it");
      enet_peer_disconnect_now(event.peer, 0);
      return;
    }
    // One connection per device: a client that reconnected before its old peer
    // timed out replaces it, or two peers would drive one device's pads.
    const auto at = by_device.find(target->device);
    if (at != by_device.end() && at->second != event.peer) {
      drop_peer(at->second, "replaced by a new connection");
    }
    Peer state;
    state.device = target->device;
    state.aes_key = target->aes_key;
    state.connect_data = event.data;
    peers[event.peer] = state;
    by_device[state.device] = event.peer;
    logs::log(logs::info, "[control {}] connected", state.device);
  }

  /// An explicit disconnect or a timeout: the pads are released, so a device that
  /// dropped off Wi-Fi does not leave a button held, and the session layer stops
  /// the stream and releases the screen. A Moonlight client leaves a session on a
  /// plain disconnect (not a termination packet), so this is the usual end of a
  /// stream.
  void on_disconnect(ENetPeer *peer) {
    const auto it = peers.find(peer);
    if (it == peers.end()) {
      return;
    }
    const auto device = it->second.device;
    const auto connect_data = it->second.connect_data;
    logs::log(logs::info, "[control {}] disconnected", device);
    forget(peer);
    // After the pads' leave, and with the peer already forgotten: whatever the
    // session layer's release does, it cannot come back to this peer.
    sessions.disconnected(device, connect_data);
  }

  void on_receive(ENetPeer *peer, const ENetPacket *packet) {
    const auto it = peers.find(peer);
    if (it == peers.end()) {
      return; // an unrecognised peer is being disconnected
    }
    Peer &state = it->second;
    const auto header = packet_header(packet->data, packet->dataLength);
    if (!header) {
      logs::log(logs::warning, "[control {}] dropped a {} byte packet, too short for a header", state.device,
                packet->dataLength);
      return;
    }
    if (header->type != pkts::ENCRYPTED) {
      // Moonlight encrypts its control stream for a server that has a key; an
      // unencrypted packet cannot be trusted to be from this launch.
      if (!state.reported_unencrypted) {
        state.reported_unencrypted = true;
        logs::log(logs::warning, "[control {}] dropping unencrypted control packets (this client was not asked for a key)",
                  state.device);
      }
      return;
    }

    const auto &encrypted = *reinterpret_cast<const ControlEncryptedPacket *>(packet->data);
    if (!encrypted.fits_in(packet->dataLength)) {
      logs::log(logs::warning, "[control {}] dropped a {} byte encrypted packet whose header claims {} bytes",
                state.device, packet->dataLength, encrypted.full_size());
      return;
    }
    std::string plaintext;
    try {
      plaintext = decrypt_control_packet(encrypted, state.aes_key);
    } catch (const std::exception &) {
      // A wrong key or a tampered tag. Never the contents: this is a client's
      // encrypted input.
      logs::log(logs::warning, "[control {}] dropped a control packet that would not decrypt", state.device);
      return;
    }
    const auto inner = packet_header(plaintext.data(), plaintext.size());
    if (!inner) {
      return;
    }
    switch (inner->type) {
    case pkts::TERMINATION:
      // Moonlight's own goodbye (Quit app). The pads go, and the session layer
      // does what a disconnect does: stops the stream and releases the screen, so
      // the runner's idle timer starts. Moonlight's mobile clients do not send
      // this packet, only some desktop clients do.
      logs::log(logs::info, "[control {}] the client ended the stream", state.device);
      release_pads(state);
      sessions.disconnected(state.device, state.connect_data);
      break;
    case pkts::INPUT_DATA:
      on_input(state, plaintext);
      break;
    case pkts::IDR_FRAME: {
      // Asked for live: the ANNOUNCE may still have been on its way when the
      // client connected, so this cannot be cached at connect time.
      auto target = sessions.control_target(state.connect_data);
      if (target && target->stream) {
        target->stream->request_idr();
      }
      break;
    }
    default:
      break;
    }
  }

  void on_input(Peer &state, std::string_view plaintext) {
    if (plaintext.size() < sizeof(pkts::INPUT_PKT)) {
      return;
    }
    pkts::INPUT_PKT input{};
    std::memcpy(&input, plaintext.data(), sizeof(input));
    switch (input.type) {
    case pkts::CONTROLLER_ARRIVAL: {
      if (plaintext.size() < sizeof(pkts::CONTROLLER_ARRIVAL_PACKET)) {
        return;
      }
      pkts::CONTROLLER_ARRIVAL_PACKET arrival{};
      std::memcpy(&arrival, plaintext.data(), sizeof(arrival));
      const int pad = arrival.controller_number;
      if (pad > kMaxPad) {
        return;
      }
      if ((state.known & (1u << pad)) == 0) {
        padd.arrive(state.device, pad, controller_family(arrival.controller_type));
        state.known |= static_cast<std::uint8_t>(1u << pad);
        on_stream(state, [&](Stream &stream) { stream.set_pad(pad, true); });
      }
      break;
    }
    case pkts::CONTROLLER_MULTI: {
      if (plaintext.size() < sizeof(pkts::CONTROLLER_MULTI_PACKET)) {
        return;
      }
      pkts::CONTROLLER_MULTI_PACKET multi{};
      std::memcpy(&multi, plaintext.data(), sizeof(multi));
      // controller_number is a short on the wire; Moonlight only sends 0 to 3.
      const int pad = multi.controller_number;
      if (pad < 0 || pad > kMaxPad) {
        return;
      }
      const auto bit = static_cast<std::uint8_t>(1u << pad);
      if ((multi.active_gamepad_mask & bit) == 0) {
        // Moonlight's final packet for this pad (Wolf unplugged the device): the
        // pad is gone, so its held buttons are released now.
        if ((state.known & bit) != 0) {
          padd.leave(state.device, pad);
          state.known &= static_cast<std::uint8_t>(~bit);
          on_stream(state, [&](Stream &stream) { stream.set_pad(pad, false); });
        }
        return;
      }
      // Older clients send no arrival: the first state of a pad padd has not seen
      // announces it.
      if ((state.known & bit) == 0) {
        padd.arrive(state.device, pad);
        state.known |= bit;
        on_stream(state, [&](Stream &stream) { stream.set_pad(pad, true); });
      }
      padd.state(state.device, pad, multi);
      break;
    }
    case pkts::CONTROLLER_BATTERY: {
      if (plaintext.size() < sizeof(pkts::CONTROLLER_BATTERY_PACKET)) {
        return;
      }
      pkts::CONTROLLER_BATTERY_PACKET battery{};
      std::memcpy(&battery, plaintext.data(), sizeof(battery));
      const int pad = battery.controller_number;
      // Only for a pad padd knows: a battery alone must not make a pad there.
      if (pad > kMaxPad || (state.known & (1u << pad)) == 0) {
        return;
      }
      const int percent = battery.battery_percentage == pkts::BATTERY_PERCENTAGE_UNKNOWN
                              ? -1
                              : static_cast<int>(battery.battery_percentage);
      padd.battery(state.device, pad, percent, battery.battery_state == pkts::BATTERY_CHARGING);
      break;
    }
    default:
      // Everything a pad is not: the screen's mouse, keys and touch (below), or an
      // input this console does nothing with.
      on_mouse_or_key(state, input, plaintext);
      break;
    }
  }

  /// Mouse, scroll, keyboard and touch: JSON datagrams for the screen's input
  /// daemon (ADR 0028). Wolf's field use is kept (moonlight-common-c's byte
  /// orders), so what reached the app in the spike reaches it here.
  void on_mouse_or_key(Peer &state, const pkts::INPUT_PKT &input, std::string_view plaintext) {
    note_first(state, input, plaintext);
    switch (input.type) {
    case pkts::MOUSE_MOVE_REL: {
      if (plaintext.size() < sizeof(pkts::MOUSE_MOVE_REL_PACKET)) {
        return;
      }
      pkts::MOUSE_MOVE_REL_PACKET packet{};
      std::memcpy(&packet, plaintext.data(), sizeof(packet));
      auto datagram = op("rel");
      datagram["dx"] = static_cast<std::int64_t>(boost::endian::big_to_native(packet.delta_x));
      datagram["dy"] = static_cast<std::int64_t>(boost::endian::big_to_native(packet.delta_y));
      // Desktop Moonlight sends only relative moves: without this, X's pointer
      // stays where it was (a fresh screen's bottom-right corner) and a click
      // lands far from the pointer this stream draws.
      std::optional<std::pair<double, double>> sync;
      on_stream(state, [&](Stream &stream) { sync = stream.pointer_sync(); });
      if (sync) {
        auto put = op("abs");
        put["x"] = sync->first;
        put["y"] = sync->second;
        send_input(state, put, InputDelivery::kRetryWhenFull);
      }
      send_input(state, datagram);
      on_stream(state, [&](Stream &stream) {
        stream.pointer_by(static_cast<int>(datagram["dx"].as_int64()), static_cast<int>(datagram["dy"].as_int64()));
      });
      break;
    }
    case pkts::MOUSE_MOVE_ABS: {
      if (plaintext.size() < sizeof(pkts::MOUSE_MOVE_ABS_PACKET)) {
        return;
      }
      pkts::MOUSE_MOVE_ABS_PACKET packet{};
      std::memcpy(&packet, plaintext.data(), sizeof(packet));
      // The client sends its pointer in its own window's pixels, so the screen's
      // app gets a fraction of the whole screen.
      const auto width = boost::endian::big_to_native(packet.width);
      const auto height = boost::endian::big_to_native(packet.height);
      if (width <= 0 || height <= 0) {
        return;
      }
      auto datagram = op("abs");
      datagram["x"] = clamp01(static_cast<double>(boost::endian::big_to_native(packet.x)) / width);
      datagram["y"] = clamp01(static_cast<double>(boost::endian::big_to_native(packet.y)) / height);
      send_input(state, datagram);
      on_stream(state, [&](Stream &stream) { stream.pointer_to(datagram["x"].as_double(), datagram["y"].as_double()); });
      break;
    }
    case pkts::MOUSE_BUTTON_PRESS:
    case pkts::MOUSE_BUTTON_RELEASE: {
      if (plaintext.size() < sizeof(pkts::MOUSE_BUTTON_PACKET)) {
        return;
      }
      pkts::MOUSE_BUTTON_PACKET packet{};
      std::memcpy(&packet, plaintext.data(), sizeof(packet));
      // Moonlight numbers 1 to 5 (left, middle, right, X1, X2); the daemon maps
      // them to X's 1, 2, 3, 8, 9.
      if (packet.button < 1 || packet.button > 5) {
        return;
      }
      auto datagram = op("button");
      datagram["button"] = static_cast<std::int64_t>(packet.button);
      datagram["down"] = input.type == pkts::MOUSE_BUTTON_PRESS;
      // Only a left press can be a tap on the join ring or its menu (ADR 0033);
      // right and middle clicks are never eaten and never open anything.
      if (packet.button == 1) {
        if (input.type == pkts::MOUSE_BUTTON_PRESS) {
          // The click lands where the stream draws the pointer (a Moonlight
          // client may send only relative moves).
          Tap tap;
          on_stream(state, [&](Stream &stream) {
            const auto at = stream.pointer_position();
            tap = stream.tap_at(at.first, at.second);
          });
          if (tap.kind == Tap::Kind::open_menu || tap.kind == Tap::Kind::item) {
            sessions.menu(state.device, tap.kind == Tap::Kind::item ? tap.item : std::string());
            // The menu took the press, so its release must not become a click in
            // the app. The drawn pointer still shows.
            state.left_eaten = true;
            on_stream(state, [](Stream &stream) { stream.pointer_used(); });
            break;
          }
          state.left_eaten = false;
          if (tap.kind == Tap::Kind::dismiss) {
            sessions.menu(state.device, "dismiss");
            // The press itself goes on: dismissing the menu is not the app's
            // click's end.
          }
        } else if (state.left_eaten) {
          state.left_eaten = false;
          on_stream(state, [](Stream &stream) { stream.pointer_used(); });
          break;
        }
      }
      send_input(state, datagram, InputDelivery::kRetryWhenFull);
      on_stream(state, [](Stream &stream) { stream.pointer_used(); });
      break;
    }
    case pkts::MOUSE_SCROLL: {
      if (plaintext.size() < sizeof(pkts::MOUSE_SCROLL_PACKET)) {
        return;
      }
      pkts::MOUSE_SCROLL_PACKET packet{};
      std::memcpy(&packet, plaintext.data(), sizeof(packet));
      auto datagram = op("scroll");
      datagram["dy"] = static_cast<std::int64_t>(boost::endian::big_to_native(packet.scroll_amt1));
      send_input(state, datagram);
      on_stream(state, [](Stream &stream) { stream.pointer_used(); });
      break;
    }
    case pkts::MOUSE_HSCROLL: {
      if (plaintext.size() < sizeof(pkts::MOUSE_HSCROLL_PACKET)) {
        return;
      }
      pkts::MOUSE_HSCROLL_PACKET packet{};
      std::memcpy(&packet, plaintext.data(), sizeof(packet));
      auto datagram = op("hscroll");
      datagram["dx"] = static_cast<std::int64_t>(boost::endian::big_to_native(packet.scroll_amount));
      send_input(state, datagram);
      on_stream(state, [](Stream &stream) { stream.pointer_used(); });
      break;
    }
    case pkts::KEY_PRESS:
    case pkts::KEY_RELEASE: {
      if (plaintext.size() < sizeof(pkts::KEYBOARD_PACKET)) {
        return;
      }
      pkts::KEYBOARD_PACKET packet{};
      std::memcpy(&packet, plaintext.data(), sizeof(packet));
      // Moonlight always sets the high bit of its key code (Wolf masks it too);
      // the rest is a Windows virtual-key code.
      const auto raw = boost::endian::little_to_native(static_cast<std::uint16_t>(packet.key_code));
      const auto vk = static_cast<int>(raw & 0x7FFF);
      // A lone Escape held is this device's Home, exactly as a lone Back held is
      // its pad's (ADR 0033, amended): what the app may see of it is decided here,
      // and the Home, the Leave and the progress pill by padd.
      apply_keys(state, vk,
                 state.keys.key(vk, input.type == pkts::KEY_PRESS, std::chrono::steady_clock::now()));
      break;
    }
    case pkts::UTF8_TEXT: {
      // Moonlight sends only the bytes it has: the plaintext is the 12 byte input
      // header plus the text, never a full 44 byte struct (LiSendUtf8TextEvent
      // sets data_size to 4 + the text's length). Wolf takes the length from
      // data_size and so must we, or every on-screen keyboard character is lost.
      if (plaintext.size() < sizeof(pkts::INPUT_PKT)) {
        return;
      }
      const auto claimed = boost::endian::big_to_native(input.data_size);
      if (claimed < 4) {
        return;
      }
      // The bound is what is really here, which for a well-formed packet is
      // data_size - 4: a client that lies cannot make us read past the end.
      const auto length = std::min<std::size_t>(
          {static_cast<std::size_t>(claimed - 4), plaintext.size() - sizeof(pkts::INPUT_PKT),
           static_cast<std::size_t>(pkts::UTF8_TEXT_MAX_LEN)});
      if (length == 0) {
        return;
      }
      auto datagram = op("text");
      // A JSON string, which boost escapes; the daemon types it character by
      // character. Never logged.
      datagram["text"] =
          boost::json::string(std::string_view(plaintext.data() + sizeof(pkts::INPUT_PKT), length));
      send_input(state, datagram, InputDelivery::kRetryWhenFull);
      break;
    }
    case pkts::TOUCH: {
      if (plaintext.size() < sizeof(pkts::TOUCH_PACKET)) {
        return;
      }
      pkts::TOUCH_PACKET packet{};
      std::memcpy(&packet, plaintext.data(), sizeof(packet));
      const auto *event = touch_event(packet.event_type);
      if (event == nullptr) {
        return; // a hover or button-only event is not one of our fingers
      }
      const auto id = static_cast<std::uint32_t>(boost::endian::little_to_native(packet.pointer_id));
      const double x = clamp01(utils::from_netfloat(packet.x));
      const double y = clamp01(utils::from_netfloat(packet.y));
      const std::string_view kind(event);
      // Only a finger going down asks the stream (ADR 0033): the menu takes that
      // whole finger, so its move, up or cancel never becomes a click either.
      if (packet.event_type == pkts::TOUCH_EVENT_CANCEL_ALL) {
        // Cancel-all names no finger: forget ours and still send it on. The app
        // may hold fingers the menu never saw (this one was eaten), and a cancel
        // it does not get leaves them pressed in the app.
        state.eaten_touches.clear();
      } else if (kind == "down") {
        // Android reuses finger ids 0 and 1. A down for an id this session still
        // holds as eaten is a new finger whose up was lost, not the old one.
        state.eaten_touches.erase(id);
        Tap tap;
        on_stream(state, [&](Stream &stream) { tap = stream.tap_at(x, y); });
        if (tap.kind == Tap::Kind::open_menu || tap.kind == Tap::Kind::item) {
          sessions.menu(state.device, tap.kind == Tap::Kind::item ? tap.item : std::string());
          state.eaten_touches.insert(id);
          on_stream(state, [&](Stream &stream) { stream.pointer_touched(x, y); });
          break;
        }
        if (tap.kind == Tap::Kind::dismiss) {
          sessions.menu(state.device, "dismiss");
          // The down still reaches the app; the finger's moves and up follow it.
        }
      } else if (state.eaten_touches.contains(id)) {
        if (kind == "up" || kind == "cancel") {
          state.eaten_touches.erase(id);
        }
        on_stream(state, [&](Stream &stream) { stream.pointer_touched(x, y); });
        break;
      }
      auto datagram = op("touch");
      datagram["id"] = static_cast<std::int64_t>(id);
      datagram["event"] = std::string(event);
      datagram["x"] = x;
      datagram["y"] = y;
      // A finger going down, up or cancelled is state; a move is not.
      send_input(state, datagram, kind == "move" ? InputDelivery::kDropWhenFull
                                                  : InputDelivery::kRetryWhenFull);
      on_stream(state, [&](Stream &stream) { stream.pointer_touched(x, y); });
      break;
    }
    default:
      drop_inert(state, input.type);
      break;
    }
  }

  /// Moonlight's touch event as the daemon's op, or nullptr for one that is not a
  /// finger going down, moving or leaving. A hover is not a finger: Moonlight
  /// sends HOVER repeatedly while a pen or a hover-sensing screen moves without
  /// contact, and placing a finger there would press and drag, and click when it
  /// leaves (the review's I3). So hovering is ignored, as the comment always said.
  static const char *touch_event(pkts::TOUCH_EVENT_TYPE type) {
    switch (type) {
    case pkts::TOUCH_EVENT_HOVER:
    case pkts::TOUCH_EVENT_HOVER_LEAVE:
    case pkts::TOUCH_EVENT_BUTTON_ONLY:
      return nullptr;
    case pkts::TOUCH_EVENT_DOWN:
      return "down";
    case pkts::TOUCH_EVENT_MOVE:
      return "move";
    case pkts::TOUCH_EVENT_UP:
      return "up";
    case pkts::TOUCH_EVENT_CANCEL:
    case pkts::TOUCH_EVENT_CANCEL_ALL:
      // Cancelling the whole gesture: a click that was half done must not land.
      return "cancel";
    default:
      return nullptr;
    }
  }

  /// One line the first time a session sends each kind of mouse, key or touch
  /// input, and each touch event kind: what a client really sends for a tap
  /// differs by client and setting (a touchscreen can arrive as a relative
  /// mouse), and only the kinds say which. Never the payload.
  void note_first(Peer &state, const pkts::INPUT_PKT &input, std::string_view plaintext) {
    const char *what = nullptr;
    int key = input.type;
    switch (input.type) {
    case pkts::MOUSE_MOVE_REL: what = "relative mouse move"; break;
    case pkts::MOUSE_MOVE_ABS: what = "absolute mouse move"; break;
    case pkts::MOUSE_BUTTON_PRESS: what = "mouse button press"; break;
    case pkts::MOUSE_BUTTON_RELEASE: what = "mouse button release"; break;
    case pkts::MOUSE_SCROLL: what = "scroll"; break;
    case pkts::MOUSE_HSCROLL: what = "horizontal scroll"; break;
    case pkts::KEY_PRESS: what = "key press"; break;
    case pkts::KEY_RELEASE: what = "key release"; break;
    case pkts::UTF8_TEXT: what = "text"; break;
    case pkts::TOUCH: {
      if (plaintext.size() < sizeof(pkts::TOUCH_PACKET)) {
        return;
      }
      pkts::TOUCH_PACKET packet{};
      std::memcpy(&packet, plaintext.data(), sizeof(packet));
      // Its own key per event kind, outside the input type numbers.
      key = 0x7F000000 | packet.event_type;
      if (state.reported_types.insert(key).second) {
        logs::log(logs::info, "[control {}] first touch event of kind {}", state.device,
                  static_cast<unsigned>(packet.event_type));
      }
      return;
    }
    default: return; // drop_inert reports these
    }
    if (state.reported_types.insert(key).second) {
      logs::log(logs::info, "[control {}] first {} from this client", state.device, what);
    }
  }

  /// Input this console does nothing with (pen, controller touch/motion,
  /// haptics): one log line per kind per session, never the payload.
  void drop_inert(Peer &state, int type) {
    if (state.reported_types.insert(type).second) {
      logs::log(logs::info, "[control {}] ignoring input type 0x{:x}", state.device,
                static_cast<unsigned>(type));
    }
  }

  void handle(ENetEvent &event) {
    switch (event.type) {
    case ENET_EVENT_TYPE_CONNECT:
      on_connect(event);
      break;
    case ENET_EVENT_TYPE_DISCONNECT: // a client that left, or timed out
      on_disconnect(event.peer);
      break;
    case ENET_EVENT_TYPE_RECEIVE:
      on_receive(event.peer, event.packet);
      enet_packet_destroy(event.packet);
      break;
    case ENET_EVENT_TYPE_NONE:
      break;
    }
  }

  bool every_peer_gone() const {
    for (ENetPeer *peer = host->peers; peer != host->peers + host->peerCount; ++peer) {
      if (peer->state != ENET_PEER_STATE_DISCONNECTED) {
        return false;
      }
    }
    return true;
  }

  void run() {
    while (!stopping.load(std::memory_order_acquire)) {
      ENetEvent event{};
      const int ready = enet_host_service(host, &event, static_cast<enet_uint32>(poll.count()));
      if (ready < 0) {
        logs::log(logs::warning, "[control] ENet failed to serve the host");
      } else if (ready > 0) {
        handle(event);
      }
      flush_commands();
      tick_keys();
    }
    // A stop_all that queued its terminations just before stop() reached us still
    // gets them out, and then the hosts get a moment to finish the disconnects:
    // a client that reads the termination and the disconnect in one wake-up loses
    // the packet (ENet drops a peer's pending event when it resets it), so the
    // acks need to arrive first. Bounded well inside Docker's 10 s.
    flush_commands();
    enet_host_flush(host);
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(250);
    while (std::chrono::steady_clock::now() < deadline && !every_peer_gone()) {
      ENetEvent event{};
      if (enet_host_service(host, &event, 10) > 0) {
        handle(event);
      }
    }
  }
};

Control::Control(int port, SessionManager &sessions, PaddClient &padd, InputClient &input,
                 std::chrono::milliseconds poll)
    : impl_(std::make_unique<Impl>(port, sessions, padd, input, poll)) {}

Control::~Control() {
  stop();
}

void Control::start() {
  init_enet();

  // A launch ending ends this launch's peer and pads. The handler queues onto
  // this channel's thread: whoever ends a launch must not touch ENet.
  impl_->sessions.on_launch_ended([this](const std::string &device, std::uint32_t connect_data) {
    Command command;
    command.kind = Command::Kind::terminate;
    command.device = device;
    command.connect_data = connect_data;
    impl_->queue(std::move(command));
  });
  impl_->padd.on_rumble([this](const std::string &device, int pad, std::uint16_t low, std::uint16_t high) {
    Command command;
    command.kind = Command::Kind::rumble;
    command.device = device;
    command.pad = pad;
    command.low = low;
    command.high = high;
    impl_->queue(std::move(command));
  });

  // The Moonlight fork takes the socket family first and keeps its address as a
  // sockaddr, so the bind is 0.0.0.0 (Wolf calls it the same way).
  ENetAddress address{};
  enet_address_set_host(&address, "0.0.0.0");
  enet_address_set_port(&address, static_cast<enet_uint16>(impl_->port));
  impl_->host = enet_host_create(AF_INET, &address, kMaxPeers, kChannels, 0, 0);
  if (impl_->host == nullptr) {
    impl_->sessions.on_launch_ended(nullptr);
    throw std::runtime_error(std::format("cannot listen for Moonlight's control channel on port {}", impl_->port));
  }
  logs::log(logs::info, "[control] listening on port {}", impl_->port);
  impl_->thread = std::thread([this] { impl_->run(); });
}

void Control::stop() {
  // Two callers can reach this (the signal watcher and the exit path), and both
  // must not join the same thread.
  std::lock_guard serial(impl_->stop_mutex);
  impl_->stopping.store(true, std::memory_order_release);
  if (impl_->thread.joinable()) {
    impl_->thread.join();
  }
  // The sessions must not call into a channel that is going away, and padd must
  // not call a handler that belongs to it.
  impl_->sessions.on_launch_ended(nullptr);
  impl_->padd.on_rumble(nullptr);
  if (impl_->host != nullptr) {
    free_host(impl_->host);
    impl_->host = nullptr;
  }
}

int Control::port() const {
  return impl_->port;
}

void run_control(int port, SessionManager &sessions, PaddClient &padd, InputClient &input) {
  Control control(port, sessions, padd, input);
  control.start();
  // The channel runs on its own thread and only a signal ends it, so waiting for
  // a promise that is never set is the whole of running in this thread.
  std::promise<void> forever;
  forever.get_future().wait();
}

} // namespace couchdogs
