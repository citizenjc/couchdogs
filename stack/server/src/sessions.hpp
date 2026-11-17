// What the Moonlight endpoints ask of a stream (M6a Task 3). The HTTP(S) layer
// only negotiates: Task 8 implements these three calls on top of the screen
// manager, so the endpoints can be tested without a PipeWire screen, an encoder
// or a runner.
//
// Ours, not copied: Wolf keeps this inside its event bus and immer session
// atoms (src/moonlight-server/state/sessions.hpp at dfbcda0), which drags the
// whole runner state into the REST layer.

#pragma once

#include <array>
#include <cstdint>
#include <string>

namespace couchdogs {

/// Everything a Moonlight launch (/launch or /resume) hands to a stream.
/// Field names follow the client's query string; see http.cpp for the parsing.
struct LaunchRequest {
  /// device_id() of the client certificate: the screen and containers this
  /// launch owns are named after it.
  std::string device;
  /// The paired client's name (its pairing record's), empty when it has none:
  /// the runner titles the device's screen with it on the TV (M6c step 2).
  std::string name;
  int width = 0;
  int height = 0;
  int fps = 0;
  /// Moonlight's `rikey`: 16 bytes, already in the byte order the AES-128 CBC
  /// packet encryption uses (Wolf stores the hex string and converts it the
  /// same way).
  std::array<uint8_t, 16> aes_key{};
  /// Moonlight's `rikeyid` as a number: the packet IV is derived from it.
  uint32_t aes_key_id = 0;
  int audio_channels = 0;
  /// The address the client connected from, for the RTSP session match.
  std::string client_ip;
  /// The address this server was reached on, for the RTSP url the launch answers
  /// with: a client on the LAN cannot dial 127.0.0.1 or the name it looked the
  /// host up by (Wolf's sessionUrl0).
  std::string server_ip;
};

/// The streams a device can have. One stream per device; there is no shared
/// session to resume, so launch always starts a fresh stream of that device's
/// screen (Task 8 replaces a running one).
///
/// The endpoints call these from their own server threads, so an implementation
/// must be safe to call from several threads at once. The strings it returns go
/// straight to the client: no key material belongs in them.
class Sessions {
public:
  virtual ~Sessions() = default;

  /// Starts (or replaces) the device's stream and returns the RTSP url the
  /// client must connect to.
  virtual std::string launch(const LaunchRequest &request) = 0;

  /// Ends the device's stream, if any. The screen stays open (Task 8).
  virtual void cancel(const std::string &device) = 0;

  /// Whether the device has a launch: streaming, or left with its screen kept
  /// for a quick /resume. /serverinfo calls that busy, as Sunshine does for an
  /// app still running: Moonlight's Quit ends only when a poll sees the app go
  /// from running to not running, so a device that read "not running" the moment
  /// it left could be stuck on "Quitting" forever (its quit skips /cancel).
  virtual bool running(const std::string &device) = 0;
};

} // namespace couchdogs
