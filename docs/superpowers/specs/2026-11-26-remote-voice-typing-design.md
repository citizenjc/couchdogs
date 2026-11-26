# Voice typing from a remote's mic button: design

Status: approved by the owner, 2026-11-26.

## Intent

Searching on the TV means spelling words with the D-pad or T9. The owner's BPR3S remote has a mic button. The goal is easier searches: open an app's search box as usual, press the mic, say the words, and they appear typed in the box, as if typed on a keyboard.

## What the spike proved (2026-11-26, throwaway scripts, not kept)

- The BPR3S is Bluetooth LE and speaks Google's Android TV voice protocol (ATVV v1.0, GATT service `ab5e0001-5a21-4f05-bc7d-af01f617b664`: TX `…0002` write, audio `…0003` notify, control `…0004` notify). Other remotes with a Google Assistant button use the same service, so this is not one-remote glue.
- Asked GET_CAPS (`0a 0100 0003 07` on TX), it answers on control `0b 0100 02 ff 0080 0000`: v1.0, ADPCM 16 kHz, 128-byte frames.
- The mic button sends consumer usage 0x00CF (Linux `KEY_VOICECOMMAND`) on the HID node padd already grabs, (the BPR3S sends no START_SEARCH on control after all, found on the first TV test; the host must open the mic on this key). It streams nothing until the host answers MIC_OPEN `0c 00` on TX within about 3 s (else MIC_OPEN_ERROR `0c 010f`).
- After MIC_OPEN: AUDIO_START `04 ff 02 01`, then 128-byte frames on audio (about 62/s), until MIC_CLOSE `0d` from us or the remote's own stop (`00 08`, about 15 s).
- Frames are IMA ADPCM, high nibble first, predictor and step index 0 at stream start, 16 kHz mono. Decoded and run through faster-whisper `base` (CPU, int8) it gave "Search for cats." exactly.
- The host's BlueZ exposes all of this on the system D-Bus; the runner already holds a connection there (ADR 0038 part 2).

## Goals

- Mic button, talk, the words are typed into the app in front, on the screen the remote drives (the TV's screen, or the device screen the TV shows: the same rule padd uses for a remote's keys).
- The status pill says what is happening: listening, then the words typed, or that nothing was heard.
- Speech-to-text runs on the host, offline. No audio leaves the house.
- Works for any remote that offers the ATVV service, not only the BPR3S.

## Non-goals (for now)

- A Couchdogs-wide search that sends the query to the right app (owner: "irrelevant for now").
- Voice as a microphone for apps (chat, calls), voice commands ("open YouTube"), wake words.
- Remotes with other voice protocols (a USB audio dongle, vendor services like the BPR3S's `ae00`/`ae40`).

## Anti-goals

- Audio sent to a cloud service, or kept on disk after it is turned into text.
- A model so large it squeezes the host's other services: a memory limit, like every Couchdogs container.
- The mic button doing nothing silently: if voice is down, the pill says so.

## Approaches considered

1. **Typed into whatever is on screen (chosen by the owner).** Works in every app with a text box; no per-app glue. The user still opens the search box first.
2. **One-press Couchdogs search** sending the query into chosen apps. Faster to use, but per-app wiring; the owner set it aside. It can sit on top of 1 later.

## The how, as decided

- **Speech-to-text:** Whisper through faster-whisper on the host's CPU (owner: "whisper feels fine"). Languages: a household setting (a list of Whisper language codes; empty means detect any of Whisper's ~99). With a list, each phrase is transcribed in whichever listed language Whisper's detection scores higher (short phrases otherwise drift into a wrong language). The owner's household sets English and Portuguese. Multilingual model `base`, good for widely spoken languages and weaker for rare ones. If `base` mishears Portuguese on the host, `small` is the step up (more RAM and CPU per phrase): the builder measures both on the host before choosing. A new part, so a new ADR (credits: faster-whisper MIT, Whisper weights MIT, the ATVV protocol as Google's).
- **Listening feedback:** the existing status pill (owner: "notification pill as per usual"), a new notice kind next to `pick` and `level`.
- **Typing:** the runner's existing `POST /type {screen, text}` (ADR 0038), the path the LAN page's Type box already uses. Nothing new in the screens.

## My calls (owner can override)

- **A new `voice` service** in compose (own image on the Couchdogs base image, memory limit about 1 GB, system D-Bus socket, talks to the runner over HTTP): it holds the ATVV session for every connected remote that offers the service, decodes, transcribes, and calls `/type` and `/notify`. Not inside padd or the runner, so a model crash or its RAM never takes the remote's keys or the household API with it.
- **Press, not hold.** One press opens the mic (that is what the remote does by itself). Listening ends on about 1.2 s of silence after speech, a second press, or 10 s, whichever comes first; then MIC_CLOSE. 
- **No Enter after the words,** so a misheard word can be fixed before searching; OK then searches as usual. The text is trimmed and its final full stop dropped (Whisper adds one).
- **padd drops `KEY_VOICECOMMAND`** from what it forwards, so the app never sees a stray key.
- **Pill:** "Listening…" while the mic is open, then the typed words for a moment, or "Didn't catch that" / "Voice isn't available" (model not loaded, service down).
- **Model loaded at start and kept** (a few hundred MB) so the first search is not slow; downloaded into the image at build, never at runtime.
- **Typing is blind,** like the LAN Type box: there is no way to know a text box has focus, so the user opens one first; the pill shows the words, so a press in the wrong place is visible. If `/type` answers that nothing takes input there (404/409), the pill says so and nothing is typed. Accents and other non-ASCII letters already type (the input daemon maps Unicode keysyms).
- **padd's `KEY_VOICECOMMAND` is the trigger** (amended after the first TV test): padd posts it with the remote's address to the voice service, which sends MIC_OPEN. A remote's own START_SEARCH also triggers; both from one press count once.
- **A second press while listening stops and transcribes** what was said so far (it does not discard it).
- **One voice session at a time:** a press on another remote while one is listening or transcribing gets a "busy" pill and no MIC_OPEN.
- **On wherever padd runs** (a host with the TV and Bluetooth); not in the no-TV compose, where there are no host remotes. No setting until someone needs one.
- **Logs never hold audio or the words,** only that a session happened, its length and the outcome (as `couchdogs-input` already never logs text).

## Left to the builder

The D-Bus client library (jeepney, as the runner uses, or dbus-python), how the service learns which screen the remote drives (ask the runner, or the rule padd uses), the silence detector, the exact pill wording and timing, tests (decoder against a recorded frame sequence, the ATVV state machine against a fake remote).
