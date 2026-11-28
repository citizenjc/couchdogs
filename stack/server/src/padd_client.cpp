// Couchdogs' side of the padd link (M6a Task 9). See padd_client.hpp for what it
// is and why it is one datagram per call.
//
// Ours, not copied: Wolf had no such link, its pads were inputtino devices in
// the session process.

#include <padd_client.hpp>

#include <algorithm>
#include <array>
#include <atomic>
#include <cerrno>
#include <chrono>
#include <cstdlib>
#include <cstring>
#include <format>
#include <mutex>
#include <stdexcept>
#include <string_view>
#include <thread>
#include <vector>

#include <poll.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

#include <boost/json.hpp>
#include <helpers/logger.hpp>

namespace couchdogs {
namespace {

/// One datagram: four pads of state plus room for what padd may add later.
constexpr std::size_t kMaxDatagram = 8192;
/// How long the reader waits for a datagram before it checks for a stop.
constexpr int kReaderPollMs = 200;
/// Moonlight numbers its controllers 0 to 3; padd's router only knows those.
constexpr int kMaxPad = 3;

/// AF_UNIX address for `path`. A path longer than sun_path is a configuration
/// error (the default directory and the tests' temporary ones are far shorter).
sockaddr_un address_for(const std::filesystem::path &path) {
  sockaddr_un address{};
  address.sun_family = AF_UNIX;
  const auto text = path.string();
  if (text.size() >= sizeof(address.sun_path)) {
    throw std::runtime_error("socket path too long: " + text);
  }
  std::memcpy(address.sun_path, text.c_str(), text.size() + 1);
  return address;
}

/// A device id as state.cpp builds it: `d` and hex. Nothing else may reach a
/// JSON string padd parses, so a device id that came from somewhere new cannot
/// break the datagram format.
bool safe_device(const std::string &device) {
  return !device.empty() && device.size() <= 64 &&
         std::all_of(device.begin(), device.end(), [](char c) {
           return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || c == '-' || c == '_';
         });
}

bool safe_pad(int pad) { return pad >= 0 && pad <= kMaxPad; }

} // namespace

struct PaddClient::Impl {
  std::filesystem::path directory;
  std::filesystem::path remote_path; // padd binds it; we send pad events there
  std::filesystem::path server_path; // we bind it; padd sends rumble there
  int send_fd = -1;
  int receive_fd = -1;
  sockaddr_un remote_address{};
  /// The rumble handler, set once at startup and cleared on stop: the reader
  /// thread may be in it while the handler's owner goes away.
  std::mutex handler_mutex;
  Rumble on_rumble;
  Hold on_hold;
  std::thread reader;
  std::atomic<bool> stopping{false};
  /// Set while a send fails, so a server that starts before padd logs one line
  /// instead of one per pad event (a pad sends 60 a second).
  bool unreachable = false;

  /// Sends one datagram to padd. A peer that is not there (padd not started, or
  /// restarting) only costs this datagram, and is logged once.
  void send(const std::string &datagram) {
    if (send_fd < 0) {
      return; // start() failed: the caller already logged why
    }
    const auto sent = ::sendto(send_fd, datagram.data(), datagram.size(), 0,
                               reinterpret_cast<const sockaddr *>(&remote_address), sizeof(remote_address));
    if (sent < 0) {
      if (!unreachable) {
        unreachable = true;
        logs::log(logs::warning, "[control] padd is not listening on {} ({}), dropping pad events until it does",
                  remote_path.string(), std::strerror(errno));
      }
      return;
    }
    if (unreachable) {
      unreachable = false;
      logs::log(logs::info, "[control] padd is listening again on {}", remote_path.string());
    }
  }

