# Voice typing from a remote's mic button: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Press the mic on an ATVV remote, speak, and the words are typed into the app in front on the screen that remote drives, with the status pill saying what is happening.

**Architecture:** A new `voice` compose service holds one ATVV session per connected remote over the host's BlueZ (system D-Bus, jeepney), decodes IMA ADPCM, ends the take on silence, a second press or 10 s, transcribes with faster-whisper on the CPU, and calls the runner's existing `POST /type` and `POST /notify`. padd tells it which screen the TV's input goes to; the runner holds the household's voice languages. Pure modules (decoder, endpoint, session, text) carry the logic and the tests; `voice.py` only wires them to the bus and HTTP.

**Tech Stack:** Python 3.13, jeepney 0.9.0 (as the runner), faster-whisper (pin the current release at build), numpy, CTranslate2 int8 on CPU; the pill's GTK/cairo overlay; the shell's JS Settings page.

**Spec:** `docs/superpowers/specs/2026-11-26-remote-voice-typing-design.md` (approved 2026-11-26). Read it before any task.

## Global Constraints

- ATVV bytes, verbatim from the spike: GET_CAPS `0a 01 00 00 03 07`; START_SEARCH `08`; MIC_OPEN `0c 00`; MIC_OPEN_ERROR starts `0c 01`; AUDIO_START starts `04`; AUDIO_STOP from the remote starts `00`; MIC_CLOSE `0d`. Service `ab5e0001-5a21-4f05-bc7d-af01f617b664`, TX `ab5e0002-…`, audio `ab5e0003-…`, control `ab5e0004-…` (same suffix).
- MIC_OPEN must be written within 3 s of START_SEARCH (the remote gives up after about 3 s).
- Audio: IMA ADPCM, high nibble first, predictor 0 and step index 0 at every AUDIO_START, 16 kHz mono, frames of 128 bytes (decode any length).
- Take ends on 1.2 s of silence after speech, a second START_SEARCH, the remote's AUDIO_STOP, or 10 s after AUDIO_START; then MIC_CLOSE.
- Text: trimmed, inner newlines become spaces, the final full stop dropped; no Enter after it.
- One session at a time across all remotes; a press elsewhere while one listens or transcribes gets the busy pill and no MIC_OPEN.
- Languages: household setting `voice_languages`, a list of Whisper codes, empty = any language. With a list, the listed language Whisper scores highest is used.
- Model `base` (multilingual), CPU, int8, baked into the image at build, loaded at start, never downloaded at run time.
- `voice` container memory limit `1g` (memswap the same), unless Task 8's measurement on the host says otherwise.
- Never log audio or words; log only that a session happened, its length in seconds and its outcome. No audio on disk.
- Not in the no-TV compose (`compose.no-tv.yml` puts it in profile `tv`, like `shell`).
- Pill words (exact): "Listening…", "Writing…", then the typed words, or "Didn't catch that", "Voice isn't available", "Someone else is talking", "Nothing to type into here".
- Plain docs, no em dashes; shell is bash `set -euo pipefail`, shellcheck-clean (`uvx --from shellcheck-py shellcheck`). Commits carry no Claude attribution lines. Stage with `git -c core.fileMode=false add`.
- Tests run with: `uv run --no-project --with pytest --with pyyaml --with numpy python -m pytest stack/tests -q` (add `-k` or a file path for one test).

## Review Focus

