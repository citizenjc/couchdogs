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

    def transcribe(self, audio, language=None, beam_size=5,
                   condition_on_previous_text=False, without_timestamps=True):
        self.language = language
        self.audio = audio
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