  /// One rumble datagram, or nothing when it is not one. Never logs the payload:
  /// only padd sends here, and a malformed datagram is padd's bug to see.
  void handle(std::string_view datagram) {
    boost::json::value parsed;
    try {
      parsed = boost::json::parse(datagram);
    } catch (const boost::system::system_error &) {
      return;
    }
    const auto &object = parsed.as_object();
    const auto &op = object.at("op").as_string();
    if (op == "hold") {
      const auto &device = object.at("device").as_string();
      if (!safe_device(std::string(device))) {
        return;
      }
      const auto down = object.at("down").as_bool();
      // Milliseconds, bounded, so a bad datagram cannot make the fill run for a
      // day: a hold is about a second.
      auto seconds = object.contains("seconds") ? object.at("seconds").to_number<double>() : 1.0;
      seconds = std::clamp(seconds, 0.1, 10.0);
      Hold handler;
      {
        std::lock_guard lock(handler_mutex);
        handler = on_hold;
      }
      if (handler) {
        handler(std::string(device), down,
                std::chrono::milliseconds{static_cast<long long>(seconds * 1000)});
      }
      return;
    }
    if (op != "rumble") {
      return;
    }
    const auto &device = object.at("device").as_string();
    const auto pad = static_cast<int>(object.at("pad").as_int64());
    const auto low = object.at("low").as_int64();
    const auto high = object.at("high").as_int64();
    if (!safe_device(std::string(device)) || !safe_pad(pad) || low < 0 || low > 0xFFFF || high < 0 || high > 0xFFFF) {
      return;
    }
    Rumble handler;
    {
      std::lock_guard lock(handler_mutex);
      handler = on_rumble;
    }
    if (handler) {
      handler(std::string(device), pad, static_cast<std::uint16_t>(low), static_cast<std::uint16_t>(high));
    }
  }

