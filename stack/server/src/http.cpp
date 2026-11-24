// Couchdogs' Moonlight endpoints (M6a Task 3). See http.hpp for what they are
// and what changed from Wolf.
//
// Adapted from Wolf (games-on-whales/wolf, MIT) src/moonlight-server/rest/
// endpoints.hpp, servers.cpp and custom-https.cpp at dfbcda0; changes: one app,
// clients from Task 2's state directory, x509::is_paired instead of Wolf's config
// lookup, the PIN from POST /pin on loopback instead of an HTML page plus event
// bus, the RTSP url comes from the Sessions layer, and requests are validated
// (Wolf dereferenced optional headers and std::stoi'd client input directly).

#include <http.hpp>

#include <algorithm>
#include <array>
#include <boost/asio/ssl.hpp>
#include <cctype>
#include <charconv>
#include <condition_variable>
#include <crypto/crypto.hpp>
#include <cstdint>
#include <cstring>
#include <format>
#include <helpers/logger.hpp>
#include <netdb.h>
#include <openssl/ssl.h>
#include <openssl/x509.h>
#include <random>
#include <rtsp.hpp>
#include <server_http.hpp>
#include <sstream>
#include <stdexcept>
#include <string_view>
#include <sys/socket.h>
#include <thread>
#include <utility>

#include <boost/json.hpp>
#include <boost/property_tree/xml_parser.hpp>

#include <brand/icon.include.hpp>

namespace pt = boost::property_tree;

// ---------------------------------------------------------------------------
// The TLS server: Wolf's fork of Simple-Web-Server's HTTPS server.
// ---------------------------------------------------------------------------

namespace SimpleWeb {

using HTTPS = asio::ssl::stream<asio::ip::tcp::socket>;

/// Adapted from Wolf (games-on-whales/wolf, MIT) src/moonlight-server/rest/
/// custom-https.cpp at dfbcda0; changes: the bound port is kept for tests and
/// logs, the session id context is always set (Wolf's flag never was), OpenSSL
/// 3's SSL_get1_peer_certificate, and Wolf's "stream truncated" log line is gone
/// (dropped connections are normal with Moonlight clients).
///
/// Simple-Web-Server would refuse the handshake when a client certificate does
/// not verify. Moonlight clients are self-signed, so there is nothing to verify
/// against: the certificate is accepted here and each endpoint checks whether it
/// is one we paired with (x509::is_paired), which lets the client get the 401 it
/// understands instead of a TLS error. Pairing itself runs over the plain port.
template <> class Server<HTTPS> : public ServerBase<HTTPS> {
public:
  Server(const std::string &certification_file, const std::string &private_key_file)
      : ServerBase<HTTPS>::ServerBase(443), context(asio::ssl::context::tls_server) {
    context.use_certificate_chain_file(certification_file);
    context.use_private_key_file(private_key_file, asio::ssl::context::pem);
    context.set_verify_mode(asio::ssl::verify_peer | asio::ssl::verify_fail_if_no_peer_cert |
                            asio::ssl::verify_client_once);
    context.set_verify_callback([](int /*verified*/, asio::ssl::verify_context & /*context*/) {
      // A connection has to exist to answer 401, so never fail here.
      return 1;
    });

    this->on_error = [](std::shared_ptr<typename ServerBase<HTTPS>::Request> /*request*/, const error_code &error) {
      logs::log(logs::debug, "HTTPS connection ended: {}", error.message());
    };
  }

  /// The port the acceptor actually bound (config.port may have been 0).
  unsigned short bound_port() const { return bound_port_; }

  /// The certificate the client presented, or null when it presented none.
  static x509::x509_ptr get_client_cert(const std::shared_ptr<typename ServerBase<HTTPS>::Request> &request) {
    auto connection = request->connection.lock();
    if (!connection) {
      return {};
    }
    return {SSL_get1_peer_certificate(connection->socket->native_handle()), ::X509_free};
  }

protected:
  asio::ssl::context context;

  void after_bind() override {
    bound_port_ = acceptor->local_endpoint().port();
    // Requiring a client certificate and then resuming a TLS session needs a
    // session id context, or OpenSSL aborts the resumed handshake.
    auto session_id_context = std::to_string(bound_port_) + ':';
    session_id_context.append(config.address.rbegin(), config.address.rend());
    SSL_CTX_set_session_id_context(context.native_handle(),
                                   reinterpret_cast<const unsigned char *>(session_id_context.data()),
                                   static_cast<unsigned int>(
                                       std::min<std::size_t>(session_id_context.size(), SSL_MAX_SSL_SESSION_ID_LENGTH)));
  }

  // Wolf's accept loop, unmodified except for the on_error line above.
  void accept() override {
    auto connection = create_connection(*io_service, context);

    acceptor->async_accept(connection->socket->lowest_layer(), [this, connection](const error_code &ec) {
      auto lock = connection->handler_runner->continue_lock();
      if (!lock)
        return;

      if (ec != error::operation_aborted)
        this->accept();

      auto session = std::make_shared<Session>(config.max_request_streambuf_size, connection);

      if (!ec) {
        asio::ip::tcp::no_delay option(true);
        error_code ignored;
        session->connection->socket->lowest_layer().set_option(option, ignored);

        session->connection->set_timeout(config.timeout_request);
        session->connection->socket->async_handshake(asio::ssl::stream_base::server, [this, session](const error_code &ec) {
          session->connection->cancel_timeout();
          auto lock = session->connection->handler_runner->continue_lock();
          if (!lock)
            return;
          if (!ec)
            this->read(session);
          else if (this->on_error)
            this->on_error(session->request, ec);
        });
      } else if (this->on_error) {
        this->on_error(session->request, ec);
      }
    });
  }

private:
  unsigned short bound_port_ = 0;
};

} // namespace SimpleWeb

