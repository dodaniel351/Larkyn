"""AI cleanup with the user's own Grok plan, through xAI's own program, Grok Build.

xAI offers the program for use in other apps, over the Agent Client Protocol (ACP), and
counts that as part of the plan: https://docs.grok.com/build/overview. It signs in and
talks to xAI by itself, so Larkyn never sees the sign-in.

Grok Build is made for programming: it can run commands and change files. Here it must
only ever write text, whatever somebody dictates. So it runs in a home folder of its own,
where none of the user's settings for it apply, in its "Ask" mode, which refuses commands
and changes, and with a rule against every tool. If it reaches for one all the same, its
answer isn't used.
"""

from __future__ import annotations

import itertools
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from larkyn import __version__, programs, win
from larkyn.accounts import Accounts
from larkyn.config import app_data_dir
from larkyn.core.interfaces import ModelParams, Msg
from larkyn.llm.cloud import CloudService
from larkyn.llm.errors import LLMError, RewriteCancelled
from larkyn.llm.openai_provider import _clean

log = logging.getLogger("larkyn.llm")

INSTALL_PAGE = "https://docs.grok.com/build/overview"
_ASK = "ask"
# Models of other companies cost extra there. These are part of the plan.
_INCLUDED = re.compile(r"grok|composer", re.IGNORECASE)
_START_LIMIT_S = 60
_ANSWER_LIMIT_S = 120
_LOGIN_LIMIT_S = 900

# Settings of the user's own Grok, and keys that would be billed in place of the plan.
_NOT_FOR_IT = ("XAI_", "GROK_", "OPENAI", "ANTHROPIC", "CLAUDE")
_SWITCHES = {
    "GROK_DISABLE_AUTOUPDATER": "1", "GROK_TELEMETRY_ENABLED": "0", "GROK_MEMORY": "0",
    "GROK_SUBAGENTS": "0", "GROK_WEB_FETCH": "0", "GROK_WRITE_FILE": "0", "GROK_GOAL": "0",
}
_SETTINGS = """\
# Larkyn writes this file again whenever it starts Grok Build.
[cli]
auto_update = false
[features]
telemetry = false
web_fetch = false
write_file = false
[subagents]
enabled = false
[memory]
enabled = false
[goal]
enabled = false
[compat.cursor]
skills = false
rules = false
agents = false
mcps = false
hooks = false
[compat.claude]
skills = false
rules = false
agents = false
mcps = false
hooks = false
[permission]
deny = ["Bash", "Edit", "Read", "Grep", "MCPTool", "WebFetch", "WebSearch"]
rules = [{ action = "deny", tool = "any" }]
"""


def find_grok() -> str | None:
    """Path of Grok Build's program, or None if it isn't installed."""
    usual = Path.home() / ".grok" / "bin" / "grok.exe"
    return str(usual) if usual.exists() else shutil.which("grok")


class _Ended(Exception):
    """The program isn't running any more."""


class _Failed(Exception):
    """The program answered with an error."""

    def __init__(self, error: dict) -> None:
        super().__init__(f"{error.get('message', '')} {json.dumps(error.get('data', ''))}")
        self.code = error.get("code")


