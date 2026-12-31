"""Optional direct JSearch account (Free, or a paid plan the person chose); provider pages/IDs,
not HTTP batches, are units.

No enrichment, salary estimates, redirect probing or AI calls. Supplied text enters the same
freshness, duplicate and location gates as other sources. Ambiguously charged requests are
never repeated: an unreadable reply or a second broken connection in a row stops this source;
other feeds continue. Account checks cost no credit (2026-10-28: three in a row left the used
count unchanged) and are not counted.
"""

import dataclasses
import hashlib
import ipaddress
import json
import logging
import re
import time
from collections import deque
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel

from jobcu import db, preparation
from jobcu import places as place_list
from jobcu.countries import COUNTRIES
from jobcu.freshness import earliest_possible, freshness, parse_iso, window_start
from jobcu.keystore import KeyStore
from jobcu.placenames import countries_in
from jobcu.settings import load_settings
from jobcu.sources.base import (
    FoundJob,
    JobQuery,
    JobSource,
    SourceContext,
    SourceError,
    SourceReport,
)
from jobcu.sources.budget import (
    BudgetExhausted,
    Limits,
    RequestBudget,
    search_days,
    share_of_month,
    share_until,
)
from jobcu.sources.careers import job_types_from_text
from jobcu.sources.http import KeyCheck, PoliteClient, RequestStopped
from jobcu.sources.matching import matches_places
from jobcu.text import html_to_text

log = logging.getLogger(__name__)

API = "https://api.openwebninja.com/jsearch"
USAGE = "https://api.openwebninja.com/usage"
KEY_API_KEY = "jsearch_api_key"
KEY_PAGE = "https://www.openwebninja.com/api/jsearch"
MONTHLY_CREDITS = 200
MAX_SEARCH_CREDITS = 40
# On a paid plan, requests for each day a search covers. Measured 2026-10-30 on the owner's
# pay-as-you-go plan (24-hour window, their search words): 37 paid requests brought 74 jobs
# that would count, all new to Jobcu, about 2 a request to the last one, with queries left
# unasked; the empty queries move to the back (by_yield). At $0.005 a request: ~$7 a month.
PAID_REQUESTS_PER_DAY = 60
MAX_PAGES_PER_QUERY = 3
MAX_INTERRUPTIONS = 2  # broken connections in a row before JSearch stops
# JSearch reads Google for Jobs while it answers: most replies come in about 2 s, but 9 of ~470
# paid requests (2026-10-30 to 11-07) took longer than the 30 s every site gets, and an
# interrupted request is never sent again (it may have been charged), so their jobs were lost.
# A slow reply is waited for; its time is logged, to measure the slow ones.
REPLY_TIMEOUT = httpx.Timeout(120.0, connect=10.0)
SLOW_REPLY_SECONDS = 20.0
# What each query brought, so the few free credits a search has go where the ads are.
YIELD_KIND = "jsearch_yield"
YIELD_DAYS = 30
YIELD_KEPT = 500
EMPTY_TRIES_TO_SKIP = 2
PRIORITY = ("DE", "IE", "GB", "CH", "NL", "BE", "IT")
_BOARDS = {
    "adzuna",
    "linkedin",
    "indeed",
    "glassdoor",
    "ziprecruiter",
    "monster",
    "google",
    "reed",
    "stepstone",
    "totaljobs",
    "cv-library",
}
APPLICATION_SYSTEMS = (
    "myworkdayjobs.com",
    "myworkday.com",
    "myworkdaysite.com",
    "greenhouse.io",
    "lever.co",
    "personio.de",
    "personio.com",
    "ashbyhq.com",
    "smartrecruiters.com",
    "teamtailor.com",
    "workable.com",
    "recruitee.com",
    "softgarden.io",
    "successfactors.eu",
    "successfactors.com",
    "jobs.hr.cloud.sap",
    "dvinci-hr.com",
    "eightfold.ai",
    "oraclecloud.com",
    "icims.com",
    "avature.net",
    "bamboohr.com",
    "breezy.hr",
    "careers-page.com",
    "dayforcehcm.com",
    "jobvite.com",
    "onlyfy.jobs",
    "pinpointhq.com",
    "screenloop.com",
    "taleo.net",
    "umantis.com",
)


