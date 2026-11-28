"""The household's runner settings, kept in a small JSON file.

Per screen (ADR 0027): which screens refuse joins. Every screen ("tv" or a
device id) takes joins unless its home turned "Others can join this screen"
off; the file keeps the screens that did, as `no_join`.

For the household (ADR 0029, the TV's Settings page): `group_by_kind` (group
the home and the Store by Watch and Play, off by default) and `clock` ("24h"
or "12h", 24h by default, the header clock on every screen). For remote voice
typing, `voice_languages` is the household's list of Whisper codes, empty for
any language, and `voice_remote` is true once the voice service has had a
remote with a mic ready (Settings shows its row only from then on).
`button_labels` is "auto" (follow the pad in use), "xbox", "playstation" or
"nintendo" (ADR 0046).

Per screen too, for the one-time Controls hint (ADR 0033): `hinted`, the screens
that have already been shown how the gestures work when an app first opened
there. A screen that was hinted once never gets the pill again.

For the TV (ADR 0034): `picture_size`, the size Settings > Resolution picked
("3840x2160"), absent until one is picked (the TV then runs TV_RESOLUTION).

The file lives in the `DATA_DIR/runner` folder so a restart keeps the choices.
A missing, unreadable or junk file is never a reason to stop the runner: it
logs one line and every value falls back to its default. Keys we do not know
(`shared_control`, from before ADR 0027) are ignored and kept.
"""
import json
import os
import sys
import tempfile
import threading
from pathlib import Path

# The household values and their defaults, in one place so a bad file and a bad
# value fall back alike.
CLOCKS = ("24h", "12h")
DEFAULT_GROUP_BY_KIND = False
DEFAULT_CLOCK = "24h"
# The picture sizes the TV's row offers, smallest first: 1080p, 1440p and 4K.
# A TV gets the ones its output lists (the screen writes them to tv-modes).
PICTURE_SIZES = ("1920x1080", "2560x1440", "3840x2160")
# The face-button labels the shell shows on a controller (ADR 0046): Automatic
# follows the pad in use, the rest override a pad that reports the wrong maker.
BUTTON_LABELS = ("auto", "xbox", "playstation", "nintendo")
DEFAULT_BUTTON_LABELS = "auto"
# The Whisper codes the voice service takes, in the Settings card's order. Empty
# means any language; a list tells it which one to use (Task 7).
VOICE_LANGUAGES = ("en", "pt", "es", "fr", "de", "it", "nl", "pl", "uk", "ru",
                   "tr", "ar", "hi", "zh", "ja", "ko", "sv", "da", "no", "fi")
MAX_VOICE_LANGUAGES = 5


def valid_voice_languages(codes) -> list[str] | None:
    """The codes as a list, or None when they are not a valid household pick:
    codes from VOICE_LANGUAGES, no repeats, at most MAX_VOICE_LANGUAGES."""
    if not isinstance(codes, list) or len(codes) > MAX_VOICE_LANGUAGES:
        return None
    chosen = []
    for code in codes:
        if not isinstance(code, str) or code not in VOICE_LANGUAGES or code in chosen:
            return None
        chosen.append(code)
    return chosen


def _log(message: str):
    # Own copy of runner.log's format: this module imports nothing from the runner.
    print(f"runner: settings: {message}", file=sys.stderr, flush=True)


