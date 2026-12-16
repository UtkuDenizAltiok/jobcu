"""Adzuna: an official job search API with a free key (Application ID + Application Key).

Free keys allow 25 requests a minute, 250 a day and 2,500 a month, so every request must bring
related ads (SOURCES.md: one general word once brought 6,459 ads in three days, and the budget
ran out before the precise searches did):
- job titles are searched in the ad's title only, most precise first; a title that contains
  another one's words is already found by it ("Hardware Engineer" finds "Hardware Design
  Engineer"), so it isn't asked for again;
- then the person's specialist words anywhere in the ad: single words together in one request
  ("any of these words"), phrases one by one;
- results come by relevance within the window, and each search gets a fair part of what is left
  of this search's requests, so a broad one reads its best ads instead of the newest noise.

The API gives only the start of each ad (~500 characters). Jobcu doesn't read Adzuna's own job
pages: its firewall and robots.txt refuse Jobcu (docs/SOURCES.md). The full
ad comes from the same job on another site when Jobcu finds one (dedupe.py), and for the jobs
worth it, from the person's AI reading it online (jobplace.py).
"""

import logging
import re
from collections.abc import Iterator

import httpx

from jobcu.countries import COUNTRIES
from jobcu.freshness import days_back, parse_iso, window_start
from jobcu.keystore import KeyStore
from jobcu.keywords import SearchTerm
from jobcu.sources.base import FoundJob, JobQuery, JobSource, SourceContext, SourceError
from jobcu.sources.budget import BudgetExhausted, Limits, RequestBudget, share_of_month
from jobcu.sources.http import KeyCheck, client
from jobcu.sources.matching import broadest_titles, matches_places, search_places
from jobcu.text import normalise

log = logging.getLogger(__name__)

API = "https://api.adzuna.com/v1/api/jobs"
KEY_APP_ID = "adzuna_app_id"
KEY_APP_KEY = "adzuna_app_key"
COUNTRIES_COVERED = frozenset({"AT", "BE", "CH", "DE", "ES", "FR", "GB", "IT", "NL", "PL"})
PAGE_SIZE = 50
WORDS_PER_REQUEST = 12
# Adzuna sometimes answers 5xx for one query; only a run of them means Adzuna is really down.
MAX_FAILED_SEARCHES = 3
# A little below Adzuna's limits (250 a day, 2,500 a month), as a safety margin. How many one
# search may use is worked out from what is left this month (see budget.share_of_month).
LIMITS = Limits(per_day=240, per_month=2400)
# The most one search may use: the month's allowance over the owner's 24 searches a month
# (Settings: searches you plan a month). At 60, search 9 left search words out while October
# used 399 of the 2,400.
MOST_PER_SEARCH = 100
# Salaries come in the country's own money.
_CURRENCIES = {"GB": "£", "CH": "CHF ", "PL": "PLN "}
# Some Adzuna feeds strip "<" and ">" from HTML tags without removing the tag names themselves,
# leaving bare markers glued onto words ("pWe are looking for bEngineers /b /p ul liDesigning...").
_HTML_TAG = r"(?:strong|span|div|em|ul|ol|li|h[1-6]|br|p|b)"
_STRIPPED_HTML_MARKER = re.compile(
    r"(?:(?<![A-Za-zÀ-ÖØ-öø-ÿ])/(?:p|li|ul|ol|b|strong|em|h[1-6]|div|span)(?![a-z0-9])"
    r"|br/"
    r"|(?<![A-Za-zÀ-ÖØ-öø-ÿ])/(?:p|li|ul|ol|b|strong|em|h[1-6]|div|span)"
    r"(?:p|li|ul|ol|b|strong|em|h[1-6]|div|span|[A-ZÀ-ÖØ-Þ])"
    r"|^(?:pp|pb|ppb|ulli|olli|h[1-6])(?=[A-ZÀ-ÖØ-Þ]))"
)
_PAIRED_INLINE = re.compile(
    r"(?:^|(?<=[\s(\"'•\-]))(?:(strong|em)([A-Za-zÀ-ÖØ-öø-ÿ][^/]{0,120}?)\s*/\1(?![A-Za-z0-9])"
    r"|(b)([A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿ0-9 ,.:;&\-]{0,120}?)\s*/b(?![A-Za-z0-9]))"
)
_PAIRED_INLINE_GLUED_END = re.compile(
    r"(?:^|(?<=[\s(\"'•\-]))(strong|em|b)([A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿ0-9 -]{0,80}?)"
    r"\s*/\1(?=[a-z])"
)
_BR_TAG = re.compile(rf"br/(?:{_HTML_TAG})*(?=[A-ZÀ-ÖØ-Þ]|[^a-z0-9]|$)")
_CLOSING_TAG = re.compile(
    rf"(?<![A-Za-zÀ-ÖØ-öø-ÿ])/{_HTML_TAG}(?:{_HTML_TAG})*(?=[A-ZÀ-ÖØ-Þ]|[^a-z0-9]|$)"
)
_OPEN_TAG_CHAIN = re.compile(
    r"(?:^|(?<=[\s(\"'•\-]))(?:strong|span|div|em|ul|ol|li|h[1-6]|p|b)+"
    r"(?=(?:[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ]|[A-ZÀ-ÖØ-Þ]{2,}))"
)
_BLOCK_TAG_BEFORE_WORD = re.compile(r"(?:^|(?<=\s))(?:ul|ol|li|h[1-6])(?=\s+[A-ZÀ-ÖØ-Þ])")
_LONE_TAG = re.compile(r"(?:^|(?<=\s))(?:/?(?:p|b|li|ul|ol|h[1-6]|strong|em|div|span))(?=\s|$)")


