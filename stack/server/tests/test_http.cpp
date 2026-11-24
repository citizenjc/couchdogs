// Couchdogs' Moonlight endpoints (M6a Task 3): pairing, serverinfo, applist,
// launch, resume, cancel and the app icon, over real sockets.
//
// The pairing cases are ported from Wolf (games-on-whales/wolf, MIT)
// tests/testMoonlight.cpp at dfbcda0 ("HTTP Pairing", "Pairing moonlight"): same
// captured bytes. Changes: they drive our Pairing instead of Wolf's
// endpoints::pair_phase* free functions, a failed phase drops the pairing (so a
// retry starts from phase 1), the PIN is entered instead of set through an event
// bus, and the client's phase-3 answer is computed from our own phase-2 reply
// because our server_secret is random (Wolf overwrote its cache to pin it).

#include <catch2/catch_test_macros.hpp>
#include <catch2/matchers/catch_matchers_string.hpp>

#include <array>
#include <boost/asio.hpp>
#include <boost/property_tree/xml_parser.hpp>
#include <chrono>
#include <client_http.hpp>
#include <client_https.hpp>
#include <condition_variable>
#include <crypto/crypto.hpp>
#include <filesystem>
#include <fstream>
#include <future>
#include <http.hpp>
#include <memory>
#include <moonlight/protocol.hpp>
#include <mutex>
#include <openssl/x509.h>
#include <optional>
#include <sessions.hpp>
#include <sstream>
#include <state.hpp>
#include <string>
#include <thread>
#include <unistd.h>
#include <utility>
#include <vector>

using Catch::Matchers::ContainsSubstring;
using namespace std::chrono_literals;
using couchdogs::Status;
namespace {

// Wolf's captured pairing exchange (tests/testMoonlight.cpp, "PairingData"
// and "ServerData"). The client certificate is hex of its PEM, as Moonlight
// sends it. None of these are secrets: the private key is Wolf's test key.

// the PIN the captured client typed on the server.
constexpr char kPin[] = "7284";

// hex salt the captured client generated.
constexpr char kSalt[] = "a0c288cfb0ea624ec3e5cc54d6ab7e38";

// the encrypted client challenge (one AES block).
constexpr char kClientChallenge[] = "60418ac415307d7a1f9695ba04e1ae34";

// the client's encrypted answer to our challenge, from the capture.
constexpr char kServerChallengeResp[] = "2798e4a56fa102558e8c93b892fbbe17b06b0cac91855ceb536ca2def53f7cf1";

// the client secret and its signature, from the capture.
constexpr char kClientPairingSecret[] =
    "3dda32b87413e98005d608df9c54323f507ccaef60a5a31acfc2b9bc64bb27e3cc467555bf81bc0464dc4b1488810d43"
    "5266f31e22acd27507bce4a8173d1b4c5ea51f47d702a074e9cf95c6ff6cb7cf85e1abf9d236c5e3b638601092adc6a9"
    "93f77b0585100994cecec88e01023f7f0ef13e8d66f5ba89608f1838c85d214b91a4be276d9ad555382a599b142b1e62"
    "b571427dc30697342da9995bfc5362cc27f09a3cb3622eda9f6ccad3385e296e5b9b296377523e0e41b5748d60ea96f2"
    "ebabb9c30c13e98cef420d87e266f72bfc2e18cf584a03e6141e9dd4967dd77e4ce99b20f73e37caf801931babbc4ff7"
    "5df4013b529651b97d7bfc228d2c13785c50e22071bc6ce1332ee777a009c630";

// the client certificate as Moonlight sends it: hex of the PEM.
constexpr char kClientCertHex[] =
    "2d2d2d2d2d424547494e2043455254494649434154452d2d2d2d2d0a4d494943767a4343416165674177494241674942"
    "4144414e42676b71686b694739773042415173464144416a4d53457748775944565151444442684f566b6c450a535545"
    "67523246745a564e30636d56686253424462476c6c626e51774868634e4d6a45774e7a45774d44677a4e6a4533576863"
    "4e4e4445774e7a41314d44677a0a4e6a4533576a416a4d53457748775944565151444442684f566b6c45535545675232"
    "46745a564e30636d56686253424462476c6c626e5177676745694d4130470a4353714753496233445145424151554141"
    "344942447741776767454b416f4942415143316334396f4a78506b49476a554e537745704e75764e5a422f68526f650a"
    "445a504d6533675a3161624f534a46794b335662514e534f564b367145664272487151674e564d74585a565335584466"
    "445257394533375163416c35417065780a2f4e414732664e485941764f365036476a2b2f6d30584257635652457a6a47"
    "43644b4a492b39546f4e6542366451744b7732364c766c496248667072425a2b310a5150723344755575544349647861"
    "634a72536f557971616b7377477238326a332b4474336455304c574371755665654f4d684d564e2b45467a6a4662444a"
    "627a0a2b734e4c544d32453748654b4e6549722f306f466879413262354b623476642b7a3147665733386f3835674455"
    "386e6936464f6d45614654693354645a3179520a5278644b4b64396b2b6d79434e484c69794241394b3451324a597555"
    "6b59785a7a735a724b5648374c576648373971614d766a383769456e41674d42414145770a4451594a4b6f5a49687663"
    "4e4151454c42514144676745424144566d3030356a71694645477548364a66544b52635a5533504d6d4672456d4a546d"
    "76506979680a61346237356a616930684c52437a4e44753662537a6c5848333436594b2f783741566b535a496f443268"
    "5470756a566c4849484c6f534a7a6b726d4d784946520a735a526a6830454761416d764475455841445545304d47706f"
    "574c5551756d69445777755362457a507972374249443638413351366a4b7764363544322b75740a736e4c7a6c457254"
    "6c356667486b4c575636706c656c634d6750536f34542b453741506d344c486c5035757869697841666e68446c7a7541"
    "65443572317273440a556b724e664d66586e527a50537758694e59485a2b556f517563686f4d435341612b6b6373512b"
    "7a73645077414a337374775147636670765968645a763161310a6f504a70794369676b6d763075483443654a3039412f"
    "3644613275592b484977567138357174654d565355547456303d0a2d2d2d2d2d454e442043455254494649434154452d"
    "2d2d2d2d0a";

// the server certificate the capture paired against.
constexpr char kServerCertPem[] =
    "-----BEGIN CERTIFICATE-----\nMIIC6zCCAdOgAwIBAgIBATANBgkqhkiG9w0BAQsFADA5MQswCQYDVQQGEwJJVDEW\nM"
    "BQGA1UECgwNR2FtZXNPbldoYWxlczESMBAGA1UEAwwJbG9jYWxob3N0MB4XDTIy\nMDQwOTA5MTYwNVoXDTQyMDQwNDA5MTY"
    "wNVowOTELMAkGA1UEBhMCSVQxFjAUBgNV\nBAoMDUdhbWVzT25XaGFsZXMxEjAQBgNVBAMMCWxvY2FsaG9zdDCCASIwDQYJK"
    "oZI\nhvcNAQEBBQADggEPADCCAQoCggEBAMt482VY3ToUuUy6NbMhfxQgI7tJZ8fkNeVp\n9WOnHCL9YKR07oXGLGpE0a7vX"
    "Ay8lcVsOU1Hx+pfbGj56rXsne4Uqf6p2OY/cvfx\nuSrGGgn+cKteR4bIJND4Nq6DrdlhIl5bYyZ/4sBHn+L99Zh9elKVtx/"
    "lclA8Ra8Q\n2kupa7405TnR0lcgRVilRdHHb7HhlvCQfu1Umb3gv4I5TKIkpA/JaBTZoWzIkbAc\nV9499JSl9gepsdlX8gu"
    "ljn1UlqKsHAT31vH+YG8wjtqEGYlNIO4N98lw8OEUXmRl\nrRSRA+s++FdxBpJG2Lu/RWicRCPylNKcZiv2S1YqT3bDEPKf1"
    "LcCAwEAATANBgkq\nhkiG9w0BAQsFAAOCAQEAqPBqzvDjl89pZMll3Ge8RS7HeDuzgocrhOcT2jnk4ag7\n/TROZuISjDp6+"
    "SnL3gPEt7E2OcFAczTg3l/wbT5PFb6vM96saLm4EP0zmLfK1FnM\nJDRahKutP9rx6RO5OHqsUB+b4jA4W0L9UnXUoLKbjig"
    "501AUix0p52FBxu+HJ90r\nHlLs3Vo6nj4Z/PZXrzaz8dtQ/KJMpd/g/9xlo6BKAnRk5SI8KLhO4hW6zG0QA56j\nX4wnh1b"
    "wdiidqpcgyuKossLOPxbS786WmsesaAWPnpoY6M8aija+ALwNNuWWmyMg\n9SVDV76xJzM36Uq7Kg3QJYTlY04WmPIdJHkCt"
    "XWf9g==\n-----END CERTIFICATE-----";

// its private key (a test fixture, not a real identity).
constexpr char kServerKeyPem[] =
    "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQDLePNlWN06FLlM\nu"
    "jWzIX8UICO7SWfH5DXlafVjpxwi/WCkdO6FxixqRNGu71wMvJXFbDlNR8fqX2xo\n+eq17J3uFKn+qdjmP3L38bkqxhoJ/nC"
    "rXkeGyCTQ+Daug63ZYSJeW2Mmf+LAR5/i\n/fWYfXpSlbcf5XJQPEWvENpLqWu+NOU50dJXIEVYpUXRx2+x4ZbwkH7tVJm94"
    "L+C\nOUyiJKQPyWgU2aFsyJGwHFfePfSUpfYHqbHZV/ILpY59VJairBwE99bx/mBvMI7a\nhBmJTSDuDffJcPDhFF5kZa0Uk"
    "QPrPvhXcQaSRti7v0VonEQj8pTSnGYr9ktWKk92\nwxDyn9S3AgMBAAECggEAbEhQ14WELg2rUz7hpxPTaiV0fo4hEcrMN+u"
    "8sKzVF3Xa\nQYsNCNoe9urq3/r39LtDxU3D7PGfXYYszmz50Jk8ruAGW8WN7XKkv3i/fxjv8JOc\n6EYDMKJAnYkKqLLhCQd"
    "dX/Oof2udg5BacVWPpvhX6a1NSEc2H6cDupfwZEWkVhMi\nbCC3JcNmjFa8N7ow1/5VQiYVTjpxfV7GY1GRe7vMvBucdQKH3"
    "tUG5PYXKXytXw/j\nKDLaECiYVT89KbApkI0zhy7I5g3LRq0Rs5fmYLCjVebbuAL1W5CJHFJeFOgMKvnO\nQSl7MfHkTnzTz"
    "UqwkwXjgNMGsTosV4UloL9gXVF6GQKBgQD5fI771WETkpaKjWBe\n6XUVSS98IOAPbTGpb8CIhSjzCuztNAJ+0ey1zklQHon"
    "MFbdmcWTkTJoF3ECqAos9\nvxB4ROg+TdqGDcRrXa7Twtmhv66QvYxttkaK3CqoLX8CCTnjgXBCijo6sCpo6H1T\n+y55bBD"
    "pxZjNFT5BV3+YPBfWQwKBgQDQyNt+saTqJqxGYV7zWQtOqKORRHAjaJpy\nm5035pky5wORsaxQY8HxbsTIQp9jBSw3SQHLH"
    "N/NAXDl2k7VAw/axMc+lj9eW+3z\n2Hv5LVgj37jnJYEpYwehvtR0B4jZnXLyLwShoBdRPkGlC5fs9+oWjQZoDwMLZfTg\ne"
    "ZVOJm6SfQKBgQDfxYcB/kuKIKsCLvhHaSJpKzF6JoqRi6FFlkScrsMh66TCxSmP\n0n58O0Cqqhlyge/z5LVXyBVGOF2Pn6S"
    "Ah4UgOr4MVAwyvNp2aprKuTQ2zhSnIjx4\nk0sGdZ+VJOmMS/YuRwUHya+cwDHp0s3Gq77tja5F38PD/s/OD8sUIqJGvQKBg"
    "BfI\n6ghy4GC0ayfRa+m5GSqq14dzDntaLU4lIDIAGS/NVYDBhunZk3yXq99Mh6/WJQVf\nUc77yRsnsN7ekeB+as33YONmZ"
    "m2vd1oyLV1jpwjfMcdTZHV8jKAGh1l4ikSQRUoF\nxTdMb5uXxg6xVWtvisFq63HrU+N2iAESmMnAYxRZAoGAVEFJRRjPrSI"
    "UTCCKRiTE\nbr+cHqy6S5iYRxGl9riKySBKeU16fqUACIvUqmqlx4Secj3/Hn/VzYEzkxcSPwGi\nqMgdS0R+tacca7NopUY"
    "aaluneKYdS++DNlT/m+KVHqLynQr54z1qBlThg9KGrpmM\nLGZkXtQpx6sX7v3Kq56PkNk=\n-----END PRIVATE KEY---"
    "--";

// --- fixtures and helpers ---------------------------------------------------

struct TempDir {
  std::filesystem::path path;

