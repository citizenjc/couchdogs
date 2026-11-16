// Couchdogs' video encoder in a child process (ADR 0016). See encode_process.hpp
// for why.
//
// The wire between the two is a stream socket pair with fixed little headers;
// both ends are the same binary, so the structs travel as they are.

#include <encode_process.hpp>

#include <algorithm>
#include <cerrno>
#include <csignal>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <format>
#include <optional>
#include <system_error>
#include <thread>
#include <tuple>
#include <type_traits>
#include <utility>

#include <fcntl.h>
#include <poll.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <unistd.h>

#include <helpers/logger.hpp>

extern char **environ;

namespace couchdogs {
namespace {

using Clock = std::chrono::steady_clock;

constexpr std::uint32_t kMagic = 0x31454443; // 'CDE1'
/// Larger than any frame a screen sends (8K BGRx is 128 MB): a header asking
/// for more is a broken parent, not a frame.
constexpr std::uint64_t kMaxPayload = 256ull << 20;

struct Hello {
  std::uint32_t magic = kMagic;
  std::uint32_t node_length = 0;
  /// The GpuBackend (ADR 0023), a field of its own so the node string stays a node.
  std::uint32_t backend = static_cast<std::uint32_t>(GpuBackend::Vaapi);
  StreamConfig config;
};
static_assert(std::is_trivially_copyable_v<Hello>);

struct FrameHeader {
  std::int32_t width = 0;
  std::int32_t height = 0;
  std::int32_t stride = 0;
  std::uint32_t drm_format = 0;
  std::uint64_t bytes = 0;
  std::int64_t at_ns = 0;
  std::uint8_t force_idr = 0;
};
static_assert(std::is_trivially_copyable_v<FrameHeader>);

struct Reply {
  /// 0: the payload is the answer; 1: the payload is an error message.
  std::uint32_t status = 0;
  std::uint64_t length = 0;
};
static_assert(std::is_trivially_copyable_v<Reply>);

/// Writes everything or throws EncoderLost. `deadline` empty means block (the
/// helper's side, which has nothing else to do).
void write_all(int fd, const void *data, std::size_t length, std::optional<Clock::time_point> deadline) {
  const auto *bytes = static_cast<const std::uint8_t *>(data);
  while (length > 0) {
    const auto sent = ::send(fd, bytes, length, MSG_NOSIGNAL);
    if (sent > 0) {
      bytes += sent;
      length -= static_cast<std::size_t>(sent);
      continue;
    }
    if (sent < 0 && errno == EINTR) {
      continue;
    }
    if (sent < 0 && (errno == EAGAIN || errno == EWOULDBLOCK) && deadline) {
      const auto left = std::chrono::duration_cast<std::chrono::milliseconds>(*deadline - Clock::now());
      pollfd poll_fd{fd, POLLOUT, 0};
      if (left.count() <= 0 || ::poll(&poll_fd, 1, static_cast<int>(left.count())) == 0) {
        throw EncoderLost("the encoder helper stopped reading (timeout)");
      }
      continue;
    }
    throw EncoderLost(std::format("the encoder helper is gone ({})", std::strerror(errno)));
  }
}

/// Reads exactly `length` bytes or throws EncoderLost. False only for a clean
/// end of stream before the first byte, which is how the helper learns that the
/// parent is done.
bool read_all(int fd, void *data, std::size_t length, std::optional<Clock::time_point> deadline) {
  auto *bytes = static_cast<std::uint8_t *>(data);
  std::size_t got = 0;
  while (got < length) {
    const auto received = ::recv(fd, bytes + got, length - got, 0);
    if (received > 0) {
      got += static_cast<std::size_t>(received);
      continue;
    }
    if (received == 0) {
      if (got == 0) {
        return false;
      }
      throw EncoderLost("the encoder helper closed the socket mid-message");
    }
    if (errno == EINTR) {
      continue;
    }
    if ((errno == EAGAIN || errno == EWOULDBLOCK) && deadline) {
      const auto left = std::chrono::duration_cast<std::chrono::milliseconds>(*deadline - Clock::now());
      pollfd poll_fd{fd, POLLIN, 0};
      if (left.count() <= 0 || ::poll(&poll_fd, 1, static_cast<int>(left.count())) == 0) {
        throw EncoderLost("the encoder helper did not answer in time");
      }
      continue;
    }
    throw EncoderLost(std::format("the encoder helper is gone ({})", std::strerror(errno)));
  }
  return true;
}

/// One reply from the helper: the payload, or EncoderLost with its message.
std::vector<std::uint8_t> read_reply(int fd, std::optional<Clock::time_point> deadline) {
  Reply reply;
  if (!read_all(fd, &reply, sizeof(reply), deadline)) {
    throw EncoderLost("the encoder helper exited");
  }
  if (reply.length > kMaxPayload) {
    throw EncoderLost("the encoder helper sent a malformed reply");
  }
  std::vector<std::uint8_t> payload(reply.length);
  if (!payload.empty() && !read_all(fd, payload.data(), payload.size(), deadline)) {
    throw EncoderLost("the encoder helper exited");
  }
  if (reply.status != 0) {
    throw EncoderLost(std::format("the encoder helper failed: {}",
                                  std::string(payload.begin(), payload.end())));
  }
  return payload;
}

void send_reply(int fd, std::uint32_t status, const void *data, std::size_t length) {
  const Reply reply{status, length};
  write_all(fd, &reply, sizeof(reply), std::nullopt);
  if (length > 0) {
    write_all(fd, data, length, std::nullopt);
  }
}

void send_error(int fd, const std::string &message) {
  try {
    send_reply(fd, 1, message.data(), message.size());
  } catch (const EncoderLost &) {
    // The parent is gone too; nobody is left to tell.
  }
}

} // namespace

// --- The parent's side ----------------------------------------------------------

struct ProcessVideoEncoder::Impl {
  int fd = -1;
  pid_t pid = -1;
  EncodeTimeouts timeouts;
  bool lost = false;
  /// The geometry of the last frame sent: a new one makes the helper build its
  /// filter graph and open the encoder, which gets the open timeout.
  std::optional<std::tuple<int, int, std::uint32_t>> geometry;