namespace couchdogs {
namespace {

using XML = moonlight::XML;
using SimpleWeb::CaseInsensitiveMultimap;

/// The only app: a launch means "this device's screen", and a device has one
/// screen (Task 8). Moonlight caches an app's picture by app id for good, so
/// the id goes up when the picture changes (2: the 3:4 box art, the square
/// icon came out squashed).
constexpr std::string_view kAppTitle = "Couchdogs";
constexpr std::string_view kAppId = "2";
constexpr int kAppIdNumber = 2;

// A screen is 1080p; 720p is offered because the encoder scales to whatever the
// client picks (ADR 0015: the scale_vaapi filter). AV1 is never advertised.
const immer::array<moonlight::DisplayMode> &display_modes() {
  static const immer::array<moonlight::DisplayMode> modes{{1920, 1080, 60}, {1280, 720, 60}};
  return modes;
}

// --- request and response plumbing ------------------------------------------

template <class T>
std::string peer_address(const std::shared_ptr<typename SimpleWeb::ServerBase<T>::Request> &request) {
  return request->remote_endpoint().address().to_string();
}

template <class T>
std::string local_address(const std::shared_ptr<typename SimpleWeb::ServerBase<T>::Request> &request) {
  return request->local_endpoint().address().to_string();
}

std::optional<std::string> get_header(const CaseInsensitiveMultimap &headers, const std::string &key) {
  auto it = headers.find(key);
  if (it == headers.end()) {
    return std::nullopt;
  }
  return it->second;
}

std::string xml_to_str(const XML &xml) {
  std::ostringstream data;
  pt::write_xml(data, xml);
  return data.str();
}

template <class T>
void send(typename SimpleWeb::ServerBase<T>::Response &response,
          Status status,
          const std::string &body,
          std::string_view content_type = "text/xml") {
  CaseInsensitiveMultimap headers;
  headers.emplace("Content-Type", content_type);
  response.write(static_cast<SimpleWeb::StatusCode>(static_cast<int>(status)), body, headers);
  response.close_connection_after_response = true;
}

template <class T>
void send_xml(std::shared_ptr<typename SimpleWeb::ServerBase<T>::Response> response, Status status, const XML &xml) {
  send<T>(*response, status, xml_to_str(xml));
}

/// Moonlight's pairing failure body (Wolf's fail_pair): the client reads
/// root.paired, the message helps when reading a packet capture.
XML fail_pair(const std::string &message) {
  // The messages are fixed strings: no certificate, PIN or key ever goes here.
  logs::log(logs::warning, "pairing: {}", message);
  XML xml;
  xml.put("root.paired", 0);
  xml.put("root.<xmlattr>.status_code", 400);
  xml.put("root.<xmlattr>.status_message", message);
  return xml;
}

/// Moonlight hex-encodes every pairing value. crypto::hex_to_str assumes whole
/// bytes and walks the string backwards, so anything else is refused here rather
/// than letting it read out of bounds.
bool is_hex(std::string_view value) {
  if (value.size() % 2 != 0) {
    return false;
  }
  return std::all_of(value.begin(), value.end(), [](unsigned char c) { return std::isxdigit(c) != 0; });
}

bool parse_int(std::string_view text, int *out) {
  auto [end, error] = std::from_chars(text.data(), text.data() + text.size(), *out);
  return error == std::errc() && end == text.data() + text.size();
}

/// Moonlight's PIN: exactly four digits. The shell's backend checks the same
/// before it forwards one (M6b).
bool is_pin(std::string_view pin) {
  return pin.size() == 4 &&
         std::all_of(pin.begin(), pin.end(), [](unsigned char c) { return c >= '0' && c <= '9'; });
}

/// A MAC address Moonlight can show and wake the host with. The server has no
/// single interface to ask, so derive a stable locally administered one from the
/// host's unique id: same host, same address.
std::string local_mac(const std::string &uniqueid) {
  const auto digest = crypto::sha256(uniqueid);
  std::string mac;
  for (std::size_t i = 0; i < 12; i += 2) {
    if (!mac.empty()) {
      mac.push_back(':');
    }
    mac += digest.substr(i, 2);
  }
  mac[0] = '0'; // 02:.. locally administered, rather than claiming a vendor
  mac[1] = '2';
  return mac;
}

/// The launch answer (Wolf's launch_success): the url comes from the Sessions
/// layer, which owns the RTSP address.
XML launch_answer(const std::string &rtsp_url, bool resume) {
  XML xml;
  xml.put("root.<xmlattr>.status_code", 200);
  xml.put("root.sessionUrl0", rtsp_url);
  xml.put("root.gamesession", 1);
  // Moonlight Android fails a /resume whose answer has no <resume> ("missing
  // resume"), and it resumes whenever serverinfo says this device's launch is
  // still there. Sunshine and Wolf both send it.
  if (resume) {
    xml.put("root.resume", 1);
  }
  return xml;
}

XML not_found_answer() {
  XML xml;
  xml.put("root.<xmlattr>.status_code", 404);
  return xml;
}

XML unauthorized(const std::string &path) {
  XML xml;
  xml.put("root.<xmlattr>.status_code", 401);
  xml.put("root.<xmlattr>.query", path);
  xml.put("root.<xmlattr>.status_message", "The client is not authorized. Certificate verification failed.");
  return xml;
}

/// The one app Moonlight lists. Its icon is the brand PNG baked into the binary
/// (brand/icon.include.hpp), so there is no per-app icon path to carry.
immer::vector<moonlight::App> app_list() {
  return immer::vector<moonlight::App>{
      moonlight::App{.title = std::string(kAppTitle),
                     .id = std::string(kAppId),
                     .support_hdr = false,
                     .icon_png_path = std::nullopt}};
}

/// Simple-Web-Server's plain HTTP server, with the port it actually bound.
class HttpServer final : public SimpleWeb::Server<SimpleWeb::HTTP> {
public:
  explicit HttpServer(unsigned short port) { config.port = port; }

