"""What the cloud services for AI cleanup have in common.

The words of a dictation go to a service only if the user has connected it and chosen
it for that writing style. The recording itself never leaves this PC.

The services' own libraries are only loaded when one of them is used, so Larkyn starts
just as fast for everybody else.
"""

from __future__ import annotations

import logging
import threading
import time
from abc import abstractmethod

from larkyn.accounts import Accounts
from larkyn.core.interfaces import LLMProvider, ModelParams, Msg
from larkyn.llm.errors import LLMError

log = logging.getLogger("larkyn.llm")

# Opening a connection takes about a quarter of a second, so one is kept for the next
# dictation. Google closes an unused one after four minutes, the others after six.
KEEP_OPEN_S = 200


class CloudService(LLMProvider):
    key = ""            # in config.json and in the history
    name = ""           # "ChatGPT"
    company = ""        # who gets to see the words
    default_model = ""
    usage_url = ""      # where the user can see what is left of the plan

    @property
    @abstractmethod
    def connected(self) -> bool:
        """Has the user signed in or given a key?"""

    @property
    def expired(self) -> bool:
        """It was connected until the service asked for a new sign-in."""
        return False

    @property
    def account(self) -> str:
        """Whose plan is used, if the service tells: an email address."""
        return ""

    @abstractmethod
    def connect(self, secret: str = "", cancel: threading.Event | None = None) -> None:
        """Sign in, or check an API key and keep it. Blocks. Raises LLMError with the
        reason if that fails, and RewriteCancelled if the user gave up."""

    @abstractmethod
    def disconnect(self) -> str:
        """Forget the sign-in. Blocks. Returns what the user still has to know, if
        anything."""

    @abstractmethod
    def models(self) -> list[tuple[str, str]]:
        """(id, name) of the models to choose from. Blocks."""

    # --- what can go wrong --------------------------------------------------
    def wants_sign_in(self) -> LLMError:
        return LLMError(f"{self.name} needs you to sign in again, under Cloud AI.",
                        kind="signin", short=f"{self.name} needs you to sign in again")

    def used_up(self) -> LLMError:
        return LLMError(f"{self.name}: usage limit reached. The usage page shows when you "
                        "can go on.", kind="limit", short=f"{self.name}: usage limit reached",
                        link=self.usage_url)

    def explain(self, exc: Exception) -> LLMError:
        """An error in the user's words. The libraries of OpenAI and Anthropic name and
        number theirs alike."""
        status, kind = getattr(exc, "status_code", None), type(exc).__name__
        log.warning("%s: %s, HTTP %s, code %s, request %s", self.name, kind, status,
                    getattr(exc, "code", None) or getattr(exc, "type", None),
                    getattr(exc, "request_id", None))
        if "Timeout" in kind:
            return LLMError(f"{self.name} took too long to respond.", kind="slow",
                            short="Cleanup took too long")
        if status is None:
            return LLMError(f"Can't reach {self.name}. Check your internet connection.",
                            short=f"Can't reach {self.name}")
        if status == 401:
            return self.wants_sign_in()
        if status in (402, 429):
            return self.used_up()
        if status == 404:
            return self.no_such_model()
        if status == 400:  # what is asked is always the same, except for the model
            return LLMError(f"{self.name} refused the request. Another model may work: choose "
                            "one under Cloud AI.", kind="model",
                            short=f"{self.name} refused the request")
        if status in (503, 529):
            return LLMError(f"{self.name} is too busy right now. Try again.",
                            short=f"{self.name} is too busy right now")
        return LLMError(f"{self.name} had a problem (HTTP {status}). Try again.",
                        short=f"{self.name} had a problem")

    def no_such_model(self) -> LLMError:
        return LLMError(f"{self.name} doesn't offer this model to you. Choose another one under "
                        "Cloud AI.", kind="model", short=f"{self.name} doesn't offer this model")

    def declined(self) -> LLMError:
        return LLMError(f"{self.name} declined to clean this up.",
                        short=f"{self.name} declined to clean this up")

    def cut_off(self) -> LLMError:
        return LLMError(f"{self.name}'s answer was cut off.",
                        short=f"{self.name}'s answer was cut off")


def http_client(transport=None):
    """A client that holds on to its connection. ``transport`` is for tests."""
    import httpx2

    return httpx2.Client(transport=transport, timeout=httpx2.Timeout(120, connect=5),
                         limits=httpx2.Limits(keepalive_expiry=KEEP_OPEN_S))


class KeyService(CloudService):
    """A service that is used with an API key."""

    def __init__(self, accounts: Accounts, transport=None) -> None:
        self._accounts = accounts
        self._transport = transport
        self._lock = threading.Lock()
        self._client = None
        self._client_key = ""
        self._used = float("-inf")  # when it was last asked something

    @abstractmethod
    def _make_client(self, key: str):
        """The service's own client library, set up with a key."""

    @abstractmethod
    def _list(self, client) -> list[tuple[str, str]]:
        """The models a key can use. Costs nothing, and fails if the key is wrong."""

    @property
    def connected(self) -> bool:
        return bool(self._accounts.get(self.key).get("key"))

    def connect(self, secret: str = "", cancel: threading.Event | None = None) -> None:
        secret = "".join(secret.split())  # copying can bring a line break along
        if not secret or not secret.isascii():
            raise LLMError("Paste the API key first." if not secret else
                           "That doesn't look like an API key.")
        client = self._make_client(secret)
        try:
            self._list(client)
        except LLMError as exc:
            if exc.kind != "signin":
                raise
            raise LLMError(f"{self.name} didn't accept this API key. Copy it again, or create a "
                           "new one.") from exc
        self._accounts.set(self.key, {"key": secret})
        with self._lock:
            self._client, self._client_key, self._used = client, secret, time.monotonic()

    def disconnect(self) -> str:
        self._accounts.set(self.key, {})
        with self._lock:
            self._client, self._client_key = None, ""
        return ""

    def wants_sign_in(self) -> LLMError:
        return LLMError(f"{self.name} didn't accept the API key. Check it under Cloud AI.",
                        kind="signin", short=f"{self.name} didn't accept the API key")

    def _get_client(self):
        key = self._accounts.get(self.key).get("key")
        if not key:
            raise self.wants_sign_in()
        with self._lock:
            if self._client is None or key != self._client_key:
                self._client, self._client_key = self._make_client(key), key
            return self._client

    def models(self) -> list[tuple[str, str]]:
        found = self._list(self._get_client())
        self._used = time.monotonic()
        return found

    def warm(self, messages: list[Msg], params: ModelParams) -> None:
        """Have a connection open by the time the user stops talking."""
        if time.monotonic() - self._used > KEEP_OPEN_S:
            self.models()
