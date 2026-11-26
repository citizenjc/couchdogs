"""The voice service with fakes: no D-Bus, no model, no HTTP server."""
import queue
import threading
import time
from array import array
from pathlib import Path
from urllib.parse import urlparse

import stt
import voice
from atvv import Voice

SECOND = array("h", [0] * 16000)
LOUD = bytes([0x77] * 64 + [0xF7] * 64)
QUIET = bytes(128)


class FakeVoice:
    def __init__(self):
        self.finished_calls = 0

    def finished(self):
        self.finished_calls += 1
        return []


class EndedVoice(FakeVoice):
    def __init__(self, ended):
        super().__init__()
        self.ended = ended

    def take_ended(self):
        ended, self.ended = self.ended, None
        return ended


class FakeTranscriber:
    def __init__(self, words="", error=None):
        self.text = words
        self.error = error
        self.calls = []

    def words(self, samples, languages):
        self.calls.append((list(samples), list(languages)))
        if self.error is not None:
            raise self.error
        return self.text


class FakeHttp:
    """Answers by (method, host, path); an Exception value is raised."""

    def __init__(self, answers=None):
        self.answers = answers or {}
        self.calls = []

    def __call__(self, method, url, body=None):
        self.calls.append((method, url, body))
        parsed = urlparse(url)
        answer = self.answers.get((method, parsed.hostname, parsed.path))
        if answer is None:
            raise AssertionError(f"unexpected call {method} {url}")
        if isinstance(answer, Exception):
            raise answer
        return answer

    def notices(self):
        return [body for method, url, body in self.calls
                if method == "POST" and urlparse(url).path == "/notify"]

    def posts(self, path):
        return [body for method, url, body in self.calls
                if method == "POST" and urlparse(url).path == path]


def make(words="", answers=None, transcriber=None, logs=None, voice_stub=None):
    writes = []
    http = FakeHttp(answers or {})
    transcriber = transcriber or FakeTranscriber(words)
    voice_stub = voice_stub or FakeVoice()
    logs = logs if logs is not None else []
    service = voice.Service(voice_stub, lambda remote, data: writes.append((remote, data)),
                            http, lambda: transcriber, logs.append)
    return service, http, transcriber, voice_stub, logs, writes


def answers(screen="d0123456789ab", languages=("en", "pt"), type_status=200):
    return {
        ("GET", "padd", "/voice"): (200, {"screen": screen}),
        ("GET", "runner", "/voice"): (200, {"languages": list(languages)}),
        ("POST", "runner", "/type"): (type_status, {"sent": 1}),
        ("POST", "runner", "/notify"): (200, {"shown": True}),
    }


def test_heard_types_into_the_input_screen():
    service, http, transcriber, voice_stub, _logs, _writes = make(
        words="Search for cats.", answers=answers())
    service.handle_heard(SECOND)

    assert http.posts("/type") == [{"screen": "d0123456789ab", "text": "Search for cats"}]
    assert transcriber.calls and transcriber.calls[0][1] == ["en", "pt"]
    assert {"op": "toast", "text": "Search for cats", "seconds": 3} in http.notices()
    assert voice_stub.finished_calls == 1


def test_type_refused_shows_nothing_to_type():
    for status in (404, 409):
        service, http, _transcriber, voice_stub, _logs, _writes = make(
            words="Search for cats.", answers=answers(type_status=status))
        service.handle_heard(SECOND)

        assert {"op": "toast", "text": "Nothing to type into here", "seconds": 3} in http.notices()
        assert voice_stub.finished_calls == 1


def test_type_400_closes_with_didnt_catch_that():
    service, http, _transcriber, voice_stub, _logs, _writes = make(
        words="Search for cats.", answers=answers(type_status=400))
    service.handle_heard(SECOND)

    assert {"op": "toast", "text": "Didn't catch that", "seconds": 3} in http.notices()
    assert voice_stub.finished_calls == 1


def test_type_500_closes_with_voice_unavailable():
    service, http, _transcriber, voice_stub, _logs, _writes = make(
        words="Search for cats.", answers=answers(type_status=500))
    service.handle_heard(SECOND)

    assert {"op": "toast", "text": "Voice isn't available", "seconds": 4} in http.notices()
    assert voice_stub.finished_calls == 1


def test_every_session_end_logs_one_take_line():
    for outcome in ("nothing", "busy", "opening timeout", "mic open error",
                    "remote gone", "error"):
        service, _http, _transcriber, _voice_stub, logs, _writes = make(
            answers=answers(), voice_stub=EndedVoice((outcome, 2.5)))
        service.run_actions([])

        assert logs == [f"take 2.5s: {outcome}"]


def test_empty_words_are_nothing():
    service, http, _transcriber, voice_stub, _logs, _writes = make(
        words=" . ", answers=answers())
    service.handle_heard(SECOND)

    assert http.posts("/type") == []
    assert {"op": "toast", "text": "Didn't catch that", "seconds": 3} in http.notices()
    assert voice_stub.finished_calls == 1


def test_runner_down_does_not_kill_the_loop():
    answers_now = answers()
    answers_now[("POST", "runner", "/type")] = OSError("connection refused")
    session = Voice(lambda: True)
    session.control("r1", b"\x08", 0)
    session.control("r1", b"\x04\xff\x02\x01", 0)
    t = 0.0
    for _ in range(30):
        t += 0.01
        assert session.audio("r1", LOUD, t) == []
    actions = []
    for _ in range(600):
        t += 0.01
        actions = session.audio("r1", QUIET, t)
        if actions:
            break
    heard = next(action[2] for action in actions if action[0] == "heard")
    assert session.busy

    service, _http, _transcriber, _voice_stub, logs, _writes = make(
        words="Search for cats.", answers=answers_now, voice_stub=session)
    service.handle_heard(heard)

    assert not session.busy
    assert session.control("r2", b"\x08", 5) == [("write", "r2", b"\x0c\x00"),
                                                 ("pill", "listening")]
    assert any("take" in line and "error" in line for line in logs)
    assert {"op": "toast", "text": "Voice isn't available", "seconds": 4} in _http.notices()


