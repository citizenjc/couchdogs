// A lone Escape held on a streamed device's keyboard (ADR 0033, amended). See
// key_hold.hpp for what it owns and what it leaves to padd.

#include <key_hold.hpp>

namespace couchdogs {

KeyHold::Actions KeyHold::key(int vk, bool down, TimePoint now) {
  Actions actions;
  if (vk != kEscape) {
    if (down) {
      held_.insert(vk);
      if (state_ == State::kLone) {
        // Another key while Escape is held, a modifier among them: Escape is an
        // ordinary key from here on, and it goes on before the key that ended the
        // hold (Actions' order).
        actions.escape_down = true;
        state_ = State::kPassed;
        if (shown_) {
          shown_ = false;
          actions.hold_cancel = true;
        }
      }
      actions.key_down = true;
    } else {
      held_.erase(vk);
      actions.key_up = true;
    }
    return actions;
  }

  if (down) {
    if (held_.contains(kEscape)) {
      return actions; // Moonlight repeats a press while the key is held: not a new press
    }
    held_.insert(kEscape);
    if (state_ == State::kTap) {
      // The app still has the previous tap down: it ends before this press, or
      // the app would see two downs of one key.
      actions.escape_up = true;
      state_ = State::kIdle;
    }
    if (held_.size() > 1) {
      // A key is already down, so this Escape is that key's (Ctrl, Alt, Shift,
      // Cmd or any other): the app gets it at once and there is no hold.
      state_ = State::kPassed;
      actions.escape_down = true;
    } else {
      state_ = State::kLone;
      since_ = now;
      // Held back: nothing reaches the app unless this becomes a tap or a Home.
    }
    return actions;
  }

  // Escape released.
  held_.erase(kEscape);
  if (state_ == State::kLone) {
    // Let go before the hold completed: the app gets the Escape it asked for, as
    // a tap. Down now and up kTap later, because an app that polls once a frame
    // misses a press and a release sent back to back.
    if (shown_) {
      shown_ = false;
      actions.hold_cancel = true;
    }
    actions.escape_down = true;
    tap_at_ = now + kTap;
    state_ = State::kTap;
    return actions;
  }
  if (state_ == State::kPassed) {
    actions.escape_up = true;
    state_ = State::kIdle;
  } else if (state_ == State::kFired) {
    // Home already went: the rest of that press goes nowhere.
    state_ = State::kIdle;
  }
  // kIdle and kTap: an Escape up with no press of ours behind it changes nothing.
  return actions;
}

KeyHold::Actions KeyHold::tick(TimePoint now) {
  Actions actions;
  if (state_ == State::kLone) {
    const auto held_for = now - since_;
    if (held_for >= kHold) {
      // The hold completed. padd takes the progress away as it goes Home, so no
      // pill starts where the action ends in the same instant.
      shown_ = false;
      state_ = State::kFired;
      actions.home = true;
      return actions;
    }
    if (!shown_ && held_for >= kNotice) {
      // Long enough to be a hold and not a tap: the pill shows now, and once.
      shown_ = true;
      actions.hold_start = true;
    }
  }
  if (state_ == State::kTap && now >= tap_at_) {
    state_ = State::kIdle;
    actions.escape_up = true;
  }
  return actions;
}

KeyHold::Actions KeyHold::drop() {
  Actions actions;
  actions.hold_cancel = shown_;
  *this = KeyHold{};
  return actions;
}

} // namespace couchdogs
