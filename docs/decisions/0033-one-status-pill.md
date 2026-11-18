# 0033: One status pill for every notice

Status: Proposed (my call, 2026-11-18, from the owner's "we should have a single
strategy to 'notify and indicate'": the overlay's toasts, the "On the TV" marker
and the shell's own notes were three answers to one question)

## Context

A notice today is one of three things: a GTK overlay per toast (`docker exec
couchdogs-overlay`, about 60 ms and a new process each time, ADR 0019), the
"On the TV" pill the server blends into one guest's stream (`marker.cpp`), or an
in-page card in the shell. They look different, are animated differently, and
nothing shows a hold in progress. The owner asked for one indicator, a visible
progress while Guide is held, the join ring folded into it, and some animation.

## Decision

One pill, top left at the marker's 12 px margin (1080p), with four states:
toast (text), prompt (text and key chips), badge (the join ring alone) and
progress (a hold filling up). `stack/images/screen/pill.py` is the one art
module: geometry, colours, glyphs, words, and the Pillow renderer for the PNGs
the server bakes and the viewer shows. The screen overlay draws the same shapes
with cairo from that module.

The screen's drawer is a long-running `couchdogs-overlay daemon` in the screen
container, started beside `couchdogs-input` (ADR 0028). Notices are JSON
datagrams on `couchdogs-overlay.sock` in the screen's run directory, which the
runner already reaches (the TV through the `tv-run` volume, a device screen
through `couchdogs-screens`), so a notice costs one datagram, not a process.
The runner has one notify API for it (a screen, or one device's stream through
the server's source poll), and its toasts go through it. The shell's transient
news goes through it too; its interactive cards (PIN, sign-in code) stay.

The server's stream drawer keeps the "On the TV" words, adds "On another
screen", shows the join ring for as long as a device watches any other screen,
and draws a hold as the ring growing into "Leave" with its meter, from 30 baked
frames the art module generates. A hold is one start message and one cancel,
animated by whichever drawer the person is looking at: the screen's overlay for
Home on a device's own screen, the server's stream for Leave while it watches
another (padd tells each directly; the source poll is once a second and a hold
is one second). A lost cancel never sticks: the overlay drops a progress at its
end, the stream a second after it. Animation is opacity and transform only, the
overlay draws only while the pill moves and unmaps its window when idle, so
Gamescope is never left drawing.

## Consequences

- ADR 0019's one-shot overlay is superseded as the notice path (its window
  recipe is kept); the M6c marker's two states are superseded by the pill.
- The pill daemon is one more process in every screen, so it has its own small
  respawn loop and no per-notice cost; a screen without it only loses notices.
- Notices stay courtesies: never raising, never blocking a join, and the holder
  of the device's stream is told by padd, not by the runner, for the one thing
  that has to arrive in under a second.
- The screen overlay's words use the system sans (the screen image carries no
  Quicksand); the geometry, colours and words are the art module's either way.
- One Controls row in Settings explains the gestures, and the first app that
  opens on a screen shows a short hint through the pill, once per screen.
