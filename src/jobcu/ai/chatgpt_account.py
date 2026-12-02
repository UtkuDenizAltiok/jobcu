"""Sign in with ChatGPT: Jobcu's AI requests use the person's own ChatGPT plan, not a paid key.

OpenAI's flow for open-source apps that run on the person's own computer ("ChatGPT plan usage",
developers.openai.com/siwc, read 2026-12-02):

- The person signs in through their browser and approves Jobcu once. On that first sign-in Jobcu
  registers itself for their ChatGPT account (`dynamic_agent_client`, named "Jobcu"); OpenAI
  issues it a client ID, which every later sign-in to that account reuses. There is no client
  secret and no partner key. Each computer has its own lasting host ID.
- A fresh state, nonce and PKCE verifier protect each attempt. The ID token is checked against
  OpenAI's published signing keys before anything is saved, and the plan is used only when the
  granted scopes include `chatgpt.tokens.use.direct`.
- Tokens stay in the data folder, readable only by this user account; they are never logged or
  put in a web address. An access token lasts an hour and is renewed shortly before it ends.
  Every renewal replaces the refresh token, so renewals take turns, also between processes (the
  comparison tool can run beside Jobcu).
- Signing out ends the renewable session at OpenAI, then clears the tokens. The client ID and
  the host ID stay for the next sign-in.
"""

import base64
import hashlib
import json
import logging
import os
import secrets
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote, urlencode

import httpx
import jwt

from jobcu.ai.base import AIAuthError, AIConnectionError, AIUnavailable
from jobcu.paths import ensure_data_dir

if os.name == "nt":
    import msvcrt
else:
    import fcntl

log = logging.getLogger(__name__)

ISSUER = "https://auth.openai.com"
# From OpenAI's discovery document, ISSUER/.well-known/openid-configuration (read 2026-12-02).
AUTHORIZE_URL = f"{ISSUER}/api/accounts/authorize"
TOKEN_URL = f"{ISSUER}/api/accounts/oauth/token"
REVOKE_URL = f"{ISSUER}/api/accounts/oauth/revoke"
JWKS_URL = f"{ISSUER}/.well-known/jwks.json"
RESOURCE = "https://api.openai.com/v1"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
SCOPES = ("openid", "profile", "email", "offline_access", "resource.invoke", PLAN_SCOPE)
NEW_REGISTRATION = "dynamic_agent_client"
APP_NAME = "Jobcu"  # the name OpenAI shows when the person approves Jobcu
CALLBACK_PATH = "/auth/callback"
USAGE_PAGE = "https://chatgpt.com/settings/usage"
# OpenAI's own help on using a ChatGPT plan in other apps ("Learn more" in OpenAI's guidelines).
HELP_PAGE = ("https://help.openai.com/en/articles/"
             "20001542-using-your-chatgpt-plan-in-other-apps-and-sites")
FILENAME = "chatgpt.json"
LOCK_FILENAME = "chatgpt.lock"

ATTEMPT_SECONDS = 15 * 60  # how long a started sign-in waits for the browser to come back
RENEW_BEFORE = 300  # an access token is renewed this many seconds before it ends
CLOCK_SKEW = 5
DEFAULT_LIFETIME = 3600  # access tokens last an hour (Token reference)
HTTP_TIMEOUT = 30.0
REVOKE_TRIES = 3

# Renewal answers after which the refresh token can never work again (Errors and recovery).
ENDED = frozenset({"invalid_grant", "invalid_refresh_token", "token_expired",
                   "refresh_token_expired", "refresh_token_invalidated", "refresh_token_reused"})

MSG_SIGN_IN = "Please sign in with ChatGPT in Settings first."
MSG_SIGN_IN_AGAIN = ("Your ChatGPT sign-in has ended. Please choose \"Continue with ChatGPT\" in "
                     "Settings to sign in again.")
MSG_PLAN_NOT_ALLOWED = ("Jobcu isn't allowed to use your ChatGPT plan yet. In Settings, choose "
                        "\"Allow ChatGPT plan use\" and approve it on OpenAI's page.")