  ~Impl() { finish(); }

  void spawn(const std::vector<std::string> &helper) {
    if (helper.empty()) {
      throw std::invalid_argument("the encoder helper needs a command");
    }
    int pair[2];
    if (::socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, pair) != 0) {
      throw EncoderLost(std::format("cannot create the encoder socket pair: {}", std::strerror(errno)));
    }
    // The child's end must not already sit on kEncodeHelperFd: dup2 onto itself
    // would keep its close-on-exec flag and the helper would find nothing there.
    int child_end = ::fcntl(pair[1], F_DUPFD_CLOEXEC, 10);
    ::close(pair[1]);
    if (child_end < 0) {
      ::close(pair[0]);
      throw EncoderLost(std::format("cannot move the encoder socket: {}", std::strerror(errno)));
    }

    // Everything the child touches is built before fork(): between fork and exec
    // a multithreaded parent's child may only make async-signal-safe calls.
    std::vector<char *> argv;
    argv.reserve(helper.size() + 1);
    for (const auto &argument : helper) {
      argv.push_back(const_cast<char *>(argument.c_str()));
    }
    argv.push_back(nullptr);

    const pid_t parent = ::getpid();
    const pid_t child = ::fork();
    if (child < 0) {
      const auto error = errno;
      ::close(pair[0]);
      ::close(child_end);
      throw EncoderLost(std::format("cannot start the encoder helper: {}", std::strerror(error)));
    }
    if (child == 0) {
      // The server blocks SIGTERM and SIGINT in every thread for its sigwait;
      // the helper must not inherit that.
      sigset_t none;
      sigemptyset(&none);
      sigprocmask(SIG_SETMASK, &none, nullptr);
      // Set before exec (it survives it) and checked against a server that died
      // after fork: a helper outliving the server would hold the GPU for nothing.
      ::prctl(PR_SET_PDEATHSIG, SIGKILL);
      if (::getppid() != parent) {
        _exit(127);
      }
      if (::dup2(child_end, kEncodeHelperFd) < 0) {
        _exit(127);
      }
      // Only the socket goes along: a helper holding the server's listening
      // sockets would keep their ports after the server is gone.
#ifdef SYS_close_range
      if (::syscall(SYS_close_range, kEncodeHelperFd + 1, ~0U, 0) != 0)
#endif
      {
        for (int other = kEncodeHelperFd + 1; other < 65536; ++other) {
          ::close(other);
        }
      }
      ::execve(argv[0], argv.data(), environ);
      _exit(127);
    }
    ::close(child_end);
    fd = pair[0];
    pid = child;
    ::fcntl(fd, F_SETFL, ::fcntl(fd, F_GETFL) | O_NONBLOCK);
  }