  TempDir() {
    static int counter = 0;
    path = std::filesystem::temp_directory_path() /
           ("couchdogs-http-" + std::to_string(::getpid()) + "-" + std::to_string(++counter));
    std::filesystem::remove_all(path);
  }
  ~TempDir() { std::filesystem::remove_all(path); }

  TempDir(const TempDir &) = delete;
  TempDir &operator=(const TempDir &) = delete;
};

/// The fake stream layer: records what the endpoints asked for and answers with
/// a fixed RTSP url, so no screen, encoder or runner is involved. A case can hold
/// one device's launch inside it, the way a cold screen holds the handler inside
/// the runner for up to 30 s.
class FakeSessions : public couchdogs::Sessions {
public:
  std::string launch(const couchdogs::LaunchRequest &request) override {
    std::unique_lock lock(gate_mutex);
    if (!gate_open && request.device == held_device) {
      held = true;
      gate_cv.notify_all();
      gate_cv.wait(lock, [this] { return gate_open; });
    }
    requests.push_back(request);
    return "rtsp://127.0.0.1:" + std::to_string(rtsp_port);
  }
  void cancel(const std::string &device) override { cancelled.push_back(device); }
  bool running(const std::string &device) override { return device == streaming_device; }

  /// Holds launch() for `device` until release().
  void hold_launch_of(const std::string &device) {
    std::lock_guard lock(gate_mutex);
    held_device = device;
    held = false;
    gate_open = false;
  }

  /// Whether a held launch has started, waiting up to `timeout`.
  bool wait_until_held(std::chrono::milliseconds timeout) {
    std::unique_lock lock(gate_mutex);
    return gate_cv.wait_for(lock, timeout, [this] { return held; });
  }

  void release_launch() {
    {
      std::lock_guard lock(gate_mutex);
      gate_open = true;
    }
    gate_cv.notify_all();
  }

  int rtsp_port = 48010;
  std::string streaming_device;
  std::vector<couchdogs::LaunchRequest> requests;
  std::vector<std::string> cancelled;

private:
  std::mutex gate_mutex;
  std::condition_variable gate_cv;
  std::string held_device;
  bool held = false;
  bool gate_open = true;
};

struct Reply {
  int status = 0;
  std::string body;
  std::string content_type;
};

Reply to_reply(const std::string &status_code, std::istream &content, const SimpleWeb::CaseInsensitiveMultimap &header) {
  auto type = header.find("Content-Type");
  return {std::stoi(status_code.substr(0, 3)),
          std::string{std::istreambuf_iterator<char>(content), {}},
          type == header.end() ? "" : type->second};
}

/// A client certificate this test generated, paired with the server through
/// state (before the servers start) the same way a pairing would store it.
struct ClientCert {
  std::string pem;
  std::string key_pem;
  std::filesystem::path cert_file;
  std::filesystem::path key_file;
  std::string device;
};

ClientCert make_client(const std::filesystem::path &dir, couchdogs::State *state, const std::string &name) {
  auto key = x509::generate_key();
  auto cert = x509::generate_x509(key);

  ClientCert client;
  client.pem = x509::get_cert_pem(cert);
  client.key_pem = x509::get_pkey_content(key);
  client.cert_file = dir / (name + "-cert.pem");
  client.key_file = dir / (name + "-key.pem");
  std::ofstream(client.cert_file) << client.pem;
  std::ofstream(client.key_file) << client.key_pem;
  std::filesystem::permissions(client.key_file, std::filesystem::perms::owner_read | std::filesystem::perms::owner_write);
  client.device = couchdogs::device_id(client.pem);

  if (state != nullptr) {
    couchdogs::add_client(dir, {name, client.pem});
    state->clients.push_back({name, client.pem});
  }
  return client;
}

/// One server pair per test: a fresh state directory, the fake streams, and the
/// ports the kernel picked.
struct TestServer {
  TempDir dir;
  couchdogs::State state = couchdogs::load_state(dir.path);
  FakeSessions sessions;
  std::unique_ptr<couchdogs::Http> http;

  ClientCert pair(const std::string &name) { return make_client(dir.path, &state, name); }

  void start() {
    http = std::make_unique<couchdogs::Http>(state, dir.path, sessions, 0, 0);
    http->start();
  }

  ~TestServer() {
    if (http) {
      http->stop();
    }
  }
};

Reply http_get(int port, const std::string &path) {
  SimpleWeb::Client<SimpleWeb::HTTP> client("127.0.0.1:" + std::to_string(port));
  auto response = client.request("GET", path);
  return to_reply(response->status_code, response->content, response->header);
}

Reply http_post(int port, const std::string &path, const std::string &body) {
  SimpleWeb::Client<SimpleWeb::HTTP> client("127.0.0.1:" + std::to_string(port));
  auto response = client.request("POST", path, body, {{"Content-Type", "application/json"}});
  return to_reply(response->status_code, response->content, response->header);
}

Reply http_post_to(const std::string &host, int port, const std::string &path, const std::string &body) {
  SimpleWeb::Client<SimpleWeb::HTTP> client(host + ":" + std::to_string(port));
  auto response = client.request("POST", path, body, {{"Content-Type", "application/json"}});
  return to_reply(response->status_code, response->content, response->header);
}

/// A TLS request with a client certificate, the way Moonlight talks after
/// pairing. The server certificate is not verified: the client verifies it
/// during pairing, and Moonlight checks its fingerprint there.
Reply https_get(int port, const std::string &path, const ClientCert &client) {
  SimpleWeb::Client<SimpleWeb::HTTPS> https("127.0.0.1:" + std::to_string(port),
                                            false,
                                            client.cert_file.string(),
                                            client.key_file.string());
  auto response = https.request("GET", path);
  return to_reply(response->status_code, response->content, response->header);
}

/// A field of an XML response body, as ptree reads it.
std::string xml_value(const std::string &body, const std::string &path) {
  std::istringstream stream(body);
  boost::property_tree::ptree tree;
  boost::property_tree::read_xml(stream, tree);
  return tree.get<std::string>(path);
}

std::string client_secret_of(const std::string &client_pairing_secret) {
  return crypto::hex_to_str(client_pairing_secret, true).substr(0, 16);
}

/// A clientpairingsecret for a certificate this test owns: the client secret
/// followed by its signature, exactly what Moonlight sends in phase 4.
std::string make_pairing_secret(const std::string &client_key_pem, std::string *client_secret) {
  *client_secret = crypto::random(16);
  return crypto::str_to_hex(*client_secret + crypto::sign(*client_secret, client_key_pem));
}

/// The server's log lines written while this object lives. The logger writes to
/// fd 2, so a pairing's log line can be pinned without a log interface.
class StderrCapture {
public:
  StderrCapture() {
    static int counter = 0;
    path_ = std::filesystem::temp_directory_path() /
            ("couchdogs-log-" + std::to_string(::getpid()) + "-" + std::to_string(++counter));
    std::fflush(stderr);
    saved_ = ::dup(fileno(stderr));
    REQUIRE(::freopen(path_.c_str(), "w", stderr) != nullptr);
  }

