// Couchdogs' Moonlight endpoints (M6a Task 3): pairing, serverinfo, applist,
// launch, resume, cancel and the app icon, on the two ports Moonlight talks to.
//
// Adapted from Wolf (games-on-whales/wolf, MIT) src/moonlight-server/rest/
// endpoints.hpp, servers.cpp and custom-https.cpp at dfbcda0; changes: one app
// ("Couchdogs", id 1) instead of Wolf's config, clients come from Task 2's state
// directory, the client-certificate check is x509::is_paired (DER equality with
// a stored pairing; see ORIGIN), the PIN arrives from POST /pin on the loopback
// HTTP port or from the pair socket the TV shell reads (pair_socket.hpp), instead
// of Wolf's HTML page plus event bus, and a launch returns the
// RTSP url the Sessions layer chose instead of building one from Wolf's config.

#pragma once

#include <chrono>
#include <cstddef>
#include <filesystem>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <vector>

#include <moonlight/protocol.hpp>

#include <sessions.hpp>
#include <state.hpp>

namespace couchdogs {

/// The HTTP statuses these endpoints answer with.
enum class Status { ok = 200, bad_request = 400, unauthorized = 401, forbidden = 403, not_found = 404 };

/// Whether a peer address is this machine (127.0.0.1 or ::1). POST /pin is the
/// only endpoint only the operator may reach: it is accepted from loopback and
/// refused from anywhere else. The TV shell enters its PIN over the pair socket
/// instead (pair_socket.hpp, M6b Task 1), which is not on the network at all.
bool is_loopback(const std::string &address);

/// How long one reverse-DNS lookup may take before the device goes by its
/// address. A resolver that hangs (an unreachable DNS server on the LAN) costs
/// the name, never the pairing.
constexpr std::chrono::milliseconds kNameLookupTimeout{500};

/// A device's name, from its address: nullopt when there is no reverse name.
using NameResolver = std::function<std::optional<std::string>(const std::string &address)>;

/// The system's reverse lookup for `address` (blocking, no deadline of its own:
/// device_name bounds it). Nullopt when the address has no PTR record.
std::optional<std::string> reverse_dns(const std::string &address);

/// The name the household sees for a device at `address`: the first label of its
/// reverse name (the DHCP name a home router hands out), else
/// `Device at <address>`. Every Moonlight client sends the same uniqueid and
/// devicename, so those are no name at all (M6b, design notes). `resolver` is
/// for tests; it runs with a kNameLookupTimeout deadline.
std::string device_name(const std::string &address, const NameResolver &resolver = reverse_dns);

/// What Pairing::enter_pin answers. `bad_pin` means the text is not Moonlight's
/// four digits; `no_such_request` means nothing is waiting under that id (the
/// device gave up, or the shell's card is stale).
enum class PinResult { ok, no_such_request, bad_pin };

/// One paired device as the Settings page lists it (ADR 0029): the id the pair
/// socket's rename and forget take, and the household's name for it.
struct Paired {
  std::string id;
  std::string name;
};

/// What Pairing::rename answers. `bad_name` means nothing usable was left of the
/// text (empty, only control characters, or only spaces); the pair socket turns
/// both refusals into sentences for the TV.
enum class RenameResult { ok, no_such_device, bad_name };

/// Moonlight's pairing as Wolf kept it: four phases over plain HTTP, a fifth
/// over HTTPS to confirm the client certificate, and one client per phase at a
/// time. Phase 1 needs the PIN the operator reads on the device, which arrives
/// on a separate request (POST /pin), so `begin` answers through a callback
/// instead of returning: the HTTP connection waits without blocking a thread
/// that has to serve the PIN entry too.
///
/// Thread-safe: the HTTP and HTTPS servers run on their own threads.
class Pairing {
public:
  /// What a phase answers: the status and the XML Moonlight expects.
  struct Result {
    Status status = Status::bad_request;
    moonlight::XML xml;
  };

