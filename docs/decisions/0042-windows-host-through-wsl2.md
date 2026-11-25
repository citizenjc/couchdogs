# 0042: Windows host through WSL2, with a patched Gamescope

- Status: Proposed
- Date: 2026-11-24

## Context

A Windows PC should be able to serve Couchdogs to devices (it never drives a TV). The owner requires WSL2 and one product, not a Windows-native second one. Probes on a Windows 11 PC with an AMD GPU (`stack/probes/wsl2.sh`) found:

- GPU access in a container works with `/dev/dxg` and `/usr/lib/wsl` mounted, `GALLIUM_DRIVER=d3d12`, and WSL's `vgem` module for a `/dev/dri/card0` node.
- Encode through Mesa's D3D12 VA-API driver: on Ubuntu 26.04 (Mesa 26.0, ffmpeg 8.0) H.264 1080p runs at 120 to 300 fps; HEVC stops after 2 frames. Mesa 25.0 crashed, 25.2 asserted in HEVC, 26.2 could not open the device.
- WSL2 has no Linux DRM GPU and no DMA-BUF. Stock Gamescope refuses any Vulkan device without `VK_EXT_physical_device_drm` and exits before it draws.

## Decision

Windows hosts run the same Linux stack inside WSL2 on Ubuntu 26.04 userspace, with:

- Gamescope patched so the DRM node and DMA-BUF are optional for the headless backend: no `wl_drm`, no explicit sync, PipeWire offers shm (MemFd) frames only. Vulkan comes from Mesa's dozen (Vulkan on D3D12). The patch is offered upstream; it touches nothing when a DRM node exists.
- H.264 as the stream codec on Windows until HEVC works through the D3D12 driver.

Not chosen: a Windows-native server (two products); Weston on GL instead of Gamescope (loses Gamescope's focus, overlay and capture model the rest of the stack is built on). Weston stays the fallback if dozen cannot carry Gamescope.

## Consequences

The screen image needs a Windows variant (Ubuntu base, dozen, patched Gamescope) beside the Fedora one, and the server must pick H.264 there. Frames are copied through shared memory instead of zero-copy, which costs CPU at 1080p60. Proven so far: encode. Not proven: Gamescope on dozen (spike in progress), input (uinput) and pads, audio.