  ~StderrCapture() {
    std::fflush(stderr);
    if (saved_ >= 0) {
      ::dup2(saved_, fileno(stderr));
      ::close(saved_);
    }
    std::filesystem::remove(path_);
  }

  StderrCapture(const StderrCapture &) = delete;
  StderrCapture &operator=(const StderrCapture &) = delete;

  std::string text() {
    std::fflush(stderr);
    std::ifstream in(path_);
    return {std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>()};
  }

private:
  std::filesystem::path path_;
  int saved_ = -1;
};

/// Moonlight's side of phase 3: decrypt the server's challengeresponse, keep the
/// server challenge, hash it with the client certificate's signature and the
/// client secret, and answer with that hash encrypted under the pairing key.
std::string server_challengeresp(const std::string &aes_key,
                                 const std::string &challengeresponse_hex,
                                 const std::string &client_cert_pem,
                                 const std::string &client_secret) {
  auto plain = crypto::aes_decrypt_ecb(crypto::hex_to_str(challengeresponse_hex, true), aes_key, crypto::random(16), false);
  REQUIRE(plain.size() == 48); // client hash (32) + server challenge (16)
  auto server_challenge = plain.substr(32);
  auto cert_signature = x509::get_cert_signature(x509::cert_from_string(client_cert_pem));
  auto hash = crypto::hex_to_str(crypto::sha256(server_challenge + cert_signature + client_secret), true);
  return crypto::str_to_hex(crypto::aes_encrypt_ecb(hash, aes_key, crypto::random(16), false));
}

/// Phases 2 to 4 as Moonlight runs them. `pairing_secret` is Wolf's captured
/// value for the captured client; empty means "sign a fresh one with this
/// client's key".
void complete_pairing(couchdogs::Pairing &pairing,
                      const std::string &cache_key,
                      const std::string &client_cert_hex,
                      const std::string &client_key_pem,
                      const std::string &salt,
                      const std::string &pairing_secret) {
  auto aes_key = moonlight::pair::gen_aes_key(salt, kPin);
  auto client_cert_pem = crypto::hex_to_str(client_cert_hex, true);

  auto phase2 = pairing.phase2(cache_key, kClientChallenge);
  REQUIRE(phase2.status == Status::ok);

  std::string client_secret;
  std::string secret_hex = pairing_secret;
  if (secret_hex.empty()) {
    secret_hex = make_pairing_secret(client_key_pem, &client_secret);
  } else {
    client_secret = client_secret_of(secret_hex);
  }

  auto phase3 = pairing.phase3(cache_key,
                               server_challengeresp(aes_key,
                                                    phase2.xml.get<std::string>("root.challengeresponse"),
                                                    client_cert_pem,
                                                    client_secret));
  REQUIRE(phase3.status == Status::ok);

  auto phase4 = pairing.phase4(cache_key, secret_hex);
  REQUIRE(phase4.status == Status::ok);
  REQUIRE(phase4.xml.get<int>("root.paired") == 1);
}

/// A resolver that never answers, so a test's pairing names are the fallback and
/// no case waits on a real reverse lookup.
couchdogs::NameResolver no_dns() {
  return [](const std::string &) -> std::optional<std::string> { return std::nullopt; };
}

/// A resolver that answers the same name for every address.
couchdogs::NameResolver fixed_dns(std::string name) {
  return [name = std::move(name)](const std::string &) -> std::optional<std::string> { return name; };
}

/// The id of the request that came from `address`: how a test names the device
/// whose PIN it is about to type.
std::string waiting_id(const couchdogs::Pairing &pairing, const std::string &address) {
  for (const auto &waiting : pairing.list()) {
    if (waiting.address == address) {
      return waiting.id;
    }
  }
  return {};
}

/// Begins a pairing and enters the PIN, returning the phase-1 answer.
couchdogs::Pairing::Result begin_and_enter_pin(couchdogs::Pairing &pairing,
                                               const std::string &cache_key,
                                               const std::string &client_cert_hex,
                                               const std::string &salt,
                                               const std::string &pin = kPin,
                                               const std::string &name = {}) {
  std::optional<couchdogs::Pairing::Result> answer;
  pairing.begin({.cache_key = cache_key,
                 .name = "1234",
                 .client_ip = "10.0.0.2",
                 .client_cert = client_cert_hex,
                 .salt = salt},
                [&answer](couchdogs::Pairing::Result result) { answer = std::move(result); });
  const auto id = waiting_id(pairing, "10.0.0.2");
  REQUIRE_FALSE(id.empty());
  REQUIRE(pairing.enter_pin(id, pin, name) == couchdogs::PinResult::ok);
  REQUIRE(answer.has_value());
  return *answer;
}

/// A state with Wolf's captured server identity: the pairing fixtures were
/// captured against that certificate, so phases 2 to 4 need it.
couchdogs::State wolf_fixture_state() {
  couchdogs::State state;
  state.uniqueid = "0000-1111-2222-3333";
  state.hostname = "Wolf";
  state.cert_pem = kServerCertPem;
  state.key_pem = kServerKeyPem;
  return state;
}

/// An address that is not loopback, to prove POST /pin refuses it. Nullopt when
/// this machine has none (the offline test stage has a bare loopback).
std::optional<std::string> non_loopback_address() {
  boost::asio::io_context io;
  boost::asio::ip::udp::socket socket(io);
  boost::system::error_code error;
  socket.open(boost::asio::ip::udp::v4(), error);
  if (error) {
    return std::nullopt;
  }
  // Connecting a UDP socket sends nothing; it only picks the outgoing address.
  socket.connect(boost::asio::ip::udp::endpoint(boost::asio::ip::make_address("192.0.2.1"), 9), error);
  if (error) {
    return std::nullopt;
  }
  auto address = socket.local_endpoint().address();
  if (address.is_loopback() || address.is_unspecified()) {
    return std::nullopt;
  }
  return address.to_string();
}

} // namespace

// --- serverinfo, applist ----------------------------------------------------

TEST_CASE("serverinfo over HTTP shows PairStatus 0", "[HTTP]") {
  TestServer server;
  server.start();
  const auto port = server.http->http_port();

  auto reply = http_get(port, "/serverinfo");

  REQUIRE(reply.status == 200);
  REQUIRE_THAT(reply.body, ContainsSubstring("<PairStatus>0</PairStatus>"));
  REQUIRE_THAT(reply.body, ContainsSubstring("<state>SUNSHINE_SERVER_FREE</state>"));
  REQUIRE_THAT(reply.body, ContainsSubstring("<hostname>Couchdogs</hostname>"));
  REQUIRE_THAT(reply.body, ContainsSubstring("<uniqueid>" + server.state.uniqueid + "</uniqueid>"));
  // The client has to know both of our ports: they are not the fixed defaults.
  REQUIRE_THAT(reply.body,
               ContainsSubstring("<HttpsPort>" + std::to_string(server.http->https_port()) + "</HttpsPort>"));
  REQUIRE_THAT(reply.body, ContainsSubstring("<ExternalPort>" + std::to_string(port) + "</ExternalPort>"));
}

TEST_CASE("serverinfo over HTTPS shows PairStatus 1 for a paired client", "[HTTP]") {
  TestServer server;
  auto client = server.pair("phone");
  server.start();

  auto reply = https_get(server.http->https_port(), "/serverinfo", client);

  REQUIRE(reply.status == 200);
  REQUIRE_THAT(reply.body, ContainsSubstring("<PairStatus>1</PairStatus>"));
  REQUIRE_THAT(reply.body, ContainsSubstring("<currentgame>0</currentgame>"));

  SECTION("a device with a launch shows the server busy with the one app") {
    server.sessions.streaming_device = client.device;
    auto busy = https_get(server.http->https_port(), "/serverinfo", client);
    REQUIRE_THAT(busy.body, ContainsSubstring("<currentgame>2</currentgame>"));
    REQUIRE_THAT(busy.body, ContainsSubstring("<state>SUNSHINE_SERVER_BUSY</state>"));
  }
}

TEST_CASE("serverinfo advertises H264 and HEVC, not AV1", "[HTTP]") {
  TestServer server;
  server.start();

  auto reply = http_get(server.http->http_port(), "/serverinfo");

  // Moonlight's masks: H264 = 0x1, H265 = 0x100, AV1 = 0x10000 (never offered,
  // ADR 0015); so 257 is "H264 and HEVC, no AV1".
  REQUIRE_THAT(reply.body, ContainsSubstring("<ServerCodecModeSupport>257</ServerCodecModeSupport>"));
  REQUIRE_THAT(reply.body, ContainsSubstring("<MaxLumaPixelsHEVC>1869449984</MaxLumaPixelsHEVC>"));
}

