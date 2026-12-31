"""Polite HTTP for job sources.

- a clear User-Agent naming Jobcu
- a minimum pause between requests to the same site
- waits and retries on "too many requests" and temporary server errors, respecting Retry-After
- answers are remembered during one search, so the same page is never fetched twice
- never logs request addresses, because some contain keys
- a search with a comparison capture keeps its answers, and a twin search gets them again
  without asking the site (source_answers.py)
"""

import ipaddress
import logging
import random
import re
import socket
import ssl
import threading
import time
from collections.abc import Callable
from datetime import UTC
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import httpx

from jobcu import __version__, source_answers

log = logging.getLogger(__name__)

USER_AGENT = f"Jobcu/{__version__} (personal job search app)"
TIMEOUT = httpx.Timeout(30.0, connect=10.0)
DEFAULT_MIN_INTERVAL = 1.0  # seconds between requests to the same site
# The longest pause between requests a site's robots.txt "Crawl-delay" makes Jobcu keep: a list
# of a few dozen pages then still takes minutes, not hours.
MAX_CRAWL_DELAY = 60.0
MAX_RETRIES = 3
MAX_BACKOFF_SECONDS = 120.0
STOP_POLL_SECONDS = 0.2
LOGGED_WAIT_SECONDS = 2.0
# When several unrelated sites fail to connect within a short window, the computer's own
# internet connection is likely interrupted (e.g. switching Wi-Fi or hotspot) rather than all
# of them going down at once. Pause and wait for connectivity to return instead of losing
# every source or caching false DNS absences.
INTERNET_OUTAGE = "internet"
OUTAGE_HOSTS = 3
OUTAGE_WINDOW_SECONDS = 60.0
OUTAGE_MAX_WAIT_SECONDS = 600.0
OUTAGE_PROBE_INTERVALS = (5.0, 10.0, 15.0)
OUTAGE_MAX_PROBES = 42


def client(**kwargs) -> httpx.Client:
    # trust_env=False: never send requests through proxies set elsewhere on the computer.
    return httpx.Client(
        headers={"User-Agent": USER_AGENT},
        timeout=TIMEOUT,
        follow_redirects=True,
        trust_env=False,
        **kwargs,
    )


# Pauses between requests for sites with known limits (Adzuna allows 25 a minute).
SITE_INTERVALS = {
    "api.adzuna.com": 2.6,
    "www.reed.co.uk": 0.5,
    "rest.arbeitsagentur.de": 0.7,
    "jobsireland.ie": 2.0,
    "www.jobs.ac.uk": 1.5,
    "euraxess.ec.europa.eu": 4.0,
    # Company career systems' public job lists (Lever's robots.txt asks for 1 s).
    "boards-api.greenhouse.io": 0.5,
    "api.lever.co": 1.0,
    "api.eu.lever.co": 1.0,
    "api.ashbyhq.com": 1.0,
    "apply.workable.com": 1.0,
    "www.arbeitnow.com": 1.0,
    "www.arbeitnow.co.uk": 1.0,
    # FreeHire's API allows 120 requests a minute (its X-RateLimit headers, 2026-11-02).
    "freehire.me": 0.6,
    # Sweden's open job data (CC0, no stated limit): pages are big, so a short pause is enough.
    "jobsearch.api.jobtechdev.se": 0.5,
    # The German public sector's portal: its robots.txt asks for "Crawl-delay: 30".
    "www.service.bund.de": 30.0,
    # The Dutch government's job site: its robots.txt allows "Request-rate: 10/1".
    "www.werkenvoornederland.nl": 0.3,
    # NAV's job feed (Norway): no stated limit; each full ad is one small answer.
    "pam-stilling-feed.nav.no": 0.5,
}


