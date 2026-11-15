// Couchdogs' pair socket (M6b Task 1): the only way the TV shell can see a
// waiting device and enter its PIN, because the shell is on the compose bridge
// and the server takes a PIN only from its own loopback.
//
// Ours, not copied: Wolf kept the PIN on a web page served by the server itself,
// so it had no socket to offer and no second machine to give it to.

#include <catch2/catch_test_macros.hpp>

#include <boost/asio.hpp>
#include <boost/asio/local/stream_protocol.hpp>
#include <boost/json.hpp>
#include <chrono>
#include <cstdlib>
#include <crypto/crypto.hpp>
#include <filesystem>
#include <http.hpp>
#include <memory>
#include <mutex>
#include <optional>
#include <pair_socket.hpp>
#include <state.hpp>
#include <string>
#include <thread>
#include <unistd.h>

using namespace std::chrono_literals;

namespace {

struct TempDir {
  std::filesystem::path path;

  TempDir() {
    static int counter = 0;
    path = std::filesystem::temp_directory_path() /
           ("couchdogs-pair-" + std::to_string(::getpid()) + "-" + std::to_string(++counter));
    std::filesystem::remove_all(path);
  }
  ~TempDir() { std::filesystem::remove_all(path); }

  TempDir(const TempDir &) = delete;
  TempDir &operator=(const TempDir &) = delete;
};

/// One line in, one line out: exactly what the shell's backend does.
std::string ask(const std::filesystem::path &socket_path, const std::string &line) {
  boost::asio::io_context io;
  boost::asio::local::stream_protocol::socket socket(io);
  socket.connect(boost::asio::local::stream_protocol::endpoint(socket_path.string()));
  boost::asio::write(socket, boost::asio::buffer(line));
  boost::asio::streambuf buffer;
  boost::system::error_code error;
  boost::asio::read_until(socket, buffer, '\n', error);
  std::istream in(&buffer);
  std::string answer;
  std::getline(in, answer);
  return answer;
}

/// A line with no newline, then the write side closed, as `printf ... | socat
/// - UNIX-CONNECT:...` does. The server has to answer from what it read.
std::string ask_and_close(const std::filesystem::path &socket_path, const std::string &line) {
  boost::asio::io_context io;
  boost::asio::local::stream_protocol::socket socket(io);
  socket.connect(boost::asio::local::stream_protocol::endpoint(socket_path.string()));
  boost::asio::write(socket, boost::asio::buffer(line));
  socket.shutdown(boost::asio::local::stream_protocol::socket::shutdown_send);
  boost::asio::streambuf buffer;
  boost::system::error_code error;
  boost::asio::read_until(socket, buffer, '\n', error);
  std::istream in(&buffer);
  std::string answer;
  std::getline(in, answer);
  return answer;
}

boost::json::object answer_of(const std::filesystem::path &socket_path, const std::string &line) {
  const auto text = ask(socket_path, line);
  INFO("answer: " << text);
  return boost::json::parse(text).as_object();
}

/// Two devices waiting for a PIN, and the socket the TV shell reads them on.
struct PairFixture {
  TempDir dir;
  couchdogs::State state;
  std::mutex clients_mutex;
  // No reverse DNS in the tests: the name is the fallback, and nothing waits on
  // a resolver.
  couchdogs::Pairing pairing{state,
                             dir.path,
                             clients_mutex,
                             std::chrono::minutes(2),
                             [](const std::string &) -> std::optional<std::string> { return std::nullopt; }};
  std::unique_ptr<couchdogs::PairSocket> socket;
  std::optional<couchdogs::Pairing::Result> answer_a;
  std::optional<couchdogs::Pairing::Result> answer_b;

  std::filesystem::path socket_path() const { return dir.path / "pair.sock"; }

  void begin_pairings() {
    pairing.begin({.cache_key = "1111@10.0.0.2",
                   .name = "1111",
                   .client_ip = "10.0.0.2",
                   // Not a certificate this case checks: the pairing only has to
                   // reach the right connection (test_http.cpp covers the crypto).
                   .client_cert = "00",
                   .salt = "a0c288cfb0ea624ec3e5cc54d6ab7e38"},
                  [this](couchdogs::Pairing::Result result) { answer_a = std::move(result); });
    pairing.begin({.cache_key = "2222@10.0.0.3",
                   .name = "2222",
                   .client_ip = "10.0.0.3",
                   .client_cert = "00",
                   .salt = "a0c288cfb0ea624ec3e5cc54d6ab7e38"},
                  [this](couchdogs::Pairing::Result result) { answer_b = std::move(result); });
    REQUIRE(pairing.waiting() == 2);
  }

  void start() {
    begin_pairings();
    socket = std::make_unique<couchdogs::PairSocket>(pairing, dir.path);
  }
};

std::string id_at(const couchdogs::Pairing &pairing, const std::string &address) {
  for (const auto &waiting : pairing.list()) {
    if (waiting.address == address) {
      return waiting.id;
    }
  }
  return {};
}

} // namespace

