"""Sign in with ChatGPT and cleanups with it, against a pretend OpenAI: real signatures,
a real page on 127.0.0.1, and a browser that is only a function."""

import base64
import hashlib
import json
import logging
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx2
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from larkyn.accounts import Accounts
from larkyn.config import app_data_dir
from larkyn.core.interfaces import ModelParams, Msg
from larkyn.llm import chatgpt
from larkyn.llm.chatgpt import ChatGPT
from larkyn.llm.errors import LLMError, RewriteCancelled

PARAMS = ModelParams("gpt-6-luna", temperature=0.2)
MESSAGES = [Msg("system", "Clean it up."), Msg("user", "um hi"), Msg("assistant", "Hi."),
            Msg("user", "um so hello")]
KEY, OTHER_KEY = (rsa.generate_private_key(65537, 2048) for _ in range(2))
FULL = chatgpt._SCOPES


def _event(kind, **data):
    return f"event: {kind}\ndata: {json.dumps({'type': kind, **data})}\n\n"


def _answer(*words, last="completed", **response):
    return (_event("response.created", response={"id": "r1"})
            + "".join(_event("response.output_text.delta", delta=word) for word in words)
            + _event(f"response.{last}", response={"id": "r1", **response}))


class OpenAI:
    """Answers like auth.openai.com and api.openai.com."""

    def __init__(self):
        self.asked = []            # (path, body)
        self.token_answer = None   # instead of tokens
        self.api = lambda request, body: httpx2.Response(
            200, text=_answer("Hello", "."), headers={"content-type": "text/event-stream"})
        self.scope = FULL
        self.claims, self.signed_by, self.algorithm = {}, KEY, "RS256"
        self.issued = 0            # access tokens
        self.nonce = self.client_id = self.challenge = None
        self.revoke_status = 200

    def __call__(self, request):
        path = request.url.path
        form = request.headers.get("content-type", "").startswith("application/x-www-form")
        body = ({k: v[0] for k, v in parse_qs(request.content.decode()).items()} if form
                else json.loads(request.content) if request.content else None)
        self.asked.append((path, body))
        if request.url.host == "auth.openai.com":
            assert not (request.headers.get("authorization") or request.url.query)
            return {"/.well-known/jwks.json": self.keys, "/api/accounts/oauth/token": self.tokens,
                    "/api/accounts/oauth/revoke": self.revoke}[path](body)
        assert request.url.host == "api.openai.com"
        assert request.headers["authorization"] == f"Bearer access-{self.issued}"
        assert not {"openai-organization", "openai-project"} & set(request.headers)
        if path == "/v1/models":
            return httpx2.Response(200, json={"models": [
                {"slug": "gpt-6-astra", "display_name": "GPT-6 Astra", "visibility": "list"},
                {"slug": "secret", "display_name": "Secret", "visibility": "hide"},
                {"slug": "gpt-6-luna", "display_name": "GPT-6 Luna", "visibility": "list"}]})
        return self.api(request, body)

    def keys(self, _body):
        public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key()))
        return httpx2.Response(200, json={"keys": [{**public, "kid": "k1", "alg": "RS256",
                                                    "use": "sig"}]})

    def tokens(self, body):
        if self.token_answer is not None:
            return self.token_answer
        if body["grant_type"] == "authorization_code":
            verifier = hashlib.sha256(body["code_verifier"].encode()).digest()
            assert base64.urlsafe_b64encode(verifier).decode().rstrip("=") == self.challenge
            assert body["code"] == "the-code" and body["client_id"] == self.client_id
        self.issued += 1
        now = time.time()
        claims = {"iss": chatgpt.ISSUER, "aud": self.client_id, "sub": "person-1", "iat": now,
                  "exp": now + 3600, "nonce": self.nonce, "email": "someone@example.com",
                  **self.claims}
        key = "a shared secret that is long enough" if self.algorithm == "HS256" else self.signed_by
        return httpx2.Response(200, json={
            "access_token": f"access-{self.issued}", "refresh_token": f"refresh-{self.issued}",
            "id_token": jwt.encode(claims, key, self.algorithm, headers={"kid": "k1"}),
            "token_type": "Bearer", "expires_in": 3600, "scope": self.scope})

    def revoke(self, _body):
        return httpx2.Response(self.revoke_status)

    def paths(self):
        return [path.rsplit("/", 1)[-1] for path, _body in self.asked]


