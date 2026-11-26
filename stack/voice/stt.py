"""Turning one voice take into text for the search box.

The samples come from the remote's mic as 16 kHz signed 16-bit values. Whisper
wants 32-bit floats in [-1, 1] with the take's DC offset gone (the spike found
a constant offset from the remote enough to skew a take). The take is
transcribed in one of the household's languages: Whisper scores every language
it knows, and the highest-scoring allowed one is used. With no list, Whisper
detects the language itself.

Two things the first TV takes showed: most of the decoded energy is rumble
below 100 Hz, so it is filtered out before Whisper; and Whisper turns a
silent take into words ("thank you"), so its own voice activity filter
(Silero, shipped with faster-whisper) drops the parts with no speech.

This module never logs the audio or the words; callers decide what to record.
"""

import numpy

FEATURE_RATE = 32768.0
SAMPLE_RATE = 16000
HIGH_PASS_HZ = 100.0
HIGH_PASS_RAMP_HZ = 50.0  # bins fade in from 50 to 100 Hz, so no sharp edge rings
# The Hugging Face revision baked into the image (padd/Dockerfile downloads the
# same one): an offline, local-only load must name it, because the cache has no
# "main" ref for a commit-pinned download.
MODEL_REVISION = "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66"


def clean(text: str) -> str:
    """One line, trimmed, no final full stop; empty if only punctuation is left."""
    text = " ".join(text.split())
    if text.endswith("."):
        text = text[:-1].rstrip()
    if not any(char.isalnum() for char in text):
        return ""
    return text


def pick_language(scores: list[tuple[str, float]], allowed: list[str]) -> str | None:
    """The highest-scoring allowed language, or None to let Whisper detect.

    An allowed list with no scored entry keeps its first code, so a household
    language Whisper did not rank still gets used.
    """
    if not allowed:
        return None
    score_of = dict(scores)
    best = None
    best_score = None
    for code in allowed:
        score = score_of.get(code)
        if score is not None and (best is None or score > best_score):
            best = code
            best_score = score
    return best if best is not None else allowed[0]


def high_pass(audio, rate: int = SAMPLE_RATE, cutoff: float = HIGH_PASS_HZ):
    """The take without its rumble: FFT bins below `cutoff` go, the last
    HIGH_PASS_RAMP_HZ below it fade in. One take is a few seconds, so one FFT."""
    if len(audio) < 2:
        return audio - audio.mean() if len(audio) else audio
    spectrum = numpy.fft.rfft(audio)
    freqs = numpy.fft.rfftfreq(len(audio), 1.0 / rate)
    start = cutoff - HIGH_PASS_RAMP_HZ
    gain = numpy.clip((freqs - start) / HIGH_PASS_RAMP_HZ, 0.0, 1.0)
    return numpy.fft.irfft(spectrum * gain, n=len(audio)).astype(numpy.float32)


class Transcriber:
    """One loaded model; turns a take's int16 samples into cleaned text."""

    def __init__(self, model) -> None:
        self._model = model

    def words(self, samples, languages: list[str]) -> str:
        audio = numpy.array(samples, dtype=numpy.float32) / FEATURE_RATE
        audio = high_pass(audio)
        language = None
        if languages:
            _top, _probability, scores = self._model.detect_language(audio)
            language = pick_language(scores, languages)
        segments, _info = self._model.transcribe(
            audio,
            language=language,
            beam_size=5,
            condition_on_previous_text=False,
            without_timestamps=True,
            vad_filter=True,
        )
        return clean(" ".join(segment.text for segment in segments))


def load(name: str = "base", root: str = "/models", revision: str = MODEL_REVISION) -> Transcriber:
    """Load the baked-in model from disk on the CPU; never download at run time."""
    from faster_whisper import WhisperModel

    model = WhisperModel(
        name,
        device="cpu",
        compute_type="int8",
        download_root=root,
        revision=revision,
        local_files_only=True,
    )
    return Transcriber(model)