_BOARD_TITLE_SUFFIX = re.compile(r"\.\s+Job\s+in\s+\S.*$", re.IGNORECASE)


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _clean_title(title: str) -> str:
    """Drop board-appended suffixes like '. Job in Leeds Example Jobs' from JSearch titles."""
    cleaned = _BOARD_TITLE_SUFFIX.sub("", title).strip()
    return cleaned or title


def _url(value) -> str:
    value = _text(value)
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


def _direct(url: str, website: str) -> bool:
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    company = (urlsplit(website).hostname or "").lower().rstrip(".").removeprefix("www.")
    if parsed.path.rstrip("/").lower() in {"", "/jobs", "/careers"} and not parsed.query:
        return False
    if any(part in _BOARDS for part in host.split(".")):
        return False
    return bool(
        (company and (host == company or host.endswith("." + company)))
        or any(host == ats or host.endswith("." + ats) for ats in APPLICATION_SYSTEMS)
    )


def _place(text: str) -> str:
    """The place in Google's wording: "Ulm     •  über XING" names the site it saw the ad on,
    and that name can look like a town ("über Jobs Berlin"). "(+1 other)" stays: it's true."""
    return " ".join(text.split("•")[0].split())


def _country_of(job: FoundJob, asked: str) -> str | None:
    """A record's country when JSearch left it empty (search 12: 50 of 198 records, all with a
    place like "Berlin" or "Bristol", so they stayed unscored): the country the query asked for,
    unless the place itself says otherwise."""
    named = countries_in(job.location_text)
    if named:
        return asked if asked in named else next((c for c in sorted(named) if c in COUNTRIES), None)
    if place_list.locate(job.location_text, asked) is None:
        town = place_list.locate(job.location_text)
        if town is not None:
            return town.country
    return asked


def to_found_job(item: dict) -> FoundJob | None:
    identity, title = _text(item.get("job_id")), _clean_title(_text(item.get("job_title")))
    website = _url(item.get("employer_website"))
    primary = _url(item.get("job_apply_link"))
    options, direct = [], []
    if primary and item.get("job_apply_is_direct") is True and _direct(primary, website):
        direct.append(primary)
    raw_options = item.get("apply_options")
    for option in raw_options if isinstance(raw_options, list) else []:
        if not isinstance(option, dict) or not (url := _url(option.get("apply_link"))):
            continue
        options.append(
            {"source": "JSearch · " + (_text(option.get("publisher")) or "Job site"), "url": url}
        )
        if option.get("is_direct") is True and _direct(url, website):
            direct.append(url)
    primary = primary or (direct[0] if direct else options[0]["url"] if options else "")
    if not identity or "," in identity or not title or not primary:
        return None
    description = html_to_text(_text(item.get("job_description")))
    stamp = _text(item.get("job_posted_at_datetime_utc"))
    posted = parse_iso(stamp)
    if posted is None:
        epoch = item.get("job_posted_at_timestamp")
        if isinstance(epoch, (int, float)) and not isinstance(epoch, bool):
            try:
                posted = datetime.fromtimestamp(epoch, UTC)
            except (ValueError, OverflowError, OSError):
                pass
    precision = (
        "unknown"
        if posted is None
        else (
            "day"
            if posted.hour == posted.minute == posted.second == posted.microsecond == 0
            or len(stamp) == 10
            else "exact"
        )
    )
    city, state = _text(item.get("job_city")), _text(item.get("job_state"))
    location = _place(_text(item.get("job_location"))) or ", ".join(x for x in (city, state) if x)
    country = _text(item.get("job_country")).upper()
    country = "GB" if country == "UK" else country
    types = item.get("job_employment_types")
    type_text = " ".join(t for t in types if isinstance(t, str)) if isinstance(types, list) else ""
    type_text += " " + _text(item.get("job_employment_type"))
    return FoundJob(
        source="jsearch",
        source_job_id=identity,
        url=primary,
        title=title,
        company=_text(item.get("employer_name")) or None,
        location_text=location or None,
        country=country if len(country) == 2 and country.isalpha() else None,
        # The contract does not establish address precision for its coordinates. Let Jobcu
        # locate the named workplace as a town; never upgrade a city centre to an address.
        posted_at=posted,
        date_precision=precision,
        description=description,
        description_is_complete=_complete_text(description, primary),
        job_types=job_types_from_text(type_text),
        work_mode="remote" if item.get("job_is_remote") is True else None,
        employer_url=direct[0] if direct else None,
        employer_site=website or None,
        salary_text=_text(item.get("job_salary_string")) or None,
        application_options=list({o["url"]: o for o in options}.values()),
    )


