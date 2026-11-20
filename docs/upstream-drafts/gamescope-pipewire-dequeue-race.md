# Draft: Gamescope crashes in radv when a PipeWire consumer leaves

Target: ValveSoftware/gamescope. Not posted; needs the owner's OK (AGENTS.md rule 6). Our patch: `stack/images/screen/gamescope/pipewire-dequeue-lock.patch`.

---

**Title:** pipewire: buffer dequeued on the steamcompmgr thread can be freed by remove_buffer (segfault in radv_handle_image_transition)

Gamescope 3.16.29 (Fedora 45 build, Mesa 26.2, AMD Polaris), headless backend with a PipeWire consumer that comes and goes. Now and then the xwm thread dies:

```
gamescope-xwm: segfault at b0 ... in libvulkan_radeon.so
#0 radv_handle_image_transition
#1 radv_barrier
#2 vk_common_CmdPipelineBarrier
#3 CVulkanCmdBuffer::insertBarrier
#4 CVulkanCmdBuffer::dispatch
#5 vulkan_screenshot
#6 paint_pipewire
#7 steamcompmgr_main
```

The image in the barrier is VK_NULL_HANDLE, which `~CVulkanTexture` leaves behind: the capture texture was already destroyed.

`dequeue_pipewire_buffer` runs on the steamcompmgr thread and calls `pw_stream_dequeue_buffer` without the loop lock. When a consumer leaves or the format is renegotiated, the PipeWire thread runs `clear_buffers`: it emits `remove_buffer` for every buffer and only then clears the stream's dequeue queue. `stream_handle_remove_buffer` deletes every buffer whose `copying` is still false. A buffer the steamcompmgr thread dequeues in that window (or before `request_buffer` sets `copying`) is already freed, and `paint_pipewire` paints into its texture.

Fix: take the loop lock around the dequeue (`pw_loop_lock` in `dequeue_pipewire_buffer`), and hold it around `dispatch_nudge` too, which calls `pw_stream_update_params` outside `pw_loop_iterate`. Patch attached.

Tested: a headless screen with an animated window and two capture clients connecting and leaving at random (300 cycles, SIGKILL or SIGINT, 0.1 to 2.5 s each): the stock 3.16.29 package segfaulted once; with the patch, two runs of 300 cycles gave no crash and a 60 fps capture afterwards.
