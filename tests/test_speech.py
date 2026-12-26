import sys
import types

import numpy as np
import pytest

from larkyn.stt import faster_whisper_engine as stt

SOUND = np.full(16000, 0.1, dtype=np.float32)


@pytest.fixture
def whisper(monkeypatch):
    """A stand-in for faster-whisper whose GPU fails in a chosen way."""
    log = types.SimpleNamespace(loaded=[], calls=[], gpu="works")

    class WhisperModel:
        def __init__(self, _name, device, compute_type):
            if device == "cuda" and log.gpu == "won't load":
                raise RuntimeError("CUDA out of memory")
            self.device = device
            log.loaded.append((device, compute_type))

        def transcribe(self, _audio, **options):
            log.calls.append(options)

            def segments():  # like the real one, nothing runs until this is read
                if self.device == "cuda" and log.gpu == "won't run":
                    raise RuntimeError("Library cublas64_12.dll is not found")
                yield types.SimpleNamespace(text=f" on {self.device}")

            return segments(), types.SimpleNamespace(language="en", duration=1.0)

    module = types.ModuleType("faster_whisper")
    module.WhisperModel = WhisperModel
    monkeypatch.setitem(sys.modules, "faster_whisper", module)
    monkeypatch.setattr(stt, "_enable_cuda_dlls", lambda: None)
    return log


@pytest.mark.parametrize("gpu, text", [("works", "on cuda"), ("won't load", "on cpu"),
                                       ("won't run", "on cpu")])
def test_speech_works_whatever_the_gpu_does(whisper, gpu, text):
    whisper.gpu = gpu
    engine = stt.FasterWhisperEngine(device="cuda")
    assert not engine.ready
    assert engine.transcribe(SOUND, 16000).text == text
    assert engine.transcribe(SOUND, 16000).text == text
    assert engine.ready and engine.resolved_device[0] == text.split()[1]
    assert len(whisper.loaded) == (2 if gpu == "won't run" else 1)  # no reload each time


def test_names_are_given_as_a_sentence(whisper):
    engine = stt.FasterWhisperEngine(device="cpu")
    engine.transcribe(SOUND, 16000, ["LibreNMS", "Graylog"])
    assert whisper.calls[-1]["initial_prompt"] == "LibreNMS, Graylog."
    engine.transcribe(SOUND, 16000)
    assert whisper.calls[-1]["initial_prompt"] is None
    engine.transcribe(SOUND, 16000, [f"Name{i}" for i in range(500)])
    assert len(whisper.calls[-1]["initial_prompt"]) <= 600


def test_only_a_gpu_is_nudged(whisper):
    for device, calls in (("cpu", 0), ("cuda", 1)):
        engine = stt.FasterWhisperEngine(device=device)
        engine.nudge()  # not loaded yet: nothing to wake
        assert not whisper.calls
        engine.preload()
        assert len(whisper.calls) == calls


def test_a_failed_preload_is_not_fatal(whisper, monkeypatch):
    engine = stt.FasterWhisperEngine(device="cpu")
    monkeypatch.setattr(sys.modules["faster_whisper"], "WhisperModel",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("no internet")))
    engine.preload()
    assert not engine.ready
