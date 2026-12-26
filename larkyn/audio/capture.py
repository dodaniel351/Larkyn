"""Microphone capture via sounddevice (PortAudio).

Records mono float32 at 16 kHz — the rate Whisper expects — into an in-memory
buffer between ``start()`` and ``stop()``. No audio ever touches disk.
"""

from __future__ import annotations

import ctypes
import logging
import threading
from ctypes import wintypes

import numpy as np

from larkyn.core.interfaces import AudioCapture

log = logging.getLogger("larkyn.audio")

_API = "Windows DirectSound"  # shows full device names and converts to 16 kHz


class MicrophoneError(RuntimeError):
    """The microphone can't be used. The message is written for the user."""


class _WAVEINCAPS(ctypes.Structure):
    _fields_ = [("wMid", wintypes.WORD), ("wPid", wintypes.WORD), ("version", wintypes.DWORD),
                ("name", wintypes.WCHAR * 32), ("formats", wintypes.DWORD),
                ("channels", wintypes.WORD), ("reserved", wintypes.WORD)]


def _windows_inputs() -> tuple:
    """Windows' current microphones and which one is the default (under 1 ms)."""
    winmm = ctypes.WinDLL("winmm")
    names = []
    for i in range(winmm.waveInGetNumDevs()):
        caps = _WAVEINCAPS()
        winmm.waveInGetDevCapsW(ctypes.c_size_t(i), ctypes.byref(caps), ctypes.sizeof(caps))
        names.append(caps.name)
    default, flags = wintypes.DWORD(), wintypes.DWORD()
    winmm.waveInMessage(ctypes.c_void_p(-1), 0x2015,  # DRVM_MAPPER_PREFERRED_GET
                        ctypes.byref(default), ctypes.byref(flags))
    return tuple(names), default.value


class SoundDeviceCapture(AudioCapture):
    # PortAudio lists the devices once. This is what the list was made from.
    _seen: tuple | None = None
    _recording = False

    def __init__(self, sample_rate: int = 16000, microphone: str = "") -> None:
        self._sr = sample_rate
        self.microphone = microphone  # device name; "" = the Windows default
        self._frames: list[np.ndarray] = []
        self._stream = None
        self._level = 0.0
        self._lock = threading.Lock()

    @property
    def sample_rate(self) -> int:
        return self._sr

    @property
    def level(self) -> float:
        return self._level

    def _callback(self, indata, frames, time_info, status) -> None:  # noqa: ANN001
        # Called on PortAudio's thread; copy because the buffer is reused.
        with self._lock:
            self._frames.append(indata.copy())
        # Speech runs from about -50 dB (quiet) to -15 dB (loud).
        rms = float(np.sqrt(np.mean(np.square(indata)))) if len(indata) else 0.0
        self._level = min(1.0, max(0.0, (20 * np.log10(rms + 1e-9) + 50) / 35))

    def start(self) -> None:
        with self._lock:
            self._frames = []
        self._level = 0.0
        self._refresh()
        try:
            self._stream = self._open()
        except Exception as first:  # noqa: BLE001 — PortAudio raises several types
            log.warning("Microphone didn't open (%s); trying once more", type(first).__name__)
            try:
                self._refresh(force=True)
                self._stream = self._open()
            except Exception as exc:
                self._stream = None
                raise _explain(exc) from exc
        SoundDeviceCapture._recording = True

    def _open(self):
        import sounddevice as sd

        stream = sd.InputStream(
            samplerate=self._sr, channels=1, dtype="float32",
            device=self._device(), callback=self._callback,
        )
        try:
            stream.start()
        except Exception:
            stream.close()
            raise
        return stream

    def _device(self) -> int | None:
        if not self.microphone:
            return None
        for index, name in _inputs():
            if name == self.microphone:
                return index
        log.info("The chosen microphone isn't connected; using the Windows default")
        return None

    @classmethod
    def _refresh(cls, force: bool = False) -> None:
        """Notice a microphone that was plugged in, or made the default, since."""
        import sounddevice as sd

        if cls._recording:
            return  # making a new list would close the open microphone
        now = _windows_inputs()
        if force or (cls._seen is not None and now != cls._seen):
            sd._terminate()
            sd._initialize()
        cls._seen = now

    def stop(self) -> np.ndarray:
        stream, self._stream = self._stream, None
        if stream is not None:
            # An unplugged microphone fails here; what was said before still counts.
            for step in (stream.stop, stream.close):
                try:
                    step()
                except Exception as exc:  # noqa: BLE001
                    log.warning("Microphone didn't close cleanly (%s)", type(exc).__name__)
        SoundDeviceCapture._recording = False
        self._level = 0.0
        with self._lock:
            frames = self._frames
            self._frames = []
        if not frames:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(frames, axis=0).reshape(-1).astype(np.float32)


def _inputs() -> list[tuple[int, str]]:
    import sounddevice as sd

    out = []
    for index, device in enumerate(sd.query_devices()):
        if device["max_input_channels"] and sd.query_hostapis(device["hostapi"])["name"] == _API:
            out.append((index, device["name"]))
    return out[1:]  # the first is DirectSound's own stand-in for the default


def microphones() -> list[str]:
    """Names to choose from, for the microphone picker."""
    try:
        SoundDeviceCapture._refresh()
        return [name for _index, name in _inputs()]
    except Exception:  # noqa: BLE001 — an empty list still leaves "Windows default"
        log.exception("Could not list the microphones")
        return []


def _explain(exc: Exception) -> MicrophoneError:
    if not _windows_inputs()[0]:
        return MicrophoneError("No microphone found. Plug one in and try again.")
    return MicrophoneError(
        "The microphone didn't open. Check that it's connected, and that Windows "
        "Settings, Privacy, Microphone allows desktop apps."
    )