TEST_CASE("serverinfo carries the Couchdogs marker", "[HTTP]") {
  TestServer server;
  auto client = server.pair("client");
  server.start();

  // The Couchdogs client asks over plain HTTP before it is paired, and again
  // over HTTPS once it is; both answers have to say this is a Couchdogs server.
  auto http = http_get(server.http->http_port(), "/serverinfo");
  REQUIRE(http.status == 200);
  REQUIRE(xml_value(http.body, "root.Couchdogs") == "1");

  auto https = https_get(server.http->https_port(), "/serverinfo", client);
  REQUIRE(https.status == 200);
  REQUIRE(xml_value(https.body, "root.Couchdogs") == "1");
}

TEST_CASE("applist has one app Couchdogs id 2", "[HTTP]") {
  TestServer server;
  auto client = server.pair("handheld");
  server.start();

  auto reply = https_get(server.http->https_port(), "/applist", client);

  REQUIRE(reply.status == 200);
  REQUIRE_THAT(reply.body, ContainsSubstring("<root status_code=\"200\">"));
  REQUIRE_THAT(reply.body, ContainsSubstring("<IsHdrSupported>0</IsHdrSupported>"));
  REQUIRE_THAT(reply.body, ContainsSubstring("<AppTitle>Couchdogs</AppTitle><ID>2</ID>"));
  // One app, not a list of Wolf's runners.
  REQUIRE(reply.body.find("<App>") == reply.body.rfind("<App>"));
}

TEST_CASE("appasset serves the Couchdogs icon", "[HTTP]") {
  TestServer server;
  auto client = server.pair("phone");
  server.start();

  auto reply = https_get(server.http->https_port(), "/appasset?appid=2", client);

  REQUIRE(reply.status == 200);
  REQUIRE(reply.content_type == "image/png");
  REQUIRE(reply.body.size() > 1000);
  REQUIRE(reply.body.rfind(std::string("\x89PNG\r\n\x1a\n", 8), 0) == 0);

  SECTION("the picture is 3:4, as Moonlight stretches it") {
    // IHDR: width and height are big-endian at bytes 16 and 20.
    const auto be32 = [&](std::size_t at) {
      uint32_t value = 0;
      for (std::size_t i = 0; i < 4; ++i) value = (value << 8) | static_cast<unsigned char>(reply.body[at + i]);
      return value;
    };
    REQUIRE(be32(16) * 4 == be32(20) * 3);
  }

  SECTION("an app that does not exist has no icon") {
    // 1 was the app's id while its picture was square; Moonlight caches by id.
    REQUIRE(https_get(server.http->https_port(), "/appasset?appid=1", client).status == 404);
  }
}

// --- launch, resume, cancel ------------------------------------------------

TEST_CASE("unpaired client cannot launch", "[HTTP]") {
  TestServer server;
  server.start();
  // A certificate the server never paired: TLS succeeds (Moonlight gets a
  // readable 401 instead of a handshake failure), the launch does not.
  auto stranger = make_client(server.dir.path, nullptr, "stranger");

  auto reply = https_get(server.http->https_port(), "/launch?appid=2&mode=1920x1080x60", stranger);

  REQUIRE(reply.status == 401);
  REQUIRE_THAT(reply.body, ContainsSubstring("The client is not authorized"));
  REQUIRE(server.sessions.requests.empty());
}

TEST_CASE("launch passes mode and rikey", "[HTTP]") {
  TestServer server;
  auto client = server.pair("phone");
  server.start();

  auto reply = https_get(server.http->https_port(),
                         "/launch?appid=2&mode=1280x720x30&rikey=00112233445566778899aabbccddeeff&rikeyid=12345"
                         "&surroundAudioInfo=196610",
                         client);

  REQUIRE(reply.status == 200);
  REQUIRE(server.sessions.requests.size() == 1);
  const auto &request = server.sessions.requests[0];
  REQUIRE(request.device == client.device);
  // M6c2: the paired client's name, so the TV can list its screen by it.
  REQUIRE(request.name == "phone");
  REQUIRE(request.width == 1280);
  REQUIRE(request.height == 720);
  REQUIRE(request.fps == 30);
  // Wolf decodes rikey with crypto::hex_to_str(rikey, true), which is the hex
  // string's own byte order; keeping that is what makes the stream decryptable.
  std::array<uint8_t, 16> expected_key{0x00, 0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x77,
                                       0x88, 0x99, 0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0xff};
  REQUIRE(request.aes_key == expected_key);
  REQUIRE(request.aes_key_id == 12345);
  REQUIRE(request.audio_channels == 2);
  REQUIRE(request.client_ip == "127.0.0.1");
  // The url is built from the address this connection reached us on, which is
  // what a client on the LAN has to dial back (Wolf's sessionUrl0).
  REQUIRE(request.server_ip == "127.0.0.1");
  // The url comes from the Sessions layer, which is what opens the screen.
  REQUIRE(reply.body.find("<sessionUrl0>rtsp://127.0.0.1:48010</sessionUrl0>") != std::string::npos);
  REQUIRE_THAT(reply.body, ContainsSubstring("<gamesession>1</gamesession>"));
  REQUIRE(reply.body.find("resume") == std::string::npos);
}

TEST_CASE("one device's launch does not block another device's request", "[HTTP]") {
  TestServer server;
  auto slow = server.pair("slow");
  auto other = server.pair("other");
  server.start();
  server.sessions.hold_launch_of(slow.device);

  // Device A's launch is stuck inside Sessions::launch, as a cold screen start is
  // inside the runner for up to 30 s.
  std::promise<Reply> slow_reply;
  std::thread launching([&] {
    slow_reply.set_value(https_get(server.http->https_port(),
                                   "/launch?appid=2&mode=1280x720x30"
                                   "&rikey=00112233445566778899aabbccddeeff&rikeyid=1",
                                   slow));
  });
  REQUIRE(server.sessions.wait_until_held(5s));

  // Device B's serverinfo has to be answered meanwhile. On one io thread this
  // queues behind A, and Moonlight on every other device shows the host offline.
  std::promise<Reply> other_reply;
  std::thread polling(
      [&] { other_reply.set_value(https_get(server.http->https_port(), "/serverinfo", other)); });
  auto other_answer = other_reply.get_future();
  const bool answered = other_answer.wait_for(5s) == std::future_status::ready;

  // Release A whatever happened, so a failing run still joins both threads.
  server.sessions.release_launch();
  launching.join();
  polling.join();

  REQUIRE(answered);
  CHECK(other_answer.get().status == 200);
  CHECK(slow_reply.get_future().get().status == 200);
}

TEST_CASE("stopping the servers does not wait for a launch stuck in the runner", "[HTTP]") {
  TestServer server;
  auto client = server.pair("slow");
  server.start();
  server.sessions.hold_launch_of(client.device);

  std::thread launching([&] {
    try {
      (void)https_get(server.http->https_port(),
                      "/launch?appid=2&mode=1280x720x30"
                      "&rikey=00112233445566778899aabbccddeeff&rikeyid=1",
                      client);
    } catch (const std::exception &) {
      // The server closes the connection under this request; the case is about
      // stop() returning, not about what the abandoned client sees.
    }
  });
  REQUIRE(server.sessions.wait_until_held(5s));

  // SIGTERM during a cold launch: stop() must return well inside Docker's 10 s, so
  // the process exits 0 instead of being killed. Its bound is kShutdownGrace.
  std::promise<void> stopped;
  std::thread stopping([&] {
    server.http->stop();
    stopped.set_value();
  });
  auto stopped_future = stopped.get_future();
  const bool bounded = stopped_future.wait_for(5s) == std::future_status::ready;

  server.sessions.release_launch();
  stopping.join();
  launching.join();

  REQUIRE(bounded);
}

TEST_CASE("rikeyid accepts Moonlight's signed 32-bit values", "[HTTP]") {
  TestServer server;
  auto client = server.pair("phone");
  server.start();

  // Moonlight builds rikeyid from a signed 32-bit int (the IV's first four bytes
  // read big-endian and sent with QString::number), so about half of all launches
  // send a negative number for the upper half of the uint32 range. Wolf's stoul
  // wrapped it; both spellings of the same four bytes must start the same stream.
  auto launch = [&](const std::string &rikeyid) {
    return https_get(server.http->https_port(),
                     "/launch?appid=2&mode=1920x1080x60&rikey=00112233445566778899aabbccddeeff&rikeyid=" +
                         rikeyid,
                     client);
  };

  std::vector<std::pair<std::string, uint32_t>> accepted{{"12345", 12345u},
                                                         {"-1", 0xFFFFFFFFu},
                                                         {"-2147483648", 0x80000000u},
                                                         {"4294967295", 0xFFFFFFFFu}};
  for (const auto &[text, expected] : accepted) {
    const auto before = server.sessions.requests.size();
    auto reply = launch(text);
    INFO("rikeyid=" << text);
    REQUIRE(reply.status == 200);
    REQUIRE(server.sessions.requests.size() == before + 1);
    REQUIRE(server.sessions.requests.back().aes_key_id == expected);
  }

  // Anything that is not one integer in range is still refused, and starts
  // nothing: past the uint32 range, past the int32 range, empty, trailing junk,
  // a double sign, hex.
  const auto launches = server.sessions.requests.size();
  for (const auto &text : {std::string("4294967296"),
                           std::string("-2147483649"),
                           std::string(""),
                           std::string("12x"),
                           std::string("--1"),
                           std::string("0x10")}) {
    INFO("rikeyid=" << text);
    REQUIRE(launch(text).status == 400);
  }
  REQUIRE(server.sessions.requests.size() == launches);
}