  /// Phase 1's inputs, straight from the /pair query string.
  struct Request {
    /// Moonlight's uniqueid plus the peer address (Wolf's cache key): the same
    /// client reconnecting from another address is another pairing.
    std::string cache_key;
    /// The name the shell and the paired list show the device by. begin()
    /// replaces whatever the caller set with device_name(client_ip): Moonlight's
    /// uniqueid is the same on every client, so it names nothing.
    std::string name;
    std::string client_ip;
    /// The client certificate as Moonlight sends it: hex of the PEM.
    std::string client_cert;
    /// Hex of the salt the client generated for the PIN-derived key.
    std::string salt;
  };

  /// One device waiting for its PIN, as the shell lists it.
  struct Waiting {
    /// 8 lowercase hex characters, random per request: the shell names this id
    /// when it forwards the PIN, so two devices waiting at once cannot swap.
    std::string id;
    /// device_name() of the address: the household's name for the device.
    std::string name;
    /// The address the request came from.
    std::string address;
    /// Whole seconds since the device asked.
    int waiting_s = 0;
  };

  /// `clients_mutex` is the one lock around State::clients and add_client (the
  /// HTTP layer owns it): pairing adds a client while HTTPS requests read the
  /// list. `pin_timeout` bounds how long a device that asked to pair sits
  /// waiting for a PIN nobody types. `resolver` is the reverse lookup behind
  /// device_name; tests pass their own so no case waits on DNS.
  Pairing(State &state,
          std::filesystem::path state_dir,
          std::mutex &clients_mutex,
          std::chrono::milliseconds pin_timeout = std::chrono::minutes(2),
          NameResolver resolver = reverse_dns);

  Pairing(const Pairing &) = delete;
  Pairing &operator=(const Pairing &) = delete;

  /// Phase 1: starts the pairing and calls `reply` once a PIN is entered (or
  /// the request expires, or a newer attempt replaces it). A second phase 1 for
  /// the same client is refused and forgets the pairing, as Wolf does.
  void begin(const Request &request, std::function<void(Result)> reply);

  /// POST /pin: enters `pin` for the request `id` names. `bad_pin` when the text
  /// is not four digits, `no_such_request` when nothing waits under that id
  /// (M6b Task 1: the PIN used to go to the oldest request, so two devices
  /// waiting at once had their PINs swapped).
  ///
  /// `name` is the pick from the PIN card (ADR 0029): Handheld, Phone, Tablet,
  /// Laptop or PC, cleaned and made unique when it is used, so the device is
  /// stored under it instead of its DNS name. Empty keeps the DNS name, and so
  /// does a name nothing is left of: a junk pick never fails a pairing.
  PinResult enter_pin(const std::string &id, const std::string &pin, const std::string &name = {});

  /// The paired devices, by name, as the TV's Settings lists them (ADR 0029).
  /// A record whose certificate does not parse names nobody and is left out.
  std::vector<Paired> devices() const;

  /// Settings > Devices > Rename (ADR 0029): the device `id` takes `name`, made
  /// unique among the others the way a pick at pairing is. Rewrites clients.json
  /// atomically. The runner reads the name at the device's next connect, so a
  /// rename never cuts a stream.
  RenameResult rename(const std::string &id, const std::string &name);

  /// Settings > Devices > Forget (ADR 0029): removes the pairing from memory and
  /// clients.json, so the device must pair again. A stream already running is not
  /// cut; nothing can start a new one without pairing. False when no device has
  /// that id.
  bool forget(const std::string &id);

  /// The requests waiting for a PIN, oldest first, with the ids the shell names
  /// them by. Requests past `pin_timeout` are left out (expire() answers them).
  std::vector<Waiting> list() const;

  /// GET /unpair: a device that gave up on pairing drops every request from
  /// `address` at once (Moonlight cancels that way), instead of holding the TV's
  /// card until the timeout; each dropped request is answered so its parked
  /// connection does not hang. Returns how many were dropped. A paired client is
  /// never removed: see the endpoint in http.cpp.
  std::size_t drop_waiting(const std::string &address);

