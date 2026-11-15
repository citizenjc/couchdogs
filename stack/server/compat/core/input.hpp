// Ours, not copied: the one thing Wolf's `moonlight/control.hpp` needs from Wolf's
// `src/core/src/core/input.hpp`, which itself wraps inputtino.
//
// The server links no inputtino on purpose (ADR 0013: the pads live in padd, and
// Wolf's core input header exists to build the virtual devices in the session
// process). The only use in the protocol header is the type of a field of the
// adaptive-trigger packet, which this console does not send (a pad-only M6a
// ignores trigger effects), so the smallest declaration that keeps the packet
// structs compiling is all that is needed here.
#pragma once

#include <cstdint>

namespace inputtino {

class PS5Joypad {
public:
  /// Wolf hands an adaptive-trigger effect back to the client in this packet.
  enum class TriggerEffect : std::uint32_t { OFF = 0 };
};

} // namespace inputtino
