// Couchdogs' own server state: cert, key, unique id, hostname and paired
// clients in a state directory. Task 2 of the M6a plan; nothing here is copied
// from Wolf (Wolf keeps all of it inside config.toml and its REST layer).

#include <catch2/catch_test_macros.hpp>

#include <cctype>
#include <crypto/crypto.hpp>
#include <filesystem>
#include <fstream>
#include <set>
#include <state.hpp>
#include <string>
#include <unistd.h>

namespace {

// A throwaway self-signed certificate generated once for these tests (no real
// device). Its DER sha256 starts with a1a6f46f80ce, the expected device id
// below was produced with `openssl x509 -outform DER | sha256sum` so it does not
// just repeat our own arithmetic.
constexpr char kClientPem[] =
    "-----BEGIN CERTIFICATE-----\n"
    "MIIDVTCCAj2gAwIBAgIUEJ0pPWhtlJhG6ee586a0LOJX4XAwDQYJKoZIhvcNAQEL\n"
    "BQAwOjELMAkGA1UEBhMCSVQxEjAQBgNVBAoMCUNvdWNoZG9nczEXMBUGA1UEAwwO\n"
    "Y291Y2hkb2dzLXRlc3QwHhcNMjYxMTE1MTEzMjMyWhcNMzYxMTEyMTEzMjMyWjA6\n"
    "MQswCQYDVQQGEwJJVDESMBAGA1UECgwJQ291Y2hkb2dzMRcwFQYDVQQDDA5jb3Vj\n"
    "aGRvZ3MtdGVzdDCCASIwDQYJKoZIhvcNAQEBBQADggEPADCCAQoCggEBAKMRRaM+\n"
    "wj4bMSv19TRnAXiT3edsjMHy4Z0bj0OWsKh5oPq69O8WRP9C8ebZAXcAUuLE5Wpj\n"
    "MQZnWHATcO5qcXpIe9glW9UKVA6acyQS+UkCeuXJtvg2RhfBmGMQmJLPu1EsC5cI\n"
    "iW6D95hBsXdVx2ZL7yRebLNvPf4xjEUnqe/WoxmsDJd4SzocO7NLDAe7Yu+QN8l5\n"
    "MQi7pJYY+XQ77JfKa7Kw0CyqkSw6vTc+TsN+D63WAERUHgVbyH54oKxrQN+Y7kBy\n"
    "rHcT61JAmn2MeS2uK9GoWuaAAZXZDOiUMWwOSMAQWIIMWUO1LLC3o8zJ3EcR+tb4\n"
    "Zg+jyxUBMsz5HdcCAwEAAaNTMFEwHQYDVR0OBBYEFDJilYrwKV8lYBHjbo9PbgHp\n"
    "CVoSMB8GA1UdIwQYMBaAFDJilYrwKV8lYBHjbo9PbgHpCVoSMA8GA1UdEwEB/wQF\n"
    "MAMBAf8wDQYJKoZIhvcNAQELBQADggEBAEgK8P+mdqbTgOv8GaqITrKiR3xBF9RW\n"
    "BJIspgVdcLEYs1NmpTHHGxZqyh30Ldx9syUAVXjBy7sfttmfjTXImdEOybL2MTHh\n"
    "Cm/2F0kvRES5LzvLrRbWGpbJX/ea3UlL6KYZSW0W683lE0w81Scgmo8Yo2peU1OP\n"
    "gvpTFODn3vEHd5QhjN6gYtAOER+a2n+G3Dp9pjnucXAZCadF2H6Kp3/Rs7ji1lfk\n"
    "E9H9rmozDjXapz/Kly/5816fU0TNvBkiOWqVuuQcQf9kj1hT8SlkFLIfxay89A1X\n"
    "EZDEKLMB3dDfpH7vZ+/kgKKMnnr/s9SlfOvUU8Kl8mPugcGTVbhCzYw=\n"
    "-----END CERTIFICATE-----\n";

constexpr char kExpectedDeviceId[] = "da1a6f46f80ce";

struct TempDir {
  std::filesystem::path path;

  TempDir() {
    static int counter = 0;
    path = std::filesystem::temp_directory_path() /
           ("couchdogs-state-" + std::to_string(::getpid()) + "-" + std::to_string(++counter));
    std::filesystem::remove_all(path);
  }
  ~TempDir() { std::filesystem::remove_all(path); }

  TempDir(const TempDir &) = delete;
  TempDir &operator=(const TempDir &) = delete;
};

std::string read_file(const std::filesystem::path &file) {
  std::ifstream in(file, std::ios::binary);
  return {std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>()};
}

std::set<std::string> entries(const std::filesystem::path &dir) {
  std::set<std::string> names;
  for (const auto &entry : std::filesystem::directory_iterator(dir)) {
    names.insert(entry.path().filename().string());
  }
  return names;
}

} // namespace