def clean_description(text: str) -> str:
    """Remove bare angle-bracket-stripped HTML tags when an Adzuna feed emits them, leaving
    normal descriptions untouched."""
    text = text.strip()
    if not text or not _STRIPPED_HTML_MARKER.search(text):
        return text
    cleaned = _BR_TAG.sub(" ", text)
    for _ in range(3):
        updated = _PAIRED_INLINE.sub(lambda m: m.group(2) if m.group(1) else m.group(4), cleaned)
        updated = _PAIRED_INLINE_GLUED_END.sub(r"\2 ", updated)
        if updated == cleaned:
            break
        cleaned = updated
    cleaned = _CLOSING_TAG.sub(" ", cleaned)
    cleaned = _OPEN_TAG_CHAIN.sub("", cleaned)
    cleaned = _BLOCK_TAG_BEFORE_WORD.sub("", cleaned)
    cleaned = _LONE_TAG.sub("", cleaned)
    return " ".join(cleaned.split())


class _OneSearchFailed(Exception):
    """This search word couldn't be asked for; the others still can."""


class AdzunaSource(JobSource):
    id = "adzuna"
    name = "Adzuna"
    kind = "aggregator"
    countries = COUNTRIES_COVERED

    def unavailable_reason(self, keys: KeyStore) -> str | None:
        if not keys.get(KEY_APP_ID) or not keys.get(KEY_APP_KEY):
            return "Adzuna: no keys saved in Settings."
        return None

    def search(self, query: JobQuery, ctx: SourceContext) -> Iterator[FoundJob]:
        limits = share_of_month(self.id, LIMITS, hours=query.posted_within_hours,
                                most=MOST_PER_SEARCH)
        budget = RequestBudget(self.id, self.name, limits)
        credentials = {"app_id": ctx.keys.get(KEY_APP_ID), "app_key": ctx.keys.get(KEY_APP_KEY)}
        start = window_start(query.started_at, query.posted_within_hours)
        countries = [c for c in query.countries if c in COUNTRIES_COVERED]
        locations = [
            (country, place)
            for country in countries
            for place in search_places(query.places, country)
        ]
        if not locations:
            return
        seen: set[str] = set()
        skipped = failed = 0
        plans = [plan_searches(query.terms, country) for country, _ in locations]
        try:
            for number_done, (country, place) in enumerate(locations):
                # Each country or place gets a share of what is left in proportion to its search
                # words (Germany's two languages need more than Ireland's one: search 9 left
                # German words out while Ireland's share went unused), so the first can't use up
                # everything and what one doesn't need goes to the next.
                searches = plans[number_done]
                still_needed = sum(len(plan) for plan in plans[number_done:]) or 1
                share = max(3, ((limits.per_search or 40) - budget.used_this_search)
                            * max(1, len(searches)) // still_needed)
                used_before = budget.used_this_search
                for number, search in enumerate(searches):
                    if ctx.should_stop():
                        return
                    left = share - (budget.used_this_search - used_before)
                    if left <= 0:
                        skipped += len(searches) - number
                        break
                    # A fair part of what is left: precise searches need one page and leave
                    # the rest to the searches after them.
                    pages = max(1, left // (len(searches) - number))
                    try:
                        yield from self._run(search, country, place, credentials, start,
                                             query, budget, ctx, seen, pages)
                    except _OneSearchFailed as exc:
                        failed += 1
                        if failed > MAX_FAILED_SEARCHES:
                            raise SourceError(str(exc)) from exc
                        ctx.report.status = "partial"
                        ctx.report.message = str(exc)
        except BudgetExhausted as exc:
            ctx.report.status = "partial"
            ctx.report.message = exc.message
            return
        if skipped:
            ctx.report.message = (
                f"Adzuna: {skipped} less important search words were left out to stay within "
                "this search's share of its free allowance."
            )

    def _run(self, search, country, place, credentials, start, query, budget, ctx, seen, pages):
        page = 1
        while True:
            params = {
                **credentials,
                **search,
                "results_per_page": PAGE_SIZE,
                "max_days_old": days_back(query.posted_within_hours),
                "sort_by": "relevance",
                "content-type": "application/json",
            }
            if place is not None:
                params["where"] = place.local_name
                params["distance"] = round(place.radius_km or 25)
            budget.spend()
            ctx.report.requests += 1
            try:
                response = ctx.http.get(f"{API}/{country.lower()}/search/{page}", params=params)
            except httpx.HTTPError as exc:
                raise SourceError("Adzuna couldn't be reached.") from exc
            if response.status_code in (401, 403):
                raise SourceError("Adzuna didn't accept the keys. Check them in Settings.")
            if response.status_code == 429:
                raise BudgetExhausted("Adzuna: its usage limit is reached for now.")
            if response.status_code != 200:
                # One search word failing (Adzuna answered 503 on 2026-09-23) must not cost the
                # whole source: the caller tries the next one.
                raise _OneSearchFailed(
                    f"Adzuna answered with a problem (code {response.status_code}), so some "
                    "search words were left out.")
            results = response.json().get("results") or []
            for item in results:
                job = to_found_job(item, country)
                ctx.found(job.source_job_id, request_words(search))
                # Adzuna counts whole days; the window may be hours.
                if job.posted_at is not None and job.posted_at < start:
                    continue
                if job.source_job_id not in seen:
                    seen.add(job.source_job_id)
                    if place is None and query.places and not matches_places(
                            query.places, country, job.location_text):
                        continue
                    yield job
            if len(results) < PAGE_SIZE or page >= pages:
                return
            page += 1


def request_words(search: dict) -> list[str]:
    """The search words one planned request asks for."""
    if "what_or" in search:
        return search["what_or"].split()
    return [text for key in ("title_only", "what_phrase") if (text := search.get(key))]


def plan_searches(terms: list[SearchTerm], country: str) -> list[dict]:
    """The Adzuna requests for one country, most precise first."""
    languages = ["en", *COUNTRIES[country].ad_languages]
    relevant = [t for t in terms if t.language in languages]
    titles = broadest_titles([t.text for t in relevant if t.kind == "job_title"])
    searches: list[dict] = [{"title_only": title} for title in titles]
    first_spelling: dict[str, str] = {}
    for t in relevant:
        if t.kind == "field_or_skill" and normalise(t.text):
            first_spelling.setdefault(normalise(t.text), t.text.strip())
    skills = list(first_spelling.values())
    single = [skill for skill in skills if " " not in skill]
    searches += [{"what_or": " ".join(single[i : i + WORDS_PER_REQUEST])}
                 for i in range(0, len(single), WORDS_PER_REQUEST)]
    searches += [{"what_phrase": skill} for skill in skills if " " in skill]
    return searches


_CONTRACT_TYPES = {
    ("permanent", "full_time"): ["full_time_permanent"],
    ("permanent", "part_time"): ["part_time"],
    ("permanent", None): ["full_time_permanent", "part_time"],
    ("contract", "full_time"): ["fixed_term", "freelance_or_contract"],
    ("contract", "part_time"): ["part_time"],
    ("contract", None): ["fixed_term", "freelance_or_contract", "part_time"],
    (None, "part_time"): ["part_time"],
}


def to_found_job(item: dict, country: str) -> FoundJob:
    location = item.get("location") or {}
    salary = None
    if item.get("salary_min") and item.get("salary_is_predicted") in ("0", 0, None):
        low, high = item["salary_min"], item.get("salary_max")
        currency = _CURRENCIES.get(country, "€")
        salary = f"{currency}{low:,.0f}" + (
            f" – {currency}{high:,.0f}" if high and round(high) != round(low) else "")
    return FoundJob(
        source="adzuna",
        source_job_id=str(item.get("id")),
        url=item.get("redirect_url") or "",
        title=(item.get("title") or "").strip(),
        company=((item.get("company") or {}).get("display_name") or None),
        location_text=location.get("display_name"),
        country=country,
        latitude=item.get("latitude"),
        longitude=item.get("longitude"),
        posted_at=parse_iso(item.get("created")),
        date_precision="exact" if item.get("created") else "unknown",
        description=clean_description(item.get("description") or ""),
        description_is_complete=False,  # Adzuna sends only the start of the ad
        job_types=_CONTRACT_TYPES.get((item.get("contract_type"), item.get("contract_time")), []),
        salary_text=salary,
    )


def check_keys(keys: KeyStore) -> KeyCheck:
    app_id, app_key = keys.get(KEY_APP_ID), keys.get(KEY_APP_KEY)
    if not app_id or not app_key:
        return KeyCheck(False, "Please save both the Application ID and the Application Key.")
    try:
        with client() as http:
            response = http.get(
                f"{API}/gb/search/1",
                params={"app_id": app_id, "app_key": app_key, "results_per_page": 1},
            )
    except httpx.HTTPError as exc:
        # The request address contains the key, so only the error type is logged.
        log.warning("Adzuna key check failed: %s", type(exc).__name__)
        return KeyCheck(False, "Jobcu couldn't reach Adzuna. Check your internet connection.")
    if response.status_code == 200:
        return KeyCheck(True, "Adzuna keys work.")
    if response.status_code in (401, 403):
        return KeyCheck(
            False,
            "Adzuna didn't accept these keys. Check that the Application ID and Application Key "
            "are copied completely and not swapped.",
        )
    if response.status_code == 429:
        return KeyCheck(False, "Adzuna says its usage limit is reached. Try again later.")
    return KeyCheck(
        False, f"Adzuna answered with an unexpected problem (code {response.status_code})."
    )
