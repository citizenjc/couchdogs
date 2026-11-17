// Couchdogs' side of the input daemon (ADR 0028). See input_client.hpp for what
// it is and why every event is one datagram.

#include <input_client.hpp>

#include <cerrno>
#include <chrono>
#include <cstring>
#include <format>
#include <stdexcept>
#include <string>
#include <thread>

#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

#include <boost/json.hpp>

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

/// A state-changing send's retries: 20 sends a millisecond apart is 20 ms at most
/// on the control channel's thread, and it outlasts a frame of the daemon's work.
constexpr int kSendAttempts = 20;

/// How often a full queue is worth a log line: it is one per event otherwise.
constexpr auto kQueueFullLogInterval = std::chrono::seconds(5);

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
  /// When the full-queue line was last sent, so a burst is one line.
  std::chrono::steady_clock::time_point queue_full_at{};

  void log_once(const std::string &message) {
    if (reported == message) {
      return;
    }
    reported = message;
    logs::log(logs::warning, "[control] {}", message);
  }

  /// The daemon is not there (ENOENT: nothing bound the socket, ECONNREFUSED: no
  /// reader): once per streak, because a mouse move would log twice a frame. A
  /// full queue is not this case: see note_queue_full().
  void note_unreachable(const std::string &path, int error) {
    if (unreachable && unreachable_path == path) {
      return;
    }
    unreachable = true;
    unreachable_path = path;
    if (error == ENOENT || error == ECONNREFUSED) {
      logs::log(logs::warning,
                "[control] no input daemon on {} ({}), dropping mouse, keyboard and touch until it is there",
                path, std::strerror(error));
      return;
    }
    logs::log(logs::warning, "[control] cannot send input to {} ({})", path, std::strerror(error));
  }

  /// EAGAIN is not a missing daemon, it is one that has not read the last ten
  /// datagrams yet: a separate line, rate limited.
  void note_queue_full(const std::string &path) {
    const auto now = std::chrono::steady_clock::now();
    if (now - queue_full_at < kQueueFullLogInterval) {
      return;
    }
    queue_full_at = now;
    logs::log(logs::warning,
              "[control] the input daemon on {} is not reading fast enough (queue full), some events were dropped",
              path);
  }

  void send_to(const sockaddr_un &address, const std::string &path, std::string_view datagram,
               InputDelivery delivery) {
    if (fd < 0) {
      return; // start() failed: the caller already logged why
    }
    if (datagram.size() > kMaxInputDatagram) {
      return; // the daemon would ignore it; it is never one of ours
    }
    for (int attempt = 0; attempt < kSendAttempts; ++attempt) {
      const auto sent = ::sendto(fd, datagram.data(), datagram.size(), 0,
                                 reinterpret_cast<const sockaddr *>(&address), sizeof(address));
      if (sent >= 0) {
        if (unreachable) {
          unreachable = false;
          unreachable_path.clear();
          logs::log(logs::info, "[control] the input daemon on {} answers again", path);
        }
        return;
      }
      const auto error = errno;
      if (error == EAGAIN || error == ENOBUFS) {
        note_queue_full(path);
        if (delivery != InputDelivery::kRetryWhenFull || attempt + 1 == kSendAttempts) {
          return;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
        continue;
      }
      note_unreachable(path, error);
      return;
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

void InputClient::send(const std::filesystem::path &input_socket, std::string_view datagram,
                       InputDelivery delivery) {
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
  impl_->send_to(address_for(input_socket), path, datagram, delivery);
}

void InputClient::release(const std::filesystem::path &input_socket, std::string_view device) {
  // The device id is a client's own text, so it goes through boost's escaping and
  // is never logged.
  boost::json::object datagram;
  datagram["op"] = std::string("release");
  datagram["dev"] = boost::json::string(device);
  send(input_socket, boost::json::serialize(datagram), InputDelivery::kRetryWhenFull);
}

} // namespace couchdogs
