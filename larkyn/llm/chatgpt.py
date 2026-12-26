"""AI cleanup with the user's own ChatGPT plan, through "Sign in with ChatGPT".

OpenAI offers this to open-source apps that run on the user's own PC, and describes it at
https://developers.openai.com/siwc/token-sharing-open-source. The user signs in in the
browser, so Larkyn never sees a password, and can end it again in ChatGPT's settings.
"""

from __future__ import annotations

import base64
import functools
import hashlib
import hmac
import logging
import queue
import secrets
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler
from socketserver import ThreadingTCPServer
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from larkyn.accounts import Accounts
from larkyn.core.interfaces import ModelParams, Msg
from larkyn.llm.cloud import KEEP_OPEN_S, CloudService, http_client
from larkyn.llm.errors import LLMError, RewriteCancelled
from larkyn.llm.openai_provider import _clean

log = logging.getLogger("larkyn.llm")

ISSUER = "https://auth.openai.com"
_AUTHORIZE = f"{ISSUER}/api/accounts/authorize"
_TOKENS = f"{ISSUER}/api/accounts/oauth/token"
_REVOKE = f"{ISSUER}/api/accounts/oauth/revoke"
_KEYS = f"{ISSUER}/.well-known/jwks.json"
_API = "https://api.openai.com/v1"

_NEW_CLIENT = "dynamic_agent_client"  # asks OpenAI for an ID of our own
_USE_PLAN = "chatgpt.tokens.use.direct"
_SCOPES = f"openid profile email offline_access resource.invoke {_USE_PLAN}"
_SIGN_IN_LIMIT_S = 900  # signing in can include finding a phone and typing a code
_RENEW_EARLY_S = 600
# The answers that mean a sign-in is over. Any other problem may pass.
_OVER = {"invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired",
         "refresh_token_invalidated", "refresh_token_reused"}
# The user took the permission to use the plan back.
_WITHDRAWN = {"chatpass_v2_scope_not_authorized", "chatpass_v2_invalid_authorization_context"}
# Kept after signing out. It holds no secret, and OpenAI wants it used again.
_KEPT = ("host_id", "client_id", "subject", "welcomed")


class _Refused(Exception):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(f"HTTP {status}, {code}")
        self.code = code