TEST_CASE("resume behaves as launch", "[HTTP]") {
  TestServer server;
  auto client = server.pair("handheld");
  server.start();

  auto reply = https_get(server.http->https_port(), "/resume?appid=2&mode=1920x1080x60&rikey=00112233445566778899aabbccddeeff&rikeyid=1", client);

  // No session resume in M6a: a fresh stream of the same screen. The answer
  // still says <resume>1</resume>, which Moonlight Android requires on a resume.
  REQUIRE(reply.status == 200);
  REQUIRE_THAT(reply.body, ContainsSubstring("<gamesession>1</gamesession>"));
  REQUIRE_THAT(reply.body, ContainsSubstring("<resume>1</resume>"));
  REQUIRE(server.sessions.requests.size() == 1);
  REQUIRE(server.sessions.requests[0].device == client.device);
  REQUIRE(server.sessions.requests[0].width == 1920);
}

TEST_CASE("cancel calls Sessions::cancel", "[HTTP]") {
  TestServer server;
  auto client = server.pair("phone");
  server.start();

  auto reply = https_get(server.http->https_port(), "/cancel", client);

  REQUIRE(reply.status == 200);
  REQUIRE_THAT(reply.body, ContainsSubstring("<cancel>1</cancel>"));
  REQUIRE(server.sessions.cancelled.size() == 1);
  REQUIRE(server.sessions.cancelled[0] == client.device);
}

// --- pairing ---------------------------------------------------------------

TEST_CASE("pairing phases", "[HTTP]") {
  TempDir dir;
  auto state = wolf_fixture_state();
  std::mutex clients_mutex;
  couchdogs::Pairing pairing(state, dir.path, clients_mutex, std::chrono::minutes(2), no_dns());
  const auto cache_key = "1234@10.0.0.2";
  const auto client_cert_pem = crypto::hex_to_str(kClientCertHex, true);

  SECTION("Normal pairing flow") {
    auto phase_1 = begin_and_enter_pin(pairing, cache_key, kClientCertHex, kSalt);
    REQUIRE(phase_1.status == Status::ok);
    REQUIRE(phase_1.xml.get<int>("root.paired") == 1);
    // The server certificate as Moonlight expects it: the PEM, hex encoded.
    REQUIRE(crypto::hex_to_str(phase_1.xml.get<std::string>("root.plaincert"), true) == kServerCertPem);

    // Phases 2 to 4 with Wolf's captured client bytes. Phase 2 only succeeds if
    // our PIN-derived key matches Moonlight's (it decrypts the captured
    // clientchallenge), and phase 4 only if the client secret verifies.
    complete_pairing(pairing, cache_key, kClientCertHex, {}, kSalt, kClientPairingSecret);

    // The device is paired for the next start and for HTTPS right away.
    auto reloaded = couchdogs::load_state(dir.path);
    REQUIRE(reloaded.clients.size() == 1);
    REQUIRE(reloaded.clients[0].pem == client_cert_pem);
    // The name is the reverse-DNS name of the client's address, not Moonlight's
    // uniqueid (every client sends the same one). No resolver here, so it is the
    // fallback (M6b Task 1).
    REQUIRE(reloaded.clients[0].name == "Device at 10.0.0.2");
    REQUIRE(state.clients.size() == 1);
    REQUIRE(state.clients[0].pem == client_cert_pem);
  }

  SECTION("the pairing log names the client that paired") {
    // The debugging line an owner reads when a household device pairs: which
    // address did it come from. Never the certificate, a key or the PIN.
    StderrCapture capture;
    REQUIRE(begin_and_enter_pin(pairing, cache_key, kClientCertHex, kSalt).status == Status::ok);
    complete_pairing(pairing, cache_key, kClientCertHex, {}, kSalt, kClientPairingSecret);
    const auto line = capture.text();
    INFO(line);
    CHECK_THAT(line, ContainsSubstring("device from 10.0.0.2 is paired"));
    // The line names the device, never its certificate, its key or the PIN.
    CHECK_THAT(line, !ContainsSubstring(client_cert_pem));
    CHECK_THAT(line, !ContainsSubstring(kPin));
  }

  SECTION("Out of order protections") {
    // Phase 2 before phase 1.
    REQUIRE(pairing.phase2(cache_key, kClientChallenge).status == Status::bad_request);

    // Phase 3 before phase 2: refused, and it takes the pairing with it.
    REQUIRE(begin_and_enter_pin(pairing, cache_key, kClientCertHex, kSalt).status == Status::ok);
    REQUIRE(pairing.phase3(cache_key, kServerChallengeResp).status == Status::bad_request);
    REQUIRE(pairing.phase4(cache_key, kClientPairingSecret).status == Status::bad_request);
    REQUIRE(couchdogs::load_state(dir.path).clients.empty());

    // A retry works; a second phase 1 for the same client drops the half-done
    // attempt and waits for a new PIN, so nothing half-paired is left behind.
    REQUIRE(begin_and_enter_pin(pairing, cache_key, kClientCertHex, kSalt).status == Status::ok);
    std::optional<couchdogs::Pairing::Result> second;
    pairing.begin({.cache_key = cache_key,
                   .name = "1234",
                   .client_ip = "10.0.0.2",
                   .client_cert = kClientCertHex,
                   .salt = kSalt},
                  [&second](couchdogs::Pairing::Result result) { second = std::move(result); });
    REQUIRE_FALSE(second.has_value()); // waiting for its PIN, not refused
    REQUIRE(pairing.waiting() == 1);
    REQUIRE(pairing.phase2(cache_key, kClientChallenge).status == Status::bad_request);
    REQUIRE(couchdogs::load_state(dir.path).clients.empty());
  }

  SECTION("a device that lost its connection after the PIN can pair again") {
    // The phone case: the PIN went in, the device's phase-1 connection was gone
    // (Moonlight Android in the background while the PIN was typed), so phase 2
    // never came. The next tap on Pair must wait for a PIN, not answer 400.
    StderrCapture capture;
    REQUIRE(begin_and_enter_pin(pairing, cache_key, kClientCertHex, kSalt).status == Status::ok);
    auto retry = begin_and_enter_pin(pairing, cache_key, kClientCertHex, kSalt);
    REQUIRE(retry.status == Status::ok);
    complete_pairing(pairing, cache_key, kClientCertHex, {}, kSalt, kClientPairingSecret);
    REQUIRE(couchdogs::load_state(dir.path).clients.size() == 1);
    const auto line = capture.text();
    INFO(line);
    CHECK_THAT(line, ContainsSubstring("PIN in, waiting for the device at 10.0.0.2"));
    CHECK_THAT(line, ContainsSubstring("never finished its last attempt (stopped after step 1); starting over"));
    CHECK_THAT(line, !ContainsSubstring(kPin));
  }

  SECTION("Malformed challenges are rejected") {
    REQUIRE(begin_and_enter_pin(pairing, cache_key, kClientCertHex, kSalt).status == Status::ok);

    // 30 hex characters: 15 bytes, not a whole AES block.
    const std::string short_challenge = "0102030405060708090a0b0c0d0e0f";
    auto bad_phase_2 = pairing.phase2(cache_key, short_challenge);
    REQUIRE(bad_phase_2.status == Status::bad_request);
    REQUIRE(bad_phase_2.xml.get<int>("root.paired") == 0);

    // Not hex at all, and a fresh pairing for the phase 3 case.
    REQUIRE(begin_and_enter_pin(pairing, cache_key, kClientCertHex, kSalt).status == Status::ok);
    REQUIRE(pairing.phase2(cache_key, "not hex at all").status == Status::bad_request);
    REQUIRE(begin_and_enter_pin(pairing, cache_key, kClientCertHex, kSalt).status == Status::ok);
    REQUIRE(pairing.phase2(cache_key, kClientChallenge).status == Status::ok);
    auto bad_phase_3 = pairing.phase3(cache_key, short_challenge);
    REQUIRE(bad_phase_3.status == Status::bad_request);
    REQUIRE(bad_phase_3.xml.get<int>("root.paired") == 0);
    REQUIRE(couchdogs::load_state(dir.path).clients.empty());
  }

  SECTION("Testing null params") {
    // Wolf's null-parameter case: phase 1 has nothing to fail on yet.
    auto phase_1 = begin_and_enter_pin(pairing, cache_key, "", "");
    REQUIRE(phase_1.status == Status::ok);
    // Phases 2 and 3 decrypt nothing and sign nothing; Wolf accepted them too.
    REQUIRE(pairing.phase2(cache_key, "").status == Status::ok);
    REQUIRE(pairing.phase3(cache_key, "").status == Status::ok);
    // Phase 4 has no certificate to check the client against.
    auto phase_4 = pairing.phase4(cache_key, "");
    REQUIRE(phase_4.status == Status::bad_request);
    REQUIRE(phase_4.xml.get<int>("root.paired") == 0);
    REQUIRE(couchdogs::load_state(dir.path).clients.empty());
  }
}

