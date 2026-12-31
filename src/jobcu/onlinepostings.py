"""Verify direct employer and ATS postings found online for real posting dates and open status.

Job aggregators frequently re-list weeks- or months-old vacancies with fresh dates and cropped or
reworded text. When Jobcu already has a direct employer or application-system URL (from online
posting look-ups or an aggregator's direct link), reading that one public page politely — strictly
following robots.txt and never touching middleman/pay-per-click job boards or NEVER_READ sites —
gives the employer's real posting date, closing date, title, company and full text at zero AI cost.
"""

import logging
import re
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from urllib.parse import urljoin, urlsplit

import httpx

from jobcu import applications, applylink
from jobcu.countries import WORLD_CODES
from jobcu.dedupe import JobGroup
from jobcu.freshness import day_at_utc, freshness, parse_closing, parse_iso, window_start
from jobcu.jobposting import single_posting
from jobcu.placenames import countries_in
from jobcu.sources.base import FoundJob
from jobcu.sources.careers import job_types_from_text, work_mode_from_text
from jobcu.sources.http import (
    Blocked,
    PoliteClient,
    RequestStopped,
    RobotsRules,
    public_web_url,
    terms_denial,
)
from jobcu.text import html_to_text, normalise

log = logging.getLogger(__name__)

MIN_SCORE = 50
PARALLEL = 4
VERIFY_TIMEOUT = 8.0
MAX_VERIFY_CRAWL_DELAY = 5.0
MAX_DATE_AGE_DAYS = 365 * 5
MAX_FUTURE_DAYS = 2
# An outside search can name these career pages even when their own reader is off.
_OPT_IN_HOSTS = {
    "siemens.com": "avature",
    "siemens-energy.com": "avature",
    "careers.abb": "phenom",
    "abb.com": "phenom",
    "smartrecruiters.com": "smartrecruiters",
    "jobvite.com": "jobvite",
    "gradcracker.com": "gradcracker",
}

_WORKDAY_PATH = re.compile(r"^/(?:[a-z]{2}(?:-[A-Z]{2})?/)?([^/]+)(/job/.+)$")
_WORKDAY_DAYS = re.compile(r"posted\s+(\d+)\+?\s+days?\s+ago", re.I)

_MONTHS = {
    "jan": 1, "january": 1, "januar": 1,
    "feb": 2, "february": 2, "februar": 2,
    "mar": 3, "march": 3, "märz": 3, "maerz": 3, "mrz": 3,
    "apr": 4, "april": 4,
    "may": 5, "mai": 5,
    "jun": 6, "june": 6, "juni": 6,
    "jul": 7, "july": 7, "juli": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "okt": 10, "oktober": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12, "dez": 12, "dezember": 12,
}
_MONTH_NAMES = "|".join(sorted(_MONTHS, key=len, reverse=True))
_DATE_VALUE = (
    rf"(?:\d{{4}}-\d{{2}}-\d{{2}}(?:[T\s]\d{{2}}:\d{{2}}[^\s<\"']*)?"
    rf"|\d{{1,2}}\.\d{{1,2}}\.\d{{4}}"
    rf"|(?:{_MONTH_NAMES})\.?\s+\d{{1,2}},?\s+\d{{4}}"
    rf"|\d{{1,2}}\s+(?:{_MONTH_NAMES})\.?\s+\d{{4}})"
)
_JSON_DATE_PATTERNS = (
    re.compile(r'"datePosted"\s*:\s*"([^"]{8,40})"', re.I),
    re.compile(r'"post_date"\s*:\s*\{[^{}]{0,220}"value"\s*:\s*"([^"]{8,40})"', re.I),
)
_LABELLED_DATE = re.compile(
    rf"(?:Date\s+Posted|Post(?:ed)?\s+Date|Published\s+Date|"
    rf"Datum\s+der\s+Veröffentlichung|Veröffentlicht(?:\s+am)?)"
    rf"\s*:?\s*(?:</[^>]+>\s*)*(?:<[^>]+>\s*)*({_DATE_VALUE})",
    re.I,
)
_DMY_DOT = re.compile(r"^(\d{1,2})\.(\d{1,2})\.(\d{4})$")
_MDY_NAME = re.compile(rf"^({_MONTH_NAMES})\.?\s+(\d{{1,2}}),?\s+(\d{{4}})$", re.I)
_DMY_NAME = re.compile(rf"^(\d{{1,2}})\s+({_MONTH_NAMES})\.?\s+(\d{{4}})$", re.I)


