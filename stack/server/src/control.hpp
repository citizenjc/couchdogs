// Couchdogs' Moonlight control channel (M6a Task 9): ENet on BASE_PORT + 10,
// where SETUP sent the client, carrying its pads, its IDR requests and the
// termination packet.
//
// Adapted from Wolf (games-on-whales/wolf, MIT) src/moonlight-server/control/
// control.cpp and the controller parts of src/moonlight-server/control/
// input_handler.cpp at dfbcda0; changes: a connection is matched on its connect
// data only (Wolf fell back to the client's IP, which let one device take
// another's session), a launch that ends is announced to this channel instead of
// through Wolf's event bus, input is handed to padd as datagrams instead of to
// inputtino inside the session (ADR 0013), rumble and terminations queue onto the
// channel's own thread instead of being written from Wolf's threads, every
// received size is checked before it is read (Wolf trusted the client's header),
// and mouse, keyboard, touch, pen, motion and battery are dropped: M6a is a
// pad-only console.

#pragma once

#include <array>
#include <chrono>
#include <cstdint>
#include <functional>
#include <memory>
#include <string>
#include <string_view>
#include <thread>

#include <moonlight/control.hpp>

#include <padd_client.hpp>
#include <session_manager.hpp>

namespace couchdogs {

/// The control channel: one ENet host for every device, one peer per connected
/// client, all of the channel's work on one thread.
///
/// A client connects with the 16 bytes SETUP gave it (Moonlight's connect data),
/// which is how it is matched to its launch and its AES key. Everything it sends
/// afterwards is an encrypted control-stream packet (Moonlight's v2 AES-GCM
/// format); decrypted controller input goes to padd, an IDR request to that
/// device's stream, and a launch that ends (relaunch, cancel, stop_all) sends the
/// client Moonlight's termination packet and disconnects it, releasing every pad
/// the device had. An unknown connect is disconnected at once.
///
/// Thread-safe: start/stop come from the serving thread, on_launch_ended and the
/// rumble callback from whichever thread those run on, and everything that
/// touches ENet runs on this channel's own thread.
class Control {
public:
  /// Moonlight's control port is BASE_PORT + 10, the offset SETUP advertises.
  static constexpr int kPortOffset = 10;

  /// `poll` is how long one ENet service call waits for an event: pad events and
  /// queued rumble go out at this granularity, and stop() waits at most one of
  /// these plus the flush. Keep it far inside Docker's 10 s.
  Control(int port, SessionManager &sessions, PaddClient &padd,
          std::chrono::milliseconds poll = std::chrono::milliseconds(10));
  ~Control();

  Control(const Control &) = delete;
  Control &operator=(const Control &) = delete;

  /// Binds the port in the calling thread, so a taken port is an exception the
  /// caller sees, then serves on its own thread. Registers itself for the
  /// session layer's launch-ended notifications. Throws when ENet cannot start.
  void start();

  /// Stops the thread and the host, after flushing the terminations a stop_all
  /// queued. Safe to call twice; the object can be destroyed afterwards.
  void stop();

  int port() const;

private:
  struct Impl;
  std::unique_ptr<Impl> impl_;
};

/// Serves the control channel until the process ends. Blocks.
void run_control(int port, SessionManager &sessions, PaddClient &padd);

/// One Moonlight control packet, encrypted with a launch's 16-byte key
/// (Moonlight's v2 AES-GCM format: an ENCRYPTED header, the sequence number, the
/// GCM tag, then the ciphertext), as the bytes an ENet packet carries.
///
/// Wolf's equivalent took the key as Moonlight's hex string; ours is the key the
/// launch already stores.
std::string encrypt_control_packet(const std::array<std::uint8_t, 16> &aes_key, std::uint32_t sequence,
                                   std::string_view payload);

/// The plaintext of an encrypted control packet. Throws std::runtime_error when
/// the GCM tag does not check out, which is what a wrong key or tampering looks
/// like. The packet must have been checked with fits_in() first.
std::string decrypt_control_packet(const moonlight::control::ControlEncryptedPacket &packet,
                                   const std::array<std::uint8_t, 16> &aes_key);

} // namespace couchdogs
