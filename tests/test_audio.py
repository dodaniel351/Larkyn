import sys
import types

import numpy as np
import pytest

from larkyn.audio import capture
from larkyn.audio.capture import MicrophoneError, SoundDeviceCapture, microphones

DEVICES = [("Microsoft Sound Mapper", "MME", 2), ("Headset (Long name cut o", "MME", 1),
           ("Primary Sound Capture Driver", "Windows DirectSound", 2),
           ("Headset (Long name cut off by MME)", "Windows DirectSound", 1),
           ("Webcam", "Windows DirectSound", 1), ("Speakers", "Windows DirectSound", 0)]


class FakePortAudio(types.ModuleType):
    def __init__(self):
        super().__init__("sounddevice")
        self.errors, self.restarts, self.streams = [], 0, []
        self.apis = sorted({api for _n, api, _c in DEVICES})

    def query_devices(self):
        return [{"name": n, "hostapi": self.apis.index(a), "max_input_channels": c}
                for n, a, c in DEVICES]

    def query_hostapis(self, index):
        return {"name": self.apis[index]}

    def _terminate(self):
        self.restarts += 1

    def _initialize(self):
        pass

    def InputStream(self, callback, device, **_options):  # noqa: N802
        if self.errors:
            raise self.errors.pop(0)
        stream = types.SimpleNamespace(device=device, callback=callback, start=lambda: None,
                                       stop=lambda: None, close=lambda: None)
        self.streams.append(stream)
        return stream


@pytest.fixture
def audio(monkeypatch):
    fake = FakePortAudio()
    fake.inputs = (("Headset", "Webcam"), 0)
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    monkeypatch.setattr(capture, "_windows_inputs", lambda: fake.inputs)
    monkeypatch.setattr(SoundDeviceCapture, "_seen", None)
    monkeypatch.setattr(SoundDeviceCapture, "_recording", False)
    return fake


def _speak(stream, volume=0.1, blocks=3):
    for _ in range(blocks):
        stream.callback(np.full((160, 1), volume, dtype=np.float32), 160, None, None)


def test_records_until_stopped_and_shows_the_level(audio):
    mic = SoundDeviceCapture()
    mic.start()
    assert audio.streams[0].device is None and mic.level == 0
    _speak(audio.streams[0], 0.1)
    assert 0.7 < mic.level < 1
    _speak(audio.streams[0], 0.0001)
    assert mic.level == 0
    sound = mic.stop()
    assert sound.shape == (960,) and sound.dtype == np.float32


def test_chosen_microphone_and_what_happens_without_it(audio):
    assert microphones() == ["Headset (Long name cut off by MME)", "Webcam"]
    SoundDeviceCapture(microphone="Webcam").start()
    SoundDeviceCapture(microphone="Unplugged").start()
    assert [s.device for s in audio.streams] == [4, None]


def test_a_new_default_microphone_is_noticed(audio):
    mic = SoundDeviceCapture()
    mic.start()
    mic.stop()
    assert audio.restarts == 0
    audio.inputs = (("Headset", "Webcam"), 1)
    mic.start()
    assert audio.restarts == 1


def test_looking_at_the_list_never_disturbs_a_recording(audio):
    mic = SoundDeviceCapture()
    mic.start()
    audio.inputs = (("Webcam",), 0)
    microphones()
    assert audio.restarts == 0
    mic.stop()
    microphones()
    assert audio.restarts == 1


def test_one_failure_is_retried(audio):
    audio.errors = [OSError("busy")]
    SoundDeviceCapture().start()
    assert len(audio.streams) == 1 and audio.restarts == 1


def test_failure_is_explained(audio):
    audio.errors = [OSError("busy"), OSError("busy")]
    with pytest.raises(MicrophoneError, match="didn't open"):
        SoundDeviceCapture().start()
    audio.inputs, audio.errors = ((), 0), [OSError("none"), OSError("none")]
    with pytest.raises(MicrophoneError, match="No microphone found"):
        SoundDeviceCapture().start()


def test_unplugging_mid_sentence_keeps_what_was_said(audio):
    mic = SoundDeviceCapture()
    mic.start()
    _speak(audio.streams[0])

    def gone():
        raise OSError("device removed")

    audio.streams[0].stop = gone
    assert len(mic.stop()) == 480