MSG_RENEW_FAILED = ("Jobcu couldn't reach OpenAI to renew your ChatGPT sign-in. Check your "
                    "internet connection.")
MSG_RENEW_UNAVAILABLE = ("OpenAI couldn't renew your ChatGPT sign-in just now. Jobcu tries again "
                         "shortly.")


@dataclass
class SignInResult:
    ok: bool
    message: str


@dataclass
class _Attempt:
    """One sign-in started in the browser, until OpenAI sends the person back."""

    state: str
    nonce: str
    verifier: str
    client_id: str  # NEW_REGISTRATION, or the saved registration signed in to again
    redirect_uri: str
    started: float
    subject: str | None  # the saved account's identity, which the new sign-in must match


class _OAuthError(Exception):
    """OpenAI's sign-in service refused, with its OAuth error code."""

    def __init__(self, code: str, status: int) -> None:
        super().__init__(f"{status} {code}")
        self.code = code
        self.status = status


# Attempts live in this process only: a sign-in started before a restart is simply started again.
_attempts: dict[str, _Attempt] = {}
_attempts_lock = threading.Lock()
_last_result: tuple[float, SignInResult] | None = None
# OpenAI's signing keys by key ID, fetched again when a token names a key not seen yet.
_keys: dict[str, object] = {}
_keys_lock = threading.Lock()
# Threads take turns here; the lock file makes processes take turns too.
_thread_lock = threading.Lock()