# Servers shared by many companies' sites. Every company's Workday site has its own address
# ("acme.wd1.myworkdayjobs.com"), but one server's sites ("wd1") answer from the same machines
# behind the same firewall, which in November 2026 began asking for a human check once one
# address had sent it too much (all of wd1 and wd5 refused this computer for over 20 minutes
# after a burst of reads on 2026-11-25). So the polite pace is kept per server, not per site, and
# a server that refuses REFUSALS_IN_A_ROW different sites in a row, with nothing answered in
# between, is not asked again in that search: each further request would only meet the same
# check and lengthen it. One site that refuses alone (a company whose list moved gets the same
# check page) doesn't stop the others.
_SHARED_SERVER = re.compile(r"^[a-z0-9-]+\.((?:wd\d+\.)?myworkdayjobs\.com)$")
REFUSALS_IN_A_ROW = 3
# A refused server, or a site that refused alone, is asked again these long after its first
# refusal, later in the same search (`ask_again`), one request each time: a human check lasts
# from minutes to half an hour. On 2026-12-03 every Workday server refused the first list
# requests of a search at 00:28 UTC, with nothing sent to Workday before, and answered as usual
# again by 00:34; on 2026-12-04 wd1 and wd5 refused from 20:13 UTC, still refused when asked
# ten minutes later, and answered as usual at 20:42 (89 of 203 companies' lists went unread);
# on 2026-11-25 they refused for over 20 minutes. A server that refuses its last chance too
# isn't asked again in that search.
ASK_AGAIN_AFTER = (10 * 60.0, 30 * 60.0)


def server_of(host: str) -> str:
    """The server a site's address belongs to: the address itself, except on shared servers."""
    match = _SHARED_SERVER.match(host.lower())
    return match.group(1) if match else host


class KeyCheck:
    """The result of testing a job site key, in plain words."""

    def __init__(self, ok: bool, message: str) -> None:
        self.ok = ok
        self.message = message


class Blocked(Exception):
    """The site refused Jobcu (e.g. bot protection). Jobcu never tries to get around this."""


class RequestStopped(Exception):
    """Stop was requested before a source request could start."""


class SourceTermsDenied(httpx.RequestError):
    """An explicitly restricted destination must not be requested, including on redirect."""


def public_web_url(value) -> str:
    """An ordinary web address supplied by a site, or empty for a private or malformed one."""
    value = value.strip() if isinstance(value, str) else ""
    try:
        p = urlsplit(value)
        host = (p.hostname or "").lower().rstrip(".")
        if (
            p.scheme not in {"https", "http"}
            or not p.hostname
            or "." not in p.hostname
            or p.username is not None
            or p.password is not None
            or p.port not in {None, 443 if p.scheme == "https" else 80}
            or host.endswith((".local", ".localhost", ".internal"))
            or any(c.isspace() for c in value)
            or "\\" in value
        ):
            return ""
        try:
            if not ipaddress.ip_address(host).is_global:
                return ""
        except ValueError:
            # Browsers can interpret shortened/numeric IPv4 forms as local addresses.
            if all(part.isdecimal() or part.lower().startswith("0x") for part in host.split(".")):
                return ""
        return value
    except ValueError:
        return ""


def terms_denial(url: str, accepted: frozenset[str] = frozenset()) -> str | None:
    """Why a site's terms rule out reading it automatically, unless the person accepted them for
    that source in Settings. Primary terms and scope are recorded in SOURCES."""
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    # SAP-owned websites, not every employer using SuccessFactors; checked 2026-10-15.
    if host == "sap.com" or host.endswith(".sap.com"):
        return "SAP's website terms do not permit Jobcu to read this site automatically."
    if (host == "arbeitsagentur.de" or host.endswith(".arbeitsagentur.de")) and (
            "bundesagentur" not in accepted):
        return ("Bundesagentur für Arbeit's portal terms don't allow automated reading, so it is "
                "read only for people who accept that in Settings.")
    return None


def _check_destination(request: httpx.Request, accepted: frozenset[str] = frozenset()) -> None:
    if reason := terms_denial(str(request.url), accepted):
        raise SourceTermsDenied(reason)


