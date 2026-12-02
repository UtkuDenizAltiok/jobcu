"""Signing in with ChatGPT (ai/chatgpt_account.py) against a fictional OpenAI sign-in service
with its own signing key: no real account, token or network."""

import base64
import hashlib
import json
import os
import time
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from jobcu.ai import chatgpt_account
from jobcu.ai.base import AIAuthError, AIConnectionError, AIUnavailable
from jobcu.ai.chatgpt_account import (
    AUTHORIZE_URL,
    ENDED,
    ISSUER,
    JWKS_URL,
    MSG_PLAN_NOT_ALLOWED,
    MSG_SIGN_IN,
    MSG_SIGN_IN_AGAIN,
    NEW_REGISTRATION,
    PLAN_SCOPE,
    RESOURCE,
    REVOKE_URL,
    SCOPES,
    TOKEN_URL,
    ChatGPTAccount,
)

SIGNING_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
UNPUBLISHED_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = "fictional-signing-key"


class Clock:
    def __init__(self) -> None:
        self.value = time.time()

    def __call__(self) -> float:
        return self.value


class FictionalOpenAI:
    """OpenAI's sign-in service as Jobcu meets it: it registers Jobcu, exchanges a code for
    tokens, renews and revokes them, and signs ID tokens with its published key."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, dict]] = []
        self.subject, self.email = "user-fictional-1", "alex@example.com"
        self.issued = iter(f"oaiapp_fictional{number}" for number in range(1, 100))
        self.nonce = ""  # the nonce of the sign-in being answered
        self.scope: str | None = " ".join(SCOPES)
        self.id_token_changes: dict = {}
        self.earliest_refresh_at: str | None = None
        self.token_error: tuple[int, str] | None = None
        self.unreachable = False
        self.revoke_statuses: list[int] = []
        self.generation = 0

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handle))

    def id_token(self, client_id: str, *, key=SIGNING_KEY, kid=KID, algorithm="RS256",
                 **changes) -> str:
        now = int(time.time())
        claims = {"iss": ISSUER, "aud": client_id, "sub": self.subject, "email": self.email,
                  "iat": now, "exp": now + 3600, "nonce": self.nonce, "sid": "session-fictional",
                  **changes}
        return jwt.encode(claims, key, algorithm=algorithm, headers={"kid": kid})

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.unreachable:
            raise httpx.ConnectError("Fictional network failure", request=request)
        url = str(request.url)
        if url == JWKS_URL:
            published = RSAAlgorithm.to_jwk(SIGNING_KEY.public_key(), as_dict=True)
            return httpx.Response(200, json={"keys": [
                {"kty": "EC", "kid": "fictional-other-kind"},
                {**published, "kid": KID, "alg": "RS256", "use": "sig"}]})
        form = {name: values[0] for name, values in parse_qs(request.content.decode()).items()}
        self.requests.append((url, form))
        if url == REVOKE_URL:
            return httpx.Response(self.revoke_statuses.pop(0) if self.revoke_statuses else 200)
        assert url == TOKEN_URL
        if self.token_error:
            status, code = self.token_error
            return httpx.Response(status, json={"error": code})
        self.generation += 1
        answer = {"access_token": f"access-{self.generation}",
                  "refresh_token": f"refresh-{self.generation}", "token_type": "Bearer",
                  "expires_in": 3600}
        if self.scope is not None:
            answer["scope"] = self.scope
        if self.earliest_refresh_at:
            answer["earliest_refresh_at"] = self.earliest_refresh_at
        if form["grant_type"] == "authorization_code":
            answer["id_token"] = self.id_token(form["client_id"], **self.id_token_changes)
        return httpx.Response(200, json=answer)


@pytest.fixture(autouse=True)
def nothing_left_from_other_tests(monkeypatch):
    monkeypatch.setattr(chatgpt_account, "_attempts", {})
    monkeypatch.setattr(chatgpt_account, "_keys", {})
    monkeypatch.setattr(chatgpt_account, "_last_result", None)


@pytest.fixture
def service():
    return FictionalOpenAI()


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def account(service, clock):
    sleeps: list[float] = []
    account = ChatGPTAccount(http=service.client(), now=clock, sleep=sleeps.append)
    account.sleeps = sleeps
    return account


def asked_for(url: str) -> dict:
    return {name: values[0] for name, values in parse_qs(urlparse(url).query).items()}


def sign_in(account, service, *, start=None, **answer):
    """Start a sign-in, then come back the way OpenAI sends the browser back."""
    asked = asked_for(account.start_sign_in(8765, **(start or {})))
    service.nonce = asked["nonce"]
    back = {"state": asked["state"], "code": "code-fictional"}
    if asked["client_id"] == NEW_REGISTRATION:
        back["client_id"] = next(service.issued)
    back.update(answer)
    return account.finish_sign_in({k: v for k, v in back.items() if v is not None}), asked


def saved(account) -> dict:
    return json.loads(account.path.read_text(encoding="utf-8"))


def registration(account) -> dict:
    data = saved(account)
    return next(item for item in data["registrations"] if item["client_id"] == data["active"])


def test_a_first_sign_in_registers_jobcu_and_keeps_this_computers_host_id(account):
    url = account.start_sign_in(8765)
    asked = asked_for(url)
    assert url.startswith(AUTHORIZE_URL + "?") and "scope=openid%20profile%20" in url
    assert asked["client_id"] == NEW_REGISTRATION and asked["agent_name_hint"] == "Jobcu"
    assert asked["ext_agent_host_id"].startswith("urn:uuid:")
    assert asked["redirect_uri"] == "http://127.0.0.1:8765/auth/callback"
    assert asked["scope"].split() == list(SCOPES) and asked["resource"] == RESOURCE
    assert asked["response_type"] == "code" and asked["code_challenge_method"] == "S256"
    assert not {"id_token_hint", "login_hint", "prompt"} & asked.keys()
    again = asked_for(account.start_sign_in(8765))
    assert again["ext_agent_host_id"] == asked["ext_agent_host_id"]  # this computer's, kept
    for proof in ("state", "nonce", "code_challenge"):
        assert again[proof] != asked[proof]  # each attempt has its own


def test_a_sign_in_is_saved_once_its_id_token_proves_who_signed_in(account, service):
    result, asked = sign_in(account, service)
    assert result.ok and result.message == ("Signed in as alex@example.com. Jobcu now uses your "
                                            "ChatGPT plan.")
    url, form = service.requests[0]
    assert url == TOKEN_URL and form["grant_type"] == "authorization_code"
    assert form["client_id"] == "oaiapp_fictional1" and form["code"] == "code-fictional"
    assert form["redirect_uri"] == asked["redirect_uri"] and form["resource"] == RESOURCE
    digest = hashlib.sha256(form["code_verifier"].encode()).digest()
    assert base64.urlsafe_b64encode(digest).rstrip(b"=").decode() == asked["code_challenge"]
    status = account.status()
    assert status["signed_in"] and status["plan_allowed"] and status["welcome"]
    assert status["email"] == "alex@example.com" and status["active"] == "oaiapp_fictional1"
    assert status["accounts"] == [{"id": "oaiapp_fictional1", "email": "alex@example.com",
                                   "signed_in": True}]
    assert status["last_result"] == {"ok": True, "message": result.message}
    assert not any(token in json.dumps(status) for token in ("access-1", "refresh-1", "eyJ"))
    record = registration(account)
    assert record["subject"] == "user-fictional-1" and record["issuer"] == ISSUER
    assert record["ext_agent_host_id"] == saved(account)["host_id"]
    assert PLAN_SCOPE in record["scopes"]
    assert asked["nonce"] not in account.path.read_text()  # attempt secrets are never saved
    if os.name == "posix":
        assert account.path.stat().st_mode & 0o777 == 0o600
    assert account.access_token() == "access-1"
    assert len(service.requests) == 1  # a fresh token is not renewed


def test_a_later_sign_in_continues_the_registration_and_names_the_account(account, service):
    sign_in(account, service)
    asked = asked_for(account.start_sign_in(8765))
    assert asked["client_id"] == "oaiapp_fictional1" and "agent_name_hint" not in asked
    assert asked["id_token_hint"] == registration(account)["id_token"]
    assert asked["login_hint"] == "alex@example.com" and "prompt" not in asked
    assert asked_for(account.start_sign_in(8765, allow_plan=True))["prompt"] == "consent"


@pytest.mark.parametrize("changes", [
    {"nonce": "another-attempts-nonce"},
    {"aud": "oaiapp_someone_else"},
    {"iss": "https://issuer.example"},
    {"exp": 1_700_000_000},
    {"sub": " "},
    {"sid": ""},
    {"key": UNPUBLISHED_KEY},
    {"kid": "fictional-unknown-key"},
    {"key": "fictional-shared-secret-" * 3, "algorithm": "HS256"},
], ids=["nonce", "audience", "issuer", "expired", "subject", "session", "signature", "key-id",
        "algorithm"])
def test_an_id_token_that_does_not_hold_saves_no_sign_in(account, service, changes):
    service.id_token_changes = changes
    result, _ = sign_in(account, service)
    assert not result.ok and "couldn't confirm this sign-in" in result.message
    assert not account.status()["signed_in"] and account.status()["accounts"] == []
    assert "access-1" not in account.path.read_text()
    # The registration OpenAI issued is continued next time, not made again.
    asked = asked_for(account.start_sign_in(8765))
    assert asked["client_id"] == "oaiapp_fictional1" and "agent_name_hint" not in asked


def test_answers_that_are_not_for_a_waiting_sign_in_change_nothing(account, service, clock):
    assert "expired or was already used" in account.finish_sign_in(
        {"state": "never-started", "code": "code-fictional"}).message
    asked = asked_for(account.start_sign_in(8765))
    denied = account.finish_sign_in({"state": asked["state"], "error": "access_denied"})
    assert not denied.ok and "didn't allow Jobcu" in denied.message
    result, asked = sign_in(account, service)
    replayed = account.finish_sign_in({"state": asked["state"], "code": "code-fictional"})
    assert result.ok and not replayed.ok  # each attempt is used once
    asked = asked_for(account.start_sign_in(8765))
    clock.value += 16 * 60
    late = account.finish_sign_in({"state": asked["state"], "code": "code-fictional"})
    assert "expired" in late.message
    assert [form["grant_type"] for _, form in service.requests] == ["authorization_code"]


def test_openai_must_name_the_registration_it_made_and_keep_to_it(account, service):
    unnamed, _ = sign_in(account, service, client_id=None)
    assert not unnamed.ok and "didn't finish registering" in unnamed.message
    assert sign_in(account, service)[0].ok
    other, _ = sign_in(account, service, client_id="oaiapp_fictional9")
    assert not other.ok and "different Jobcu registration" in other.message
    assert registration(account)["refresh_token"] == "refresh-1"


def test_a_sign_in_without_permission_for_the_plan_is_kept_but_never_used(account, service):
    service.scope = "openid profile email offline_access resource.invoke"
    result, _ = sign_in(account, service)
    assert not result.ok and "wasn't allowed to use your ChatGPT plan" in result.message
    status = account.status()
    assert status["signed_in"] and not status["plan_allowed"] and not status["welcome"]
    assert account.problem() == MSG_PLAN_NOT_ALLOWED
    with pytest.raises(AIAuthError, match="isn't allowed to use your ChatGPT plan"):
        account.access_token()


def test_an_answer_without_a_scope_has_the_scopes_jobcu_asked_for(account, service):
    service.scope = None  # OAuth leaves the scope out when it is the one requested
    assert sign_in(account, service)[0].ok and account.problem() is None


def test_the_access_token_is_renewed_shortly_before_it_ends_with_a_new_refresh_token(
        account, service, clock):
    sign_in(account, service)
    clock.value += 3600 - 301
    assert account.access_token() == "access-1"  # not yet
    clock.value += 2  # now within five minutes of its end
    assert account.access_token() == "access-2"
    url, form = service.requests[-1]
    assert url == TOKEN_URL and form == {
        "grant_type": "refresh_token", "client_id": "oaiapp_fictional1",
        "refresh_token": "refresh-1", "resource": RESOURCE}
    assert registration(account)["refresh_token"] == "refresh-2"  # each one is used once
    assert account.access_token() == "access-2" and len(service.requests) == 2


def test_a_token_is_renewed_no_earlier_than_openai_allows_unless_it_is_ending(
        account, service, clock):
    service.earliest_refresh_at = datetime.fromtimestamp(
        clock.value + 3500, UTC).isoformat().replace("+00:00", "Z")
    sign_in(account, service)
    clock.value += 3400  # within five minutes of the end, but before OpenAI's earliest time
    assert account.access_token() == "access-1"
    clock.value += 197  # three seconds before the end
    assert account.access_token() == "access-2"


@pytest.mark.parametrize("code", sorted(ENDED))
def test_a_sign_in_openai_ended_asks_the_person_to_sign_in_again(account, service, clock, code):
    sign_in(account, service)
    service.token_error = (400, code)
    clock.value += 3600
    with pytest.raises(AIAuthError) as caught:
        account.access_token()
    assert caught.value.message == MSG_SIGN_IN_AGAIN
    record = registration(account)
    assert record["access_token"] is None and record["refresh_token"] is None
    assert account.problem() == MSG_SIGN_IN
    assert account.status()["accounts"] == [{"id": "oaiapp_fictional1",
                                             "email": "alex@example.com", "signed_in": False}]


def test_a_registration_openai_no_longer_knows_is_retired_and_jobcu_registers_again(
        account, service, clock):
    sign_in(account, service)
    service.token_error = (401, "invalid_client")
    clock.value += 3600
    with pytest.raises(AIAuthError):
        account.access_token()
    assert account.status()["accounts"] == [] and account.problem() == MSG_SIGN_IN
    asked = asked_for(account.start_sign_in(8765))
    assert asked["client_id"] == NEW_REGISTRATION and asked["agent_name_hint"] == "Jobcu"


@pytest.mark.parametrize("status", [429, 503])
def test_a_busy_sign_in_service_keeps_the_sign_in_for_the_next_try(
        account, service, clock, status):
    sign_in(account, service)
    service.token_error = (status, "temporarily_unavailable")
    clock.value += 3600
    with pytest.raises(AIUnavailable):
        account.access_token()
    assert registration(account)["refresh_token"] == "refresh-1"
    service.token_error = None
    assert account.access_token() == "access-2"


def test_an_unreachable_sign_in_service_stops_before_any_ai_request(account, service, clock):
    sign_in(account, service)
    service.unreachable = True
    clock.value += 3600
    with pytest.raises(AIConnectionError) as caught:
        account.access_token()
    assert caught.value.request_sent is False
    assert registration(account)["refresh_token"] == "refresh-1"


def test_a_token_refused_before_its_end_is_renewed_once_for_all_requests(account, service):
    sign_in(account, service)
    assert account.renew_refused("access-1") == "access-2"
    # Another request refused with the same old token finds the renewed one.
    assert account.renew_refused("access-1") == "access-2"
    assert [form["grant_type"] for _, form in service.requests] == [
        "authorization_code", "refresh_token"]


def test_signing_out_ends_jobcus_access_at_openai_then_forgets_the_tokens(account, service):
    sign_in(account, service)
    host = saved(account)["host_id"]
    assert account.sign_out() == "Signed out. Jobcu no longer uses your ChatGPT plan."
    url, form = service.requests[-1]
    assert url == REVOKE_URL and form == {"token": "refresh-1", "token_type_hint": "refresh_token",
                                          "client_id": "oaiapp_fictional1"}
    record = registration(account)
    assert all(record[name] is None for name in ("access_token", "refresh_token", "id_token"))
    assert saved(account)["host_id"] == host and account.problem() == MSG_SIGN_IN
    asked = asked_for(account.start_sign_in(8765))  # the registration is continued
    assert asked["client_id"] == "oaiapp_fictional1" and "id_token_hint" not in asked
    assert asked["login_hint"] == "alex@example.com"
    assert account.sign_out() == "You're signed out of ChatGPT in Jobcu."
    assert len(service.requests) == 2  # nothing to end twice


@pytest.mark.parametrize(("answers", "sleeps"), [([503, 503, 503], [1, 2]), ([400], [])])
def test_a_sign_out_openai_does_not_confirm_still_forgets_the_tokens_and_says_so(
        account, service, answers, sleeps):
    sign_in(account, service)
    service.revoke_statuses = list(answers)
    assert "didn't confirm" in account.sign_out()
    assert account.sleeps == sleeps
    assert registration(account)["refresh_token"] is None


def test_the_note_about_plan_use_is_shown_once_for_each_account(account, service):
    sign_in(account, service)
    assert account.status()["welcome"]
    account.welcome_seen()
    assert not account.status()["welcome"]
    assert sign_in(account, service)[0].ok and not account.status()["welcome"]


def test_another_account_is_added_beside_the_first_and_either_can_be_chosen(account, service):
    sign_in(account, service)
    service.subject, service.email = "user-fictional-2", "sam@example.com"
    result, asked = sign_in(account, service, start={"another": True})
    assert result.ok and asked["client_id"] == NEW_REGISTRATION and "login_hint" not in asked
    status = account.status()
    assert [item["email"] for item in status["accounts"]] == ["alex@example.com",
                                                              "sam@example.com"]
    assert status["active"] == "oaiapp_fictional2"
    service.subject, service.email = "user-fictional-1", "alex@example.com"
    result, asked = sign_in(account, service, start={"client_id": "oaiapp_fictional1"})
    assert result.ok and asked["login_hint"] == "alex@example.com"
    assert account.status()["active"] == "oaiapp_fictional1"


def test_a_different_account_when_signing_in_again_changes_nothing(account, service):
    sign_in(account, service)
    before = account.path.read_text()
    service.subject = "user-fictional-2"
    result, _ = sign_in(account, service)
    assert not result.ok and "different ChatGPT account" in result.message
    assert account.path.read_text() == before
    url, form = service.requests[-1]  # the unsaved access is ended at OpenAI
    assert url == REVOKE_URL and form["token"] == "refresh-2"


def test_the_same_account_through_a_second_registration_is_listed_once(account, service):
    sign_in(account, service)
    result, asked = sign_in(account, service, start={"another": True})
    assert result.ok and asked["client_id"] == NEW_REGISTRATION
    assert [item["id"] for item in account.status()["accounts"]] == ["oaiapp_fictional2"]
    url, form = service.requests[-1]
    assert url == REVOKE_URL and form["token"] == "refresh-1"
    assert form["client_id"] == "oaiapp_fictional1"


def test_a_damaged_sign_in_file_reads_as_signed_out_and_is_set_aside(account):
    account.path.write_text("{not json", encoding="utf-8")
    assert not account.status()["signed_in"] and account.problem() == MSG_SIGN_IN
    account.start_sign_in(8765)
    assert account.path.with_name("chatgpt.json.damaged").read_text() == "{not json"
    assert saved(account)["registrations"] == []