class Settings:
    def __init__(self, path):
        self.path = Path(path)
        # One writer at a time: the runner's API is threaded, and the TV setting
        # the clock while a device turns its joins off would otherwise lose one
        # of the two (read, change, write interleaved). Readers need no lock:
        # every write replaces the file atomically.
        self._writes = threading.Lock()
        # The last bad content logged: the file is read on every home poll, so
        # one bad file must cost one log line, not one per second.
        self._logged = None
        # The same for a bad value: name -> the last bad content logged.
        self._bad_values = {}

    def _bad_value(self, name: str, raw, message: str) -> None:
        if self._bad_values.get(name) == raw:
            return
        self._bad_values[name] = raw
        _log(message)

    def _bad(self, key, message: str) -> dict:
        if key != self._logged:
            self._logged = key
            _log(f"{message}; every screen takes joins")
        return {}

    def _read(self) -> dict:
        """The file's object, or {} when it is missing or bad. Read every time:
        a hand edit is picked up, and the file is a few bytes."""
        try:
            data = self.path.read_bytes()
        except FileNotFoundError:
            return {}
        except OSError as e:
            return self._bad(("os", str(e)), f"cannot read {self.path}: {e}")
        try:
            # Decoding is inside the junk handling: UnicodeDecodeError is a
            # ValueError, and one stray byte must not break a home.
            value = json.loads(data.decode())
        except ValueError:
            return self._bad(("junk", data), f"{self.path} is not JSON")
        if not isinstance(value, dict):
            return self._bad(("junk", data), f"{self.path} is not a JSON object")
        self._logged = None  # a good file again: a later bad one is news
        return value

    def _no_join(self, data: dict) -> set[str]:
        raw = data.get("no_join")
        return {s for s in raw if isinstance(s, str)} if isinstance(raw, list) else set()

    def _value(self, name: str, valid, default, fallback: str):
        """One household value: the file's when it is valid, else the default
        with one log line per distinct bad content (the file is polled every
        second). `valid` is (value) -> normalized value or None."""
        raw = self._read().get(name, default)
        value = valid(raw)
        if value is not None:
            self._bad_values.pop(name, None)  # a good value again: a later bad one is news
            return value
        self._bad_value(name, raw, f"{name} is not one of {fallback}; using {default!r}")
        return default

    def group_by_kind(self) -> bool:
        """Whether the home and the Store group their apps (Watch, Play)."""
        return self._value("group_by_kind",
                           lambda v: v if isinstance(v, bool) else None,
                           DEFAULT_GROUP_BY_KIND, "true or false")

    def clock(self) -> str:
        """The header clock on every screen: "24h" or "12h"."""
        return self._value("clock", lambda v: v if v in CLOCKS else None,
                           DEFAULT_CLOCK, " or ".join(CLOCKS))

    def button_labels(self) -> str:
        """Which face-button labels the shell draws: "auto" (follow the pad in
        use), "xbox", "playstation" or "nintendo" (ADR 0046)."""
        return self._value("button_labels", lambda v: v if v in BUTTON_LABELS else None,
                           DEFAULT_BUTTON_LABELS, " or ".join(BUTTON_LABELS))

    def set_button_labels(self, labels) -> None:
        if labels not in BUTTON_LABELS:
            raise ValueError(f"button_labels must be one of {', '.join(BUTTON_LABELS)}")
        self._set("button_labels", labels)

    def voice_languages(self) -> list[str]:
        """The household's Whisper codes, in its order; empty for any language."""
        raw = self._read().get("voice_languages", [])
        codes = valid_voice_languages(raw)
        if codes is not None:
            self._bad_values.pop("voice_languages", None)
            return codes
        self._bad_value("voice_languages", raw, "voice_languages is not up to "
                        f"{MAX_VOICE_LANGUAGES} different codes from {', '.join(VOICE_LANGUAGES)}; "
                        "using any language")
        return []

    def set_voice_languages(self, codes) -> None:
        chosen = valid_voice_languages(codes)
        if chosen is None:
            raise ValueError("voice_languages must be up to "
                             f"{MAX_VOICE_LANGUAGES} different codes from "
                             f"{', '.join(VOICE_LANGUAGES)}")
        self._set("voice_languages", chosen)

    def voice_remote(self) -> bool:
        """Whether a remote with a mic has ever been ready: the voice row means
        nothing to a household without one. Anything but true reads as false."""
        return self._read().get("voice_remote") is True

    def set_voice_remote(self) -> None:
        """Remembers that a mic remote was ready. Written once: the voice
        service reports every connection, and the file need not change again."""
        if not self.voice_remote():
            self._set("voice_remote", True)

    def _set(self, name: str, value) -> None:
        with self._writes:
            data = self._read()
            data[name] = value
            self._write(data)

    def _write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Temp file in the same folder, then rename: a crash leaves the old file
        # or the new one, never half of one.
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".settings-")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(data, f)
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def set_group_by_kind(self, on) -> None:
        if not isinstance(on, bool):
            raise ValueError("group_by_kind must be true or false")
        self._set("group_by_kind", on)

    def set_clock(self, clock) -> None:
        if clock not in CLOCKS:
            raise ValueError(f"clock must be {CLOCKS[0]!r} or {CLOCKS[1]!r}")
        self._set("clock", clock)

    def picture_size(self) -> str | None:
        """The TV's picked picture size, or None when none was picked."""
        raw = self._read().get("picture_size")
        if raw is None or raw in PICTURE_SIZES:
            return raw
        self._bad_value("picture_size", raw, f"picture_size is not one of {', '.join(PICTURE_SIZES)}; "
                        "the TV keeps TV_RESOLUTION")
        return None

    def set_picture_size(self, size) -> None:
        if size not in PICTURE_SIZES:
            raise ValueError(f"picture_size must be one of {', '.join(PICTURE_SIZES)}")
        self._set("picture_size", size)

    def hinted(self, screen: str) -> bool:
        """Whether `screen` has had its one-time Controls hint (ADR 0033)."""
        raw = self._read().get("hinted")
        return isinstance(raw, list) and screen in raw

    def set_hinted(self, screen: str) -> None:
        """Remembers that `screen` had its hint, so no app launch repeats it."""
        with self._writes:
            data = self._read()
            shown = {s for s in data.get("hinted") or [] if isinstance(s, str)}
            shown.add(screen)
            data["hinted"] = sorted(shown)
            self._write(data)

    def joinable(self, screen: str) -> bool:
        """Whether others may join `screen` ("tv" or a device id)."""
        return screen not in self._no_join(self._read())

    def set_joinable(self, screen: str, on) -> None:
        if not isinstance(on, bool):
            raise ValueError("joinable must be true or false")
        with self._writes:
            data = self._read()
            no_join = self._no_join(data)
            if on:
                no_join.discard(screen)
            else:
                no_join.add(screen)
            data["no_join"] = sorted(no_join)
            self._write(data)
