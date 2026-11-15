// Couchdogs' frame pacer (M6a Task 6): one frame per tick, at the fps the client
// asked for, whatever the screen is doing.
//
// A screen only sends a frame when its picture changes (Gamescope publishes on
// change), so a client looking at the home screen would otherwise wait minutes
// for a frame and give up at its 7 s timeout. The pacer repeats the last frame
// on its own clock, which is also what keeps the encoder and the client's
// decoder in step.
//
// Ours, not copied: Wolf kept this in GStreamer's pipeline clock (and its
// keepalive element), which ADR 0015 removes. Here it is a small loop over a
// FrameSource, timed by an injected Clock so a test runs a minute of ticks in
// microseconds.

#pragma once

#include <atomic>
#include <chrono>
#include <optional>

#include <capture.hpp>

namespace couchdogs {

/// The longest wait a pacer sleeps in one go before it checks whether it was
/// cancelled, so cancel() is noticed quickly even between two distant ticks.
inline constexpr std::chrono::milliseconds kCancelCheckInterval{5};

/// The time the pacer keeps. An interface because a test must not wait: the
/// production implementation is SteadyClock, the test's is a fake.
class Clock {
public:
  using time_point = std::chrono::steady_clock::time_point;

  virtual ~Clock() = default;

  virtual time_point now() = 0;

  /// Sleeps until `deadline`, returning at once if it has already passed. May
  /// return late on a loaded machine; the pacer accounts for that.
  virtual void sleep_until(time_point deadline) = 0;
};

/// The real clock: the steady clock and a plain sleep.
class SteadyClock final : public Clock {
public:
  time_point now() override;
  void sleep_until(time_point deadline) override;
};

/// Turns a screen's frames into exactly one frame per tick at `fps`.
///
/// The first call waits for the screen's first frame (a client's decoder has
/// nothing to show before one arrives) and sends it at once. After that every
/// call sleeps to the next tick on a fixed grid, `first tick + k * period`, and
/// sends the newest frame the source has, or the previous one again when none
/// arrived. The grid is fixed rather than "now + period" so the tick rate does
/// not drift; a pacer that falls more than a period behind (the process was
/// descheduled) re-anchors the grid to now instead of sending the frames it
/// missed back to back, which the client could only drop.
///
/// One thread calls next() at a time (the stream's); cancel() may be called from
/// any thread and is the way Task 8 stops a stream. A cancelled pacer stays
/// cancelled: a new stream gets a new pacer.
class Pacer {
public:
  /// `fps` is the client's negotiated frame rate. Throws std::invalid_argument
  /// when it is not positive. The clock must outlive the pacer.
  Pacer(int fps, Clock &clock);

  /// The frame for this tick, or nullopt once cancel() was called (including
  /// when it was called while still waiting for the first frame).
  std::optional<Frame> next(FrameSource &source);

  /// Stops a waiting or later next(). Thread-safe.
  void cancel();

  bool cancelled() const noexcept { return cancelled_.load(std::memory_order_acquire); }

private:
  /// Sleeps to `deadline` in short steps, returning false when cancel() got in
  /// the way.
  bool wait_until(std::chrono::steady_clock::time_point deadline);

  Clock &clock_;
  std::chrono::steady_clock::duration period_;
  /// The deadline of the next tick, once the first frame has been sent.
  std::chrono::steady_clock::time_point next_tick_{};
  bool started_ = false;
  /// The frame handed out last, repeated until the source has a newer one. Its
  /// data pointer is handed out again as it is, never copied.
  Frame last_;
  std::atomic<bool> cancelled_{false};
};

} // namespace couchdogs