TEST_CASE("a PIN that nobody enters expires", "[HTTP]") {
  TempDir dir;
  auto state = wolf_fixture_state();
  std::mutex clients_mutex;
  couchdogs::Pairing pairing(
      state, dir.path, clients_mutex, std::chrono::milliseconds(1), no_dns());

  std::optional<couchdogs::Pairing::Result> answer;
  pairing.begin({.cache_key = "1234@10.0.0.2",
                 .name = "1234",
                 .client_ip = "10.0.0.2",
                 .client_cert = kClientCertHex,
                 .salt = kSalt},
                [&answer](couchdogs::Pairing::Result result) { answer = std::move(result); });
  REQUIRE(pairing.waiting() == 1);

  std::this_thread::sleep_for(std::chrono::milliseconds(5));

  // The waiting connection is answered with a refusal instead of hanging, and a
  // PIN entered later has nothing to go to: the request is gone from the list
  // the TV reads too.
  const auto stale_id = waiting_id(pairing, "10.0.0.2");
  REQUIRE(pairing.enter_pin(stale_id.empty() ? "deadbeef" : stale_id, kPin) == couchdogs::PinResult::no_such_request);
  REQUIRE(answer.has_value());
  REQUIRE(answer->status == Status::bad_request);
  REQUIRE(pairing.waiting() == 0);
  REQUIRE(pairing.list().empty());
}

TEST_CASE("an expired request is answered without waiting for another", "[HTTP]") {
  // Seen with a real handheld: the expired request stayed parked until the next
  // tap, which then ended it, so Moonlight showed "Error transferring" at once.
  TempDir dir;
  auto state = wolf_fixture_state();
  std::mutex clients_mutex;
  couchdogs::Pairing pairing(
      state, dir.path, clients_mutex, std::chrono::milliseconds(1), no_dns());

  std::optional<couchdogs::Pairing::Result> answer;
  pairing.begin({.cache_key = "1234@10.0.0.2",
                 .name = "1234",
                 .client_ip = "10.0.0.2",
                 .client_cert = kClientCertHex,
                 .salt = kSalt},
                [&answer](couchdogs::Pairing::Result result) { answer = std::move(result); });
  std::this_thread::sleep_for(std::chrono::milliseconds(5));

  REQUIRE(pairing.expire() == 1);
  REQUIRE(answer.has_value());
  REQUIRE(answer->status == Status::bad_request);
  REQUIRE(answer->xml.get<std::string>("root.<xmlattr>.status_message") == "No PIN was entered in time");
  REQUIRE(pairing.waiting() == 0);
  REQUIRE(pairing.expire() == 0);
}

TEST_CASE("a fresh request is not expired", "[HTTP]") {
  TempDir dir;
  auto state = wolf_fixture_state();
  std::mutex clients_mutex;
  couchdogs::Pairing pairing(state, dir.path, clients_mutex, std::chrono::minutes(2), no_dns());

  std::optional<couchdogs::Pairing::Result> answer;
  pairing.begin({.cache_key = "1234@10.0.0.2",
                 .name = "1234",
                 .client_ip = "10.0.0.2",
                 .client_cert = kClientCertHex,
                 .salt = kSalt},
                [&answer](couchdogs::Pairing::Result result) { answer = std::move(result); });
  REQUIRE(pairing.expire() == 0);
  REQUIRE_FALSE(answer.has_value());
  REQUIRE(pairing.waiting() == 1);
}

TEST_CASE("two concurrent pairings both end up in clients.json", "[HTTP]") {
  TempDir dir;
  auto state = wolf_fixture_state();
  std::mutex clients_mutex;
  couchdogs::Pairing pairing(state, dir.path, clients_mutex, std::chrono::minutes(2), no_dns());

  // Client A is Wolf's captured certificate; B is one this test generated, so
  // both pairings write a different entry.
  auto key_b = x509::generate_key();
  auto cert_b = x509::get_cert_pem(x509::generate_x509(key_b));
  auto key_b_pem = x509::get_pkey_content(key_b);
  const std::string key_a = "1234@10.0.0.2";
  const std::string key_b_cache = "5678@10.0.0.3";

  std::optional<couchdogs::Pairing::Result> answer_a;
  std::optional<couchdogs::Pairing::Result> answer_b;
  pairing.begin({.cache_key = key_a,
                 .name = "client-a",
                 .client_ip = "10.0.0.2",
                 .client_cert = kClientCertHex,
                 .salt = kSalt},
                [&answer_a](couchdogs::Pairing::Result result) { answer_a = std::move(result); });
  pairing.begin({.cache_key = key_b_cache,
                 .name = "client-b",
                 .client_ip = "10.0.0.3",
                 .client_cert = crypto::str_to_hex(cert_b),
                 .salt = kSalt},
                [&answer_b](couchdogs::Pairing::Result result) { answer_b = std::move(result); });
  REQUIRE(pairing.waiting() == 2);
  // Each PIN names its own request (M6b Task 1): two devices typing the same PIN
  // at once used to have them swapped.
  const auto id_a = waiting_id(pairing, "10.0.0.2");
  const auto id_b = waiting_id(pairing, "10.0.0.3");
  REQUIRE_FALSE(id_a.empty());
  REQUIRE_FALSE(id_b.empty());
  REQUIRE(pairing.enter_pin(id_a, kPin) == couchdogs::PinResult::ok);
  REQUIRE(pairing.enter_pin(id_b, kPin) == couchdogs::PinResult::ok);
  REQUIRE(answer_a.has_value());
  REQUIRE(answer_b.has_value());

  // Phases 2 to 4 on two threads, so the two add_client calls overlap.
  std::thread first([&] { complete_pairing(pairing, key_a, kClientCertHex, {}, kSalt, kClientPairingSecret); });
  std::thread second([&] {
    complete_pairing(pairing, key_b_cache, crypto::str_to_hex(cert_b), key_b_pem, kSalt, {});
  });
  first.join();
  second.join();

  auto reloaded = couchdogs::load_state(dir.path);
  REQUIRE(reloaded.clients.size() == 2);
  REQUIRE(state.clients.size() == 2);
}

TEST_CASE("the PIN card's pick names the paired device (ADR 0029)", "[HTTP]") {
  TempDir dir;
  auto state = wolf_fixture_state();
  std::mutex clients_mutex;
  // The router knows this one: the card's default would be "handheld", so a test
  // can tell the pick from it.
  couchdogs::Pairing pairing(state, dir.path, clients_mutex, std::chrono::minutes(2), fixed_dns("handheld.lan"));

  // Client B is one this test generated, so two pairings write two entries and
  // the second can collide with the first one's name.
  auto key_b = x509::generate_key();
  auto cert_b = x509::get_cert_pem(x509::generate_x509(key_b));
  auto key_b_pem = x509::get_pkey_content(key_b);

  SECTION("a pick replaces the router's name, and a name in use gets a number") {
    const std::string key_a = "1234@10.0.0.2";
    const std::string key_b_cache = "5678@10.0.0.3";
    REQUIRE(begin_and_enter_pin(pairing, key_a, kClientCertHex, kSalt, kPin, "Phone").status == Status::ok);
    complete_pairing(pairing, key_a, kClientCertHex, {}, kSalt, kClientPairingSecret);

    std::optional<couchdogs::Pairing::Result> answer_b;
    pairing.begin({.cache_key = key_b_cache,
                   .name = "5678",
                   .client_ip = "10.0.0.3",
                   .client_cert = crypto::str_to_hex(cert_b),
                   .salt = kSalt},
                  [&answer_b](couchdogs::Pairing::Result result) { answer_b = std::move(result); });
    const auto id_b = waiting_id(pairing, "10.0.0.3");
    REQUIRE_FALSE(id_b.empty());
    REQUIRE(pairing.enter_pin(id_b, kPin, "Phone") == couchdogs::PinResult::ok);
    REQUIRE(answer_b.has_value());
    complete_pairing(pairing, key_b_cache, crypto::str_to_hex(cert_b), key_b_pem, kSalt, {});

    auto reloaded = couchdogs::load_state(dir.path);
    REQUIRE(reloaded.clients.size() == 2);
    REQUIRE(reloaded.clients[0].name == "Phone");
    REQUIRE(reloaded.clients[1].name == "Phone 2");
  }

  SECTION("no pick keeps the router's name") {
    REQUIRE(begin_and_enter_pin(pairing, "1234@10.0.0.2", kClientCertHex, kSalt).status == Status::ok);
    complete_pairing(pairing, "1234@10.0.0.2", kClientCertHex, {}, kSalt, kClientPairingSecret);
    REQUIRE(couchdogs::load_state(dir.path).clients.at(0).name == "handheld");
  }

  SECTION("a pick with nothing left in it keeps the router's name") {
    // A junk pick never fails a pairing the person already confirmed with a PIN.
    REQUIRE(begin_and_enter_pin(pairing, "1234@10.0.0.2", kClientCertHex, kSalt, kPin, " \x01 ").status ==
            Status::ok);
    complete_pairing(pairing, "1234@10.0.0.2", kClientCertHex, {}, kSalt, kClientPairingSecret);
    REQUIRE(couchdogs::load_state(dir.path).clients.at(0).name == "handheld");
  }
}