  void serve() {
    std::array<char, kMaxDatagram> buffer{};
    while (!stopping.load(std::memory_order_acquire)) {
      pollfd waiting{receive_fd, POLLIN, 0};
      const int ready = ::poll(&waiting, 1, kReaderPollMs);
      if (ready <= 0) {
        continue; // a timeout (check for a stop) or a signal
      }
      const auto size = ::recv(receive_fd, buffer.data(), buffer.size(), 0);
      if (size <= 0) {
        continue;
      }
      try {
        handle(std::string_view(buffer.data(), static_cast<std::size_t>(size)));
      } catch (const std::exception &) {
        // A datagram shaped like none of padd's: drop it, keep reading.
      }
    }
  }
};

PaddClient::PaddClient(std::filesystem::path directory) : impl_(std::make_unique<Impl>()) {
  impl_->directory = std::move(directory);
  impl_->remote_path = impl_->directory / "remote.sock";
  impl_->server_path = impl_->directory / "server.sock";
  impl_->remote_address = address_for(impl_->remote_path);
}

PaddClient::~PaddClient() {
  stop();
}

void PaddClient::start() {
  std::error_code error;
  // padd may start after us, so the directory is ours to create too.
  std::filesystem::create_directories(impl_->directory, error);
  // A socket file left by a previous run would make bind fail for ever.
  std::filesystem::remove(impl_->server_path, error);

  impl_->send_fd = ::socket(AF_UNIX, SOCK_DGRAM, 0);
  if (impl_->send_fd < 0) {
    throw std::runtime_error(std::format("cannot create a unix datagram socket: {}", std::strerror(errno)));
  }
  impl_->receive_fd = ::socket(AF_UNIX, SOCK_DGRAM, 0);
  if (impl_->receive_fd < 0) {
    const auto message = std::string(std::strerror(errno));
    stop();
    throw std::runtime_error("cannot create a unix datagram socket: " + message);
  }
  const auto address = address_for(impl_->server_path);
  if (::bind(impl_->receive_fd, reinterpret_cast<const sockaddr *>(&address), sizeof(address)) < 0) {
    const auto message = std::format("cannot bind {}: {}", impl_->server_path.string(), std::strerror(errno));
    stop();
    throw std::runtime_error(message);
  }
  impl_->stopping.store(false, std::memory_order_release);
  impl_->reader = std::thread([this] { impl_->serve(); });
}

void PaddClient::stop() {
  impl_->stopping.store(true, std::memory_order_release);
  if (impl_->reader.joinable()) {
    impl_->reader.join();
  }
  for (int *fd : {&impl_->receive_fd, &impl_->send_fd}) {
    if (*fd >= 0) {
      ::close(*fd);
      *fd = -1;
    }
  }
}

void PaddClient::on_rumble(Rumble handler) {
  std::lock_guard lock(impl_->handler_mutex);
  impl_->on_rumble = std::move(handler);
}

void PaddClient::on_hold(Hold handler) {
  std::lock_guard lock(impl_->handler_mutex);
  impl_->on_hold = std::move(handler);
}

void PaddClient::arrive(const std::string &device, int pad, const std::string &family) {
  if (!safe_device(device) || !safe_pad(pad)) {
    return;
  }
  // The family comes from Moonlight's controller type, so padd can label the
  // buttons the pad actually prints (ADR 0046). It is one of padd's own words,
  // never a client's text.
  const std::string safe_family =
      family == "playstation" || family == "nintendo" ? family : "xbox";
  impl_->send(std::format(R"({{"op":"arrive","device":"{}","pad":{},"family":"{}"}})",
                          device, pad, safe_family));
}

void PaddClient::state(const std::string &device, int pad,
                       const moonlight::control::pkts::CONTROLLER_MULTI_PACKET &packet) {
  if (!safe_device(device) || !safe_pad(pad)) {
    return;
  }
  // Moonlight's flags are 32 bits: the low half in button_flags, the high half
  // in buttonFlags2 (Sunshine's extension). padd maps them to inputtino's bits.
  const auto buttons = static_cast<std::uint32_t>(static_cast<std::uint16_t>(packet.button_flags)) |
                       (static_cast<std::uint32_t>(static_cast<std::uint16_t>(packet.buttonFlags2)) << 16);
  impl_->send(std::format(
      R"({{"op":"state","device":"{}","pad":{},"buttons":{},"lt":{},"rt":{},"lx":{},"ly":{},"rx":{},"ry":{}}})",
      device, pad, buttons, static_cast<int>(packet.left_trigger), static_cast<int>(packet.right_trigger),
      static_cast<int>(packet.left_stick_x), static_cast<int>(packet.left_stick_y),
      static_cast<int>(packet.right_stick_x), static_cast<int>(packet.right_stick_y)));
}

void PaddClient::leave(const std::string &device, int pad) {
  if (!safe_device(device) || !safe_pad(pad)) {
    return;
  }
  impl_->send(std::format(R"({{"op":"leave","device":"{}","pad":{}}})", device, pad));
}

void PaddClient::battery(const std::string &device, int pad, int percent, bool charging) {
  if (!safe_device(device) || !safe_pad(pad)) {
    return;
  }
  const auto value = percent >= 0 && percent <= 100 ? std::to_string(percent) : std::string("null");
  impl_->send(std::format(R"({{"op":"battery","device":"{}","pad":{},"percent":{},"charging":{}}})", device, pad,
                          value, charging ? "true" : "false"));
}

void PaddClient::key_hold(const std::string &device, KeyHoldOp op) {
  if (!safe_device(device)) {
    return;
  }
  const char *name = op == KeyHoldOp::start    ? "hold_start"
                     : op == KeyHoldOp::cancel ? "hold_cancel"
                                               : "hold_home";
  impl_->send(std::format(R"({{"op":"{}","device":"{}"}})", name, device));
}

std::filesystem::path padd_socket_dir() {
  const char *directory = std::getenv("PADD_SOCKET_DIR");
  return directory != nullptr && *directory != '\0' ? std::filesystem::path(directory)
                                                    : std::filesystem::path("/run/couchdogs-padd");
}

} // namespace couchdogs
