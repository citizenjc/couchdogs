// Couchdogs' Moonlight endpoints (M6a Task 3): pairing, serverinfo, applist,
// launch, resume, cancel and the app icon, on the two ports Moonlight talks to.
//
// Adapted from Wolf (games-on-whales/wolf, MIT) src/moonlight-server/rest/
// endpoints.hpp, servers.cpp and custom-https.cpp at dfbcda0; changes: one app
// ("Couchdogs", id 1) instead of Wolf's config, clients come from Task 2's state
// directory, the client-certificate check is x509::is_paired (DER equality with
// a stored pairing; see ORIGIN), the PIN arrives from POST /pin on the loopback
// HTTP port instead of Wolf's HTML page plus event bus, and a launch returns the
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
/// refused from anywhere else (M6b moves the PIN entry into the shell).
bool is_loopback(const std::string &address);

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
    /// Moonlight's uniqueid, kept as the name the shell shows the device by.
    std::string name;
    std::string client_ip;
    /// The client certificate as Moonlight sends it: hex of the PEM.
    std::string client_cert;
    /// Hex of the salt the client generated for the PIN-derived key.
    std::string salt;
  };

  /// `clients_mutex` is the one lock around State::clients and add_client (the
  /// HTTP layer owns it): pairing adds a client while HTTPS requests read the
  /// list. `pin_timeout` bounds how long a device that asked to pair sits
  /// waiting for a PIN nobody types.
  Pairing(State &state,
          std::filesystem::path state_dir,
          std::mutex &clients_mutex,
          std::chrono::milliseconds pin_timeout = std::chrono::minutes(2));

  Pairing(const Pairing &) = delete;
  Pairing &operator=(const Pairing &) = delete;

  /// Phase 1: starts the pairing and calls `reply` once a PIN is entered (or
  /// the request expires, or a newer attempt replaces it). A second phase 1 for
  /// the same client is refused and forgets the pairing, as Wolf does.
  void begin(const Request &request, std::function<void(Result)> reply);

  /// POST /pin: enters `pin` for the oldest waiting request. False when nothing
  /// is waiting (or the PIN is empty), so the caller can answer 400.
  bool enter_pin(const std::string &pin);

  /// How many requests are waiting for a PIN.
  std::size_t waiting() const;

  /// Phases 2 to 4. A phase whose predecessor has not run is refused, and any
  /// failure drops the pairing: a failed attempt never leaves a half-paired
  /// client behind.
  Result phase2(const std::string &cache_key, const std::string &client_challenge);
  Result phase3(const std::string &cache_key, const std::string &server_challenge_resp);
  Result phase4(const std::string &cache_key, const std::string &client_pairing_secret);

private:
  struct Pending {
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
    std::optional<std::string> server_secret;
    std::optional<std::string> server_challenge;
    std::optional<std::string> client_hash;
    int last_phase = 0; // 1 server cert, 2 client challenge, 3 server challenge resp
  };

  /// Phase 1 once a PIN is known: derive the key, answer the server certificate
  /// and store the cache entry. Requires mutex_.
  Result finish_phase1(const Request &request, const std::string &pin);

  /// Requests whose PIN never came, removed from pending_. Requires mutex_.
  std::vector<Pending> take_expired();

  State &state_;
  std::filesystem::path state_dir_;
  std::mutex &clients_mutex_;
  std::chrono::milliseconds pin_timeout_;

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