  /// How many requests are waiting for a PIN.
  std::size_t waiting() const;

  /// Answers every request whose PIN did not come within the timeout and drops
  /// it; returns how many. Http calls it every second, so Moonlight gets its
  /// failure on time instead of when the next request happens to arrive.
  std::size_t expire();

  /// Phases 2 to 4. A phase whose predecessor has not run is refused, and any
  /// failure drops the pairing: a failed attempt never leaves a half-paired
  /// client behind.
  Result phase2(const std::string &cache_key, const std::string &client_challenge);
  Result phase3(const std::string &cache_key, const std::string &server_challenge_resp);
  Result phase4(const std::string &cache_key, const std::string &client_pairing_secret);

private:
  struct Pending {
    std::string id;
    Request request;
    std::function<void(Result)> reply;
    std::chrono::steady_clock::time_point started;
  };

  /// What the phases keep between requests (Wolf's state::PairCache).
  struct Cache {
    std::string name;
    /// The address the pairing request came from: the one thing the paired
    /// device is logged by, so an owner can tell which household device paired.
    std::string client_ip;
    std::string client_cert; // PEM
    std::string aes_key;     // derived from the PIN and the client's salt
    /// The name came from the PIN card's pick, not from the device's DNS name:
    /// only a pick is made unique again when the device is stored (ADR 0029).
    bool picked = false;
    std::optional<std::string> server_secret;
    std::optional<std::string> server_challenge;
    std::optional<std::string> client_hash;
    int last_phase = 0; // 1 server cert, 2 client challenge, 3 server challenge resp
  };

  /// Phase 1 once a PIN is known: derive the key, answer the server certificate
  /// and store the cache entry. `name` is the PIN card's pick, empty for the
  /// device's DNS name (ADR 0029). Requires mutex_.
  Result finish_phase1(const Request &request, const std::string &pin, const std::string &name);

  /// Requests whose PIN never came, removed from pending_. Requires mutex_.
  std::vector<Pending> take_expired();

  /// Answers and logs requests take_expired() removed. Call outside mutex_.
  static void answer_expired(std::vector<Pending> &expired);

  /// A fresh id no waiting request has. Requires mutex_.
  std::string new_id() const;

  State &state_;
  std::filesystem::path state_dir_;
  std::mutex &clients_mutex_;
  std::chrono::milliseconds pin_timeout_;
  NameResolver resolver_;

  mutable std::mutex mutex_;
  std::vector<Pending> pending_;
  std::map<std::string, Cache> cache_;
};

/// The Moonlight servers: plain HTTP on `http_port` (pairing, serverinfo before
/// pairing, the PIN) and TLS on `https_port` (everything else, paired clients
/// only). Pass 0 for a port to let the kernel pick one.
class Http {
public:
  Http(State &state, std::filesystem::path state_dir, Sessions &sessions, int http_port, int https_port);
  ~Http();

  Http(const Http &) = delete;
  Http &operator=(const Http &) = delete;

  /// Binds both ports and serves them on their own threads. Returns once both
  /// are listening; the real ports are then in http_port() and https_port().
  void start();

  /// Stops both servers and their threads. Safe to call twice.
  void stop();

  /// Blocks until stop() has run and both threads are joined.
  void wait();

  int http_port() const;
  int https_port() const;

  /// The pairing state these servers own: the pair socket (pair_socket.hpp) is
  /// another way into it, and it holds no copy of its own.
  Pairing &pairing();

private:
  struct Impl;
  /// Shared, not unique: an io thread left behind by stop() (see kShutdownGrace in
  /// http.cpp) holds a reference so the Impl it is still using stays alive.
  std::shared_ptr<Impl> impl_;
};

/// Serves until the process ends: HTTP on `base_port`, HTTPS on `base_port - 5`
/// (Wolf's offsets, the same ones RTSP and the video/audio ports use).
void run_http(State &state, const std::filesystem::path &state_dir, Sessions &sessions, int base_port);

} // namespace couchdogs