TEST_CASE("two pairings that picked the same name do not both keep it (ADR 0029)", "[HTTP]") {
  TempDir dir;
  auto state = wolf_fixture_state();
  std::mutex clients_mutex;
  couchdogs::Pairing pairing(state, dir.path, clients_mutex, std::chrono::minutes(2), no_dns());

  auto key_b = x509::generate_key();
  auto cert_b = x509::get_cert_pem(x509::generate_x509(key_b));
  auto key_b_pem = x509::get_pkey_content(key_b);
  const std::string key_a = "1234@10.0.0.2";
  const std::string key_b_cache = "5678@10.0.0.3";

  // Both PINs are entered before either device reaches phase 4, so both picks
  // saw a clients.json without the other one in it: "Phone" looked free twice.
  REQUIRE(begin_and_enter_pin(pairing, key_a, kClientCertHex, kSalt, kPin, "Phone").status == Status::ok);
  std::optional<couchdogs::Pairing::Result> answer_b;
  pairing.begin({.cache_key = key_b_cache,
                 .name = "5678",
                 .client_ip = "10.0.0.3",
                 .client_cert = crypto::str_to_hex(cert_b),
                 .salt = kSalt},
                [&answer_b](couchdogs::Pairing::Result result) { answer_b = std::move(result); });
  const auto id_b = waiting_id(pairing, "10.0.0.3");
  REQUIRE_FALSE(id_b.empty());
  REQUIRE(pairing.enter_pin(id_b, kPin, "Phone") == couchdogs::PinResult::ok);
  REQUIRE(answer_b.has_value());

  complete_pairing(pairing, key_a, kClientCertHex, {}, kSalt, kClientPairingSecret);
  complete_pairing(pairing, key_b_cache, crypto::str_to_hex(cert_b), key_b_pem, kSalt, {});

  // The second device is stored after the first, so it is the one that gets the
  // number: the file and the live list agree.
  auto reloaded = couchdogs::load_state(dir.path);
  REQUIRE(reloaded.clients.size() == 2);
  REQUIRE(reloaded.clients[0].name == "Phone");
  REQUIRE(reloaded.clients[1].name == "Phone 2");
  REQUIRE(state.clients.size() == 2);
  REQUIRE(state.clients[1].name == "Phone 2");
}

TEST_CASE("two waiting devices each get their own PIN", "[HTTP]") {
  TempDir dir;
  auto state = wolf_fixture_state();
  std::mutex clients_mutex;
  couchdogs::Pairing pairing(state, dir.path, clients_mutex, std::chrono::minutes(2), no_dns());

  std::optional<couchdogs::Pairing::Result> answer_a;
  std::optional<couchdogs::Pairing::Result> answer_b;
  pairing.begin({.cache_key = "1111@10.0.0.2",
                 .name = "1111",
                 .client_ip = "10.0.0.2",
                 .client_cert = kClientCertHex,
                 .salt = kSalt},
                [&answer_a](couchdogs::Pairing::Result result) { answer_a = std::move(result); });
  pairing.begin({.cache_key = "2222@10.0.0.3",
                 .name = "2222",
                 .client_ip = "10.0.0.3",
                 .client_cert = kClientCertHex,
                 .salt = kSalt},
                [&answer_b](couchdogs::Pairing::Result result) { answer_b = std::move(result); });
  REQUIRE(pairing.waiting() == 2);

  const auto id_a = waiting_id(pairing, "10.0.0.2");
  const auto id_b = waiting_id(pairing, "10.0.0.3");
  REQUIRE(id_a != id_b);

  // The PIN typed for the newer request answers that request only. Before ids,
  // the PIN always went to the oldest one, so two devices waiting at once had
  // their PINs swapped.
  REQUIRE(pairing.enter_pin(id_b, kPin) == couchdogs::PinResult::ok);
  REQUIRE(answer_b.has_value());
  REQUIRE_FALSE(answer_a.has_value());

  const auto left = pairing.list();
  REQUIRE(left.size() == 1);
  REQUIRE(left[0].id == id_a);

  REQUIRE(pairing.enter_pin(id_a, kPin) == couchdogs::PinResult::ok);
  REQUIRE(answer_a.has_value());
  REQUIRE(pairing.waiting() == 0);
}

TEST_CASE("list shows id, name and address", "[HTTP]") {
  TempDir dir;
  auto state = wolf_fixture_state();
  std::mutex clients_mutex;
  couchdogs::Pairing pairing(state, dir.path, clients_mutex, std::chrono::minutes(2), fixed_dns("handheld.lan"));

  std::optional<couchdogs::Pairing::Result> answer;
  pairing.begin({.cache_key = "1111@10.0.0.2",
                 .name = "1111",
                 .client_ip = "10.0.0.2",
                 .client_cert = kClientCertHex,
                 .salt = kSalt},
                [&answer](couchdogs::Pairing::Result result) { answer = std::move(result); });

  const auto waiting = pairing.list();
  REQUIRE(waiting.size() == 1);
  // 8 lowercase hex characters, and never Moonlight's uniqueid ("1111") or the
  // address: the id is the shell's handle, not something either side sent.
  REQUIRE(waiting[0].id.size() == 8);
  REQUIRE(waiting[0].id.find_first_not_of("0123456789abcdef") == std::string::npos);
  REQUIRE(waiting[0].id != "1111");
  REQUIRE(waiting[0].id != waiting[0].address);
  REQUIRE(waiting[0].name == "handheld");
  REQUIRE(waiting[0].address == "10.0.0.2");
  REQUIRE(waiting[0].waiting_s >= 0);
  REQUIRE(waiting[0].waiting_s < 5);
}

TEST_CASE("enter_pin refuses an unknown id and a PIN that is not four digits", "[HTTP]") {
  TempDir dir;
  auto state = wolf_fixture_state();
  std::mutex clients_mutex;
  couchdogs::Pairing pairing(state, dir.path, clients_mutex, std::chrono::minutes(2), no_dns());

  std::optional<couchdogs::Pairing::Result> answer;
  pairing.begin({.cache_key = "1111@10.0.0.2",
                 .name = "1111",
                 .client_ip = "10.0.0.2",
                 .client_cert = kClientCertHex,
                 .salt = kSalt},
                [&answer](couchdogs::Pairing::Result result) { answer = std::move(result); });
  const auto id = waiting_id(pairing, "10.0.0.2");
  REQUIRE_FALSE(id.empty());

  SECTION("an id nobody is waiting under") {
    // The device gave up and the TV's card is stale: nothing is answered and the
    // waiting device keeps waiting.
    REQUIRE(pairing.enter_pin("deadbeef", kPin) == couchdogs::PinResult::no_such_request);
    REQUIRE_FALSE(answer.has_value());
    REQUIRE(pairing.waiting() == 1);
  }

  SECTION("a PIN Moonlight could not have shown") {
    for (const std::string &pin : {std::string(""), std::string("123"), std::string("12345"), std::string("abcd"),
                                   std::string("12a4"), std::string(" 123")}) {
      INFO("pin: " << pin);
      REQUIRE(pairing.enter_pin(id, pin) == couchdogs::PinResult::bad_pin);
    }
    REQUIRE_FALSE(answer.has_value());
    REQUIRE(pairing.waiting() == 1);
  }

  SECTION("four digits are the PIN") {
    REQUIRE(pairing.enter_pin(id, "0000") == couchdogs::PinResult::ok);
    REQUIRE(answer.has_value());
  }
}

TEST_CASE("device_name is the first label of the reverse name", "[HTTP]") {
  using couchdogs::device_name;

  // Every Moonlight client sends the same uniqueid and devicename, so the name
  // the household reads has to come from the address: the DHCP name the home
  // router hands out, as its reverse lookup reports it.
  REQUIRE(device_name("10.0.0.2", fixed_dns("handheld.lan")) == "handheld");
  REQUIRE(device_name("10.0.0.2", fixed_dns("handheld")) == "handheld");
  REQUIRE(device_name("10.0.0.2", fixed_dns("handheld.lan.")) == "handheld");

  // No answer, an empty answer, or an answer that is only a dot: the fallback,
  // which says where the device is instead of naming it wrongly.
  REQUIRE(device_name("10.0.0.2", no_dns()) == "Device at 10.0.0.2");
  REQUIRE(device_name("10.0.0.2", fixed_dns("")) == "Device at 10.0.0.2");
  REQUIRE(device_name("10.0.0.2", fixed_dns(".")) == "Device at 10.0.0.2");

  SECTION("a resolver that hangs does not hold the pairing") {
    // A broken or unresponsive resolver on the LAN must cost the name, never the
    // PIN card: the lookup has a deadline of its own.
    const auto started = std::chrono::steady_clock::now();
    const auto name = device_name("10.0.0.2", [](const std::string &) -> std::optional<std::string> {
      std::this_thread::sleep_for(3s);
      return std::string("slow.lan");
    });
    const auto elapsed = std::chrono::steady_clock::now() - started;
    REQUIRE(name == "Device at 10.0.0.2");
    REQUIRE(elapsed < couchdogs::kNameLookupTimeout + 1500ms);
  }
}

