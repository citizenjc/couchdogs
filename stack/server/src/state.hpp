// Couchdogs' own server state (M6a Task 2): the server certificate and key,
// the unique id Moonlight clients know this host by, and the paired devices.
// Wolf kept all of this inside its config.toml and REST layer; `import_wolf.py`
// copies it across once so already-paired devices need no new PIN (ADR 0012).

#pragma once

#include <filesystem>
#include <string>
#include <vector>

namespace couchdogs {

/// A device allowed to stream: the name the shell shows it by, and its
/// certificate PEM exactly as the client sent it during pairing.
struct ClientCert {
  std::string name;
  std::string pem;
};

/// Everything the server must remember across restarts.
struct State {
  std::string uniqueid;
  std::string hostname;
  std::string cert_pem;
  std::string key_pem;
  std::vector<ClientCert> clients;
};

/// Reads the state directory, creating it and generating the certificate, key
/// and unique id when they are missing (first start, or after `import_wolf.py`).
State load_state(const std::filesystem::path &state_dir);

/// Adds a paired client, or replaces the entry for the same certificate, and
/// rewrites clients.json atomically (temporary file in the same directory then
/// rename), so a crash never leaves a half-written pairing list.
void add_client(const std::filesystem::path &state_dir, const ClientCert &client);

/// Moonlight's client id: `d` followed by the first 12 hex characters of the
/// sha256 of the certificate's DER encoding. Stable per certificate.
/// Throws std::runtime_error when the string is not a certificate.
std::string device_id(const std::string &client_pem);

} // namespace couchdogs
