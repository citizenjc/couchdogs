// Couchdogs' control channel (M6a Task 9): Moonlight's encrypted control stream
// from a real ENet client on loopback, out to padd's sockets and into the device's
// stream.
//
// The AES-GCM vectors in the first case are ported from Wolf (games-on-whales/wolf,
// MIT) tests/testControl.cpp at dfbcda0, packets taken from a real session; Wolf's
// functions took the key as Moonlight's hex string and ours take the launch's 16
// bytes, which is the only change.

#include <catch2/catch_approx.hpp>
#include <catch2/catch_test_macros.hpp>

#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <cstring>
#include <deque>
#include <filesystem>
#include <fstream>
#include <functional>
#include <iterator>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <string_view>
#include <thread>
#include <tuple>
#include <utility>
#include <vector>

#include <boost/asio.hpp>
#include <boost/endian/conversion.hpp>
#include <boost/json.hpp>
#include <crypto/crypto/crypto.hpp>
#include <enet/enet.h>
#include <poll.h>
#include <unistd.h>

#include <control.hpp>
#include <helpers/utils.hpp>
#include <input_client.hpp>
#include <padd_client.hpp>
#include <runner_client.hpp>
#include <session_manager.hpp>

#include "fake_stream.hpp"

using namespace std::chrono_literals;
using couchdogs::Control;

namespace pkts = moonlight::control::pkts;
namespace json = boost::json;
using moonlight::control::ControlEncryptedPacket;
using moonlight::control::ControlPacket;

namespace {

// --- helpers ----------------------------------------------------------------

std::array<std::uint8_t, 16> key_from_hex(std::string_view hex) {
  // Moonlight sends rikey as hex; the launch stores the bytes (http.cpp decodes
  // it the same way), which is what the channel encrypts with.
  const auto bytes = crypto::hex_to_str(hex, true);
  std::array<std::uint8_t, 16> key{};
  std::memcpy(key.data(), bytes.data(), std::min(key.size(), bytes.size()));
  return key;
}

/// The packet as a struct, from its bytes: the shape ENet hands the channel.
ControlEncryptedPacket as_packet(const std::string &bytes) {
  ControlEncryptedPacket packet{};
  std::memcpy(&packet, bytes.data(), std::min(sizeof(packet), bytes.size()));
  return packet;
}

struct TempDir {
  std::filesystem::path path;

  TempDir() {
    static int counter = 0;
    path = std::filesystem::temp_directory_path() /
           ("couchdogs-control-" + std::to_string(::getpid()) + "-" + std::to_string(++counter));
    std::filesystem::remove_all(path);
    std::filesystem::create_directories(path);
  }
  ~TempDir() { std::filesystem::remove_all(path); }

  TempDir(const TempDir &) = delete;
  TempDir &operator=(const TempDir &) = delete;
};

/// A free UDP port for the ENet host: the cases must not need fixed ones.
int free_port() {
  boost::asio::io_context io;
  boost::asio::ip::udp::socket socket(io, {boost::asio::ip::udp::v4(), 0});
  return socket.local_endpoint().port();
}

/// The runner without containers: the launch only needs a screen path, and the
/// screen calls are recorded so a case can see a release (Critical C1).
class FakeRunner final : public couchdogs::RunnerClient {
public:
  /// `root` is where the screens' runtime dirs are made: a temp dir, so a case can
  /// bind the input daemon's socket the path points into (ADR 0028).
  explicit FakeRunner(std::filesystem::path root = "/run/couchdogs-screens") : root_(std::move(root)) {}

  couchdogs::ScreenInfo open_screen(const std::string &device, int, int, int, const std::string &) override {
    std::lock_guard lock(mutex_);
    const auto socket = root_ / device / "run/pipewire-0";
    std::filesystem::create_directories(socket.parent_path());
    opens_.push_back(device);
    return {device, socket};
  }
  void release_screen(const std::string &device) override {
    std::lock_guard lock(mutex_);
    released_.push_back(device);
  }
  std::optional<couchdogs::ScreenInfo> source(const std::string &) override {
    std::lock_guard lock(mutex_);
    return source_;
  }

  /// The join ring's menu the server asked for: the device and the item (empty
  /// for open).
  void menu(const std::string &device, const std::string &item) override {
    std::lock_guard lock(mutex_);
    menus_.emplace_back(device, item);
  }

  /// What the source poll answers: a join switches the stream (and input) to it.
  void set_source(std::optional<couchdogs::ScreenInfo> info) {
    std::lock_guard lock(mutex_);
    source_ = std::move(info);
  }

  std::vector<std::string> opens() const {
    std::lock_guard lock(mutex_);
    return opens_;
  }

  std::vector<std::string> released() const {
    std::lock_guard lock(mutex_);
    return released_;
  }

  std::vector<std::pair<std::string, std::string>> menus() const {
    std::lock_guard lock(mutex_);
    return menus_;
  }

private:
  std::filesystem::path root_;
  mutable std::mutex mutex_;
  std::vector<std::string> opens_;
  std::vector<std::string> released_;
  std::optional<couchdogs::ScreenInfo> source_;
  std::vector<std::pair<std::string, std::string>> menus_;
};

couchdogs::LaunchRequest launch_request(const std::string &device = "dtest") {
  couchdogs::LaunchRequest request;
  request.device = device;
  request.width = 1280;
  request.height = 720;
  request.fps = 30;
  // The channel decrypts with these bytes, so the cases' client encrypts with
  // them too: any 16 bytes work.
  for (std::size_t index = 0; index < request.aes_key.size(); ++index) {
    request.aes_key[index] = static_cast<std::uint8_t>(0x11 + index);
  }
  request.aes_key_id = 7;
  request.audio_channels = 2;
  request.client_ip = "127.0.0.1";
  request.server_ip = "127.0.0.1";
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
  config.fec_percentage = 0;
  config.min_fec_packets = 0;
  return config;
}

/// One Moonlight controller packet, as the client sends it: the INPUT_DATA
/// header, then the CONTROLLER_MULTI fields. The channel reads the decrypted
/// bytes through the same struct.
std::string controller_multi(int pad, std::uint32_t buttons, int left_trigger, int right_trigger,
                             int left_stick_x, int left_stick_y, int right_stick_x, int right_stick_y,
                             std::uint16_t active_gamepad_mask) {
  pkts::CONTROLLER_MULTI_PACKET packet{};
  packet.packet_type = 0x0206; // INPUT_DATA
  packet.packet_len = sizeof(packet);
  packet.data_size = sizeof(packet) - sizeof(pkts::INPUT_PKT);
  packet.type = pkts::CONTROLLER_MULTI;
  packet.controller_number = static_cast<short>(pad);
  packet.active_gamepad_mask = static_cast<short>(active_gamepad_mask);
  packet.button_flags = static_cast<short>(buttons & 0xFFFF);
  packet.buttonFlags2 = static_cast<short>((buttons >> 16) & 0xFFFF);
  packet.left_trigger = static_cast<unsigned char>(left_trigger);
  packet.right_trigger = static_cast<unsigned char>(right_trigger);
  packet.left_stick_x = static_cast<short>(left_stick_x);
  packet.left_stick_y = static_cast<short>(left_stick_y);
  packet.right_stick_x = static_cast<short>(right_stick_x);
  packet.right_stick_y = static_cast<short>(right_stick_y);
  return {reinterpret_cast<const char *>(&packet), sizeof(packet)};
}

std::string controller_arrival(int pad,
                               pkts::CONTROLLER_TYPE type = pkts::CONTROLLER_TYPE::XBOX) {
  pkts::CONTROLLER_ARRIVAL_PACKET packet{};
  packet.packet_type = 0x0206;
  packet.packet_len = sizeof(packet);
  packet.data_size = sizeof(packet) - sizeof(pkts::INPUT_PKT);
  packet.type = pkts::CONTROLLER_ARRIVAL;
  packet.controller_number = static_cast<std::uint8_t>(pad);
  packet.controller_type = type;
  packet.capabilities = pkts::CONTROLLER_CAPABILITIES::ANALOG_TRIGGERS | pkts::CONTROLLER_CAPABILITIES::RUMBLE;
  return {reinterpret_cast<const char *>(&packet), sizeof(packet)};
}

std::string controller_battery(int pad, std::uint8_t state, std::uint8_t percent) {
  pkts::CONTROLLER_BATTERY_PACKET packet{};
  packet.packet_type = 0x0206;
  packet.packet_len = sizeof(packet);
  packet.data_size = sizeof(packet) - sizeof(pkts::INPUT_PKT);
  packet.type = pkts::CONTROLLER_BATTERY;
  packet.controller_number = static_cast<std::uint8_t>(pad);
  packet.battery_state = static_cast<pkts::BATTERY_STATE>(state);
  packet.battery_percentage = percent;
  return {reinterpret_cast<const char *>(&packet), sizeof(packet)};
}

std::string control_packet(pkts::PACKET_TYPE type) {
  ControlPacket packet{.type = type, .length = 2};
  std::string bytes{reinterpret_cast<const char *>(&packet), sizeof(packet)};
  bytes.append("\0\0", 2); // Moonlight's IDR and termination packets carry two zero bytes
  return bytes;
}

pkts::PACKET_TYPE packet_type(const std::string &plaintext) {
  ControlPacket header{};
  std::memcpy(&header, plaintext.data(), std::min(sizeof(header), plaintext.size()));
  return header.type;
}

// --- the padd side of the sockets -------------------------------------------

/// padd's end: remote.sock receives the pad datagrams, server.sock receives
/// nothing here because this side sends rumble to it.
class FakePadd {
public:
  explicit FakePadd(const std::filesystem::path &directory) {
    auto path = (directory / "remote.sock").string();
    std::filesystem::remove(path);
    receive_.open();
    receive_.bind(boost::asio::local::datagram_protocol::endpoint(path));
    send_.open();
  }