class Browser:
    """Opens the address, lets the user allow it, and goes back to Larkyn."""

    def __init__(self, openai):
        self.openai = openai
        self.questions = []
        self.answer = {}     # changes to what is sent back
        self.before = None   # something else that calls first
        self.page = None

    def __call__(self, url):
        question = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        assert url.startswith("https://auth.openai.com/api/accounts/authorize?")
        self.questions.append(question)
        self.openai.nonce, self.openai.challenge = question["nonce"], question["code_challenge"]
        new = question["client_id"] == "dynamic_agent_client"
        self.openai.client_id = "oaiapp_1" if new else question["client_id"]
        answer = {"code": "the-code", "state": question["state"], "iss": chatgpt.ISSUER,
                  **({"client_id": "oaiapp_1"} if new else {}), **self.answer}
        back = question["redirect_uri"]
        threading.Thread(target=self._go_back, daemon=True, args=(back, {
            name: value for name, value in answer.items() if value is not None})).start()

    def _go_back(self, address, answer):
        if self.before:
            self.before(address)
        with urllib.request.urlopen(f"{address}?{urlencode(answer)}", timeout=5) as reply:
            self.page = reply.read().decode()


@pytest.fixture
def openai():
    return OpenAI()


@pytest.fixture
def browser(openai):
    return Browser(openai)


@pytest.fixture
def make(openai, browser):
    return lambda: ChatGPT(Accounts(), httpx2.MockTransport(openai), browser)


@pytest.fixture
def signed_in(make):
    service = make()
    service.connect()
    return service


def _record():
    return Accounts().get("chatgpt")


def _age(service, seconds):
    """Let the access token be this many seconds from its end."""
    record = _record()
    service._accounts.set("chatgpt", {**record, "expires_at": time.time() + seconds})


# --- signing in -------------------------------------------------------------
def test_the_first_sign_in(make, openai, browser, wait_for):
    service = make()
    assert not service.connected and not service.remembers_account
    service.connect()
    asked, = browser.questions
    assert asked["client_id"] == "dynamic_agent_client" and asked["agent_name_hint"] == "Larkyn"
    assert asked["scope"] == FULL and "chatgpt.tokens.use.direct" in FULL
    assert asked["resource"] == "https://api.openai.com/v1"
    assert asked["code_challenge_method"] == "S256" and asked["response_type"] == "code"
    assert asked["ext_agent_host_id"].startswith("urn:uuid:")
    address = urlsplit(asked["redirect_uri"])
    assert address.hostname == "127.0.0.1" and address.path == "/auth/callback"
    assert not {"prompt", "login_hint", "id_token_hint"} & set(asked)
    path, body = openai.asked[0]
    assert path == "/api/accounts/oauth/token"
    assert body["redirect_uri"] == asked["redirect_uri"] and "client_secret" not in body

    assert service.connected and service.account == "someone@example.com"
    assert make().connected  # also after a restart
    assert _record()["client_id"] == "oaiapp_1" and _record()["subject"] == "person-1"
    wait_for(lambda: browser.page)
    assert "go back to Larkyn" in browser.page and "the-code" not in browser.page
    assert service.first_time() and not service.first_time() and not make().first_time()


def test_signing_in_again_is_for_the_same_account(signed_in, make, browser):
    signed_in.disconnect()
    assert not signed_in.connected and not signed_in.expired and signed_in.account == ""
    assert signed_in.remembers_account and not {"access_token", "refresh_token"} & set(_record())
    browser.answer = {"client_id": None}  # OpenAI may leave it out now
    make().connect()
    first, second = browser.questions
    assert second["client_id"] == "oaiapp_1" and "agent_name_hint" not in second
    assert second["ext_agent_host_id"] == first["ext_agent_host_id"]
    assert second["state"] != first["state"] and second["nonce"] != first["nonce"]


def test_another_account_has_to_be_wanted(signed_in, make, openai, browser):
    signed_in.disconnect()
    openai.claims = {"sub": "person-2"}
    service = make()
    with pytest.raises(LLMError, match="different ChatGPT account"):
        service.connect()
    assert not service.connected and openai.asked[-1][1]["token"] == f"refresh-{openai.issued}"
    service.forget()
    service.connect()
    assert service.connected and browser.questions[-1]["client_id"] == "dynamic_agent_client"
    assert _record()["subject"] == "person-2"


def test_saying_no_in_the_browser(make, openai, browser, wait_for):
    browser.answer = {"error": "access_denied", "code": None}
    service = make()
    with pytest.raises(LLMError, match="wasn't allowed"):
        service.connect()
    assert not service.connected and openai.asked == []
    wait_for(lambda: browser.page)
    assert "wasn’t given access" in browser.page