def test_padd_down_types_on_the_tv():
    answers_now = answers()
    answers_now[("GET", "padd", "/voice")] = OSError("padd is down")
    service, http, _transcriber, voice_stub, _logs, _writes = make(
        words="Search for cats.", answers=answers_now)
    service.handle_heard(SECOND)

    assert http.posts("/type") == [{"screen": "tv", "text": "Search for cats"}]
    assert voice_stub.finished_calls == 1


def test_logs_hold_no_words():
    service, _http, _transcriber, _voice_stub, logs, _writes = make(
        words="Search for cats.", answers=answers())
    service.handle_heard(SECOND)

    assert logs
    for line in logs:
        assert "take" in line and "1.0s" in line and "typed" in line
        assert "Search" not in line and "cats" not in line


def test_a_transcriber_error_still_frees_the_lock():
    service, http, _transcriber, voice_stub, logs, _writes = make(
        transcriber=FakeTranscriber(error=RuntimeError("model broke")), answers=answers())
    service.handle_heard(SECOND)

    assert http.posts("/type") == []
    assert voice_stub.finished_calls == 1
    assert any("take" in line and "error" in line for line in logs)


def test_run_actions_writes_and_maps_the_pills():
    service, http, _transcriber, _voice_stub, _logs, writes = make(answers=answers())
    service.run_actions([("write", "r1", b"\x0c\x00"), ("pill", "listening"),
                         ("pill", "writing"), ("pill", "nothing"), ("pill", "unavailable"),
                         ("pill", "busy"), ("clear",)])

    assert writes == [("r1", b"\x0c\x00")]
    assert http.notices() == [
        {"op": "listen", "label": "Listening…", "seconds": 12},
        {"op": "listen", "label": "Writing…", "seconds": 12},
        {"op": "toast", "text": "Didn't catch that", "seconds": 3},
        {"op": "toast", "text": "Voice isn't available", "seconds": 4},
        {"op": "toast", "text": "Someone else is talking", "seconds": 3},
        {"op": "clear"},
    ]


def test_heard_action_is_left_to_the_worker():
    service, http, _transcriber, _voice_stub, _logs, writes = make(answers=answers())
    service.run_actions([("heard", "r1", SECOND)])

    assert writes == [] and http.calls == []


def test_notify_failure_never_ends_the_take():
    answers_now = answers()
    answers_now[("POST", "runner", "/notify")] = OSError("runner is down")
    service, _http, _transcriber, voice_stub, _logs, _writes = make(
        words="Search for cats.", answers=answers_now)
    service.handle_heard(SECOND)

    assert voice_stub.finished_calls == 1


def test_pills_queue_in_order_and_other_calls_pass_through():
    got, gate = [], threading.Event()

    def http(method, url, body=None):
        if urlparse(url).path == "/notify":
            gate.wait(5)
            got.append(body)
            return 200, {"shown": True}
        return 201, {"sent": 1}

    pills = voice.PillQueue(http, voice.RUNNER_URL + "/notify")
    pills.start()
    assert pills("POST", voice.RUNNER_URL + "/type",
                 {"screen": "tv", "text": "x"}) == (201, {"sent": 1})
    assert pills("POST", voice.RUNNER_URL + "/notify",
                 {"op": "toast", "text": "one", "seconds": 3}) == (200, {"queued": True})
    assert pills("POST", voice.RUNNER_URL + "/notify",
                 {"op": "toast", "text": "two", "seconds": 3}) == (200, {"queued": True})
    gate.set()
    deadline = time.monotonic() + 5
    while len(got) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert [body["text"] for body in got] == ["one", "two"]


def test_a_pill_put_that_races_a_full_queue_never_raises():
    class AlwaysFull:
        def put_nowait(self, item):
            raise queue.Full

        def get_nowait(self):
            return None

    pills = voice.PillQueue(lambda *args: (200, {}), voice.RUNNER_URL + "/notify")
    pills._queue = AlwaysFull()

    assert pills("POST", voice.RUNNER_URL + "/notify",
                 {"op": "clear"}) == (200, {"queued": True})


def test_model_revision_matches_the_image():
    dockerfile = Path(__file__).resolve().parent.parent / "padd" / "Dockerfile"
    assert f"ARG HF_REVISION={stt.MODEL_REVISION}" in dockerfile.read_text()


def test_press_endpoint_answers_padd():
    import json
    import urllib.request

    seen = []

    def press(address):
        seen.append(address)
        return 200 if address == "AA" else 404

    server = voice.make_health(lambda: True, press, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"

        def post(body):
            request = urllib.request.Request(base + "/press", data=json.dumps(body).encode(),
                                             method="POST")
            try:
                with urllib.request.urlopen(request, timeout=2) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())

        assert post({"address": "AA"}) == (200, {"taken": True})
        assert post({"address": "BB"}) == (404, {"taken": False})
        assert post({"address": 5}) == (404, {"taken": False})
        assert seen == ["AA", "BB", ""]
        with urllib.request.urlopen(base + "/health", timeout=2) as r:
            assert json.loads(r.read()) == {"ready": True}
    finally:
        server.shutdown()
        server.server_close()
