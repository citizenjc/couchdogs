# 0052: A device paired as a touch kind draws no pointer for its finger

Status: Accepted (owner, 2026-11-30). Amends ADR 0028 and ADR 0051.

## Context

The owner saw the drawn mouse pointer on the phone's stream. Moonlight Android sends a finger as an absolute move and a left click (ADR 0051), so the server took every tap for a mouse and drew `pointer.png` (ADR 0028). Laptops and PCs must keep their pointer, and stock Moonlight must work: the fix cannot need our client fork. Moonlight's protocol says nothing about the device's screen, but the PIN card already asks what the device is (ADR 0029) and stores the answer as its name.

## Decision

A device whose name is a Handheld, Phone or Tablet kind ("Phone", "Phone 2", any case; `touch_device_name` in `state.hpp`, the same reading as the Join page's icons) gets a touch-screen stream: an absolute move updates the pointer's position without drawing it, and a click or scroll after an absolute move draws nothing either. A relative move (Moonlight's trackpad mode) shows the pointer as before, and so does the click after it. Laptop, PC, a DNS name or any other name keep the pointer exactly as today. The kind is read at each launch, so a rename in Settings > Devices applies at the device's next connect.

Not chosen: enabling Moonlight's native touch passthrough in our client fork (stock clients would keep the pointer); guessing from hover (a laptop clicking without moving first would lose it); reading meaning into free-form names.

## Consequences

Works with any Moonlight client. A touch device that kept its DNS name at pairing, or was renamed to free text through `./couchdogs rename`, still shows the pointer until it is renamed to its kind. A phone driven with a plugged-in mouse in absolute mode shows no pointer.
