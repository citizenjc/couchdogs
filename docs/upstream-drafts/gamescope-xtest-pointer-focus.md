# Draft: a focus change moves an XTest-driven pointer back

Target: ValveSoftware/gamescope. Not posted; needs the owner's OK (AGENTS.md rule 6). Our patch: `stack/images/screen/gamescope/xtest-pointer-focus.patch`.

---

**Title:** xwm: a focus change or a popup moves X's pointer to a stale position when XTest drives it

Gamescope 3.16.29 (Fedora 45 build), DRM and headless backends, pointer driven only by XTest (`XTestFakeMotionEvent` / `XTestFakeRelativeMotionEvent` into Gamescope's Xwayland, as a remote-desktop or streaming server does). `determine_and_apply_focus` calls `wlserver_mousefocus` with `cursor->x()/y()` whenever the input focus or override window changes. That position is `wlserver.mouse_surface_cursorx/y`, which XTest motion never updates, so the `wl_pointer.enter` that follows moves X's pointer back to it.

Repro: with a non-Steam app (`STEAM_GAME` not 769) in front on a 1920x1080 screen, move the pointer with XTest to (680, 270), then map an override-redirect window carrying the app's `STEAM_GAME`. `XQueryPointer` now says (960, 540). The next hover and click land there. With the patch it stays where XTest put it (checked the same way at (1360, 540) on 3840x2160). (Steam windows, appid 769, are parked in the corner on purpose by `bResetToCorner`; that is separate and left alone.)

Fix: before re-entering the surface, read X's pointer with `XQueryPointer` (outside the wlserver lock) and enter at that position, also storing it in wlserver. Same where a focus window's surface arrives late (`handle_wl_surface_id`). Patch attached.
