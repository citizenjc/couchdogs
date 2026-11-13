# Draft: rotate DMA-BUF output buffers in gst-wayland-display

Target: games-on-whales/gst-wayland-display, as a discussion first. Not posted; needs the owner's OK (AGENTS.md rule 6). Also worth asking whether anyone has tried local (KMS) output with Wolf.

---

**Title:** RGBA DMA-BUF output reuses one buffer for every frame

With RGBA DMA-BUF output, the compositor renders each frame into the same dmabuf and wraps that fd in a new `GstBuffer` every time (`wayland-display-core/src/utils/allocator/mod.rs`, around lines 81-85 and 698-740, at `0979e01`). An encoder that copies the frame right away is fine, but any downstream element that keeps the buffer (a display sink scanning it out, a queue, `unixfdsink` handing it to another process) can see the next frame being drawn into it, which shows as tearing.

The Vulkan encode path already keeps a ring of images (`107d02e`). Would a small ring for the DMA-BUF output be welcome: N buffers, the next free one used for each frame, a buffer reused only once GStreamer has released it (for example through a buffer pool)?

Our use: showing a Wolf lobby on a TV connected to the same machine, through `interpipesrc ! unixfdsink` into a separate process that runs `kmssink`, without encoding and decoding. On our GPU zero copy is off (no DMA-BUF caps for `vapostproc`), so we copy into the socket anyway; on GPUs with zero copy the single buffer is the problem. We can test a patch on AMD (radeonsi, VA-API).
