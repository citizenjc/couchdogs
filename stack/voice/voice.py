#!/usr/bin/env python3
"""The voice service (ADR 0042): a remote's mic button, typed into the TV.

The remote streams IMA ADPCM over BlueZ. This service answers the ATVV
session (`atvv.Voice`), decodes the take, transcribes it on the CPU with the
baked-in Whisper model, and types the words through the runner's existing
`POST /type`; the TV's pill says what is happening. It runs from the padd image
as its own container, so a model crash or its RAM never takes padd's keys down.

Threads: one loads the model, one reads BlueZ and feeds the session, one ticks
the session every 50 ms, and one transcribes a take. `Voice` is not thread
safe, so every call goes through `LockedVoice`. The worker's `finished()` is
what frees the one-session lock, so `handle_heard` always calls it in a
`finally`: no model, HTTP or typing failure may leave a later press busy.

Audio and words are never logged: a take logs only its length and outcome.
"""

import json
import os
import queue
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import stt
from atvv import Voice
from bluez import Bluez

RUNNER_URL = (os.environ.get("RUNNER_URL") or "http://runner:8980").rstrip("/")
PADD_URL = (os.environ.get("PADD_URL") or "http://padd:8990").rstrip("/")
VOICE_PORT = int(os.environ.get("VOICE_PORT") or "8995")
SAMPLE_RATE = 16000.0
TICK_S = 0.05
HTTP_TIMEOUT = 2.0

PILLS = {
    "listening": {"op": "listen", "label": "Listening…", "seconds": 12},
    "writing": {"op": "listen", "label": "Writing…", "seconds": 12},
    "nothing": {"op": "toast", "text": "Didn't catch that", "seconds": 3},
    "unavailable": {"op": "toast", "text": "Voice isn't available", "seconds": 4},
    "busy": {"op": "toast", "text": "Someone else is talking", "seconds": 3},
}
NOTHING_TO_TYPE = {"op": "toast", "text": "Nothing to type into here", "seconds": 3}
WORDS_SECONDS = 3


def log(message: str) -> None:
    print(f"voice: {message}", flush=True)


def _json(payload: bytes) -> dict:
    try:
        body = json.loads(payload or b"{}")
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def http(method: str, url: str, body: dict | None = None) -> tuple[int, dict]:
    """One runner or padd call. An HTTP error is a (status, body) answer; a
    dead service raises OSError, which the caller handles."""
    data = None if body is None else json.dumps(body).encode()
    headers = {"Content-Type": "application/json"} if data is not None else {}
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as response:
            return response.status, _json(response.read())
    except urllib.error.HTTPError as e:
        return e.code, _json(e.read())


class PillQueue:
    """The TV's pill on its own thread, in order.

    A slow or restarting runner must never hold up MIC_OPEN on the bus thread
    or a MIC_CLOSE on the tick thread. Every POST /notify is queued; other
    calls go straight through. A full queue drops its oldest notice, which is
    the one already superseded.
    """

    def __init__(self, http, notify_url: str, size: int = 16):
        self._http = http
        self._notify_url = notify_url
        self._queue: queue.Queue = queue.Queue(maxsize=size)

    def start(self) -> None:
        threading.Thread(target=self._work, name="pill", daemon=True).start()

    def __call__(self, method: str, url: str, body: dict | None = None):
        if method == "POST" and url == self._notify_url:
            try:
                self._queue.put_nowait((url, body))
            except queue.Full:
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    pass
                # Another thread may have filled the one place meanwhile: a
                # notice may be lost, never the session that sends it.
                try:
                    self._queue.put_nowait((url, body))
                except queue.Full:
                    pass
            return 200, {"queued": True}
        return self._http(method, url, body)

    def _work(self) -> None:
        while True:
            url, body = self._queue.get()
            try:
                self._http("POST", url, body)
            except Exception:  # a notice is a courtesy; keep the thread alive
                pass


class LockedVoice:
    """`Voice` behind one lock: the bus, the tick and the worker share it."""

    def __init__(self, voice: Voice):
        self._voice = voice
        self._lock = threading.Lock()

    def control(self, *args):
        with self._lock:
            return self._voice.control(*args)

    def audio(self, *args):
        with self._lock:
            return self._voice.audio(*args)

    def press(self, *args):
        with self._lock:
            return self._voice.press(*args)

    def tick(self, *args):
        with self._lock:
            return self._voice.tick(*args)

    def gone(self, *args):
        with self._lock:
            return self._voice.gone(*args)

    def finished(self):
        with self._lock:
            return self._voice.finished()

    def take_ended(self):
        with self._lock:
            return self._voice.take_ended()

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._voice.busy