TEST_CASE("list over the socket shows every waiting device", "[pair-socket]") {
  PairFixture fixture;
  fixture.start();

  auto answer = answer_of(fixture.socket_path(), R"({"op":"list"})" "\n");

  REQUIRE(answer.contains("pending"));
  const auto &pending = answer.at("pending").as_array();
  REQUIRE(pending.size() == 2);

  const auto first = pending.at(0).as_object();
  const auto second = pending.at(1).as_object();
  // The oldest first: the shell shows the first one on the TV.
  REQUIRE(first.at("address").as_string() == "10.0.0.2");
  REQUIRE(second.at("address").as_string() == "10.0.0.3");
  REQUIRE(first.at("name").as_string() == "Device at 10.0.0.2");
  REQUIRE(first.at("waiting_s").as_int64() >= 0);
  REQUIRE(first.at("waiting_s").as_int64() < 5);
  // The ids are the shell's handle on each device: 8 lowercase hex characters,
  // random per request, never the uniqueid and never the address.
  for (const auto &entry : pending) {
    const auto id = std::string(entry.as_object().at("id").as_string());
    INFO("id: " << id);
    REQUIRE(id.size() == 8);
    REQUIRE(id.find_first_not_of("0123456789abcdef") == std::string::npos);
    REQUIRE(id != "1111");
    REQUIRE(id != "2222");
  }
  REQUIRE(first.at("id").as_string() != second.at("id").as_string());

  // 0666: the shell's uid has to be able to connect whatever the umask, and the
  // volume (not the file mode) is what keeps everything else out.
  const auto permissions = std::filesystem::status(fixture.socket_path()).permissions();
  REQUIRE((permissions & std::filesystem::perms::others_read) != std::filesystem::perms::none);
  REQUIRE((permissions & std::filesystem::perms::others_write) != std::filesystem::perms::none);
}

TEST_CASE("pin over the socket reaches the device it names", "[pair-socket]") {
  PairFixture fixture;
  fixture.start();

  // The PIN typed on the TV for the second device goes to the second device, even
  // though the first one asked first.
  const auto id_b = id_at(fixture.pairing, "10.0.0.3");
  REQUIRE_FALSE(id_b.empty());
  auto answer = answer_of(fixture.socket_path(), R"({"op":"pin","id":")" + id_b + R"(","pin":"7284"})" "\n");
  REQUIRE(answer.at("ok").as_bool());
  REQUIRE(fixture.answer_b.has_value());
  REQUIRE_FALSE(fixture.answer_a.has_value());

  // It leaves the list; the other device is still there under its own id.
  auto listed = answer_of(fixture.socket_path(), R"({"op":"list"})" "\n").at("pending").as_array();
  REQUIRE(listed.size() == 1);
  REQUIRE(listed.at(0).as_object().at("id").as_string() == id_at(fixture.pairing, "10.0.0.2"));
}

TEST_CASE("the socket answers errors as fixed text", "[pair-socket]") {
  PairFixture fixture;
  fixture.start();
  const auto path = fixture.socket_path();

  // An id nobody has: the device gave up, or the TV had a stale card.
  auto answer = answer_of(path, R"({"op":"pin","id":"deadbeef","pin":"7284"})" "\n");
  REQUIRE(answer.at("error").as_string() == "no longer waiting");

  // A PIN that is not Moonlight's four digits, which the shell also checks.
  auto short_pin = answer_of(path,
                             R"({"op":"pin","id":")" + id_at(fixture.pairing, "10.0.0.2") + R"(","pin":"72"})" "\n");
  REQUIRE(short_pin.at("error").as_string() == "the PIN must be 4 digits");
  REQUIRE(fixture.pairing.waiting() == 2);

  // Anything that is not one of the two ops, including a line that is not JSON.
  REQUIRE(answer_of(path, R"({"op":"pin-everything"})" "\n").at("error").as_string() == "unknown op");
  REQUIRE(answer_of(path, "not json\n").at("error").as_string() == "unknown op");

  // A line over 4096 bytes is refused, and the server keeps serving after it.
  REQUIRE(answer_of(path, std::string(5000, 'a') + "\n").at("error").as_string() == "line too long");
  REQUIRE(answer_of(path, R"({"op":"list"})" "\n").at("pending").as_array().size() == 2);
}

TEST_CASE("a line without a newline is answered when the peer closes", "[pair-socket]") {
  PairFixture fixture;
  fixture.start();

  // read_until stops at eof with the buffer's bytes and a position of 0: the
  // answer still comes from the line the peer sent, not from an empty one.
  const auto answer = boost::json::parse(ask_and_close(fixture.socket_path(), R"({"op":"list"})")).as_object();

  REQUIRE(answer.at("pending").as_array().size() == 2);
}

TEST_CASE("a second pair socket on the same path takes over a stale one", "[pair-socket]") {
  // The server is restarted while the shell polls: the socket file from the last
  // run must not make the new server's bind fail.
  PairFixture fixture;
  fixture.begin_pairings();
  {
    couchdogs::PairSocket first(fixture.pairing, fixture.dir.path);
    REQUIRE(answer_of(fixture.socket_path(), R"({"op":"list"})" "\n").contains("pending"));
  }

  couchdogs::PairSocket second(fixture.pairing, fixture.dir.path);

  REQUIRE(answer_of(fixture.socket_path(), R"({"op":"list"})" "\n").at("pending").as_array().size() == 2);
}

TEST_CASE("the pair socket is where PAIR_SOCKET_DIR says", "[pair-socket]") {
  // The compose volume is mounted at this path in the server and the shell; the
  // env var is what lets a test or a host put it elsewhere.
  TempDir dir;
  const auto previous = std::getenv("PAIR_SOCKET_DIR");
  const std::string saved = previous != nullptr ? previous : "";
  REQUIRE(::setenv("PAIR_SOCKET_DIR", dir.path.c_str(), 1) == 0);

  const auto resolved = couchdogs::pair_socket_dir();

  if (previous != nullptr) {
    ::setenv("PAIR_SOCKET_DIR", saved.c_str(), 1);
  } else {
    ::unsetenv("PAIR_SOCKET_DIR");
  }
  REQUIRE(resolved == dir.path);
  // The default is the volume the two containers share.
  REQUIRE(couchdogs::pair_socket_dir() == "/run/couchdogs-pair");
}
