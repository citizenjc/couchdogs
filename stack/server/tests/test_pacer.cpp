// Couchdogs' frame pacer (M6a Task 6): one frame per tick at the client's fps.
//
// The cases the brief names, plus the one the dispatch adds for stopping a
// stream and one for a pacer that fell behind. Ours, not copied: Wolf kept its
// frame timing inside the GStreamer pipeline (and repeated frames in a
// keepalive element), so there is no upstream case to port. Every case runs on
// a fake clock, so a minute of ticks takes microseconds.

#include <catch2/catch_test_macros.hpp>

#include <atomic>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <memory>
#include <optional>
#include <thread>
#include <utility>
#include <vector>

#include <capture.hpp>
#include <pacer.hpp>

using namespace std::chrono_literals;

namespace {

using SteadyTime = std::chrono::steady_clock::time_point;

/// A clock the test drives: a sleep jumps the fake time straight to the deadline
/// and then runs whatever the test asked for at that moment, so no case waits in
/// real time.
class FakeClock final : public couchdogs::Clock {
public:
  using Hook = std::function<void()>;

  SteadyTime now() override { return now_; }

  void sleep_until(SteadyTime deadline) override {
    if (deadline > now_) {
      now_ = deadline;
    }
    ++sleeps_;
    if (hook_) {
      hook_();
    }
  }

  /// Runs `hook` after every sleep. It is how a case makes a frame arrive, or
  /// cancels the pacer, while `next` is waiting.
  void after_sleep(Hook hook) { hook_ = std::move(hook); }

  /// Time jumped forward under the pacer's feet, as a descheduled process sees it.
  void jump(std::chrono::milliseconds by) { now_ += by; }

  int sleeps() const { return sleeps_; }

private:
  SteadyTime now_{};
  Hook hook_;
  int sleeps_ = 0;
};

/// A capture without a PipeWire daemon behind it: it hands out the newest frame
/// the test published, and nothing before the first.
class FakeSource final : public couchdogs::FrameSource {
public:
  couchdogs::Frame publish(std::uint8_t mark) {
    couchdogs::Frame frame;
    frame.width = 4;
    frame.height = 4;
    frame.stride = 16;
    frame.drm_format = couchdogs::kDrmFormatXrgb8888;
    frame.data = std::make_shared<std::vector<std::uint8_t>>(16, mark);
    // Distinct capture times, so a repeat can be told from a fresh frame.
    frame.at = SteadyTime{} + std::chrono::milliseconds(capture_ms_++);
    frames_.push_back(frame);
    return frame;
  }

  std::optional<couchdogs::Frame> latest() override {
    if (frames_.empty()) {
      return std::nullopt;
    }
    return frames_.back();
  }

private:
  std::vector<couchdogs::Frame> frames_;
  int capture_ms_ = 0;
};

/// 50 fps on purpose: a tick is exactly 20 ms, so the time expectations are exact.
constexpr int kFps = 50;
constexpr auto kTick = 20ms;

/// The real clock, with a count of the sleeps it has entered: the one threaded
/// case has to cancel while `next` is genuinely blocked in a sleep, and a thread
/// that sleeps has no other way of saying so.
class SleepingClock final : public couchdogs::Clock {
public:
  SteadyTime now() override { return steady_.now(); }

  void sleep_until(SteadyTime deadline) override {
    sleeps_.fetch_add(1, std::memory_order_acq_rel);
    steady_.sleep_until(deadline);
  }

  int sleeps() const { return sleeps_.load(std::memory_order_acquire); }

private:
  couchdogs::SteadyClock steady_;
  std::atomic<int> sleeps_{0};
};

} // namespace

TEST_CASE("pacer repeats last frame", "[pacer]") {
  FakeClock clock;
  couchdogs::Pacer pacer(kFps, clock);
  FakeSource source;

  // The first tick waits for, and sends, the first frame.
  const auto start = clock.now();
  const auto first = source.publish(0x11);
  auto frame = pacer.next(source);
  REQUIRE(frame);
  REQUIRE(frame->data == first.data);
  REQUIRE(frame->at == first.at);
  REQUIRE(clock.sleeps() == 0);

  // A static screen sends nothing for ten ticks (Gamescope sends on change), and
  // the client still gets ten frames: the same buffer and the same capture time,
  // not a fresh copy and not a stall that would hit its 7 s timeout.
  for (int tick = 0; tick < 10; ++tick) {
    auto repeated = pacer.next(source);
    REQUIRE(repeated);
    REQUIRE(repeated->data == frame->data);
    REQUIRE(repeated->at == frame->at);
    REQUIRE(repeated->width == frame->width);
  }

  REQUIRE(clock.now() - start == 10 * kTick);
}

