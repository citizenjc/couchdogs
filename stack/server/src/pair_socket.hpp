// Couchdogs' pair socket (M6b Task 1): how the TV shell sees which devices are
// waiting for a PIN and enters one, without reaching the server's loopback port
// (the server is on the host network, the shell on the compose bridge).
//
// Ours, not copied: Wolf served the PIN on a page of its own, so it had no second
// machine to hand it to and no socket to offer.

#pragma once

#include <cstddef>
#include <filesystem>
#include <memory>
#include <string>

#include <http.hpp>

namespace couchdogs {

/// Where the socket lives: PAIR_SOCKET_DIR, or `/run/couchdogs-pair`, the volume
/// the server and the shell share (see stack/compose.yml).
std::filesystem::path pair_socket_dir();

/// The line-JSON API the shell's backend reads, one request per connection and
/// then the server closes (M6b, design notes; devices in ADR 0029):
///
///   {"op":"list"}                          -> {"pending":[{"id","name","address","waiting_s"}]}
///   {"op":"pin","id":"<id>","pin":"1234","name":"Phone"?}
///                                          -> {"ok":true} | {"error":"<fixed text>"}
///   {"op":"devices"}                       -> {"devices":[{"id","name"}]}
///   {"op":"rename","id":"<id>","name":"Phone"}
///                                          -> {"ok":true} | {"error":"<fixed text>"}
///   {"op":"forget","id":"<id>"}           -> {"ok":true} | {"error":"<fixed text>"}
///
/// Anything else answers `{"error":"unknown op"}`; a line over 4096 bytes answers
/// `{"error":"line too long"}`; a PIN under an id nobody waits under answers
/// `{"error":"no longer waiting"}` (the device gave up, or the shell's card is
/// stale); a PIN that is not four digits answers `{"error":"the PIN must be 4
/// digits"}`. `name` on `pin` is the card's pick (Handheld, Phone, Tablet,
/// Laptop, PC), left out to keep the device's DNS name; on `rename` the TV
/// offers the same five kinds but any text is taken: the server drops control
/// and bidi format characters, cuts it to 32 bytes and makes it unique
/// ("Phone 2"), and a name with nothing left in it answers `{"error":"give the
/// device a name"}`. Rename and forget name a paired device by its id from
/// `devices`; an id nobody is paired under answers `{"error":"no such device"}`,
/// and a clients.json that cannot be written answers `{"error":"could not save
/// it"}` (and changes nothing). The error texts are shown on a home screen, so they
/// are sentences.
///
/// Runs on its own thread. Constructing it binds the socket (creating the
/// directory and unlinking a stale socket file first) and throws when it cannot,
/// so the caller can log that and keep serving: a TV that cannot enter a PIN is
/// still a TV that streams.
class PairSocket {
public:
  /// Binds `<directory>/pair.sock` 0666 (the shell's uid has to connect; the
  /// volume is the boundary) and serves it on a thread of its own.
  PairSocket(Pairing &pairing, std::filesystem::path directory);
  ~PairSocket();

  PairSocket(const PairSocket &) = delete;
  PairSocket &operator=(const PairSocket &) = delete;

  /// Stops the thread and closes the socket. Safe to call twice. The socket file
  /// is left behind: the next start unlinks it.
  void stop();

  /// The socket file, for the log line.
  std::filesystem::path path() const;

private:
  struct Impl;
  std::unique_ptr<Impl> impl_;
};

} // namespace couchdogs
