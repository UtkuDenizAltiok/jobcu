"""What job sites answered during one search, kept so that another AI setup can run the same
search on the same answers (a twin search, tools/twin_search.py).

A search with a private comparison capture (review_capture) keeps every answer its polite client
(sources/http.py) ended with: the page or data after any waits and retries, a site's human
check, or a network failure. A twin search replays them: a request the first search sent gets
the first search's answer at once, without asking the site again, and anything else goes to the
site as usual, at its pace. So two AI setups judge the same ads, as they were at one moment, and
each site is asked once.

A request is known by a hash of what it asks (method, address, body and headers), so keys in
addresses or headers are never written down. The answers stay in the capture's private folder.
"""

import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import zlib
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

log = logging.getLogger(__name__)

FILENAME = "source-answers.sqlite"

# What a request asks; the other options (timeouts, redirects) only say how.
_REQUEST_PARTS = ("params", "headers", "content", "data", "json")
# Headers that don't change what is asked: a session's cookies, Jobcu's version in the user agent,
# and how the connection carries the answer.
_IGNORED_HEADERS = {"cookie", "user-agent", "content-length", "accept-encoding", "connection"}
# An answer is kept decoded, so the headers about how it was carried don't apply to it again.
_TRANSFER_HEADERS = {"content-encoding", "content-length", "transfer-encoding"}
# A redirect's address is kept for the answer; values of these parameters are left out of it.
_SECRET_PARAMETER = re.compile(r"key|token|secret|sig|pass|auth|app_?id|session", re.IGNORECASE)

SCHEMA = """
CREATE TABLE IF NOT EXISTS answers (
    seq INTEGER PRIMARY KEY,
    key TEXT NOT NULL,
    host TEXT NOT NULL,
    outcome TEXT NOT NULL,
    status INTEGER,
    url TEXT,
    headers TEXT,
    body BLOB,
    error TEXT,
    message TEXT,
    kept_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS answers_by_key ON answers (key, seq);
"""

STOPPED_NOTE = ("Private comparison capture stopped saving the job sites' answers. The search "
                "goes on; a second AI setup can't rerun it on the same answers.")


def request_key(client: httpx.Client, method: str, url: str, options: dict) -> str | None:
    """What a request asks, as a hash: the same request in another search has the same key.
    None for a request whose body can't be read twice (a stream): it is never kept."""
    content = options.get("content")
    if "files" in options or not isinstance(content, (bytes, str, type(None))):
        return None
    request = client.build_request(
        method, url, **{name: options[name] for name in _REQUEST_PARTS if name in options})
    headers = sorted([name.lower(), value] for name, value in request.headers.multi_items()
                     if name.lower() not in _IGNORED_HEADERS)
    digest = hashlib.sha256(json.dumps([request.method, str(request.url), headers],
                                       ensure_ascii=False).encode("utf-8"))
    digest.update(b"\n")
    digest.update(request.read())
    return digest.hexdigest()


def _host(url: str) -> str:
    return urlsplit(url).hostname or ""


def _without_secrets(url: str) -> str:
    parts = urlsplit(url)
    query = [(name, "-" if _SECRET_PARAMETER.search(name) else value)
             for name, value in parse_qsl(parts.query, keep_blank_values=True)]
    return urlunsplit(parts._replace(query=urlencode(query)))


