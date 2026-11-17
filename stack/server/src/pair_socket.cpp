// Couchdogs' pair socket (M6b Task 1). See pair_socket.hpp for the protocol and
// why it is a socket in a shared volume rather than an HTTP call.
//
// Ours, not copied: Wolf had no such link, its PIN came from a page the server
// served on the machine it ran on.

#include <pair_socket.hpp>

#include <algorithm>
#include <array>
#include <atomic>
#include <boost/asio.hpp>
#include <boost/asio/local/stream_protocol.hpp>
#include <boost/json.hpp>
#include <cerrno>
#include <chrono>
#include <cstdlib>
#include <cstring>
#include <format>
#include <helpers/logger.hpp>
#include <stdexcept>
#include <string_view>
#include <sys/stat.h>
#include <thread>

namespace couchdogs {
namespace {

using boost::asio::local::stream_protocol;

/// The longest line the shell's backend can send: a PIN request is under 80
/// bytes, and one JSON object per line is the whole protocol.
constexpr std::size_t kMaxLine = 4096;

/// How long a connection may take to send its one line. A client that connects
/// and writes nothing is closed instead of holding the socket.
constexpr std::chrono::seconds kReadTimeout{2};

// The error texts the shell puts on the TV: sentences, not codes.
constexpr std::string_view kUnknownOp = "unknown op";
constexpr std::string_view kLineTooLong = "line too long";
constexpr std::string_view kNoLongerWaiting = "no longer waiting";
constexpr std::string_view kBadPin = "the PIN must be 4 digits";
constexpr std::string_view kNoSuchDevice = "no such device";
// A name is any text, cleaned and cut to 32 bytes by the server; only nothing
// left of it is refused.
constexpr std::string_view kBadName = "give the device a name";
constexpr std::string_view kCouldNotSave = "could not save it";

std::string error_answer(std::string_view text) {
  boost::json::object answer;
  answer["error"] = std::string(text);
  return boost::json::serialize(answer);
}

std::string ok_answer() {
  boost::json::object answer;
  answer["ok"] = true;
  return boost::json::serialize(answer);
}

std::string string_field(const boost::json::object &object, std::string_view key) {
  const auto *value = object.if_contains(key);
  return value != nullptr && value->is_string() ? std::string(value->as_string().c_str()) : std::string{};
}

/// One answer for one line. Never logs the line: it carries the PIN.
std::string answer_for(Pairing &pairing, const std::string &line) {
  boost::json::value parsed;
  try {
    parsed = boost::json::parse(line);
  } catch (const boost::system::system_error &) {
    return error_answer(kUnknownOp);
  }
  if (!parsed.is_object()) {
    return error_answer(kUnknownOp);
  }
  const auto &request = parsed.as_object();
  const auto op = string_field(request, "op");

  if (op == "list") {
    boost::json::array pending;
    for (const auto &waiting : pairing.list()) {
      boost::json::object entry;
      entry["id"] = waiting.id;
      entry["name"] = waiting.name;
      entry["address"] = waiting.address;
      entry["waiting_s"] = waiting.waiting_s;
      pending.push_back(std::move(entry));
    }
    boost::json::object answer;
    answer["pending"] = std::move(pending);
    return boost::json::serialize(answer);
  }

  if (op == "devices") {
    // ADR 0029: the paired devices, as Settings > Devices lists them. Never
    // with a certificate: the id is enough to rename or forget one.
    boost::json::array devices;
    for (const auto &device : pairing.devices()) {
      boost::json::object entry;
      entry["id"] = device.id;
      entry["name"] = device.name;
      devices.push_back(std::move(entry));
    }
    boost::json::object answer;
    answer["devices"] = std::move(devices);
    return boost::json::serialize(answer);
  }

  if (op == "rename") {
    // A clients.json that cannot be written throws: the answer is still one line,
    // and the io thread must keep serving the TV.
    try {
      switch (pairing.rename(string_field(request, "id"), string_field(request, "name"))) {
      case RenameResult::ok:
        return ok_answer();
      case RenameResult::bad_name:
        return error_answer(kBadName);
      case RenameResult::no_such_device:
        break;
      }
    } catch (const std::exception &) {
      return error_answer(kCouldNotSave);
    }
    return error_answer(kNoSuchDevice);
  }

  if (op == "forget") {
    try {
      if (pairing.forget(string_field(request, "id"))) {
        return ok_answer();
      }
    } catch (const std::exception &) {
      return error_answer(kCouldNotSave);
    }
    return error_answer(kNoSuchDevice);
  }

  if (op == "pin") {
    switch (pairing.enter_pin(string_field(request, "id"), string_field(request, "pin"),
                              string_field(request, "name"))) {
    case PinResult::ok:
      return ok_answer();
    case PinResult::bad_pin:
      return error_answer(kBadPin);
    case PinResult::no_such_request:
      // The device gave up while the card was open, or the card is stale.
      return error_answer(kNoLongerWaiting);
    }
  }

  return error_answer(kUnknownOp);
}

} // namespace

struct PairSocket::Impl {
  Impl(Pairing &pairing, std::filesystem::path directory)
      : pairing(pairing), socket_path(std::move(directory) / "pair.sock"), acceptor(io) {}

  /// Creates the directory, clears a stale socket file and binds. Throws when the
  /// socket cannot be bound: the caller logs it and the server keeps serving.
  void bind();
  /// Queues the next accept, keeping one connection at a time (the shell's
  /// backend is the only client and asks for one line).
  void accept();
  void handle(std::shared_ptr<stream_protocol::socket> socket);