class Service:
    """What the session's actions mean: D-Bus writes, the TV's pill, typing.

    Pure apart from the callbacks, so tests drive it without a bus, a model or
    a server. `run_actions` handles the session's writes and pills; a take's
    samples arrive through `heard`, which `voice.py` hands to the one worker
    thread, and `handle_heard` transcribes, types and always finishes.
    """

    def __init__(self, voice, bus_write, http, transcriber_ready, log):
        self._voice = voice
        self._bus_write = bus_write
        self._http = http
        self._transcriber_ready = transcriber_ready
        self._log = log

    def run_actions(self, actions: list[tuple]) -> None:
        for action in actions:
            kind = action[0]
            if kind == "write":
                try:
                    self._bus_write(action[1], action[2])
                except Exception as e:  # a remote that went away must not stop us
                    self._log(f"remote write failed ({e.__class__.__name__})")
            elif kind == "pill":
                notice = PILLS.get(action[1])
                if notice is not None:
                    self._notify(notice)
            elif kind == "clear":
                self._notify({"op": "clear"})
        # Sessions that never reached a take (busy, opening timeout, mic open
        # error, remote gone, no speech) carry their outcome and seconds here.
        take_ended = getattr(self._voice, "take_ended", None)
        if take_ended is not None:
            ended = take_ended()
            if ended is not None:
                outcome, seconds = ended
                self._log(f"take {float(seconds):.1f}s: {outcome}")

    def handle_heard(self, samples) -> None:
        """Transcribe one take, type it, say what happened, free the lock."""
        seconds = len(samples) / SAMPLE_RATE
        outcome, detail = "error", ""
        try:
            transcriber = self._transcriber_ready()
            if transcriber is None:
                outcome = "error"
                self._notify(PILLS["unavailable"])
                return
            words = transcriber.words(samples, self._languages())
            text = stt.clean(words) if isinstance(words, str) else ""
            if not text:
                outcome = "nothing"
                self._notify(PILLS["nothing"])
                return
            try:
                status, _body = self._http("POST", RUNNER_URL + "/type",
                                           {"screen": self._screen(), "text": text})
            except OSError as e:
                detail = f" ({e.__class__.__name__})"
                self._notify(PILLS["unavailable"])
                return
            if status in (404, 409):
                outcome = "refused"
                self._notify(NOTHING_TO_TYPE)
                return
            if status == 400:
                detail = " (HTTP 400)"
                self._notify(PILLS["nothing"])
                return
            if status != 200:
                detail = f" (HTTP {status})"
                self._notify(PILLS["unavailable"])
                return
            self._notify({"op": "toast", "text": text, "seconds": WORDS_SECONDS})
            outcome = "typed"
        except Exception as e:  # a model or HTTP surprise must still free the lock
            detail = f" ({e.__class__.__name__})"
        finally:
            try:
                self._voice.finished()
            except Exception as e:  # never leave the take without its log
                if outcome != "error":
                    outcome, detail = "error", ""
                detail = f" ({e.__class__.__name__})"
            # Only the take's length and outcome: never audio or words.
            self._log(f"take {seconds:.1f}s: {outcome}{detail}")

    def _languages(self) -> list[str]:
        try:
            status, body = self._http("GET", RUNNER_URL + "/voice", None)
        except OSError:
            return []
        if (status == 200 and isinstance(body, dict)
                and isinstance(body.get("languages"), list)):
            return [code for code in body["languages"] if isinstance(code, str)]
        return []

    def _screen(self) -> str:
        try:
            status, body = self._http("GET", PADD_URL + "/voice", None)
        except OSError:
            return "tv"
        if (status == 200 and isinstance(body, dict)
                and isinstance(body.get("screen"), str) and body["screen"]):
            return body["screen"]
        return "tv"

    def _notify(self, notice: dict) -> None:
        """The TV's pill is a courtesy: a dead runner never ends a take."""
        try:
            self._http("POST", RUNNER_URL + "/notify", dict(notice))
        except OSError:
            pass


