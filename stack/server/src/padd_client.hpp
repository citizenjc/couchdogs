// Couchdogs' side of the padd link (M6a Task 9): the control channel turns a
// remote device's Moonlight pads into the same arrive/state/leave datagrams that
// padd's router uses for the TV's physical pads, tells padd about a keyboard's
// lone Escape hold (ADR 0033, amended), and padd's rumble comes back here.
//
// Ours, not copied: Wolf built an inputtino pad inside the session process, but
// in Couchdogs the pads live in padd (ADR 0013), so a remote pad has to be handed
// over. Two Unix datagram sockets in the directory the two containers share do
// it: padd binds `remote.sock` (we send pad events to it) and we bind
// `server.sock` (padd sends rumble to it). A missing peer socket is not an
// error, only a lost datagram: either side may start first or restart alone.

#pragma once

#include <chrono>
#include <cstdint>
#include <filesystem>
#include <functional>
#include <memory>
#include <string>

#include <moonlight/control.hpp>

namespace couchdogs {

/// Sends Moonlight pad state to padd and receives its rumble callbacks and hold
/// notices (ADR 0033). A keyboard's lone Escape is reported the other way: padd
/// owns what Home means, so it hears about that hold from here.
///
/// Called from two places: the control channel sends from its ENet thread, and
/// on_rumble runs on this object's own reader thread. Sending is one datagram
/// per call, so no lock is needed between them.
class PaddClient {
public:
  /// One rumble from padd: the device, Moonlight's pad number, and inputtino's
  /// low (strong) and high (weak) frequencies.
  using Rumble = std::function<void(const std::string &device, int pad, std::uint16_t low, std::uint16_t high)>;

  /// A hold on the device's own pads started (`down`) or ended: padd detects it
  /// for the Home/Leave gesture, and the stream that shows another screen draws
  /// its progress locally (marker.hpp). `duration` is how long the full hold
  /// takes, so the fill finishes with the action.
  using Hold = std::function<void(const std::string &device, bool down, std::chrono::milliseconds duration)>;

  /// `directory` is the volume padd shares with us (PADD_SOCKET_DIR).
  explicit PaddClient(std::filesystem::path directory);
  ~PaddClient();

  PaddClient(const PaddClient &) = delete;
  PaddClient &operator=(const PaddClient &) = delete;

  /// Binds server.sock (creating the directory if missing, unlinking a stale
  /// socket file first) and starts the rumble reader. Throws when the socket
  /// cannot be bound: the caller logs it and the server keeps serving without
  /// remote pads, which is better than no server.
  void start();

  /// Stops the reader and closes both sockets. Safe to call twice.
  void stop();

  /// The rumble handler, called on the reader thread. Set it before start().
  void on_rumble(Rumble handler);

  /// The hold handler, called on the reader thread. Set it before start().
  void on_hold(Hold handler);

  /// The pad appeared: Moonlight's CONTROLLER_ARRIVAL, or the first state of a
  /// client that sends none. `family` is the pad's face-button family
  /// ("xbox", "playstation" or "nintendo"), for the shell's labels (ADR 0046).
  void arrive(const std::string &device, int pad, const std::string &family = "xbox");

  /// One Moonlight controller state for `pad`.
  void state(const std::string &device, int pad,
             const moonlight::control::pkts::CONTROLLER_MULTI_PACKET &packet);

  /// Moonlight's battery report for `pad` (the controller indicator): the
  /// percentage (-1 when the client does not know it, sent as null) and
  /// whether it charges.
  void battery(const std::string &device, int pad, int percent, bool charging);

  /// The pad is gone: the launch ended, the peer left, or the client dropped it.
  void leave(const std::string &device, int pad);

  /// What padd does with a streamed device's keyboard hold (ADR 0033, amended):
  /// show the progress its lone Back shows, take it away, or go Home on the
  /// device's own screen.
  enum class KeyHoldOp { start, cancel, home };

  /// The device's lone Escape, held on its keyboard: padd decides Home or Leave
  /// and calls the runner, so a keyboard goes Home by the one path a pad does.
  void key_hold(const std::string &device, KeyHoldOp op);

private:
  struct Impl;
  std::unique_ptr<Impl> impl_;
};

/// Where the shared sockets live: PADD_SOCKET_DIR, or `/run/couchdogs-padd`.
std::filesystem::path padd_socket_dir();

} // namespace couchdogs
