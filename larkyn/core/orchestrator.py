"""The dictation pipeline orchestrator.

    Audio -> Whisper -> exact words -> AI cleanup -> Final Output

The AI is gemma4:e2b-it-qat on this PC, unless the user has chosen a cloud service, or
none at all, for the writing style.

Recording and processing are separate, so a new dictation can start while the
last one is still being worked on. Finished recordings go through one worker
thread, which keeps the text in the order it was spoken.

Once Whisper has turned speech into text, those words always reach the user. If
the AI is off, slow, or changes something it shouldn't, the exact words are used
instead, and every dictation is saved to history before anything is pasted.

Public methods are called on the Qt thread. What was said is never logged.
"""

from __future__ import annotations

import datetime
import logging
import queue
import threading
import time

import numpy as np
from PySide6.QtCore import QObject, Qt, Signal

from larkyn import win
from larkyn.audio.capture import MicrophoneError
from larkyn.config import AUTO_PROFILE, EXACT, THIS_PC, AppConfig
from larkyn.core.interfaces import (
    AudioCapture,
    Delivery,
    HistoryStore,
    LLMProvider,
    ModelParams,
    OutputMode,
    OutputSink,
    PipelineState,
    Session,
    Target,
    Transcriber,
)
from larkyn.llm.cloud import CloudService
from larkyn.llm.errors import LLMError, RewriteCancelled
from larkyn.prompt.check import problem_with
from larkyn.prompt.profiles import (
    AUTO_STYLES,
    BUILTIN_PROFILES,
    build_messages,
    build_prefix,
    get_profile,
    profile_for_app,
)
from larkyn.prompt.smart_commands import apply_smart_commands
from larkyn.prompt.vocabulary import enforce_vocabulary

log = logging.getLogger("larkyn.pipeline")

_MIN_HOLD_S = 0.35  # shorter holds are treated as accidental taps
_NO_SPEECH_S = 1.5  # shorter recordings without words are dropped quietly
_NUDGE_S = 4.0      # an idle GPU slows down somewhere between 5 and 8 seconds
# Loading the AI model takes about 4 seconds, but up to a minute the first time after
# an update of Ollama or the graphics driver, and Grok's program takes about 10 seconds
# to start. Nobody should wait that long for words.
_LOADING_S = 5.0
_RETRY_S = 5.0      # how often to look for Ollama after Larkyn has started ...
_RETRIES = 60       # ... and how many times


class _Job:
    """One piece of work the user can still cancel or hurry along."""

    def __init__(self, target: Target | None, profile: str, ai: str) -> None:
        self.target = target
        self.profile = profile
        self.ai = ai  # who cleans it up: THIS_PC, EXACT for nobody, or a cloud service
        self.audio: np.ndarray | None = None
        self.session: Session | None = None  # an earlier dictation to clean up
        self.started = time.perf_counter()
        self.seconds = 0.0          # of speech
        self.exact_only = False     # no AI cleanup
        self.quiet = False          # nothing to show beside the user's window
        self.cancelled = False
        self.wake = threading.Event()  # something changed while the AI is working

    def cancel(self) -> None:
        self.cancelled = True
        self.wake.set()

    def skip_cleanup(self) -> None:
        self.exact_only = True
        self.wake.set()


