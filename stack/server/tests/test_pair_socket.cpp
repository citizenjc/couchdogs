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
#include <vector>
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

  /// A device that already paired (ADR 0029): a generated certificate, so every
  /// one has its own id, saved the way a pairing saves it. Returns the id.
  std::string paired_device(const std::string &name) {
    auto pem = x509::get_cert_pem(x509::generate_x509(x509::generate_key()));
    {
      std::lock_guard lock(clients_mutex);
      state.clients.push_back({.name = name, .pem = pem});
      couchdogs::save_clients(dir.path, state.clients);
    }
    return couchdogs::device_id(pem);
  }

  /// The clients.json on disk, as a restart would read it.
  std::vector<couchdogs::ClientCert> stored_clients() {
    std::lock_guard lock(clients_mutex);
    return couchdogs::load_state(dir.path).clients;
  }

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

// --- devices (ADR 0029) ------------------------------------------------------

TEST_CASE("devices over the socket lists the paired devices by name", "[pair-socket]") {
  PairFixture fixture;
  fixture.start();
  const auto phone = fixture.paired_device("Phone");
  const auto handheld = fixture.paired_device("Handheld");
  REQUIRE_FALSE(phone.empty());
  REQUIRE_FALSE(handheld.empty());

  auto answer = answer_of(fixture.socket_path(), R"({"op":"devices"})" "\n");
  REQUIRE(answer.contains("devices"));
  const auto &devices = answer.at("devices").as_array();
  REQUIRE(devices.size() == 2);
  // By name, so the TV's Settings list does not reorder itself: Handheld, Phone.
  REQUIRE(devices.at(0).as_object().at("name").as_string() == "Handheld");
  REQUIRE(devices.at(0).as_object().at("id").as_string() == handheld);
  REQUIRE(devices.at(1).as_object().at("name").as_string() == "Phone");
  REQUIRE(devices.at(1).as_object().at("id").as_string() == phone);
  // Never the certificate: the id is all the shell needs to rename or forget one.
  REQUIRE_FALSE(devices.at(0).as_object().contains("cert"));

  // A server with no pairing yet lists nobody rather than answering an error.
  PairFixture empty;
  empty.start();
  REQUIRE(answer_of(empty.socket_path(), R"({"op":"devices"})" "\n").at("devices").as_array().empty());
}

TEST_CASE("rename over the socket changes the stored name and numbers a clash", "[pair-socket]") {
  PairFixture fixture;
  fixture.start();
  const auto handheld = fixture.paired_device("Handheld");
  const auto phone = fixture.paired_device("Phone");

  auto answer = answer_of(fixture.socket_path(),
                          R"({"op":"rename","id":")" + phone + R"(","name":"Handheld"})" "\n");
  REQUIRE(answer.at("ok").as_bool());
  // The name is taken, so it gets a number instead of two "Handheld"s, and it is
  // written where a restart finds it.
  auto stored = fixture.stored_clients();
  REQUIRE(stored.size() == 2);
  REQUIRE(stored[0].name == "Handheld");
  REQUIRE(stored[1].name == "Handheld 2");

  // The pending pairing list is untouched: renaming a device is not pairing.
  REQUIRE(fixture.pairing.waiting() == 2);

  // A name that is only spaces leaves nothing to store. Any text is taken, cut
  // to 32 bytes; only nothing left is refused.
  auto blank = answer_of(fixture.socket_path(),
                         R"({"op":"rename","id":")" + handheld + R"(","name":"   "})" "\n");
  REQUIRE(blank.at("error").as_string() == "give the device a name");
  REQUIRE(fixture.stored_clients()[0].name == "Handheld");

  // An id nobody is paired under: the TV's list went stale.
  auto stale = answer_of(fixture.socket_path(), R"({"op":"rename","id":"d000000000000","name":"Phone"})" "\n");
  REQUIRE(stale.at("error").as_string() == "no such device");
}

TEST_CASE("forget over the socket removes the pairing from clients.json", "[pair-socket]") {
  PairFixture fixture;
  fixture.start();
  const auto handheld = fixture.paired_device("Handheld");
  const auto phone = fixture.paired_device("Phone");

  REQUIRE(answer_of(fixture.socket_path(), R"({"op":"forget","id":")" + phone + R"("})" "\n").at("ok").as_bool());

  auto stored = fixture.stored_clients();
  REQUIRE(stored.size() == 1);
  REQUIRE(stored[0].name == "Handheld");
  REQUIRE(fixture.state.clients.size() == 1); // in memory too, so no launch is authorised
  // The server keeps serving: a device that is not there answers like a stale id.
  REQUIRE(answer_of(fixture.socket_path(), R"({"op":"forget","id":")" + phone + R"("})" "\n")
              .at("error").as_string() == "no such device");
  REQUIRE(answer_of(fixture.socket_path(), R"({"op":"devices"})" "\n").at("devices").as_array().size() == 1);
  REQUIRE_FALSE(handheld.empty());
}

TEST_CASE("the PIN can carry the name the card picked", "[pair-socket]") {
  PairFixture fixture;
  fixture.start();
  const auto id = id_at(fixture.pairing, "10.0.0.2");
  REQUIRE_FALSE(id.empty());

  auto answer = answer_of(fixture.socket_path(),
                          R"({"op":"pin","id":")" + id + R"(","pin":"7284","name":"Phone"})" "\n");
  // Accepted: the pick is stored when phase 4 pairs the device (test_http.cpp
  // checks what lands in clients.json), and a junk pick never fails the PIN.
  REQUIRE(answer.at("ok").as_bool());
  REQUIRE(fixture.answer_a.has_value());
}

TEST_CASE("a junk name on the PIN still sends it", "[pair-socket]") {
  PairFixture fixture;
  fixture.start();
  const auto id = id_at(fixture.pairing, "10.0.0.3");
  REQUIRE_FALSE(id.empty());

  // Nothing usable left of the pick: the device keeps its DNS (fallback) name,
  // which is the server's decision, not a refusal the person cannot act on.
  auto answer = answer_of(fixture.socket_path(),
                          R"({"op":"pin","id":")" + id + R"(","pin":"7284","name":"   "})" "\n");
  REQUIRE(answer.at("ok").as_bool());
  REQUIRE(fixture.answer_b.has_value());
}
