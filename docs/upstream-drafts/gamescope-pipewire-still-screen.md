# Draft: a PipeWire reader that joins a still screen gets no frame

Target: ValveSoftware/gamescope. Not posted; needs the owner's OK (AGENTS.md rule 6). Our patch: `stack/images/screen/gamescope/pipewire-still-screen.patch`.

---

**Title:** pipewire: a new consumer gets no frame until the screen changes

Gamescope 3.16.29 (Fedora 45 build), headless backend, PipeWire capture. `paint_pipewire` returns early when the commit ids of the focus, override, underlay and decoration windows equal the ones it last pushed. Those ids are function statics, kept across consumers. So when a consumer connects while the screen is still (a menu nobody touches), it gets nothing until something on screen commits again.

Repro: a still client in front (a GTK window nobody touches), then `gst-launch-1.0 pipewiresrc target-object=gamescope num-buffers=1 ! video/x-raw ! fakesink`, run three times. Stock 3.16.29: the first run got a frame in 0.7 s, the next ones never got one (still waiting after 10 minutes). With the patch: 0.5 to 0.6 s each, and 1.0 to 1.3 s while another consumer is streaming.

Fix: count stream (re)starts and buffer renegotiations on the PipeWire thread, and push a frame when that count changed since the last push. Also push at least once a second, for consumers that join a stream that is already running without a renegotiation. Patch attached.
