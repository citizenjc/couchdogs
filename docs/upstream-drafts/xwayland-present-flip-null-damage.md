# Draft: Xwayland aborts on the first flip of a window mapped before the WM redirected it

Target: xorg/xserver (Xwayland) on freedesktop GitLab. Not posted; needs the owner's OK (AGENTS.md rule 6). Couchdogs avoids it on its side: clients wait for Gamescope's window manager (`couchdogs-wm-ready`, see `stack/images/screen/entry.sh`).

---

**Title:** rootless: toplevel mapped before the WM's CompositeRedirectManual gets an xwl_window without damage; first flip crashes in xwl_present_execute

Xwayland 24.1.15 (Fedora 45), rootless under Gamescope 3.16.29, AMD Polaris. Same code in master.

```
#10 RegionUninit (_pReg=0x18) at include/regionstr.h:165
#11 RegionEmpty (_pReg=0x18) at include/regionstr.h:194
#12 xwl_present_execute (vblank=..., crtc_msc=1) at hw/xwayland/xwayland-present.c:1141
#13 xwl_present_pixmap (..., serial=1, ...)
#17 Dispatch
```

In the core the window is a mapped, realized InputOutput child of the root (depth 24, `redirectDraw` manual), `xwl_window->toplevel == surface_window ==` that window, and its damage private is NULL.

Sequence:

1. A client maps a toplevel before the compositor's X11 WM has called `XCompositeRedirectSubwindows(root, CompositeRedirectManual)` (Gamescope creates the X socket first and redirects in `init_xwayland_ctx` later).
2. `xwl_realize_window` registers damage, but `ensure_surface_for_window` returns NULL (rootless, not manually redirected yet), so it calls `unregister_damage` and returns.
3. The WM redirects the root's children. Composite allocates the window's pixmap, `xwl_window_set_window_pixmap` calls `ensure_surface_for_window`, which now creates the xwl_window with `surface_window = window`. `xwl_window_update_surface_window` returns early (surface window unchanged), so nothing registers damage.
4. The client's first `PresentPixmap` flips; `RegionEmpty(xwl_window_get_damage_region(xwl_window))` dereferences the NULL damage.

Reproducer: start Gamescope headless and a GL client that connects as soon as `/tmp/.X11-unix/X0` exists: 12 of 12 starts aborted here; with the client waiting until the WM has redirected (Gamescope starts its own child after that), 0 of 12.

Possible fix: when `ensure_surface_for_window` creates an xwl_window for a window that is already realized and is a toplevel that `xwl_realize_window` would have registered damage for, register it there (or have `xwl_window_update_surface_window` register damage when the surface window has none).