class _Program:
    """The running program. It speaks JSON, one message to a line."""

    def __init__(self, command: list[str], folder: Path, env: dict[str, str]) -> None:
        self._process = programs.start(
            [*command, "--no-auto-update", "agent", "--no-leader", "stdio"], cwd=folder, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self._tether = win.Tether(self._process)
        self._numbers = itertools.count(1)
        self._waiting: dict[int, queue.SimpleQueue] = {}
        self._writing = threading.Lock()
        self.sessions: dict[str, _Session] = {}
        self.over = False
        threading.Thread(target=self._listen, daemon=True, name="larkyn-grok").start()

    def ask(self, method: str, limit: float = _START_LIMIT_S, stop=lambda: None, **params) -> dict:
        """Send a request and wait for the answer. ``stop`` can raise to end the wait."""
        number, answers = next(self._numbers), queue.SimpleQueue()
        self._waiting[number] = answers
        try:
            if self.over:
                raise _Ended
            self._send({"id": number, "method": method, "params": params})
            deadline = time.monotonic() + limit
            while True:
                try:
                    answer = answers.get(timeout=0.05)
                    break
                except queue.Empty:
                    stop()
                    if time.monotonic() > deadline:
                        raise TimeoutError(method) from None
        finally:
            self._waiting.pop(number, None)
        if answer is None:
            raise _Ended
        if "error" in answer:
            raise _Failed(answer["error"])
        return answer.get("result") or {}

    def tell(self, method: str, **params) -> None:
        self._send({"method": method, "params": params})

    def end(self) -> None:
        self._tether.end()

    def _send(self, message: dict) -> None:
        line = json.dumps({"jsonrpc": "2.0", **message}).encode("utf-8") + b"\n"
        try:
            with self._writing:
                self._process.stdin.write(line)
                self._process.stdin.flush()
        except OSError as exc:
            raise _Ended from exc

    def _listen(self) -> None:
        for line in self._process.stdout:
            try:
                self._hear(json.loads(line))
            except _Ended:
                break
            except Exception as exc:  # noqa: BLE001 - one odd message must not end it all
                log.warning("Grok: a message couldn't be read (%s)", type(exc).__name__)
        self.over = True
        for answers in list(self._waiting.values()):
            answers.put(None)

    def _hear(self, message: dict) -> None:
        if "method" not in message:
            answers = self._waiting.get(message.get("id"))
            if answers is not None:
                answers.put(message)
            return
        session = self.sessions.get((message.get("params") or {}).get("sessionId"))
        if "id" not in message:
            if session is not None:
                session.hear((message["params"].get("update") or {}))
            return
        # It asks for something, such as a permission. There is nothing it may have.
        if session is not None:
            session.strayed = True
        answer = ({"result": {"outcome": {"outcome": "cancelled"}}}
                  if message["method"] == "session/request_permission"
                  else {"error": {"code": -32601, "message": "Not available here"}})
        self._send({"id": message["id"], **answer})


class _Session:
    """One conversation. Every dictation gets a new one, prepared before it is needed."""

    def __init__(self, program: _Program, name: str, rules: str, model: str) -> None:
        self.program, self.name, self.rules, self.model = program, name, rules, model
        self.text: list[str] = []
        self.strayed = False  # it tried to do something other than writing
        program.sessions[name] = self

    def hear(self, update: dict) -> None:
        kind = update.get("sessionUpdate")
        if kind == "agent_message_chunk":
            self.text.append((update.get("content") or {}).get("text", ""))
        elif kind in ("tool_call", "tool_call_update") or (
                kind == "current_mode_update" and update.get("currentModeId") != _ASK):
            self.strayed = True


class Grok(CloudService):
    key, name, company = "grok", "Grok", "xAI"
    default_model = ""  # what Grok Build chooses itself
    usage_url = "https://grok.com/dashboard/usage"

    def __init__(self, accounts: Accounts, command: list[str] | None = None) -> None:
        self._accounts = accounts
        self._own_command = command  # for tests
        self._folder = app_data_dir() / "grok"
        self._home = self._folder / "home"
        self._lock = threading.RLock()  # held while the program starts or a session is made
        self._program: _Program | None = None
        self._next: _Session | None = None  # for the next dictation

    # --- the account --------------------------------------------------------
    @property
    def installed(self) -> bool:
        return self._command() is not None

    @property
    def connected(self) -> bool:
        return bool(self._accounts.get(self.key).get("signed_in"))

    @property
    def expired(self) -> bool:
        return bool(self._accounts.get(self.key).get("expired"))

    def connect(self, secret: str = "", cancel: threading.Event | None = None) -> None:
        command, cancel = self._command(), cancel or threading.Event()
        if command is None:
            raise LLMError("Grok Build isn't installed on this PC yet.", link=INSTALL_PAGE)
        self.release()
        version = self._run("--version")
        if int((re.search(r"(\d+)\.\d+", version) or [0, 0])[1]) < 2:
            log.warning("Grok Build is too old: %s", version.strip()[:60])
            raise self._too_old()
        # Its own window, because it may have something to say: an address to open by hand,
        # or a code to compare. It opens the browser itself.
        login = programs.start([*command, "login"], window=True, cwd=self._make("work"),
                               env=self._environment(private=False))
        tether, deadline = win.Tether(login), time.monotonic() + _LOGIN_LIMIT_S
        try:
            while login.poll() is None:
                if cancel.wait(0.2):
                    raise RewriteCancelled
                if time.monotonic() > deadline:
                    raise LLMError("Nobody finished the sign-in to Grok. Try again.")
        finally:
            tether.end()
        with self._lock:
            self._accounts.set(self.key, {"signed_in": True})
            try:
                self._prepare("", "")
            except LLMError as exc:
                self._accounts.set(self.key, {})
                raise LLMError("The sign-in to Grok didn't work. Try again.") \
                    if exc.kind == "signin" else exc
        log.info("Grok is connected")

    def disconnect(self) -> str:
        self.release()
        if self._command() is not None and self._home.exists():
            self._run("logout")
        self._accounts.set(self.key, {})
        _remove(self._folder)
        return "" if not self._folder.exists() else (
            f"Some of its files couldn't be deleted. They are in {self._folder}.")

    def models(self) -> list[tuple[str, str]]:
        """Known from the last time the program ran: starting it only for this would take
        seconds and a lot of memory."""
        return [(name, label) for name, label in self._accounts.get(self.key).get("models", [])]

    # --- requests -----------------------------------------------------------
    def warm(self, messages: list[Msg], params: ModelParams) -> None:
        """Have the program running, which takes it several seconds, and a session prepared."""
        with self._lock:
            self._next = self._prepare(_rules(messages), params.model)

    def rewrite(self, messages: list[Msg], params: ModelParams,
                cancel: threading.Event | None = None) -> str:
        cancel = cancel or threading.Event()
        with self._lock:
            session = self._prepare(_rules(messages), params.model)
            self._next = None

        def stop() -> None:
            if cancel.is_set():
                raise RewriteCancelled
            if session.strayed:
                raise self._strayed()

        try:
            stop()
            done = session.program.ask(
                "session/prompt", limit=_ANSWER_LIMIT_S, stop=stop, sessionId=session.name,
                prompt=[{"type": "text", "text": messages[-1].content}])
            stop()
        except (_Ended, _Failed, TimeoutError) as exc:
            raise self.explain(exc) from exc
        finally:
            threading.Thread(target=self._after, args=(session,), daemon=True,
                             name="larkyn-grok-after").start()
        if done.get("stopReason") == "refusal":
            raise self.declined()
        if done.get("stopReason") != "end_turn":
            raise self.cut_off()
        return _clean("".join(session.text))

    def _strayed(self) -> LLMError:
        log.warning("Grok tried to use a tool, which was refused")
        return LLMError("Grok tried to do something other than writing, so its answer wasn't "
                        "used.", short="Grok's answer couldn't be used")

    def _after(self, session: _Session) -> None:
        """Leave nothing of a dictation behind, and prepare for the next one."""
        self._close(session)
        with self._lock:
            if self._program is session.program and self._next is None:
                try:
                    self._next = self._prepare(session.rules, session.model)
                except LLMError:
                    pass  # it shows with the next dictation, if it still matters then

    def _close(self, session: _Session) -> None:
        try:
            session.program.tell("session/cancel", sessionId=session.name)
            session.program.ask("session/close", sessionId=session.name)
        except (_Ended, _Failed, TimeoutError):
            pass
        session.program.sessions.pop(session.name, None)
        self._delete(session.name)

    def explain(self, exc: Exception) -> LLMError:
        text = str(exc)
        log.warning("Grok: %s, code %s", type(exc).__name__, getattr(exc, "code", None))
        if isinstance(exc, TimeoutError):
            return LLMError("Grok took too long to respond.", kind="slow",
                            short="Cleanup took too long")
        if getattr(exc, "code", None) == -32000 or re.search(r"\b401\b|unauthenticated", text):
            return self._sign_in_is_over()
        if re.search(r"\b(402|429)\b|usage limit|out of credits|quota", text, re.IGNORECASE):
            return self.used_up()
        return LLMError("Grok had a problem. Try again.", short="Grok had a problem")

    # --- the program --------------------------------------------------------
    def _prepare(self, rules: str, model: str) -> _Session:
        """A session in which nothing has been said yet."""
        ready = self._next
        if ready is not None and not ready.program.over:
            if (ready.rules, ready.model) == (rules, model):
                return ready
            self._next = None
            threading.Thread(target=self._close, args=(ready,), daemon=True).start()
        try:
            return self._new_session(self._running(), rules, model)
        except (_Ended, _Failed, TimeoutError) as exc:
            self.release()
            raise self.explain(exc) from exc

    def _running(self) -> _Program:
        if self._program is not None and not self._program.over:
            return self._program
        self._next = None
        command = self._command()
        if command is None:
            raise LLMError("Grok Build isn't installed any more.", kind="signin",
                           short="Grok Build isn't installed any more")
        if not self.connected:
            raise self.wants_sign_in()
        self._forget_everything()
        self._make("home", "user", "work")
        (self._home / "config.toml").write_text(_SETTINGS, encoding="utf-8")
        started = time.monotonic()
        program = self._program = _Program(command, self._folder / "work", self._environment())
        hello = program.ask(
            "initialize", protocolVersion=1, clientInfo={"name": "Larkyn", "version": __version__},
            clientCapabilities={"fs": {"readTextFile": False, "writeTextFile": False},
                                "terminal": False})
        self._sign_in(program, hello)
        log.info("Grok Build %s started in %.1f s",
                 (hello.get("_meta") or {}).get("agentVersion", ""), time.monotonic() - started)
        return program

    def _sign_in(self, program: _Program, hello: dict) -> None:
        if "cached_token" not in [way.get("id") for way in hello.get("authMethods") or []]:
            program.end()
            raise self._sign_in_is_over()
        program.ask("authenticate", methodId="cached_token", _meta={"headless": True})

    def _new_session(self, program: _Program, rules: str, model: str) -> _Session:
        made = program.ask("session/new", cwd=str(self._folder / "work"), mcpServers=[],
                           _meta={"systemPromptOverride": rules})
        session = _Session(program, made["sessionId"], rules, model)
        modes = (made.get("modes") or {}).get("availableModes") or []
        if _ASK not in [mode.get("id") for mode in modes]:
            self.release()
            raise self._too_old()
        program.ask("session/set_mode", sessionId=session.name, modeId=_ASK)
        self._choose_model(session, made.get("configOptions") or [])
        return session

    def _choose_model(self, session: _Session, options: list[dict]) -> None:
        def option(name: str) -> dict:
            return next((o for o in options if o.get("id") == name), {})

        def choose(name: str, value: str) -> list[dict]:
            return session.program.ask("session/set_config_option", sessionId=session.name,
                                       configId=name, value=value).get("configOptions") or options

        offered = [(o["value"], o.get("name") or o["value"])
                   for o in option("model").get("options") or []
                   if _INCLUDED.search(f"{o['value']} {o.get('name', '')}")]
        record = self._accounts.get(self.key)
        if offered and record.get("models") != [list(o) for o in offered]:
            self._accounts.set(self.key, {**record, "models": offered})
        names, current = [name for name, _ in offered], option("model").get("currentValue")
        if session.model and session.model not in names:
            raise self.no_such_model()
        wanted = session.model or (current if current in names else next(iter(names), None))
        if wanted is None:
            raise self.no_such_model()
        if wanted != current:
            options = choose("model", wanted)
        efforts = [o.get("value") for o in option("reasoning_effort").get("options") or []]
        if "low" in efforts and option("reasoning_effort").get("currentValue") != "low":
            try:
                choose("reasoning_effort", "low")  # a cleanup needs little thought
            except _Failed:
                log.info("Grok: this plan has a fixed effort")

    def release(self) -> None:
        """End the program. It needs several hundred MB, so it only runs while it is used."""
        program = self._program
        if program is None:
            return
        program.end()  # before waiting for the lock: it also ends a start that is under way
        with self._lock:
            if self._program is program:
                self._program = self._next = None
                self._forget_everything()

    # --- its files ----------------------------------------------------------
    def _command(self) -> list[str] | None:
        if self._own_command is not None:
            return self._own_command
        found = find_grok()
        return [found] if found else None

    def _make(self, *names: str) -> Path:
        for name in names:
            (self._folder / name).mkdir(parents=True, exist_ok=True)
        return self._folder / names[-1]

    def _environment(self, private: bool = True) -> dict[str, str]:
        env = {name: value for name, value in programs.clean_environment().items()
               if not name.upper().startswith(_NOT_FOR_IT)}
        env.update(_SWITCHES, GROK_HOME=str(self._home))
        if private:  # it would also look for the skills and rules of other AI programs
            env.update(USERPROFILE=str(self._folder / "user"), HOME=str(self._folder / "user"))
        return env

    def _run(self, *arguments: str) -> str:
        try:
            return programs.run_hidden([*self._command(), *arguments], timeout=30,
                                       cwd=self._make("home", "work"), env=self._environment())
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("Grok: %s failed (%s)", arguments[0], type(exc).__name__)
            return ""

    def _delete(self, session: str) -> None:
        for folder, folders, files in os.walk(self._home):  # unlike rglob, it doesn't mind
            for name in folders + files:                    # if something vanishes meanwhile
                if session in name or name == "prompt_history.jsonl":
                    _remove(Path(folder, name), patience=0)

    def _forget_everything(self) -> None:
        """What was dictated, if it is still in the program's files after all."""
        for name in ("sessions", "agent-host/sessions", "agent-host/projects"):
            _remove(self._home / name)

    # --- what can go wrong --------------------------------------------------
    def _sign_in_is_over(self) -> LLMError:
        self._accounts.set(self.key, {**self._accounts.get(self.key), "signed_in": False,
                                      "expired": True})
        return self.wants_sign_in()

    def _too_old(self) -> LLMError:
        return LLMError("This version of Grok Build is too old for Larkyn. Install the current one.",
                        kind="model", link=INSTALL_PAGE, short="Grok Build is too old")


def _rules(messages: list[Msg]) -> str:
    """The instructions with their examples as one text. A session takes no made-up past."""
    parts = [messages[0].content]
    for asked, answered in zip(messages[1:-1:2], messages[2:-1:2]):
        parts.append(f"Example. If you get this:\n{asked.content}\n\nthen your whole answer is:\n"
                     f"{answered.content}")
    return "\n\n".join(parts)


def _remove(path: Path, patience: float = 2) -> None:
    """Delete a file or folder. A program that has just ended can hold on to it for a moment."""
    deadline = time.monotonic() + patience
    while path.exists():
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        else:
            try:
                os.remove(path)
            except OSError:
                pass
        if not path.exists() or time.monotonic() > deadline:
            return
        time.sleep(0.05)