@dataclass
class VerifiedPosting:
    """What reading a direct employer or ATS page established."""

    url: str
    closed: bool = False
    mismatch: bool = False
    first_posted: datetime | None = None
    copy: FoundJob | None = None


def can_read_directly(url: str | None, accepted: frozenset[str] = frozenset()) -> bool:
    """True only for direct employer/ATS pages that Jobcu is allowed to read politely.

    Middleman job boards, pay-per-click redirects, UK-only portals, aggregators and NEVER_READ
    sites are never requested during a search.
    """
    if not public_web_url(url) or terms_denial(url):
        return False
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower().rstrip(".")
    if any(source not in accepted and (host == domain or host.endswith("." + domain))
           for domain, source in _OPT_IN_HOSTS.items()):
        return False
    # An application form or a click counter is never a page to verify.
    if re.search(r"/(?:apply|applynow|redirect|ats-redirect|out)(?:/|$)", parts.path, re.I):
        return False
    if (applications.blocked(url) or applications.uk_visitors_only(url)
            or applications.repeats_ads(url) or applications.search_link(url)
            or applications.opaque(url)):
        return False
    host_words = set(host.split("."))
    if host_words & (applylink.NEVER_READ | applylink.FORWARDS_ONLY):
        return False
    if applications.middleman(url) and not applications.application_system(url):
        return False
    return True


def direct_url(group: JobGroup, accepted: frozenset[str] = frozenset()) -> str | None:
    """The direct employer/ATS page to verify for `group`, or None when none is safe to read.

    Checks verified web-found links (`link_from_web`), explicit employer links (`employer_url`),
    and known application-system URLs — never arbitrary unclassified job-board apply links that
    could be pay-per-click redirects.
    """
    if group.link_from_web and can_read_directly(group.link_from_web, accepted):
        return group.link_from_web
    for copy in group.copies:
        if copy.employer_url and can_read_directly(copy.employer_url, accepted):
            return copy.employer_url
        if (copy.url and applications.application_system(copy.url)
                and can_read_directly(copy.url, accepted)):
            return copy.url
    return None


def needs_verification(group: JobGroup, scored: dict | None,
                       accepted: frozenset[str] = frozenset()) -> bool:
    """A candidate without an employer copy yet that has a safe direct URL to verify."""
    if not scored or (scored.get("score") or 0) < MIN_SCORE:
        return False
    if any(group.source_kinds.get(copy.source) == "employer" for copy in group.copies):
        return False
    return direct_url(group, accepted) is not None


def workday_cxs_url(url: str) -> str | None:
    """Public Workday CXS detail endpoint for a Workday job URL, or None for other URLs."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    host = (parts.hostname or "").lower().rstrip(".")
    if not host.endswith(".myworkdayjobs.com"):
        return None
    tenant = host.split(".")[0]
    match = _WORKDAY_PATH.match(parts.path)
    if not tenant or match is None:
        return None
    return f"https://{host}/wday/cxs/{tenant}/{match.group(1)}{match.group(2)}"


def parse_workday_posted_on(text: str | None, reference: datetime) -> datetime | None:
    """Parse Workday's relative `postedOn` strings when `startDate` is absent."""
    raw = (text or "").strip().lower()
    if not raw:
        return None
    if "today" in raw:
        return day_at_utc(reference.date())
    if "yesterday" in raw:
        return day_at_utc(reference.date() - timedelta(days=1))
    match = _WORKDAY_DAYS.search(raw)
    if match is None:
        return None
    if len(match.group(1)) > 4:
        return None
    days = int(match.group(1))
    if "+" in match.group(0):
        days += 1
    return day_at_utc(reference.date() - timedelta(days=days))


def _bounded_date(when: datetime | None, reference: datetime) -> datetime | None:
    if when is None:
        return None
    if when > reference + timedelta(days=MAX_FUTURE_DAYS):
        return None
    if when < reference - timedelta(days=MAX_DATE_AGE_DAYS):
        return None
    return when