  unsigned short bound_port() const { return bound_port_; }

protected:
  void after_bind() override { bound_port_ = acceptor->local_endpoint().port(); }

private:
  unsigned short bound_port_ = 0;
};

} // namespace

// --- POST /pin's loopback rule ---------------------------------------------

bool is_loopback(const std::string &address) {
  // "::ffff:127.0.0.1" is what a v6 socket reports for a v4 loopback peer.
  return address == "127.0.0.1" || address == "::1" || address == "::ffff:127.0.0.1";
}

// --- device names ------------------------------------------------------------

std::optional<std::string> reverse_dns(const std::string &address) {
  sockaddr_storage storage{};
  socklen_t length = 0;
  if (address.find(':') != std::string::npos) {
    sockaddr_in6 v6{};
    v6.sin6_family = AF_INET6;
    if (::inet_pton(AF_INET6, address.c_str(), &v6.sin6_addr) != 1) {
      return std::nullopt;
    }
    std::memcpy(&storage, &v6, sizeof(v6));
    length = sizeof(v6);
  } else {
    sockaddr_in v4{};
    v4.sin_family = AF_INET;
    if (::inet_pton(AF_INET, address.c_str(), &v4.sin_addr) != 1) {
      return std::nullopt;
    }
    std::memcpy(&storage, &v4, sizeof(v4));
    length = sizeof(v4);
  }

  std::array<char, NI_MAXHOST> host{};
  // NI_NAMEREQD: with no PTR record this fails instead of handing the address
  // back as if it were a name (the caller has a better fallback for that).
  if (::getnameinfo(reinterpret_cast<const sockaddr *>(&storage),
                    length,
                    host.data(),
                    static_cast<socklen_t>(host.size()),
                    nullptr,
                    0,
                    NI_NAMEREQD) != 0) {
    return std::nullopt;
  }
  return std::string(host.data());
}

std::string device_name(const std::string &address, const NameResolver &resolver) {
  const auto fallback = address.empty() ? std::string("Device") : std::format("Device at {}", address);
  if (address.empty() || !resolver) {
    return fallback;
  }

  // The lookup runs on its own thread with a deadline: getnameinfo blocks until
  // a DNS server answers or times out, which is minutes on an unreachable one,
  // and the device's PIN card must not wait for it. The thread is left behind if
  // it loses the race; it holds only its own shared state, and returns on its own.
  struct Lookup {
    std::mutex mutex;
    std::condition_variable done;
    std::optional<std::string> name;
    bool answered = false;
  };
  auto lookup = std::make_shared<Lookup>();
  std::thread([lookup, resolver = resolver, address] {
    std::optional<std::string> name;
    try {
      name = resolver(address);
    } catch (const std::exception &) {
      name = std::nullopt; // a resolver never costs the pairing
    }
    {
      std::lock_guard lock(lookup->mutex);
      lookup->name = std::move(name);
      lookup->answered = true;
    }
    lookup->done.notify_all();
  }).detach();

  std::optional<std::string> name;
  {
    std::unique_lock lock(lookup->mutex);
    lookup->done.wait_for(lock, kNameLookupTimeout, [&lookup] { return lookup->answered; });
    if (lookup->answered) {
      name = lookup->name;
    }
  }
  if (!name) {
    return fallback;
  }

  // "handheld.lan" (or "handheld.lan.", as some resolvers answer) is the
  // handheld; a name long enough to break a TV card is cut rather than shown.
  auto label = name->substr(0, name->find('.'));
  if (label.empty()) {
    return fallback;
  }
  if (label.size() > 64) {
    label.resize(64);
  }
  return label;
}

// --- pairing ----------------------------------------------------------------

Pairing::Pairing(State &state,
                 std::filesystem::path state_dir,
                 std::mutex &clients_mutex,
                 std::chrono::milliseconds pin_timeout,
                 NameResolver resolver)
    : state_(state), state_dir_(std::move(state_dir)), clients_mutex_(clients_mutex), pin_timeout_(pin_timeout),
      resolver_(std::move(resolver)) {}

std::vector<Pairing::Pending> Pairing::take_expired() {
  std::vector<Pending> expired;
  const auto now = std::chrono::steady_clock::now();
  for (auto it = pending_.begin(); it != pending_.end();) {
    if (now - it->started < pin_timeout_) {
      ++it;
      continue;
    }
    expired.push_back(std::move(*it));
    it = pending_.erase(it);
  }
  return expired;
}

void Pairing::answer_expired(std::vector<Pending> &expired) {
  for (auto &old : expired) {
    logs::log(logs::info, "pairing: no PIN in time for the device at {}", old.request.client_ip);
    old.reply({Status::bad_request, fail_pair("No PIN was entered in time")});
  }
}

std::size_t Pairing::expire() {
  std::vector<Pending> expired;
  {
    std::lock_guard lock(mutex_);
    expired = take_expired();
  }
  answer_expired(expired);
  return expired.size();
}

std::string Pairing::new_id() const {
  static std::random_device random;
  std::uniform_int_distribution<std::uint32_t> distribution;
  for (int attempt = 0; attempt < 64; ++attempt) {
    auto id = std::format("{:08x}", distribution(random));
    const bool taken = std::any_of(pending_.begin(), pending_.end(), [&id](const Pending &other) {
      return other.id == id;
    });
    if (!taken) {
      return id;
    }
  }
  // 32 random bits against a handful of waiting requests does not clash 64 times
  // in a row; the clock is here so a broken random_device cannot hang a pairing.
  return std::format("{:08x}",
                     static_cast<std::uint32_t>(std::chrono::steady_clock::now().time_since_epoch().count()));
}

void Pairing::begin(const Request &request, std::function<void(Result)> reply) {
  // The name comes from reverse DNS, which may block for a while: it is resolved
  // before the lock is taken, and a failure is the fallback name, never an error.
  Request resolved = request;
  resolved.name = device_name(request.client_ip, resolver_);

  std::vector<Pending> expired;
  std::vector<Pending> superseded;
  {
    std::lock_guard lock(mutex_);
    expired = take_expired();

    if (auto stale = cache_.find(request.cache_key); stale != cache_.end()) {
      // Wolf refused this as out of order, but a client asking for the server
      // certificate again is retrying: its earlier attempt died after the PIN
      // (Moonlight Android loses that connection when the person switches apps
      // to type the PIN, and it does not unpair then). Refusing left every
      // later tap on Pair a 400 for as long as the entry lived. The half-done
      // attempt is dropped and this one waits for a new PIN like any other;
      // nothing of the old attempt is reused, so a retry gains no access.
      logs::log(logs::info,
                "pairing: the device at {} never finished its last attempt (stopped after step {}); starting over",
                request.client_ip,
                stale->second.last_phase);
      cache_.erase(stale);
    }
    {
      // A device that asks to pair again replaces its dangling request instead of
      // leaving it waiting for a PIN that is now meant for someone else.
      for (auto it = pending_.begin(); it != pending_.end();) {
        if (it->request.cache_key != request.cache_key && it->request.client_ip != request.client_ip) {
          ++it;
          continue;
        }
        superseded.push_back(std::move(*it));
        it = pending_.erase(it);
      }
      pending_.push_back(Pending{.id = new_id(),
                                 .request = std::move(resolved),
                                 .reply = std::move(reply),
                                 .started = std::chrono::steady_clock::now()});
    }
  }

  // Answer outside the lock: writing to those connections is not pairing state.
  answer_expired(expired);
  for (auto &old : superseded) {
    old.reply({Status::bad_request, fail_pair("Superseded by a newer pair request")});
  }
  logs::log(logs::info, "pairing: waiting for the PIN for a device at {}", request.client_ip);
}

std::vector<Pairing::Waiting> Pairing::list() const {
  std::lock_guard lock(mutex_);
  const auto now = std::chrono::steady_clock::now();
  std::vector<Waiting> waiting;
  waiting.reserve(pending_.size());
  for (const auto &pending : pending_) {
    const auto age = now - pending.started;
    if (age >= pin_timeout_) {
      continue; // expired: Http's expiry tick answers it within a second
    }
    waiting.push_back(Waiting{.id = pending.id,
                              .name = pending.request.name,
                              .address = pending.request.client_ip,
                              .waiting_s = static_cast<int>(
                                  std::chrono::duration_cast<std::chrono::seconds>(age).count())});
  }
  return waiting;
}

PinResult Pairing::enter_pin(const std::string &id, const std::string &pin, const std::string &name) {
  if (!is_pin(pin)) {
    return PinResult::bad_pin;
  }

  std::vector<Pending> expired;
  std::optional<Pending> next;
  std::optional<Result> answer;
  {
    std::lock_guard lock(mutex_);
    expired = take_expired();
    const auto matching = std::find_if(pending_.begin(), pending_.end(), [&id](const Pending &pending) {
      return pending.id == id;
    });
    if (matching != pending_.end()) {
      next = std::move(*matching);
      pending_.erase(matching);
      // The answer it computed comes back with the request, so the reply below
      // happens outside the lock.
      answer = finish_phase1(next->request, pin, name);
    }
  }

  answer_expired(expired);
  if (!next || !answer) {
    return PinResult::no_such_request;
  }
  next->reply(*answer);
  return PinResult::ok;
}

std::vector<Paired> Pairing::devices() const {
  std::vector<Paired> paired;
  std::lock_guard clients_lock(clients_mutex_);
  paired.reserve(state_.clients.size());
  for (const auto &client : state_.clients) {
    try {
      paired.push_back(Paired{.id = device_id(client.pem), .name = client.name});
    } catch (const std::runtime_error &) {
      // A record whose certificate does not parse is not a device anybody can
      // rename or forget: it authorises nobody either.
    }
  }
  std::sort(paired.begin(), paired.end(), [](const Paired &left, const Paired &right) {
    auto lower = [](std::string text) {
      for (auto &c : text) {
        c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
      }
      return text;
    };
    return lower(left.name) < lower(right.name);
  });
  return paired;
}

RenameResult Pairing::rename(const std::string &id, const std::string &name) {
  const auto cleaned = clean_device_name(name);
  if (cleaned.empty()) {
    return RenameResult::bad_name;
  }

  std::lock_guard clients_lock(clients_mutex_);
  // A copy, saved before it becomes the live list: save_clients can throw
  // (a full disk), and a rename that failed to save must not be live until the
  // next restart (the socket would say "could not save it" about a change that
  // happened).
  auto clients = state_.clients;
  for (auto &client : clients) {
    std::string found;
    try {
      found = device_id(client.pem);
    } catch (const std::runtime_error &) {
      continue;
    }
    if (found != id) {
      continue;
    }
    // Its own name is not a clash: a device renamed to what it is called now
    // keeps it, and two "Phone"s become "Phone" and "Phone 2".
    client.name = unique_device_name(clients, cleaned, client.pem);
    save_clients(state_dir_, clients);
    state_.clients = std::move(clients);
    logs::log(logs::info, "pairing: renamed the device {}", found);
    return RenameResult::ok;
  }
  return RenameResult::no_such_device;
}

bool Pairing::forget(const std::string &id) {
  std::lock_guard clients_lock(clients_mutex_);
  // Saved first, then live: a forget that could not be saved must not take
  // effect until the next restart, or the device is gone until the file says
  // otherwise (the socket answers "could not save it").
  auto clients = state_.clients;
  for (auto it = clients.begin(); it != clients.end(); ++it) {
    std::string found;
    try {
      found = device_id(it->pem);
    } catch (const std::runtime_error &) {
      continue;
    }
    if (found != id) {
      continue;
    }
    clients.erase(it);
    save_clients(state_dir_, clients);
    state_.clients = std::move(clients);
    // The id, never the name beside a certificate: a name is user content.
    logs::log(logs::info, "pairing: forgot the device {}", found);
    return true;
  }
  return false;
}

std::size_t Pairing::drop_waiting(const std::string &address) {
  std::vector<Pending> dropped;
  {
    std::lock_guard lock(mutex_);
    for (auto it = pending_.begin(); it != pending_.end();) {
      if (it->request.client_ip != address) {
        ++it;
        continue;
      }
      dropped.push_back(std::move(*it));
      it = pending_.erase(it);
    }
    // An attempt past the PIN that the device gave up on goes too: Moonlight
    // unpairs after a failed step, and its next try starts from phase 1.
    std::erase_if(cache_, [&address](const auto &entry) { return entry.second.client_ip == address; });
  }

  // Answer outside the lock: the device has gone, so the write is best effort, but
  // an unanswered parked connection would sit until the server closes it.
  for (auto &pending : dropped) {
    pending.reply({Status::bad_request, fail_pair("The device cancelled pairing")});
  }
  return dropped.size();
}

std::size_t Pairing::waiting() const {
  std::lock_guard lock(mutex_);
  return pending_.size();
}

Pairing::Result Pairing::finish_phase1(const Request &request, const std::string &pin,
                                      const std::string &name) {
  if (!is_hex(request.salt) || !is_hex(request.client_cert)) {
    return {Status::bad_request, fail_pair("Malformed pair request")};
  }

  try {
    // The key is derived from the salt and the PIN; the answer carries the server
    // certificate, which the client verifies us with in phase 2.
    auto [xml, aes_key] = moonlight::pair::get_server_cert(pin, request.salt, state_.cert_pem);
    Cache entry; // the remaining fields are set by phases 2 and 3
    entry.name = request.name;
    entry.client_ip = request.client_ip;
    entry.client_cert = crypto::hex_to_str(request.client_cert, true);
    entry.aes_key = aes_key;
    entry.last_phase = 1;
    entry.picked = false;
    if (!name.empty()) {
      // ADR 0029: the PIN card's pick replaces the DNS name (or "Device at
      // <address>"). A pick with nothing left in it keeps the DNS name: a junk
      // pick must never fail a pairing the person already confirmed with a PIN.
      // Lock order everywhere: mutex_, then clients_mutex_.
      const auto picked = clean_device_name(name);
      if (!picked.empty()) {
        std::lock_guard clients_lock(clients_mutex_);
        entry.name = unique_device_name(state_.clients, picked, entry.client_cert);
        entry.picked = true;
      }
    }
    cache_[request.cache_key] = std::move(entry);
    // The step an owner looks for when pairing stalls: the PIN was accepted and
    // the device now has to answer. Nothing secret: no PIN, salt or key.
    logs::log(logs::info, "pairing: PIN in, waiting for the device at {} to answer", request.client_ip);
    return {Status::ok, xml};
  } catch (const std::runtime_error &) {
    // Nothing secret goes in the message: no salt, certificate or key.
    return {Status::bad_request, fail_pair("Pairing failed")};
  }
}

Pairing::Result Pairing::phase2(const std::string &cache_key, const std::string &client_challenge) {
  std::lock_guard lock(mutex_);
  auto it = cache_.find(cache_key);
  if (it == cache_.end()) {
    return {Status::bad_request, fail_pair("No pairing in progress for this client")};
  }
  auto &entry = it->second;
  if (entry.last_phase != 1) {
    cache_.erase(it);
    return {Status::bad_request, fail_pair("Out of order pair request (phase 2)")};
  }
  if (!is_hex(client_challenge)) {
    cache_.erase(it);
    return {Status::bad_request, fail_pair("Invalid client challenge")};
  }

  try {
    auto server_cert = x509::cert_from_string(state_.cert_pem);
    if (!server_cert) {
      cache_.erase(it);
      return {Status::bad_request, fail_pair("Server certificate is unreadable")};
    }
    auto [xml, server_secret_pair] =
        moonlight::pair::send_server_challenge(entry.aes_key, client_challenge, x509::get_cert_signature(server_cert));
    entry.server_secret = server_secret_pair.first;
    entry.server_challenge = server_secret_pair.second;
    entry.last_phase = 2;
    return {Status::ok, xml};
  } catch (const std::runtime_error &) {
    cache_.erase(it);
    return {Status::bad_request, fail_pair("Invalid client challenge")};
  }
}

Pairing::Result Pairing::phase3(const std::string &cache_key, const std::string &server_challenge_resp) {
  std::lock_guard lock(mutex_);
  auto it = cache_.find(cache_key);
  if (it == cache_.end()) {
    return {Status::bad_request, fail_pair("No pairing in progress for this client")};
  }
  auto &entry = it->second;
  if (entry.last_phase != 2 || !entry.server_secret) {
    cache_.erase(it);
    return {Status::bad_request, fail_pair("Out of order pair request (phase 3)")};
  }
  if (!is_hex(server_challenge_resp)) {
    cache_.erase(it);
    return {Status::bad_request, fail_pair("Invalid server challenge response")};
  }

  try {
    // The client's answer is encrypted with the pairing key and carries the hash
    // of our challenge; the server secret is signed with our key so the client
    // can check us in phase 4.
    auto [xml, client_hash] = moonlight::pair::get_client_hash(entry.aes_key,
                                                               *entry.server_secret,
                                                               server_challenge_resp,
                                                               state_.key_pem);
    entry.client_hash = client_hash;
    entry.last_phase = 3;
    return {Status::ok, xml};
  } catch (const std::runtime_error &) {
    cache_.erase(it);
    return {Status::bad_request, fail_pair("Invalid server challenge response")};
  }
}

Pairing::Result Pairing::phase4(const std::string &cache_key, const std::string &client_pairing_secret) {
  std::lock_guard lock(mutex_);
  auto it = cache_.find(cache_key);
  if (it == cache_.end()) {
    return {Status::bad_request, fail_pair("No pairing in progress for this client")};
  }
  if (it->second.last_phase != 3 || !it->second.server_challenge || !it->second.client_hash) {
    cache_.erase(it);
    return {Status::bad_request, fail_pair("Out of order pair request (phase 4)")};
  }

  Cache cache = std::move(it->second);
  cache_.erase(cache_key); // every phase-4 answer ends the pairing

  if (!is_hex(client_pairing_secret)) {
    return {Status::bad_request, fail_pair("Malformed client pairing secret")};
  }
  auto client_cert = x509::cert_from_string(cache.client_cert);
  if (!client_cert) {
    return {Status::bad_request, fail_pair("Unable to parse client certificate")};
  }

  XML xml;
  try {
    xml = moonlight::pair::client_pair(cache.aes_key,
                                       *cache.server_challenge,
                                       *cache.client_hash,
                                       client_pairing_secret,
                                       x509::get_cert_signature(client_cert),
                                       x509::get_cert_public_key(client_cert));
  } catch (const std::runtime_error &) {
    return {Status::bad_request, fail_pair("Invalid client pairing secret")};
  }

  if (xml.get<int>("root.paired") != 1) {
    // client_pair explains itself; keep its status message.
    return {Status::bad_request, std::move(xml)};
  }

  // Paired: remember the device for the next start and for HTTPS right away. One
  // lock covers add_client and State::clients (the HTTP layer owns it; HTTPS
  // reads the list).
  {
    std::lock_guard clients_lock(clients_mutex_);
    // ADR 0029: the pick was made unique against the clients of that moment, and
    // the device is only stored here. Two pairings that picked the same kind
    // close together (PIN card, LAN page, ./couchdogs pair) or a rename in
    // between would otherwise both land on it, so it is made unique again now.
    // A DNS name is stored as it is: two routers may give two devices one name.
    const auto name = cache.picked ? unique_device_name(state_.clients, cache.name, cache.client_cert)
                                   : cache.name;
    ClientCert client{.name = name, .pem = cache.client_cert};
    // The file first: a pairing that cannot be written must not be live until
    // the next restart (or it works now and is gone tomorrow).
    try {
      add_client(state_dir_, client);
    } catch (const std::runtime_error &) {
      return {Status::bad_request, fail_pair("The pairing could not be saved")};
    }
    auto existing = std::find_if(state_.clients.begin(), state_.clients.end(), [&client](const ClientCert &other) {
      return other.pem == client.pem;
    });
    if (existing != state_.clients.end()) {
      *existing = client;
    } else {
      state_.clients.push_back(client);
    }
  }
  // The address, so an owner reading the log knows which device paired. Never the
  // certificate, a key or the PIN.
  logs::log(logs::info, "pairing: device from {} is paired", cache.client_ip);
  return {Status::ok, std::move(xml)};
}

// --- the servers ------------------------------------------------------------

/// io threads per server. A handler can block for the runner's whole timeout: a
/// cold screen start sits in SessionManager::launch inside open_screen for up to
/// 35 s. With one io thread that stalls every other device's serverinfo poll,
/// applist, launch and cancel, so Moonlight elsewhere in the house shows the host
/// offline. Several run() callers on one io_context is exactly what
/// Simple-Web-Server does for `config.thread_pool_size > 1` (we bind in the caller
/// and run the loops ourselves); four leaves room for a few cold starts next to
/// the polls, which take microseconds.
constexpr int kIoThreads = 4;

/// How long stop() waits for the io threads to finish their handlers. A handler
/// inside a runner call cannot be interrupted, and Docker SIGKILLs a container 10 s
/// after SIGTERM, so we give the handlers this long, then leave them: the process
/// exits 0, the screens and their apps stay up, and the launches that were still
/// waiting are lost with it (their screens idle out in the runner).
constexpr std::chrono::milliseconds kShutdownGrace{2000};

struct Http::Impl {
  // `dir` and the member are separate names on purpose: pairing holds a
  // reference to the member, and the parameter is moved from.
  Impl(State &state, std::filesystem::path dir, Sessions &sessions, int http_port, int https_port)
      : state(state), state_dir(std::move(dir)), sessions(sessions), clients_mutex(),
        pairing(state, state_dir, clients_mutex), requested_http_port(http_port),
        requested_https_port(https_port), mac(local_mac(state.uniqueid)) {}