1. A remote that disconnects mid-take (battery, range): the session ends, the pill clears, the busy lock is released so the next press works. Test in Task 3 (`test_gone_while_listening_frees_the_lock`).
2. Whisper's hallucinated "Thank you." on a take with no speech: never typed; a take the endpoint never heard speech in is "Didn't catch that" without calling the model. Tests in Task 2 (`test_no_speech_never_done_as_heard`) and Task 3 (`test_take_without_speech_is_nothing`).
3. The model still loading, or failed to load, when the mic is pressed: "Voice isn't available" and no MIC_OPEN, so the remote does not stream into nothing. Test in Task 3 (`test_unavailable_sends_no_mic_open`).
4. Audio notifications outside a take (before AUDIO_START, after the end, odd lengths): ignored, no crash, no state change. Test in Task 3 (`test_audio_outside_a_take_is_ignored`).
5. `/type` answering 404/409 or the runner unreachable: the pill says "Nothing to type into here" (404/409) and the service keeps running; an unreachable runner is logged and the next press works. Test in Task 7 (`test_type_refused_shows_nothing_to_type`, `test_runner_down_does_not_kill_the_loop`).

## Image (owner's call, 2026-11-26)

No new image: the voice code, faster-whisper and the model go into the **padd image** (pinned `python:3.13-slim`), and compose runs a separate `voice` container from it with entrypoint `python /app/voice.py`. Own container, own memory limit: a model crash or its RAM never takes padd's keys down. Not the Fedora base image (graphics, not needed). Recorded in ADR 0042.

---

### Task 1: ADR 0042 and the ADPCM decoder

**Files:**
- Create: `docs/decisions/0042-voice-typing.md`
- Create: `stack/voice/adpcm.py`
- Modify: `stack/tests/conftest.py` (add `sys.path.insert(0, str(STACK / "voice"))` beside the padd line)
- Test: `stack/tests/test_voice_adpcm.py`

**Interfaces:**
- Produces: `class ImaAdpcm` with `reset() -> None` and `decode(data: bytes) -> array.array` (typecode `"h"`, two samples per byte, high nibble first, state carried across calls).

- [ ] **Step 1: Write ADR 0042** (about 15 lines, status Accepted, the owner approved the design): context (BPR3S mic, ATVV), decision (the `voice` service, faster-whisper `base` CPU int8, household languages, run from the padd image as its own container), consequences (about 1 GB RAM, offline, any ATVV remote). Credits: faster-whisper (MIT, SYSTRAN), Whisper weights (MIT, OpenAI), CTranslate2 (MIT), the ATVV protocol as Google's (spoken, not copied). Link the spec.

- [ ] **Step 2: Write the failing tests**

```python
from adpcm import ImaAdpcm

def test_first_nibbles_from_rest():
    assert list(ImaAdpcm().decode(bytes([0x77]))) == [11, 41]
    assert list(ImaAdpcm().decode(bytes([0x70]))) == [11, 13]

def test_sign_bit_goes_down():
    assert list(ImaAdpcm().decode(bytes([0xF0]))) == [-11, -13]

def test_state_carries_across_frames():
    one = ImaAdpcm(); whole = list(one.decode(bytes([0x77, 0x77])))
    two = ImaAdpcm(); split = list(two.decode(bytes([0x77]))) + list(two.decode(bytes([0x77])))
    assert whole == split

def test_reset_starts_again():
    d = ImaAdpcm(); d.decode(bytes([0x77] * 10)); d.reset()
    assert list(d.decode(bytes([0x70]))) == [11, 13]

def test_clamps_to_int16():
    out = ImaAdpcm().decode(bytes([0x77] * 200))
    assert max(out) == 32767

def test_128_byte_frame_is_256_samples():
    assert len(ImaAdpcm().decode(bytes(128))) == 256
```

- [ ] **Step 3: Run them, expect FAIL** (`No module named 'adpcm'`).

- [ ] **Step 4: Implement `ImaAdpcm`** with the standard IMA step table (89 entries) and index table `[-1,-1,-1,-1,2,4,6,8]` repeated for the sign bit; index clamped 0..88, predictor clamped to int16. Module docstring names the format facts from the spec.

- [ ] **Step 5: Run them, expect PASS.**

- [ ] **Step 6: Commit** `voice: ADR 0042 and the remote's ADPCM decoder`.

### Task 2: End of a take (silence detector)

**Files:**
- Create: `stack/voice/endpoint.py`
- Test: `stack/tests/test_voice_endpoint.py`

