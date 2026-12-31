"""Company career systems and the employer directory.

Career systems (Greenhouse, Lever, Workday and others) publish each company's job list. They
are usually the original and earliest source of a job, but can't be searched across companies,
so Jobcu ships an **employer directory** (`jobcu/data/employers.json`): employers in the
supported countries and the career system they use. It's general reference data, checked with
`tools/check_employers.py`, never built from anyone's searches. The employers a person's own AI
finds for their kind of work (`employers.py`) are read too; they are remembered only in that
person's data folder.

Each search reads the job lists of the employers that hire in the countries searched (on systems
whose one answer lists every job, every employer: `CareerSystemSource.asks_every_employer`), keeps
jobs that are fresh, in those countries and match the search words, and treats the result as
the employer's own ad (the best main link). One company failing never
stops the others.
"""

import json
import logging
import re
import threading
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from jobcu import db
from jobcu import places as place_list
from jobcu.countries import COUNTRIES
from jobcu.freshness import freshness, window_start
from jobcu.location import Place
from jobcu.placenames import OTHER, countries_in, is_europe_wide
from jobcu.sources.base import FoundJob, JobQuery, JobSource, SourceContext, SourceError
from jobcu.sources.budget import BudgetExhausted, Limits, RequestBudget
from jobcu.sources.http import (
    ASK_AGAIN_AFTER,
    Blocked,
    RobotsRules,
    SourceTermsDenied,
    terms_denial,
)
from jobcu.sources.matching import DEFAULT_RADIUS_KM, matches_places, matches_terms
from jobcu.text import normalise

log = logging.getLogger(__name__)

DIRECTORY = Path(__file__).resolve().parent.parent / "data" / "employers.json"
LIMITS = Limits(per_search=1500)


def _check_terms(url: str) -> None:
    # SAP-owned websites prohibit automated extraction (checked 2026-10-15; SOURCES).
    # This is not a restriction on unrelated employers using SAP's hosted career software.
    if reason := terms_denial(url):
        raise SourceError(reason)


@dataclass(frozen=True)
class Employer:
    name: str
    system: str
    board: str  # the company's name or address in its career system
    countries: tuple[str, ...]  # supported countries it had jobs in when last checked
    elsewhere: bool = False  # it also hires outside the supported countries
    towns: dict[str, tuple[str, ...]] = field(default_factory=dict)  # per country, when known
    found_by_ai: bool = False  # found for this person by their AI, not in the directory
    # The employer's own job sitemap, whose job pages are named by the same vacancy numbers as
    # its career system's: read for an ad the career system itself won't serve (workday.py).
    ads: str | None = None
    # The address of its job list per country, where a system lists each country apart and has
    # no filter Jobcu can name (avature.py).
    lists: dict[str, str] = field(default_factory=dict)
    # The pattern of its job pages' addresses on its own list page (listpages.py), or in its
    # job sitemap where those addresses don't say "job" (sitemaps.py).
    jobs: str | None = None
    # Whether those addresses spell the job's title. BMW's and Porsche's name only a number:
    # their pages are opened for jobs new on the list, to read the titles (sitemaps.py).
    titles: bool = True
    # The query parameter its list page is paged by where the page's buttons for further pages
    # have no addresses (onlyfy's "?page=2"): those pages are read by number (listpages.py).
    pages: str | None = None


@dataclass
class Survey:
    """What the directory check learns about one employer."""

    counts: Counter = field(default_factory=Counter)
    towns: dict[str, set[str]] = field(default_factory=dict)
    # Whether only some of the jobs were looked at (a sitemap's newest pages, an Avature list's
    # first page): their towns don't say where else the employer hires, so none are recorded
    # and the employer is asked in every search of its countries (hires_near). Twenty pages of
    # Rheinmetall's 1,423 jobs named 6 of its German towns (2026-11-25).
    sample: bool = False

    def add(self, country: str, town: str | None = None) -> None:
        self.counts[country] += 1
        if town:
            self.towns.setdefault(country, set()).add(town)