  /// Whether this certificate is one we paired with. The list is copied under
  /// the lock: x509::is_paired walks it while pairing may append to it.
  /// The name the device with this id paired under, or "" (no such client).
  std::string paired_name(const std::string &device) {
    std::lock_guard lock(clients_mutex);
    for (const auto &client : state.clients) {
      try {
        if (device_id(client.pem) == device) {
          return client.name;
        }
      } catch (const std::runtime_error &) {
        // A record whose certificate does not parse names nobody.
      }
    }
    return "";
  }

  bool is_paired(X509 *certificate) {
    std::vector<std::string> paired;
    {
      std::lock_guard lock(clients_mutex);
      paired.reserve(state.clients.size());
      for (const auto &client : state.clients) {
        paired.push_back(client.pem);
      }
    }
    return x509::is_paired(certificate, paired);
  }

  XML server_info(const std::string &host_ip, bool secure, const std::string &device) {
    const bool busy = secure && sessions.running(device);
    XML xml = moonlight::serverinfo(busy,
                                   busy ? kAppIdNumber : 0,
                                   https->bound_port(),
                                   http->bound_port(),
                                   state.uniqueid,
                                   state.hostname,
                                   mac,
                                   host_ip,
                                   display_modes(),
                                   secure ? 1 : 0,
                                   /*support_hevc=*/true,
                                   /*support_av1=*/false);
    // The Couchdogs client asks /serverinfo before pairing to tell a Couchdogs
    // host from a plain Sunshine or Wolf one. Moonlight ignores elements it
    // does not know, so this changes nothing for it.
    xml.put("root.Couchdogs", 1);
    return xml;
  }

