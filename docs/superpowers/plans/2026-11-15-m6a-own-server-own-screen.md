# M6a Own Moonlight Server, Own Screen per Device Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Moonlight device (first: the owner's handheld, already paired with Wolf) launches "Couchdogs" on our own server and gets its own screen (headless Gamescope + shell + apps), streamed in HEVC (H.264 when it asks) with sound and its pad, with no new PIN.

**Architecture:** One C++ binary `couchdogs-server` in its own container (host network) built from Wolf's MIT protocol library and payloader logic (copied at `dfbcda0`, GStreamer removed). It captures a screen's Gamescope PipeWire node and its sink monitor with `libpipewire`, encodes with libavcodec (VAAPI video, Opus audio), and sends Moonlight RTP. The runner learns to start one screen per device (screen + shell containers, volumes per screen), padd learns remote pads (a datagram socket from the server) and one front app per screen. Wolf stays in the stack; for the handheld test it is stopped and our server takes the standard ports.

**Tech Stack:** C++23, CMake, Debian trixie build and runtime image (libavcodec/libavfilter 7.1, libpipewire 0.3, OpenSSL 3, Boost from Debian), FetchContent for Wolf's pinned deps (nanors, cpp-peglib, enet fork, Simple-Web-Server, range-v3, Catch2); Python 3 stdlib (Wolf import, runner, padd); pytest.

**Spec:** `docs/superpowers/specs/2026-11-14-own-core-design.md` (section 5, sections 3 and 4 where they touch screens and pads, milestone M6). ADRs 0012 and 0015 (Accepted) are binding. Later M6 plans: M6b pairing from the TV shell, M6c joining screens + shared-screen setting + TV viewer, M6d Wolf leaves.

## Global Constraints

- Owner's goals, for every judgement call: "the go-to tool for a living-room server on HDMI plus devices around the home", "set once and use everywhere", built from good parts, credit what we copy.
- No GStreamer in the server (ADR 0015). libavcodec encoders: `hevc_vaapi` first, `h264_vaapi` when the client asks; AV1 not advertised. Colour conversion on the GPU (`hwupload,scale_vaapi=format=nv12` filter graph). No B-frames, infinite GOP, IDR only on request or start, `async_depth=1`, CBR at the negotiated bitrate.
- Wolf code copied into `stack/server/third_party/wolf/` at commit `dfbcda0` with Wolf's `LICENSE` and an `ORIGIN` file (repo URL, commit, list of copied paths, what we changed). Each copied or ported file keeps a header: `Copied from Wolf (games-on-whales/wolf, MIT) <path> at dfbcda0; changes: <one line>`. README credits and `NOTICE` updated.
- **Do not copy** `x509.cpp`'s `openssl_verify_cb`, `openssl_verify_unknown_issuer_cb` and `x509::verification_error` (marked "adapted from Sunshine", GPL-3): write our own client-cert check (accept a cert whose DER equals a paired client's, nothing else).
- Ports from a base `BASE_PORT` (default 47989), same offsets as Wolf: HTTPS base-5, HTTP base, control base+10, video base+111, audio base+211, RTSP base+21 (47984, 47989, 47999, 48100, 48200, 48010 by default).
- Device id: `d` + first 12 hex chars of sha256 of the client certificate's DER. Screen and container names use it: screen `<device>`, containers `couchdogs-screen-<device>`, `couchdogs-<device>-shell`, apps `couchdogs-<device>-<app_id>`.
- Every container has a memory limit: server 512m, device screen 1g, device shell `SHELL_MEM_LIMIT` (2g), apps from their recipe as today.
- Never print or log client certs, the server key, `rikey`, or AES keys/IVs.
- Shell scripts: bash, `set -euo pipefail`, shellcheck-clean (`uvx --from shellcheck-py shellcheck <file>`).
- Python tests: `uv run --no-project --with pytest --with pyyaml --with tomlkit pytest -q stack/tests` (405 passing before this plan).
- C++ tests: `stack/server/test.sh` builds the Dockerfile's `test` target with the capped buildx builder `couchdogs-builder` and runs `ctest` inside the build; on this project it runs on the host (no compiler in the workspace; how to reach the host is in `AGENTS.local.md`). Never `docker compose build` on the host.
- No host details in tracked files; host-detail grep from `AGENTS.local.md` before every push. Docs move with code (`docs/architecture.md`, `docs/roadmap.md`, `README.md`, `stack/.env.example`).

