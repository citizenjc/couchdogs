# M7c: first-run wizard, household password and LAN page, implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A fresh install asks on the TV what the household watches and plays and installs it; a household password (three words) guards a LAN web page where a phone or laptop can pair a Moonlight device, use the store and change the password; `./couchdogs password` sets it from a host shell.

**Architecture:** The runner owns the household state (password hash, session signing key, `wizard_done`) in its state volume, in a new module `household.py`, and serves it on its internal API (8980, compose bridge and host loopback only). The TV shell proxies the wizard calls like every other call. A new compose service `web` (runner image, our code mounted read-only, no Docker socket) serves the LAN page on `WEB_PORT`, checks logins through the runner, locks out guessing, and reuses the shell backend's `RunnerShell` and `PairClient` for store and pairing.

**Tech Stack:** Python 3.13 stdlib (`hashlib.scrypt`, `hmac`, `secrets`, `http.server`), plain HTML/CSS/JS, bash, pytest.

**Spec:** `docs/superpowers/specs/2026-11-16-m7-store-wizard-design.md` (sections "First-run wizard", "LAN page", step 3).

## Global Constraints

- Plain, direct writing in docs and UI text. No em dashes anywhere (code, comments, docs, UI strings).
- Never log or print a password, hash, salt, session token or PIN, except `./couchdogs password` printing the words it made for the person who ran it.
- Every container has a memory limit (`mem_limit` = `memswap_limit`).
- Shell scripts: bash, `set -euo pipefail`, shellcheck clean (`uv run --no-project -q --with shellcheck-py shellcheck <file>`).
- Tests: `cd stack && uv run --no-project -q --with pytest --with pyyaml python -m pytest -q tests`; JS: `node --check stack/shell/web/shell.js` and the same for `stack/web/static/web.js`.
- Comments explain why, as in the surrounding code. No host details (see AGENTS.md rule 5).
- Word list: EFF short word list 1 (1,296 words, CC BY 3.0, https://www.eff.org/files/2016/09/08/eff_short_wordlist_1.txt, sha256 `8f5ca830b8bffb6fe39c9736c024a00a6a6411adb3f83a9be8bfeeb6e067ae69`), stored as `stack/runner/words.txt`, one word per line (second column only), with a credit line in `README.md`'s credits.
- Password: three words joined by single spaces when made by Couchdogs; a typed one is any string of 8 to 128 characters after trimming outer whitespace. Compared after `strip()` and lowercasing.
- scrypt: `n=2**14, r=8, p=1, dklen=32`, 16-byte random salt; compare with `hmac.compare_digest`.
- Session: token `<expiry unix>.<random 16 hex>.<hmac-sha256 hex>` signed with a 32-byte secret kept with the hash; valid 30 days; setting a new password makes a new secret (every session ends).
- `WEB_PORT` default **8970** (8960 is the control API, 8980 the runner, 8990 padd).
- Lockout: 5 failed logins from one client address lock that address for 60 s (web service, in memory).

## Review Focus

1. Household file missing, empty, junk or unreadable: the TV home and the web page still work (no password set, wizard decided by installed apps); one log line, never a crash.
2. A login guess flood from one address: the sixth try inside the lock answers 429 without asking the runner.
3. A request to any web API without a valid cookie (or with an expired, tampered, or old-secret token) gets 401, including store install and pair PIN.
4. Wizard on a host that already has apps (owner's upgrade path): never shown; on a fresh host after "finish": never shown again even if every app is later removed.
5. Two phones submitting the same PIN or install at once: same behaviour as the TV (the pair socket and the install queue already serialise).

---

### Task 1: Household state in the runner

**Files:**
- Create: `stack/runner/household.py`, `stack/runner/words.txt`
- Test: `stack/tests/test_household.py`

**Interfaces:**
- Produces: `class Household(path: str | Path, words_path: str | Path = <module dir>/words.txt)` with
  - `password_set -> bool` (property)
  - `wizard_done -> bool` (property)
  - `suggest() -> list[str]` (3 words from `secrets.choice`, all different)
  - `set_password(password: str) -> None` (raises `ValueError` on a password outside 8 to 128 chars after strip; new salt, new secret)
  - `check(password) -> bool` (False when none set or not a str)
  - `login(password) -> str | None` (a session token, or None)
  - `session_ok(token) -> bool`
  - `finish_wizard() -> None`
  - File: JSON `{"password": {"salt": hex, "hash": hex, "n": 16384, "r": 8, "p": 1}, "secret": hex, "wizard_done": bool}`, mode 0600, written via temp file + `os.replace` like `settings.py`.

- [ ] **Step 1: Write the failing tests** in `stack/tests/test_household.py`: `test_no_file_means_no_password_and_no_wizard_done`, `test_set_and_check_password_case_and_space_insensitive` (`"Acid Acorn Acre "` checks against `"acid acorn acre"`), `test_too_short_and_too_long_passwords_refused`, `test_file_is_0600_and_holds_no_password_text`, `test_login_gives_token_that_session_ok_accepts`, `test_tampered_expired_and_old_secret_tokens_refused` (new password -> old token refused; expiry in the past via monkeypatched `time.time`), `test_suggest_gives_three_different_listed_words`, `test_words_file_is_the_eff_short_list` (1296 lines, sha256 of `"\n".join(words)+"\n"` pinned by the implementer from the file it writes), `test_junk_or_unreadable_file_acts_as_empty_and_logs_once` (capsys: one `runner: household:` line for two reads), `test_finish_wizard_persists_and_keeps_password`.
- [ ] **Step 2: Run them, expect failures** (`ModuleNotFoundError: household`).
- [ ] **Step 3: Implement** `household.py` and `words.txt` (from the EFF file, second column). Module docstring says why the runner holds this (one source of truth for the wizard, reachable only on the bridge and loopback).
- [ ] **Step 4: Run** `pytest -q tests/test_household.py`, expect all pass; full suite green.
- [ ] **Step 5: Commit** `runner: household password and wizard state (M7c)`.

### Task 2: Runner API for the household and the wizard

**Files:**
- Modify: `stack/runner/api.py`, `stack/runner/runner.py` (wizard decision and install queueing)
- Test: `stack/tests/test_runner_api.py`, `stack/tests/test_runner.py`

**Interfaces:**
- Consumes: `Household` (Task 1); `runner.install(app_id)` and `runner.store()` (exist).
- Produces (internal API on 8980, JSON):
  - `GET /household` -> `{"password_set": bool, "wizard": bool, "watch": [...], "play": [...]}` where `wizard` is true only when `wizard_done` is false and no catalogue app is installed; `watch`/`play` are the store cards of that kind (`id`, `title`, `icon`, `about`, `needs` from `runner.store()`), only when `wizard` is true, else `[]`.
  - `POST /household/words` -> `{"words": [w1, w2, w3]}` (a suggestion, nothing stored)
  - `POST /household/password {"password": str}` -> `{}`; 400 with `{"error": ...}` on a bad one
  - `POST /household/login {"password": str}` -> `{"token": str}`; 401 `{"error": "wrong password"}`; 409 `{"error": "no household password yet: run ./couchdogs password on the host"}` when none set
  - `POST /household/session {"token": str}` -> `{}` or 401
  - `POST /household/wizard {"apps": [ids], "password": str | null}` -> `{"queued": [ids]}`: sets the password when given (and none set yet; when one is set it is ignored), queues an install for each known catalogue id in order (unknown ids are 400 before anything happens), then `finish_wizard()`. 409 when the wizard is no longer due.
  - The runner creates `Household(STATE_DIR/household.json)` once at start.

- [ ] **Step 1: Failing tests** in the API tests (pattern of the existing `/settings` and `/store/install` tests): every route above, including bad bodies (non-dict, non-str password) answering 400, `/household` with ES-DE installed answering `wizard: false`, wizard POST twice answering 409 the second time, `/household/login` never echoing the password in any log line (capsys).
- [ ] **Step 2: Run, expect failures.**
- [ ] **Step 3: Implement** the routes in `api.py` (POST paths list) and the wizard decision in `runner.py`.
- [ ] **Step 4: Full suite green.**
- [ ] **Step 5: Commit** `runner: household and wizard API (M7c)`.

### Task 3: TV wizard and the password card in the shell

**Files:**
- Modify: `stack/shell/server.py`, `stack/shell/web/shell.js`, `stack/shell/web/shell.css`, `stack/shell/web/index.html` if needed
- Test: `stack/tests/test_shell_server.py`, `stack/tests/test_store_shell_js.py` (or a new `test_wizard_shell_js.py` in the same style)

**Interfaces:**
- Consumes: Task 2's routes.
- Produces (shell backend): `GET /api/household`, `POST /api/household/words`, `POST /api/household/password`, `POST /api/household/wizard`, proxied 1:1 to the runner with the same bodies and codes (`RunnerShell.household()`, `.words()`, `.set_password(pw)`, `.wizard(apps, password)`). No login route in the shell (the TV is trusted, it is in the room).

- [ ] **Step 1: Failing tests:** backend proxies (bodies forwarded, runner errors passed through with their code), and JS structure checks in the style of the existing store JS tests: a wizard view with five pages in the spec's order, the Play page's "Set a games folder with ./couchdogs setup first" note for a card whose `needs` lists a missing folder, the Options menu holding "Household password".
- [ ] **Step 2: Run, expect failures.**
- [ ] **Step 3: Implement.** On start and after each `/api/household` poll the shell shows the wizard instead of home when `wizard` is true. Pages (pad only, A next/toggle, B back): 1 "Welcome to Couchdogs. Pick what this TV is for."; 2 Watch toggles; 3 Play toggles; 4 "Household password": the three words large, "X Other words", and the LAN address `http://<host>:<WEB_PORT>` (the runner adds `web_url` to `/household`, built from `WEB_PORT` and the host's address the shell already shows for pairing, or omitted when unknown); when `password_set` is true page 4 says "A household password is set" and sends `password: null`; 5 Install: lists the picks, A "Start", which posts the wizard and goes home. Options gains "Household password": a card with three new words, A "Use these" (posts the password), X "Other words", B Close; after A it says "Saved. Signed-in phones must sign in again."
- [ ] **Step 4: Tests green, `node --check`.**
- [ ] **Step 5: Commit** `shell: first-run wizard and household password card (M7c)`.

### Task 4: The LAN page (`web` service)

**Files:**
- Create: `stack/web/web.py`, `stack/web/static/index.html`, `stack/web/static/web.js`, `stack/web/static/web.css`
- Modify: `stack/compose.yml` (service `web`), `.env.example` (`WEB_PORT=8970`), `couchdogs` setup keeps `WEB_PORT`
- Test: `stack/tests/test_web.py`, `stack/tests/test_compose.py`

**Interfaces:**
- Consumes: Task 2's runner routes; `RunnerShell`, `PairClient` from `stack/shell/server.py` (imported with `/couchdogs/shell` on `sys.path`).
- Produces: HTTP on `0.0.0.0:8970` in the container:
  - `GET /` static page; `GET /api/me` -> `{"signed_in": bool, "password_set": bool, "wizard": bool}` (no cookie needed)
  - `POST /api/login {"password"}` -> sets cookie `couchdogs_session=<token>; HttpOnly; SameSite=Strict; Path=/; Max-Age=2592000`; 401 wrong, 409 none set, 429 locked (`{"error": "too many tries, wait a minute"}`)
  - `POST /api/logout` clears the cookie
  - Signed in only (401 otherwise): `GET /api/pair` (pending list from `PairClient.pending()`), `POST /api/pair {"id","pin"}` (same checks as the shell), `GET /api/store`, `POST /api/store/install|remove {"app_id"}`, `POST /api/password {"password"}`, `GET /api/household`, `POST /api/household/wizard`.
  - Every POST must have `Content-Type: application/json` (415 otherwise): with `SameSite=Strict` this keeps other sites' forms from acting.
  - Compose: `web` from `couchdogs-runner:local`, `entrypoint: ["python", "/couchdogs/web/web.py"]`, `init: true`, `restart: unless-stopped`, `mem_limit`/`memswap_limit` `128m`, ports `"${WEB_PORT:-8970}:8970"`, env `RUNNER_URL: http://runner:8980`, volumes `./web:/couchdogs/web:ro`, `./shell:/couchdogs/shell:ro`, `pair-sock:/run/couchdogs-pair`; `depends_on: [runner]`; no Docker socket.

- [ ] **Step 1: Failing tests** (`test_web.py`, a fake runner like the shell server tests use): login sets the cookie with all four attributes; wrong password 401; sixth try within 60 s is 429 and the runner saw only five; every signed-in route answers 401 without a cookie and with a tampered one (runner says 401); a POST with `text/plain` answers 415; `/api/me` without password set says `password_set: false`; static files cannot escape the static folder (`/../web.py` is 404); no log line contains the password or the token (capsys). `test_compose.py`: `web` has the caps above and no `/var/run/docker.sock`.
- [ ] **Step 2: Run, expect failures.**
- [ ] **Step 3: Implement.** The page: when no password is set it says "Run ./couchdogs password on the host to set the household password." and nothing else; else a sign-in box; signed in: Pair (waiting devices with a four-digit box each, polled every 2 s), Store (Watch and Play lists with the TV's states and actions, Remove asks to confirm with "Its settings and saves stay."), Wizard (only while due, the same choices as the TV, password step skipped because one is set), Password (new password twice, or "Make three words"). Phone-first layout, works without JS frameworks.
- [ ] **Step 4: Tests green; `node --check stack/web/static/web.js`.**
- [ ] **Step 5: Commit** `web: household LAN page for pairing and the store (M7c)`.

### Task 5: `./couchdogs password` and docs

**Files:**
- Modify: `couchdogs`, `stack/runner/household.py` (a `__main__` for `set`), `README.md`, `docs/architecture.md`, `docs/roadmap.md`, the M7 spec (password lives in the runner, port 8970), `docs/decisions/0022-household-password-and-lan-page.md` (new, Proposed, my call), `docs/upstream.md` not touched
- Test: `stack/tests/test_setup.py` (or a new `test_password_cli.py`)

**Interfaces:**
- `./couchdogs password` runs `docker compose -f stack/compose.yml exec [-T] runner python /app/household.py set` (like `pair`). The module's `set`: with a terminal, asks "New household password (empty: make three words): " without echo (`getpass`), asks again to confirm a typed one; empty makes three words and prints them once with "Household password: w1 w2 w3"; without a terminal reads one line from stdin. Prints "Signed-in phones must sign in again." when one was set before.

- [ ] **Step 1: Failing tests:** `couchdogs password` with a stub `docker` on PATH calls `compose ... exec -T runner python /app/household.py set`; `household.py set` from stdin sets a password that `check` accepts and prints nothing of it; empty stdin makes three words and prints them.
- [ ] **Step 2: Run, expect failures.**
- [ ] **Step 3: Implement**, then docs: README (setup steps: password, LAN page address; credit for the EFF word list), architecture (web service row/line), roadmap M7c status ("built, not rolled out"), ADR 0022 (context: pairing and the store without a TV; decision: three words, runner holds the hash, web service on 8970 over plain HTTP with lockout and strict cookies; consequences: plain HTTP on the LAN, a restart of `web` keeps sessions because they are signed, a new password signs everyone out).
- [ ] **Step 6: Full suite green, shellcheck clean.**
- [ ] **Step 7: Commit** `couchdogs password; M7c docs and ADR 0022`.