@cache
def load_directory(path: Path = DIRECTORY) -> tuple[Employer, ...]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return tuple(
        Employer(
            name=entry["name"],
            system=entry["system"],
            board=entry["board"],
            countries=tuple(entry.get("countries") or ()),
            elsewhere=bool(entry.get("elsewhere")),
            towns={country: tuple(towns)
                   for country, towns in (entry.get("towns") or {}).items()},
            ads=entry.get("ads"),
            lists=dict(entry.get("lists") or {}),
            jobs=entry.get("jobs"),
            titles=entry.get("titles") is not False,
            pages=entry.get("pages"),
        )
        for entry in data["employers"]
    )


def found_employers() -> tuple[Employer, ...]:
    """The employers the person's AI found, from their data folder."""
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM found_employers ORDER BY name").fetchall()
    return tuple(
        Employer(row["name"], row["system"], row["board"], tuple(json.loads(row["countries"])),
                 bool(row["elsewhere"]),
                 {code: tuple(towns) for code, towns in json.loads(row["towns"]).items()},
                 found_by_ai=True, jobs=row["jobs"])
        for row in rows)


def save_found_employer(employer: Employer, found_at: datetime) -> None:
    with db.connect(write=True) as conn:
        conn.execute(
            """INSERT OR REPLACE INTO found_employers
               (system, board, name, countries, elsewhere, towns, found_at, jobs)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (employer.system, employer.board, employer.name, json.dumps(list(employer.countries)),
             int(employer.elsewhere),
             json.dumps({code: list(towns) for code, towns in employer.towns.items()}),
             found_at.isoformat(timespec="seconds"), employer.jobs))


def forget_found_employer(employer: Employer) -> None:
    with db.connect(write=True) as conn:
        conn.execute("DELETE FROM found_employers WHERE system = ? AND board = ?",
                     (employer.system, employer.board))


def list_key(system: str, board: str) -> tuple[str, str]:
    """One employer's job list however an address writes it: a Personio company at its .de or
    .com address is one list, so are an Oracle host's site names (Texas Instruments' "CX" and
    "jobsearch"), and an Eightfold company's list on its own careers host or on Eightfold's
    (Qualcomm's careers.qualcomm.com and app.eightfold.ai: one list read twice, its jobs scored
    twice, in search 25)."""
    board = board.lower()
    if system == "personio":
        return system, board.removesuffix(".jobs.personio.com")
    if system == "oracle":
        return system, board.split("/", 1)[0]
    if system == "eightfold":
        host, _, domain = board.partition("/")
        return system, domain or host
    return system, board


def all_employers() -> tuple[Employer, ...]:
    """The directory's employers and the ones the person's AI found; the directory's entry wins
    when both have the same job list, and each list is read once."""
    known = load_directory()
    lists = {list_key(e.system, e.board) for e in known}
    found = []
    for employer in found_employers():
        key = list_key(employer.system, employer.board)
        if key not in lists:
            lists.add(key)
            found.append(employer)
    return known + tuple(found)


class EmployerNotFound(SourceError):
    """The company's job list doesn't exist (any more) in this career system."""


# A directory employer's list that answers "not found" in searches at least GONE_CONFIRM apart,
# with no answer in between, has moved or closed: it isn't asked until GONE_RECHECK after it was
# last found gone, and the moment it answers again it is read as before. Lists move without
# notice (NXP's and Dell's in November 2026), and the directory is updated only now and then;
# meanwhile the employer's new list is found through job sites' links and the person's AI
# (employers.py), and the old one no longer costs a request and a line in every search's notes.
GONE_CONFIRM = timedelta(days=7)
GONE_RECHECK = timedelta(days=30)


def _gone(now: datetime) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
    """The lists found gone (all of them) and those resting until they are due again."""
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT system, board, first_gone_at, last_gone_at FROM gone_lists").fetchall()
    found, resting = set(), set()
    for row in rows:
        key = (row["system"], row["board"])
        found.add(key)
        first, last = (datetime.fromisoformat(row["first_gone_at"]),
                       datetime.fromisoformat(row["last_gone_at"]))
        if last - first >= GONE_CONFIRM and now - last < GONE_RECHECK:
            resting.add(key)
    return found, resting


def lists_found_gone() -> set[tuple[str, str]]:
    """Every list a search found gone (404/410), resting or due again, as (system, board)."""
    return _gone(datetime.now(UTC))[0]


def _note_gone(employer: "Employer", now: datetime) -> None:
    stamp = now.isoformat(timespec="seconds")
    with db.connect(write=True) as conn:
        conn.execute(
            "INSERT INTO gone_lists (system, board, first_gone_at, last_gone_at) "
            "VALUES (?, ?, ?, ?) ON CONFLICT (system, board) DO UPDATE SET last_gone_at = "
            "excluded.last_gone_at", (employer.system, employer.board.lower(), stamp, stamp))


def _note_answered(employer: "Employer") -> None:
    with db.connect(write=True) as conn:
        conn.execute("DELETE FROM gone_lists WHERE system = ? AND board = ?",
                     (employer.system, employer.board.lower()))


def _board_terms_denied(employer: "Employer") -> bool:
    """True when an employer's own career host is permanently denied by Jobcu's terms rules
    (never true for opt-in sources), so directory or remembered entries aren't requested only to
    fail on every search."""
    board = employer.board.strip()
    if "." not in board:
        return False
    url = board if "://" in board else f"https://{board}"
    # Pass all opt-in source IDs so only permanently prohibited hosts are skipped here.
    return bool(terms_denial(url, frozenset({"bundesagentur"})))


class CareerSystemSource(JobSource):
    """Common search for one career system. Subclasses read one employer's job list."""

    kind = "employer"
    system: str
    countries = None

    # Whether one answer of an employer's list shows all its jobs wherever they are (Greenhouse,
    # Lever, Workday's first page with its country filter...). Such a system asks every employer
    # in every search, also one whose known countries don't include those searched: one request
    # each shows whether it hires there now, so an employer that starts hiring in a new country
    # is read from that day on, not from the next directory check.
    asks_every_employer = False

    def employers(self, countries: list[str], places: list[Place] | None = None
                  ) -> list[Employer]:
        wanted = set(countries)
        return [e for e in all_employers()
                if e.system == self.system and not _board_terms_denied(e) and (
                    hires_near(e, countries, places or []) if wanted & set(e.countries)
                    else self.asks_every_employer)]

    def covers(self, query: JobQuery) -> bool:
        return bool(self.employers(query.countries, query.places))

    # Companies read at the same time. Systems where every company has its own server (Workday,
    # Recruitee) can read several at once; the polite pace per server still applies.
    parallel = 1

    def _order_employers(self, employers: list[Employer]) -> list[Employer]:
        """Order employers before parallel reads. Subclasses sharing servers can interleave."""
        return employers

    def search(self, query: JobQuery, ctx: SourceContext) -> Iterator[FoundJob]:
        self._budget = RequestBudget(self.id, self.name, LIMITS)
        start = window_start(query.started_at, query.posted_within_hours)
        employers = self.employers(query.countries, query.places)
        found_gone, resting = _gone(query.started_at)
        gone = [e for e in employers
                if not e.found_by_ai and (e.system, e.board.lower()) in resting]
        employers = self._order_employers([e for e in employers if e not in gone])
        state_lock = threading.Lock()
        failed: list[str] = []
        refused: list[tuple[Employer, Blocked]] = []
        stop: list[BaseException] = []  # a problem that ends reading for every company
        retry_cancel: list[threading.Event | None] = [None]
        # A later page or country can fail after earlier pages yielded jobs. A retry
        # starts at page one, so keep track of just those partially read lists.
        returned: dict[str, set[tuple]] = {}

        def listing_key(job: FoundJob) -> tuple:
            return (job.source_job_id or job.url, job.country, job.location_text, job.title)

        def cancelled() -> bool:
            cancel = retry_cancel[0]
            return ctx.should_stop() or (cancel is not None and cancel.is_set())

        def read(employer: Employer) -> list[FoundJob]:
            if stop or cancelled():
                return []
            jobs: list[FoundJob] = []
            saw_listing = False
            with state_lock:
                earlier = returned.get(employer.board, set())
            try:
                for job in self.list_jobs(employer, ctx, countries=query.countries,
                                          start=start, terms=query.terms):
                    saw_listing = True
                    kept = keep_job(job, employer, query, start)
                    if kept is not None and (not earlier or listing_key(kept) not in earlier):
                        jobs.append(kept)
                if (employer.system, employer.board.lower()) in found_gone:
                    _note_answered(employer)
                return jobs
            except BudgetExhausted as exc:
                with state_lock:
                    stop.append(exc)
            except Blocked as exc:
                # One company's site refusing Jobcu says nothing about the others: on Workday
                # every company has its own server, and in November 2026 half of them put their
                # robots.txt behind a human check. That stopped reading all 175 companies. A
                # system's shared server, once it refuses, refuses each company at once without
                # another request (http.PoliteClient), so none is asked twice.
                log.info("%s: %s refused Jobcu's requests: %s", self.name, employer.name, exc)
                with state_lock:
                    refused.append((employer, exc))
                    failed.append(employer.name)
            except EmployerNotFound as exc:
                # A list the person's AI found that no longer exists is forgotten; a
                # directory company's is remembered as gone (GONE_CONFIRM), and the next
                # directory check drops it.
                # A missing later page says nothing about the list being gone.
                if not saw_listing and not earlier:
                    if employer.found_by_ai:
                        forget_found_employer(employer)
                    else:
                        _note_gone(employer, query.started_at)
                log.info("%s: %s couldn't be read: %s", self.name, employer.name, exc)
                with state_lock:
                    failed.append(employer.name)
            except SourceError as exc:
                log.info("%s: %s couldn't be read: %s", self.name, employer.name, exc)
                with state_lock:
                    failed.append(employer.name)
            except Exception:  # an unexpected answer from one company never stops the others
                log.exception("%s: reading %s failed", self.name, employer.name)
                with state_lock:
                    failed.append(employer.name)
            if jobs:
                with state_lock:
                    returned.setdefault(employer.board, set()).update(map(listing_key, jobs))
                log.info("%s: kept %d jobs from %s before the list stopped",
                         self.name, len(jobs), employer.name)
            return jobs

        def finalize_report(recovered: int, *, pending_retry: bool,
                            raise_on_all_failed: bool) -> None:
            ctx.report.status = "ok"
            ctx.report.message = ""
            if gone:
                noun = ("1 company's job list" if len(gone) == 1
                        else f"{len(gone)} companies' job lists")
                verb = "wasn't" if len(gone) == 1 else "weren't"
                ctx.report.message = (
                    f"{self.name}: {noun} gone in earlier searches {verb} asked "
                    f"({', '.join(e.name for e in gone[:5])}{'…' if len(gone) > 5 else ''}): moved "
                    "or closed. Jobcu asks them again every month and finds lists that moved "
                    "through job sites' links and your AI's employer look-up.")
            if stop:
                ctx.report.status = "partial"
                ctx.report.message = f"{stop[0].message} Some companies weren't read."
                return
            all_failed = bool(failed) and len(failed) == len(employers) and not returned
            # A refusal on one host must not obscure the other companies' failures.
            if all_failed and (not refused or len(refused) == len(failed)):
                if pending_retry:
                    ctx.report.status = "partial"
                    noun = ("1 company's job list" if len(refused) == 1
                            else f"{len(refused)} companies' job lists")
                    pronoun = "it" if len(refused) == 1 else "them"
                    ctx.report.message = ((ctx.report.message + " ") if gone else "") + (
                        f"{self.name}: {noun} asked for a human check; Jobcu will try "
                        f"{pronoun} again while the rest of the search runs."
                    )
                    return
                if raise_on_all_failed:
                    if refused:
                        raise refused[0][1]
                    raise SourceError(
                        f"None of the {len(employers)} companies' job lists could be read.")
                if refused:
                    ctx.report.status = "unavailable"
                    ctx.report.message = (
                        f"{self.name}: Refused Jobcu's requests right now (human check), "
                        "so it was skipped; Jobcu tries again in the next search."
                    )
                else:
                    ctx.report.status = "failed"
                    ctx.report.message = (
                        f"None of the {len(employers)} companies' job lists could be read."
                    )
                return
            if failed:
                ctx.report.status = "failed" if all_failed and not pending_retry else "partial"
                retry_note = (
                    f" {len(refused)} of them asked for a human check; Jobcu will try them "
                    "again while the rest of the search runs."
                    if pending_retry and refused else
                    f" {len(refused)} of them asked for a human check, which Jobcu never "
                    "answers; it tries them again in the next search."
                    if refused else ""
                )
                incomplete = " in full" if returned else ""
                names = ", ".join(failed[:5]) + ("…" if len(failed) > 5 else "")
                ctx.report.message = ((ctx.report.message + " ") if gone else "") + (
                    f"{self.name}: {len(failed)} of {len(employers)} companies' job lists "
                    f"couldn't be read{incomplete} ({names})."
                    + retry_note
                    + (f" {recovered} more answered when asked again later in the search, after "
                       "a human check." if recovered else "")
                )

        def run_retries(cancel: threading.Event | None = None) -> list[FoundJob]:
            retry_cancel[0] = cancel
            late: list[FoundJob] = []
            recovered = 0
            for _ in ASK_AGAIN_AFTER:
                if stop or cancelled():
                    break
                # Shared servers (e.g. a Workday shard or Greenhouse API host) blocking multiple
                # employers keep every retry chance (10 min and 30 min); a single standalone site
                # retries once at 10 min so a permanent human check on one company never holds a
                # finished search open for another 20 minutes.
                refusal_keys = [ctx.http.refusal_key(str(exc)) for _, exc in refused]
                waiting_counts = Counter(refusal_keys)
                again = [
                    (employer, exc)
                    for (employer, exc), key in zip(list(refused), refusal_keys, strict=True)
                    if not stop and not cancelled()
                    and ctx.http.ask_again(
                        str(exc), cancel=cancel,
                        max_attempts=len(ASK_AGAIN_AFTER) if waiting_counts[key] > 1 else 1,
                    )
                ]
                if not again:
                    break
                for employer, exc in again:
                    refused.remove((employer, exc))
                    failed.remove(employer.name)
                still = len(failed)
                ordered = self._order_employers([employer for employer, _ in again])
                with ThreadPoolExecutor(max_workers=self.parallel,
                                        thread_name_prefix=self.id) as pool:
                    for jobs in pool.map(read, ordered):
                        late.extend(jobs)
                answered = len(again) - (len(failed) - still)
                recovered += answered
                log.info("%s: %d of %d refused companies read when asked again", self.name,
                         answered, len(again))
            finalize_report(recovered, pending_retry=False, raise_on_all_failed=cancel is None)
            return late

        with ThreadPoolExecutor(max_workers=self.parallel, thread_name_prefix=self.id) as pool:
            for jobs in pool.map(read, employers):
                yield from jobs
        # A human check lasts from minutes to half an hour (PoliteClient.ask_again): in a live
        # search, defer retrying refused hosts into the background so filtering, details and
        # scoring start immediately instead of sitting idle through the retry wait.
        if (refused and ctx.defer_retry is not None
                and getattr(ctx.http, "_replay", None) is None
                and not stop and not ctx.should_stop()):
            finalize_report(0, pending_retry=True, raise_on_all_failed=False)
            ctx.defer_retry(run_retries)
            return
        yield from run_retries(None)

    def list_jobs(
        self,
        employer: Employer,
        ctx: SourceContext,
        *,
        countries: list[str] | None = None,
        start: datetime | None = None,
        terms: list | None = None,
    ) -> Iterator[FoundJob]:
        """The employer's jobs. `countries`, `start` and the search words `terms` are hints a
        system may use to read less; without them, every job is listed (used by the directory
        check). Jobs are still checked against the whole search afterwards."""
        raise NotImplementedError

    # Whether the system's list has its own search for a title (find_by_title). Systems read
    # newest first stop at the first page of jobs older than the window, so a job posted weeks
    # ago that a job site listed again is found only this way (employerpostings.py).
    finds_by_title = False

    def find_by_title(self, employer: Employer, title: str, ctx: SourceContext
                      ) -> list[FoundJob]:
        """The employer's listed jobs its site's own search finds for `title`, whatever their
        age; each as the list gives it (load_details reads the full ad)."""
        raise NotImplementedError

    def readable(self, employer: Employer, ctx: SourceContext) -> bool:
        """Whether the employer's jobs can be read in full (a system may need to look at one job
        page to tell)."""
        return True

    def survey(self, employer: Employer, ctx: SourceContext) -> Survey:
        """Which countries and towns the employer hires in, for the directory check."""
        survey = Survey()
        for job in self.list_jobs(employer, ctx):
            for code in job_countries(job) or {"unknown"}:
                town = place_list.locate(job.location_text, code) if code in COUNTRIES else None
                survey.add(code, town.name if town else None)
        return survey

    def get(self, url: str, ctx: SourceContext, **kwargs) -> httpx.Response:
        """One request, counted and checked. 404 means the company's list doesn't exist."""
        _check_terms(url)
        host = urlsplit(url).hostname or ""
        if host and ctx.http.is_blocked(host):
            raise Blocked(host)
        budget = getattr(self, "_budget", None)
        if budget is None:
            # Condition corrections/directory tools can create a reader without search().
            # Carry forward reported requests on a correction of this saved search.
            resumed = RequestBudget(self.id, self.name, LIMITS)
            resumed.used_this_search = ctx.report.requests
            budget = self.__dict__.setdefault("_budget", resumed)
        try:
            budget.spend()
        except BudgetExhausted as exc:
            ctx.report.status, ctx.report.message = "partial", exc.message
            raise
        ctx.report.requests += 1
        method = kwargs.pop("method", "GET")
        try:
            response = ctx.http.request(method, url, **kwargs)
        except SourceTermsDenied as exc:
            raise SourceError(str(exc)) from exc
        except httpx.HTTPError as exc:
            raise SourceError(f"{self.name} couldn't be reached.") from exc
        if response.status_code in (404, 410):
            raise EmployerNotFound(f"No job list at {self.name} (code {response.status_code}).")
        if response.status_code == 429:
            raise BudgetExhausted(f"{self.name}: asked Jobcu to slow down for now.")
        if response.status_code != 200:
            raise SourceError(f"{self.name} answered with a problem (code {response.status_code}).")
        return response

    def allowed(self, url: str, ctx: SourceContext) -> bool:
        """Whether the site's robots.txt lets automated tools read this address, as the robots
        standard says (RFC 9309, 2.3.1). Asked once per site and search: a file the server shows
        gives the rules; one it answers with a 4xx status ("unavailable": missing, refused, or
        behind a human check) sets none; one it can't serve (5xx after retries, or a network
        failure: "unreachable") allows nothing this time."""
        _check_terms(url)
        host = urlsplit(url).hostname or ""
        if host and ctx.http.is_blocked(host):
            raise Blocked(host)
        robots: dict[str, RobotsRules] = self.__dict__.setdefault("_robots", {})
        if host not in robots:
            unavailable = False
            try:
                response = ctx.http.get(f"https://{host}/robots.txt", blocks_host=False)
                ctx.report.requests += 1
            except Blocked:
                # Cloudflare's check on Workday's wd1 and wd5 servers (since November 2026) guards
                # robots.txt and the web pages with a 429, not the job lists Jobcu reads: a 4xx
                # robots.txt sets no rules (RFC 9309 2.3.1.3; Google too, once a 429 lasts over 12
                # hours with no saved copy). Jobcu never gets past a check: a list or ad that
                # shows one itself ends all reading of that server (http.Blocked).
                ctx.report.requests += 1
                response, unavailable = None, True
            except httpx.TransportError:
                # A timed-out rules request still counts once, like a timed-out job list.
                ctx.report.requests += 1
                response = None
            except Exception:
                response = None
            if response is not None and response.status_code == 200:
                robots[host] = RobotsRules(response.text)
                if robots[host].crawl_delay:
                    ctx.http.keep_pace(host, robots[host].crawl_delay)
            elif unavailable or response is not None and 400 <= response.status_code < 500:
                robots[host] = RobotsRules(allow_all=True)
            else:
                robots[host] = RobotsRules(disallow_all=True, unreachable=True)
        return robots[host].allows(url)

    def require_allowed(self, url: str, ctx: SourceContext, *,
                        subject: str | None = None) -> None:
        """Raise SourceError when robots.txt disallows `url` or couldn't be fetched (RFC 9309),
        distinguishing an unreachable/5xx robots check from an explicit disallow rule."""
        if self.allowed(url, ctx):
            return
        host = urlsplit(url).hostname or ""
        who = subject or host or self.name
        rules = self.__dict__.get("_robots", {}).get(host)
        if rules is not None and rules.unreachable:
            raise SourceError(f"{who} couldn't be reached to check its robots rules.")
        raise SourceError(f"{who} asks automated tools not to read its job list.")

    def get_json(self, url: str, ctx: SourceContext, **kwargs):
        return self.json_of(self.get(url, ctx, **kwargs))

    def json_of(self, response: httpx.Response):
        try:
            return response.json()
        except ValueError as exc:
            raise SourceError(f"{self.name} didn't answer with a job list.") from exc


