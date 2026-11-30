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
#include <vector>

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

TEST_CASE("a picked device name is cleaned, trimmed and cut (ADR 0029)", "[State]") {
  using couchdogs::clean_device_name;

  REQUIRE(clean_device_name("Handheld") == "Handheld");
  // The pick comes from a card, but the rule is the server's: anything sent
  // through the pair socket gets the same treatment.
  REQUIRE(clean_device_name("  Phone  ") == "Phone");
  // Control characters are removed, not replaced: a newline is never a name.
  REQUIRE(clean_device_name("Tab\tlet") == "Tablet");
  REQUIRE(clean_device_name("a\nb") == "ab");
  REQUIRE(clean_device_name("a\x7f" "b") == "ab");
  // Nothing left is empty, which the caller (rename) refuses and a pairing keeps
  // the DNS name for.
  REQUIRE(clean_device_name("") == "");
  REQUIRE(clean_device_name("   ") == "");
  REQUIRE(clean_device_name("\n\t") == "");

  // At most 32 bytes, and never half a UTF-8 character: 31 ASCII plus a two-byte
  // "é" is 33 bytes, so the cut stops before the é.
  REQUIRE(clean_device_name(std::string(40, 'x')) == std::string(32, 'x'));
  const auto cut = clean_device_name(std::string(31, 'x') + "\xC3\xA9");
  REQUIRE(cut == std::string(31, 'x'));
  // A cut that would leave a trailing space drops it.
  REQUIRE(clean_device_name(std::string(31, 'x') + " y") == std::string(31, 'x'));

  // Unicode format characters (category Cf) go too: a bidi override draws
  // "Phone" as "enohP" on the TV, and the invisible joiners make a name nobody
  // can read. U+202E here, U+200B and U+00AD with it.
  REQUIRE(clean_device_name("Ph\xE2\x80\xAEone") == "Phone");
  REQUIRE(clean_device_name("Ph\xE2\x80\x8Bone") == "Phone");
  REQUIRE(clean_device_name("Ph\xC2\xADone") == "Phone");
  // Everything else stays, including a two byte letter and a four byte emoji.
  REQUIRE(clean_device_name("Caf\xC3\xA9") == "Caf\xC3\xA9");
  REQUIRE(clean_device_name("TV \xF0\x9F\x98\x80") == "TV \xF0\x9F\x98\x80");
  // A byte that is not UTF-8 is dropped (clients.json holds UTF-8 only), not
  // left for boost::json to refuse.
  REQUIRE(clean_device_name("a\xFF" "b") == "ab");
  REQUIRE(clean_device_name("\xE2\x80") == ""); // half a sequence: nothing left

  // Well formed but not a character: boost::json refuses all three, so one such
  // name would break every later start (read_clients parses the file). An
  // overlong form also hides a control character: C0 80 is U+0000.
  REQUIRE(clean_device_name("a\xC0\x80" "b") == "ab");        // overlong U+0000
  REQUIRE(clean_device_name("a\xED\xA0\x80" "b") == "ab");    // U+D800, a surrogate
  REQUIRE(clean_device_name("a\xF4\x90\x80\x80" "b") == "ab"); // U+110000, past the last
}

TEST_CASE("a picked name already in use gets a number", "[State]") {
  const std::vector<couchdogs::ClientCert> clients = {
      {.name = "Handheld", .pem = "cert-a"},
      {.name = "Handheld 2", .pem = "cert-b"},
  };

  REQUIRE(couchdogs::unique_device_name(clients, "Phone") == "Phone");
  // "Handheld" and "Handheld 2" are taken, so the next one is 3, not 2.
  REQUIRE(couchdogs::unique_device_name(clients, "Handheld") == "Handheld 3");
  // The same name in another case is the same name to a person reading the TV.
  REQUIRE(couchdogs::unique_device_name(clients, "handheld") == "handheld 3");
  // A device keeping its own name (re-pairing, or renamed to what it is called
  // now) does not clash with itself.
  REQUIRE(couchdogs::unique_device_name(clients, "Handheld", "cert-a") == "Handheld");

  // A full-length name makes room for the number instead of overflowing.
  const auto longest =
      couchdogs::unique_device_name({{.name = std::string(32, 'x'), .pem = "cert-c"}}, std::string(32, 'x'));
  REQUIRE(longest.size() <= couchdogs::kMaxDeviceName);
  REQUIRE(longest == std::string(30, 'x') + " 2");
}

TEST_CASE("a Handheld, Phone or Tablet name is a touch device (ADR 0052)", "[State]") {
  using couchdogs::touch_device_name;
  CHECK(touch_device_name("Phone"));
  CHECK(touch_device_name("Handheld"));
  CHECK(touch_device_name("Tablet"));
  CHECK(touch_device_name("Phone 2"));
  CHECK(touch_device_name("tablet 12"));
  CHECK(touch_device_name(" Phone "));

  CHECK_FALSE(touch_device_name("Laptop"));
  CHECK_FALSE(touch_device_name("PC 2"));
  CHECK_FALSE(touch_device_name(""));
  CHECK_FALSE(touch_device_name("Phone 2b"));
  CHECK_FALSE(touch_device_name("Phone 2 3"));
  CHECK_FALSE(touch_device_name("My Phone"));
  CHECK_FALSE(touch_device_name("Phones"));
  CHECK_FALSE(touch_device_name("Device at 192.0.2.20"));
}

TEST_CASE("save_clients writes the list load_state reads", "[State]") {
  TempDir dir;
  std::filesystem::create_directories(dir.path);

  // What the pair socket's rename and forget rewrite (ADR 0029): the same file
  // and the same atomic write as add_client.
  couchdogs::save_clients(dir.path, {{.name = "TV", .pem = kClientPem}, {.name = "Phone", .pem = "second-cert"}});

  auto state = couchdogs::load_state(dir.path);
  REQUIRE(state.clients.size() == 2);
  REQUIRE(state.clients[0].name == "TV");
  REQUIRE(state.clients[1].name == "Phone");
  REQUIRE(entries(dir.path) ==
          std::set<std::string>{"cert.pem", "clients.json", "hostname", "key.pem", "uniqueid"});
}