## Review Focus

1. **Quick reconnect:** the handheld drops Wi-Fi and launches again while the old stream still runs: the old stream ends, the new one starts on the same screen, the app keeps running. Test: Task 8 `test_relaunch_replaces_stream`.
2. **Static screen:** the home screen sends no PipeWire frames for minutes: the client keeps getting frames at its fps (last frame repeated) and never hits its 7 s timeout. Test: Task 6 `pacer repeats last frame`.
3. **Unpaired or unknown client** calls `/launch`, `/applist` or RTSP: refused, no screen started, nothing logged that identifies keys. Test: Task 3 `unpaired client cannot launch`.
4. **Server restarts while device screens run:** screens and apps survive; the next launch reuses the screen. Test: Task 10 `test_open_screen_reuses_running`.
5. **Pad of a device whose screen has no app in front, or a device that leaves mid-press:** inputs go to that screen's shell; leaving releases every held button. Test: Task 9 `test_remote_leave_releases`.

---

### Task 1: Server skeleton, Wolf's protocol library, ported tests

**Files:**
- Create: `stack/server/CMakeLists.txt`, `stack/server/Dockerfile`, `stack/server/test.sh`, `stack/server/third_party/wolf/{LICENSE,ORIGIN}`, `stack/server/third_party/wolf/moonlight-protocol/**` (copied from `src/moonlight-protocol/`), `stack/server/src/main.cpp`, `stack/server/tests/{main.cpp,test_crypto.cpp,test_moonlight.cpp,test_rtsp_parser.cpp}`, `NOTICE`
- Modify: `README.md` (credits), `stack/compose.yml` (`server-image` build service, profile `build`, `mem_limit: 64m`)

**Interfaces:**
- Produces: CMake targets `wolf::moonlight`, `wolf::crypto`, `couchdogs_core` (static lib of `stack/server/src/*.cpp` minus `main.cpp`), executable `couchdogs-server`, test executable `server_tests` (Catch2 v3). Dockerfile stages `build`, `test`, `runtime` (runtime: `debian:trixie-slim` pinned by digest, runtime libs only, `mesa-va-drivers`, `python3`).

- [ ] **Step 1:** Copy `src/moonlight-protocol/` and Wolf's `LICENSE` from the Wolf checkout at `dfbcda0`; write `ORIGIN`. Replace the three Sunshine-adapted functions in `crypto/src/x509.cpp` with `bool x509::is_paired(X509* client, const std::vector<std::string>& paired_pems)` (DER equality); delete the copied ones.
- [ ] **Step 2:** Port Wolf's `tests/testCrypto.cpp`, `testMoonlight.cpp`, `testRTSP.cpp` (drop cases that use the removed functions; add `x509 is_paired accepts only a listed cert`).
- [ ] **Step 3:** Write `CMakeLists.txt` with Wolf's pinned FetchContent refs (nanors `19f07b51`, cpp-peglib v1.8.5, range-v3 0.12.0, immer `e02cbd79`; Boost via `find_package` from Debian, no fetch fallback) and the Dockerfile; `test.sh` runs `docker buildx build --builder couchdogs-builder --target test stack/server` with `set -euo pipefail`.
- [ ] **Step 4:** Run `stack/server/test.sh`. Expected: build passes, `ctest` reports all ported tests passed.
- [ ] **Step 5:** Commit `server: skeleton with Wolf's protocol library (dfbcda0), tests ported`.

### Task 2: Server state and the Wolf import