# How much further than the person asked an employer's known town may be before the company is
# skipped: enough to cover a site just outside town, or an office opened since the last check.
TOWN_MARGIN_KM = 25


def hires_near(employer: Employer, countries: list[str], places: list[Place]) -> bool:
    """False only when the company's known towns in the searched countries are all too far.

    Big employers have hundreds of jobs everywhere, and asking every one of them costs a lot of
    requests. When the directory knows where a company hires and none of those towns is anywhere
    near the place someone asked for, the company is skipped. Companies whose towns aren't known
    are always asked.
    """
    for country in countries:
        if country not in employer.countries:
            continue
        wanted = [p for p in places if p.country == country]
        known = employer.towns.get(country)
        if not wanted or not known:
            return True
        for place in wanted:
            home = (place_list.find(place.local_name, country)
                    or place_list.find(place.name, country))
            if home is None or place.kind != "city":
                return True
            limit = (place.radius_km or DEFAULT_RADIUS_KM) + TOWN_MARGIN_KM
            for name in known:
                town = place_list.find(name, country)
                if town is None or place_list.distance_km(home, town) <= limit:
                    return True
    return False


# A town the names in placenames.py don't list still tells the country when the job's place is
# only that town's name, and the town is big enough not to be a village sharing its name with a
# place abroad: GE Vernova's site gives no country, and its graduate programme in "Rugby" was
# dropped as "location unclear" (search 10, 2026-09-30).
TOWN_ALONE_PEOPLE = 10_000


