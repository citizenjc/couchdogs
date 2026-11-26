from array import array
from types import SimpleNamespace

import numpy

from stt import Transcriber, clean, pick_language


class FakeModel:
    """The two WhisperModel methods the transcriber uses, recording calls."""

    def __init__(self, scores=(), text=""):
        self.scores = list(scores)
        self.text = text
        self.language = None
        self.audio = None
        self.detect_called = False

    def detect_language(self, audio):
        self.detect_called = True
        top = self.scores[0][0] if self.scores else "en"
        return top, 1.0, list(self.scores)

    def transcribe(self, audio, language=None, **options):
        self.language = language
        self.audio = audio
        self.options = options
        return [SimpleNamespace(text=self.text)], SimpleNamespace()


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


def test_words_ask_whisper_to_skip_silence():
    # A silent take came back as "thank you" on the TV.
    fake = FakeModel(text="")
    Transcriber(fake).words(array("h", [0] * 1600), [])
    assert fake.options.get("vad_filter") is True


def test_high_pass_drops_rumble_and_keeps_speech_band():
    from stt import high_pass
    t = numpy.arange(16000) / 16000.0
    rumble = numpy.sin(2 * numpy.pi * 20 * t).astype(numpy.float32)
    voice = numpy.sin(2 * numpy.pi * 440 * t).astype(numpy.float32)
    out = high_pass(rumble + voice + 0.3)
    assert abs(out.mean()) < 1e-4
    assert numpy.allclose(out, voice, atol=0.01)
    assert high_pass(numpy.zeros(1, dtype=numpy.float32)).tolist() == [0.0]