**Interfaces:**
- Produces: `class Endpoint(rate: int = 16000)` with `feed(samples: Sequence[int]) -> bool` (True once the take should end on silence), `heard: bool` (speech seen at all), `seconds: float` (audio fed so far). Constants `SPEECH_RMS = 600`, `SILENCE_S = 1.2`, `WINDOW = 256` (samples per RMS window).

- [ ] **Step 1: Write the failing tests** (helpers build int16 lists: `tone(seconds, amp)` a 440 Hz sine, `quiet(seconds)` zeros, `offset(seconds, dc)` a constant)

```python
def test_speech_then_silence_ends_after_1_2_s():
    e = Endpoint(); assert not e.feed(tone(0.5, 4000))
    assert not e.feed(quiet(1.1)); assert e.feed(quiet(0.2)) and e.heard

def test_no_speech_never_done_as_heard():
    e = Endpoint(); assert not e.feed(quiet(5)) and not e.heard

def test_pause_shorter_than_1_2_s_keeps_listening():
    e = Endpoint(); e.feed(tone(0.5, 4000)); e.feed(quiet(0.8))
    assert not e.feed(tone(0.3, 4000)) and not e.feed(quiet(0.8))

def test_dc_offset_is_not_speech():
    e = Endpoint(); assert not e.feed(offset(2, 3000)) and not e.heard

def test_seconds_counts_samples():
    e = Endpoint(); e.feed(quiet(0.5)); assert abs(e.seconds - 0.5) < 0.02
```

- [ ] **Step 2: Run, expect FAIL.**

