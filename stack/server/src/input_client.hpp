// Couchdogs' side of the input daemon (ADR 0028): a device's Moonlight mouse,
// scroll, keyboard and touch become JSON datagrams for the screen that device is
// watching (its own, or the one it joined), beside that screen's PipeWire socket.
//
// Ours, not copied: Wolf injected into inputtino devices inside the session
// process, which device screens cannot have (headless Gamescope has no libinput).
//
// One unbound Unix datagram socket, like padd_client's sending half: the daemon
// lives in the screen's container, so we only ever sendto. A socket that is not
// there (a screen still starting, or one whose daemon died) costs the datagram and
// is logged once per streak, never the payload: these datagrams are a person's
// keystrokes.

#pragma once

#include <cstddef>
#include <filesystem>
#include <memory>
#include <string_view>

namespace couchdogs {

/// The most a datagram may be; the daemon ignores anything larger.
inline constexpr std::size_t kMaxInputDatagram = 4096;

/// The daemon's socket for a screen, from that screen's PipeWire socket: both
/// live in the screen's runtime dir, which the server already mounts for the
/// capture (`<device>/run` on the screens volume, `/run/couchdogs-tv` for the
/// TV). Empty in, empty out.
std::filesystem::path input_socket_for(const std::filesystem::path &screen_pipewire_socket);

/// What a send does when the daemon's datagram queue is full (EAGAIN: the kernel
/// refuses once `net.unix.max_dgram_qlen` datagrams wait). A move is worth
/// nothing a moment later, so it goes; a button, a key, text or a finger's up is
/// state the app would keep, so it waits a few milliseconds instead, within a
/// per-second budget for the whole channel (a frozen daemon must not block every
/// device's pads).
enum class InputDelivery {
  kDropWhenFull,
  kRetryWhenFull,
};

/// Sends datagrams to one screen's `couchdogs-input`. Called from the control
/// channel's ENet thread only, so it needs no lock.
class InputClient {
public:
  InputClient();
  ~InputClient();

  InputClient(const InputClient &) = delete;
  InputClient &operator=(const InputClient &) = delete;

  /// Creates the non-blocking sending socket. Throws when there is none, which
  /// the caller logs: without it a device has no touch, mouse or keys.
  void start();

  /// Closes the socket. Safe to call twice.
  void stop();

  /// Whether start() got a socket.
  bool started() const;

  /// One datagram, already serialized (JSON). Dropped when the daemon is not
  /// listening, and when its queue is full unless `delivery` says to retry.
  /// Never logged: it carries keys and text.
  void send(const std::filesystem::path &input_socket, std::string_view datagram,
            InputDelivery delivery = InputDelivery::kDropWhenFull);

  /// `{"op":"release","dev":<device>}`: whatever buttons and keys that screen's
  /// daemon holds for one device, let go. Sent when a device leaves or its stream
  /// moves to another screen, so a held key is not left down in an app nobody is
  /// looking at.
  void release(const std::filesystem::path &input_socket, std::string_view device);

private:
  struct Impl;
  std::unique_ptr<Impl> impl_;
};

} // namespace couchdogs