def parse_calendar_date(raw: str | None, reference: datetime) -> datetime | None:
    """Parse an unambiguous calendar date (ISO, DD.MM.YYYY, or named month)."""
    text = raw.strip().rstrip(".") if isinstance(raw, str) else ""
    if not text:
        return None
    if len(text) == 10 and text[4:5] == "-" and text[7:8] == "-":
        try:
            return _bounded_date(day_at_utc(date.fromisoformat(text)), reference)
        except ValueError:
            return None
    if iso := parse_iso(text):
        return _bounded_date(iso, reference)
    if match := _DMY_DOT.fullmatch(text):
        day, month, year = (int(part) for part in match.groups())
        try:
            return _bounded_date(day_at_utc(date(year, month, day)), reference)
        except ValueError:
            return None
    if match := _MDY_NAME.fullmatch(text):
        month = _MONTHS.get(match.group(1).lower())
        if month:
            try:
                return _bounded_date(
                    day_at_utc(date(int(match.group(3)), month, int(match.group(2)))), reference)
            except ValueError:
                return None
    if match := _DMY_NAME.fullmatch(text):
        month = _MONTHS.get(match.group(2).lower())
        if month:
            try:
                return _bounded_date(
                    day_at_utc(date(int(match.group(3)), month, int(match.group(1)))), reference)
            except ValueError:
                return None
    return None


def calendar_dates(text: str, reference: datetime) -> list[datetime]:
    """Full calendar dates present in a quote, without guessing an omitted month or day."""
    return [parsed for match in re.finditer(rf"(?<!\w)({_DATE_VALUE})(?!\w)", text, re.I)
            if (parsed := parse_calendar_date(match[1], reference))]


def extract_labelled_date(html: str, reference: datetime) -> datetime | None:
    """A page listing several dates doesn't establish which one belongs to this vacancy."""
    dates = [parsed for pattern in (*_JSON_DATE_PATTERNS, _LABELLED_DATE)
             for match in pattern.finditer(html or "")
             if (parsed := parse_calendar_date(match[1], reference))]
    return dates[0] if len({day.date() for day in dates}) == 1 else None


def _different_vacancy(group: JobGroup, title: str, countries: list[str]) -> bool:
    """A replacement listing must not supply another job's title, deadline or posting date."""
    known = {copy.country for copy in group.copies if copy.country}
    if known and countries:
        named = [{value.upper()} if value.upper() in WORLD_CODES else countries_in(value)
                 for value in countries]
        if all(found and not found & known for found in named):
            return True
    # Job sites often shorten a title or omit seniority. Require some common wording
    # before promoting a different title over the board's, even at the same employer.
    def words(value):
        return {w for w in normalise(value or "").split() if len(w) >= 3}
    original = set().union(*(words(c.title) for c in group.copies))
    actual = words(title)
    return bool(original and actual and original.isdisjoint(actual))


def _robots_allowed(url: str, http: PoliteClient, cache: dict[str, RobotsRules | None],
                    lock: threading.Lock) -> bool:
    parts = urlsplit(url)
    host = parts.hostname or ""
    origin = f"{parts.scheme}://{parts.netloc}"
    if not host or http.is_blocked(host):
        return False
    with lock:
        if origin in cache:
            rules = cache[origin]
            return rules is not None and rules.allows(url)
    rules: RobotsRules | None = None
    try:
        address = f"{origin}/robots.txt"
        for _ in range(applylink.MAX_REDIRECTS + 1):
            response = http.get(
                address, cache=True, retry_transport=False, blocks_host=False,
                follow_redirects=False, timeout=VERIFY_TIMEOUT, retry_response=lambda _: False,
            )
            if not response.has_redirect_location:
                break
            address = urljoin(address, response.headers["location"])
            target = urlsplit(address)
            if (target.path != "/robots.txt"
                    or not can_read_directly(address, http.accepted_terms)
                    or not http.public_host(target.hostname or "")):
                return False
        if response.status_code == 200:
            parsed = RobotsRules(response.text)
            if not parsed.crawl_delay or parsed.crawl_delay <= MAX_VERIFY_CRAWL_DELAY:
                if parsed.crawl_delay:
                    http.keep_pace(host, parsed.crawl_delay)
                rules = parsed
        elif 400 <= response.status_code < 500 and response.status_code != 429:
            rules = RobotsRules("")
    except Blocked:
        rules = RobotsRules("")
    except (httpx.HTTPError, httpx.InvalidURL, RequestStopped, ValueError):
        rules = None
    with lock:
        rules = cache.setdefault(origin, rules)
    return rules is not None and rules.allows(url)