- [ ] **Step 3: Implement `Endpoint`**: per 256-sample window, RMS after subtracting a running mean (exponential, about 0.5 s), so a DC offset reads as silence (the spike's audio had one); speech when RMS > `SPEECH_RMS`; done when `heard` and the silent run reaches `SILENCE_S`. Partial windows carry over between `feed` calls.

- [ ] **Step 4: Run, expect PASS.**

- [ ] **Step 5: Commit** `voice: end a take on silence after speech`.

### Task 3: The ATVV session and the one-at-a-time lock

**Files:**
- Create: `stack/voice/atvv.py`
- Test: `stack/tests/test_voice_atvv.py`

**Interfaces:**
- Consumes: `ImaAdpcm` (Task 1), `Endpoint` (Task 2).
- Produces: constants `SERVICE, TX, AUDIO, CONTROL` (UUID strings), `GET_CAPS, MIC_OPEN, MIC_CLOSE` (bytes); `class Voice(available: Callable[[], bool])` with methods, each returning `list[tuple]` of actions:
  - `control(remote: str, data: bytes, now: float)`, `audio(remote: str, data: bytes, now: float)`, `tick(now: float)`, `gone(remote: str)`, `finished()` (the service calls it when transcription and typing are over; releases the lock).
  - Actions: `("write", remote, bytes)`, `("pill", key)` with key in `"listening" | "writing" | "nothing" | "unavailable" | "busy"`, `("heard", remote, array('h'))` (the whole take, for transcription), `("clear",)` (pill goes).
  - `busy: bool` property.

- [ ] **Step 1: Write the failing tests** (a fake remote is just calls on `Voice`; `FRAME = bytes([0x77]*64 + [0xF7]*64)` loud, `QUIET = bytes(128)`)

```python
def test_press_opens_the_mic():
    v = Voice(lambda: True)
    assert v.control("r1", b"\x08", 0) == [("write", "r1", b"\x0c\x00"), ("pill", "listening")]

def test_unavailable_sends_no_mic_open():
    assert Voice(lambda: False).control("r1", b"\x08", 0) == [("pill", "unavailable")]

def test_second_remote_is_busy():
    v = Voice(lambda: True); v.control("r1", b"\x08", 0)
    assert v.control("r2", b"\x08", 1) == [("pill", "busy")]

def test_audio_outside_a_take_is_ignored():
    v = Voice(lambda: True)
    assert v.audio("r1", FRAME, 0) == []
    v.control("r1", b"\x08", 0)
    assert v.audio("r1", FRAME, 0.1) == [] and v.audio("r1", b"\x01", 0.1) == []

def test_silence_after_speech_closes_and_hands_over():
    v = take_with_speech_then_quiet()   # helper: press, 04 ff 02 01, 30 FRAMEs, QUIETs until an action
    acts = v.last
    assert ("write", "r1", b"\x0d") in acts and ("pill", "writing") in acts
    assert any(a[0] == "heard" and len(a[2]) > 0 for a in acts) and v.busy

def test_second_press_stops_and_keeps_the_words():
    # press, AUDIO_START, 30 FRAMEs, then control 08 again -> MIC_CLOSE + heard (not discarded)

def test_ten_seconds_caps_a_take():
    # AUDIO_START at t=0, FRAMEs fed with t increasing; tick(10.01) -> MIC_CLOSE + heard

def test_remote_audio_stop_ends_the_take():
    # control b"\x00\x08" while listening -> MIC_CLOSE + heard

def test_take_without_speech_is_nothing():
    # only QUIET frames until 10 s -> MIC_CLOSE, ("pill","nothing"), no "heard", not busy

def test_mic_open_error_is_unavailable():
    # press, then control b"\x0c\x01\x0f" -> ("pill","unavailable"), not busy

def test_no_audio_start_within_3_s_gives_up():
    # press at 0, tick(3.1) -> MIC_CLOSE, ("pill","unavailable"), not busy

def test_gone_while_listening_frees_the_lock():
    # press r1, AUDIO_START, gone("r1") -> [("clear",)], not busy; r2 press -> MIC_OPEN

def test_finished_frees_the_lock():
    # after "heard", busy until finished(); then a press opens again

def test_adpcm_restarts_at_every_audio_start():
    # two takes with the same frames give the same "heard" samples
```

Each `#` line is a test the implementer writes in full with those exact bytes, times and expected actions.

- [ ] **Step 2: Run, expect FAIL.**

- [ ] **Step 3: Implement `Voice`**: states per active remote `opening` (MIC_OPEN sent, waiting for AUDIO_START, 3 s) → `listening` (decode, feed `Endpoint`, collect samples; end conditions from Global Constraints) → `writing` (lock held until `finished()`). Only one active remote. A `gone` of the active remote in any state clears the pill and frees the lock; a `gone` while `writing` frees the lock too (the result is dropped by the service: it checks `busy` before typing). Unknown control bytes are ignored.

- [ ] **Step 4: Run, expect PASS.**

- [ ] **Step 5: Commit** `voice: the ATVV session, one remote at a time`.

### Task 4: Words from audio

**Files:**
- Create: `stack/voice/stt.py`
- Test: `stack/tests/test_voice_stt.py`

**Interfaces:**
- Produces:
  - `clean(text: str) -> str` (strip, newlines and runs of spaces to one space, one final `.` dropped; `""` when nothing but punctuation is left).
  - `pick_language(scores: list[tuple[str, float]], allowed: list[str]) -> str | None` (None when `allowed` is empty: Whisper detects; else the allowed code with the highest score, the first allowed when none is scored).
  - `class Transcriber(model)` with `words(samples: array.array, languages: list[str]) -> str` (the cleaned text). `model` is a faster-whisper `WhisperModel` or a test fake with the same two methods: `detect_language(audio) -> (lang, prob, all_scores)` and `transcribe(audio, language=..., beam_size=..., condition_on_previous_text=False, without_timestamps=True) -> (segments, info)`.
  - `load(name: str = "base", root: str = "/models") -> Transcriber` (CPU, int8, `local_files_only=True`).

- [ ] **Step 1: Write the failing tests**

```python
def test_clean():
    assert clean("  Search for cats. ") == "Search for cats"
    assert clean("Dr. Who.") == "Dr. Who"
    assert clean("Who?") == "Who?"
    assert clean("a\nb   c") == "a b c"
    assert clean(" ... ") == ""

def test_pick_language():
    s = [("es", .5), ("pt", .3), ("en", .1)]
    assert pick_language(s, ["en", "pt"]) == "pt"
    assert pick_language(s, []) is None
    assert pick_language([("ja", .9)], ["en", "pt"]) == "en"

def test_words_uses_the_picked_language_and_float_audio():
    fake = FakeModel(scores=[("es", .5), ("pt", .3)], text=" Olá mundo. ")
    assert Transcriber(fake).words(array("h", [0, 16384, -16384]), ["en", "pt"]) == "Olá mundo"
    assert fake.language == "pt" and fake.audio.dtype == numpy.float32
    assert abs(fake.audio.mean()) < 1e-6      # DC removed, as the spike needed

def test_words_without_list_lets_whisper_detect():
    fake = FakeModel(scores=[], text="hello")
    Transcriber(fake).words(array("h", [1, 2]), [])
    assert fake.language is None and not fake.detect_called
```

- [ ] **Step 2: Run, expect FAIL.**

- [ ] **Step 3: Implement**: int16 → float32 / 32768, minus its mean; with a list, `detect_language` then `pick_language`; `transcribe(..., beam_size=5)`; join segment texts; `clean`. `load` imports faster_whisper inside the function so the tests need no model.

- [ ] **Step 4: Run, expect PASS.**

- [ ] **Step 5: Commit** `voice: words from a take, in the household's languages`.

### Task 5: The `listen` pill notice

**Files:**
- Modify: `stack/images/screen/pill.py` (add glyph `"mic"` to `GLYPH_SHAPES`: a capsule `("rect", 24, 8, 40, 38, 8, "white")`, a stand `("rect", 30, 44, 34, 54, 1, "white")` and base `("rect", 22, 52, 42, 56, 2, "white")`, centred on 32)
- Modify: `stack/images/screen/overlay.py` (docstring, `message()`, `Notice` from message, the drawer, the CLI usage `couchdogs-overlay listen <label> <seconds>`)
- Modify: `stack/runner/screens.py` (`_notice`, its docstring list in `notify`)
- Test: `stack/tests/test_overlay.py`, `stack/tests/test_runner_screens.py`, `stack/tests/test_pill_art.py`

**Interfaces:**
- Produces: datagram `{"op": "listen", "label": str (1..40 chars), "seconds": float (0 < s ≤ MAX_SECONDS)}`. A words pill with the `mic` glyph and the label; the glyph breathes (alpha 0.5..1, period 1.2 s) while it shows; a `listen` that arrives while a `listen` shows keeps its `started` (no slide again, only the words change, as `level` does); it fades out like a toast at `seconds`.

- [ ] **Step 1: Write the failing tests**

```python
# test_overlay.py
def test_listen_message():
    assert overlay.message("listen", label="Listening…", seconds=12) == {"op": "listen", "label": "Listening…", "seconds": 12.0}
    with pytest.raises(ValueError): overlay.message("listen", label="", seconds=12)
    with pytest.raises(ValueError): overlay.message("listen", label="x", seconds=61)

def test_listen_relabel_keeps_its_place():
    n1 = overlay.next_notice(NONE, {"op": "listen", "label": "Listening…", "seconds": 12}, 0)
    n2 = overlay.next_notice(n1, {"op": "listen", "label": "Writing…", "seconds": 12}, 2)
    assert n2.kind == "listen" and n2.label == "Writing…" and n2.started == 0

# test_runner_screens.py
def test_notice_listen():
    assert screens._notice({"op": "listen", "label": " Listening… ", "seconds": 12}) == {"op": "listen", "label": "Listening…", "seconds": 12.0}
    assert screens._notice({"op": "listen", "label": "", "seconds": 12}) is None

# test_pill_art.py
def test_mic_glyph_fits_the_box():
    assert all(0 <= v <= 64 for s in pill.glyph_shapes("mic") for v in s[1:5])
```

Use the overlay's real function name for building a `Notice` from a message (the one holding the `level`/`pick` branches near line 235); `next_notice` above stands for it.

- [ ] **Step 2: Run, expect FAIL.**

- [ ] **Step 3: Implement** the three files as the Interfaces block says, mirroring the `level` branches.

- [ ] **Step 4: Run the three test files, expect PASS**, then the whole suite.

- [ ] **Step 5: Commit** `pill: a listen notice with a mic`.

### Task 6: Where to type, and in which languages

**Files:**
- Modify: `stack/padd/padd.py` (HTTP handler: add `do_GET` for `/voice`)
- Modify: `stack/runner/settings.py` (`voice_languages() -> list[str]`, `set_voice_languages(codes) -> None`)
- Modify: `stack/runner/screens.py` (`set_settings` accepts `voice_languages`, a household key next to `group_by_kind` and `clock`)
- Modify: `stack/runner/api.py` (route `GET /voice`, docstring table)
- Modify: `stack/shell/web/shell.js` (Settings page: a "Voice languages" row opening a card of toggle chips, one per code in `VOICE_LANGUAGES`; none on reads "Any language")
- Test: `stack/tests/test_padd_peripherals.py`, `stack/tests/test_padd_remote.py` (or the padd HTTP test file that covers `/front`), `stack/tests/test_settings.py`, `stack/tests/test_runner_api.py`, `stack/tests/test_settings_shell_js.py`

**Interfaces:**
- Produces: padd `GET /voice` → `{"screen": router.input_screen("tv")}`; runner `GET /voice` → `{"languages": ["en", "pt"]}`; `POST /settings {"voice_languages": [...]}` (each a code from `VOICE_LANGUAGES`, no duplicates, at most 5; anything else 400 and nothing written).
- `VOICE_LANGUAGES` (runner `settings.py`, and the same list in shell.js with names): `en English, pt Português, es Español, fr Français, de Deutsch, it Italiano, nl Nederlands, pl Polski, uk Українська, ru Русский, tr Türkçe, ar العربية, hi हिन्दी, zh 中文, ja 日本語, ko 한국어, sv Svenska, da Dansk, no Norsk, fi Suomi`.

- [ ] **Step 1: Write the failing tests**

```python
def test_voice_command_key_reaches_no_app():          # test_padd_peripherals.py
    # a remote node sends KEY_VOICECOMMAND (582) down and up: send() is never called

def test_padd_voice_names_the_tv_input_screen():      # padd HTTP
    # router joined so input_screen("tv") == "d0123456789ab" -> GET /voice == {"screen": "d0123456789ab"}

def test_voice_languages_default_empty_and_round_trip(tmp_path):   # test_settings.py
    s = Settings(tmp_path / "s.json"); assert s.voice_languages() == []
    s.set_voice_languages(["en", "pt"]); assert Settings(tmp_path / "s.json").voice_languages() == ["en", "pt"]
    for bad in (["xx"], ["en", "en"], "en", ["en"] * 6): pytest.raises(ValueError, s.set_voice_languages, bad)

def test_get_voice_and_post_settings_voice_languages():   # test_runner_api.py
    # POST /settings {"voice_languages": ["pt"]} -> 200; GET /voice -> {"languages": ["pt"]}
    # POST /settings {"voice_languages": ["zz"]} -> 400, GET /voice unchanged
```

Plus one shell JS test in the style of `test_settings_shell_js.py`: choosing English and Português posts `{"voice_languages": ["en", "pt"]}`, and the row reads "English, Português"; with none it reads "Any language".

- [ ] **Step 2: Run, expect FAIL** (the padd key test may already pass: 582 is not in `KEY_VK`; keep it, it pins the spec's "padd drops KEY_VOICECOMMAND").

- [ ] **Step 3: Implement** as the Interfaces block says; a change toasts other homes like `clock` does.

- [ ] **Step 4: Run, expect PASS**, then the whole suite.

- [ ] **Step 5: Commit** `voice: padd names the input screen, the household picks voice languages`.

### Task 7: The `voice` service

**Files:**
- Create: `stack/voice/bluez.py` (jeepney: list BlueZ devices whose GATT has `SERVICE`; per remote, `StartNotify` on AUDIO and CONTROL, `WriteValue` on TX with `{"type": "command"}`; watch `PropertiesChanged` on those characteristics and `InterfacesRemoved`/`Connected=false` for `gone`; on a new connection write `GET_CAPS` once)
- Create: `stack/voice/voice.py` (main: load the model in a thread, `available` true once loaded; one bus thread feeding `Voice`; a 50 ms tick; a worker thread for `heard` → `Transcriber.words` → `/type` → pill → `finished()`)
- Modify: `stack/padd/Dockerfile` (copy `stack/voice/*.py` into `/app/`, install voice's packages, bake the model)
- Modify: `stack/compose.yml`, `stack/compose.no-tv.yml`
- Modify: `docs/architecture.md`, `README.md` (credits table), `docs/decisions/0038-remotes-keyboards-and-typing.md` (one line: voice types through `/type`, ADR 0042)
- Test: `stack/tests/test_voice_service.py`, `stack/tests/test_compose.py`

**Interfaces:**
- Consumes: `Voice` actions (Task 3), `Transcriber`/`load` (Task 4), `listen` notice (Task 5), padd `GET /voice` and runner `GET /voice` (Task 6), runner `POST /type {screen, text}` and `POST /notify {op,...}` (ADR 0038, 0033).
- Produces: `class Service(voice: Voice, bus_write: Callable[[str, bytes], None], http: Callable[[str, str, dict | None], tuple[int, dict]], transcriber_ready: Callable[[], Transcriber | None], log: Callable[[str], None])` with `run_actions(actions: list[tuple]) -> None` and `handle_heard(samples) -> None` (synchronous; `voice.py` calls it on the worker thread). Pills always go to the TV (`POST /notify`): the remote is in front of the TV. `voice.py` also serves `GET /health` → `{"ready": bool}` on port 8995 (env `VOICE_PORT`), so padd can tell when voice is down.
- Modify too: `stack/padd/peripherals.py` and `stack/padd/padd.py`: a KEY_VOICECOMMAND press (still never sent to the app) calls a `voice_down() -> bool` check on a thread (GET `http://voice:8995/health`, 1 s timeout; false or no answer = down) and, when down, sends the pill toast "Voice isn't available" 4 s through padd's TV pill sender. This is the spec's "if voice is down, the pill says so": the voice service cannot say it when it is the thing that is down. padd gets `VOICE_URL: http://voice:8995` in compose.

Pill mapping (exact): `listening` → `{"op":"listen","label":"Listening…","seconds":12}`; `writing` → `{"op":"listen","label":"Writing…","seconds":12}`; the words → `{"op":"toast","text":words,"seconds":3}`; `nothing` → toast "Didn't catch that" 3 s; `unavailable` → toast "Voice isn't available" 4 s; `busy` → toast "Someone else is talking" 3 s; `/type` 404/409 → toast "Nothing to type into here" 3 s; `clear` → `{"op":"clear"}`.

- [ ] **Step 1: Write the failing tests** (fakes for bus, HTTP and model; no D-Bus)

```python
def test_heard_types_into_the_input_screen():
    # padd GET /voice -> {"screen": "d0123456789ab"}, runner GET /voice -> {"languages": ["en","pt"]}
    # model gives "Search for cats." -> POST /type {"screen": "d0123456789ab", "text": "Search for cats"}
    # then POST /notify toast "Search for cats" 3 s, then voice.finished() called

def test_type_refused_shows_nothing_to_type():
    # /type answers 409 -> toast "Nothing to type into here", finished() called

def test_empty_words_are_nothing():
    # model gives " . " -> no /type, toast "Didn't catch that"

def test_runner_down_does_not_kill_the_loop():
    # http raises OSError for /type -> logged, finished() called, the next press opens the mic

def test_padd_down_types_on_the_tv():
    # padd GET /voice raises -> /type goes to screen "tv"

def test_voice_key_with_voice_down_says_unavailable():   # test_padd_peripherals.py
    # voice_down() True -> pill toast "Voice isn't available"; False -> no pill; send() never called

def test_logs_hold_no_words():
    # every log line after a take: contains "take", seconds and outcome; never the words
```

Compose/workflow tests: `voice` in `RUNTIME_SERVICES` with the padd image `${IMAGE_PREFIX-ghcr.io/citizenjc/}couchdogs-padd:${IMAGE_TAG:-latest}`, `entrypoint: ["python", "/app/voice.py"]`, `mem_limit` and `memswap_limit` `1g`, `init: true`, `restart: unless-stopped`, the `/run/dbus:/run/host-dbus:ro` volume and `DBUS_SYSTEM_BUS_ADDRESS` as the runner has, `RUNNER_URL`, `PADD_URL`; no new build service and no new workflow image; `voice` in `compose.no-tv.yml` with `profiles: [tv]`; padd's own limit stays `256m`.

- [ ] **Step 2: Run, expect FAIL.**

- [ ] **Step 3: Implement** `Service`, then `bluez.py` and `voice.py`. padd's Dockerfile: `pip install` pinned `faster-whisper`, `jeepney==0.9.0`, `numpy`; a build step downloads `Systran/faster-whisper-base` into `/models` (pin the Hugging Face revision) and the runtime has `HF_HUB_OFFLINE=1`; its header comment gains the voice parts and licences. Voice-only modules sit in their own layer after padd's so a padd code change does not re-download the model.

- [ ] **Step 4: Run the whole suite, expect PASS**; `docker build -f stack/padd/Dockerfile stack/` locally if a builder is available, else note it is first built on the host in Task 8.

- [ ] **Step 5: Commit** `voice: the service that types what the remote hears`.

### Task 8: On the host

**Files:**
- Create (not committed): `~/.tmp/couchdogs/voice/roll.sh` and variants, from `~/.tmp/couchdogs/hdr2/hd2.sh` (MODE=status|build|switch, DRY=1 by default); host scratch only in `$HOME/.cache/couchdogs/work/voice/`, removed after.
- Modify (gitignored): `local/history.md`, `local/tv-checks.md`

- [ ] **Step 1: Build** `couchdogs-padd:local` (now with voice; and runner, padd, shell, screen images that changed) on the host with the buildx builder `couchdogs-builder` from a commit archive (stage parts under the 1 MiB stdin limit).
- [ ] **Step 2: Measure `base` vs `small`** on the host: run each in a throwaway container with a memory limit, transcribe the spike's style of phrase in English and Portuguese recorded by the owner at the TV (owner presses mic; the service in a debug mode keeps the take in RAM only, prints words to the operator's terminal, nothing on disk). Record peak RSS, seconds per phrase and whether the words were right. Pick the model; if `small`, change padd's Dockerfile and voice's memory limit, commit.
- [ ] **Step 3: Roll out**: stop TV apps first (runner `/stop`), recreate `runner`, `padd`, `shell` (screen-tv only if Task 5's overlay changed its image), start `voice`. Check `docker stats` for `voice` under its limit, logs clean, grep the runner log for `home not on screen`.
- [ ] **Step 4: Owner check on the TV**: YouTube search box, mic, "cats" → typed; Portuguese phrase; a press with no speech → "Didn't catch that". Whatever cannot be checked now goes to `local/tv-checks.md`.
- [ ] **Step 5: Log** the rollout in `local/history.md` (images, ids, rollback = rebuild the previous commit), run the host-detail grep, push to origin main.