class ChatGPTAccount:
    """The ChatGPT sign-ins saved on this computer (each registration with its own tokens) and
    this computer's host ID. One registration is active: the one Jobcu's requests use."""

    def __init__(self, folder: Path | None = None, *, http: httpx.Client | None = None,
                 now: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self._folder = folder
        self._http = http  # tests pass a client with a fictional OpenAI
        self._now = now
        self._sleep = sleep

    @property
    def path(self) -> Path:
        return (self._folder if self._folder is not None else ensure_data_dir()) / FILENAME

    # -- what the settings page and the AI client need -------------------------------------

    def status(self) -> dict:
        """What the settings page shows. Never a token."""
        data = self._read()
        record = _active(data)
        result = _last_result if _last_result and self._now() - _last_result[0] < 600 else None
        return {
            "signed_in": bool(record and record.get("refresh_token")),
            "email": (record or {}).get("email") or None,
            "plan_allowed": _problem(record) is None,
            "accounts": [{"id": item["client_id"], "email": item.get("email") or "",
                          "signed_in": bool(item.get("refresh_token"))}
                         for item in data["registrations"]
                         if item.get("subject") and not item.get("retired")],
            "active": (record or {}).get("client_id"),
            "welcome": bool(data.get("welcome")),
            "usage_page": USAGE_PAGE,
            "help_page": HELP_PAGE,
            "last_result": None if result is None else {"ok": result[1].ok,
                                                         "message": result[1].message},
        }

    def problem(self) -> str | None:
        """What the person still has to do before Jobcu can use their plan, or None."""
        return _problem(_active(self._read()))

    def access_token(self) -> str:
        """A valid access token of the active sign-in, renewed shortly before it ends. The
        OpenAI library asks for it before every request."""
        record = _active(self._read())
        if _problem(record) is None and not _needs_renewal(record, self._now()):
            return record["access_token"]
        with self._lock():
            data = self._load()
            record = _active(data)
            problem = _problem(record)
            if problem:
                raise AIAuthError(problem)
            if not _needs_renewal(record, self._now()):
                return record["access_token"]  # renewed meanwhile by another request
            return self._renew(data, record)

    def renew_refused(self, refused: str) -> str:
        """OpenAI refused this access token before its end (signed out elsewhere, or renewed by
        another process): a renewed one, or AIAuthError when the sign-in has ended."""
        with self._lock():
            data = self._load()
            record = _active(data)
            problem = _problem(record)
            if problem:
                raise AIAuthError(problem)
            if record["access_token"] != refused:
                return record["access_token"]  # another request renewed it already
            return self._renew(data, record)

    # -- signing in --------------------------------------------------------------------------

    def start_sign_in(self, port: int, *, client_id: str | None = None, another: bool = False,
                      allow_plan: bool = False) -> str:
        """OpenAI's sign-in address for a new attempt, which the person's browser opens. OpenAI
        sends the browser back to Jobcu's own address on this computer (`CALLBACK_PATH`)."""
        global _last_result
        with self._lock():
            data = self._load()
            host_id = _host_id(data)
            self._save(data)  # the host ID is kept before the first sign-in
        registration = _chosen(data, client_id, another=another)
        attempt = _Attempt(
            state=_random(), nonce=_random(), verifier=_random(),
            client_id=registration["client_id"] if registration else NEW_REGISTRATION,
            redirect_uri=f"http://127.0.0.1:{port}{CALLBACK_PATH}", started=self._now(),
            subject=(registration or {}).get("subject"))
        params = {"client_id": attempt.client_id}
        if registration is None:
            params["agent_name_hint"] = APP_NAME  # first registration only
        params["ext_agent_host_id"] = host_id
        if registration and registration.get("id_token"):
            params["id_token_hint"] = registration["id_token"]
        if registration and registration.get("email"):
            params["login_hint"] = registration["email"]
        params.update({
            "response_type": "code", "redirect_uri": attempt.redirect_uri,
            "scope": " ".join(SCOPES), "resource": RESOURCE, "state": attempt.state,
            "nonce": attempt.nonce, "code_challenge_method": "S256",
            "code_challenge": _challenge(attempt.verifier)})
        if allow_plan and registration is not None:
            # Asked again after the plan was not allowed; OAuth's own consent prompt.
            params["prompt"] = "consent"
        with _attempts_lock:
            _forget_old_attempts(self._now())
            _attempts[attempt.state] = attempt
            _last_result = None
        return f"{AUTHORIZE_URL}?{urlencode(params, quote_via=quote)}"

    def finish_sign_in(self, query: Mapping[str, str]) -> SignInResult:
        """OpenAI sent the browser back: check the answer and save the sign-in."""
        global _last_result
        result = self._finish(query)
        with _attempts_lock:
            _last_result = (self._now(), result)
        return result

    def _finish(self, query: Mapping[str, str]) -> SignInResult:
        with _attempts_lock:
            _forget_old_attempts(self._now())
            attempt = _attempts.pop(query.get("state") or "", None)
        if attempt is None:
            return SignInResult(False, "This ChatGPT sign-in has expired or was already used. "
                                       "Please start it again in Settings.")
        if query.get("error"):
            if query["error"] == "access_denied":
                return SignInResult(False, "You didn't allow Jobcu to use ChatGPT, so nothing "
                                           "changed. You can try again in Settings at any time.")
            log.warning("ChatGPT sign-in came back with an error: %s", query["error"][:100])
            return SignInResult(False, "ChatGPT sign-in didn't finish. Please try again.")
        returned = query.get("client_id") or ""
        if attempt.client_id == NEW_REGISTRATION:
            if not returned or returned == NEW_REGISTRATION:
                return SignInResult(False, "OpenAI didn't finish registering Jobcu. Please try "
                                           "again.")
            client_id = returned
        elif returned and returned != attempt.client_id:
            return SignInResult(False, "OpenAI answered for a different Jobcu registration, so "
                                       "nothing changed. Please try again.")
        else:
            client_id = attempt.client_id
        if not query.get("code"):
            return SignInResult(False, "ChatGPT sign-in didn't finish. Please try again.")
        try:
            tokens = self._post(TOKEN_URL, {
                "grant_type": "authorization_code", "client_id": client_id,
                "code": query["code"], "code_verifier": attempt.verifier,
                "redirect_uri": attempt.redirect_uri, "resource": RESOURCE})
        except (_OAuthError, httpx.HTTPError, ValueError) as exc:
            log.warning("ChatGPT sign-in: the code exchange failed: %s", _brief(exc))
            self._keep_registration(client_id, attempt)
            if isinstance(exc, _OAuthError) and exc.code == "invalid_grant":
                return SignInResult(False, "The sign-in took too long to finish. Please choose "
                                           "\"Continue with ChatGPT\" again.")
            return SignInResult(False, "Jobcu couldn't finish signing in with OpenAI. Check your "
                                       "internet connection and try again.")
        id_token, access, refresh = (tokens.get(name) for name in (
            "id_token", "access_token", "refresh_token"))
        if not all(isinstance(value, str) and value for value in (id_token, access, refresh)):
            self._keep_registration(client_id, attempt)
            return SignInResult(False, "OpenAI's answer was incomplete, so Jobcu didn't save the "
                                       "sign-in. Please try again.")
        try:
            identity = self.verify_id_token(id_token, client_id=client_id, nonce=attempt.nonce)
        except (jwt.PyJWTError, httpx.HTTPError, ValueError) as exc:
            log.warning("ChatGPT sign-in: the ID token was not accepted: %s", _brief(exc))
            self._keep_registration(client_id, attempt)
            return SignInResult(False, "Jobcu couldn't confirm this sign-in with OpenAI, so it "
                                       "didn't save it. Please try again.")
        if attempt.subject is not None and identity["sub"] != attempt.subject:
            # Not saved, so its access is ended at OpenAI rather than left behind.
            self._revoke({"refresh_token": refresh, "client_id": client_id}, tries=1)
            return SignInResult(False, "That was a different ChatGPT account than the one Jobcu "
                                       "has saved, so nothing changed. To add it, choose \"Use "
                                       "another ChatGPT account\".")
        received = self._now()
        record = {
            "email": identity.get("email") if isinstance(identity.get("email"), str) else None,
            "issuer": ISSUER,
            "subject": identity["sub"],
            "client_id": client_id,
            "ext_agent_host_id": None,  # set below, from the saved host ID
            "id_token": id_token,
            **_token_fields(tokens, access, refresh, received, default_scopes=SCOPES),
        }
        with self._lock():
            data = self._load()
            record["ext_agent_host_id"] = _host_id(data)
            # The same ChatGPT account through a second registration ("Use another ChatGPT
            # account" while the browser was still signed in to it): the older registration
            # goes, so each account is listed once, and its access is ended at OpenAI below.
            older = [item for item in data["registrations"]
                     if item["client_id"] != client_id and item.get("subject") == record["subject"]
                     and not item.get("retired")]
            replaced = {client_id} | {item["client_id"] for item in older}
            data["registrations"] = [item for item in data["registrations"]
                                     if item["client_id"] not in replaced] + [record]
            data["active"] = client_id
            allowed = PLAN_SCOPE in record["scopes"]
            if allowed and identity["sub"] not in data["welcomed"]:
                data["welcome"] = True
            self._save(data)
        for item in older:
            if item.get("refresh_token"):
                self._revoke(item, tries=1)  # the person waits for this page; once is enough
        who = record["email"] or "your ChatGPT account"
        if not allowed:
            return SignInResult(False, f"Signed in as {who}, but Jobcu wasn't allowed to use "
                                       "your ChatGPT plan. Choose \"Allow ChatGPT plan use\" to "
                                       "approve it, or use an API key instead.")
        return SignInResult(True, f"Signed in as {who}. Jobcu now uses your ChatGPT plan.")

    def _keep_registration(self, client_id: str, attempt: _Attempt) -> None:
        """A registration OpenAI issued is kept even when its sign-in failed, so the next
        attempt continues it instead of registering Jobcu again."""
        if attempt.client_id != NEW_REGISTRATION or client_id == NEW_REGISTRATION:
            return
        with self._lock():
            data = self._load()
            if not any(item.get("client_id") == client_id for item in data["registrations"]):
                data["registrations"].append({"client_id": client_id, "subject": None,
                                              "ext_agent_host_id": _host_id(data)})
                self._save(data)

    def verify_id_token(self, token: str, *, client_id: str, nonce: str) -> dict:
        """The ID token's claims, once its signature, issuer, audience, times and nonce hold."""
        header = jwt.get_unverified_header(token)
        kid = header.get("kid")
        if header.get("alg") != "RS256" or not isinstance(kid, str) or not kid:
            raise jwt.InvalidTokenError("Invalid ID token signing header")
        claims = jwt.decode(
            token, self._signing_key(kid), algorithms=["RS256"], issuer=ISSUER,
            audience=client_id, leeway=CLOCK_SKEW,
            options={"require": ["iss", "aud", "sub", "exp", "iat", "nonce"]})
        if not isinstance(claims.get("nonce"), str) or not secrets.compare_digest(
                claims["nonce"].encode(), nonce.encode()):
            raise jwt.InvalidTokenError("The ID token nonce did not match")
        if not isinstance(claims.get("sub"), str) or not claims["sub"].strip():
            raise jwt.InvalidTokenError("The ID token did not contain a subject")
        if "sid" in claims and (not isinstance(claims["sid"], str) or not claims["sid"].strip()):
            raise jwt.InvalidTokenError("The ID token contained an invalid session identifier")
        return claims

    def _signing_key(self, kid: str):
        with _keys_lock:
            key = _keys.get(kid)
        if key is None:
            # Only the fixed issuer's key set is trusted, never an address named by a token.
            with self._client() as client:
                response = client.get(JWKS_URL)
                response.raise_for_status()
                body = response.json()
            found = body.get("keys") if isinstance(body, dict) else None
            fetched = {}
            for item in found if isinstance(found, list) else []:
                if (not isinstance(item, dict) or item.get("kty") != "RSA"
                        or item.get("alg", "RS256") != "RS256" or item.get("use", "sig") != "sig"
                        or not isinstance(item.get("kid"), str)):
                    continue
                try:
                    fetched[item["kid"]] = jwt.PyJWK(item, algorithm="RS256").key
                except jwt.PyJWTError:
                    continue
            with _keys_lock:
                _keys.clear()
                _keys.update(fetched)
                key = _keys.get(kid)
        if key is None:
            raise jwt.InvalidTokenError("The ID token names an unknown signing key")
        return key

    # -- signing out -------------------------------------------------------------------------

    def sign_out(self) -> str:
        """End the renewable session at OpenAI, then clear the tokens on this computer."""
        with self._lock():
            data = self._load()
            record = _active(data)
            if record is None or not record.get("refresh_token"):
                return "You're signed out of ChatGPT in Jobcu."
            confirmed = self._revoke(record)
            _clear_tokens(record)
            self._save(data)
        if confirmed:
            return "Signed out. Jobcu no longer uses your ChatGPT plan."
        return ("Signed out in Jobcu, but OpenAI didn't confirm that Jobcu's access ended. You "
                "can also disconnect Jobcu in ChatGPT's settings.")

    def _revoke(self, record: dict, *, tries: int = REVOKE_TRIES) -> bool:
        form = {"token": record["refresh_token"], "token_type_hint": "refresh_token",
                "client_id": record["client_id"]}
        for attempt in range(tries):
            try:
                with self._client() as client:
                    response = client.post(REVOKE_URL, data=form)
                if response.status_code == 200:
                    return True  # also for a token that no longer worked
                if response.status_code < 500:
                    log.warning("ChatGPT sign-out: OpenAI refused the revocation (%d)",
                                response.status_code)
                    return False
            except httpx.HTTPError as exc:
                log.warning("ChatGPT sign-out: revocation failed: %s", _brief(exc))
            if attempt + 1 < tries:
                self._sleep(2 ** attempt)
        return False

    def welcome_seen(self) -> None:
        """The person closed the first-sign-in note: it isn't shown for this account again."""
        with self._lock():
            data = self._load()
            record = _active(data)
            data["welcome"] = False
            if record and record.get("subject") and record["subject"] not in data["welcomed"]:
                data["welcomed"].append(record["subject"])
            self._save(data)

    # -- renewing ----------------------------------------------------------------------------

    def _renew(self, data: dict, record: dict) -> str:
        """Renew the access token (under the lock). The refresh token is replaced too."""
        try:
            answer = self._post(TOKEN_URL, {
                "grant_type": "refresh_token", "client_id": record["client_id"],
                "refresh_token": record["refresh_token"], "resource": RESOURCE})
        except _OAuthError as exc:
            log.warning("ChatGPT sign-in renewal refused: %s", exc)
            if exc.code in ENDED or exc.code == "invalid_client":
                _clear_tokens(record)
                if exc.code == "invalid_client":
                    # OpenAI no longer knows this registration: the next sign-in registers anew.
                    record["retired"] = True
                    data["active"] = None
                self._save(data)
                raise AIAuthError(MSG_SIGN_IN_AGAIN, f"renewal refused: {exc.code}") from None
            if exc.status >= 500 or exc.status == 429:
                raise AIUnavailable(MSG_RENEW_UNAVAILABLE, f"renewal {exc}") from None
            raise AIAuthError(MSG_SIGN_IN_AGAIN, f"renewal refused: {exc}") from None
        except (httpx.HTTPError, ValueError) as exc:
            raise AIConnectionError(MSG_RENEW_FAILED, _brief(exc), request_sent=False) from None
        access = answer.get("access_token")
        if not isinstance(access, str) or not access:
            raise AIUnavailable(MSG_RENEW_UNAVAILABLE, "renewal answer without an access token")
        refresh = answer.get("refresh_token")
        record.update(_token_fields(
            answer, access, refresh if isinstance(refresh, str) and refresh
            else record["refresh_token"], self._now(), default_scopes=record.get("scopes", [])))
        if isinstance(answer.get("id_token"), str) and answer["id_token"]:
            record["id_token"] = answer["id_token"]  # only ever sent back to OpenAI as a hint
        self._save(data)
        return access

    # -- storage and HTTP --------------------------------------------------------------------

    @contextmanager
    def _client(self) -> Iterator[httpx.Client]:
        if self._http is not None:
            yield self._http
            return
        with httpx.Client(timeout=HTTP_TIMEOUT) as client:
            yield client

    def _post(self, url: str, form: dict) -> dict:
        with self._client() as client:
            response = client.post(url, data=form, headers={"Accept": "application/json"})
        if response.status_code == 200:
            answer = response.json()
            if not isinstance(answer, dict):
                raise ValueError("OpenAI's answer was not a JSON object")
            return answer
        try:
            code = response.json().get("error")
        except (ValueError, AttributeError):
            code = None
        raise _OAuthError(code if isinstance(code, str) else "", response.status_code)

    @contextmanager
    def _lock(self) -> Iterator[None]:
        """Threads take turns, then processes, through a lock file beside the sign-in file."""
        with _thread_lock:
            folder = self.path.parent
            with open(folder / LOCK_FILENAME, "a+b") as handle:
                _lock_file(handle)
                try:
                    yield
                finally:
                    _unlock_file(handle)

    def _read(self) -> dict:
        """The saved sign-ins, for reading only; a damaged file reads as no sign-in."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return _empty()
        return data if _valid(data) else _empty()

    def _load(self) -> dict:
        """The saved sign-ins, for a change (under the lock). A damaged file is set aside, so
        the person signs in again instead of Jobcu guessing."""
        path = self.path
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return _empty()
        except (OSError, ValueError):
            data = None
        if _valid(data):
            return data
        log.warning("The saved ChatGPT sign-in could not be read; it was set aside")
        os.replace(path, path.with_name(FILENAME + ".damaged"))
        return _empty()

    def _save(self, data: dict) -> None:
        path = self.path
        # Write to a temporary file first, then swap it in, so a crash can never leave a
        # half-written sign-in behind.
        fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".chatgpt-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as tmp:
                json.dump(data, tmp, indent=2, sort_keys=True)
            if os.name == "posix":
                os.chmod(tmp_name, 0o600)  # readable only by this user account
            os.replace(tmp_name, path)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise


def _empty() -> dict:
    return {"version": 1, "host_id": None, "active": None, "welcome": False, "welcomed": [],
            "registrations": []}


def _valid(data) -> bool:
    return (isinstance(data, dict) and data.get("version") == 1
            and isinstance(data.get("registrations"), list)
            and all(isinstance(item, dict) and isinstance(item.get("client_id"), str)
                    for item in data["registrations"])
            and isinstance(data.get("welcomed"), list))


def _host_id(data: dict) -> str:
    """This computer's lasting, anonymous host ID: a random UUID, never anything about the
    person. Kept for every sign-in on this computer, also after signing out."""
    if not (isinstance(data.get("host_id"), str) and data["host_id"].startswith("urn:uuid:")):
        data["host_id"] = f"urn:uuid:{uuid.uuid4()}"
    return data["host_id"]


def _active(data: dict) -> dict | None:
    return next((item for item in data["registrations"]
                 if item.get("client_id") == data.get("active") and not item.get("retired")),
                None)


def _chosen(data: dict, client_id: str | None, *, another: bool) -> dict | None:
    """The saved registration a sign-in continues, or None to register Jobcu anew."""
    usable = [item for item in data["registrations"] if not item.get("retired")]
    if client_id:
        return next((item for item in usable if item["client_id"] == client_id), None)
    unfinished = next((item for item in usable if not item.get("subject")), None)
    if another:
        return unfinished
    return _active(data) or (usable[-1] if usable else None)


def _problem(record: dict | None) -> str | None:
    if record is None or not record.get("refresh_token") or not record.get("access_token"):
        return MSG_SIGN_IN
    if PLAN_SCOPE not in (record.get("scopes") or []):
        return MSG_PLAN_NOT_ALLOWED
    return None


def _token_fields(answer: dict, access: str, refresh: str, received: float, *,
                  default_scopes) -> dict:
    """The saved token fields of an answer from OpenAI's token endpoint."""
    lifetime = answer.get("expires_in")
    if not isinstance(lifetime, int) or lifetime <= 0:
        lifetime = DEFAULT_LIFETIME
    scope = answer.get("scope")
    # OAuth leaves the scope out when it is the one requested.
    scopes = sorted(scope.split()) if isinstance(scope, str) and scope.strip() \
        else sorted(default_scopes)
    return {
        "access_token": access,
        "refresh_token": refresh,
        "token_type": answer.get("token_type") or "Bearer",
        "expires_in": lifetime,
        "earliest_refresh_at": _moment(answer.get("earliest_refresh_at"), received),
        "scopes": scopes,
        "saved_at": datetime.fromtimestamp(received, UTC).isoformat(timespec="seconds"),
    }


def _moment(value, received: float) -> float | None:
    """A time OpenAI gives, as seconds since 1970: a timestamp, or an ISO date."""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 1e9:
        return float(value)
    if isinstance(value, str):
        try:
            moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).timestamp()
    return None