@pytest.mark.parametrize("answer", [
    {"error": "server_error", "code": None}, {"code": None}, {"client_id": None},
    {"client_id": "dynamic_agent_client"}, {"iss": "https://evil.example.com"}])
def test_an_incomplete_answer_is_not_used(make, openai, browser, answer):
    browser.answer = answer
    service = make()
    with pytest.raises(LLMError, match="didn't work"):
        service.connect()
    assert not service.connected and openai.asked == []


def test_signed_in_but_not_allowed_to_use_the_plan(make, openai, browser):
    openai.scope = "openid profile email offline_access"
    service = make()
    with pytest.raises(LLMError, match="didn't let Larkyn use your plan"):
        service.connect()
    assert not service.connected and "access_token" not in _record()
    assert openai.paths()[-1] == "revoke"  # nothing is left lying around
    openai.scope = FULL
    service.connect()
    assert browser.questions[-1]["prompt"] == "consent"  # or it would repeat the old answer
    assert service.connected and "plan_refused" not in _record()


@pytest.mark.parametrize("claims, options", [
    ({"iss": "https://evil.example.com"}, {}), ({"aud": "oaiapp_other"}, {}),
    ({"exp": time.time() - 4000}, {}), ({"nonce": "old"}, {}), ({"nonce": None}, {}),
    ({}, {"signed_by": OTHER_KEY}), ({}, {"algorithm": "HS256"})])
def test_a_token_that_cant_be_trusted(make, openai, claims, options):
    openai.claims = claims
    for name, value in options.items():
        setattr(openai, name, value)
    service = make()
    with pytest.raises(LLMError, match="didn't work"):
        service.connect()
    assert not service.connected and "access_token" not in _record()
    assert openai.paths()[-1] == "revoke"


def test_a_clock_that_is_a_few_minutes_off_is_fine(make, openai):
    openai.claims = {"iat": time.time() + 200, "exp": time.time() + 3800}
    service = make()
    service.connect()
    assert service.connected


def test_other_programs_cant_finish_the_sign_in(make, browser):
    refused = []

    def intrude(address):
        for query in ("?code=evil&state=guess", "?code=evil", "", "/more?code=evil"):
            try:
                urllib.request.urlopen(address + query, timeout=5)
            except urllib.error.HTTPError as error:
                refused.append(error.code)

    browser.before = intrude
    service = make()
    service.connect()
    assert refused == [404] * 4 and service.connected


def test_giving_up_and_nobody_coming_back(make, monkeypatch):
    service, cancel = make(), threading.Event()
    service._open_browser = lambda url: False
    with pytest.raises(LLMError, match="browser couldn't be opened"):
        service.connect()
    service._open_browser = lambda url: cancel.set()
    with pytest.raises(RewriteCancelled):
        service.connect(cancel=cancel)
    service._open_browser = lambda url: None
    monkeypatch.setattr(chatgpt, "_SIGN_IN_LIMIT_S", 0.2)
    with pytest.raises(LLMError, match="Nobody finished"):
        service.connect()
    assert not service.connected


# --- staying signed in ----------------------------------------------------------
def test_the_token_is_renewed_before_it_ends(signed_in, openai):
    _age(signed_in, 30)
    assert signed_in.rewrite(MESSAGES, PARAMS) == "Hello."
    assert openai.issued == 2
    renewal = openai.asked[-2][1]
    assert renewal == {"grant_type": "refresh_token", "client_id": "oaiapp_1",
                       "refresh_token": "refresh-1", "resource": "https://api.openai.com/v1"}
    assert _record()["refresh_token"] == "refresh-2" and _record()["email"]


def test_it_is_renewed_early_while_the_user_talks(signed_in, openai):
    _age(signed_in, 400)
    signed_in.rewrite(MESSAGES, PARAMS)
    assert openai.issued == 1  # still good for long enough
    signed_in.warm(MESSAGES, PARAMS)
    assert openai.issued == 2


def test_two_at_once_renew_only_once(signed_in, openai):
    _age(signed_in, 0)
    both = [threading.Thread(target=signed_in.rewrite, args=(MESSAGES, PARAMS)) for _ in range(2)]
    for thread in both:
        thread.start()
    for thread in both:
        thread.join()
    assert openai.issued == 2  # a second renewal with the old token would end the sign-in


def test_a_sign_in_that_is_over(signed_in, openai, make, browser):
    _age(signed_in, 0)
    openai.token_answer = httpx2.Response(400, json={"error": "invalid_grant"})
    with pytest.raises(LLMError) as e:
        signed_in.rewrite(MESSAGES, PARAMS)
    assert e.value.kind == "signin" and "sign in again" in e.value.short
    assert not signed_in.connected and signed_in.expired and "refresh_token" not in _record()
    openai.token_answer = None
    signed_in.connect()
    assert signed_in.connected and not signed_in.expired
    assert browser.questions[-1]["login_hint"] == "someone@example.com"


