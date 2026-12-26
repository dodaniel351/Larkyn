"""faster-whisper transcription engine (CTranslate2 backend).

Auto-detects CUDA (float16 on the GPU) and falls back to CPU (int8) so the app
runs on any machine. On Windows the NVIDIA cuBLAS/cuDNN DLLs shipped by the
``nvidia-*-cu12`` pip wheels are not on PATH by default, so we add their
directories to the DLL search path before importing faster-whisper.

A model can load on the GPU and still fail on the first transcription, because
CTranslate2 only looks for those DLLs then. That also moves the work to the CPU.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
from typing import Sequence

import numpy as np

from larkyn.core.interfaces import Transcriber, TranscriptResult

log = logging.getLogger("larkyn.stt")


def _enable_cuda_dlls() -> None:
    """Best-effort: make pip-installed CUDA DLLs discoverable on Windows.

    The ``nvidia-*-cu12`` wheels drop their DLLs under ``nvidia/<pkg>/bin``. We
    must do *both* of the following before CTranslate2 loads them:
      * prepend those dirs to PATH — CTranslate2 loads cuBLAS/cuDNN at runtime
        via a plain ``LoadLibrary``, which searches PATH (not add_dll_directory);
      * call ``os.add_dll_directory`` so dependent DLLs resolve too.
    """
    if sys.platform != "win32":
        return
    bin_dirs: list[str] = []
    if getattr(sys, "frozen", False):
        # PyInstaller bundle: CUDA DLLs are shipped in the bundle's "cuda" dir
        # (under _internal for onedir builds — that's what _MEIPASS points to).
        for base in (getattr(sys, "_MEIPASS", None), os.path.dirname(sys.executable)):
            if base:
                bundled = os.path.join(base, "cuda")
                if os.path.isdir(bundled):
                    bin_dirs.append(bundled)
    else:
        try:
            import nvidia  # type: ignore
        except Exception:
            nvidia = None
        if nvidia is not None:
            for root in getattr(nvidia, "__path__", []):
                for dirpath, _dirnames, _files in os.walk(root):
                    if os.path.basename(dirpath).lower() == "bin":
                        bin_dirs.append(dirpath)
    known = os.environ.get("PATH", "").split(os.pathsep)
    bin_dirs = [d for d in bin_dirs if d not in known]  # already added by an earlier engine
    if not bin_dirs:
        return
    os.environ["PATH"] = os.pathsep.join(bin_dirs) + os.pathsep + os.environ.get("PATH", "")
    if hasattr(os, "add_dll_directory"):
        for dirpath in bin_dirs:
            try:
                os.add_dll_directory(dirpath)
            except Exception:
                pass


def _resample(audio: np.ndarray, src_sr: int, dst_sr: int) -> np.ndarray:
    """Simple linear resample (capture is already 16 kHz; this is a safety net)."""
    if src_sr == dst_sr or audio.size == 0:
        return audio
    duration = audio.shape[0] / float(src_sr)
    dst_len = int(round(duration * dst_sr))
    if dst_len <= 0:
        return np.zeros(0, dtype=np.float32)
    src_idx = np.linspace(0.0, audio.shape[0] - 1, num=dst_len)
    return np.interp(src_idx, np.arange(audio.shape[0]), audio).astype(np.float32)


class FasterWhisperEngine(Transcriber):
    def __init__(
        self,
        model: str = "large-v3-turbo",
        device: str = "auto",
        compute_type: str = "auto",
        language: str | None = None,
        beam_size: int = 1,
        vad_filter: bool = True,
    ) -> None:
        self._model_name = model
        self._device = device
        self._compute_type = compute_type
        self._language = language
        self._beam_size = beam_size
        self._vad_filter = vad_filter
        self._model = None
        self._resolved: tuple[str, str] | None = None
        # Guards lazy loading: the startup preload thread and the first
        # dictation may race to load the model.
        self._load_lock = threading.Lock()

    def _resolve_device(self) -> tuple[str, str]:
        device = self._device
        if device == "auto":
            device = "cpu"
            try:
                import ctranslate2  # type: ignore

                if ctranslate2.get_cuda_device_count() > 0:
                    device = "cuda"
            except Exception:
                device = "cpu"
        compute = self._compute_type
        if compute == "auto":
            compute = "float16" if device == "cuda" else "int8"
        return device, compute

    def _ensure_model(self) -> None:
        if self._model is not None:
            return
        with self._load_lock:
            if self._model is not None:
                return
            _enable_cuda_dlls()
            from faster_whisper import WhisperModel

            device, compute = self._resolve_device()
            try:
                model = WhisperModel(self._model_name, device=device, compute_type=compute)
                self._resolved = (device, compute)
            except Exception:
                if device == "cpu":
                    raise
                # GPU init failed (missing CUDA libs, OOM, etc.) -> CPU fallback.
                log.exception("Whisper init on %s failed; falling back to CPU int8", device)
                model = WhisperModel(self._model_name, device="cpu", compute_type="int8")
                self._resolved = ("cpu", "int8")
            self._model = model
            log.info("Whisper model %s loaded on %s (%s)", self._model_name, *self._resolved)

    def _use_cpu(self) -> None:
        """Replace a GPU model that loaded but can't run."""
        from faster_whisper import WhisperModel

        with self._load_lock:
            if self._resolved and self._resolved[0] == "cpu":
                return
            self._model = WhisperModel(self._model_name, device="cpu", compute_type="int8")
            self._resolved = ("cpu", "int8")
            log.info("Whisper model %s now runs on the CPU", self._model_name)

    def preload(self) -> None:
        """Load the model ahead of the first dictation (run from a worker thread)."""
        try:
            self._ensure_model()
            self.nudge()  # also finds out now, not later, whether the GPU works
        except Exception:
            # Never let a warm-up failure break anything; the next dictation
            # will retry and surface a real error if one exists.
            log.exception("Whisper preload failed")

    def nudge(self) -> None:
        """Wake an idle GPU while the user is still talking: it slows down after a
        few quiet seconds, which costs the next transcription about 0.15 s."""
        if self._model is None or self._resolved[0] == "cpu":
            return
        noise = np.random.default_rng(0).normal(0, 1e-3, 16000).astype(np.float32)
        self._run(noise, language="en", beam_size=1, vad_filter=False,
                  without_timestamps=True, max_new_tokens=1)

    @property
    def ready(self) -> bool:
        return self._model is not None

    @property
    def device(self) -> str:
        return self._resolved[0] if self._resolved else ""

    @property
    def resolved_device(self) -> tuple[str, str] | None:
        return self._resolved

    def _run(self, audio: np.ndarray, **options) -> tuple[str, object]:
        """Transcribe, moving to the CPU if the GPU turns out not to work."""
        while True:
            model, device = self._model, self._resolved[0]
            try:
                segments, info = model.transcribe(audio, **options)
                return "".join(seg.text for seg in segments).strip(), info
            except RuntimeError:
                if device == "cpu":
                    raise
                log.exception("Whisper can't run on %s; switching to the CPU", device)
                self._use_cpu()

    def transcribe(self, audio: np.ndarray, sample_rate: int,
                   hints: Sequence[str] = ()) -> TranscriptResult:
        if audio is None or len(audio) == 0:
            return TranscriptResult(text="", duration_s=0.0)
        self._ensure_model()
        if sample_rate != 16000:
            audio = _resample(audio, sample_rate, 16000)
        text, info = self._run(
            audio,
            language=self._language,
            beam_size=self._beam_size,
            vad_filter=self._vad_filter,
            initial_prompt=_prompt(hints),
        )
        return TranscriptResult(
            text=text,
            language=getattr(info, "language", None),
            duration_s=float(getattr(info, "duration", 0.0) or 0.0),
        )


def _prompt(hints: Sequence[str]) -> str | None:
    """Names Whisper should expect, written as a sentence: it copies the style of
    this text, so a bare list would cost the dictation its final period."""
    names, length = [], 0
    for hint in hints:
        length += len(hint) + 2
        if length > 600:  # Whisper reads at most 223 tokens here
            break
        names.append(hint)
    return ", ".join(names) + "." if names else None
