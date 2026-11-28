# M6b: Pair from the TV Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Moonlight device that asks to pair shows up on the TV's home screen, and the household types the PIN with the pad; no shell on the host.

**Architecture:** The server keeps each waiting pairing under an id and a name, and serves a tiny line-JSON API on a Unix socket in a volume it shares with the TV shell only. The shell's backend reads it on every home poll and forwards the PIN; the page shows a PIN card typed with the D-pad.

**Tech Stack:** C++20 + Boost.Asio (server), Python 3 stdlib (shell backend), plain JS (shell page), compose.

**Spec:** `docs/superpowers/specs/2026-11-14-own-core-design.md` section 5 ("Pairing: PIN typed with the pad on the TV shell (no keyboard)") and section 3 (new shell page: pairing). Owner, 2026-11-15: "start next steps, I'll test later" (the calls below are mine, marked in the design notes).

## Design notes (my calls)

- **Why a socket, not HTTP.** The server runs on the host network and accepts the PIN only from loopback; the shell is on the compose bridge and cannot reach host loopback. A Unix socket on a named volume (`pair-sock`, mounted only in `server` and `shell`) keeps the PIN path off the LAN with no token to manage, the same pattern as `padd-sock`.
- **PIN swap fix.** Today `enter_pin` gives the PIN to the oldest waiting request, so with two devices waiting the PIN typed for one goes to the other. Every waiting request now gets an id; the PIN names the id. `POST /pin` on loopback keeps working for scripts: with exactly one request waiting the id may be left out, with more it is required.
- **Device names.** Every Moonlight client sends the same `uniqueid=0123456789ABCDEF` and devicename, so the stored name today is the same constant for every device. The name becomes the client address's reverse-DNS host name (first label, as home routers hand out DHCP names), else `Device at <address>`. Resolved before the pairing lock is taken, bounded by the resolver; a failure is the fallback, never an error. Imported Wolf pairings keep their names.
- **Not interrupting the TV.** The PIN card shows on the home screen only; an app in front is not interrupted (the player presses Home). Moonlight waits for the PIN up to the server's 2 minute timeout.
- **Out of scope here:** renaming and unpairing devices (later shell page), joining another device's screen (M6c), pairing from a phone browser.

## Global Constraints