**Files:**
- Create: `stack/server/import_wolf.py`, `stack/server/src/state.{hpp,cpp}`, `stack/server/tests/test_state.cpp`, `stack/tests/test_server_import.py`

**Interfaces:**
- Produces (Python): `import_wolf(wolf_cfg_dir: Path, state_dir: Path) -> list[str]` writes `cert.pem`, `key.pem` (mode 0600), `uniqueid`, `hostname`, `clients.json` (`[{"name": str, "cert": pem}]`) only when `state_dir` has no `cert.pem`; returns the files written. Reads Wolf's `config.toml` with stdlib `tomllib` (`uuid`, `hostname`, `paired_clients[].client_cert`).
- Produces (C++): `struct ClientCert { std::string name, pem; }`, `struct State { std::string uniqueid, hostname, cert_pem, key_pem; std::vector<ClientCert> clients; }`, `State load_state(const std::filesystem::path&)` (generates cert/key/uniqueid when missing), `void add_client(const std::filesystem::path&, const ClientCert&)` (atomic rename), `std::string device_id(const std::string& client_pem)`.

- [ ] **Step 1:** pytest: `test_import_copies_cert_and_clients` (fixture Wolf dir with `cert.pem`, `key.pem`, `config.toml` holding two paired clients → `clients.json` has both, key mode 0600, `uniqueid` equals Wolf's `uuid`), `test_import_never_overwrites`, `test_import_without_wolf_is_noop`. Run, see them fail.
- [ ] **Step 2:** Implement `import_wolf.py` (also a `__main__` taking `WOLF_CFG_DIR`, `STATE_DIR`). Tests pass.
- [ ] **Step 3:** Catch2: `load_state generates a cert when empty`, `add_client survives reload`, `device_id is d + 12 hex and stable` (fixed PEM → fixed id). Implement; `stack/server/test.sh` passes.
- [ ] **Step 4:** Commit `server: state dir, import of Wolf's cert and pairings`.

### Task 3: HTTP and HTTPS endpoints

**Files:**
- Create: `stack/server/src/http.{hpp,cpp}`, `stack/server/src/sessions.hpp`, `stack/server/tests/test_http.cpp`; adapt from Wolf `rest/endpoints.hpp`, `rest/servers.cpp`, `rest/custom-https.cpp` (headers as in Global Constraints)

**Interfaces:**
- Consumes: Task 2 `State`, `add_client`, `device_id`; `moonlight::serverinfo`, `pair::*`, `applist`, `launch_success`.
- Produces: `struct LaunchRequest { std::string device; int width, height, fps; std::array<uint8_t,16> aes_key; uint32_t aes_key_id; int audio_channels; std::string client_ip; }`; abstract `class Sessions { virtual std::string launch(const LaunchRequest&) = 0; /* returns RTSP url */ virtual void cancel(const std::string& device) = 0; virtual bool streaming(const std::string& device) = 0; }`; `void run_http(State&, const std::filesystem::path& state_dir, Sessions&, int base_port)`.

- [ ] **Step 1:** Catch2 with a fake `Sessions`: `serverinfo over HTTP shows PairStatus 0`, `serverinfo advertises H264 and HEVC, not AV1`, `applist has one app "Couchdogs" id 1`, `unpaired client cannot launch` (TLS with an unlisted cert → 401, fake `launch` never called), `launch passes mode and rikey`, `resume behaves as launch` (no session resume: a fresh stream of the same screen), `cancel calls Sessions::cancel`.
- [ ] **Step 2:** Implement with Simple-Web-Server (ReenigneArcher fork `546895a9`, as Wolf). `/pair` keeps Wolf's four phases; the PIN comes from `POST /pin` on the HTTP port, accepted only from 127.0.0.1 (M6b moves it to the shell). `/appasset` serves `stack/brand` icon PNG baked into the image.
- [ ] **Step 3:** `stack/server/test.sh` passes. Commit `server: Moonlight HTTP(S) endpoints, one app`.

### Task 4: RTSP

**Files:**
- Create: `stack/server/src/rtsp.{hpp,cpp}`, `stack/server/tests/test_rtsp.cpp`; adapt from Wolf `rtsp/net.hpp`, `rtsp/commands.hpp`

**Interfaces:**
- Produces: `enum class Codec { H264, HEVC }`; `struct StreamConfig { Codec codec; int width, height, fps, bitrate_kbps, packet_size, min_fec_packets, fec_percentage /*20*/, slices; bool full_range; int colorspace /*0 601,1 709,2 2020*/; int audio_channels, audio_packet_ms; bool encrypt_audio; }`; `StreamConfig parse_announce(const rtsp::RTSP_PACKET&)` (fields, defaults and Wolf's bitrate arithmetic from `commands.hpp` l.163-268); `void run_rtsp(int port, std::function<std::optional<std::string>(const std::string& session_ip)> device_for_ip, std::function<void(const std::string& device, StreamConfig)> on_announce)`.
- The RTSP session is matched to its device by the connecting client's IP, never by an empty fake IP (the bug that crashed Wolf, `docs/upstream-drafts/wolf-rtsp-empty-fake-ip.md`).

- [ ] **Step 1:** Catch2: `announce parses HEVC 1920x1080x60` (Wolf's sample ANNOUNCE from `testRTSP.cpp`), `bitrate follows Wolf's arithmetic` (`configuredBitrateKbps=20000` → Wolf's number), `bitStreamFormat 2 (AV1) is refused`, `unknown client IP gets 454`.
- [ ] **Step 2:** Implement (boost::asio as Wolf). SETUP replies carry the video, audio and control ports from `BASE_PORT`.
- [ ] **Step 3:** Tests pass; commit `server: RTSP describe/setup/announce/play`.

### Task 5: Packetizer and FEC without GStreamer

**Files:**
- Create: `stack/server/src/packetizer.{hpp,cpp}`, `stack/server/tests/test_packetizer.cpp`; port from Wolf `gst-plugin/video.hpp`, `audio.hpp`, `utils.hpp`

**Interfaces:**
- Produces: `using Packet = std::vector<uint8_t>`; `struct VideoPacketizer { VideoPacketizer(int payload_size, int fec_percentage, int min_fec_packets); std::vector<Packet> packetize(std::span<const uint8_t> frame, bool idr); }` (keeps sequence and frame numbers); `struct AudioPacketizer { AudioPacketizer(bool encrypt, std::array<uint8_t,16> key, uint32_t key_id); std::vector<Packet> packetize(std::span<const uint8_t> opus); }`.
- Logic kept bit for bit: headers, `determine_split`, multi-FEC blocks, `fecInfo`/`multiFecBlocks` fields, audio FEC every block, `derive_iv` + AES-CBC.

- [ ] **Step 1:** Port every case of Wolf's `tests/testGSTPlugin.cpp` to the new API (same input bytes, same expected packets). Run: fail.
- [ ] **Step 2:** Implement on `std::vector`; tests pass via `stack/server/test.sh`.
- [ ] **Step 3:** Commit `server: Moonlight packetizer and FEC on plain buffers`.

### Task 6: Capture and pacing

**Files:**
- Create: `stack/server/src/capture.{hpp,cpp}`, `stack/server/src/pacer.{hpp,cpp}`, `stack/server/tests/test_pacer.cpp`

**Interfaces:**
- Produces: `struct Frame { int width, height, stride; uint32_t drm_format; std::shared_ptr<std::vector<uint8_t>> data; std::chrono::steady_clock::time_point at; }`; `class VideoCapture { VideoCapture(std::filesystem::path pipewire_socket, std::string node_name /*"gamescope"*/); std::optional<Frame> latest(); }`; `class AudioCapture { AudioCapture(std::filesystem::path pipewire_socket, int channels); /* sink monitor, 48 kHz S16, 5 ms chunks */ bool read(std::span<int16_t> out, std::chrono::milliseconds timeout); }`; `class Pacer { Pacer(int fps, Clock); Frame next(VideoCapture&); }` (one frame per tick; the latest frame, or the previous one again when none arrived).
- `VideoCapture` asks for BGRx/BGRA in system memory (this GPU has no modifiers) and copies out of the PipeWire buffer.

- [ ] **Step 1:** Catch2 with a fake clock and fake capture: `pacer repeats last frame` (no new frame for 10 ticks → 10 frames, same data), `pacer takes the newest frame` (3 frames between ticks → only the last), `pacer waits for the first frame`.
- [ ] **Step 2:** Implement `Pacer`; tests pass. Implement the two captures with `pw_stream` (no unit test: they need a PipeWire daemon; Task 11 checks them on the host).
- [ ] **Step 3:** Commit `server: PipeWire capture, frame pacer`.

### Task 7: Encoders

**Files:**
- Create: `stack/server/src/encoder.{hpp,cpp}`, `stack/server/tests/test_encoder.cpp`

**Interfaces:**
- Produces: `class VideoEncoder { VideoEncoder(const StreamConfig&, std::string render_node); std::vector<uint8_t> encode(const Frame&, bool force_idr); }` (filter graph `hwupload,scale_vaapi=format=nv12`, colour range/space from `StreamConfig`, slices from `StreamConfig::slices`); `class OpusEncoder { OpusEncoder(int channels); std::vector<uint8_t> encode(std::span<const int16_t> pcm_5ms); }` (libavcodec `libopus`, 48 kHz, 5 ms frames, CBR, high quality per `AudioQuality`); `couchdogs-server selftest-encode <hevc|h264> <WxH> <fps> <seconds>` prints `fps=<measured>`.

- [ ] **Step 1:** Catch2: `opus encodes 5 ms stereo to one packet`, `video options for HEVC have no B-frames and infinite GOP` (inspect the built `AVDictionary`/context, no GPU needed), `H264 asked gives h264_vaapi`.
- [ ] **Step 2:** Implement; tests pass.
- [ ] **Step 3:** Commit `server: libavcodec VAAPI video and Opus audio`.

### Task 8: Streams and sessions

**Files:**
- Create: `stack/server/src/stream.{hpp,cpp}`, `stack/server/src/session_manager.{hpp,cpp}`, `stack/server/src/runner_client.{hpp,cpp}`, `stack/server/tests/test_stream.cpp`, `stack/server/tests/test_sessions.cpp`; adapt from Wolf `rtp/udp-ping.cpp`, the socket parts of `streaming/streaming.cpp`

**Interfaces:**
- Consumes: Tasks 3 to 7.
- Produces: `class RunnerClient { virtual ScreenInfo open_screen(const std::string& device, int w, int h, int fps); virtual void release_screen(const std::string& device); }` with `struct ScreenInfo { std::string screen; std::filesystem::path pipewire_socket; }` (talks to Task 10's API at `RUNNER_URL`); `class SessionManager : public Sessions` (launch: open screen, store keys, return RTSP url; on announce: build the stream; cancel or relaunch: stop the old stream, release the screen); `class Stream { start(); stop(); request_idr(); }` (waits for the client's ping on the video and audio ports, then sends from the pacer → encoder → packetizer; paced batched UDP send as Wolf).

- [ ] **Step 1:** Catch2 with fakes: `test_relaunch_replaces_stream` (second launch for the same device stops the first stream and keeps the screen open: `release_screen` not called), `cancel releases the screen`, `stream starts only after the ping` (loopback UDP: send a 4-byte ping, receive RTP whose first packet has the IDR frame type).
- [ ] **Step 2:** Implement; tests pass.
- [ ] **Step 3:** Commit `server: streams and sessions, screens from the runner`.

### Task 9: Control channel and remote pads

**Files:**
- Create: `stack/server/src/control.{hpp,cpp}`, `stack/server/src/padd_client.{hpp,cpp}`, `stack/server/tests/test_control.cpp`; adapt from Wolf `control/control.cpp` and the controller handlers of `control/input_handler.cpp`
- Modify: `stack/padd/padd.py`, `stack/padd/router.py`; Test: `stack/tests/test_padd_remote.py`, `stack/tests/test_padd_router.py`

**Interfaces:**
- Wire format (Unix datagram, JSON, one object per datagram): server → `/run/couchdogs-padd/remote.sock`: `{"op":"arrive","device":D,"pad":N}`, `{"op":"state","device":D,"pad":N,"buttons":<Moonlight button_flags int>,"lt":0..255,"rt":0..255,"lx","ly","rx","ry":-32768..32767}`, `{"op":"leave","device":D,"pad":N}`; padd → `/run/couchdogs-padd/server.sock`: `{"op":"rumble","device":D,"pad":N,"low":0..65535,"high":0..65535}`. Volume `couchdogs-padd` shared by server and padd.
- Produces (C++): `class PaddClient { void arrive(device, pad); void state(device, pad, const pkts::CONTROLLER_MULTI_PACKET&); void leave(device, pad); void on_rumble(std::function<void(std::string device, int pad, uint16_t low, uint16_t high)>); }`; `void run_control(int port, SessionManager&, PaddClient&)` (ENet `cgutman/enet` `44c85e16`; decrypt with the session key; controller arrival/multi → padd; IDR request → `Stream::request_idr`; terminate on stop; rumble → encrypted rumble packet). Mouse, keyboard, touch and pen are ignored in M6a (ruling: a pad-only console; logged once per session).
- Produces (Python): padd's Router keeps one front per screen (`set_front(screen, container, gesture)` already takes `screen`); real local pads belong to screen `tv`, remote pads to their device's screen. `remote_message(msg: dict)` in padd turns the datagrams into `real_added`/`update`/`real_removed` under key `remote:<device>:<pad>`; `moonlight_buttons(flags: int) -> dict` maps Moonlight's flags to PadState buttons (Guide = `HOME_FLAG`).

- [ ] **Step 1:** pytest: `test_remote_pad_goes_to_its_screen` (remote pad of device `dabc` reaches the front app of screen `dabc`, not the TV's), `test_remote_guide_goes_home_on_its_screen` (runner Home called for screen `dabc`), `test_remote_leave_releases` (held A released in the app before the pad goes), `test_moonlight_buttons_map` (each Moonlight flag to its button), `test_rumble_goes_back_to_server`, `test_tv_pads_unchanged` (existing router tests still pass with screen `tv`). Run: fail.
- [ ] **Step 2:** Implement padd changes; tests pass.
- [ ] **Step 3:** Catch2: port Wolf's `testControl.cpp` decrypt cases; `controller multi becomes a padd state datagram` (fake socket); `IDR request reaches the stream`. Implement; `stack/server/test.sh` passes.
- [ ] **Step 4:** Commit `server: control channel; padd: remote pads, one front per screen`.

### Task 10: Runner: a screen per device

**Files:**
- Modify: `stack/runner/runner.py`, `stack/runner/api.py`, `stack/runner/focus.py`, `stack/runner/spec.py`, `stack/screen/entry.sh`, `stack/shell/server.py` (only if its RUNNER_URL handling needs it), `stack/compose.yml` (volumes `couchdogs-screens`, `couchdogs-padd`)
- Test: `stack/tests/test_runner_screens.py`, `stack/tests/test_screen_entry.py`, existing runner tests

**Interfaces:**
- API (internal port 8980): `POST /screens {"device","width","height","fps"}` → 200 `{"screen": D, "pipewire": "/run/couchdogs-screens/D/run/pipewire-0"}` once the screen's PipeWire socket and Gamescope node exist (up to 30 s, else 503); `POST /screens/D/release` → 200; `/screens/D/home|launch|stop` = today's `/home|/launch|/stop` for screen D; bare paths stay screen `tv`.
- Screen D = container `couchdogs-screen-D` (image `couchdogs-screen:local`, `SCREEN_BACKEND=headless`, `SCREEN_RESOLUTION=WxH`, `SCREEN_FPS`, 1g cap, render node only) + shell container `couchdogs-D-shell` (`RUNNER_URL=http://runner:8980/screens/D`). Both mount volume `couchdogs-screens` with Docker volume subpaths `D/x11` → `/tmp/.X11-unix` and `D/run` → `/run/couchdogs`; app containers of screen D get the same. Labels `couchdogs.screen=D`.
- Focus on a device screen runs `xprop` through `docker exec couchdogs-screen-D` (the TV keeps its mounted socket). `Screen` gets an injectable `run`.
- Idle: a released screen stops (apps first, 15 s grace, then shell and screen; volumes' contents stay) after `SCREEN_IDLE_MINUTES` (default 30); a new `/screens` for D cancels the timer.
- `entry.sh` headless mode: `gamescope --backend headless -W/-H/-r`, no `/dev/snd`, PipeWire null sink `couchdogs` as default (`pactl load-module module-null-sink sink_name=couchdogs`).

- [ ] **Step 1:** pytest: `test_open_screen_starts_screen_and_shell` (container specs: names, caps, subpaths, env), `test_open_screen_reuses_running`, `test_release_stops_after_idle` (fake clock), `test_relaunch_cancels_idle_stop`, `test_screen_paths_route_to_their_screen` (`/screens/D/launch` starts `couchdogs-D-es-de` with D's mounts), `test_device_focus_uses_docker_exec`; `test_screen_entry.py`: `test_headless_mode_command` (DRY=1 output has `--backend headless -W 1280 -H 720 -r 60` and the null sink). Run: fail.
- [ ] **Step 2:** Implement; all Python tests pass.
- [ ] **Step 3:** Commit `runner: one screen per device, headless screens`.

### Task 11: Compose service, docs, host check

**Files:**
- Modify: `stack/compose.yml` (service `server`: image `couchdogs-server:local`, `network_mode: host`, `mem_limit: 512m`, render node, volumes `couchdogs-screens:/run/couchdogs-screens`, `couchdogs-padd:/run/couchdogs-padd`, `${COUCHDOGS_DATA}/cfg:/wolf-cfg:ro`, state volume `couchdogs-server`; profile `server` so `up` does not start it while Wolf holds the ports), `stack/.env.example` (`SERVER_BASE_PORT`, `SCREEN_IDLE_MINUTES`), `docs/architecture.md`, `docs/roadmap.md`, `README.md`, `stack/images/README.md` (server image build), `stack/server/entry.sh` (runs `import_wolf.py`, then the server)
- Host scripts live outside the repo (`~/.tmp/couchdogs/m6/`), DRY=1 by default.

- [ ] **Step 1:** pytest `test_compose.py`: `test_server_has_mem_limit_and_host_network`, `test_server_not_in_default_profile`. Implement; tests pass. Commit `stack: server service (profile server), docs`.
- [ ] **Step 2:** Host, TV untouched, Wolf untouched: build `couchdogs-server:local` with `couchdogs-builder`; run `selftest-encode hevc 1920x1080 60 10` and `h264` in a throwaway capped container. Expected: both `fps=` at least 59.
- [ ] **Step 3:** Host: `/screens` for a throwaway device id at 1280x720, then a throwaway server container on `SERVER_BASE_PORT=49989` against it, with a scripted fake client that sends the pings and counts RTP packets for 10 s. Expected: video at the screen's fps, audio packets every 5 ms, then `release` and the idle stop (with `SCREEN_IDLE_MINUTES=1`).
- [ ] **Step 4:** Ask the owner before touching Wolf. With the OK: `docker compose stop wolf`, `docker compose --profile server up -d server`, owner launches "Couchdogs" on the handheld (existing pairing). Check: picture, sound, pad, Guide goes to the handheld's own home, ES-DE starts on the handheld's screen, TV untouched. Rollback: `docker compose stop server && docker compose up -d wolf`. Record results in `AGENTS.local.md` and the open TV/handheld checks in `local/tv-checks.md`.
- [ ] **Step 5:** Commit the docs with what was verified; push after the host grep.
