// Couchdogs' frame pacer (M6a Task 6). See pacer.hpp for what it is.
//
// Ours, not copied: Wolf paced its frames with GStreamer's pipeline clock, which
// ADR 0015 removes with the rest of GStreamer.

#include <pacer.hpp>

#include <algorithm>
#include <chrono>
#include <stdexcept>
#include <thread>

namespace couchdogs {
namespace {

/// One tick's length. Rounded down to the clock's resolution, which only ever
/// makes a tick a nanosecond short; the grid below keeps that from adding up.
std::chrono::steady_clock::duration period_of(int fps) {
  if (fps <= 0) {
    throw std::invalid_argument("pacer: fps must be positive");
  }
  return std::chrono::duration_cast<std::chrono::steady_clock::duration>(
      std::chrono::duration<double>(1.0 / static_cast<double>(fps)));
}

} // namespace

SteadyClock::time_point SteadyClock::now() { return std::chrono::steady_clock::now(); }

void SteadyClock::sleep_until(time_point deadline) { std::this_thread::sleep_until(deadline); }

Pacer::Pacer(int fps, Clock &clock) : clock_(clock), period_(period_of(fps)) {}

bool Pacer::wait_until(std::chrono::steady_clock::time_point deadline) {
  // In short steps, because cancel() has no way to wake a clock's sleep: a tick
  // an hour away (or a screen that never draws) must still be stoppable within
  // kCancelCheckInterval.
  while (!cancelled()) {
    const auto now = clock_.now();
    if (now >= deadline) {
      return true;
    }
    clock_.sleep_until(std::min(deadline, now + kCancelCheckInterval));
  }
  return false;
}

std::optional<Frame> Pacer::next(FrameSource &source) {
  if (!started_) {
    // The first tick waits for the screen's first frame: a client's decoder
    // cannot start on an empty tick, and one that has drawn nothing yet has no
    // frame to repeat.
    while (!cancelled()) {
      if (auto frame = source.latest()) {
        last_ = *frame;
        started_ = true;
        next_tick_ = clock_.now() + period_;
        return last_;
      }
      if (!wait_until(clock_.now() + period_)) {
        return std::nullopt;
      }
    }
    return std::nullopt;
  }

  if (!wait_until(next_tick_)) {
    return std::nullopt;
  }
  // The newest frame, or the one sent last: a frame repeats by handing out the
  // same data pointer, never a copy of it.
  if (auto frame = source.latest()) {
    last_ = *frame;
  }

  next_tick_ += period_;
  const auto now = clock_.now();
  if (now > next_tick_) {
    // More than a period late (the process was descheduled, or a sleep returned
    // late): re-anchor the grid to now. Keeping the old deadline would send the
    // ticks that were missed back to back, and the client can only drop them.
    next_tick_ = now + period_;
  }
  return last_;
}

void Pacer::cancel() { cancelled_.store(true, std::memory_order_release); }

} // namespace couchdogs