def _read_page(url: str, http: PoliteClient, cache: dict[str, RobotsRules | None],
               lock: threading.Lock, *, workday: bool = False) -> httpx.Response | None:
    """Check each destination before sending a request, including after a redirect."""
    try:
        seen = set()
        for _ in range(applylink.MAX_REDIRECTS + 1):
            url = str(httpx.URL(url))
            if url in seen or not can_read_directly(url, http.accepted_terms):
                return None
            seen.add(url)
            if not http.public_host(urlsplit(url).hostname or ""):
                return None
            if not _robots_allowed(url, http, cache, lock):
                return None
            response = http.get(
                url, headers={"Accept": "application/json"} if workday else {},
                cache=False, retry_transport=False, timeout=VERIFY_TIMEOUT,
                retry_response=lambda _: False, follow_redirects=False,
            )
            if not response.has_redirect_location:
                return response
            url = urljoin(url, response.headers["location"])
    except (Blocked, RequestStopped, httpx.HTTPError, httpx.InvalidURL, ValueError):
        return None
    return None


def verify_one(url: str, group: JobGroup, http: PoliteClient, started_at: datetime,
               start: datetime, *, robots_cache: dict[str, RobotsRules | None],
               robots_lock: threading.Lock) -> VerifiedPosting | None:
    """Politely fetch one direct employer/ATS URL and return any verified posting/date facts."""
    if not can_read_directly(url, http.accepted_terms):
        return None
    if cxs := workday_cxs_url(url):
        return _verify_workday(url, cxs, group, http, started_at, start,
                               robots_cache=robots_cache, robots_lock=robots_lock)
    response = _read_page(url, http, robots_cache, robots_lock)
    if response is None:
        return None
    if response.status_code in (404, 410):
        return VerifiedPosting(url=url, closed=True)
    if response.status_code != 200:
        return None
    html = response.text or ""
    posting, ambiguous = single_posting(html)
    if ambiguous:
        return VerifiedPosting(url=url, mismatch=True)
    if posting is not None:
        if _different_vacancy(group, posting.title, posting.countries):
            return VerifiedPosting(url=url, mismatch=True)
        posted = _bounded_date(posting.date_posted, started_at)
        precision = ("exact" if posting.date_has_time else "day") if posted else "unknown"
        if posted is None:
            posted = extract_labelled_date(html, started_at)
            precision = "day" if posted else "unknown"
        copy = FoundJob(
            source="employer_page",
            source_job_id=url,
            url=url,
            title=posting.title or group.main.title,
            company=posting.company or group.main.company,
            location_text=posting.location_text or group.main.location_text,
            country=group.main.country,
            posted_at=posted,
            date_precision=precision,
            description=posting.description,
            description_is_complete=posting.description_is_complete,
            job_types=posting.job_types,
            work_mode="remote" if posting.remote else None,
            employer_url=url,
            closes_at=posting.valid_through,
            older_copy=bool(posted and freshness(posted, precision, start) == "too_old"),
        )
        return VerifiedPosting(url=url, first_posted=posted, copy=copy)
    labelled = extract_labelled_date(html, started_at)
    if labelled is not None:
        return VerifiedPosting(url=url, first_posted=labelled)
    return None