  Pairing &pairing;
  std::filesystem::path socket_path;
  boost::asio::io_context io;
  stream_protocol::acceptor acceptor;
  std::thread thread;
  std::atomic<bool> stopping{false};
};

void PairSocket::Impl::bind() {
  std::error_code error;
  // The shell may start first, and the volume may be fresh: the directory is ours
  // to create either way.
  std::filesystem::create_directories(socket_path.parent_path(), error);
  if (error) {
    throw std::runtime_error(
        std::format("cannot create {}: {}", socket_path.parent_path().string(), error.message()));
  }
  // A socket file left by a previous run (a crash, or a plain restart) would make
  // bind fail for ever.
  std::filesystem::remove(socket_path, error);

  boost::system::error_code failure;
  acceptor.open(stream_protocol(), failure);
  if (!failure) {
    acceptor.bind(stream_protocol::endpoint(socket_path.string()), failure);
  }
  if (!failure) {
    acceptor.listen(boost::asio::socket_base::max_listen_connections, failure);
  }
  if (failure) {
    boost::system::error_code ignored;
    acceptor.close(ignored);
    std::filesystem::remove(socket_path, error);
    throw std::runtime_error(std::format("cannot bind {}: {}", socket_path.string(), failure.message()));
  }

  // 0666 so the shell's uid can connect whatever the umask says. The volume is the
  // boundary: it is mounted in the server and the shell only, so the PIN path
  // never touches the network.
  if (::chmod(socket_path.c_str(), 0666) != 0) {
    const auto message = std::string(std::strerror(errno));
    boost::system::error_code ignored;
    acceptor.close(ignored);
    throw std::runtime_error(
        std::format("cannot make {} reachable for the shell: {}", socket_path.string(), message));
  }
}

void PairSocket::Impl::accept() {
  auto socket = std::make_shared<stream_protocol::socket>(io);
  acceptor.async_accept(*socket, [this, socket](const boost::system::error_code &error) {
    if (error) {
      return; // stopped (operation_aborted), or a connection that never arrived
    }
    // Keep accepting before the request runs: a refusal below must not cost the
    // next poll.
    accept();
    handle(std::move(socket));
  });
}

void PairSocket::Impl::handle(std::shared_ptr<stream_protocol::socket> socket) {
  auto buffer = std::make_shared<boost::asio::streambuf>(kMaxLine + 1);
  auto deadline = std::make_shared<boost::asio::steady_timer>(io);
  deadline->expires_after(kReadTimeout);
  deadline->async_wait([socket](const boost::system::error_code &error) {
    if (!error) {
      boost::system::error_code ignored;
      socket->close(ignored);
    }
  });

  boost::asio::async_read_until(
      *socket,
      *buffer,
      '\n',
      [this, socket, buffer, deadline](const boost::system::error_code &error, std::size_t size) {
        deadline->cancel();
        // read_until reports the position of the delimiter, but on eof it reports
        // 0 even when it did read bytes: a client that wrote its line and closed
        // without a newline (`printf ... | socat - UNIX-CONNECT:...`) is answered
        // from what the buffer holds instead of from an empty line.
        const auto available = error == boost::asio::error::eof ? buffer->size() : size;
        const auto too_long = error == boost::asio::error::not_found || available > kMaxLine;
        if (!too_long && error && error != boost::asio::error::eof) {
          return;
        }

        std::string answer;
        if (too_long) {
          answer = error_answer(kLineTooLong);
        } else if (available > 0) {
          const auto begin = boost::asio::buffers_begin(buffer->data());
          answer = answer_for(pairing, std::string(begin, begin + static_cast<std::ptrdiff_t>(available)));
        } else {
          answer = error_answer(kUnknownOp); // a connection that sent nothing
        }
        answer.push_back('\n');

        // Best effort: the shell gives up after its own 2 s, and a peer that went
        // away only costs this answer.
        boost::system::error_code ignored;
        boost::asio::write(*socket, boost::asio::buffer(answer), ignored);
        socket->shutdown(stream_protocol::socket::shutdown_both, ignored);
        socket->close(ignored);
      });
}

PairSocket::PairSocket(Pairing &pairing, std::filesystem::path directory)
    : impl_(std::make_unique<Impl>(pairing, std::move(directory))) {
  impl_->bind();
  impl_->accept();
  impl_->thread = std::thread([this] { impl_->io.run(); });
  logs::log(logs::info, "pair socket listening on {}", impl_->socket_path.string());
}

PairSocket::~PairSocket() { stop(); }

void PairSocket::stop() {
  if (!impl_ || impl_->stopping.exchange(true)) {
    return;
  }
  // Stop the io thread and join it before touching the acceptor: closing it from
  // here while the thread is in async_accept races that completion, and the close
  // could land between the handler's accept and its next async_accept. Once the
  // thread is gone, the acceptor belongs to this thread alone.
  impl_->io.stop();
  if (impl_->thread.joinable()) {
    impl_->thread.join();
  }
  boost::system::error_code ignored;
  impl_->acceptor.close(ignored);
}

std::filesystem::path PairSocket::path() const { return impl_->socket_path; }

std::filesystem::path pair_socket_dir() {
  const char *directory = std::getenv("PAIR_SOCKET_DIR");
  return directory != nullptr && *directory != '\0' ? std::filesystem::path(directory)
                                                    : std::filesystem::path("/run/couchdogs-pair");
}

} // namespace couchdogs
