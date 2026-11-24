# Home polish: leave toast, Bluetooth card, watchers, badges, icons

Approved by the owner 2026-11-24 ("go"). Small changes; one short note.

## Why

The owner's review of the home after the input indicator: the leave card asks
a question the Join page already answers, the Bluetooth card is a plain list
that also shows on devices that cannot pair anything, who watches a screen is
only visible inside the Join page, an app running on another screen looks
like any other tile, and the Join icons are the only feature icons still in
the old filled style.

## Decisions

1. **Leave: a toast, no card.** Leaving a joined screen toasts the leaver's
   home "<App> is still running on <screen>" when an app is in front there,
   else "Left <screen>" (as now). The runner's `_left` note, `/left` and the
   page's leave card go. The Join page row and the "On <screen>" badge (5)
   carry the rest. ADR 0033 amendment.
2. **Bluetooth card, TV only.** Same modal, redrawn: a Connected section and a
   Nearby section (section heads are rows that take no focus), each row a
   kind glyph (`input-*.svg`), the name, and the battery as the header's 4
   bars when BlueZ has one. The card's line says "Searching…" while a scan
   runs; a pairing row says "Pairing…". Help text: "Hold your controller's
   pair button until its light blinks." A on a paired device opens
   Disconnect (only while connected) / Forget / Close; Forget asks to
   confirm (Keep first). A on a nearby device pairs it. The Settings row
   shows only on the TV's home (`tv: true`): a device screen has no
   Bluetooth of its own. The runner gains `op: "disconnect"` (Device1
   `Disconnect`) and a `battery` per device from `org.bluez.Battery1`.
3. **Watchers in the header.** An eye glyph with the count in the header's
   `#with` slot while someone watches this screen. Clicking or tapping it
   opens the Join page on its "Watching your screen" row (Stop sharing is
   there). A pad reaches the same page through the Join tile, as now: the
   header is never a pad target.
4. **BlueZ battery as a second source.** padd adds the pad's Bluetooth
   address (the input device's HID `uniq`, when it is a MAC) to each local
   input it posts. The runner fills `battery` from BlueZ `Battery1` for an
   input whose own battery is missing and whose address matches a connected
   device, then drops the address before the page sees it. The kernel's
   power_supply stays first. Amends the indicator spec's "Rejected" line.
5. **"On <screen>" badge.** A home tile whose app runs on another screen
   carries `on: <screen>` from the runner; the page badges it "On the TV" /
   "On <name>". A on it already opens the busy card (Join / Close).
6. **Join icons in the line style.** `join.svg`, `header-join.svg`,
   `join-tv.svg`, `join-device.svg` redrawn: 4 px stroke, round caps and
   joins, no fill; stroke `#FAF7F2` on tiles, `#13203D` in the header.
   Rule: apps get full-colour icons, Couchdogs features get white line
   icons, so the two never read alike.

## Approaches considered

- Leave: keeping the card (option B) repeats the Join page; a toast plus the
  tile badge says the same without a question to answer.
- Battery: padd reading D-Bus itself needs the host bus in padd; the runner
  already has it, so padd only passes the address.
- Watchers: a focusable header item would add a second pad focus zone; the
  Join tile already gives pads a path.

## Left to the builder

Glyph drawing details, the eye icon (`header-eye.svg`, line style), CSS
spacing, test names.