@pytest.mark.parametrize("trouble", [
    httpx2.Response(500), httpx2.Response(200, text="<html>Log in to the hotel WLAN"),
    httpx2.Response(429, json={"error": {"code": "slow_down"}})])
def test_passing_trouble_doesnt_end_the_sign_in(signed_in, openai, trouble):
    _age(signed_in, 0)
    openai.token_answer = trouble
    with pytest.raises(LLMError) as e:
        signed_in.rewrite(MESSAGES, PARAMS)
    assert e.value.kind == "error" and signed_in.connected
    openai.token_answer = None
    assert signed_in.rewrite(MESSAGES, PARAMS) == "Hello."


def test_no_internet_doesnt_end_the_sign_in(signed_in, openai):
    def off(_request):
        raise httpx2.ConnectError("getaddrinfo failed")

    for left in (0, 3000):  # with and without a renewal
        _age(signed_in, left)
        service = ChatGPT(Accounts(), httpx2.MockTransport(off))
        with pytest.raises(LLMError) as e:
            service.rewrite(MESSAGES, PARAMS)
        assert e.value.kind == "error" and e.value.short == "Can't reach ChatGPT"
        assert service.connected


def test_signing_out_tells_openai(signed_in, openai, monkeypatch):
    assert signed_in.disconnect() == ""
    assert openai.asked[-1] == ("/api/accounts/oauth/revoke", {
        "token": "refresh-1", "token_type_hint": "refresh_token", "client_id": "oaiapp_1"})
    monkeypatch.setattr(chatgpt.time, "sleep", lambda _s: None)
    signed_in.connect()
    openai.revoke_status = 503
    assert "remove Larkyn in ChatGPT's settings" in signed_in.disconnect()
    assert not signed_in.connected and "refresh_token" not in _record()


# --- cleanups ---------------------------------------------------------------------
def test_a_request_has_only_what_openai_allows(signed_in, openai, monkeypatch):
    assert signed_in.rewrite(MESSAGES, PARAMS) == "Hello."
    path, body = openai.asked[-1]
    assert path == "/v1/responses"
    assert body == {
        "model": "gpt-6-luna", "instructions": "Clean it up.", "store": False, "stream": True,
        "reasoning": {"effort": "low"},
        "input": [{"role": "user", "content": "um hi"}, {"role": "assistant", "content": "Hi."},
                  {"role": "user", "content": "um so hello"}]}


def test_the_users_own_openai_settings_stay_out_of_it(monkeypatch, make):
    for name in ("OPENAI_ORG_ID", "OPENAI_PROJECT_ID", "OPENAI_API_KEY"):
        monkeypatch.setenv(name, "mine")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.com/v1")
    service = make()
    service.connect()
    assert service.rewrite(MESSAGES, PARAMS) == "Hello."  # the pretend OpenAI checks the headers


def test_a_model_with_a_fixed_effort(signed_in, openai):
    def picky(_request, body):
        if "reasoning" in body:
            return httpx2.Response(400, json={"error": {"param": "reasoning.effort", "message": "no",
                                                        "code": "subscription_sharing_unsupported_capability"}})
        return httpx2.Response(200, text=_answer("Hi."), headers={"content-type": "text/event-stream"})

    openai.api = picky
    for _ in range(2):
        assert signed_in.rewrite(MESSAGES, PARAMS) == "Hi."
    assert openai.paths().count("responses") == 3  # it only had to find out once


@pytest.mark.parametrize("text, short", [
    ("".join(_answer("Hel").splitlines(True)[:6]), "answer was cut off"),
    (_answer("Hel", last="incomplete", incomplete_details={"reason": "max_output_tokens"}),
     "answer was cut off"),
    (_answer("Hel", last="incomplete", incomplete_details={"reason": "content_filter"}), "declined"),
    (_answer("Hel", last="failed", error={"code": "server_error", "message": "x"}), "had a problem"),
    (_answer("Hel", last="failed",
             error={"code": "subscription_sharing_usage_limit_exceeded", "message": "x"}),
     "usage limit reached"),
    (_event("error", code="server_error", message="x"), "had a problem")])
def test_an_answer_that_isnt_complete_is_never_used(signed_in, openai, text, short):
    openai.api = lambda *_: httpx2.Response(200, text=text,
                                            headers={"content-type": "text/event-stream"})
    with pytest.raises(LLMError) as e:
        signed_in.rewrite(MESSAGES, PARAMS)
    assert short in e.value.short