def job_countries(job: FoundJob) -> set[str]:
    """Supported country codes the job is in, OTHER for places elsewhere, empty if unclear."""
    if job.country:
        return {job.country if job.country in COUNTRIES else OTHER}
    return countries_in(job.location_text) or {
        town.country for part in re.split(r"[;|\n]", job.location_text or "")
        for town in place_list.named(part) if town.people >= TOWN_ALONE_PEOPLE}


def keep_job(job: FoundJob, employer: Employer, query: JobQuery, start: datetime):
    """The job with its country filled in, or None if it's elsewhere or unrelated. A job older
    than the window whose title matches the search words comes back as an `older_copy`, for the
    duplicate comparison only."""
    too_old = freshness(job.posted_at, job.date_precision, start) == "too_old"
    searched = list(query.countries)
    found = job_countries(job)
    in_searched = [code for code in searched if code in found]
    if in_searched:
        country = in_searched[0]
    elif found - {OTHER}:
        return None  # in a supported country that wasn't searched
    elif OTHER in found and not is_europe_wide(job.location_text):
        return None
    elif employer.elsewhere and not is_europe_wide(job.location_text):
        return None  # location unclear, and the company also hires far away
    elif not set(employer.countries) & set(searched):
        return None
    else:
        matching = [code for code in searched if code in employer.countries]
        country = matching[0] if len(matching) == 1 else None
    languages = {"en"}
    for code in [country] if country else searched:
        languages.update(COUNTRIES[code].ad_languages)
    # Career sites list every job with its title only, and fixed words miss many fitting
    # titles ("R&D Electrical Engineering Graduate Program" for a hardware engineer): those go
    # to the person's AI for a quick look instead of being dropped (2026-09-24 night).
    matched = matches_terms(query.terms, languages, job.title, job.description)
    if country and not matches_places(query.places, country, job.location_text):
        return None
    if too_old and not matched:
        return None  # an old copy only matters for a job some source found fresh
    job.older_copy = too_old
    job.title_unmatched = not matched
    job.country = country
    job.company = job.company or employer.name
    job.employer_url = job.employer_url or job.url
    return job