class RobotsRules:
    """A site's robots.txt, read as the standard says (RFC 9309): the group for Jobcu's name,
    or else the one for every robot; within it the most specific rule (the longest path)
    decides, and an Allow wins a tie. Python's own reader takes the first matching rule instead,
    so "Disallow: /" followed by "Allow: /careers" wrongly shut Jobcu out of pages the site
    allows. The group's "Crawl-delay", which many sites add, is kept too (`crawl_delay`)."""

    def __init__(self, text: str = "", *, allow_all: bool = False, disallow_all: bool = False,
                 unreachable: bool = False):
        self.allow_all, self.disallow_all = allow_all, disallow_all
        self.unreachable = unreachable
        self._rules: list[tuple[bool, str]] = []
        groups: list[tuple[list[str], list[tuple[bool, str]], float | None]] = []
        agents: list[str] = []
        rules: list[tuple[bool, str]] = []
        delay: float | None = None
        # Whether the group's lines of rules have begun: a user-agent line after them starts
        # the next group, also after an empty "Disallow:" or a "Crawl-delay" alone (before, a
        # group that allowed everything took the rules of the next group's robot).
        in_rules = False
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            field, value = (part.strip() for part in line.split(":", 1))
            field = field.lower()
            if field == "user-agent":
                if in_rules:  # a new group starts
                    groups.append((agents, rules, delay))
                    agents, rules, delay, in_rules = [], [], None, False
                agents.append(value.lower())
            elif field in ("allow", "disallow") and agents:
                in_rules = True
                if value:  # an empty Disallow allows everything
                    rules.append((field == "allow", value))
            elif field == "crawl-delay" and agents:
                in_rules = True
                try:
                    delay = float(value)
                except ValueError:
                    pass
        if agents:
            groups.append((agents, rules, delay))
        mine = [(r, d) for names, r, d in groups if any(n.split("/")[0] == "jobcu" for n in names)]
        anyone = [(r, d) for names, r, d in groups if "*" in names]
        delays = []
        for chosen, wait in mine or anyone:
            self._rules.extend(chosen)
            if wait is not None and wait > 0:
                delays.append(wait)
        # The seconds the site asks robots to wait between requests, if it says.
        self.crawl_delay: float | None = max(delays) if delays else None

    @staticmethod
    def _matches(pattern: str, path: str) -> bool:
        anchored = pattern.endswith("$")
        expression = "".join(".*" if c == "*" else re.escape(c)
                             for c in (pattern[:-1] if anchored else pattern))
        return re.match(expression + ("$" if anchored else ""), path) is not None

    def allows(self, url: str) -> bool:
        if self.disallow_all:
            return False
        if self.allow_all:
            return True
        parts = urlsplit(url)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        best: tuple[int, bool] | None = None
        for allow, pattern in self._rules:
            if self._matches(pattern, path):
                key = (len(pattern), allow)
                if best is None or key > best:
                    best = key
        return True if best is None else best[1]