def _allowance(body: dict) -> tuple[int | None, datetime | None, bool]:
    """From a usage receipt: the Free credits left and when they renew, or (None, None, True)
    for a paid plan, which Jobcu uses without a monthly cap (the owner's pay-as-you-go,
    2026-10-30: $0.005 a request; their own spending controls are at the provider)."""
    data = body.get("data")
    if not isinstance(data, dict) or data.get("api_id") != "jsearch":
        raise SourceError("JSearch's account check did not identify the expected service.")
    plan = data.get("plan")
    if not isinstance(plan, dict) or not isinstance(plan.get("is_free"), bool):
        raise SourceError("JSearch's account check did not say which plan this key has.")
    status = _text(data.get("status"))
    if plan["is_free"] is False:
        if status not in {"active", "trialing", "exceeded"}:
            raise SourceError("JSearch's paid plan is not active. Check its account page.")
        return None, None, True
    if status not in {"active", "exceeded"}:
        raise SourceError("JSearch's Free service is not active. Check its account page.")
    quotas = data.get("quotas")
    matches = (
        [q for q in quotas if isinstance(q, dict) and q.get("name") == "Requests"]
        if (isinstance(quotas, list))
        else []
    )
    if len(matches) != 1:
        raise SourceError("JSearch did not report a complete request allowance; no jobs requested.")
    quota = matches[0]
    numbers = [quota.get(k) for k in ("limit", "used", "remaining")]
    if (
        any(type(n) is not int or n < 0 for n in numbers)
        or not 0 < numbers[0] <= MONTHLY_CREDITS
        or numbers[1] + numbers[2] != numbers[0]
    ):
        raise SourceError("JSearch's usage receipt is incomplete; no jobs requested.")
    reset = parse_iso(_text(quota.get("reset_at")))
    if reset is None or reset <= datetime.now(UTC):
        raise SourceError("JSearch did not report a current allowance period; no jobs requested.")
    return (numbers[2] if status == "active" else 0), reset, False


class Interrupted(SourceError):
    """One request's connection broke; the request is not repeated but other queries go on."""


@dataclass
class Query:
    country: str
    text: str
    language: str
    term: str = ""  # the search word, as the query asks for it
    cursor: str = ""
    pages: int = 0
    cursors: set[str] = dataclasses.field(default_factory=set)