_JOB_TYPE_WORDS = [
    (re.compile(r"\b(intern|internship|praktik\w*|werkstudent\w*|working student|trainee|"
                r"apprentice\w*|ausbildung|co op|stage|stagiaire)\b"),
     "internship_or_working_student"),
    (re.compile(r"\b(part time|parttime|teilzeit|temps partiel)\b"), "part_time"),
    (re.compile(r"\b(contract|contractor|freelance\w*|freiberuf\w*)\b"), "freelance_or_contract"),
    (re.compile(r"\b(fixed term|fixedterm|temporary|temp|befristet|maternity cover|cdd)\b"),
     "fixed_term"),
    (re.compile(r"\b(permanent|unbefristet|regular|cdi)\b"), "full_time_permanent"),
]


def job_types_from_text(text: str | None) -> list[str]:
    """Job types from a career system's wording ("Full-time", "Permanent", "Intern")."""
    words = normalise(text).replace("_", " ")
    if not words:
        return []
    types = [kind for pattern, kind in _JOB_TYPE_WORDS if pattern.search(words)]
    part_time = ["part_time"] if "part_time" in types else []
    if "internship_or_working_student" in types:
        return ["internship_or_working_student", *part_time]
    if "freelance_or_contract" in types:
        # A "contract" role is often a fixed-term employment contract, so both are kept.
        return ["freelance_or_contract", "fixed_term", *part_time]
    if part_time and "full time" not in words:
        return ["part_time"]
    if not types and re.search(r"\b(full time|fulltime|vollzeit|temps plein)\b", words):
        return ["full_time_permanent", "fixed_term"]
    return types


def work_mode_from_text(text: str | None) -> str | None:
    words = normalise(text)
    if re.search(r"\bhybrid\b", words):
        return "hybrid"
    if re.search(r"\b(remote|fully remote|home office|homeoffice)\b", words):
        return "remote"
    if re.search(r"\b(on site|onsite|in office|office)\b", words):
        return "on_site"
    return None