TEST_CASE("pacer takes the newest frame", "[pacer]") {
  FakeClock clock;
  couchdogs::Pacer pacer(kFps, clock);
  FakeSource source;

  const auto first = source.publish(0x11);
  REQUIRE(pacer.next(source)->data == first.data);

  // Three frames arrive between two ticks: the tick sends the last one, and the
  // two before it are dropped rather than queued behind it.
  source.publish(0x22);
  source.publish(0x33);
  const auto newest = source.publish(0x44);
  auto frame = pacer.next(source);
  REQUIRE(frame);
  REQUIRE(frame->data == newest.data);
  REQUIRE(frame->at == newest.at);
  REQUIRE(frame->data != first.data);
  REQUIRE(frame->data->at(0) == 0x44);
}

TEST_CASE("pacer waits for the first frame", "[pacer]") {
  FakeClock clock;
  couchdogs::Pacer pacer(kFps, clock);
  FakeSource source;

  // The screen has published nothing yet: the first tick must wait for a frame
  // rather than send an empty one. The frame arrives on the third sleep.
  couchdogs::Frame arrived;
  clock.after_sleep([&] {
    if (clock.sleeps() == 3) {
      arrived = source.publish(0x55);
    }
  });

  auto frame = pacer.next(source);
  REQUIRE(frame);
  REQUIRE(frame->data == arrived.data);
  REQUIRE(clock.sleeps() >= 3);
  REQUIRE(clock.now() > SteadyTime{});
}

TEST_CASE("pacer cancel wakes a waiting next", "[pacer]") {
  FakeClock clock;
  couchdogs::Pacer pacer(kFps, clock);
  FakeSource source;

  SECTION("While it is still waiting for the first frame") {
    // No frame ever arrives; the pacer is stopped from the other side while it
    // waits, and must come back empty instead of waiting for a frame that a
    // relaunch will never get from a screen that is going away.
    clock.after_sleep([&] {
      if (clock.sleeps() == 3) {
        pacer.cancel();
      }
    });

    REQUIRE_FALSE(pacer.next(source));
    REQUIRE(pacer.cancelled());
  }

  SECTION("Between two ticks") {
    const auto first = source.publish(0x66);
    REQUIRE(pacer.next(source)->data == first.data);

    pacer.cancel();
    REQUIRE_FALSE(pacer.next(source));
    // A stopped pacer stays stopped: Task 8 replaces the stream, it does not
    // restart this one.
    REQUIRE_FALSE(pacer.next(source));
  }
}

TEST_CASE("pacer cancel from another thread wakes next", "[pacer]") {
  // The one case with real threads and real sleeps: it is the path Task 8 uses to
  // stop a stream (a screen is torn down from another thread while the stream
  // thread waits for a frame), and no fake clock can show that the wait comes
  // back. Costs a few ms of real time.
  // 1 fps on purpose: the tick is a second away, so the wait for a first frame is
  // a long sleep. With the 5 ms slices a cancel is noticed within a few ms; a
  // pacer that slept the whole second would take about a second to come back, and
  // on a screen that never sends a frame that is a launch that hangs.
  constexpr int kSlowFps = 1;
  SleepingClock clock;
  couchdogs::Pacer pacer(kSlowFps, clock);
  FakeSource source; // publishes nothing, so next() waits for the first frame

  std::optional<couchdogs::Frame> result;
  std::thread stream([&] { result = pacer.next(source); });

  // Wait for next() to be inside a real sleep, not merely between its source
  // check and the first sleep: a cancel at that point would only prove that the
  // flag is read once, not that a sleeping wait is woken.
  const auto spin_deadline = std::chrono::steady_clock::now() + 2s;
  while (clock.sleeps() == 0 && std::chrono::steady_clock::now() < spin_deadline) {
    std::this_thread::yield();
  }
  REQUIRE(clock.sleeps() > 0);

  const auto before = std::chrono::steady_clock::now();
  pacer.cancel();
  stream.join();
  const auto waited = std::chrono::steady_clock::now() - before;

  REQUIRE_FALSE(result);
  REQUIRE(pacer.cancelled());
  // A wait sleeps in kCancelCheckInterval slices, so this bound is wide (20 times
  // the slice) and still fails on a pacer that only looks at the flag once per
  // tick, or never.
  REQUIRE(waited < 100ms);
}

TEST_CASE("pacer re-anchors instead of bursting", "[pacer]") {
  FakeClock clock;
  couchdogs::Pacer pacer(kFps, clock);
  FakeSource source;

  const auto first = source.publish(0x77);
  REQUIRE(pacer.next(source)->data == first.data);

  // The host deschedules the pacer for 100 ms while it waits for its second tick:
  // five ticks' worth of time goes by at once.
  clock.after_sleep([&] {
    if (clock.sleeps() == 1) {
      clock.jump(100ms);
    }
  });
  REQUIRE(pacer.next(source));

  // The next tick waits a full period again. Without re-anchoring its deadline
  // would still be in the past, and it would send the frames it missed back to
  // back, which the client can only drop.
  const auto before = clock.now();
  const int sleeps_before = clock.sleeps();
  REQUIRE(pacer.next(source));
  REQUIRE(clock.now() - before == kTick);
  REQUIRE(clock.sleeps() > sleeps_before);
}