class ChatGPT(CloudService):
    key, name, company = "chatgpt", "ChatGPT", "OpenAI"
    default_model = "gpt-6-luna"  # "fast and affordable model for easier tasks"
    usage_url = "https://chatgpt.com/settings/usage"

    def __init__(self, accounts: Accounts, transport=None, open_browser=webbrowser.open) -> None:
        self._accounts = accounts
        self._transport = transport
        self._open_browser = open_browser
        self._renewing = threading.Lock()  # a renewal token works only once
        self._used = float("-inf")
        self._fixed_effort: set[str] = set()  # models that don't let one choose it

    @functools.cached_property
    def _http(self):
        return http_client(self._transport)

    @functools.cached_property
    def _openai(self):
        from openai import OpenAI

        # One attempt only: a retry would double the wait before the exact words.
        client = OpenAI(api_key=self._token, base_url=_API, max_retries=0,
                        timeout=self._http.timeout, http_client=self._http)
        client.organization = client.project = None  # the environment may name others
        return client

    # --- the account --------------------------------------------------------
    @property
    def connected(self) -> bool:
        return bool(self._accounts.get(self.key).get("refresh_token"))

    @property
    def expired(self) -> bool:
        return bool(self._accounts.get(self.key).get("expired"))

    @property
    def account(self) -> str:
        return self._accounts.get(self.key).get("email", "")

    @property
    def remembers_account(self) -> bool:
        """Signing in again means the same account, unless ``forget`` comes first."""
        return bool(self._accounts.get(self.key).get("client_id"))

    def forget(self) -> None:
        """Let the next sign-in be for another account."""
        record = self._accounts.get(self.key)
        self._accounts.set(self.key, {name: record[name] for name in ("host_id", "welcomed")
                                      if name in record})

    def first_time(self) -> bool:
        """True once, when the user should hear that their plan is being used now."""
        record = self._accounts.get(self.key)
        if record.get("welcomed"):
            return False
        self._accounts.set(self.key, {**record, "welcomed": True})
        return True

    # --- signing in ---------------------------------------------------------
    def connect(self, secret: str = "", cancel: threading.Event | None = None) -> None:
        record = self._accounts.get(self.key)
        if "host_id" not in record:
            record["host_id"] = f"urn:uuid:{uuid.uuid4()}"
            self._accounts.set(self.key, record)
        known = record.get("client_id")
        state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        question = {
            "client_id": known or _NEW_CLIENT, "ext_agent_host_id": record["host_id"],
            "response_type": "code", "scope": _SCOPES, "resource": _API, "state": state,
            "nonce": nonce, "code_challenge_method": "S256",
            "code_challenge": challenge.decode().rstrip("="),
        }
        if not known:
            question["agent_name_hint"] = "Larkyn"
        elif record.get("email"):
            question["login_hint"] = record["email"]
        if record.get("plan_refused"):
            question["prompt"] = "consent"  # or the browser would repeat the old answer
        with _Callback(state) as callback:
            question["redirect_uri"] = callback.address
            address = f"{_AUTHORIZE}?{urlencode(question, quote_via=quote)}"
            if self._open_browser(address) is False:
                raise LLMError("Your browser couldn't be opened, and signing in needs it.")
            answer = callback.wait(cancel or threading.Event(), _SIGN_IN_LIMIT_S)

        if answer.get("error") == "access_denied":
            raise LLMError("ChatGPT isn't connected, because access wasn't allowed in the browser.")
        client_id = answer.get("client_id") or known
        if ("error" in answer or "code" not in answer or client_id in (None, _NEW_CLIENT)
                or client_id != (known or client_id)
                or answer.get("iss", ISSUER) != ISSUER):
            log.warning("ChatGPT: the sign-in came back incomplete (%s)",
                        str(answer.get("error", "no error"))[:60])
            raise self._try_again()
        tokens = {}
        try:
            tokens = self._ask_for_tokens(
                grant_type="authorization_code", client_id=client_id, code=answer["code"],
                code_verifier=verifier, redirect_uri=question["redirect_uri"], resource=_API)
            tokens.setdefault("scope", answer.get("scope", ""))
            self._accept(record, tokens, client_id, nonce)
        except Exception as exc:
            if tokens.get("refresh_token"):
                self._revoke(client_id, tokens["refresh_token"])  # don't leave it lying around
            if not isinstance(exc, (_Refused, KeyError, ValueError)):
                raise
            log.warning("ChatGPT: the sign-in failed (%s)", exc if isinstance(exc, _Refused)
                        else type(exc).__name__)
            raise self._try_again() from exc
        log.info("ChatGPT is connected")

    def _accept(self, record: dict, tokens: dict, client_id: str, nonce: str) -> None:
        """Keep a new sign-in, if it's the right account and may use the plan."""
        person = self._who(tokens["id_token"], client_id, nonce)
        if record.get("subject", person["sub"]) != person["sub"]:
            raise LLMError("That is a different ChatGPT account from the one Larkyn knows. To "
                           "change accounts, choose “Use another account” first.")
        record.update(client_id=client_id, subject=person["sub"], email=person.get("email", ""))
        for name in ("expired", "plan_refused"):
            record.pop(name, None)
        if _USE_PLAN not in tokens["scope"].split():
            self._accounts.set(self.key, {**record, "plan_refused": True})
            raise LLMError("ChatGPT didn't let Larkyn use your plan. Sign in again and allow it, "
                           "or check that your plan includes this.")
        self._keep(record, tokens)

    def _try_again(self) -> LLMError:
        return LLMError("The sign-in to ChatGPT didn't work. Try again.")

    def _who(self, id_token: str, client_id: str, nonce: str) -> dict:
        """The account an ID token is about. ValueError if the token can't be trusted."""
        import jwt

        try:
            keys = jwt.PyJWKSet.from_dict(self._send("GET", _KEYS).json())
            person = jwt.decode(
                id_token, keys[jwt.get_unverified_header(id_token)["kid"]],
                algorithms=["RS256"], audience=client_id, issuer=ISSUER,
                leeway=300,  # a PC's clock can be a few minutes off
                options={"require": ["exp", "iat", "iss", "aud", "sub"]})
        except jwt.PyJWTError as exc:
            raise ValueError(type(exc).__name__) from exc
        if not hmac.compare_digest(str(person.get("nonce", "")), nonce):
            raise ValueError("another sign-in's token")
        return person

    def _keep(self, record: dict, tokens: dict) -> None:
        record.update(access_token=tokens["access_token"],
                      refresh_token=tokens.get("refresh_token") or record.get("refresh_token"),
                      expires_at=time.time() + float(tokens.get("expires_in", 3600)))
        self._accounts.set(self.key, record)

    # --- staying signed in --------------------------------------------------
    def _token(self, spare: float = 60) -> str:
        """An access token that is good for at least ``spare`` more seconds."""
        with self._renewing:
            record = self._accounts.get(self.key)
            if not record.get("refresh_token"):
                raise self.wants_sign_in()
            left = record["expires_at"] - time.time()
            if spare < left < 86400:  # more than a day means the clock was changed
                return record["access_token"]
            try:
                tokens = self._ask_for_tokens(
                    grant_type="refresh_token", client_id=record["client_id"],
                    refresh_token=record["refresh_token"], resource=_API)
            except _Refused as exc:
                log.warning("ChatGPT: the sign-in couldn't be renewed (%s)", exc)
                if exc.code not in _OVER:
                    raise LLMError("ChatGPT had a problem. Try again.",
                                   short="ChatGPT had a problem") from exc
                self._sign_in_is_over()
                raise self.wants_sign_in() from exc
            try:
                self._keep(record, tokens)
            except OSError:
                log.exception("The renewed sign-in couldn't be saved")
            return tokens["access_token"]

    def _sign_in_is_over(self, **why: bool) -> None:
        record = self._accounts.get(self.key)
        kept = {name: record[name] for name in (*_KEPT, "email") if name in record}
        self._accounts.set(self.key, {**kept, **why, "expired": True})

    def disconnect(self) -> str:
        with self._renewing:
            record = self._accounts.get(self.key)
            token = record.get("refresh_token")
            confirmed = not token or self._revoke(record["client_id"], token, tries=3)
            self._accounts.set(self.key, {name: record[name] for name in _KEPT if name in record})
        return "" if confirmed else ("OpenAI couldn't be told about it. To be sure, also remove "
                                     "Larkyn in ChatGPT's settings.")

    def _revoke(self, client_id: str, token: str, tries: int = 1) -> bool:
        for attempt in range(tries):
            time.sleep(attempt)
            try:
                if self._send("POST", _REVOKE, data={
                        "token": token, "token_type_hint": "refresh_token",
                        "client_id": client_id}).status_code == 200:
                    return True
            except LLMError:
                pass
        return False

    # --- requests -----------------------------------------------------------
    def _send(self, method: str, url: str, **options):
        import httpx2

        try:
            return self._http.request(method, url, timeout=20, **options)
        except httpx2.HTTPError as exc:
            raise self.explain(exc) from exc

    def _ask_for_tokens(self, **question: str) -> dict:
        reply = self._send("POST", _TOKENS, data=question)
        try:
            answer = reply.json()
        except ValueError:
            answer = {}
        if reply.status_code == 200 and answer.get("access_token"):
            return answer
        error = answer.get("error") or answer.get("code") or "no reason given"
        raise _Refused(reply.status_code,
                       str(error.get("code") if isinstance(error, dict) else error)[:60])

    def models(self) -> list[tuple[str, str]]:
        import httpx2
        from openai import OpenAIError

        try:
            reply = self._ask(self._openai.get, "/models", cast_to=httpx2.Response)
        except (OpenAIError, httpx2.HTTPError) as exc:
            raise self.explain(exc) from exc
        self._used = time.monotonic()
        return [(model["slug"], model.get("display_name") or model["slug"])
                for model in reply.json().get("models", []) if model.get("visibility") == "list"]

    def warm(self, messages: list[Msg], params: ModelParams) -> None:
        """Do what would hold up the cleanup while the user is still talking."""
        self._token(_RENEW_EARLY_S)
        if time.monotonic() - self._used > KEEP_OPEN_S:
            self.models()

    def rewrite(self, messages: list[Msg], params: ModelParams,
                cancel: threading.Event | None = None) -> str:
        import httpx2
        from openai import BadRequestError, OpenAIError

        question = {
            "model": params.model, "instructions": messages[0].content,
            "input": [{"role": m.role, "content": m.content} for m in messages[1:]],
            "store": False, "stream": True,
        }
        if params.model not in self._fixed_effort:
            question["reasoning"] = {"effort": "low"}  # a cleanup needs little thought
        create = self._openai.responses.create
        self._used = float("-inf")  # an answer that isn't read to its end costs the connection
        try:
            try:
                stream = self._ask(create, **question)
            except BadRequestError:
                if not question.pop("reasoning", None):
                    raise
                stream = self._ask(create, **question)
                self._fixed_effort.add(params.model)
            answer = self._read(stream, cancel)
        except (OpenAIError, httpx2.HTTPError) as exc:
            raise self.explain(exc) from exc
        self._used = time.monotonic()
        return _clean(answer)

    def _ask(self, call, *args, **question):
        """Send a request. If the token isn't accepted, once more with a new one: this PC's
        clock may be wrong, or the token was withdrawn early."""
        from openai import AuthenticationError

        self._token()  # any trouble with the sign-in shows here, in plain words
        try:
            return call(*args, **question)
        except AuthenticationError:
            self._token(spare=float("inf"))
            return call(*args, **question)

    def _read(self, stream, cancel: threading.Event | None) -> str:
        parts: list[str] = []
        complete = False
        with stream:
            for event in stream:
                if cancel is not None and cancel.is_set():
                    raise RewriteCancelled
                if event.type == "response.output_text.delta":
                    parts.append(event.delta)
                elif event.type == "response.completed":
                    complete = True  # read on: only then can the connection be used again
                elif event.type == "response.failed":
                    raise self._failed(getattr(event.response.error, "code", None))
                elif event.type == "response.incomplete":
                    reason = getattr(event.response.incomplete_details, "reason", None)
                    raise self.declined() if reason == "content_filter" else self.cut_off()
                elif event.type == "error":
                    raise self._failed(getattr(event, "code", None))
        if not complete:
            raise self.cut_off()
        return "".join(parts)

    def _failed(self, code: str | None) -> LLMError:
        log.warning("ChatGPT: the answer failed (%s)", code)
        return self._by_code(code) or LLMError("ChatGPT had a problem. Try again.",
                                               short="ChatGPT had a problem")

    def _by_code(self, code: str | None) -> LLMError | None:
        if code == "subscription_sharing_usage_limit_exceeded":
            return self.used_up()
        if code == "subscription_sharing_user_not_eligible":
            return LLMError("ChatGPT doesn't let this account use its plan in other apps. That "
                            "depends on the plan, and in a company on its rules.",
                            short="Your ChatGPT plan can't be used here")
        if code == "model_not_found":
            return self.no_such_model()
        return None

    def explain(self, exc: Exception) -> LLMError:
        code = getattr(exc, "code", None)
        error = self._by_code(code) or super().explain(exc)
        if code in _WITHDRAWN:
            error = self.wants_sign_in()
        if error.kind == "signin":
            self._sign_in_is_over(**({"plan_refused": True} if code in _WITHDRAWN else {}))
        return error