  /// One datagram for padd, waiting up to `timeout`.
  std::optional<std::string> receive(std::chrono::milliseconds timeout) {
    pollfd waiting{receive_.native_handle(), POLLIN, 0};
    if (::poll(&waiting, 1, static_cast<int>(timeout.count())) <= 0) {
      return std::nullopt;
    }
    std::array<char, 4096> buffer{};
    const auto size = receive_.receive(boost::asio::buffer(buffer));
    return std::string(buffer.data(), size);
  }

  /// Rumble, the way padd sends it out of a virtual pad's callback.
  void send_rumble(const std::filesystem::path &directory, const std::string &datagram) {
    const auto server = boost::asio::local::datagram_protocol::endpoint((directory / "server.sock").string());
    send_.send_to(boost::asio::buffer(datagram.data(), datagram.size()), server);
  }

private:
  boost::asio::io_context io_;
  boost::asio::local::datagram_protocol::socket receive_{io_};
  boost::asio::local::datagram_protocol::socket send_{io_};
};

// --- the input daemon's side of the sockets ---------------------------------

/// `couchdogs-input`'s end of the screen's input socket: it receives the JSON
/// datagrams the control channel sends (ADR 0028).
class FakeInput {
public:
  explicit FakeInput(const std::filesystem::path &screen_socket) {
    const auto path = couchdogs::input_socket_for(screen_socket).string();
    std::filesystem::create_directories(std::filesystem::path(path).parent_path());
    std::filesystem::remove(path);
    receive_.open();
    receive_.bind(boost::asio::local::datagram_protocol::endpoint(path));
  }

  /// One datagram, waiting up to `timeout`.
  std::optional<std::string> receive(std::chrono::milliseconds timeout) {
    pollfd waiting{receive_.native_handle(), POLLIN, 0};
    if (::poll(&waiting, 1, static_cast<int>(timeout.count())) <= 0) {
      return std::nullopt;
    }
    std::array<char, 4096> buffer{};
    const auto size = receive_.receive(boost::asio::buffer(buffer));
    return std::string(buffer.data(), size);
  }

private:
  boost::asio::io_context io_;
  boost::asio::local::datagram_protocol::socket receive_{io_};
};

// --- Mouse, keyboard and touch packets, as moonlight-common-c writes them ----
//
// The bytes and their order are what matters here: a wrong byte order is the
// whole of "the click landed somewhere else".

template <typename Packet>
std::string as_bytes(const Packet &packet) {
  return {reinterpret_cast<const char *>(&packet), sizeof(packet)};
}

template <typename Packet>
void input_header(Packet &packet, pkts::INPUT_TYPE type) {
  packet.packet_type = 0x0206; // INPUT_DATA
  packet.packet_len = sizeof(packet);
  packet.data_size = sizeof(packet) - sizeof(pkts::INPUT_PKT);
  packet.type = type;
}

std::string mouse_move_rel(short dx, short dy) {
  pkts::MOUSE_MOVE_REL_PACKET packet{};
  input_header(packet, pkts::MOUSE_MOVE_REL);
  packet.delta_x = boost::endian::native_to_big(dx);
  packet.delta_y = boost::endian::native_to_big(dy);
  return as_bytes(packet);
}

std::string mouse_move_abs(short x, short y, short width, short height) {
  pkts::MOUSE_MOVE_ABS_PACKET packet{};
  input_header(packet, pkts::MOUSE_MOVE_ABS);
  packet.x = boost::endian::native_to_big(x);
  packet.y = boost::endian::native_to_big(y);
  packet.width = boost::endian::native_to_big(width);
  packet.height = boost::endian::native_to_big(height);
  return as_bytes(packet);
}

std::string mouse_button(int button, bool down) {
  pkts::MOUSE_BUTTON_PACKET packet{};
  input_header(packet, down ? pkts::MOUSE_BUTTON_PRESS : pkts::MOUSE_BUTTON_RELEASE);
  packet.button = static_cast<unsigned char>(button);
  return as_bytes(packet);
}

std::string mouse_scroll(short amount) {
  pkts::MOUSE_SCROLL_PACKET packet{};
  input_header(packet, pkts::MOUSE_SCROLL);
  packet.scroll_amt1 = boost::endian::native_to_big(amount);
  packet.scroll_amt2 = packet.scroll_amt1;
  return as_bytes(packet);
}

std::string mouse_hscroll(short amount) {
  pkts::MOUSE_HSCROLL_PACKET packet{};
  input_header(packet, pkts::MOUSE_HSCROLL);
  packet.scroll_amount = boost::endian::native_to_big(amount);
  return as_bytes(packet);
}

std::string keyboard(int vk, bool down) {
  pkts::KEYBOARD_PACKET packet{};
  input_header(packet, down ? pkts::KEY_PRESS : pkts::KEY_RELEASE);
  // Moonlight always sets the high bit of its key code, little-endian (LE16).
  packet.key_code =
      static_cast<short>(boost::endian::native_to_little(static_cast<std::uint16_t>(vk | 0x8000)));
  return as_bytes(packet);
}

std::string utf8_text(std::string_view text) {
  // Moonlight sends only the bytes it has: 12 + n, never the full 44 byte struct,
  // with data_size = 4 + n (LiSendUtf8TextEvent, big-endian like every header).
  const auto length = std::min(text.size(), static_cast<std::size_t>(pkts::UTF8_TEXT_MAX_LEN));
  pkts::INPUT_PKT header{};
  header.packet_type = 0x0206; // INPUT_DATA
  header.packet_len = static_cast<unsigned short>(sizeof(pkts::INPUT_PKT) + length);
  header.data_size = boost::endian::native_to_big(static_cast<unsigned int>(4 + length));
  header.type = pkts::UTF8_TEXT;
  std::string bytes = as_bytes(header);
  bytes.append(text.data(), length);
  return bytes;
}

// netfloat is a byte array (no return by value): the float goes in little-endian.
void store_netfloat(utils::netfloat &out, float value) {
  boost::endian::endian_store<float, sizeof(float), boost::endian::order::little>(out, value);
}

std::string touch(int event, std::uint32_t pointer, float x, float y) {
  pkts::TOUCH_PACKET packet{};
  input_header(packet, pkts::TOUCH);
  packet.event_type = static_cast<pkts::TOUCH_EVENT_TYPE>(event);
  packet.pointer_id = boost::endian::native_to_little(pointer);
  store_netfloat(packet.x, x);
  store_netfloat(packet.y, y);
  return as_bytes(packet);
}

// --- the Moonlight side -----------------------------------------------------

/// A Moonlight client's ENet host on loopback: connects with the launch's connect
/// data, encrypts what it sends and decrypts what it receives.
class FakeClient {
public:
  FakeClient(int port, std::uint32_t connect_data, std::array<std::uint8_t, 16> key) : key_(key) {
    // A client host: the Moonlight fork takes the socket family first.
    host_ = enet_host_create(AF_INET, nullptr, 1, 2, 0, 0);
    REQUIRE(host_ != nullptr);
    ENetAddress address{};
    enet_address_set_host(&address, "127.0.0.1");
    enet_address_set_port(&address, static_cast<enet_uint16>(port));
    peer_ = enet_host_connect(host_, &address, 2, connect_data);
    REQUIRE(peer_ != nullptr);
  }

