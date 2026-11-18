// A lone Escape held on a streamed device's keyboard is Home (ADR 0033, amended):
// the same gesture a lone Back held gives a pad.
//
// Every case drives KeyHold on a clock the test chooses, so a one second hold
// takes microseconds and nothing here needs a client, a socket or an app. The
// channel's own wiring (the key datagrams and the hold messages to padd) is
// exercised where it can be: in the cases for the input daemon and padd.

#include <catch2/catch_test_macros.hpp>

#include <chrono>

#include <key_hold.hpp>

using namespace std::chrono_literals;

namespace {

using couchdogs::KeyHold;
using TimePoint = KeyHold::TimePoint;

/// A keyboard key other than Escape: 'A', as Windows virtual-key codes number it.
constexpr int kA = 0x41;
/// Shift and Control: a modifier held with Escape means it is not lone.
constexpr int kShift = 0x10;
constexpr int kControl = 0x11;

/// The test's clock: millisecond offsets from a fixed point.
TimePoint at(int ms) { return TimePoint{} + std::chrono::milliseconds{ms}; }

/// Escape down at `ms` for a keyboard with nothing else held.
KeyHold::Actions press(KeyHold &keys, int ms) { return keys.key(KeyHold::kEscape, true, at(ms)); }

KeyHold::Actions release(KeyHold &keys, int ms) { return keys.key(KeyHold::kEscape, false, at(ms)); }

} // namespace

TEST_CASE("a lone Escape held for a second is Home, and the app never sees it", "[control][key]") {
  KeyHold keys;
  REQUIRE_FALSE(press(keys, 0).any());
  // Nothing is shown at the press itself: a tap must never flash a pill.
  REQUIRE_FALSE(keys.tick(at(100)).any());
  // Long enough to be a hold and not a tap (padd's HOLD_NOTICE).
  const auto notice = keys.tick(at(150));
  REQUIRE(notice.hold_start);
  REQUIRE_FALSE(notice.home);
  // One start, not one per tick.
  REQUIRE_FALSE(keys.tick(at(500)).any());
  const auto fire = keys.tick(at(1000));
  REQUIRE(fire.home);
  REQUIRE_FALSE(fire.hold_cancel); // padd takes the progress away itself
  // The rest of that press is swallowed: a release, and a tick later on.
  REQUIRE_FALSE(release(keys, 1200).any());
  REQUIRE_FALSE(keys.tick(at(1500)).any());
}

TEST_CASE("a lone Escape let go early reaches the app as a tap", "[control][key]") {
  KeyHold keys;
  press(keys, 0);
  REQUIRE(keys.tick(at(200)).hold_start);
  const auto up = release(keys, 400);
  REQUIRE(up.escape_down); // the tap's press goes down at the release
  REQUIRE_FALSE(up.escape_up);
  REQUIRE(up.hold_cancel); // and the pill it showed goes away
  REQUIRE_FALSE(up.home);
  // The up waits TAP_HOLD, because an app that polls once a frame misses both.
  REQUIRE_FALSE(keys.tick(at(430)).any());
  const auto tap = keys.tick(at(450));
  REQUIRE(tap.escape_up);
  REQUIRE_FALSE(tap.home);
  REQUIRE_FALSE(keys.tick(at(2000)).any());
}

TEST_CASE("a tap shorter than the notice shows no progress at all", "[control][key]") {
  KeyHold keys;
  press(keys, 0);
  const auto up = release(keys, 100);
  REQUIRE(up.escape_down);
  REQUIRE_FALSE(up.hold_cancel); // there was nothing to take away
  REQUIRE(keys.tick(at(150)).escape_up);
}

TEST_CASE("Moonlight's key repeat neither restarts the hold nor breaks it", "[control][key]") {
  KeyHold keys;
  press(keys, 0);
  // A held key arrives as repeated presses; none of them is a new press.
  REQUIRE_FALSE(press(keys, 200).any());
  REQUIRE_FALSE(press(keys, 700).any());
  REQUIRE_FALSE(keys.tick(at(400)).home);
  REQUIRE(keys.tick(at(1000)).home); // still one second from the first press
  REQUIRE_FALSE(press(keys, 1200).any()); // a repeat after Home changes nothing
  REQUIRE_FALSE(keys.tick(at(1300)).any());
}