  /// Kills and reaps the helper. A helper that is merely asked to go (its socket
  /// closes) gets a short grace to exit on its own first.
  void finish(bool kill_now = false) noexcept {
    if (fd >= 0) {
      ::close(fd);
      fd = -1;
    }
    if (pid <= 0) {
      return;
    }
    if (!kill_now) {
      const auto deadline = Clock::now() + std::chrono::milliseconds(1000);
      while (Clock::now() < deadline) {
        if (::waitpid(pid, nullptr, WNOHANG) == pid) {
          pid = -1;
          return;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(5));
      }
    }
    ::kill(pid, SIGKILL);
    // Bounded: a helper stuck in the kernel on a hung GPU dies only when the
    // driver lets it, and the stream's thread must not wait for that. A helper
    // still there after a second is reaped by a thread of its own.
    const auto deadline = Clock::now() + std::chrono::milliseconds(1000);
    while (Clock::now() < deadline) {
      const auto reaped = ::waitpid(pid, nullptr, WNOHANG);
      if (reaped == pid || (reaped < 0 && errno != EINTR)) {
        pid = -1;
        return;
      }
      std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    logs::log(logs::warning, "encoder helper {} did not exit a second after SIGKILL, reaping it later", pid);
    try {
      std::thread([child = pid] {
        while (::waitpid(child, nullptr, 0) < 0 && errno == EINTR) {
        }
      }).detach();
    } catch (const std::system_error &) {
      // No thread to spare: the zombie stays until the server exits.
    }
    pid = -1;
  }

  /// Marks this encoder spent, kills its helper and says what happened in the
  /// exception the caller gets.
  [[noreturn]] void lose(const EncoderLost &error) {
    lost = true;
    finish(true);
    throw error;
  }
};

ProcessVideoEncoder::ProcessVideoEncoder(const StreamConfig &config,
                                         const std::string &render_node,
                                         GpuBackend backend,
                                         std::vector<std::string> helper,
                                         EncodeTimeouts timeouts)
    : impl_(std::make_unique<Impl>()) {
  impl_->timeouts = timeouts;
  impl_->spawn(helper);
  try {
    Hello hello;
    hello.node_length = static_cast<std::uint32_t>(render_node.size());
    hello.backend = static_cast<std::uint32_t>(backend);
    hello.config = config;
    const auto deadline = Clock::now() + timeouts.open;
    write_all(impl_->fd, &hello, sizeof(hello), deadline);
    write_all(impl_->fd, render_node.data(), render_node.size(), deadline);
    (void)read_reply(impl_->fd, deadline);
  } catch (const EncoderLost &error) {
    impl_->lose(error);
  }
}

ProcessVideoEncoder::~ProcessVideoEncoder() = default;

std::vector<uint8_t> ProcessVideoEncoder::encode(const Frame &frame, bool force_idr) {
  if (impl_->lost) {
    throw EncoderLost("this encoder's helper is already gone");
  }
  const auto bytes = frame.data ? frame.data->size() : 0;
  FrameHeader header;
  header.width = frame.width;
  header.height = frame.height;
  header.stride = frame.stride;
  header.drm_format = frame.drm_format;
  header.bytes = bytes;
  header.at_ns = std::chrono::duration_cast<std::chrono::nanoseconds>(frame.at.time_since_epoch()).count();
  header.force_idr = force_idr ? 1 : 0;
  const auto geometry = std::make_tuple(frame.width, frame.height, frame.drm_format);
  const auto wait = impl_->geometry == geometry ? impl_->timeouts.frame : impl_->timeouts.open;
  impl_->geometry = geometry;
  try {
    const auto deadline = Clock::now() + wait;
    write_all(impl_->fd, &header, sizeof(header), deadline);
    if (bytes > 0) {
      write_all(impl_->fd, frame.data->data(), bytes, deadline);
    }
    return read_reply(impl_->fd, deadline);
  } catch (const EncoderLost &error) {
    impl_->lose(error);
  }
}

int ProcessVideoEncoder::pid() const noexcept { return impl_->pid; }

std::vector<std::string> ProcessVideoEncoder::default_helper() {
  return {"/proc/self/exe", "encode-helper"};
}

// --- The helper's side ------------------------------------------------------------

int run_encode_helper(
    int fd, const std::function<std::unique_ptr<VideoCodec>(const StreamConfig &, const std::string &, GpuBackend)> &make) {
  // A helper outliving a killed server would hold the GPU for nothing.
  ::prctl(PR_SET_PDEATHSIG, SIGKILL);
  try {
    Hello hello;
    if (!read_all(fd, &hello, sizeof(hello), std::nullopt)) {
      return 0;
    }
    if (hello.magic != kMagic || hello.node_length > 4096 ||
        hello.backend > static_cast<std::uint32_t>(GpuBackend::Nvenc)) {
      send_error(fd, "malformed hello");
      return 2;
    }
    std::string render_node(hello.node_length, '\0');
    if (!render_node.empty() && !read_all(fd, render_node.data(), render_node.size(), std::nullopt)) {
      return 2;
    }

    std::unique_ptr<VideoCodec> encoder;
    try {
      encoder = make(hello.config, render_node, static_cast<GpuBackend>(hello.backend));
    } catch (const std::exception &error) {
      send_error(fd, error.what());
      return 1;
    }
    send_reply(fd, 0, nullptr, 0);

    auto pixels = std::make_shared<std::vector<std::uint8_t>>();
    while (true) {
      FrameHeader header;
      if (!read_all(fd, &header, sizeof(header), std::nullopt)) {
        return 0; // the parent is done with this encoder
      }
      if (header.bytes > kMaxPayload) {
        send_error(fd, "malformed frame header");
        return 2;
      }
      if (pixels.use_count() > 1) {
        // The encoder kept the last frame's pixels; never write under it.
        pixels = std::make_shared<std::vector<std::uint8_t>>();
      }
      pixels->resize(header.bytes);
      if (header.bytes > 0 && !read_all(fd, pixels->data(), pixels->size(), std::nullopt)) {
        return 2;
      }
      Frame frame;
      frame.width = header.width;
      frame.height = header.height;
      frame.stride = header.stride;
      frame.drm_format = header.drm_format;
      frame.data = pixels;
      frame.at = Clock::time_point(std::chrono::nanoseconds(header.at_ns));

      std::vector<std::uint8_t> unit;
      try {
        unit = encoder->encode(frame, header.force_idr != 0);
      } catch (const std::exception &error) {
        send_error(fd, error.what());
        return 1;
      }
      send_reply(fd, 0, unit.data(), unit.size());
    }
  } catch (const EncoderLost &) {
    return 0; // the parent went away mid-message
  }
}

} // namespace couchdogs