def make_health(ready, press=lambda address: 404, port: int = VOICE_PORT):
    """`GET /health` says whether the model is loaded; `POST /press` is a
    remote's mic key from padd: 200 when a remote with that address took it
    (the session shows its own pill), 404 when no ATVV remote matches."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/health":
                self._reply(200, {"ready": bool(ready())})
            else:
                self._reply(404, {"error": "not found"})

        def do_POST(self):
            if self.path != "/press":
                self._reply(404, {"error": "not found"})
                return
            length = int(self.headers.get("Content-Length") or 0)
            body = _json(self.rfile.read(min(length, 4096)))
            address = body.get("address")
            status = press(address if isinstance(address, str) else "")
            self._reply(status, {"taken": status == 200})

        def _reply(self, status: int, body: dict):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, fmt, *args):
            log(f"api: {self.command} {self.path.split('?')[0]}")

    return ThreadingHTTPServer(("0.0.0.0", port), Handler)


def main() -> None:
    loaded = threading.Lock()
    transcriber = [None]

    def ready() -> bool:
        with loaded:
            return transcriber[0] is not None

    def ready_transcriber():
        with loaded:
            return transcriber[0]

    def load_model() -> None:
        try:
            model = stt.load()
        except Exception as e:  # the pill says unavailable until the next start
            log(f"model failed to load ({e.__class__.__name__}): {e}")
            return
        with loaded:
            transcriber[0] = model
        log("model loaded")

    threads = [threading.Thread(target=load_model, name="model", daemon=True)]
    session = LockedVoice(Voice(ready))
    pills = PillQueue(http, RUNNER_URL + "/notify")
    pills.start()
    service = Service(session, lambda remote, data: bluez.write(remote, data),
                      pills, ready_transcriber, log)

    def dispatch(actions: list[tuple]) -> None:
        try:
            service.run_actions(actions)
        finally:
            # Queued last, so the writing pill is already on its way before the
            # words can replace it.
            for action in actions:
                if action[0] == "heard":
                    heard.put(action[2])

    heard: queue.Queue = queue.Queue()

    def bus_control(remote: str, data: bytes) -> None:
        try:
            dispatch(session.control(remote, data, time.monotonic()))
        except Exception as e:
            log(f"control failed ({e.__class__.__name__})")

    def bus_audio(remote: str, data: bytes) -> None:
        try:
            dispatch(session.audio(remote, data, time.monotonic()))
        except Exception as e:
            log(f"audio failed ({e.__class__.__name__})")

    def bus_gone(remote: str) -> None:
        try:
            dispatch(session.gone(remote))
        except Exception as e:
            log(f"gone failed ({e.__class__.__name__})")

    def remote_ready(remote: str) -> None:
        # Its own thread: a slow runner must not hold up the Bluetooth loop.
        def report() -> None:
            try:
                http("POST", RUNNER_URL + "/voice", {})
            except OSError:
                pass  # the next connection tells it again
        threading.Thread(target=report, name="ready", daemon=True).start()

    bluez = Bluez(bus_control, bus_audio, bus_gone, log, remote_ready)

    def press(address: str) -> int:
        # The BPR3S never sends START_SEARCH: its mic key is a HID key, which
        # padd reads and forwards here. Opening the mic on it starts the take.
        remote = bluez.remote_for(address)
        if remote is None:
            return 404
        try:
            dispatch(session.press(remote, time.monotonic()))
        except Exception as e:
            log(f"press failed ({e.__class__.__name__})")
            return 500
        return 200

    def ticker() -> None:
        while True:
            time.sleep(TICK_S)
            try:
                dispatch(session.tick(time.monotonic()))
            except Exception as e:
                log(f"tick failed ({e.__class__.__name__})")

    def worker() -> None:
        while True:
            samples = heard.get()
            try:
                service.handle_heard(samples)
            except Exception as e:  # handle_heard logs and finishes; this is last resort
                log(f"take failed ({e.__class__.__name__})")

    threads += [
        threading.Thread(target=bluez.forever, args=(threading.Event(),), name="bluez", daemon=True),
        threading.Thread(target=ticker, name="tick", daemon=True),
        threading.Thread(target=worker, name="worker", daemon=True),
    ]
    for thread in threads:
        thread.start()
    log(f"listening: runner {RUNNER_URL}, padd {PADD_URL}, health on {VOICE_PORT}")
    make_health(ready, press).serve_forever()


if __name__ == "__main__":
    main()