TEST_CASE("another key while Escape is held passes it on at once", "[control][key]") {
  KeyHold keys;
  press(keys, 0);
  REQUIRE(keys.tick(at(200)).hold_start);
  const auto joined = keys.key(kA, true, at(400));
  // The app gets Escape down first, then the key that ended the hold.
  REQUIRE(joined.escape_down);
  REQUIRE(joined.key_down);
  REQUIRE(joined.hold_cancel);
  REQUIRE_FALSE(joined.home);
  // Escape is an ordinary key from here: its release is the app's, and no hold
  // completes however long the keyboard says it was held.
  REQUIRE_FALSE(keys.tick(at(2000)).any());
  const auto up = release(keys, 2500);
  REQUIRE(up.escape_up);
  REQUIRE_FALSE(up.escape_down); // no tap: the app already has the press
  REQUIRE_FALSE(up.home);
  REQUIRE(keys.key(kA, false, at(2600)).key_up);
}

TEST_CASE("Escape held with a modifier or another key is not lone", "[control][key]") {
  SECTION("the modifier went down first") {
    KeyHold keys;
    REQUIRE(keys.key(kControl, true, at(0)).key_down);
    const auto escape = press(keys, 100);
    REQUIRE(escape.escape_down); // straight to the app: Ctrl+Escape is the app's
    REQUIRE_FALSE(keys.tick(at(1500)).any());
    REQUIRE(keys.key(kControl, false, at(1600)).key_up);
    REQUIRE(release(keys, 1700).escape_up);
  }
  SECTION("the modifier joined the held Escape") {
    KeyHold keys;
    press(keys, 0);
    const auto shift = keys.key(kShift, true, at(300));
    REQUIRE(shift.escape_down); // Escape was held back, so it goes on now
    REQUIRE(shift.key_down);
    REQUIRE(release(keys, 2000).escape_up);
  }
}

TEST_CASE("a release that Home already answered is swallowed, and the next press holds again",
          "[control][key]") {
  KeyHold keys;
  press(keys, 0);
  REQUIRE(keys.tick(at(1000)).home);
  REQUIRE_FALSE(release(keys, 1000).any());
  // A fresh press is a fresh hold.
  REQUIRE_FALSE(press(keys, 2000).any());
  REQUIRE_FALSE(keys.tick(at(2100)).home);
  REQUIRE(keys.tick(at(3000)).home);
}

TEST_CASE("a press before the passed-on tap's release ends the tap first", "[control][key]") {
  KeyHold keys;
  press(keys, 0);
  REQUIRE(release(keys, 100).escape_down); // a tap is down, its up is due at 150
  const auto again = press(keys, 120);
  REQUIRE(again.escape_up); // one key never goes down twice
  REQUIRE_FALSE(again.escape_down); // and this press is a hold of its own
  REQUIRE_FALSE(keys.tick(at(140)).any()); // the old tap's up already went
  REQUIRE(keys.tick(at(1120)).home);
}

TEST_CASE("a client gone mid hold takes its progress away, and a new press holds again",
          "[control][key]") {
  KeyHold keys;
  press(keys, 0);
  REQUIRE(keys.tick(at(200)).hold_start);
  const auto gone = keys.drop();
  REQUIRE(gone.hold_cancel);
  REQUIRE_FALSE(gone.escape_down); // the app never had this Escape
  REQUIRE_FALSE(keys.tick(at(1500)).any()); // and no Home for a client that left
  REQUIRE_FALSE(keys.drop().any()); // nothing showing, nothing to cancel
  REQUIRE_FALSE(press(keys, 2000).any());
  REQUIRE(keys.tick(at(3000)).home);
}
