// Couchdogs' control channel (M6a Task 9): Moonlight's encrypted control stream
// from a real ENet client on loopback, out to padd's sockets and into the device's
// stream.
//
// The AES-GCM vectors in the first case are ported from Wolf (games-on-whales/wolf,
// MIT) tests/testControl.cpp at dfbcda0, packets taken from a real session; Wolf's
// functions took the key as Moonlight's hex string and ours take the launch's 16
// bytes, which is the only change.

#include <catch2/catch_test_macros.hpp>

#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <cstring>
#include <deque>
#include <filesystem>
#include <functional>
#include <iterator>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <string_view>
#include <thread>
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
  couchdogs::ScreenInfo open_screen(const std::string &device, int, int, int, const std::string &) override {
    std::lock_guard lock(mutex_);
    opens_.push_back(device);
    return {device, std::filesystem::path("/run/couchdogs-screens") / device / "run/pipewire-0"};
  }
  void release_screen(const std::string &device) override {
    std::lock_guard lock(mutex_);
    released_.push_back(device);
  }

  std::vector<std::string> opens() const {
    std::lock_guard lock(mutex_);
    return opens_;
  }

  std::vector<std::string> released() const {
    std::lock_guard lock(mutex_);
    return released_;
  }

private:
  mutable std::mutex mutex_;
  std::vector<std::string> opens_;
  std::vector<std::string> released_;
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

std::string controller_arrival(int pad) {
  pkts::CONTROLLER_ARRIVAL_PACKET packet{};
  packet.packet_type = 0x0206;
  packet.packet_len = sizeof(packet);
  packet.data_size = sizeof(packet) - sizeof(pkts::INPUT_PKT);
  packet.type = pkts::CONTROLLER_ARRIVAL;
  packet.controller_number = static_cast<std::uint8_t>(pad);
  packet.controller_type = pkts::CONTROLLER_TYPE::XBOX;
  packet.capabilities = pkts::CONTROLLER_CAPABILITIES::ANALOG_TRIGGERS | pkts::CONTROLLER_CAPABILITIES::RUMBLE;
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
  Fixture() : sessions(settings(), runner, parts.factory()), padd(dir.path), control(free_port(), sessions, padd) {
    sessions.start();
    padd.start();
    control.start();
  }

  ~Fixture() {
    control.stop();
    padd.stop();
    sessions.stop_all();
  }

  Fixture(const Fixture &) = delete;
  Fixture &operator=(const Fixture &) = delete;

  static couchdogs::SessionManager::Settings settings() {
    couchdogs::SessionManager::Settings settings;
    settings.base_port = 47000;
    settings.video_port = 0;
    settings.audio_port = 0;
    return settings;
  }

  /// A launch of `device` and the connect data its control connection uses.
  couchdogs::Rtsp::RtspTarget launch(const std::string &device = "dtest") {
    sessions.launch(launch_request(device));
    const auto target = sessions.target_for_ip("127.0.0.1");
    REQUIRE(target.has_value());
    return *target;
  }

  TempDir dir;
  FakeRunner runner;
  fake::Parts parts;
  couchdogs::SessionManager sessions;
  couchdogs::PaddClient padd;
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
  CHECK(json::parse(*arrival) == json::parse(R"({"op":"arrive","device":"dtest","pad":1})"));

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
  CHECK(json::parse(*arrival) == json::parse(R"({"op":"arrive","device":"dtest","pad":2})"));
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