class Orchestrator(QObject):
    # Emitted on the Qt thread whenever the overall state changes (PipelineState value).
    stateChanged = Signal(str)
    # A dictation reached the user, or its text was swapped for a cleaned-up one (Session).
    finished = Signal(object)
    # The pasted text was swapped: Session, True if it now shows the exact words, Delivery value.
    swapped = Signal(object, bool, str)
    # Something the user should know, in plain words.
    failed = Signal(str)
    # A cleanup the user asked for afterwards didn't work out (Session).
    cleanupFailed = Signal(object)
    # The user stopped it. Says what became of the words.
    cancelled = Signal(str)
    undone = Signal()
    pausedChanged = Signal(bool)

    _changed = Signal()

    def __init__(
        self,
        config: AppConfig,
        capture: AudioCapture,
        transcriber: Transcriber,
        llm: LLMProvider,
        sink: OutputSink,
        history: HistoryStore,
        desktop=win,
        services: tuple[CloudService, ...] = (),
    ) -> None:
        super().__init__()
        self._config = config
        self._capture = capture
        self._transcriber = transcriber
        self._llm = llm
        self._sink = sink
        self._history = history
        self._desktop = desktop
        self.services = {service.key: service for service in services}

        self._profile_key = config.profile_default
        self._paused = False
        self._recording: _Job | None = None
        self._recording_over = threading.Event()
        self._stage = PipelineState.IDLE
        self._shown = PipelineState.IDLE
        self._waiting: list[_Job] = []  # the one being worked on, and those after it
        self._loading: dict[str, threading.Thread] = {}  # for each AI
        self._slow_loading: threading.Thread | None = None  # waited for in vain
        self._ai_offline = False  # the one on this PC
        self._server_broken = False  # Ollama didn't start; don't try at every dictation

        self._changed.connect(self._publish, Qt.QueuedConnection)
        self._tasks: queue.Queue = queue.Queue()
        threading.Thread(target=self._work, daemon=True, name="pipeline").start()

    # --- state --------------------------------------------------------------
    @property
    def state(self) -> PipelineState:
        if self._recording is not None:
            return PipelineState.RECORDING
        if not self._waiting:
            return PipelineState.IDLE
        # The worker is about to begin with it.
        return PipelineState.TRANSCRIBING if self._stage == PipelineState.IDLE else self._stage

    def _publish(self) -> None:
        # Always on the Qt thread and always the latest state, so a late update
        # from the worker can't hide a recording that has started since.
        state = self.state
        if state != self._shown:
            self._shown = state
            self.stateChanged.emit(state.value)

    def _set_stage(self, stage: PipelineState) -> None:
        self._stage = stage
        self._changed.emit()

    @property
    def level(self) -> float:
        """How loud the microphone is, 0 to 1."""
        return self._capture.level

    @property
    def recording_seconds(self) -> float:
        job = self._recording
        return time.perf_counter() - job.started if job else 0.0

    @property
    def speech_ready(self) -> bool:
        """False while the speech model is still loading (or downloading)."""
        return self._transcriber.ready

    @property
    def speech_device(self) -> str:
        return self._transcriber.device

    @property
    def active_job(self) -> _Job | None:
        """The dictation on screen: the one being recorded, or else worked on."""
        return self._recording or next(iter(self._waiting), None)

    def is_cleaning_up(self, session: Session) -> bool:
        """Was a cleanup of this earlier dictation asked for, and is still to come?"""
        return any(job.session is not None and job.session.id == session.id
                   for job in list(self._waiting))

    @property
    def can_cancel(self) -> bool:
        return self._recording is not None or (
            bool(self._waiting) and self._stage != PipelineState.DELIVERING)

    @property
    def can_undo(self) -> bool:
        return self._sink.can_undo

    @property
    def history(self) -> HistoryStore:
        return self._history

    # --- live settings ------------------------------------------------------
    @property
    def profile_key(self) -> str:
        return self._profile_key

    def set_profile(self, key: str) -> None:
        self._profile_key = key
        if not self._config.output.raw_mode:
            self.prepare_ai()

    def set_output_mode(self, mode: str) -> None:
        self._config.output.mode = mode

    def set_raw_mode(self, enabled: bool) -> None:
        self._config.output.raw_mode = enabled
        # Don't leave starting Ollama to the first dictation.
        self.prepare_ai(start_server=self._config.llm.start_ollama)

    def set_llm_provider(self, llm: LLMProvider) -> None:
        """Swap the AI on this PC (e.g. after settings change)."""
        old, self._llm = self._llm, llm
        self._server_broken = False
        self._loading.pop(THIS_PC, None)  # that was the old one

        def change() -> None:  # in this order, as both can have the same model
            old.release()
            self.warm_ai()

        threading.Thread(target=change, daemon=True).start()

    def set_transcriber(self, transcriber: Transcriber) -> None:
        """Swap the STT backend (e.g. after Whisper settings change)."""
        self._transcriber = transcriber

    @property
    def paused(self) -> bool:
        return self._paused

    def set_paused(self, paused: bool) -> None:
        """While paused the hotkey does nothing and the microphone stays closed."""
        if paused and self._recording is not None:
            self.cancel()
        if paused != self._paused:
            self._paused = paused
            self.pausedChanged.emit(paused)

    # --- getting ready ------------------------------------------------------
    def warm_up(self) -> None:
        """Load the models in the background so the first dictation is fast (a
        cold load otherwise costs several seconds)."""
        threading.Thread(target=self._transcriber.preload, daemon=True,
                         name="stt-preload").start()
        threading.Thread(target=self._warm_at_start, daemon=True, name="ai-start").start()

    def _warm_at_start(self) -> None:
        for ai in self._in_use() - {THIS_PC}:
            self._load(ai)
        # When both start with Windows, Ollama can be the later one.
        for _ in range(_RETRIES):
            if THIS_PC not in self._in_use():
                return
            self._load(THIS_PC).join()
            if not self._ai_offline:
                return
            time.sleep(_RETRY_S)

    def _ai_for(self, style: str) -> str:
        ai = self._config.ai_for(style)
        return ai if ai == EXACT or ai in self.services else THIS_PC

    def _in_use(self) -> set[str]:
        """The AIs that the chosen writing style can need."""
        if self._config.output.raw_mode:
            return set()
        styles = AUTO_STYLES if self._profile_key == AUTO_PROFILE else (self._profile_key,)
        return {self._ai_for(style) for style in styles} - {EXACT}

    def _provider(self, ai: str) -> LLMProvider:
        return self.services.get(ai, self._llm)

    def prepare_ai(self, start_server: bool = False) -> None:
        """After a change of who cleans up what: get those ready that are needed now, and
        let the others go."""
        used = self._in_use()
        for ai in (THIS_PC, *self.services):
            if ai in used:
                self._load(ai, start_server)
            else:
                threading.Thread(target=self._provider(ai).release, daemon=True).start()

    def warm_ai(self) -> None:
        """Have the model on this PC loaded, if the chosen writing style can need it."""
        if THIS_PC in self._in_use():
            self._load(THIS_PC)

    def _load(self, ai: str, start_server: bool = False) -> threading.Thread:
        """Get an AI ready: the model loaded and the fixed part of the prompt read, or the
        connection to a cloud service open."""
        loading = self._loading.get(ai)
        if loading is None or not loading.is_alive():
            loading = threading.Thread(target=self._get_ready, args=(ai, start_server),
                                       daemon=True, name="ai-warm")
            loading.start()
            self._loading[ai] = loading
        return loading

    def _get_ready(self, ai: str, start_server: bool) -> None:
        llm = self._provider(ai)
        prefix, params = build_prefix(self._config.vocabulary), self._params(ai)
        if ai == THIS_PC:
            self._ai_offline = False
        try:
            try:
                llm.warm(prefix, params)
            except LLMError as exc:
                if exc.kind != "offline" or not start_server or self._server_broken:
                    raise
                if not llm.start_server():
                    self._server_broken = True
                    raise
                llm.warm(prefix, params)
            if ai not in self._in_use() | {job.ai for job in list(self._waiting)} or (
                    ai == THIS_PC and params.model != self._config.llm.model):
                llm.release()  # the user chose another one meanwhile
        except LLMError as exc:
            if ai == THIS_PC:
                self._ai_offline = exc.kind == "offline"
            log.info("The AI isn't ready (%s)", exc.kind)
        except Exception:
            log.exception("Could not get the AI ready")

    def _keep_awake(self) -> None:
        """Keep the GPU at full speed while the user talks."""
        while True:
            if self._stage == PipelineState.IDLE:
                try:
                    self._transcriber.nudge()
                except Exception:
                    log.exception("Could not wake the speech model")
                    return
            if self._recording_over.wait(_NUDGE_S):
                return

    # --- recording ----------------------------------------------------------
    def on_hotkey_down(self) -> None:
        if self._paused:
            return
        if self._config.hotkey.mode == "hold":
            self._start()
        else:
            self.toggle()

    def on_hotkey_up(self) -> None:
        # Push-to-talk: hold the hotkey to record, release to process.
        if self._config.hotkey.mode != "hold" or self._recording is None:
            return
        if self.recording_seconds < _MIN_HOLD_S:
            self._discard()
        else:
            self._stop_and_process()

    def on_hotkey_interrupted(self) -> None:
        """The hotkey turned out to be the start of another shortcut."""
        if self._recording is not None:
            self._discard()

    def toggle(self) -> None:
        """Start recording, or stop and process if already recording."""
        if self._recording is not None:
            self._stop_and_process()
        else:
            self._start()

    def toggle_from_menu(self) -> None:
        """Like toggle, from Larkyn's own menu: first go back to the app the user
        was in, because that is where the words belong."""
        job = self._recording
        target = job.target if job else self._desktop.last_app_target()
        if target is not None:
            self._desktop.activate(target)
        if job:
            self._stop_and_process()
        else:
            self._start(target)

    def _start(self, target: Target | None = None) -> None:
        if self._recording is not None:
            return
        target = target or self._desktop.foreground_target()
        profile = self._profile_key
        if profile == AUTO_PROFILE:
            profile = profile_for_app(target.exe, target.title) if target else "general"
        job = _Job(target, profile, self._ai_for(profile))
        job.exact_only = self._config.output.raw_mode or job.ai == EXACT
        self._sink.keep()  # the last paste is history now,
        for old in list(self._waiting):
            if old.session is not None:  # and so is a cleanup meant to replace it
                old.cancel()
        try:
            self._capture.start()
        except Exception as exc:  # noqa: BLE001 — a dead microphone must not go unnoticed
            log.exception("The microphone didn't open")
            self.failed.emit(str(exc) if isinstance(exc, MicrophoneError)
                             else "The microphone didn't open.")
            return
        job.started = time.perf_counter()
        self._recording_over.clear()
        self._recording = job
        self._publish()
        threading.Thread(target=self._keep_awake, daemon=True, name="keep-awake").start()
        if not job.exact_only:
            self._load(job.ai, start_server=self._config.llm.start_ollama)

    def _end_recording(self) -> _Job:
        job = self._recording
        job.seconds = self.recording_seconds
        job.audio = self._capture.stop()
        self._recording = None
        self._recording_over.set()
        return job

    def _discard(self) -> None:
        self._end_recording()
        self._publish()

    def _stop_and_process(self) -> None:
        job = self._end_recording()
        self._add_task(lambda: self._process(job), job)

    # --- what the user can do about it ----------------------------------------
    def cancel(self) -> None:
        """Esc: drop the recording, or else everything still being worked on."""
        if self._recording is not None:
            self._discard()
            self.cancelled.emit("Nothing pasted")
            return
        for job in list(self._waiting):
            job.cancel()

    def skip_cleanup(self) -> None:
        """Don't wait for the AI; use the exact words now."""
        job = next(iter(self._waiting), None)
        if job is not None:
            job.skip_cleanup()

    def exact_words(self, raw: str) -> str:
        """What was said, with spoken commands carried out and names spelled right."""
        return enforce_vocabulary(apply_smart_commands(raw), self._config.vocabulary)

    def use_version(self, session: Session, exact: bool) -> None:
        """Swap the text that was just pasted for the exact words, or back."""
        text = self.exact_words(session.raw_transcript) if exact else session.rewritten

        def swap() -> None:
            self.swapped.emit(session, exact, self._sink.replace(text).value)

        self._add_task(swap)

    def clean_up(self, session: Session, replace: bool = True, here: bool = False) -> None:
        """Have the AI rewrite a dictation that was kept as exact words, starting
        Ollama if needed. ``replace`` also swaps it in where it was pasted, if
        nothing was typed since. ``here``: on this PC, whatever the style says."""
        ai = self._ai_for(session.profile)
        job = _Job(None, session.profile, THIS_PC if here or ai == EXACT else ai)
        job.session, job.quiet = session, not replace
        self._add_task(lambda: self._clean_up_later(job, session, replace), job)

    def undo(self) -> None:
        def take_back() -> None:
            if self._sink.undo():
                self.undone.emit()
            else:
                self.failed.emit("It's too late to undo safely. Press Ctrl+Z in the app instead.")

        self._add_task(take_back)

    def paste(self, text: str, target: Target | None) -> None:
        """Paste an earlier dictation into the app the user came from."""
        def paste_again() -> None:
            if target is not None:
                self._desktop.activate(target)
            if self._sink.deliver(text, OutputMode.PASTE, target) != Delivery.PASTED:
                self.failed.emit("Copied. Press Ctrl+V where you want it.")

        self._add_task(paste_again)

    def on_typed(self) -> None:
        self._sink.keep()

    def shut_down(self) -> None:
        if self._recording is not None:
            self._discard()
        for llm in (self._llm, *self.services.values()):
            llm.release()

    # --- worker thread ------------------------------------------------------
    def _add_task(self, task, job: _Job | None = None) -> None:
        if job is not None:
            self._waiting.append(job)
        self._tasks.put((task, job))
        self._publish()

    def _work(self) -> None:
        while True:
            task, job = self._tasks.get()
            try:
                task()
            except win.ClipboardBusy as exc:
                self.failed.emit(f"{exc} Your words are saved in Dictations.")
            except Exception:
                log.exception("A dictation couldn't be finished")
                self.failed.emit("Something went wrong. The details are in Larkyn's log.")
            if job is not None:
                self._waiting.remove(job)
            self._tasks.task_done()
            self._set_stage(PipelineState.IDLE)

    def _process(self, job: _Job) -> None:
        if job.cancelled:
            self.cancelled.emit("Nothing pasted")
            return
        self._set_stage(PipelineState.TRANSCRIBING)
        t0 = time.perf_counter()
        try:
            heard = self._transcriber.transcribe(
                job.audio, self._capture.sample_rate, self._config.vocabulary)
        except Exception:
            log.exception("Speech recognition failed")
            self.failed.emit(
                "Speech recognition failed. The details are in Larkyn's log."
                if self._transcriber.ready else
                "The speech model couldn't be loaded. The first time, it has to be "
                "downloaded, which needs an internet connection.")
            return
        raw = (heard.text or "").strip()
        t1 = time.perf_counter()
        if not raw:
            self._nothing_heard(job)
            return

        session = Session(
            timestamp=datetime.datetime.now().isoformat(timespec="seconds"),
            profile=job.profile,
            raw_transcript=raw,
            rewritten=self.exact_words(raw),
            duration_ms=0,
            model="",
            output_mode=self._config.output.mode,
            app=job.target.app if job.target else "",
        )
        if not job.exact_only and not job.cancelled:
            self._clean_up(job, session)
        t2 = time.perf_counter()
        # Ctrl+V can't be sent while the hotkey is held for the next dictation.
        while self._recording and self._config.hotkey.mode == "hold" and not job.cancelled:
            time.sleep(0.02)
        if job.cancelled:
            self.cancelled.emit("Nothing pasted")
            return

        self._set_stage(PipelineState.DELIVERING)
        session.duration_ms = int((time.perf_counter() - job.started) * 1000)
        self._save(session)
        t3 = time.perf_counter()
        try:
            session.delivery = self._sink.deliver(
                session.rewritten, OutputMode(session.output_mode), job.target).value
        except (win.ClipboardBusy, OSError) as exc:
            log.warning("Could not paste (%s)", type(exc).__name__)
            session.delivery = Delivery.KEPT.value
            session.problem, session.problem_kind = "Another app is blocking the clipboard", "clipboard"
        ai = "" if job.ai == THIS_PC else job.ai
        log.info("Dictation %s: %.1f s of speech, %d words | recognition %.2f s, cleanup %.2f s%s, "
                 "output %.2f s", session.delivery, job.seconds, len(raw.split()), t1 - t0, t2 - t1,
                 "".join(f" ({note})" for note in (ai, session.problem_kind) if note),
                 time.perf_counter() - t3)
        self.finished.emit(session)

    def _nothing_heard(self, job: _Job) -> None:
        log.info("No words in %.1f s of sound", job.seconds)
        if job.cancelled:
            self.cancelled.emit("Nothing pasted")
        elif job.seconds < _NO_SPEECH_S:
            pass  # an accidental press; saying anything would only distract
        elif job.audio is None or not len(job.audio) or np.abs(job.audio).max() < 1e-4:
            self.failed.emit("The microphone sent only silence. Is it muted?")
        else:
            self.failed.emit("I didn't hear any words.")

    def _save(self, session: Session) -> None:
        try:
            session.id = self._history.add(session)
        except Exception:  # never let history get in the way of the words
            log.exception("Could not save the dictation to history")

    # --- AI cleanup -----------------------------------------------------------
    def _params(self, ai: str) -> ModelParams:
        llm, service = self._config.llm, self.services.get(ai)
        model = llm.model if service is None else (
            self._config.cloud_models.get(ai) or service.default_model)
        return ModelParams(model=model, temperature=llm.temperature, top_p=llm.top_p,
                           max_tokens=llm.max_tokens)

    def _clean_up(self, job: _Job, session: Session, late: bool = False) -> None:
        """Put the AI's rewrite in ``session`` if there is a good one in time.
        Otherwise leave the exact words there and say why in ``session.problem``.
        ``late``: the words are already there, and the user asked for a cleanup."""
        self._set_stage(PipelineState.REWRITING)
        session.asked = job.ai
        limit, service = self._config.llm.timeout_s, self.services.get(job.ai)
        loading = self._load(job.ai) if late else self._loading.get(job.ai)
        if loading is not None and loading.is_alive():  # or Ollama is still starting
            wait = limit if late else 0 if loading is self._slow_loading else _LOADING_S
            self._wait_for(job, loading.join, min(wait, limit))
            if loading.is_alive() and not (job.cancelled or job.exact_only):
                self._slow_loading = loading
                log.warning("The AI is still loading")
                session.problem_kind = "slow"
                session.problem = (f"{service.name} is still getting ready" if service
                                   else "The AI is still loading")
                return
        vocabulary = self._config.vocabulary
        said = enforce_vocabulary(session.raw_transcript, vocabulary)
        profile = get_profile(job.profile, self._config.custom_profiles)
        messages, params = build_messages(said, profile, vocabulary), self._params(job.ai)
        llm, stop = self._provider(job.ai), threading.Event()
        result = self._wait_for(job, lambda: llm.rewrite(messages, params, stop), limit)
        stop.set()

        error = result.get("error")
        if job.cancelled:
            return
        if job.exact_only:
            session.problem_kind = "skipped"
        elif isinstance(error, LLMError):
            log.warning("Cleanup failed (%s): %s", error.kind, error)
            session.problem, session.problem_kind = error.short, error.kind
            session.problem_link = error.link
        elif error is not None:
            log.error("Cleanup failed", exc_info=error)
            session.problem, session.problem_kind = "Cleanup failed", "error"
        elif "value" not in result:
            session.problem, session.problem_kind = "Cleanup took too long", "slow"
        else:
            clean = enforce_vocabulary(result["value"], vocabulary)
            why = problem_with(session.rewritten, clean, vocabulary,
                               custom_style=job.profile not in BUILTIN_PROFILES)
            if why:
                session.problem, session.problem_kind = why, "rejected"
            else:
                session.rewritten = clean
                session.model = f"{job.ai}/{params.model}" if service else params.model
                session.problem = session.problem_kind = session.problem_link = ""

    @staticmethod
    def _wait_for(job: _Job, work, timeout: float) -> dict:
        """Run ``work`` on its own thread, so that waiting for it can end at any
        moment: when it is done, on timeout, or when the user cancels or skips."""
        result: dict = {}

        def run() -> None:
            try:
                result["value"] = work()
            except RewriteCancelled:
                pass
            except Exception as exc:  # noqa: BLE001 — handed to the caller
                result["error"] = exc
            finally:
                job.wake.set()

        job.wake.clear()
        if not (job.cancelled or job.exact_only):
            threading.Thread(target=run, daemon=True).start()
            job.wake.wait(timeout)
        return result

    def _clean_up_later(self, job: _Job, session: Session, replace: bool) -> None:
        # Known to be off, so the user asked for this.
        start = session.problem_kind == "offline" and job.ai == THIS_PC
        if not start:
            self._clean_up(job, session, late=True)
            start = session.problem_kind == "offline" and self._config.llm.start_ollama
        if start and not job.cancelled:
            self._set_stage(PipelineState.STARTING_AI)
            started = self._wait_for(job, self._llm.start_server, 60).get("value")
            if not (job.cancelled or job.exact_only):
                self._server_broken = not started
                if not started:
                    self.failed.emit(
                        "Ollama didn't start. Open it from the Start menu, then try again.")
                    return
                self._clean_up(job, session, late=True)
        if job.cancelled or job.exact_only:
            if not job.quiet:
                self.cancelled.emit("Kept your exact words")
        elif session.problem:
            self.cleanupFailed.emit(session)
        else:
            self._set_stage(PipelineState.DELIVERING)
            if session.id is not None:
                self._history.update(session)
            session.delivery = (self._sink.replace(session.rewritten) if replace
                                else Delivery.KEPT).value
            self.finished.emit(session)
        if job.ai not in self._in_use():
            self._provider(job.ai).release()  # that was an exception; free the memory again
