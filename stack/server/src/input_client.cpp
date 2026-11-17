// Couchdogs' side of the input daemon (ADR 0028). See input_client.hpp for what
// it is and why every event is one datagram.

#include <input_client.hpp>

#include <cerrno>
#include <cstring>
#include <format>
#include <stdexcept>
#include <string>

#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

#include <helpers/logger.hpp>

namespace couchdogs {
namespace {

/// AF_UNIX address for `path`. A path longer than sun_path is a configuration
/// error; every real one here is far shorter.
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

/// The release every held button and key: the daemon's own op, not one per key.
constexpr std::string_view kRelease = R"({"op":"release"})";

} // namespace

std::filesystem::path input_socket_for(const std::filesystem::path &screen_pipewire_socket) {
  if (screen_pipewire_socket.empty()) {
    return {};
  }
  return screen_pipewire_socket.parent_path() / "input.sock";
}

struct InputClient::Impl {
  int fd = -1;
  /// Set while a send fails, so a screen whose daemon is missing logs one line
  /// instead of one per mouse move (a client sends dozens a second).
  bool unreachable = false;
  std::string unreachable_path;
  /// The last configuration mistake logged, so it is one line and not one per event.
  std::string reported;

  void log_once(const std::string &message) {
    if (reported == message) {
      return;
    }
    reported = message;
    logs::log(logs::warning, "[control] {}", message);
  }

  void send_to(const sockaddr_un &address, const std::string &path, std::string_view datagram) {
    if (fd < 0) {
      return; // start() failed: the caller already logged why
    }
    if (datagram.size() > kMaxInputDatagram) {
      return; // the daemon would ignore it; it is never one of ours
    }
    const auto sent = ::sendto(fd, datagram.data(), datagram.size(), 0,
                               reinterpret_cast<const sockaddr *>(&address), sizeof(address));
    if (sent < 0) {
      if (!unreachable || unreachable_path != path) {
        unreachable = true;
        unreachable_path = path;
        logs::log(logs::warning,
                  "[control] no input daemon on {} ({}), dropping mouse, keyboard and touch until it is there",
                  path, std::strerror(errno));
      }
      return;
    }
    if (unreachable) {
      unreachable = false;
      unreachable_path.clear();
      logs::log(logs::info, "[control] the input daemon on {} answers again", path);
    }
  }
};

InputClient::InputClient() : impl_(std::make_unique<Impl>()) {}

InputClient::~InputClient() {
  stop();
}

void InputClient::start() {
  impl_->fd = ::socket(AF_UNIX, SOCK_DGRAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
  if (impl_->fd < 0) {
    throw std::runtime_error(std::format("cannot create a unix datagram socket: {}", std::strerror(errno)));
  }
}

void InputClient::stop() {
  if (impl_->fd >= 0) {
    ::close(impl_->fd);
    impl_->fd = -1;
  }
}

bool InputClient::started() const {
  return impl_->fd >= 0;
}

void InputClient::send(const std::filesystem::path &input_socket, std::string_view datagram) {
  if (input_socket.empty()) {
    return;
  }
  const auto path = input_socket.string();
  if (path.size() >= sizeof(sockaddr_un::sun_path)) {
    // A configured path that long is a bug, not a device's; never throw from the
    // channel's thread over it.
    impl_->log_once("input socket path too long: " + path);
    return;
  }
  impl_->send_to(address_for(input_socket), path, datagram);
}

void InputClient::release(const std::filesystem::path &input_socket) {
  send(input_socket, kRelease);
}

} // namespace couchdogs
