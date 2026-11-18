// A streamed device's Escape, held alone, is Home (ADR 0033, amended): a Mac with
// only a keyboard and a trackpad has no pad to hold Guide or a lone Back on, so
// its keyboard gets the same gesture.
//
// What Home means belongs to padd: its router already holds a lone Back, decides
// Home or Leave from the join map, and owns the progress pill. This class owns
// only when: whether Escape is lone, how long it has been held, and what the app
// is allowed to see meanwhile. It is pure, so a test drives it with its own clock
// and no socket, client or app.

#pragma once

#include <chrono>
#include <set>

namespace couchdogs {

class KeyHold {
public:
  using Clock = std::chrono::steady_clock;
  using TimePoint = Clock::time_point;

  /// Moonlight's Windows virtual-key code for Escape.
  static constexpr int kEscape = 0x1B;
  /// padd's router.py numbers, so a keyboard hold feels like a pad's: LONG_HOLD,
  /// HOLD_NOTICE and TAP_HOLD.
  static constexpr std::chrono::milliseconds kHold{1000};
  static constexpr std::chrono::milliseconds kNotice{150};
  static constexpr std::chrono::milliseconds kTap{50};

  /// What one key event or one tick asks the control channel to do, in the order
  /// it must be done: an Escape passed on goes before the key that ended its
  /// hold, because that is the order the client sent.
  struct Actions {
    bool escape_down = false;  ///< send Escape down to the screen's input daemon
    bool escape_up = false;    ///< send Escape up
    bool key_down = false;     ///< send the event's own key down (an Escape event sends nothing here)
    bool key_up = false;       ///< send it up
    bool hold_start = false;   ///< tell padd to show the hold's progress
    bool hold_cancel = false;  ///< tell padd to take it away
    bool home = false;         ///< tell padd: Home, as its lone Back would

    bool any() const {
      return escape_down || escape_up || key_down || key_up || hold_start || hold_cancel || home;
    }
  };

  /// One key of the device's keyboard: `vk` is a Windows virtual-key code and
  /// `down` a press (Moonlight repeats the press while the key is held).
  Actions key(int vk, bool down, TimePoint now);

  /// The hold's own timing, which waits for no key event: the progress notice,
  /// Home, and a passed-on tap's release.
  Actions tick(TimePoint now);

  /// The client is gone: forget every key and any press of ours. Only padd has to
  /// hear (a `hold_cancel` if this press's progress shows), because the input
  /// daemon is told to let go of the device's keys on its own; without it padd
  /// keeps the device's hold and shows no pill for its next one.
  Actions drop();

private:
  /// Which press this is.
  enum class State {
    kIdle,   ///< no Escape press of ours
    kLone,   ///< Escape is down and held back; the hold is running
    kPassed, ///< Escape is down and the app has it: not lone, or another key joined
    kFired,  ///< Home went for this press, so its release is swallowed
    kTap,    ///< let go early: the tap's down was sent, its up is still due
  };

  State state_ = State::kIdle;
  /// Every key the client has down, by virtual-key code: what makes Escape lone.
  std::set<int> held_;
  bool shown_ = false;    ///< padd has this press's progress
  TimePoint since_{};     ///< the lone Escape went down at
  TimePoint tap_at_{};    ///< a passed-on tap's up is due at
};

} // namespace couchdogs