def _needs_renewal(record: dict, now: float) -> bool:
    try:
        saved = datetime.fromisoformat(record["saved_at"]).timestamp()
        ends = saved + int(record["expires_in"])
    except (KeyError, TypeError, ValueError):
        return True
    if now >= ends - CLOCK_SKEW:
        return True
    if now < ends - RENEW_BEFORE:
        return False
    earliest = record.get("earliest_refresh_at")
    return not (isinstance(earliest, (int, float)) and now < earliest)


def _clear_tokens(record: dict) -> None:
    for name in ("access_token", "refresh_token", "id_token"):
        record[name] = None


def _forget_old_attempts(now: float) -> None:
    for state in [state for state, attempt in _attempts.items()
                  if now - attempt.started > ATTEMPT_SECONDS]:
        del _attempts[state]


def _random() -> str:
    return secrets.token_urlsafe(32)


def _challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _brief(exc: Exception) -> str:
    """An error for the log: its kind and a short reason, never a token."""
    return f"{type(exc).__name__}: {str(exc)[:200]}"


def _lock_file(handle) -> None:
    if os.name == "nt":
        handle.seek(0)
        deadline = time.monotonic() + 120
        while True:
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)


def _unlock_file(handle) -> None:
    if os.name == "nt":
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        return
    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
