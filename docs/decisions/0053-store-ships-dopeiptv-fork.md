# 0053: The store's dopeIPTV runs our fork until upstream releases TV-mode Add source

Status: Accepted (owner, 2026-11-30). An exception to ground rule 1 (consume a project unmodified) for one app.

## Context

dopeIPTV's TV mode cannot add a source, and its first-run guide and Settings need a mouse. On the TV the owner found adding a source "a nightmare". Our fork ([citizenjc/dopeIPTV](https://github.com/citizenjc/dopeIPTV), release `couchdogs-1.7.1.1`) adds an Add source screen to TV mode with an on-screen QWERTY keyboard, tested on the TV with a pad. It is meant for upstream, but upstream's release timing is not ours.

## Decision

The store's dopeIPTV image runs the fork's Python source, pinned by release asset and sha256, instead of upstream's AppImage. Playback keeps upstream's v1.7.1 AppImage libmpv and FFmpeg (Fedora's builds cannot decode H.264 or HEVC). The change is offered upstream; once upstream releases it, the image goes back to upstream's AppImage and the fork is dropped.

Not chosen: waiting for upstream (no date); building our own AppImage (upstream's release workflow needs upstream's signing and API keys).

## Consequences

We follow upstream's dopeIPTV releases by rebasing the fork. Built from source without upstream's API keys, poster lookups need the household's own TMDB key, as in any source checkout. The image's notice names the fork, upstream and the bundled mpv and FFmpeg.