def _verify_workday(url: str, cxs_url: str, group: JobGroup, http: PoliteClient,
                    started_at: datetime, start: datetime, *,
                    robots_cache: dict[str, RobotsRules | None],
                    robots_lock: threading.Lock) -> VerifiedPosting | None:
    response = _read_page(cxs_url, http, robots_cache, robots_lock, workday=True)
    if response is None:
        return None
    if response.status_code in (404, 410):
        return VerifiedPosting(url=url, closed=True)
    if response.status_code != 200:
        return None
    try:
        info = response.json().get("jobPostingInfo") or {}
    except (ValueError, AttributeError):
        return None
    if not isinstance(info, dict) or not info:
        return None
    title = info.get("title") or ""
    if not isinstance(title, str) or _different_vacancy(group, title, []):
        return VerifiedPosting(url=url, mismatch=True)
    posted = parse_calendar_date(info.get("startDate"), started_at)
    if posted is None:
        posted = _bounded_date(parse_workday_posted_on(info.get("postedOn"), started_at),
                               started_at)
    description = html_to_text(info.get("jobDescription"))
    additional = info.get("additionalLocations")
    locations = [info.get("location"), *(additional if isinstance(additional, list) else [])]
    location = "; ".join(dict.fromkeys(
        value.strip() for value in locations if isinstance(value, str) and value.strip()))
    closes = parse_closing(info.get("endDate"))
    copy = FoundJob(
        source="employer_page",
        source_job_id=url,
        url=url,
        title=title.strip() or group.main.title,
        company=group.main.company,
        location_text=location or group.main.location_text,
        country=group.main.country,
        posted_at=posted,
        date_precision="day" if posted else "unknown",
        description=description,
        description_is_complete=bool(description),
        job_types=job_types_from_text(info.get("timeType")),
        work_mode=work_mode_from_text(info.get("remoteType")),
        employer_url=url,
        closes_at=closes,
        older_copy=bool(posted and freshness(posted, "day", start) == "too_old"),
    )
    return VerifiedPosting(url=url, first_posted=posted, copy=copy)


def verify_postings(
    groups: list[JobGroup],
    indexes: list[int],
    http: PoliteClient | None,
    started_at: datetime,
    posted_within_hours: int,
    *,
    should_stop: Callable[[], bool] | None = None,
    on_first_posted: Callable[[int, datetime], None] | None = None,
    on_rejected: Callable[[int], None] | None = None,
) -> int:
    """Verify direct employer/ATS pages for `indexes` politely in parallel.

    Returns how many jobs got a verified employer copy or verified posting date.
    """
    if http is None:
        return 0
    targets = [(index, url) for index in dict.fromkeys(indexes)
               if (url := direct_url(groups[index], http.accepted_terms)) is not None]
    if not targets:
        return 0
    start = window_start(started_at, posted_within_hours)
    robots_cache: dict[str, RobotsRules | None] = {}
    robots_lock = threading.Lock()

    def check(item: tuple[int, str]) -> tuple[int, VerifiedPosting | None]:
        index, url = item
        if should_stop is not None and should_stop():
            return index, None
        try:
            return index, verify_one(url, groups[index], http, started_at, start,
                                     robots_cache=robots_cache, robots_lock=robots_lock)
        except Exception as exc:  # A malformed optional page must never cost the search its cards.
            log.warning("Could not verify a direct posting (%s)", type(exc).__name__)
            return index, None

    with ThreadPoolExecutor(max_workers=PARALLEL, thread_name_prefix="verify-postings") as pool:
        results = list(pool.map(check, targets))

    verified = dated = closed_links = mismatched = 0
    for index, outcome in results:
        if outcome is None:
            continue
        group = groups[index]
        if outcome.closed or outcome.mismatch:
            if group.link_from_web == outcome.url:
                group.link_from_web = ""
                if on_rejected is not None:
                    on_rejected(index)
                if outcome.closed:
                    closed_links += 1
                else:
                    mismatched += 1
            continue
        if outcome.copy is not None:
            group.copies.append(outcome.copy)
            group.source_kinds = {**group.source_kinds, "employer_page": "employer"}
            verified += 1
        elif outcome.first_posted is not None:
            verified += 1
        if outcome.first_posted is not None:
            dated += 1
            if on_first_posted is not None:
                on_first_posted(index, outcome.first_posted)
    log.info("Direct posting checks: %d of %d verified (%d dated, %d closed links dropped, "
             "%d mismatches)", verified, len(targets), dated, closed_links, mismatched)
    return verified