# --- the way back from the browser --------------------------------------------
_PAGE = """<!DOCTYPE html><html lang="en"><meta charset="utf-8"><title>Larkyn</title>
<body style="font: 18px/1.5 'Segoe UI', sans-serif; margin: 15vh auto; max-width: 26em; padding: 0 1em">
<h1 style="font-size: 26px">{title}</h1><p>You can close this page and go back to Larkyn.</p>"""


class _Server(ThreadingTCPServer):
    allow_reuse_address = False  # on Windows it would let another program share the port
    daemon_threads = True

    def handle_error(self, *_args) -> None:
        pass  # a browser that hangs up early


class _Callback:
    """Listens on this PC, and only there, until the browser brings the answer."""

    def __init__(self, state: str) -> None:
        answers: queue.Queue[dict] = queue.Queue()

        class Handler(BaseHTTPRequestHandler):
            timeout = 30

            def do_GET(self) -> None:  # noqa: N802
                url = urlsplit(self.path)
                answer = {name: values[0] for name, values in parse_qs(url.query).items()}
                # Anything on this PC can call here. Only OpenAI's answer knows the state.
                ours = url.path == "/auth/callback" and hmac.compare_digest(
                    answer.get("state", "").encode(), state.encode())
                if ours:
                    answers.put(answer)
                self.send_response(200 if ours else 404)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
                if ours:
                    title = "Larkyn wasn’t given access" if "error" in answer else "That’s it"
                    self.wfile.write(_PAGE.format(title=title).encode())

            def log_message(self, *_args) -> None:
                pass  # the address holds the code

        self._answers = answers
        self._server = _Server(("127.0.0.1", 0), Handler)
        self.address = f"http://127.0.0.1:{self._server.server_address[1]}/auth/callback"

    def __enter__(self) -> "_Callback":
        threading.Thread(target=self._server.serve_forever, args=(0.1,), daemon=True).start()
        return self

    def __exit__(self, *_exc) -> None:
        self._server.shutdown()
        self._server.server_close()

    def wait(self, cancel: threading.Event, limit: float) -> dict:
        deadline = time.monotonic() + limit
        while not cancel.is_set():
            try:
                return self._answers.get(timeout=0.1)
            except queue.Empty:
                if time.monotonic() > deadline:
                    raise LLMError("Nobody finished the sign-in to ChatGPT. Try again.") from None
        raise RewriteCancelled