class PoliteClient:
    """One per search. Safe to share between sources running in parallel."""

    def __init__(
        self,
        min_intervals: dict[str, float] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        transport: httpx.BaseTransport | None = None,
        resolve: Callable[[str], object] | None = None,
        should_stop: Callable[[], bool] | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        on_wait: Callable[[str, float], None] | None = None,
        on_human_check_wait: Callable[[str, float], None] | None = None,
        accepted_terms: frozenset[str] = frozenset(),
        record: source_answers.Recorder | None = None,
        replay: source_answers.Replay | None = None,
    ) -> None:
        # Sources whose site terms the person accepted in Settings (sources.accepted_terms).
        self.accepted_terms = accepted_terms
        self._client = httpx.Client(
            headers={"User-Agent": USER_AGENT},
            timeout=TIMEOUT,
            follow_redirects=True,
            trust_env=False,
            transport=transport,
            event_hooks={"request": [lambda request: _check_destination(request, accepted_terms)]},
        )
        self._min_intervals = SITE_INTERVALS if min_intervals is None else min_intervals
        self._last_request: dict[str, float] = {}
        self._cooldowns: dict[str, float] = {}
        # Pauses sites' robots.txt files ask for ("Crawl-delay"), per site or shared server.
        self._robots_intervals: dict[str, float] = {}
        self._blocked_hosts: set[str] = set()
        # Shared servers that refused several sites in a row, and their current run of refusals.
        self._blocked_servers: set[str] = set()
        self._probing_servers: set[str] = set()
        self._refusals: dict[str, int] = {}
        # When each site and shared server first refused, and how often each was asked again.
        self._refused_at: dict[str, float] = {}
        self._asked_again: dict[str, int] = {}
        self._host_locks: dict[str, threading.Lock] = {}
        self._lock = threading.Lock()
        self._cache: dict[tuple, httpx.Response] = {}
        self._sleep = sleep
        self._should_stop = should_stop
        self._clock = clock
        self._wall_clock = wall_clock
        self._on_wait = on_wait
        self._on_human_check_wait = on_human_check_wait
        self.request_count: dict[str, int] = {}
        self._resolve = resolve or (lambda host: socket.getaddrinfo(host, 443))
        self._hosts_exist: dict[str, bool] = {}
        self._known_live_host: str | None = None
        self._connect_failures: dict[str, float] = {}
        self._outage_started: float | None = None
        self._outage_probe_at: float = 0.0
        self._outage_probes: int = 0
        self._outage_probing: bool = False
        # A comparison capture keeps the answers; a twin search is given them (source_answers).
        self._record = record
        self._replay = replay
        self.replayed_count: dict[str, int] = {}

    def public_host(self, host: str) -> bool:
        """Check every address before reading a host supplied by an outside search result."""
        try:
            answers = self._resolve(host)
            return bool(answers) and all(ipaddress.ip_address(row[4][0]).is_global
                                         for row in answers)
        except (OSError, ValueError, IndexError, TypeError):
            return False

    def close(self) -> None:
        self._client.close()
        if self._record is not None:
            self._record.close()

    def get(self, url: str, **kwargs) -> httpx.Response:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs) -> httpx.Response:
        return self.request("POST", url, **kwargs)

    def request(self, method: str, url: str, *, cache: bool = True,
                check_attempt: Callable[[], None] | None = None,
                before_attempt: Callable[[], None] | None = None,
                retry_response: Callable[[httpx.Response], bool] | None = None,
                retry_transport: bool = True,
                blocks_host: bool = True,
                **kwargs) -> httpx.Response:
        self._check_stop()
        key = (method, url, repr(sorted((kwargs.get("params") or {}).items())),
               repr(kwargs.get("json")), kwargs.get("follow_redirects", True))
        if cache and key in self._cache:
            return self._cache[key]
        host = urlsplit(url).hostname or ""
        asked = self._asked(method, url, kwargs)
        if self._replay is not None and asked is not None:
            # Within the person's choices, like a request sent now (_check_destination).
            _check_destination(httpx.Request(method, url), self.accepted_terms)
            if (answer := self._replay.take(asked)) is not None:
                response = self._replayed(answer, method, url, host, blocks_host)
                if cache and response.status_code == 200:
                    self._cache[key] = response
                return response
        attempt = 0
        while True:
            self._check_stop()
            is_probe = self._wait_outage(allow_probe=retry_transport)
            probe_failed = False
            try:
                if check_attempt is not None:
                    check_attempt()
                self._wait_turn(host)
                if before_attempt is not None:
                    before_attempt()
                try:
                    response = self._client.request(method, url, **kwargs)
                except httpx.TransportError as exc:
                    if _is_ssl_error(exc):
                        # An expired or invalid TLS certificate is a remote server fault, not a
                        # transient glitch or a local internet outage; fail fast without retries.
                        if self._record is not None:
                            self._record.failure(asked, url, exc)
                        raise
                    is_connect = isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout))
                    in_outage = False
                    # A host name that doesn't exist won't appear by waiting: an address the
                    # person's AI guessed cost 15 seconds of retries each (search 11). Check
                    # existence before counting a host toward a local internet outage so guessed
                    # nonexistent addresses never trigger an outage pause, while never trusting
                    # a DNS absence once a local outage is detected.
                    if isinstance(exc, httpx.ConnectError) and not self._in_outage():
                        if not self._exists(host, allow_outage=retry_transport):
                            if self._record is not None:
                                self._record.failure(asked, url, exc)
                            raise
                    if is_connect:
                        if retry_transport:
                            in_outage = self._record_connect_failure(host)
                        else:
                            in_outage = self._in_outage()
                        if is_probe:
                            probe_failed = True
                    if in_outage and retry_transport:
                        if check_attempt is not None:
                            check_attempt()
                        log.info("Network problem with %s (%s) while offline, waiting to retry",
                                 host, type(exc).__name__)
                        continue
                    if not retry_transport or attempt == MAX_RETRIES:
                        if self._record is not None:
                            self._record.failure(asked, url, exc)
                        raise
                    if check_attempt is not None:
                        check_attempt()
                    log.info("Network problem with %s (%s), retrying", host, type(exc).__name__)
                    self._pause(min(2 ** attempt * 2, MAX_BACKOFF_SECONDS)
                                + random.uniform(0, 1), host)
                    attempt += 1
                    continue
                finally:
                    with self._lock:
                        self.request_count[host] = self.request_count.get(host, 0) + 1
            finally:
                if is_probe:
                    self._finish_probe(failed=probe_failed)
            self._connection_ok(host)
            if response.status_code in (401, 403, 429) and _looks_like_bot_protection(response):
                # A check on one address (a site's robots.txt, `blocks_host=False`) says nothing
                # of the others; a check on what Jobcu reads ends reading that site, and a shared
                # server's run of refused sites ends reading the server (REFUSALS_IN_A_ROW).
                if blocks_host:
                    self._refused(host)
                if self._record is not None:
                    self._record.refusal(asked, url)
                raise Blocked(host)
            if blocks_host:
                self._answered(host)
            if response.status_code == 429 or response.status_code >= 500:
                wait = _retry_after(response, now=self._wall_clock())
                if wait is None:
                    wait = min(2 ** attempt * 5, MAX_BACKOFF_SECONDS)
                # Even the final failed attempt tells other readers when they may resume.
                with self._lock:
                    self._cooldowns[host] = max(
                        self._cooldowns.get(host, 0.0), self._clock() + wait,
                    )
                if retry_response is not None and not retry_response(response):
                    break
                if attempt == MAX_RETRIES:
                    break
                if check_attempt is not None:
                    check_attempt()
                if wait > 0 and self._on_wait is not None:
                    self._on_wait(host, wait)
                log.info("%s answered %s, waiting %.0fs", host, response.status_code, wait)
                attempt += 1
                continue
            break
        if self._record is not None:
            self._record.answer(asked, url, response)
        if cache and response.status_code == 200:
            self._cache[key] = response
        return response

    def _asked(self, method: str, url: str, options: dict) -> str | None:
        """What this request asks, when answers are kept or given again (source_answers)."""
        if self._record is None and self._replay is None:
            return None
        try:
            return source_answers.request_key(self._client, method, url, options)
        except Exception:  # noqa: BLE001 - a request that can't be named is sent as usual, unkept
            log.info("A request to %s couldn't be named for the comparison",
                     urlsplit(url).hostname, exc_info=True)
            return None

    def _replayed(self, answer: source_answers.Answer, method: str, url: str, host: str,
                  blocks_host: bool) -> httpx.Response:
        """The first search's answer to this request, as if the site had just given it."""
        with self._lock:
            self.replayed_count[host] = self.replayed_count.get(host, 0) + 1
        if answer.outcome == "refused":
            if blocks_host:
                self._refused(host)
            raise Blocked(host)
        if answer.outcome == "failed":
            raise answer.failure(method, url)
        if blocks_host:
            self._answered(host)
        response = answer.response(method, url)
        # The site's cookies too, so a later request it gets now goes on from the same visit.
        self._client.cookies.extract_cookies(response)
        return response

    def _refused(self, host: str) -> None:
        server = server_of(host)
        with self._lock:
            now = self._clock()
            self._blocked_hosts.add(host)
            self._refused_at.setdefault(host, now)
            if server == host:
                return
            self._refused_at.setdefault(server, now)
            self._refusals[server] = self._refusals.get(server, 0) + 1
            # While probing a server again after it refused, one immediate refusal ends its turn.
            # Once any site on that server answers again (_answered), require a full run of
            # REFUSALS_IN_A_ROW so a single company's human check doesn't shut down a healthy shard.
            asks = self._asked_again.get(server, 0)
            probing = server in self._probing_servers
            needed = 1 if probing else REFUSALS_IN_A_ROW
            if self._refusals[server] < needed or server in self._blocked_servers:
                return
            self._blocked_servers.add(server)
            self._probing_servers.discard(server)
        if needed == 1:
            log.info("%s refused again when asked again (%d of %d)%s", server, asks,
                     len(ASK_AGAIN_AFTER), ": not asked again in this search"
                     if asks >= len(ASK_AGAIN_AFTER) else "")
        else:
            log.info("%s refused %d of its sites in a row: not asked again in this search",
                     server, REFUSALS_IN_A_ROW)

    def refusal_key(self, host: str) -> str:
        """The shared server or standalone host currently holding a human-check refusal."""
        server = server_of(host)
        with self._lock:
            return server if server in self._blocked_servers else host

    def ask_again(self, host: str, *, cancel: threading.Event | None = None,
                  max_attempts: int | None = None) -> bool:
        """Lets a site that refused Jobcu with a human check, or the shared server that refused
        it, be asked again in this search, each of ASK_AGAIN_AFTER after its first refusal:
        waits until the next of them (Stop or `cancel` ends the wait). True when the site may be
        asked now, also when it never refused or its server was already let; False when it refused
        again at its last chance, or the search stopped. `max_attempts` caps how many retries a
        caller will wait through (a single standalone company retries once at 10 minutes instead of
        stalling a finished search for 30 minutes, while shared servers blocking many companies keep
        every chance). A server let again ends its turn at its next refusal."""
        server = server_of(host)
        limit = (len(ASK_AGAIN_AFTER) if max_attempts is None
                 else min(max_attempts, len(ASK_AGAIN_AFTER)))
        with self._lock:
            if server in self._blocked_servers:
                key = server
            elif host in self._blocked_hosts:
                key = host
            else:
                return True
            asks = self._asked_again.get(key, 0)
            if asks >= limit:
                return False
            self._asked_again[key] = asks + 1
            wait = (0.0 if self._replay is not None
                    else max(0.0, self._refused_at.get(key, self._clock()) + ASK_AGAIN_AFTER[asks]
                             - self._clock()))
        if wait > 0:
            notify = self._on_human_check_wait or self._on_wait
            if notify is not None:
                notify(key, wait)
        # Counted down rather than read from the clock, so a stopped clock can't hold it.
        polling = self._should_stop is not None or cancel is not None
        while wait > 0:
            if ((self._should_stop is not None and self._should_stop())
                    or (cancel is not None and cancel.is_set())):
                return False
            step = min(wait, STOP_POLL_SECONDS if polling else wait)
            self._sleep(step)
            wait -= step
        with self._lock:
            if key == server:
                self._blocked_servers.discard(server)
                self._blocked_hosts = {site for site in self._blocked_hosts
                                       if server_of(site) != server}
                self._refusals[server] = 0
                self._probing_servers.add(server)
            else:
                self._blocked_hosts.discard(host)
        log.info("Asking %s again after its human check (%d of %d)", key,
                 self._asked_again[key], limit)
        return True

    def _answered(self, host: str) -> None:
        server = server_of(host)
        if server != host:
            with self._lock:
                self._refusals[server] = 0
                self._probing_servers.discard(server)

    def keep_pace(self, host: str, seconds: float) -> None:
        """Wait at least `seconds` (at most MAX_CRAWL_DELAY) between requests to this site from
        now on, as its robots.txt asks ("Crawl-delay: 10", career.reinhausen.com's,
        2026-11-26); a longer pace Jobcu already keeps stays."""
        if seconds > 0:
            pace = server_of(host)
            with self._lock:
                self._robots_intervals[pace] = max(self._robots_intervals.get(pace, 0.0),
                                                   min(seconds, MAX_CRAWL_DELAY))

    def refused_server(self, host: str) -> bool:
        """Whether the shared server of this site refused several sites in a row in this
        search, so the site wasn't asked itself."""
        with self._lock:
            return server_of(host) in self._blocked_servers

    def is_blocked(self, host: str) -> bool:
        """Whether this site or its shared server is currently blocked by a human check."""
        with self._lock:
            return host in self._blocked_hosts or server_of(host) in self._blocked_servers

    def _connection_ok(self, host: str) -> None:
        recovered_after: float | None = None
        with self._lock:
            self._hosts_exist[host] = True
            if self._known_live_host is None:
                self._known_live_host = host
            self._connect_failures.clear()
            if self._outage_started is not None:
                recovered_after = max(0.0, self._clock() - self._outage_started)
                self._outage_started = None
                self._outage_probe_at = 0.0
                self._outage_probes = 0
                self._outage_probing = False
        if recovered_after is not None:
            log.info("Internet connection restored after %.0fs; resuming sources", recovered_after)
            if self._on_wait is not None:
                self._on_wait(INTERNET_OUTAGE, 0.0)

    def _in_outage(self) -> bool:
        with self._lock:
            return (self._outage_started is not None
                    and self._outage_probes < OUTAGE_MAX_PROBES
                    and self._clock() - self._outage_started < OUTAGE_MAX_WAIT_SECONDS)

    def _record_connect_failure(self, host: str, *, force_outage: bool = False) -> bool:
        now = self._clock()
        started_now = False
        failed_hosts = 0
        with self._lock:
            cutoff = now - OUTAGE_WINDOW_SECONDS
            self._connect_failures = {
                h: t for h, t in self._connect_failures.items() if t >= cutoff
            }
            self._connect_failures[host] = now
            failed_hosts = len(self._connect_failures)
            if self._outage_started is None and (force_outage or failed_hosts >= OUTAGE_HOSTS):
                self._outage_started = now
                self._outage_probes = 0
                self._outage_probe_at = now + OUTAGE_PROBE_INTERVALS[0]
                self._outage_probing = False
                started_now = True
            active = (self._outage_started is not None
                      and self._outage_probes < OUTAGE_MAX_PROBES
                      and now - self._outage_started < OUTAGE_MAX_WAIT_SECONDS)
        if started_now:
            log.info("Internet connection appears interrupted (%d host(s) unreachable); "
                     "pausing sources until it returns", failed_hosts)
            if self._on_wait is not None:
                self._on_wait(INTERNET_OUTAGE, OUTAGE_PROBE_INTERVALS[0])
        return active

    def _wait_outage(self, *, allow_probe: bool = True) -> bool:
        """Pause while a local internet outage is active; elect one retryable caller at a time
        to probe so paid non-retryable requests (e.g. JSearch) never probe while offline."""
        countdown: float | None = None
        seen_probe_at: float | None = None
        waited = 0.0
        while True:
            self._check_stop()
            with self._lock:
                if self._outage_started is None:
                    return False
                now = self._clock()
                if (self._outage_probes >= OUTAGE_MAX_PROBES
                        or waited >= OUTAGE_MAX_WAIT_SECONDS
                        or now - self._outage_started >= OUTAGE_MAX_WAIT_SECONDS):
                    return False
                if seen_probe_at != self._outage_probe_at:
                    seen_probe_at = self._outage_probe_at
                    countdown = max(0.0, self._outage_probe_at - now)
                ready = now >= self._outage_probe_at or (countdown is not None and countdown <= 0)
                if allow_probe and not self._outage_probing and ready:
                    self._outage_probing = True
                    return True
                probing = self._outage_probing or not allow_probe
            if probing:
                self._sleep(STOP_POLL_SECONDS)
                waited += STOP_POLL_SECONDS
            else:
                remaining = countdown or 0.0
                step = (remaining if self._should_stop is None
                        else min(remaining, STOP_POLL_SECONDS))
                if step > 0:
                    self._sleep(step)
                    waited += step
                countdown = max(0.0, remaining - step)

    def _finish_probe(self, *, failed: bool) -> None:
        with self._lock:
            if not self._outage_probing:
                return
            self._outage_probing = False
            if failed and self._outage_started is not None:
                self._outage_probes += 1
                interval = OUTAGE_PROBE_INTERVALS[
                    min(self._outage_probes, len(OUTAGE_PROBE_INTERVALS) - 1)
                ]
                self._outage_probe_at = self._clock() + interval

    def _exists(self, host: str, *, allow_outage: bool = True) -> bool:
        """Whether the host name has an address at all (asked once per host, never trusted
        while local DNS or the internet connection itself is down)."""
        with self._lock:
            known = self._hosts_exist.get(host)
            if known is not None:
                return known
            if self._outage_started is not None:
                return True
            canary = self._known_live_host
        try:
            known = bool(self._resolve(host))
        except socket.gaierror as exc:
            if exc.errno not in {socket.EAI_NONAME,
                                 getattr(socket, "EAI_NODATA", socket.EAI_NONAME)}:
                return True  # unknown/transient: keep normal retries, do not cache absence
            if canary is not None and canary != host:
                try:
                    if not self._resolve(canary):
                        if allow_outage:
                            self._record_connect_failure(host, force_outage=True)
                        return True
                except OSError:
                    # A host that answered earlier in this search no longer resolves:
                    # local DNS / internet is down (macOS returns EAI_NONAME offline).
                    if allow_outage:
                        self._record_connect_failure(host, force_outage=True)
                    return True
            known = False
        except OSError:
            return True  # a resolver outage is not proof that the employer host is absent
        with self._lock:
            if not known and self._outage_started is not None:
                return True
            self._hosts_exist[host] = known
        return known

    def _wait_turn(self, host: str) -> None:
        # Sites of one shared server take turns at the server's pace (server_of).
        pace = server_of(host)
        with self._lock:
            host_lock = self._host_locks.setdefault(pace, threading.Lock())
        while True:
            self._check_request(host)
            if host_lock.acquire(timeout=STOP_POLL_SECONDS):
                break
        try:
            interval = max(self._min_intervals.get(pace, self._min_intervals.get(
                host, DEFAULT_MIN_INTERVAL)), self._robots_intervals.get(pace, 0.0))
            while True:
                self._check_request(host)
                with self._lock:
                    until = max(self._last_request.get(pace, 0.0) + interval,
                                self._cooldowns.get(host, 0.0))
                self._pause(max(0.0, until - self._clock()), host)
                # An in-flight response can extend the deadline while this reader waits.
                with self._lock:
                    if self._cooldowns.get(host, 0.0) <= until:
                        break
            self._last_request[pace] = self._clock()
        finally:
            host_lock.release()

    def _check_stop(self) -> None:
        if self._should_stop is not None and self._should_stop():
            raise RequestStopped("Search stopped before another source request.")

    def _check_request(self, host: str) -> None:
        self._check_stop()
        with self._lock:
            if host in self._blocked_hosts or server_of(host) in self._blocked_servers:
                raise Blocked(host)

    def _pause(self, seconds: float, host: str) -> None:
        self._check_request(host)
        started, requested = time.monotonic(), seconds
        try:
            if self._should_stop is None:
                if seconds > 0:
                    self._sleep(seconds)
            else:
                while seconds > 0:
                    step = min(seconds, STOP_POLL_SECONDS)
                    self._sleep(step)
                    seconds -= step
                    self._check_request(host)
            self._check_request(host)
        finally:
            # Only waits longer than the polite interval, or that overran: one line for every
            # request filled 150 kB of the log in search 9's first 13 minutes.
            elapsed = max(0, time.monotonic() - started)
            if requested >= LOGGED_WAIT_SECONDS or elapsed - requested >= 1.0:
                log.info("Source wait finished: host=%s elapsed=%.3fs requested=%.3fs",
                         host, elapsed, requested)


def _retry_after(response: httpx.Response, *, now: float | None = None) -> float | None:
    """RFC 9110: non-negative integer seconds or an HTTP date, never a shortened delay."""
    value = (response.headers.get("retry-after") or "").strip()
    if re.fullmatch(r"[0-9]+", value):
        return float(value)
    try:
        when = parsedate_to_datetime(value)
        if when.tzinfo is None:  # obsolete asctime form still denotes GMT
            when = when.replace(tzinfo=UTC)
        return max(0.0, when.timestamp() - (time.time() if now is None else now))
    except (TypeError, ValueError, OverflowError):
        return None


def _is_ssl_error(exc: BaseException) -> bool:
    """True when a transport error wraps a TLS/SSL error (e.g. an expired server certificate)."""
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        if isinstance(cur, ssl.SSLError):
            return True
        seen.add(id(cur))
        cur = cur.__cause__ or cur.__context__
    return False


def _looks_like_bot_protection(response: httpx.Response) -> bool:
    text = response.text[:2000].lower()
    return any(
        marker in text
        for marker in ("captcha", "cf-chl", "cloudflare", "are you a robot", "access denied",
                       # Amazon CloudFront's firewall, seen on Adzuna's pages (SOURCES.md)
                       "request blocked")
    )
