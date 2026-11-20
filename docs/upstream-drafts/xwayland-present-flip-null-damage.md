# Draft: Xwayland aborts in xwl_present_execute on a window's first flip

Target: xorg/xserver (Xwayland) on freedesktop GitLab. Not posted; needs the owner's OK (AGENTS.md rule 6). Seen once in about five starts of a headless Gamescope screen; no Couchdogs workaround.

---

**Title:** xwl_present_execute: NULL damage region after a successful flip (RegionEmpty on 0x18)

Xwayland 24.1.15 (Fedora 45), rootless under Gamescope 3.16.29, AMD Polaris. Right after the screen starts, the first Present of a window (serial 1, crtc_msc 1) crashes the server:

```
#10 RegionUninit (_pReg=0x18) at include/regionstr.h:165
#11 RegionEmpty (_pReg=0x18) at include/regionstr.h:194
#12 xwl_present_execute (vblank=..., crtc_msc=1) at hw/xwayland/xwayland-present.c:1141
#13 xwl_present_pixmap (..., serial=1, ...)
#14 present_pixmap
#15 proc_present_pixmap_common
#16 proc_present_pixmap
#17 Dispatch
```

Line 1141 is `RegionEmpty(xwl_window_get_damage_region(xwl_window))` after `xwl_present_flip` succeeded. `xwl_window_get_damage_region` returns `DamageRegion(window_get_damage(xwl_window->surface_window))`, so the surface window had no damage registered (`window_get_damage` gave NULL, and `&NULL->damage` is 0x18). `xwl_window_buffer_add_damage_region` two lines earlier takes the same region and survives only because its buffer lists are still empty on a first flip. Same code in master.

We have not found which path leaves `surface_window` without registered damage; a NULL check would stop the abort but likely hides the cause. Core dump available.