class Recorder:
    """Keeps one search's answers in its capture folder; safe to share between the sources'
    threads. A problem here never touches the search: keeping stops and the search says so."""

    def __init__(self, folder: Path, notify: Callable[[str], None]) -> None:
        self.path = Path(folder) / FILENAME
        self._notify = notify
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        self._failed = False
        self.kept = 0

    def answer(self, key: str | None, url: str, response: httpx.Response) -> None:
        def values() -> dict:
            headers = [[name, value] for name, value in response.headers.multi_items()
                       if name.lower() not in _TRANSFER_HEADERS]
            return {"status": response.status_code,
                    "ended_at": _without_secrets(str(response.url)) if response.history else None,
                    "headers": json.dumps(headers, ensure_ascii=False),
                    "body": zlib.compress(response.content, 6)}

        self._keep(key, url, "answer", values)

    def refusal(self, key: str | None, url: str) -> None:
        """The site answered with a human check (sources/http.Blocked)."""
        self._keep(key, url, "refused", dict)

    def failure(self, key: str | None, url: str, error: Exception) -> None:
        """No answer came, after the polite client's retries."""
        self._keep(key, url, "failed",
                   lambda: {"error": type(error).__name__, "message": str(error)[:300]})

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def _keep(self, key: str | None, url: str, outcome: str, values: Callable[[], dict]) -> None:
        if key is None:
            return
        with self._lock:
            if self._failed:
                return
            try:
                kept = values()
                if self._conn is None:
                    self._conn = sqlite3.connect(self.path, check_same_thread=False)
                    # Each answer is in the file as soon as it's kept, with no side files, so a
                    # twin search can read it while this Jobcu stays open. Not flushed to disk
                    # each time: a capture is evidence, not the person's data.
                    self._conn.execute("PRAGMA synchronous=OFF")
                    self._conn.executescript(SCHEMA)
                    if os.name == "posix":
                        self.path.chmod(0o600)
                self._conn.execute(
                    "INSERT INTO answers (key, host, outcome, status, url, headers, body, error, "
                    "message, kept_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (key, _host(url), outcome, kept.get("status"), kept.get("ended_at"),
                     kept.get("headers"), kept.get("body"), kept.get("error"),
                     kept.get("message"), datetime.now(UTC).isoformat(timespec="seconds")))
                self._conn.commit()
                self.kept += 1
            except Exception:  # noqa: BLE001 - never the search's problem
                log.exception("Keeping a job site's answer for the comparison failed")
                self._failed = True
                self._notify(STOPPED_NOTE)


@dataclass(frozen=True)
class Answer:
    outcome: str  # "answer", "refused" or "failed"
    status: int | None
    url: str | None  # where a redirect ended, when one did
    headers: list
    body: bytes
    error: str | None
    message: str | None

    def response(self, method: str, url: str) -> httpx.Response:
        return httpx.Response(self.status or 200, headers=self.headers, content=self.body,
                              request=httpx.Request(method, self.url or url))

    def failure(self, method: str, url: str) -> httpx.TransportError:
        kind = getattr(httpx, self.error or "", None)
        if not (isinstance(kind, type) and issubclass(kind, httpx.TransportError)):
            kind = httpx.TransportError
        return kind(self.message or "No answer", request=httpx.Request(method, url))


class Replay:
    """Earlier searches' answers for a twin search. Each request one of them sent gets their
    answers in the order they came (the first file's first); any other request is unknown here.
    Safe to share between threads."""

    def __init__(self, *paths: Path) -> None:
        self._lock = threading.Lock()
        self._connections: list[sqlite3.Connection] = []
        self._waiting: dict[str, deque[tuple[int, int]]] = {}
        self.answered: dict[str, int] = {}  # answers given, by host
        for number, path in enumerate(paths):
            conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True,
                                   check_same_thread=False)
            self._connections.append(conn)
            for key, seq in conn.execute("SELECT key, seq FROM answers ORDER BY seq"):
                self._waiting.setdefault(key, deque()).append((number, seq))
        self.total = sum(len(waiting) for waiting in self._waiting.values())

    def take(self, key: str | None) -> Answer | None:
        if key is None:
            return None
        with self._lock:
            waiting = self._waiting.get(key)
            if not waiting:
                return None
            number, seq = waiting.popleft()
            row = self._connections[number].execute(
                "SELECT host, outcome, status, url, headers, body, error, message FROM answers "
                "WHERE seq = ?", (seq,)).fetchone()
            self.answered[row[0]] = self.answered.get(row[0], 0) + 1
        return Answer(outcome=row[1], status=row[2], url=row[3],
                      headers=json.loads(row[4]) if row[4] else [],
                      body=zlib.decompress(row[5]) if row[5] is not None else b"",
                      error=row[6], message=row[7])

    def left(self) -> int:
        """Answers no request of the twin search asked for."""
        with self._lock:
            return sum(len(waiting) for waiting in self._waiting.values())

    def close(self) -> None:
        with self._lock:
            for conn in self._connections:
                conn.close()
            self._connections = []