@pytest.mark.parametrize("status, body, kind, short", [
    (429, {"error": {"code": "subscription_sharing_usage_limit_exceeded", "message": "x"}},
     "limit", "ChatGPT: usage limit reached"),
    (403, {"error": {"code": "subscription_sharing_user_not_eligible", "message": "x"}},
     "error", "Your ChatGPT plan can't be used here"),
    (404, {"error": {"code": "model_not_found", "message": "x"}}, "model",
     "ChatGPT doesn't offer this model"),
    (400, {"error": {"code": "invalid_value", "message": "x"}}, "model",
     "ChatGPT refused the request"),
    (503, {"detail": "Later."}, "error", "ChatGPT is too busy right now"),
    (500, {}, "error", "ChatGPT had a problem")])
def test_what_the_user_is_told(signed_in, openai, status, body, kind, short):
    openai.api = lambda *_: httpx2.Response(status, json=body)
    with pytest.raises(LLMError) as e:
        signed_in.rewrite(MESSAGES, PARAMS)
    assert (e.value.kind, e.value.short) == (kind, short) and signed_in.connected
    assert e.value.link == ("https://chatgpt.com/settings/usage" if kind == "limit" else "")


def test_a_token_that_isnt_accepted_is_renewed_once(signed_in, openai):
    real = openai.api
    openai.api = lambda request, body: (
        real(request, body) if openai.issued > 1 else httpx2.Response(401, json={
            "error": {"code": "invalid_api_key", "message": "x"}}))
    assert signed_in.rewrite(MESSAGES, PARAMS) == "Hello." and openai.issued == 2
    openai.api = lambda *_: httpx2.Response(401, json={"error": {"code": "invalid_api_key",
                                                                 "message": "x"}})
    with pytest.raises(LLMError) as e:
        signed_in.rewrite(MESSAGES, PARAMS)
    assert e.value.kind == "signin" and openai.issued == 3 and signed_in.expired


def test_permission_taken_back_in_chatgpts_settings(signed_in, openai, browser):
    openai.api = lambda *_: httpx2.Response(403, json={"error": {
        "code": "chatpass_v2_scope_not_authorized", "message": "x"}})
    with pytest.raises(LLMError) as e:
        signed_in.rewrite(MESSAGES, PARAMS)
    assert e.value.kind == "signin" and signed_in.expired
    signed_in.connect()
    assert browser.questions[-1]["prompt"] == "consent"


def test_cancelling_a_cleanup(signed_in, openai):
    cancel = threading.Event()
    cancel.set()
    signed_in.warm(MESSAGES, PARAMS)
    with pytest.raises(RewriteCancelled):
        signed_in.rewrite(MESSAGES, PARAMS, cancel)
    signed_in.warm(MESSAGES, PARAMS)  # that closed the connection, so it's opened again
    assert openai.paths().count("models") == 2


def test_models_to_choose_from(signed_in):
    assert signed_in.models() == [("gpt-6-astra", "GPT-6 Astra"), ("gpt-6-luna", "GPT-6 Luna")]


def test_talking_opens_a_connection_only_if_there_is_none(signed_in, openai):
    signed_in.warm(MESSAGES, PARAMS)
    signed_in.warm(MESSAGES, PARAMS)
    assert openai.paths().count("models") == 1
    signed_in._used -= 1000
    signed_in.warm(MESSAGES, PARAMS)
    assert openai.paths().count("models") == 2


def test_nothing_is_asked_without_a_sign_in(make, openai):
    service = make()
    for use in (lambda: service.rewrite(MESSAGES, PARAMS), service.models,
                lambda: service.warm(MESSAGES, PARAMS)):
        with pytest.raises(LLMError) as e:
            use()
        assert e.value.kind == "signin"
    assert openai.asked == []


def test_no_secret_and_no_words_in_the_log_or_in_the_file(make, openai, caplog):
    caplog.set_level(logging.DEBUG)
    service = make()
    service.connect()
    _age(service, 0)
    service.rewrite(MESSAGES, PARAMS)
    openai.api = lambda *_: httpx2.Response(500, json={"error": {"message": "um so hello"}})
    with pytest.raises(LLMError):
        service.rewrite(MESSAGES, PARAMS)
    raw = (app_data_dir() / "accounts.dat").read_bytes()
    ours = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("larkyn"))
    for secret in ("access-", "refresh-", "the-code", "someone@", "um so hello", openai.nonce):
        assert secret not in ours and secret.encode() not in raw
