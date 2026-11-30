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

/// The longest device name the household may pick (ADR 0029): five kinds fit
/// with room for a DNS name, and a TV card never has to cut it.
constexpr std::size_t kMaxDeviceName = 32;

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

/// Rewrites clients.json the way add_client does (0600, temporary file, rename).
/// The pair socket's rename and forget use it (ADR 0029).
void save_clients(const std::filesystem::path &state_dir, const std::vector<ClientCert> &clients);

/// The name a person picked, as it is stored (ADR 0029): control characters
/// (and the DEL) removed, trimmed, at most kMaxDeviceName bytes and never cut
/// inside a UTF-8 sequence. Empty when nothing is left, which the caller refuses.
std::string clean_device_name(const std::string &raw);

/// `wanted` made unique among `clients` (names compared case-insensitively,
/// the entry whose PEM is `except_pem` left out): "Handheld", then
/// "Handheld 2", "Handheld 3"... A name already long is cut to make room for
/// the number. A name nobody else has is returned unchanged.
std::string unique_device_name(const std::vector<ClientCert> &clients, const std::string &wanted,
                               const std::string &except_pem = {});

/// Whether a device's name says it has a touch screen (ADR 0052): the PIN
/// card's Handheld, Phone or Tablet, alone or numbered ("Phone 2"), any case.
/// Laptop, PC, a DNS name and any other text say no. The shell's Join icons read
/// the kind from the name the same way (`screenIcon` in shell.js).
bool touch_device_name(const std::string &name);

/// Moonlight's client id: `d` followed by the first 12 hex characters of the
/// sha256 of the certificate's DER encoding. Stable per certificate.
/// Throws std::runtime_error when the string is not a certificate.
std::string device_id(const std::string &client_pem);

} // namespace couchdogs