def plan_queries(query: JobQuery, *, offset: int = 0) -> list[Query]:
    """The queries in the order they are worth a credit. Within a country: its own languages
    before English, job titles before skills, and the broadest title first: search 10 spent all
    five credits on narrow titles ("Leistungselektronik Ingenieur", English titles in Germany)
    and found nothing, while "Hardwareentwickler in Germany" alone brought 8 fresh ads. A broad
    query finds the narrow ones too; Jobcu judges relevance itself. Countries take turns."""
    countries = sorted(
        set(query.countries) & COUNTRIES.keys(),
        key=lambda c: (PRIORITY.index(c) if c in PRIORITY else len(PRIORITY), c),
    )
    if countries:
        offset %= len(countries)
        countries = countries[offset:] + countries[:offset]
    queues = [deque(_country_queries(query, country)) for country in countries]
    planned = []
    while any(queues):
        for queue in queues:
            if queue:
                planned.append(queue.popleft())
    return planned


def _country_queries(query: JobQuery, country: str) -> list[Query]:
    seen: set[frozenset[str]] = set()

    def choices(language: str) -> deque[Query]:
        ordered = sorted((t for t in query.terms if t.language == language),
                         key=lambda t: (t.kind != "job_title", len(_words(t.text))))
        found = deque()
        for term in ordered:
            words = frozenset(_words(term.text))
            if not words or words in seen:  # "Ingenieur Leistungselektronik" == reversed
                continue
            seen.add(words)
            asked = " ".join(term.text.split())
            found.append(Query(country, f"{asked} in {COUNTRIES[country].name}", language,
                               term=asked))
        return found

    own = [choices(language) for language in COUNTRIES[country].ad_languages]
    queries = []
    while any(own):
        for choice in own:
            if choice:
                queries.append(choice.popleft())
    return [*queries, *choices("en")]


def _words(text: str) -> list[str]:
    return [w for w in re.split(r"[\s\-/]+", text.casefold()) if w]


class QueryYield(BaseModel):
    """What one query's first page brought lately (no job data, only counts)."""

    tries: int = 0
    jobs: int = 0
    empty_in_a_row: int = 0


def _yield_key(q: Query) -> str:
    identity = [YIELD_KIND, q.country, q.language, " ".join(_words(q.text))]
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode("utf-8")).hexdigest()


def by_yield(planned: list[Query]) -> list[Query]:
    """Each country's queries reordered by what they brought in the last YIELD_DAYS: productive
    ones first, then untried ones in planned order, and last those that came back empty twice
    in a row. Countries keep taking turns."""
    def rank(q: Query) -> tuple:
        seen = preparation.read(YIELD_KIND, _yield_key(q), QueryYield, max_age_days=YIELD_DAYS)
        if seen is None or seen.tries == 0:
            return (1, 0.0)
        if seen.empty_in_a_row >= EMPTY_TRIES_TO_SKIP:
            return (2, 0.0)
        return (0, -seen.jobs / seen.tries) if seen.jobs else (1, 0.0)

    by_country: dict[str, list[Query]] = {}
    for q in planned:
        by_country.setdefault(q.country, []).append(q)
    queues = [deque(sorted(qs, key=rank)) for qs in by_country.values()]
    ordered = []
    while any(queues):
        for queue in queues:
            if queue:
                ordered.append(queue.popleft())
    return ordered


def remember_yield(q: Query, jobs: int) -> None:
    key = _yield_key(q)
    seen = preparation.read(YIELD_KIND, key, QueryYield, max_age_days=YIELD_DAYS) or QueryYield()
    preparation.write(YIELD_KIND, key, QueryYield(
        tries=seen.tries + 1, jobs=seen.jobs + jobs,
        empty_in_a_row=0 if jobs else seen.empty_in_a_row + 1), keep=YIELD_KEPT)