  ~FakeClient() {
    if (host_ != nullptr) {
      enet_host_destroy(host_);
    }
  }

  FakeClient(const FakeClient &) = delete;
  FakeClient &operator=(const FakeClient &) = delete;

  /// Serves the client's host until the connection is up, or the deadline passed.
  bool wait_connected(std::chrono::milliseconds timeout) {
    return pump(timeout, [this] { return connected_; });
  }

  /// One decrypted packet from the server, waiting up to `timeout`.
  std::optional<std::string> wait_packet(std::chrono::milliseconds timeout) {
    pump(timeout, [this] { return !packets_.empty(); });
    if (packets_.empty()) {
      return std::nullopt;
    }
    auto packet = packets_.front();
    packets_.pop_front();
    return packet;
  }

  /// Waits for the server to close the connection.
  bool wait_disconnected(std::chrono::milliseconds timeout) {
    return pump(timeout, [this] { return disconnected_; });
  }

  /// The client drops off the network the way a handheld that leaves Wi-Fi or
  /// backs out of Moonlight does: no termination packet, a reset connection.
  void disconnect_now() { enet_peer_disconnect_now(peer_, 0); }

  /// Encrypts a control packet with the launch's key and sends it, as Moonlight
  /// does (sequence numbers from 0).
  void send(const std::string &plaintext) {
    const auto bytes = couchdogs::encrypt_control_packet(key_, sequence_++, plaintext);
    ENetPacket *packet = enet_packet_create(bytes.data(), bytes.size(), ENET_PACKET_FLAG_RELIABLE);
    REQUIRE(packet != nullptr);
    REQUIRE(enet_peer_send(peer_, 0, packet) == 0);
    enet_host_flush(host_);
  }

private:
  template <typename Done>
  bool pump(std::chrono::milliseconds timeout, Done done) {
    const auto deadline = std::chrono::steady_clock::now() + timeout;
    while (std::chrono::steady_clock::now() < deadline) {
      if (done()) {
        return true;
      }
      ENetEvent event{};
      const int ready = enet_host_service(host_, &event, 10);
      if (ready <= 0) {
        continue;
      }
      switch (event.type) {
      case ENET_EVENT_TYPE_CONNECT:
        connected_ = true;
        break;
      case ENET_EVENT_TYPE_DISCONNECT:
        disconnected_ = true;
        break;
      case ENET_EVENT_TYPE_RECEIVE: {
        const auto &encrypted = *reinterpret_cast<const ControlEncryptedPacket *>(event.packet->data);
        if (encrypted.fits_in(event.packet->dataLength)) {
          packets_.push_back(couchdogs::decrypt_control_packet(encrypted, key_));
        }
        enet_packet_destroy(event.packet);
        break;
      }
      case ENET_EVENT_TYPE_NONE:
        break;
      }
    }
    return done();
  }

  std::array<std::uint8_t, 16> key_;
  ENetHost *host_ = nullptr;
  ENetPeer *peer_ = nullptr;
  std::uint32_t sequence_ = 0;
  bool connected_ = false;
  bool disconnected_ = false;
  std::deque<std::string> packets_;
};

// --- the whole channel ------------------------------------------------------

struct Fixture {
  Fixture()
      : sessions(settings(), runner, parts.factory()),
        padd(dir.path),
        control(free_port(), sessions, padd, input) {
    sessions.start();
    padd.start();
    input.start();
    control.start();
  }

  ~Fixture() {
    control.stop();
    padd.stop();
    input.stop();
    sessions.stop_all();
  }

  Fixture(const Fixture &) = delete;
  Fixture &operator=(const Fixture &) = delete;

  static couchdogs::SessionManager::Settings settings() {
    couchdogs::SessionManager::Settings settings;
    settings.base_port = 47000;
    settings.video_port = 0;
    settings.audio_port = 0;
    // A join's source poll, short so an input case does not wait a second a step.
    settings.source_poll = 50ms;
    return settings;
  }

  /// The PipeWire socket of `device`'s own screen: the input daemon's socket is
  /// beside it (ADR 0028).
  std::filesystem::path screen_socket(const std::string &device) const {
    return dir.path / "screens" / device / "run/pipewire-0";
  }

  /// A launch of `device` and the connect data its control connection uses.
  couchdogs::Rtsp::RtspTarget launch(const std::string &device = "dtest") {
    sessions.launch(launch_request(device));
    const auto target = sessions.target_for_ip("127.0.0.1");
    REQUIRE(target.has_value());
    return *target;
  }