TEST_CASE("load_state generates a cert when empty", "[State]") {
  TempDir dir;

  auto state = couchdogs::load_state(dir.path);

  REQUIRE_FALSE(state.cert_pem.empty());
  REQUIRE_FALSE(state.key_pem.empty());
  REQUIRE_FALSE(state.uniqueid.empty());
  REQUIRE_FALSE(state.hostname.empty());
  REQUIRE(state.clients.empty());

  // Written down, not only returned: a restart must find the same identity.
  REQUIRE(read_file(dir.path / "cert.pem") == state.cert_pem);
  REQUIRE(read_file(dir.path / "key.pem") == state.key_pem);
  REQUIRE(read_file(dir.path / "uniqueid") == state.uniqueid);
  REQUIRE(read_file(dir.path / "hostname") == state.hostname);

  SECTION("the private key is readable only by its owner") {
    auto perms = std::filesystem::status(dir.path / "key.pem").permissions();
    using std::filesystem::perms;
    REQUIRE((perms & perms::owner_read) != perms::none);
    REQUIRE((perms & perms::owner_write) != perms::none);
    REQUIRE((perms & perms::group_read) == perms::none);
    REQUIRE((perms & perms::group_write) == perms::none);
    REQUIRE((perms & perms::others_read) == perms::none);
    REQUIRE((perms & perms::others_write) == perms::none);
  }

  SECTION("a reload keeps the same identity") {
    auto again = couchdogs::load_state(dir.path);
    REQUIRE(again.cert_pem == state.cert_pem);
    REQUIRE(again.key_pem == state.key_pem);
    REQUIRE(again.uniqueid == state.uniqueid);
    REQUIRE(again.hostname == state.hostname);
  }
}

TEST_CASE("add_client survives reload", "[State]") {
  TempDir dir;
  couchdogs::load_state(dir.path);

  couchdogs::add_client(dir.path, {.name = "TV", .pem = kClientPem});

  auto state = couchdogs::load_state(dir.path);
  REQUIRE(state.clients.size() == 1);
  REQUIRE(state.clients[0].name == "TV");
  REQUIRE(state.clients[0].pem == kClientPem);

  SECTION("a second client is appended") {
    couchdogs::add_client(dir.path, {.name = "Phone", .pem = "second-cert"});

    auto both = couchdogs::load_state(dir.path);
    REQUIRE(both.clients.size() == 2);
    REQUIRE(both.clients[0].pem == kClientPem);
    REQUIRE(both.clients[1].name == "Phone");
  }

  SECTION("pairing an already paired cert updates it instead of duplicating") {
    couchdogs::add_client(dir.path, {.name = "TV renamed", .pem = kClientPem});

    auto again = couchdogs::load_state(dir.path);
    REQUIRE(again.clients.size() == 1);
    REQUIRE(again.clients[0].name == "TV renamed");
  }

  SECTION("the atomic write leaves no temporary file behind") {
    REQUIRE(entries(dir.path) ==
            std::set<std::string>{"cert.pem", "clients.json", "hostname", "key.pem", "uniqueid"});
  }
}

TEST_CASE("device_id is d + 12 hex and stable", "[State]") {
  REQUIRE(couchdogs::device_id(kClientPem) == kExpectedDeviceId);
  REQUIRE(couchdogs::device_id(std::string(kClientPem)) == kExpectedDeviceId);

  REQUIRE(std::string(kExpectedDeviceId).size() == 13);
  for (std::size_t i = 1; i < std::string(kExpectedDeviceId).size(); ++i) {
    REQUIRE(std::isxdigit(static_cast<unsigned char>(kExpectedDeviceId[i])));
  }

  SECTION("another client cert gets another id") {
    auto other = x509::get_cert_pem(x509::generate_x509(x509::generate_key()));
    REQUIRE(other != kClientPem);
    REQUIRE(couchdogs::device_id(other) != kExpectedDeviceId);
  }

  SECTION("a string that is not a certificate is refused") {
    REQUIRE_THROWS(couchdogs::device_id("not a certificate"));
  }
}

TEST_CASE("load_state reads what import_wolf writes", "[State]") {
  TempDir dir;
  std::filesystem::create_directories(dir.path);

  // Exactly the shapes import_wolf.py writes: line files with a trailing
  // newline, and a pretty-printed clients.json.
  std::ofstream(dir.path / "uniqueid") << "5d0f16c9-2f5e-4a44-9f66-2f4c0a3b7a11\n";
  std::ofstream(dir.path / "hostname") << "Wolf\n";
  std::ofstream(dir.path / "cert.pem") << "cert\n";
  std::ofstream(dir.path / "key.pem") << "key\n";
  std::ofstream(dir.path / "clients.json")
      << "[\n"
         "  {\n"
         "    \"name\": \"Device 1\",\n"
         "    \"cert\": \"-----BEGIN CERTIFICATE-----\\nX\\n-----END CERTIFICATE-----\\n\"\n"
         "  }\n"
         "]\n";

  auto state = couchdogs::load_state(dir.path);

  REQUIRE(state.uniqueid == "5d0f16c9-2f5e-4a44-9f66-2f4c0a3b7a11");
  REQUIRE(state.hostname == "Wolf");
  REQUIRE(state.cert_pem == "cert\n");
  REQUIRE(state.clients.size() == 1);
  REQUIRE(state.clients[0].name == "Device 1");
  REQUIRE(state.clients[0].pem == "-----BEGIN CERTIFICATE-----\nX\n-----END CERTIFICATE-----\n");

  SECTION("a key file with loose permissions is tightened on load") {
    // ofstream created it 0644 under the usual umask; the server must not leave
    // its private key group or world readable, whoever wrote the state dir.
    auto perms = std::filesystem::status(dir.path / "key.pem").permissions();
    using std::filesystem::perms;
    REQUIRE((perms & perms::group_read) == perms::none);
    REQUIRE((perms & perms::others_read) == perms::none);
  }
}