# A text this short is a job site's summary or a cut-off start, not the ad: in one search's
# results jobleads.com sent summaries (median 475 characters) and learn4good and Jooble texts
# cut mid-word at 250-400, while whole ads ran 2,000-4,000. Marked complete, they told the
# scorer it had seen every requirement.
SHORT_TEXT = 700
# Generic call-to-action/SEO filler sentences that some job-board summaries append to a short
# rewritten blurb so it looks longer than SHORT_TEXT without carrying requirements or seniority.
_FILLER_LINE = re.compile(
    r"^(?:"
    r"please review the full job details above before applying\.?"
    r"|if your experience matches this role,\s*we encourage you to apply\.?"
    r"|all applications are reviewed carefully by our team\.?"
    r"|we aim to respond to suitable candidates as soon as possible\.?"
    r"|full responsibilities and requirements are described in the listing above\.?"
    r"|learn more about the .+ in the description above\.?"
    r"|the position is based in .+"
    r"|this opportunity is part of our work in .+"
    r"|this is a genuine opportunity to take on .+"
    r"|are you ready to take on .+"
    r"|step into the .+ role at .+"
    r"|join us at .+ as our next .+"
    r"|we invite applications for the .+"
    r"|we would love to welcome a new .+"
    r"|we are seeking a motivated .+ to join .+"
    r"|the following role is for .+"
    r"|our organisation is growing,\s*and we are hiring .+"
    r"|this role is for the .+ role at .+"
    r"|the .+ role at .+ is now open for applications .+"
    r"|the advertised compensation is .+"
    r")$",
    re.IGNORECASE,
)