  TempDir dir;
  FakeRunner runner{dir.path / "screens"};
  fake::Parts parts;
  couchdogs::SessionManager sessions;
  couchdogs::PaddClient padd;
  couchdogs::InputClient input;
  couchdogs::Control control;
};

/// Waits until `done()` holds, for work the server does on its own thread (a
/// queued screen release).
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

/// A v2 notice frame with the menu's item boxes (notice_frame.hpp), a 2 x 2 red
/// pill at the root's corner and the items in its pixels.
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
  for (int i = 0; i < 2; ++i) {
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

/// Writes the overlay's frame file where `overlay.py` publishes it: a new file
/// renamed over the old one (notice_frame.cpp polls the rename).
void write_notice(const std::filesystem::path &run, const std::vector<std::uint8_t> &bytes) {
  std::filesystem::create_directories(run);
  const auto next = run / "next";
  std::ofstream(next, std::ios::binary)
      .write(reinterpret_cast<const char *>(bytes.data()), static_cast<std::streamsize>(bytes.size()));
  std::filesystem::rename(next, run / couchdogs::kNoticeFileName);
}

/// Announces `device`'s stream and starts it with the client's ping, as a real
/// client does, so the video worker polls the notice file and marks frames.
std::shared_ptr<couchdogs::Stream> start_stream(Fixture &fixture,
                                                const couchdogs::Rtsp::RtspTarget &target) {
  fixture.sessions.announce("dtest", stream_config());
  fake::ClientSocket video;
  video.send_to(fake::payload_ping(target.ping_payload), fixture.sessions.video_port());
  auto stream = fixture.sessions.control_target(target.connect_data)->stream;
  REQUIRE(stream);
  REQUIRE(fixture.parts.video->wait_for_calls(2, 5s));
  return stream;
}

/// Makes the device join the TV through the source poll, and waits for the
/// stream to mark a frame as joined (so tap_at has the ring's box).
void join_tv(Fixture &fixture, const std::shared_ptr<couchdogs::Stream> &stream) {
  fixture.runner.set_source(couchdogs::ScreenInfo{"tv", fixture.screen_socket("tv")});
  REQUIRE(wait_until([&] { return stream->on_tv(); }));
  const auto before = fixture.parts.video->calls();
  REQUIRE(fixture.parts.video->wait_for_calls(before + 2, 5s));
}

} // namespace

// --- Moonlight's encrypted wire format --------------------------------------

TEST_CASE("control packets match Moonlight's encrypted wire format", "[control]") {
  // Wolf's vectors, packets taken from a real Moonlight session. Each case also
  // decrypts the packet back, which is the direction the channel uses for input.
  const auto key = key_from_hex("EDF04A215C4FBEA20934120C8480D855");

  SECTION("a 30 byte IDR request") {
    const auto payload = crypto::hex_to_str("020302000000", true);
    const auto packet = couchdogs::encrypt_control_packet(key, 0, payload);
    CHECK(crypto::str_to_hex(packet) == "01001A0000000000BF0EB6DA10E47C702EC8644EB87D9CF7B6FAC9FF75CA");
    REQUIRE(packet.size() == sizeof(ControlPacket) + 4 + 16 + payload.size());

    const auto decrypted = couchdogs::decrypt_control_packet(as_packet(packet), key);
    CHECK(decrypted == payload);
    CHECK(packet_type(decrypted) == pkts::IDR_FRAME);
  }

  SECTION("a 29 byte START_B") {
    const auto payload = crypto::hex_to_str("0703010000", true);
    const auto packet = couchdogs::encrypt_control_packet(key, 1, payload);
    CHECK(crypto::str_to_hex(packet) == "010019000100000021DBB8DC0590AF3A2B20BCE5A347DE31D366E5B9C5");

    const auto decrypted = couchdogs::decrypt_control_packet(as_packet(packet), key);
    CHECK(decrypted == payload);
    CHECK(packet_type(decrypted) == pkts::START_B);
  }

  SECTION("a 36 byte periodic ping") {
    const auto payload = crypto::hex_to_str("000208000400000000000000", true);
    const auto packet = couchdogs::encrypt_control_packet(key, 2, payload);
    CHECK(crypto::str_to_hex(packet) == "0100200002000000220722FBADED58A03F2E8898F0F1DCB7C93F6235590618E4186AD990");

    const auto decrypted = couchdogs::decrypt_control_packet(as_packet(packet), key);
    CHECK(decrypted == payload);
    CHECK(packet_type(decrypted) == pkts::PERIODIC_PING);
  }

  SECTION("a 46 byte controller packet") {
    const auto payload = crypto::hex_to_str("060212000000000E05000000033400C00000059F0329", true);
    const auto packet = couchdogs::encrypt_control_packet(key, 6, payload);
    CHECK(crypto::str_to_hex(packet) ==
          "01002A00060000005A4D999FB2542F85BDD39D99F77EB825254569D2C04E21241B5CEC01BD3F93129718ECC1F153");

    const auto decrypted = couchdogs::decrypt_control_packet(as_packet(packet), key);
    CHECK(decrypted == payload);
    CHECK(packet_type(decrypted) == pkts::INPUT_DATA);
  }

  SECTION("a tampered packet does not decrypt") {
    auto packet = couchdogs::encrypt_control_packet(key, 0, crypto::hex_to_str("020302000000", true));
    packet[16] = static_cast<char>(packet[16] ^ 1); // the first byte of the GCM tag
    REQUIRE_THROWS_AS(couchdogs::decrypt_control_packet(as_packet(packet), key), std::runtime_error);
  }

  SECTION("a packet shorter than its header claims is refused before it is read") {
    // Moonlight's own minimum: the seq, the tag and a control header, which is
    // what moonlight-common-c checks before it trusts header.length.
    const auto packet = couchdogs::encrypt_control_packet(key, 0, crypto::hex_to_str("020302000000", true));
    const auto encrypted = as_packet(packet);
    CHECK(encrypted.fits_in(packet.size()));
    CHECK_FALSE(encrypted.fits_in(packet.size() - 1));
    CHECK_FALSE(encrypted.fits_in(sizeof(ControlPacket)));

    auto short_claim = couchdogs::encrypt_control_packet(key, 0, "");
    // A 16-byte payload would decrypt to fewer bytes than a control header.
    CHECK_FALSE(as_packet(short_claim).fits_in(short_claim.size()));
  }
}

// --- controller input becomes padd's datagrams ------------------------------

TEST_CASE("a controller multi becomes a padd state datagram", "[control]") {
  Fixture fixture;
  FakePadd padd_socket(fixture.dir.path);
  const auto target = fixture.launch();

  FakeClient client(fixture.control.port(), target.connect_data, launch_request().aes_key);
  REQUIRE(client.wait_connected(5s));

  // Pad 1 arrives (Moonlight's CONTROLLER_ARRIVAL), then A and LB go down.
  client.send(controller_arrival(1));
  const auto arrival = padd_socket.receive(5s);
  REQUIRE(arrival.has_value());
  CHECK(json::parse(*arrival) ==
        json::parse(R"({"op":"arrive","device":"dtest","pad":1,"family":"xbox"})"));

  const auto buttons = pkts::CONTROLLER_BTN::A | pkts::CONTROLLER_BTN::LEFT_BUTTON;
  client.send(controller_multi(1, buttons, 7, 9, 100, -200, 3000, -4000, 1u << 1));
  const auto state = padd_socket.receive(5s);
  REQUIRE(state.has_value());
  const auto object = json::parse(*state).as_object();
  CHECK(object.at("op") == "state");
  CHECK(object.at("device") == "dtest");
  CHECK(object.at("pad").as_int64() == 1);
  CHECK(object.at("buttons").as_int64() == static_cast<std::int64_t>(buttons));
  CHECK(object.at("lt").as_int64() == 7);
  CHECK(object.at("rt").as_int64() == 9);
  CHECK(object.at("lx").as_int64() == 100);
  CHECK(object.at("ly").as_int64() == -200);
  CHECK(object.at("rx").as_int64() == 3000);
  CHECK(object.at("ry").as_int64() == -4000);
}

TEST_CASE("a controller arrival carries its family to padd", "[control]") {
  // ADR 0046: the shell's labels follow the pad's maker. Moonlight already
  // says which type the pad is, so padd gets "playstation" or "nintendo"
  // instead of guessing Xbox.
  Fixture fixture;
  FakePadd padd_socket(fixture.dir.path);
  const auto target = fixture.launch();

  FakeClient client(fixture.control.port(), target.connect_data, launch_request().aes_key);
  REQUIRE(client.wait_connected(5s));

  client.send(controller_arrival(1, pkts::CONTROLLER_TYPE::PS));
  const auto playstation = padd_socket.receive(5s);
  REQUIRE(playstation.has_value());
  CHECK(json::parse(*playstation) == json::parse(
            R"({"op":"arrive","device":"dtest","pad":1,"family":"playstation"})"));

  client.send(controller_arrival(2, pkts::CONTROLLER_TYPE::NINTENDO));
  const auto nintendo = padd_socket.receive(5s);
  REQUIRE(nintendo.has_value());
  CHECK(json::parse(*nintendo) == json::parse(
            R"({"op":"arrive","device":"dtest","pad":2,"family":"nintendo"})"));
}

TEST_CASE("a controller battery reaches padd for a pad it knows", "[control]") {
  Fixture fixture;
  FakePadd padd_socket(fixture.dir.path);
  const auto target = fixture.launch();

  FakeClient client(fixture.control.port(), target.connect_data, launch_request().aes_key);
  REQUIRE(client.wait_connected(5s));
  // Before the pad arrived: nothing (padd would make a pad of it otherwise).
  client.send(controller_battery(1, pkts::BATTERY_DISCHARGHING, 40));
  client.send(controller_arrival(1));
  const auto arrival = padd_socket.receive(5s);
  REQUIRE(arrival.has_value());
  CHECK(json::parse(*arrival).as_object().at("op") == "arrive");

  client.send(controller_battery(1, pkts::BATTERY_CHARGING, 55));
  const auto battery = padd_socket.receive(5s);
  REQUIRE(battery.has_value());
  CHECK(json::parse(*battery) ==
        json::parse(R"({"op":"battery","device":"dtest","pad":1,"percent":55,"charging":true})"));

  // Unknown percentage: padd gets null and keeps the glyph without bars.
  client.send(controller_battery(1, pkts::BATTERY_DISCHARGHING, pkts::BATTERY_PERCENTAGE_UNKNOWN));
  const auto unknown = padd_socket.receive(5s);
  REQUIRE(unknown.has_value());
  CHECK(json::parse(*unknown) ==
        json::parse(R"({"op":"battery","device":"dtest","pad":1,"percent":null,"charging":false})"));
}

TEST_CASE("the first multi of a pad padd has not seen announces it", "[control]") {
  // Older Moonlight clients send no CONTROLLER_ARRIVAL (Wolf handled the same).
  Fixture fixture;
  FakePadd padd_socket(fixture.dir.path);
  const auto target = fixture.launch();

  FakeClient client(fixture.control.port(), target.connect_data, launch_request().aes_key);
  REQUIRE(client.wait_connected(5s));
  client.send(controller_multi(2, pkts::CONTROLLER_BTN::B, 0, 0, 0, 0, 0, 0, 1u << 2));

  const auto arrival = padd_socket.receive(5s);
  REQUIRE(arrival.has_value());
  CHECK(json::parse(*arrival) ==
        json::parse(R"({"op":"arrive","device":"dtest","pad":2,"family":"xbox"})"));
  REQUIRE(padd_socket.receive(5s).has_value()); // the state
}

TEST_CASE("a pad dropped from the active mask leaves padd", "[control]") {
  // Wolf unplugged a pad whose bit the mask drops; here it is a leave, so the
  // app releases whatever the pad still held.
  Fixture fixture;
  FakePadd padd_socket(fixture.dir.path);
  const auto target = fixture.launch();

  FakeClient client(fixture.control.port(), target.connect_data, launch_request().aes_key);
  REQUIRE(client.wait_connected(5s));
  client.send(controller_multi(0, pkts::CONTROLLER_BTN::A, 0, 0, 0, 0, 0, 0, 1u << 0));
  REQUIRE(padd_socket.receive(5s).has_value()); // arrive
  REQUIRE(padd_socket.receive(5s).has_value()); // state

  client.send(controller_multi(0, 0, 0, 0, 0, 0, 0, 0, 0));
  const auto leave = padd_socket.receive(5s);
  REQUIRE(leave.has_value());
  CHECK(json::parse(*leave) == json::parse(R"({"op":"leave","device":"dtest","pad":0})"));
}

// --- IDR requests -----------------------------------------------------------

TEST_CASE("an IDR request reaches the device's stream", "[control]") {
  Fixture fixture;
  FakePadd padd_socket(fixture.dir.path);
  const auto target = fixture.launch();
  fixture.sessions.announce("dtest", stream_config());

  // Start the stream the way the client does, with a UDP ping.
  fake::ClientSocket video;
  video.send_to(fake::payload_ping(target.ping_payload), fixture.sessions.video_port());
  REQUIRE(fixture.parts.video->wait_for_calls(2, 5s));
  const auto encoded_before = fixture.parts.video->calls();

  FakeClient client(fixture.control.port(), target.connect_data, launch_request().aes_key);
  REQUIRE(client.wait_connected(5s));
  client.send(control_packet(pkts::IDR_FRAME));

  // The next frame is an IDR, which is what Moonlight asked for.
  REQUIRE(fixture.parts.video->wait_for_idr_after(encoded_before, 5s));
}

// --- lifecycle --------------------------------------------------------------

TEST_CASE("relaunch sends leave for the old pads", "[control]") {
  Fixture fixture;
  FakePadd padd_socket(fixture.dir.path);
  const auto first = fixture.launch();

  FakeClient client(fixture.control.port(), first.connect_data, launch_request().aes_key);
  REQUIRE(client.wait_connected(5s));
  client.send(controller_multi(0, pkts::CONTROLLER_BTN::A, 0, 0, 0, 0, 0, 0, 1u << 0));
  REQUIRE(padd_socket.receive(5s).has_value()); // arrive
  REQUIRE(padd_socket.receive(5s).has_value()); // state

  // The handheld dropped Wi-Fi and launched again: the old peer is the one that
  // must not keep its pads held in the app the new stream shows.
  const auto second = fixture.launch();
  CHECK(second.connect_data != first.connect_data);

  const auto leave = padd_socket.receive(5s);
  REQUIRE(leave.has_value());
  CHECK(json::parse(*leave) == json::parse(R"({"op":"leave","device":"dtest","pad":0})"));

  const auto termination = client.wait_packet(5s);
  REQUIRE(termination.has_value());
  CHECK(packet_type(*termination) == pkts::TERMINATION);
  CHECK(client.wait_disconnected(5s));
}

TEST_CASE("a client's termination ends the stream and releases its pads", "[control]") {
  Fixture fixture;
  FakePadd padd_socket(fixture.dir.path);
  const auto target = fixture.launch();
  fixture.sessions.announce("dtest", stream_config());
  REQUIRE(fixture.sessions.streaming("dtest"));

  FakeClient client(fixture.control.port(), target.connect_data, launch_request().aes_key);
  REQUIRE(client.wait_connected(5s));
  client.send(controller_multi(0, pkts::CONTROLLER_BTN::A, 0, 0, 0, 0, 0, 0, 1u << 0));
  REQUIRE(padd_socket.receive(5s).has_value()); // arrive
  REQUIRE(padd_socket.receive(5s).has_value()); // state

  // Moonlight quitting: no more frames for a client nobody is looking at.
  client.send(control_packet(pkts::TERMINATION));
  const auto leave = padd_socket.receive(5s);
  REQUIRE(leave.has_value());
  CHECK(json::parse(*leave) == json::parse(R"({"op":"leave","device":"dtest","pad":0})"));

  const auto deadline = std::chrono::steady_clock::now() + 5s;
  while (fixture.sessions.streaming("dtest") && std::chrono::steady_clock::now() < deadline) {
    std::this_thread::sleep_for(5ms);
  }
  CHECK_FALSE(fixture.sessions.streaming("dtest"));
}

TEST_CASE("an ENet disconnect releases the device's pads", "[control]") {
  // A handheld that leaves Wi-Fi or backs out of Moonlight sends no termination
  // packet, so the only notice is ENet's disconnect. Every pad it had must leave
  // padd, or the app it was playing keeps a button held.
  Fixture fixture;
  FakePadd padd_socket(fixture.dir.path);
  const auto target = fixture.launch();

  FakeClient client(fixture.control.port(), target.connect_data, launch_request().aes_key);
  REQUIRE(client.wait_connected(5s));
  client.send(controller_multi(1, pkts::CONTROLLER_BTN::A, 0, 0, 0, 0, 0, 0, 1u << 1));
  REQUIRE(padd_socket.receive(5s).has_value()); // arrive
  REQUIRE(padd_socket.receive(5s).has_value()); // state

  client.disconnect_now();

  const auto leave = padd_socket.receive(5s);
  REQUIRE(leave.has_value());
  CHECK(json::parse(*leave) == json::parse(R"({"op":"leave","device":"dtest","pad":1})"));
}

TEST_CASE("a client that leaves without Quit releases its screen", "[control]") {
  // Critical C1, the whole path: Moonlight's Android client ends a session with a
  // plain ENet disconnect, not a termination packet, so the stream must stop and
  // the screen must be released from here.
  Fixture fixture;
  FakePadd padd_socket(fixture.dir.path);
  const auto target = fixture.launch();
  fixture.sessions.announce("dtest", stream_config());
  REQUIRE(fixture.sessions.streaming("dtest"));

  FakeClient client(fixture.control.port(), target.connect_data, launch_request().aes_key);
  REQUIRE(client.wait_connected(5s));
  // One pad packet, and padd seeing it, is the sync point: it proves the channel
  // registered this peer (ENet reports a client that resets within the handshake
  // as a disconnect with no connect event, so a real client's first packet is
  // what the server's peer state comes from).
  client.send(controller_arrival(0));
  REQUIRE(padd_socket.receive(5s).has_value());

  client.disconnect_now();

  REQUIRE(wait_until([&] { return !fixture.sessions.streaming("dtest"); }));
  REQUIRE(wait_until([&] { return !fixture.runner.released().empty(); }));
  CHECK(fixture.runner.released() == std::vector<std::string>{"dtest"});
  // The launch stays for a quick /resume, which opens the same screen again.
  CHECK(fixture.sessions.target_for_ip("127.0.0.1").has_value());
  // So Moonlight still sees the app running, and its Quit sees it stop.
  CHECK(fixture.sessions.running("dtest"));
  fixture.sessions.cancel("dtest");
  CHECK_FALSE(fixture.sessions.running("dtest"));
}

TEST_CASE("a connect no launch owns is disconnected", "[control]") {
  Fixture fixture;
  FakePadd padd_socket(fixture.dir.path);
  fixture.launch();

  FakeClient stranger(fixture.control.port(), 0xDEADBEEF, launch_request().aes_key);
  // The server disconnects it at once. ENet reports the handshake as connected
  // first, so what matters is that the connection is closed and padd heard
  // nothing about a pad.
  CHECK(stranger.wait_disconnected(5s));
  CHECK_FALSE(padd_socket.receive(100ms).has_value());
}

// --- rumble -----------------------------------------------------------------

TEST_CASE("rumble from padd reaches the client encrypted", "[control]") {
  Fixture fixture;
  FakePadd padd_socket(fixture.dir.path);
  const auto target = fixture.launch();

  FakeClient client(fixture.control.port(), target.connect_data, launch_request().aes_key);
  REQUIRE(client.wait_connected(5s));

  padd_socket.send_rumble(fixture.dir.path,
                          R"({"op":"rumble","device":"dtest","pad":1,"low":4660,"high":65535})");
  const auto rumble = client.wait_packet(5s);
  REQUIRE(rumble.has_value());
  REQUIRE(packet_type(*rumble) == pkts::RUMBLE_DATA);
  moonlight::control::ControlRumblePacket packet{};
  std::memcpy(&packet, rumble->data(), std::min(sizeof(packet), rumble->size()));
  CHECK(boost::endian::little_to_native(packet.controller_number) == 1);
  CHECK(boost::endian::little_to_native(packet.low_freq) == 4660);
  CHECK(boost::endian::little_to_native(packet.high_freq) == 65535);
}

// --- mouse, keyboard and touch to the screen's input daemon (ADR 0028) ------

/// The next JSON datagram the daemon's socket receives, or nothing.
std::optional<json::value> receive_json(FakeInput &input, std::chrono::milliseconds timeout) {
  const auto datagram = input.receive(timeout);
  if (!datagram) {
    return std::nullopt;
  }
  return json::parse(*datagram);
}

TEST_CASE("mouse, keys and text become datagrams for the device's own screen", "[control][input]") {
  Fixture fixture;
  FakePadd padd_socket(fixture.dir.path);
  const auto target = fixture.launch();
  FakeInput input(fixture.screen_socket("dtest"));
  FakeClient client(fixture.control.port(), target.connect_data, launch_request().aes_key);
  REQUIRE(client.wait_connected(5s));

  client.send(mouse_move_rel(12, -7));
  CHECK(receive_json(input, 5s) == json::parse(R"({"op":"rel","dx":12,"dy":-7,"dev":"dtest"})"));

  // Moonlight sends the client's pointer in its own window, so the daemon gets a
  // fraction of the screen; a zero size is not a position.
  client.send(mouse_move_abs(320, 180, 640, 360));
  const auto absolute = receive_json(input, 5s);
  REQUIRE(absolute.has_value());
  const auto &object = absolute->as_object();
  CHECK(object.at("op") == "abs");
  CHECK(object.at("x").as_double() == 0.5);
  CHECK(object.at("y").as_double() == 0.5);
  CHECK(object.at("dev") == "dtest");
  client.send(mouse_move_abs(1, 1, 0, 0));
  CHECK_FALSE(receive_json(input, 200ms).has_value());

  client.send(mouse_button(1, true));
  CHECK(receive_json(input, 5s) == json::parse(R"({"op":"button","button":1,"down":true,"dev":"dtest"})"));
  client.send(mouse_button(1, false));
  CHECK(receive_json(input, 5s) == json::parse(R"({"op":"button","button":1,"down":false,"dev":"dtest"})"));
  client.send(mouse_button(6, true)); // Moonlight only numbers 1 to 5
  CHECK_FALSE(receive_json(input, 200ms).has_value());

  client.send(mouse_scroll(120));
  CHECK(receive_json(input, 5s) == json::parse(R"({"op":"scroll","dy":120,"dev":"dtest"})"));
  client.send(mouse_hscroll(-120));
  CHECK(receive_json(input, 5s) == json::parse(R"({"op":"hscroll","dx":-120,"dev":"dtest"})"));

  // Moonlight sets the high bit of its key code; the daemon wants the VK alone.
  client.send(keyboard(0x41, true));
  CHECK(receive_json(input, 5s) == json::parse(R"({"op":"key","vk":65,"down":true,"dev":"dtest"})"));
  client.send(keyboard(0x41, false));
  CHECK(receive_json(input, 5s) == json::parse(R"({"op":"key","vk":65,"down":false,"dev":"dtest"})"));

  client.send(utf8_text("Plex"));
  CHECK(receive_json(input, 5s) == json::parse(R"({"op":"text","text":"Plex","dev":"dtest"})"));
}

TEST_CASE("text arrives with the length the client sent, not a full struct", "[control][input]") {
  // The on-screen keyboard's text is the one input a Moonlight client truncates:
  // the packet is 12 + n bytes. A size check against the 44 byte struct dropped
  // every character (the review's C1). "ç" is 2 UTF-8 bytes, and 32 is the most a
  // packet holds.
  Fixture fixture;
  FakePadd padd_socket(fixture.dir.path);
  const auto target = fixture.launch();
  FakeInput input(fixture.screen_socket("dtest"));
  FakeClient client(fixture.control.port(), target.connect_data, launch_request().aes_key);
  REQUIRE(client.wait_connected(5s));

  client.send(utf8_text("\u00e7"));
  CHECK(receive_json(input, 5s) == json::parse(R"({"op":"text","text":"\u00e7","dev":"dtest"})"));

  const std::string full(pkts::UTF8_TEXT_MAX_LEN, 'a');
  client.send(utf8_text(full));
  const auto longest = receive_json(input, 5s);
  REQUIRE(longest.has_value());
  const auto &text = longest->as_object().at("text").as_string();
  CHECK(std::string_view(text.data(), text.size()) == full);

  // A packet shorter than its own input header is not text at all, and a
  // data_size that claims more than arrived cannot make us read past the end.
  pkts::INPUT_PKT short_text{};
  short_text.packet_type = 0x0206; // INPUT_DATA
  short_text.packet_len = 6;
  short_text.type = pkts::UTF8_TEXT;
  client.send(as_bytes(short_text).substr(0, 6));
  CHECK_FALSE(receive_json(input, 200ms).has_value());
  pkts::INPUT_PKT lying = short_text;
  lying.packet_len = static_cast<unsigned short>(sizeof(pkts::INPUT_PKT));
  lying.data_size = boost::endian::native_to_big(100u);
  client.send(as_bytes(lying));
  CHECK_FALSE(receive_json(input, 200ms).has_value());
}

TEST_CASE("touch becomes one datagram per finger event", "[control][input]") {
  Fixture fixture;
  FakePadd padd_socket(fixture.dir.path);
  const auto target = fixture.launch();
  FakeInput input(fixture.screen_socket("dtest"));
  FakeClient client(fixture.control.port(), target.connect_data, launch_request().aes_key);
  REQUIRE(client.wait_connected(5s));

  client.send(touch(pkts::TOUCH_EVENT_DOWN, 3, 0.25f, 0.75f));
  const auto down = receive_json(input, 5s);
  REQUIRE(down.has_value());
  const auto &object = down->as_object();
  CHECK(object.at("op") == "touch");
  CHECK(object.at("id").as_int64() == 3);
  CHECK(object.at("event") == "down");
  CHECK(object.at("x").as_double() == Catch::Approx(0.25));
  CHECK(object.at("y").as_double() == Catch::Approx(0.75));

  client.send(touch(pkts::TOUCH_EVENT_MOVE, 3, 0.5f, 0.5f));
  CHECK(receive_json(input, 5s) ==
        json::parse(R"({"op":"touch","id":3,"event":"move","x":0.5,"y":0.5,"dev":"dtest"})"));

  // A hover is not a finger: placing one would drag while the pen moves above
  // the screen and click when it leaves (the review's I3).
  client.send(touch(pkts::TOUCH_EVENT_HOVER, 3, 0.5f, 0.5f));
  client.send(touch(pkts::TOUCH_EVENT_HOVER_LEAVE, 3, 0.5f, 0.5f));
  CHECK_FALSE(receive_json(input, 200ms).has_value());

  // Moonlight's cancel-all is the daemon's cancel: no click may land.
  client.send(touch(pkts::TOUCH_EVENT_CANCEL_ALL, 0, 0.0f, 0.0f));
  const auto cancel = receive_json(input, 5s);
  REQUIRE(cancel.has_value());
  CHECK(cancel->as_object().at("event") == "cancel");
}

TEST_CASE("input follows a join and the screen left behind is released", "[control][input]") {
  Fixture fixture;
  FakePadd padd_socket(fixture.dir.path);
  const auto target = fixture.launch();
  FakeInput device(fixture.screen_socket("dtest"));
  FakeInput tv(fixture.screen_socket("tv"));

  // A stream must be running for the source poll to run at all (it follows the
  // screens of running streams), exactly as a device that is watching one.
  fixture.sessions.announce("dtest", stream_config());
  fake::ClientSocket video;
  video.send_to(fake::payload_ping(target.ping_payload), fixture.sessions.video_port());
  REQUIRE(fixture.parts.video->wait_for_calls(2, 5s));

  FakeClient client(fixture.control.port(), target.connect_data, launch_request().aes_key);
  REQUIRE(client.wait_connected(5s));

  client.send(mouse_move_rel(1, 1));
  REQUIRE(receive_json(device, 5s).has_value());

  // The device joins the TV: the source poll moves the stream, and input follows.
  fixture.runner.set_source(couchdogs::ScreenInfo{"tv", fixture.screen_socket("tv")});
  std::optional<json::value> on_tv;
  const auto deadline = std::chrono::steady_clock::now() + 5s;
  while (!on_tv && std::chrono::steady_clock::now() < deadline) {
    client.send(mouse_move_rel(2, 2));
    on_tv = receive_json(tv, 100ms);
  }
  // The first move on another screen puts its pointer where the stream draws
  // it (the middle) before the move itself.
  CHECK(on_tv == json::parse(R"({"op":"abs","x":0.5,"y":0.5,"dev":"dtest"})"));
  CHECK(receive_json(tv, 5s) == json::parse(R"({"op":"rel","dx":2,"dy":2,"dev":"dtest"})"));

  // Before the first event on the TV's screen, the screen it left was told to let
  // go: a key held across the join must not stay down in an app there.
  bool released = false;
  while (const auto queued = receive_json(device, 100ms)) {
    if (*queued == json::parse(R"({"op":"release","dev":"dtest"})")) {
      released = true;
    }
  }
  CHECK(released);
}

TEST_CASE("a device that leaves lets go of its held button and key", "[control][input]") {
  Fixture fixture;
  FakePadd padd_socket(fixture.dir.path);
  const auto target = fixture.launch();
  FakeInput input(fixture.screen_socket("dtest"));
  FakeClient client(fixture.control.port(), target.connect_data, launch_request().aes_key);
  REQUIRE(client.wait_connected(5s));

  client.send(mouse_button(1, true));
  REQUIRE(receive_json(input, 5s).has_value());

  client.disconnect_now();
  CHECK(receive_json(input, 5s) == json::parse(R"({"op":"release","dev":"dtest"})"));
}

TEST_CASE("a screen without an input daemon costs the event, not the session", "[control][input]") {
  // A screen whose daemon never started (an older image, a crash loop): the
  // mouse and key datagrams are dropped, and the pads keep working.
  Fixture fixture;
  FakePadd padd_socket(fixture.dir.path);
  const auto target = fixture.launch();
  FakeClient client(fixture.control.port(), target.connect_data, launch_request().aes_key);
  REQUIRE(client.wait_connected(5s));

  client.send(mouse_move_rel(4, 4));
  client.send(keyboard(0x41, true));
  client.send(controller_arrival(0));
  REQUIRE(padd_socket.receive(5s).has_value());
  CHECK_FALSE(padd_socket.receive(100ms).has_value());
}

// --- hold notices (ADR 0033) ------------------------------------------------

TEST_CASE("a hold from padd reaches its handler, and nothing else does", "[control]") {
  TempDir dir;
  couchdogs::PaddClient padd(dir.path);
  std::mutex mutex;
  std::vector<std::tuple<std::string, bool, std::chrono::milliseconds>> holds;
  padd.on_hold([&](const std::string &device, bool down, std::chrono::milliseconds duration) {
    std::lock_guard lock(mutex);
    holds.emplace_back(device, down, duration);
  });
  padd.start();

  boost::asio::io_context io;
  boost::asio::local::datagram_protocol::socket sender{io};
  sender.open();
  const auto server = boost::asio::local::datagram_protocol::endpoint((dir.path / "server.sock").string());
  for (const auto &datagram : {std::string(R"({"op":"hold","device":"dtest","down":true,"seconds":1})"),
                               std::string(R"({"op":"hold","device":"dtest","down":false})"),
                               // A malformed hold, a bad device and an op padd never
                               // sends are all dropped without a callback.
                               std::string(R"({"op":"hold","device":"","down":true})"),
                               std::string(R"({"op":"hold","device":"dtest","down":"yes"})"),
                               std::string(R"({"op":"rumble","device":"dtest","pad":1,"low":1,"high":2})")}) {
    sender.send_to(boost::asio::buffer(datagram.data(), datagram.size()), server);
  }

  const auto deadline = std::chrono::steady_clock::now() + 5s;
  while (std::chrono::steady_clock::now() < deadline) {
    {
      std::lock_guard lock(mutex);
      if (holds.size() >= 2) {
        break;
      }
    }
    std::this_thread::sleep_for(5ms);
  }
  std::lock_guard lock(mutex);
  REQUIRE(holds.size() == 2);
  CHECK(std::get<0>(holds[0]) == "dtest");
  CHECK(std::get<1>(holds[0]));
  CHECK(std::get<2>(holds[0]) == 1000ms);
  CHECK_FALSE(std::get<1>(holds[1]));
  padd.stop();
}

// --- the touch menu's badge (ADR 0048) --------------------------------------

TEST_CASE("a touch on the touch menu's badge opens its menu and a pad hides it on the control channel",
          "[control][input]") {
  Fixture fixture;
  FakePadd padd_socket(fixture.dir.path);
  const auto target = fixture.launch();
  const auto stream = start_stream(fixture, target);
  // An app in front of the device's own screen, no pad: the badge shows.
  fixture.runner.set_source(couchdogs::ScreenInfo{"dtest", fixture.screen_socket("dtest"), true});
  REQUIRE(wait_until([&] { return stream->tap_at(0.01, 0.01).kind == couchdogs::Tap::Kind::open_menu; }));
  FakeInput device(fixture.screen_socket("dtest"));
  FakeClient client(fixture.control.port(), target.connect_data, launch_request().aes_key);
  REQUIRE(client.wait_connected(5s));

  // A touch on the badge opens the menu and is eaten: the app never hears it.
  client.send(touch(pkts::TOUCH_EVENT_DOWN, 3, 0.01f, 0.01f));
  REQUIRE(wait_until([&] { return !fixture.runner.menus().empty(); }));
  CHECK(fixture.runner.menus().front() ==
        std::make_pair(std::string("dtest"), std::string()));
  CHECK_FALSE(receive_json(device, 300ms).has_value());
  client.send(touch(pkts::TOUCH_EVENT_UP, 3, 0.01f, 0.01f));
  CHECK_FALSE(receive_json(device, 300ms).has_value());

  // A pad arrives: no badge, so the same tap is the app's own again.
  client.send(controller_arrival(0));
  REQUIRE(wait_until([&] { return stream->tap_at(0.01, 0.01).kind == couchdogs::Tap::Kind::pass; }));
  client.send(touch(pkts::TOUCH_EVENT_DOWN, 4, 0.01f, 0.01f));
  const auto app_touch = receive_json(device, 5s);
  REQUIRE(app_touch.has_value());
  CHECK(app_touch->as_object().at("op") == "touch");
  CHECK(app_touch->as_object().at("id").as_int64() == 4);

  // The pad leaves: the badge comes back for its next tap.
  client.send(controller_multi(0, 0, 0, 0, 0, 0, 0, 0, 0));
  REQUIRE(wait_until([&] { return stream->tap_at(0.01, 0.01).kind == couchdogs::Tap::Kind::open_menu; }));
  CHECK_FALSE(stream->failed());
}

// --- the join ring's menu (ADR 0033) ----------------------------------------

TEST_CASE("a left click on the join ring opens its menu on the control channel", "[control][input]") {
  Fixture fixture;
  FakePadd padd_socket(fixture.dir.path);
  const auto target = fixture.launch();
  const auto stream = start_stream(fixture, target);
  join_tv(fixture, stream);
  FakeInput tv(fixture.screen_socket("tv"));
  FakeClient client(fixture.control.port(), target.connect_data, launch_request().aes_key);
  REQUIRE(client.wait_connected(5s));

  // The pointer goes to the ring's corner (0.01, 0.01) first: a desktop client
  // sends only relative moves, and a click lands where the stream draws it.
  client.send(mouse_move_abs(1, 1, 100, 100));
  const auto moved = receive_json(tv, 5s);
  REQUIRE(moved.has_value());
  CHECK(moved->as_object().at("op") == "abs");

  // The press opens the menu and is not a click in the app: no button datagram,
  // one empty item to the runner.
  client.send(mouse_button(1, true));
  REQUIRE(wait_until([&] { return !fixture.runner.menus().empty(); }));
  CHECK(fixture.runner.menus().front() ==
        std::make_pair(std::string("dtest"), std::string()));
  CHECK_FALSE(receive_json(tv, 300ms).has_value());
}

TEST_CASE("eaten_release_stays_eaten through the control channel, also after a state change",
          "[control][input]") {
  Fixture fixture;
  FakePadd padd_socket(fixture.dir.path);
  const auto target = fixture.launch();
  const auto stream = start_stream(fixture, target);
  join_tv(fixture, stream);
  FakeInput tv(fixture.screen_socket("tv"));
  FakeInput device(fixture.screen_socket("dtest"));
  FakeClient client(fixture.control.port(), target.connect_data, launch_request().aes_key);
  REQUIRE(client.wait_connected(5s));

  client.send(mouse_move_abs(1, 1, 100, 100));
  REQUIRE(receive_json(tv, 5s).has_value());
  client.send(mouse_button(1, true));
  REQUIRE(wait_until([&] { return !fixture.runner.menus().empty(); }));

  // The stream goes back to the device's own screen before the release: the
  // release still follows the eaten press (state is not asked again).
  fixture.runner.set_source(std::nullopt);
  REQUIRE(wait_until([&] { return !stream->on_tv(); }));
  client.send(mouse_button(1, false));
  CHECK_FALSE(receive_json(tv, 300ms).has_value());
  CHECK_FALSE(receive_json(device, 300ms).has_value());
}

TEST_CASE("a touch on a menu item does it and eats that finger on the control channel",
          "[control][input]") {
  Fixture fixture;
  FakePadd padd_socket(fixture.dir.path);
  const auto target = fixture.launch();
  write_notice(fixture.screen_socket("dtest").parent_path(),
               menu_frame(64, 64, {{"close", 20, 20, 20, 20}}));
  const auto stream = start_stream(fixture, target);
  FakeInput device(fixture.screen_socket("dtest"));
  FakeClient client(fixture.control.port(), target.connect_data, launch_request().aes_key);
  REQUIRE(client.wait_connected(5s));

  // (30, 30) of the 64 x 64 fake frame is inside the close box.
  client.send(touch(pkts::TOUCH_EVENT_DOWN, 7, 30.0f / 64.0f, 30.0f / 64.0f));
  REQUIRE(wait_until([&] { return !fixture.runner.menus().empty(); }));
  CHECK(fixture.runner.menus().front() ==
        std::make_pair(std::string("dtest"), std::string("close")));
  CHECK_FALSE(receive_json(device, 300ms).has_value()); // the down is the menu's

  // The same finger's move and up are not a click in the app either.
  client.send(touch(pkts::TOUCH_EVENT_MOVE, 7, 0.5f, 0.5f));
  CHECK_FALSE(receive_json(device, 300ms).has_value());
  client.send(touch(pkts::TOUCH_EVENT_UP, 7, 0.5f, 0.5f));
  CHECK_FALSE(receive_json(device, 300ms).has_value());

  // The next finger is not eaten: the menu's file is gone with it (the runner
  // clears the menu), so the same spot now passes to the app.
  std::filesystem::remove(fixture.screen_socket("dtest").parent_path() /
                          couchdogs::kNoticeFileName);
  client.send(touch(pkts::TOUCH_EVENT_DOWN, 8, 0.5f, 0.5f));
  const auto next = receive_json(device, 5s);
  REQUIRE(next.has_value());
  CHECK(next->as_object().at("id").as_int64() == 8);
}

TEST_CASE("a touch outside a shown menu dismisses it and still reaches the app on the control channel",
          "[control][input]") {
  Fixture fixture;
  FakePadd padd_socket(fixture.dir.path);
  const auto target = fixture.launch();
  write_notice(fixture.screen_socket("dtest").parent_path(),
               menu_frame(64, 64, {{"leave", 4, 4, 20, 20}}));
  const auto stream = start_stream(fixture, target);
  FakeInput device(fixture.screen_socket("dtest"));
  FakeClient client(fixture.control.port(), target.connect_data, launch_request().aes_key);
  REQUIRE(client.wait_connected(5s));

  // Away from the leave box and from the ring (this device is on its own screen
  // anyway): the press dismisses the menu and is the app's own tap.
  client.send(touch(pkts::TOUCH_EVENT_DOWN, 4, 0.9f, 0.9f));
  const auto down = receive_json(device, 5s);
  REQUIRE(down.has_value());
  CHECK(down->as_object().at("op") == "touch");
  CHECK(down->as_object().at("event") == "down");
  CHECK(down->as_object().at("id").as_int64() == 4);
  REQUIRE(wait_until([&] { return !fixture.runner.menus().empty(); }));
  CHECK(fixture.runner.menus().front() ==
        std::make_pair(std::string("dtest"), std::string("dismiss")));
}

TEST_CASE("a right click on the join ring passes on the control channel", "[control][input]") {
  Fixture fixture;
  FakePadd padd_socket(fixture.dir.path);
  const auto target = fixture.launch();
  const auto stream = start_stream(fixture, target);
  join_tv(fixture, stream);
  FakeInput tv(fixture.screen_socket("tv"));
  FakeClient client(fixture.control.port(), target.connect_data, launch_request().aes_key);
  REQUIRE(client.wait_connected(5s));

  client.send(mouse_move_abs(1, 1, 100, 100));
  REQUIRE(receive_json(tv, 5s).has_value());

  // Moonlight numbers the right button 3: it reaches the app and opens nothing.
  client.send(mouse_button(3, true));
  const auto press = receive_json(tv, 5s);
  REQUIRE(press.has_value());
  CHECK(press->as_object().at("op") == "button");
  CHECK(press->as_object().at("button").as_int64() == 3);
  CHECK(press->as_object().at("down").as_bool());
  CHECK(fixture.runner.menus().empty());
}

TEST_CASE("a cancel-all still reaches the app when the menu holds a finger on the control channel",
          "[control][input]") {
  Fixture fixture;
  FakePadd padd_socket(fixture.dir.path);
  const auto target = fixture.launch();
  write_notice(fixture.screen_socket("dtest").parent_path(),
               menu_frame(64, 64, {{"close", 20, 20, 20, 20}}));
  const auto stream = start_stream(fixture, target);
  FakeInput device(fixture.screen_socket("dtest"));
  FakeClient client(fixture.control.port(), target.connect_data, launch_request().aes_key);
  REQUIRE(client.wait_connected(5s));

  // Finger 0 lands on an item and is the menu's: the app never hears its down.
  client.send(touch(pkts::TOUCH_EVENT_DOWN, 0, 30.0f / 64.0f, 30.0f / 64.0f));
  REQUIRE(wait_until([&] { return !fixture.runner.menus().empty(); }));
  CHECK_FALSE(receive_json(device, 300ms).has_value());

  // Finger 1 lands away from the item: that down is the app's own.
  client.send(touch(pkts::TOUCH_EVENT_DOWN, 1, 0.9f, 0.9f));
  const auto app_down = receive_json(device, 5s);
  REQUIRE(app_down.has_value());
  CHECK(app_down->as_object().at("id").as_int64() == 1);

  // Cancelling every finger must still reach the app, or its finger 1 stays
  // pressed there. The menu's own finger 0 is forgotten.
  client.send(touch(pkts::TOUCH_EVENT_CANCEL_ALL, 0, 0.0f, 0.0f));
  const auto cancel = receive_json(device, 5s);
  REQUIRE(cancel.has_value());
  CHECK(cancel->as_object().at("op") == "touch");
  CHECK(cancel->as_object().at("event") == "cancel");
}

TEST_CASE("a reused finger id is not stuck eaten on the control channel", "[control][input]") {
  Fixture fixture;
  FakePadd padd_socket(fixture.dir.path);
  const auto target = fixture.launch();
  const auto run = fixture.screen_socket("dtest").parent_path();
  write_notice(run, menu_frame(64, 64, {{"close", 20, 20, 20, 20}}));
  const auto stream = start_stream(fixture, target);
  FakeInput device(fixture.screen_socket("dtest"));
  FakeClient client(fixture.control.port(), target.connect_data, launch_request().aes_key);
  REQUIRE(client.wait_connected(5s));

  // Android reuses finger ids 0 and 1. Finger 0 opens an item and its up is lost
  // (the menu's file goes before it arrives).
  client.send(touch(pkts::TOUCH_EVENT_DOWN, 0, 30.0f / 64.0f, 30.0f / 64.0f));
  REQUIRE(wait_until([&] { return !fixture.runner.menus().empty(); }));
  CHECK_FALSE(receive_json(device, 300ms).has_value());
  std::filesystem::remove(run / couchdogs::kNoticeFileName);

  // A new finger reusing id 0 now passes: its down, move and up all reach the
  // app instead of being dropped as the old eaten finger.
  client.send(touch(pkts::TOUCH_EVENT_DOWN, 0, 0.5f, 0.5f));
  const auto down = receive_json(device, 5s);
  REQUIRE(down.has_value());
  CHECK(down->as_object().at("event") == "down");
  CHECK(down->as_object().at("id").as_int64() == 0);

  client.send(touch(pkts::TOUCH_EVENT_MOVE, 0, 0.6f, 0.6f));
  const auto move = receive_json(device, 5s);
  REQUIRE(move.has_value());
  CHECK(move->as_object().at("event") == "move");

  client.send(touch(pkts::TOUCH_EVENT_UP, 0, 0.6f, 0.6f));
  const auto up = receive_json(device, 5s);
  REQUIRE(up.has_value());
  CHECK(up->as_object().at("event") == "up");
}