TEST_CASE("POST /pin without an id needs exactly one waiting device", "[HTTP]") {
  TestServer server;
  auto client = make_client(server.dir.path, nullptr, "phone");
  server.start();
  const auto port = server.http->http_port();

  // One device asks to pair over HTTP and waits for its PIN.
  Reply first_pair;
  std::thread waiting([&] {
    first_pair = http_get(
        port, "/pair?uniqueid=1111&salt=" + std::string(kSalt) + "&clientcert=" + crypto::str_to_hex(client.pem));
  });

  // A second one from its own address. It is begun here rather than over HTTP
  // because a repeat from one address is the same device re-asking to the pairing
  // (Pairing::begin), and two household devices have two addresses anyway; this
  // case is about the endpoint's rule, not about how a request arrives.
  auto &pairing = server.http->pairing();
  std::optional<couchdogs::Pairing::Result> second_answer;
  pairing.begin({.cache_key = "2222@10.0.0.2",
                 .name = "2222",
                 .client_ip = "10.0.0.2",
                 .client_cert = kClientCertHex,
                 .salt = kSalt},
                [&second_answer](couchdogs::Pairing::Result result) { second_answer = std::move(result); });

  for (int attempt = 0; attempt < 200 && pairing.waiting() < 2; ++attempt) {
    std::this_thread::sleep_for(std::chrono::milliseconds(10));
  }
  const auto both_waiting = pairing.waiting() == 2;

  // With two devices waiting, a PIN with no id is ambiguous: it is refused and
  // neither device is answered. Scripts get the same rule as the TV.
  const auto ambiguous = http_post(port, "/pin", R"({"pin":"7284"})");

  // Named, each PIN reaches its own device.
  std::string id_lan;
  std::string id_loopback;
  for (const auto &pending : pairing.list()) {
    if (pending.address == "10.0.0.2") {
      id_lan = pending.id;
    } else {
      id_loopback = pending.id;
    }
  }
  const auto named = http_post(port, "/pin", R"({"id":")" + id_lan + R"(","pin":"7284"})");
  const auto named_again = http_post(port, "/pin", R"({"id":")" + id_loopback + R"(","pin":"7284"})");

  waiting.join();

  REQUIRE(both_waiting);
  REQUIRE(ambiguous.status == 400);
  REQUIRE(ambiguous.body.find("several devices are waiting: type the PIN on a home screen or the LAN page") != std::string::npos);
  REQUIRE(named.status == 200);
  REQUIRE(named_again.status == 200);
  REQUIRE(second_answer.has_value());
  REQUIRE(first_pair.status == 200);
}

TEST_CASE("/unpair drops only the waiting request from that address", "[HTTP]") {
  TestServer server;
  server.start();
  const auto port = server.http->http_port();
  auto &pairing = server.http->pairing();

  // One device waits from the loopback (the address /unpair below comes from),
  // one from the LAN.
  std::optional<couchdogs::Pairing::Result> from_loopback;
  std::optional<couchdogs::Pairing::Result> from_lan;
  pairing.begin({.cache_key = "1111@127.0.0.1",
                 .name = "1111",
                 .client_ip = "127.0.0.1",
                 .client_cert = kClientCertHex,
                 .salt = kSalt},
                [&from_loopback](couchdogs::Pairing::Result result) { from_loopback = std::move(result); });
  pairing.begin({.cache_key = "2222@10.0.0.2",
                 .name = "2222",
                 .client_ip = "10.0.0.2",
                 .client_cert = kClientCertHex,
                 .salt = kSalt},
                [&from_lan](couchdogs::Pairing::Result result) { from_lan = std::move(result); });
  REQUIRE(pairing.waiting() == 2);

  // Moonlight calls this when the player cancels pairing on the device: the wait
  // goes at once instead of holding the TV's card for the rest of the timeout.
  // The parked phase-1 connection is answered, so it is not left hanging.
  auto reply = http_get(port, "/unpair?uniqueid=0123456789ABCDEF");
  REQUIRE(reply.status == 200);
  REQUIRE(xml_value(reply.body, "root.<xmlattr>.status_code") == "200");

  const auto left = pairing.list();
  REQUIRE(left.size() == 1);
  REQUIRE(left[0].address == "10.0.0.2");
  REQUIRE(from_loopback.has_value());
  REQUIRE(from_loopback->status == Status::bad_request);
  REQUIRE_FALSE(from_lan.has_value());

  // Wolf's client sends uniqueid on every request; without one this is refused
  // and nothing is dropped.
  REQUIRE(http_get(port, "/unpair").status == 400);
  REQUIRE(pairing.waiting() == 1);
}

TEST_CASE("/unpair also drops an attempt that got past the PIN", "[HTTP]") {
  TestServer server;
  server.start();
  const auto port = server.http->http_port();
  auto &pairing = server.http->pairing();

  // Phase 1 answered from the loopback, then the device gave up.
  std::optional<couchdogs::Pairing::Result> answer;
  pairing.begin({.cache_key = "1111@127.0.0.1",
                 .name = "1111",
                 .client_ip = "127.0.0.1",
                 .client_cert = kClientCertHex,
                 .salt = kSalt},
                [&answer](couchdogs::Pairing::Result result) { answer = std::move(result); });
  REQUIRE(pairing.enter_pin(waiting_id(pairing, "127.0.0.1"), kPin, {}) == couchdogs::PinResult::ok);
  REQUIRE(answer.has_value());
  REQUIRE(answer->status == Status::ok);

  REQUIRE(http_get(port, "/unpair?uniqueid=0123456789ABCDEF").status == 200);
  // The half-done attempt is gone: the next try is a plain new one, not a
  // restart of something left behind.
  StderrCapture capture;
  pairing.begin({.cache_key = "1111@127.0.0.1",
                 .name = "1111",
                 .client_ip = "127.0.0.1",
                 .client_cert = kClientCertHex,
                 .salt = kSalt},
                [](couchdogs::Pairing::Result) {});
  REQUIRE(pairing.waiting() == 1);
  const auto line = capture.text();
  INFO(line);
  CHECK_THAT(line, !ContainsSubstring("starting over"));
}

TEST_CASE("/unpair never removes a paired client", "[HTTP]") {
  TestServer server;
  auto client = server.pair("phone");
  server.start();

  // Wolf unpaired the client here. Ours must not: this endpoint answers anyone on
  // the LAN, so a request naming a device must never take its pairing away (only
  // an explicit action on the server may, later).
  auto reply = http_get(server.http->http_port(), "/unpair?uniqueid=0123456789ABCDEF");

  REQUIRE(reply.status == 200);
  const auto reloaded = couchdogs::load_state(server.dir.path);
  REQUIRE(reloaded.clients.size() == 1);
  REQUIRE(reloaded.clients[0].pem == client.pem);
  // The paired client still gets in over HTTPS.
  REQUIRE(https_get(server.http->https_port(), "/applist", client).status == 200);
}

TEST_CASE("POST /pin accepts only the loopback address", "[HTTP]") {
  REQUIRE(couchdogs::is_loopback("127.0.0.1"));
  REQUIRE(couchdogs::is_loopback("::1"));
  REQUIRE(couchdogs::is_loopback("::ffff:127.0.0.1"));
  REQUIRE_FALSE(couchdogs::is_loopback("198.51.100.10"));
  REQUIRE_FALSE(couchdogs::is_loopback("10.0.0.2"));
  REQUIRE_FALSE(couchdogs::is_loopback(""));

  TestServer server;
  server.start();
  const auto port = server.http->http_port();

  // From loopback the PIN is accepted as far as the endpoint goes: nothing is
  // waiting for one, so 400, never 403.
  auto local = http_post(port, "/pin", R"({"pin":"7284"})");
  REQUIRE(local.status == 400);

  auto address = non_loopback_address();
  if (!address) {
    SUCCEED("no non-loopback address on this machine to test from");
    return;
  }
  auto remote = http_post_to(*address, port, "/pin", R"({"pin":"7284"})");
  REQUIRE(remote.status == 403);
}

TEST_CASE("POST /pin pairs a waiting device over HTTP", "[HTTP]") {
  TestServer server;
  // A certificate this test owns, not paired yet: pairing is how a device gets
  // into the list, so the server knows nothing about it.
  auto client = make_client(server.dir.path, nullptr, "phone");
  server.start();
  const auto port = server.http->http_port();
  const std::string device = "uniqueid=1234&salt=" + std::string(kSalt);

  // Phase 1 blocks on the PIN, which arrives on a second connection: that is
  // why the HTTP server must not sit in the pairing request.
  Reply phase_1;
  std::thread waiting([&] {
    phase_1 = http_get(port, "/pair?" + device + "&clientcert=" + crypto::str_to_hex(client.pem));
  });

  // The request appears a moment after the client connects; retry the PIN until
  // it is taken (bounded, so a broken server fails instead of hanging).
  Reply pin;
  for (int attempt = 0; attempt < 100; ++attempt) {
    pin = http_post(port, "/pin", R"({"pin":"7284"})");
    if (pin.status == 200) {
      break;
    }
    std::this_thread::sleep_for(std::chrono::milliseconds(20));
  }
  REQUIRE(pin.status == 200);
  waiting.join();

  REQUIRE(phase_1.status == 200);
  REQUIRE(xml_value(phase_1.body, "root.plaincert") == crypto::str_to_hex(server.state.cert_pem));

  // Phases 2 to 4 over HTTP, the way Moonlight drives them.
  auto aes_key = moonlight::pair::gen_aes_key(kSalt, kPin);
  auto phase_2 = http_get(port, "/pair?" + device + "&clientchallenge=" + kClientChallenge);
  REQUIRE(phase_2.status == 200);

  std::string client_secret;
  const auto pairing_secret = make_pairing_secret(client.key_pem, &client_secret);
  auto phase_3 = http_get(port,
                          "/pair?" + device + "&serverchallengeresp=" +
                              server_challengeresp(aes_key,
                                                   xml_value(phase_2.body, "root.challengeresponse"),
                                                   client.pem,
                                                   client_secret));
  REQUIRE(phase_3.status == 200);

  auto phase_4 = http_get(port, "/pair?" + device + "&clientpairingsecret=" + pairing_secret);
  REQUIRE(phase_4.status == 200);
  REQUIRE(xml_value(phase_4.body, "root.paired") == "1");

  // The device is paired for the next start, and HTTPS accepts it right away.
  auto reloaded = couchdogs::load_state(server.dir.path);
  REQUIRE(reloaded.clients.size() == 1);
  REQUIRE(reloaded.clients[0].pem == client.pem);
  REQUIRE(https_get(server.http->https_port(), "/applist", client).status == 200);
}