def _is_rewritten_summary_page(url: str | None) -> bool:
    """Learn4Good UK pages carry rewritten summaries whose titles and requirements are altered."""
    try:
        parts = urlsplit(url or "")
        host = (parts.hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    return ((host == "learn4good.com" or host.endswith(".learn4good.com"))
            and "uk" in parts.path.lower().split("/"))


def _without_filler(text: str) -> str:
    return "\n".join(
        line.strip() for line in text.splitlines()
        if line.strip() and not _FILLER_LINE.match(line.strip())
    )


def _complete_text(description: str | None, url: str | None = None) -> bool:
    if _is_rewritten_summary_page(url):
        return False
    text = (description or "").strip()
    if not text or text.endswith(("…", "...")):
        return False
    return len(_without_filler(text)) >= SHORT_TEXT


class JSearchSource(JobSource):
    id, name, kind = "jsearch", "JSearch", "aggregator"
    details_supply_locations = True
    details_supply_posted_date = True

    def details_may_complete(self, job: FoundJob) -> bool:
        """Whether the paid details request can give more of the ad's text. JSearch's details
        carry the same text as its list, except where the list cut it with an ellipsis: a
        short text without one is all the site gave."""
        text = (job.description or "").strip()
        return not text or text.endswith(("…", "..."))
    # Google for Jobs lists ads days after their date: on 2026-10-29 the newest "Hardware-
    # entwickler in Germany" ads were 68-92 hours old and "today" returned none, so searches
    # 10 and 11 (24 hours) counted no ad for 10 credits (11: 0 of 23). Of ten such ads, seven
    # were jobs Jobcu had never shown; it had shown the others days before (repost, filters.py).
    date_lag_hours = 72

    def __init__(self):
        self._budget: RequestBudget | None = None
        self._remaining: int | None = None
        self._halted = False
        self._ready = False
        self._key = ""
        self._interrupted_in_a_row = 0
        self._hours = 24  # the search window: a 72-hour search gets three days' share

    def unavailable_reason(self, keys: KeyStore) -> str | None:
        return None if keys.get(KEY_API_KEY) else "JSearch: add a direct key in Settings."

    def _request(self, url: str, params: dict, ctx: SourceContext) -> dict:
        if self._halted:
            raise SourceError("JSearch stopped after an earlier service or usage problem.")
        assert self._budget is not None
        if url not in {USAGE, f"{API}/search-v2", f"{API}/job-details"}:
            raise SourceError("JSearch refused an unexpected service address.")
        if url != USAGE and not self._ready:
            raise SourceError("JSearch's account has not been checked.")

        free = url == USAGE

        def check():
            if ctx.should_stop():
                raise RequestStopped("Stopped before a JSearch request.")
            if free:
                return
            if self._remaining is not None and self._remaining < 1:
                raise BudgetExhausted(
                    "JSearch's Free allowance is used up; other sources continue."
                )
            self._budget.check()

        sent = []

        def spend():
            if ctx.should_stop():
                raise RequestStopped("Stopped before a JSearch request.")
            sent.append(time.monotonic())  # after any wait for the site's turn
            if free:
                return
            self._budget.spend()
            ctx.report.requests += 1
            if self._remaining is not None:
                self._remaining -= 1

        try:
            response = ctx.http.get(
                url,
                params=params,
                headers={"x-api-key": self._key},
                cache=False,
                follow_redirects=False,
                retry_transport=free,
                retry_response=lambda _: False,
                check_attempt=check,
                before_attempt=spend,
                timeout=REPLY_TIMEOUT,
            )
            if sent and time.monotonic() - sent[-1] >= SLOW_REPLY_SECONDS:
                log.info("JSearch reply was slow: %.0fs", time.monotonic() - sent[-1])
            if response.status_code in {401, 403}:
                raise SourceError("JSearch did not accept this direct key. Check its account.")
            if response.status_code == 429:
                raise SourceError("JSearch reached its service limit. No automatic retry was sent.")
            if response.status_code == 402:
                raise SourceError(
                    "JSearch refused service for billing. No automatic retry was sent."
                )
            if response.status_code != 200:
                raise SourceError(
                    f"JSearch returned code {response.status_code}; this source stopped."
                )
            body = response.json()
            if not isinstance(body, dict) or body.get("status") != "OK":
                raise SourceError("JSearch did not return a complete successful response.")
            self._interrupted_in_a_row = 0
            return body
        except httpx.TransportError as exc:
            # One broken connection lost all of JSearch's jobs in search 9 although the next
            # request worked. The request is never sent again (it may have been charged), but
            # the other queries go on; a second interruption in a row means the service is down.
            log.info("JSearch request interrupted (%s) after %.0fs", type(exc).__name__,
                     time.monotonic() - sent[-1] if sent else 0.0)
            self._interrupted_in_a_row += 1
            if url == USAGE or self._interrupted_in_a_row >= MAX_INTERRUPTIONS:
                self._halted = True
                raise SourceError(
                    "JSearch's reply was interrupted or unreadable; it was not repeated."
                ) from exc
            raise Interrupted(
                "A JSearch request was interrupted and not repeated; the other queries continued."
            ) from exc
        except (httpx.HTTPError, ValueError) as exc:
            self._halted = True
            raise SourceError(
                "JSearch's reply was interrupted or unreadable; it was not repeated."
            ) from exc
        except SourceError:
            self._halted = True
            raise

    def _start(self, ctx: SourceContext):
        settings = load_settings()
        if self.id not in settings.source_opt_ins or self.id in settings.sources_disabled:
            raise SourceError("JSearch is switched off. Enable it explicitly in Settings.")
        if self._halted:
            raise SourceError("JSearch stopped after an earlier service or usage problem.")
        if self._ready:
            return
        self._key = ctx.keys.get(KEY_API_KEY) or ""
        if not self._key:
            raise SourceError("JSearch needs a direct key in Settings.")
        # The account check is free: it is always sent, because only it says whether a paid plan
        # continues after the Free credits Jobcu counted are gone.
        self._budget = RequestBudget(self.id, self.name, Limits())
        self._budget.used_this_search = ctx.report.requests
        try:
            remaining, renews, paid = _allowance(self._request(USAGE, {"api_id": self.id}, ctx))
            if paid:
                # Paid: a fixed number for each day the search covers, never a monthly cap
                # (search 8: 16 requests found 9 good jobs no other source had).
                self._remaining = None
                self._budget.limits = Limits(
                    per_search=round(PAID_REQUESTS_PER_DAY * search_days(self._hours)))
            else:
                limits = share_of_month(
                    self.id, Limits(per_month=MONTHLY_CREDITS), hours=self._hours, fewest=2,
                    most=MAX_SEARCH_CREDITS
                )
                # The calendar-month share is only an upper bound: the credits renew on the
                # account's own date, so they are divided until then.
                paced = share_until(remaining, renews, hours=self._hours, fewest=2,
                                    most=MAX_SEARCH_CREDITS)
                self._budget.limits = replace(
                    limits, per_search=min(limits.per_search or paced, paced))
                self._remaining = remaining
            self._ready = True
        except SourceError:
            self._halted = True
            raise

    def search(self, query: JobQuery, ctx: SourceContext):
        if not plan_queries(query):
            return
        self._hours = query.posted_within_hours
        try:
            self._start(ctx)
            left = self._budget.limits.per_search - self._budget.used_this_search
            if self._remaining is not None:  # Free credits; a paid plan has no such count
                left = min(self._remaining, left)
            # A small allowance rotates the first countries between searches; a large one
            # uses the owner's normal order. Plans within a country are also interleaved.
            with db.connect() as conn:
                sequence = conn.execute("SELECT COUNT(*) FROM searches").fetchone()[0]
            planned = by_yield(
                plan_queries(query, offset=sequence if left < len(query.countries) else 0))
            queue = deque(planned)
            seen = set()
            reserve = 2 if left >= 4 else 0  # selective full-ad recovery shares the same cap
            maximum = self._budget.used_this_search + max(0, left - reserve)
            while queue and not ctx.should_stop():
                if self._budget.used_this_search >= maximum:
                    ctx.report.status = "partial"
                    ctx.report.message = (
                        "JSearch's allowance for this search is used up; some of its queries "
                        "weren't asked. Other sources go on."
                    )
                    break
                current = queue.popleft()
                params = {
                    "query": current.text,
                    "country": current.country.lower(),
                    "language": current.language,
                    "num_pages": 1,
                    # JSearch's relative filters are looser than their names (2026-10-24: "3days"
                    # returned ads stamped 88-184 hours old), so the tightest filter covering the
                    # window loses no fresh ad and leaves more of each page inside the window
                    # ("week" left 62 of 109 results too old for a 72-hour search).
                    "date_posted": "3days" if query.posted_within_hours <= 72 else "week",
                }
                if current.cursor:
                    params["cursor"] = current.cursor
                try:
                    data = self._request(f"{API}/search-v2", params, ctx).get("data")
                except Interrupted as exc:
                    ctx.report.status, ctx.report.message = "partial", str(exc)
                    continue
                if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
                    self._halted = True
                    raise SourceError("JSearch's results were incomplete; this source stopped.")
                if current.pages == 0:
                    remember_yield(current, len(data["jobs"]))
                for item in data["jobs"]:
                    if not isinstance(item, dict) or not (job := to_found_job(item)):
                        ctx.report.status = "partial"
                        ctx.report.message = (
                            "Some JSearch records lacked usable job identity or links."
                        )
                        continue
                    job.source_context = {
                        "country": current.country.lower(),
                        "language": current.language,
                    }
                    ctx.found(job.source_job_id, [current.term or current.text])
                    job.country = job.country or _country_of(job, current.country)
                    if job.country and query.places and not matches_places(
                            query.places, job.country, job.location_text):
                        continue
                    fingerprint = (
                        job.source_job_id,
                        job.url,
                        job.description,
                        job.posted_at,
                        job.employer_url,
                        job.country,
                        job.location_text,
                        tuple((o["url"], o["source"]) for o in job.application_options),
                    )
                    if fingerprint in seen:
                        continue
                    seen.add(fingerprint)
                    job.older_copy = (
                        freshness(
                            job.posted_at,
                            job.date_precision,
                            window_start(query.started_at, query.posted_within_hours)
                            - timedelta(hours=self.date_lag_hours),
                        )
                        == "too_old"
                    )
                    yield job
                current.pages += 1
                cursor = data.get("cursor")
                if cursor is not None and not isinstance(cursor, str):
                    self._halted = True
                    raise SourceError(
                        "JSearch returned an invalid continuation; this source stopped."
                    )
                if cursor:
                    if cursor in current.cursors or current.pages >= MAX_PAGES_PER_QUERY:
                        ctx.report.status = "partial"
                        ctx.report.message = (
                            "Some JSearch result pages remain outside this search's allowance."
                        )
                    else:
                        current.cursors.add(cursor)
                        current.cursor = cursor
                        queue.append(current)
        except BudgetExhausted as exc:
            ctx.report.status, ctx.report.message = "partial", exc.message

    def load_details(self, job: FoundJob, ctx: SourceContext) -> FoundJob:
        locale = {
            k: job.source_context[k] for k in ("country", "language") if job.source_context.get(k)
        }
        if "country" not in locale and job.country:
            locale["country"] = job.country.lower()
        if locale.get("country", "").upper() not in COUNTRIES or "," in job.source_job_id:
            raise SourceError("JSearch's lookup country is missing; earlier evidence kept.")
        self._start(ctx)
        body = self._request(f"{API}/job-details", {"job_id": job.source_job_id, **locale}, ctx)
        data = body.get("data")
        matches = (
            [i for i in data if isinstance(i, dict) and i.get("job_id") == job.source_job_id]
            if isinstance(data, list)
            else []
        )
        if len(matches) != 1 or not (full := to_found_job(matches[0])):
            self._halted = True
            raise SourceError(
                "JSearch's details did not match this vacancy; earlier evidence kept."
            )
        # A failed/shorter details response cannot erase already retrieved evidence.
        updates = {
            k: v
            for k, v in dataclasses.asdict(full).items()
            if v not in (None, "", [])
            and k not in {"older_copy", "posted_at", "date_precision", "source_context"}
        }
        if (
            not full.description
            or (not full.description_is_complete and job.description_is_complete)
            or (len(full.description) < len(job.description)
                and (job.description_is_complete or not full.description_is_complete))
        ):
            updates.pop("description", None)
            updates.pop("description_is_complete", None)
        if full.posted_at and (
            not job.posted_at
            or earliest_possible(full.posted_at, full.date_precision)
            < earliest_possible(job.posted_at, job.date_precision)
        ):
            updates.update(posted_at=full.posted_at, date_precision=full.date_precision)
        updates["application_options"] = list(
            {o["url"]: o for o in [*job.application_options, *full.application_options]}.values()
        )
        return dataclasses.replace(job, **updates)


def check_keys(keys: KeyStore) -> KeyCheck:
    key = keys.get(KEY_API_KEY)
    if not key:
        return KeyCheck(False, "Save your direct JSearch key first.")
    source = JSearchSource()
    source._key = key
    source._budget = RequestBudget(
        source.id, source.name, Limits(per_search=1, per_month=MONTHLY_CREDITS)
    )
    http = PoliteClient()
    ctx = SourceContext(
        http, keys, SourceReport(source.id, source.name), lambda: False, lambda message: None
    )
    try:
        remaining, _, paid = _allowance(source._request(USAGE, {"api_id": source.id}, ctx))
        if paid:
            return KeyCheck(True, "JSearch paid plan checked. No job query was sent. Jobcu uses "
                            f"up to {PAID_REQUESTS_PER_DAY} requests for each day a search covers; "
                            "your plan bills them.")
        return KeyCheck(
            bool(remaining),
            f"JSearch Free account checked: {remaining} credits remain. "
            "No job query was sent. "
            + (
                "Enable JSearch under Job sources when ready."
                if remaining
                else "Wait for the allowance to reset on its account page."
            ),
        )
    except (SourceError, BudgetExhausted) as exc:
        return KeyCheck(False, str(exc))
    finally:
        http.close()