  State &state;
  std::filesystem::path state_dir;
  Sessions &sessions;
  /// The one lock for State::clients and add_client: pairing writes, HTTPS reads.
  std::mutex clients_mutex;
  Pairing pairing;
  int requested_http_port;
  int requested_https_port;
  std::string mac;

  std::unique_ptr<HttpServer> http;
  std::unique_ptr<SimpleWeb::Server<SimpleWeb::HTTPS>> https;
  /// The threads running the two servers' io loops (kIoThreads each). They hold a
  /// shared_ptr to this Impl, so a thread stop() had to leave behind keeps it
  /// alive until it returns.
  std::vector<std::thread> http_threads;
  std::vector<std::thread> https_threads;
  /// The io threads still running, for the bounded join in stop().
  std::mutex io_mutex;
  std::condition_variable io_done;
  int io_running = 0;

  /// Answers pairing requests at their PIN timeout (Pairing::expire, once a
  /// second). Without it an expired request waited for the next one, and
  /// Moonlight showed that as "Error transferring" on the next tap.
  std::thread expiry_thread;
  std::mutex expiry_mutex;
  std::condition_variable expiry_wake;
  bool expiry_stop = false;

  std::mutex lifecycle; // start() and stop() never overlap
  std::mutex wait_mutex; // wait()'s condition
  std::condition_variable finished;
  bool started = false;
  bool stopped = false;
};

Http::Http(State &state, std::filesystem::path state_dir, Sessions &sessions, int http_port, int https_port)
    : impl_(std::make_shared<Impl>(state, std::move(state_dir), sessions, http_port, https_port)) {}

Http::~Http() { stop(); }

void Http::start() {
  std::lock_guard lock(impl_->lifecycle);
  if (impl_->started) {
    return;
  }

  auto *impl = impl_.get();

  impl_->http = std::make_unique<HttpServer>(static_cast<unsigned short>(impl_->requested_http_port));
  impl_->http->config.address = "0.0.0.0";

  auto not_found = [](auto response, auto /*request*/) {
    send<SimpleWeb::HTTP>(*response, Status::not_found, xml_to_str(not_found_answer()));
  };
  impl_->http->default_resource["GET"] = not_found;
  impl_->http->default_resource["POST"] = not_found;

  impl_->http->resource["^/serverinfo$"]["GET"] = [impl](auto response, auto request) {
    send_xml<SimpleWeb::HTTP>(response,
                              Status::ok,
                              impl->server_info(local_address<SimpleWeb::HTTP>(request), false, {}));
  };

  impl_->http->resource["^/unpair$"]["GET"] = [impl](auto response, auto request) {
    // Moonlight calls this when a pairing attempt is abandoned (the player cancels
    // on the device, or a phase fails): the wait is over, so its request goes now
    // instead of holding the TV's PIN card until the timeout, and a PIN typed
    // afterwards says "no longer waiting" instead of going to a dead connection.
    //
    // The address is what names the client here: every Moonlight client sends the
    // same uniqueid, and an address is the one thing it cannot choose. The paired
    // clients are left alone on purpose: Wolf removed the client with the same id
    // here, but this endpoint answers anyone on the LAN, so that would let any
    // request unpair a household device. Unpairing is an explicit action on the
    // server, not a side effect of a client saying goodbye.
    const auto query = request->parse_query_string();
    if (!get_header(query, "uniqueid")) {
      send_xml<SimpleWeb::HTTP>(response,
                                Status::bad_request,
                                fail_pair("Received unpair request without uniqueid"));
      return;
    }
    const auto address = peer_address<SimpleWeb::HTTP>(request);
    const auto dropped = impl->pairing.drop_waiting(address);
    logs::log(logs::info, "pairing: {} waiting request(s) dropped when the device at {} gave up", dropped, address);
    XML xml;
    xml.put("root.<xmlattr>.status_code", 200);
    send_xml<SimpleWeb::HTTP>(response, Status::ok, xml);
  };

  impl_->http->resource["^/pair$"]["GET"] = [impl](auto response, auto request) {
    const auto query = request->parse_query_string();
    auto uniqueid = get_header(query, "uniqueid");
    if (!uniqueid) {
      send_xml<SimpleWeb::HTTP>(response,
                                Status::bad_request,
                                fail_pair("Received pair request without uniqueid, stopping."));
      return;
    }
    const auto client_ip = peer_address<SimpleWeb::HTTP>(request);
    const auto cache_key = *uniqueid + "@" + client_ip;

    // Phase 1: salt and certificate in, server certificate out once the PIN is
    // in. The answer is written later, from the thread that enters the PIN.
    auto salt = get_header(query, "salt");
    auto client_cert = get_header(query, "clientcert");
    if (salt && client_cert) {
      impl->pairing.begin({.cache_key = cache_key,
                           .name = *uniqueid,
                           .client_ip = client_ip,
                           .client_cert = *client_cert,
                           .salt = *salt},
                          [response](Pairing::Result result) {
                            send_xml<SimpleWeb::HTTP>(response, result.status, result.xml);
                          });
      return;
    }

    // Phases 2 to 4: one of the client's challenges, or its pairing secret.
    if (auto challenge = get_header(query, "clientchallenge")) {
      auto result = impl->pairing.phase2(cache_key, *challenge);
      send_xml<SimpleWeb::HTTP>(response, result.status, result.xml);
      return;
    }
    if (auto challenge = get_header(query, "serverchallengeresp")) {
      auto result = impl->pairing.phase3(cache_key, *challenge);
      send_xml<SimpleWeb::HTTP>(response, result.status, result.xml);
      return;
    }
    if (auto secret = get_header(query, "clientpairingsecret")) {
      auto result = impl->pairing.phase4(cache_key, *secret);
      send_xml<SimpleWeb::HTTP>(response, result.status, result.xml);
      return;
    }

    send_xml<SimpleWeb::HTTP>(response,
                              Status::bad_request,
                              fail_pair("Unable to match pair with any phase, you can retry pairing from Moonlight"));
  };

  impl_->http->resource["^/pin$"]["POST"] = [impl](auto response, auto request) {
    // Only this machine enters a PIN here (the TV shell uses the pair socket
    // instead, pair_socket.hpp); Moonlight never posts one, and the LAN must not
    // be able to.
    const auto peer = peer_address<SimpleWeb::HTTP>(request);
    if (!is_loopback(peer)) {
      logs::log(logs::warning, "POST /pin refused from {}", peer);
      send<SimpleWeb::HTTP>(*response, Status::forbidden, xml_to_str(fail_pair("The PIN is entered on the server")));
      return;
    }

    std::string body{std::istreambuf_iterator<char>(request->content), {}};
    std::string pin;
    std::string id;
    std::string name;
    try {
      const auto parsed = boost::json::parse(body);
      const auto &object = parsed.as_object();
      if (const auto *value = object.if_contains("pin"); value && value->is_string()) {
        pin = value->as_string().c_str();
      }
      if (const auto *value = object.if_contains("id"); value && value->is_string()) {
        id = value->as_string().c_str();
      }
      // The name the PIN card picked (ADR 0029); `./couchdogs pair` may pass one
      // too, and a client that sends none keeps the DNS name.
      if (const auto *value = object.if_contains("name"); value && value->is_string()) {
        name = value->as_string().c_str();
      }
    } catch (const std::exception &) {
      send<SimpleWeb::HTTP>(*response, Status::bad_request, "expected {\"pin\":\"1234\"}", "text/plain");
      return;
    }

    if (pin.empty()) {
      send<SimpleWeb::HTTP>(*response, Status::bad_request, "expected {\"pin\":\"1234\"}", "text/plain");
      return;
    }

    // One waiting device needs no id, which is what the README's curl sends. With
    // several, a PIN with no id is ambiguous: guessing is exactly the swap the ids
    // were added to end, so it is refused instead.
    if (id.empty()) {
      const auto waiting = impl->pairing.list();
      if (waiting.size() > 1) {
        send<SimpleWeb::HTTP>(*response,
                              Status::bad_request,
                              "several devices are waiting: type the PIN on a home screen or the LAN page",
                              "text/plain");
        return;
      }
      if (waiting.size() == 1) {
        id = waiting[0].id;
      }
    }

    switch (impl->pairing.enter_pin(id, pin, name)) {
    case PinResult::ok:
      send<SimpleWeb::HTTP>(*response, Status::ok, "OK", "text/plain");
      return;
    case PinResult::bad_pin:
      send<SimpleWeb::HTTP>(*response, Status::bad_request, "a PIN is four digits", "text/plain");
      return;
    case PinResult::no_such_request:
      send<SimpleWeb::HTTP>(*response, Status::bad_request, "no pairing is waiting for a PIN with that id", "text/plain");
      return;
    }
    send<SimpleWeb::HTTP>(*response, Status::bad_request, "no pairing is waiting for a PIN", "text/plain");
  };

  impl_->https = std::make_unique<SimpleWeb::Server<SimpleWeb::HTTPS>>((impl_->state_dir / "cert.pem").string(),
                                                                      (impl_->state_dir / "key.pem").string());
  impl_->https->config.port = static_cast<unsigned short>(impl_->requested_https_port);
  impl_->https->config.address = "0.0.0.0";

  auto not_found_https = [](auto response, auto /*request*/) {
    send<SimpleWeb::HTTPS>(*response, Status::not_found, xml_to_str(not_found_answer()));
  };
  impl_->https->default_resource["GET"] = not_found_https;
  impl_->https->default_resource["POST"] = not_found_https;

  // Every HTTPS endpoint needs a paired client certificate first (Wolf's
  // get_client_if_paired); the device id comes from that certificate.
  auto paired_route = [impl](const std::string &pattern, auto handler) {
    impl->https->resource[pattern]["GET"] = [impl, handler](auto response, auto request) {
      auto certificate = SimpleWeb::Server<SimpleWeb::HTTPS>::get_client_cert(request);
      std::string device;
      if (certificate && impl->is_paired(certificate.get())) {
        try {
          device = device_id(x509::get_cert_pem(certificate));
        } catch (const std::runtime_error &) {
          certificate.reset();
        }
      }
      if (!certificate || device.empty()) {
        logs::log(logs::warning, "HTTPS request from an unpaired client refused");
        send_xml<SimpleWeb::HTTPS>(response, Status::unauthorized, unauthorized(request->path));
        return;
      }
      handler(response, request, device);
    };
  };

  paired_route("^/serverinfo$", [impl](auto response, auto request, const std::string &device) {
    send_xml<SimpleWeb::HTTPS>(response,
                               Status::ok,
                               impl->server_info(local_address<SimpleWeb::HTTPS>(request), true, device));
  });

  paired_route("^/pair$", [](auto response, auto request, const std::string &) {
    // Phase 5: the client proves it kept the certificate it paired with simply by
    // getting here over TLS.
    const auto phrase = get_header(request->parse_query_string(), "phrase");
    if (!phrase || *phrase != "pairchallenge") {
      send_xml<SimpleWeb::HTTPS>(response, Status::bad_request, fail_pair("Expected phrase=pairchallenge"));
      return;
    }
    XML xml;
    xml.put("root.paired", 1);
    xml.put("root.<xmlattr>.status_code", 200);
    send_xml<SimpleWeb::HTTPS>(response, Status::ok, xml);
  });

  paired_route("^/applist$", [](auto response, auto request, const std::string &) {
    send_xml<SimpleWeb::HTTPS>(response, Status::ok, moonlight::applist(app_list()));
  });

  paired_route("^/appasset$", [](auto response, auto request, const std::string &) {
    if (auto appid = get_header(request->parse_query_string(), "appid"); !appid || *appid != kAppId) {
      send<SimpleWeb::HTTPS>(*response, Status::not_found, "asset not found", "text/plain");
      return;
    }
    send<SimpleWeb::HTTPS>(*response,
                           Status::ok,
                           std::string(reinterpret_cast<const char *>(kBrandIconPng), kBrandIconPngSize),
                           "image/png");
  });

  // /launch and /resume do the same thing: start this device's stream. There is
  // no session to resume in M6a, so a resume is a fresh stream of the same screen
  // (Task 8 replaces the running one).
  auto launch = [impl](auto response, auto request, const std::string &device) {
    const auto query = request->parse_query_string();
    const auto fail = [response](const std::string &message) {
      send_xml<SimpleWeb::HTTPS>(response, Status::bad_request, fail_pair(message));
    };

    if (auto appid = get_header(query, "appid"); !appid || *appid != kAppId) {
      fail("Unknown app");
      return;
    }

    LaunchRequest launch_request;
    launch_request.device = device;
    launch_request.name = impl->paired_name(device);
    // Both addresses are normalised (an IPv6 socket reports an IPv4 peer as
    // ::ffff:a.b.c.d): the client's so RTSP finds this launch again, the server's
    // so the url it gets is one it can dial.
    launch_request.client_ip = normalize_peer_ip(peer_address<SimpleWeb::HTTPS>(request));
    launch_request.server_ip = normalize_peer_ip(local_address<SimpleWeb::HTTPS>(request));

    // mode is "WxHxFPS"; Wolf's default when the client leaves it out.
    const auto mode = get_header(query, "mode").value_or("1920x1080x60");
    std::array<std::string_view, 3> size_fps;
    std::size_t start = 0;
    std::size_t parts = 0;
    while (start <= mode.size() && parts < size_fps.size()) {
      auto end = mode.find('x', start);
      if (end == std::string::npos) {
        end = mode.size();
      }
      size_fps[parts++] = std::string_view(mode).substr(start, end - start);
      start = end + 1;
    }
    if (parts != size_fps.size() || !parse_int(size_fps[0], &launch_request.width) ||
        !parse_int(size_fps[1], &launch_request.height) || !parse_int(size_fps[2], &launch_request.fps) ||
        launch_request.width <= 0 || launch_request.height <= 0 || launch_request.fps <= 0) {
      fail("Malformed mode");
      return;
    }

    // rikey is the 16-byte stream key (hex, Moonlight's reversed byte order);
    // rikeyid is the base for the per-packet IV. Without them the stream is
    // unusable, so both are required.
    auto rikey = get_header(query, "rikey");
    if (!rikey || !is_hex(*rikey) || rikey->size() != 2 * launch_request.aes_key.size()) {
      fail("Malformed rikey");
      return;
    }
    const auto key = crypto::hex_to_str(*rikey, true);
    std::copy_n(key.begin(), launch_request.aes_key.size(), launch_request.aes_key.begin());

    auto rikeyid = get_header(query, "rikeyid");
    if (!rikeyid) {
      fail("Missing rikeyid");
      return;
    }
    // Moonlight builds rikeyid from a signed 32-bit int (the IV's first four
    // bytes read big-endian, sent with QString::number), so about half of all
    // launches send a negative number for the upper half of the uint32 range.
    // Wolf's std::stoul wrapped those to the same bits, so accept every integer
    // in [-2147483648, 4294967295] and refuse anything else. Only the number is
    // read here, and it is never logged.
    int64_t key_id = 0;
    auto [id_end, id_error] = std::from_chars(rikeyid->data(), rikeyid->data() + rikeyid->size(), key_id);
    if (id_error != std::errc() || id_end != rikeyid->data() + rikeyid->size() || key_id < INT32_MIN ||
        key_id > UINT32_MAX) {
      fail("Malformed rikeyid");
      return;
    }
    launch_request.aes_key_id = static_cast<uint32_t>(key_id);

    // surroundAudioInfo's low 16 bits are the channel count (196610 = 0x30002 is
    // stereo); Wolf read it the same way.
    int surround = 196610;
    if (auto value = get_header(query, "surroundAudioInfo"); value && !parse_int(*value, &surround)) {
      fail("Malformed surroundAudioInfo");
      return;
    }
    launch_request.audio_channels = surround & 0xffff;
    if (launch_request.audio_channels < 1) {
      launch_request.audio_channels = 2;
    }

    try {
      const auto url = impl->sessions.launch(launch_request);
      send_xml<SimpleWeb::HTTPS>(response, Status::ok, launch_answer(url, request->path == "/resume"));
    } catch (const std::exception &) {
      // The reason is not printed: this layer cannot know what a streaming
      // exception carries, and no key material may reach the log.
      logs::log(logs::error, "launch failed");
      fail("Unable to start the stream");
    }
  };
  paired_route("^/launch$", launch);
  paired_route("^/resume$", launch);

  paired_route("^/cancel$", [impl](auto response, auto request, const std::string &device) {
    impl->sessions.cancel(device);
    XML xml;
    xml.put("root.<xmlattr>.status_code", 200);
    xml.put("root.cancel", 1);
    send_xml<SimpleWeb::HTTPS>(response, Status::ok, xml);
  });

  // Bind both ports here, in the calling thread, so a taken port is an
  // exception from start() and not a crash inside a server thread. With
  // thread_pool_size 0, Simple-Web-Server binds and accepts but does not run its
  // io loop: the threads below do, kIoThreads per server.
  impl_->http->config.thread_pool_size = 0;
  impl_->https->config.thread_pool_size = 0;
  impl_->http->start();
  impl_->https->start();
  logs::log(logs::info, "HTTP server listening on port {}", impl_->http->bound_port());
  logs::log(logs::info, "HTTPS server listening on port {}", impl_->https->bound_port());

  // Each thread holds a shared_ptr to the Impl: if stop() has to leave a handler
  // behind (see kShutdownGrace), the Impl it is using has to stay alive.
  const auto shared = impl_;
  auto run_loop = [shared](const std::shared_ptr<boost::asio::io_context> &io) {
    io->run();
    {
      std::lock_guard lock(shared->io_mutex);
      --shared->io_running;
    }
    shared->io_done.notify_all();
  };
  impl_->io_running = 2 * kIoThreads;
  for (int index = 0; index < kIoThreads; ++index) {
    impl_->http_threads.emplace_back(run_loop, impl_->http->io_service);
    impl_->https_threads.emplace_back(run_loop, impl_->https->io_service);
  }
  impl_->expiry_thread = std::thread([impl] {
    std::unique_lock lock(impl->expiry_mutex);
    while (!impl->expiry_wake.wait_for(lock, std::chrono::seconds(1), [impl] { return impl->expiry_stop; })) {
      lock.unlock();
      impl->pairing.expire();
      lock.lock();
    }
  });
  impl_->started = true;
}

void Http::stop() {
  std::lock_guard lock(impl_->lifecycle);
  if (!impl_->started) {
    return;
  }
  {
    std::lock_guard wait_lock(impl_->wait_mutex);
    if (impl_->stopped) {
      return;
    }
    impl_->stopped = true;
  }

  {
    std::lock_guard expiry_lock(impl_->expiry_mutex);
    impl_->expiry_stop = true;
  }
  impl_->expiry_wake.notify_all();
  if (impl_->expiry_thread.joinable()) {
    impl_->expiry_thread.join();
  }

  if (impl_->http) {
    impl_->http->stop();
  }
  if (impl_->https) {
    impl_->https->stop();
  }

  // Bounded join (kShutdownGrace): a handler may be inside Sessions::launch, which
  // is inside the runner for up to the runner client's 35 s, and it cannot be
  // interrupted. Waiting for it would make SIGTERM miss Docker's 10 s and turn a
  // clean exit 0 into a SIGKILL; leaving it behind means it finishes against an Impl
  // its own shared_ptr keeps alive, and the process exit ends it.
  std::size_t running = 0;
  bool finished = false;
  {
    std::unique_lock lock(impl_->io_mutex);
    finished = impl_->io_done.wait_for(lock, kShutdownGrace, [this] { return impl_->io_running == 0; });
    running = static_cast<std::size_t>(std::max(0, impl_->io_running));
  }
  if (!finished) {
    logs::log(logs::warning,
              "{} request handler(s) still running {} ms after stop (a launch waiting on the runner); "
              "leaving them to the exit",
              running,
              kShutdownGrace.count());
  }

  auto finish = [finished](std::vector<std::thread> &threads) {
    for (auto &thread : threads) {
      if (!thread.joinable()) {
        continue;
      }
      if (finished) {
        thread.join();
      } else {
        thread.detach();
      }
    }
    threads.clear();
  };
  finish(impl_->http_threads);
  finish(impl_->https_threads);
  impl_->finished.notify_all();
}

void Http::wait() {
  std::unique_lock lock(impl_->wait_mutex);
  impl_->finished.wait(lock, [this] { return impl_->stopped; });
}

int Http::http_port() const { return impl_->http ? impl_->http->bound_port() : 0; }

int Http::https_port() const { return impl_->https ? impl_->https->bound_port() : 0; }

Pairing &Http::pairing() { return impl_->pairing; }

void run_http(State &state, const std::filesystem::path &state_dir, Sessions &sessions, int base_port) {
  Http http(state, state_dir, sessions, base_port, base_port - 5);
  http.start();
  http.wait();
}

} // namespace couchdogs