- Socket path: `/run/couchdogs-pair/pair.sock`, from env `PAIR_SOCKET_DIR` (default `/run/couchdogs-pair`). The socket is created 0666 so the shell's uid can connect; access is limited by mounting the volume in `server` and `shell` only.
- Protocol: one JSON object per line in, one JSON object per line out, then the server closes. Requests: `{"op":"list"}` → `{"pending":[{"id":"<id>","name":"<name>","address":"<ip>","waiting_s":<int>}]}`; `{"op":"pin","id":"<id>","pin":"<digits>"}` → `{"ok":true}` or `{"error":"<fixed text>"}`. Anything else → `{"error":"unknown op"}`. Lines over 4096 bytes are refused.
- Ids: 8 lowercase hex characters, random per request, never the uniqueid or the address.
- PIN: 4 digits (Moonlight's), checked as `^[0-9]{4}$` by the shell backend and the server.
- Never log a PIN, salt, certificate or key. Log id, name and address only.
- Shell backend timeout on the socket: 2 s; a missing socket means "server not running", and `/api/home` still answers without a `pairing` field.
- Docs move with code: README step 5, `docs/architecture.md` (server and shell rows), roadmap M6 status.
- Shell: bash `set -euo pipefail`; no em dashes in docs; every container keeps its memory limit.

## Review Focus

- Two devices waiting at once: each PIN reaches its own device (test in Task 1).
- A device that gives up (Moonlight cancel) while the card is open: the card disappears on the next poll and a late PIN answers "no longer waiting" (Tasks 1 and 2).
- A wrong PIN: Moonlight reports the failure; the TV card closes, nothing is stored (existing phase tests cover the crypto; Task 2 shows the server's answer).
- Server restarted while the shell polls: `/api/home` keeps working without pairing (Task 2).
- Reverse DNS that hangs or fails: pairing still proceeds with the fallback name (Task 1).

---

### Task 1: Server: ids, names, the pair socket

**Files:**
- Modify: `stack/server/src/http.hpp`, `stack/server/src/http.cpp` (Pairing: ids, `list()`, `enter_pin(id, pin)`, names; `POST /pin` optional `id`)
- Create: `stack/server/src/pair_socket.hpp`, `stack/server/src/pair_socket.cpp`
- Modify: `stack/server/src/main.cpp` (start the socket beside the HTTP servers, stop it on SIGTERM), `stack/server/CMakeLists.txt`
- Modify: `stack/compose.yml` (volume `pair-sock` on `/run/couchdogs-pair` in `server` and `shell`, `PAIR_SOCKET_DIR` env on `server`)
- Test: `stack/server/tests/test_http.cpp`, create `stack/server/tests/test_pair_socket.cpp`

**Interfaces:**
- Produces: `struct Pairing::Waiting { std::string id, name, address; int waiting_s; };` `std::vector<Waiting> Pairing::list() const;` `enum class PinResult { ok, no_such_request, bad_pin };` `PinResult Pairing::enter_pin(const std::string &id, const std::string &pin);` `std::string device_name(const std::string &address);` (reverse DNS, first label, else `Device at <address>`; injectable resolver for tests: `std::function<std::optional<std::string>(const std::string&)>`). `class PairSocket { PairSocket(Pairing&, std::filesystem::path dir); void stop(); }` serving the protocol in Global Constraints on its own thread.

- [ ] **Step 1: Failing tests** in `test_http.cpp`: `two waiting devices each get their own PIN` (begin A and B, `enter_pin(B.id, "1234")` answers B's reply only, A still listed); `list shows id, name, address`; `enter_pin with an unknown id is no_such_request`; `a PIN that is not 4 digits is bad_pin`; `device_name uses the first label of the reverse name` (`"handheld.lan"` → `"handheld"`) and `falls back to Device at <ip>` (resolver returns nullopt); `POST /pin without id works with one waiting, refuses with two`. In `test_pair_socket.cpp`: list over a real socket in a temp dir, pin over the socket, unknown op, oversize line.
- [ ] **Step 2:** Run `stack/server/test.sh` (or the repo's local ctest wrapper the M6a tasks used); expect the new cases to fail to compile or fail.
- [ ] **Step 3:** Implement. `begin()` resolves the name before taking `mutex_` (the `Request` gains `name` from `device_name(client_ip)`; `cache_key` unchanged). Ids from `std::random_device`, 8 hex chars, regenerated on a clash. The socket: Boost.Asio `local::stream_protocol` acceptor, remove a stale socket file first, one request per connection, 2 s read deadline.
- [ ] **Step 4:** Tests pass (whole ctest suite).
- [ ] **Step 5:** Commit `server: pairings get ids and names, the TV shell can enter the PIN over a socket`.

### Task 2: Shell: the PIN card

**Files:**
- Modify: `stack/shell/server.py` (`/api/home` adds `"pairing": [{id, name, address}]` when the socket answers; `POST /api/pair {id, pin}` → the server's answer; env `PAIR_SOCKET` default `/run/couchdogs-pair/pair.sock`)
- Modify: `stack/shell/web/shell.js`, `stack/shell/web/shell.css` (card kind `"pair"`)
- Test: `stack/tests/test_shell_server.py` (or the existing shell backend test file; extend it)

**Interfaces:**
- Consumes: Task 1's socket protocol.
- Produces: `/api/home` field `pairing` (absent when the socket is missing or slow), `POST /api/pair`.

- [ ] **Step 1: Failing tests** with a fake Unix-socket server in a temp dir: home includes `pairing` from the socket; home without the socket has no `pairing` and still 200; `/api/pair` with a non-4-digit PIN is 400 without touching the socket; `/api/pair` forwards `{"op":"pin",...}` and returns `{"ok":true}`; a socket error answer becomes 409 with the server's text.
- [ ] **Step 2:** Run `uv run --no-project --with pytest python -m pytest -q stack/tests` (or the repo's usual command); expect failures.
- [ ] **Step 3:** Implement the backend. Then the page: when a poll returns a pairing and no card is open, open a `"pair"` card for the first one: title `Pair <name>?`, line `Type the PIN shown on the device`, four digit boxes starting at 0; Up/Down change the focused digit (wrap 0-9), Left/Right move, A (OK) sends, B (Back) closes the card and ignores that id until it is no longer listed. The hint bar shows the keys like the other cards. Answer ok: `say("<name> paired")`; error: `say(<server text>)`. A pairing that leaves the list while its card is open closes the card.
- [ ] **Step 4:** Tests pass; load the page against a stub backend in Servo or a browser only if the existing test setup has one (one capture is enough).
- [ ] **Step 5:** Commit `shell: pair a Moonlight device with the pad`.

### Task 3: Docs

**Files:** `README.md` (step 5: the PIN is typed on the TV's home screen; `curl` stays as the fallback, with `"id"` when several wait), `docs/architecture.md` (server row: pair socket, ids, names; shell row: PIN card; drop "M6b moves..." notes), `docs/roadmap.md` (M6 status: M6b built).

- [ ] **Step 1:** Edit the three docs; run the host-detail grep from `AGENTS.local.md`.
- [ ] **Step 2:** Commit `docs: pairing happens on the TV`.
