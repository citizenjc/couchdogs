# 0016: A GPU reset costs a few seconds, not the session

- Status: Proposed (my call, after the owner's "the gpu crash shouldn't have crashed entire session", 2026-11-15)
- Date: 2026-11-15

## Context

On 2026-11-15 an N64 game made the GPU fault and reset. Everything that touched the GPU died: Gamescope on the TV and on the handheld's screen, ES-DE with it, and our server, which took every client's stream down. Mesa's amdgpu winsys calls abort() on a reset for any context created without `PIPE_CONTEXT_LOSE_CONTEXT_ON_RESET` (`amdgpu_ctx_set_sw_reset_status`), and its VA-API frontend never asks for that flag, so an in-process VAAPI encoder cannot survive a reset whatever the server does. Sunshine and Wolf encode in their own process and share that fate.

## Decision

- The server encodes video in a child process (`couchdogs-server encode-helper`, `src/encode_process.*`), fed frames over a socket pair. A dead, hung (2 s per frame) or failing helper is killed and built again 1 s later, and the next frame is an IDR; ten failures in a row end the stream.
- A capture whose PipeWire daemon went away is reopened: the stream asks the runner for its screen again (which starts a stopped screen container) and reconnects, repeating the last picture meanwhile; after 60 s it gives up.
- The runner reopens the app that was in front when a screen restart took it away (seen as the app gone while the screen has no baselayer, or within 30 s of a fresh one), at the app's own start (ES-DE's menu, never the game), once per app per 10 minutes, and only if the player has not picked something else meanwhile.

## Consequences

- A reset still shows a frozen picture for a few seconds and loses the running game; the client stays connected.
- One extra copy of each frame over a socket (well under a millisecond at 1080p).
- A cancel during a screen's reopen waits for the runner's answer (up to its 35 s cold start).
- Not verified on a real reset yet: tests kill the helper and drop the captures.
