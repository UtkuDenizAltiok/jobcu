"""What every job source has in common.

Each source is an isolated module that turns its own format into `FoundJob`s. A source
that fails only marks itself as failed in the report; the search carries on.
"""

from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from threading import Event
from typing import Literal

from jobcu.keystore import KeyStore
from jobcu.keywords import SearchTerm
from jobcu.location import Place
from jobcu.settings import JobType
from jobcu.sources.http import PoliteClient
from jobcu.text import decode_references, strip_invisible

DatePrecision = Literal["exact", "day", "unknown"]
WorkMode = Literal["remote", "hybrid", "on_site"]
SourceKind = Literal["employer", "linkedin", "job_board", "aggregator"]
SourceStatus = Literal["ok", "partial", "failed", "unavailable", "skipped"]


@dataclass
class FoundJob:
    """One job ad as one source shows it. Several of these may describe the same real job."""

    source: str
    source_job_id: str
    url: str
    title: str
    company: str | None = None
    location_text: str | None = None
    country: str | None = None  # ISO code, when the source says it
    latitude: float | None = None
    longitude: float | None = None
    posted_at: datetime | None = None  # timezone-aware
    date_precision: DatePrecision = "unknown"
    description: str = ""
    description_is_complete: bool = False
    job_types: list[JobType] = field(default_factory=list)  # as stated by the source
    work_mode: WorkMode | None = None  # as stated by the source
    employer_url: str | None = None  # the employer's own page or career system, if known
    # The company's own website as the source names it: not a page of this job. Offered when
    # none of the job's links can take the person's application.
    employer_site: str | None = None
    salary_text: str | None = None
    via: str | None = None  # e.g. "Found through Reed" for career-system jobs
    closes_at: datetime | None = None  # when applications close, if the source says (aware)
    # A career site's title that none of the search words match: the person's AI looks at the
    # title before rejecting it as clearly unrelated; unreviewed titles remain for matching.
    title_unmatched: bool = False
    # Older employer copies are retained only as freshness evidence, never shown or counted.
    # A newer board date cannot make the same employer vacancy fresh again.
    older_copy: bool = False
    # Supplied alternative application destinations, not discovered by redirect probing.
    application_options: list[dict[str, str]] = field(default_factory=list)
    # Lookup locale for opaque source IDs; not evidence of the workplace's country/language.
    # A career site's own word that several of its listings are one vacancy (`requisition`),
    # and the language of this listing's page (`language`), when one job is listed per language.
    source_context: dict[str, str] = field(default_factory=dict)
    # The search words that brought this ad: those of the requests a job site answered with it,
    # or, for a list read whole, those that match its title or text (wordyield.py). Empty for
    # a title no word matched, which only the title check let in.
    found_by: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        # These are plain text whatever the reader. A reader that takes a site's value as it
        # comes (Adzuna's ad text: "&nbsp;", Reed's "\t ACME LTD") or a site that escapes its
        # job data twice would otherwise show raw whitespace/references and split duplicate copies.
        for name in _PLAIN_TEXT:
            value = getattr(self, name)
            if value:
                cleaned = decode_references(value) if "&" in value else value
                cleaned = strip_invisible(cleaned)
                if name in _SINGLE_LINE_TEXT:
                    cleaned = " ".join(cleaned.split())
                if cleaned != value:
                    setattr(self, name, cleaned)


_PLAIN_TEXT = ("title", "company", "location_text", "description", "salary_text")
_SINGLE_LINE_TEXT = frozenset({"title", "company", "location_text", "salary_text"})


@dataclass
class JobQuery:
    """What every source is asked for in one search."""

    countries: list[str]
    places: list[Place]
    terms: list[SearchTerm]
    posted_within_hours: int
    started_at: datetime


@dataclass
class SourceReport:
    source: str
    name: str
    status: SourceStatus = "ok"
    jobs_found: int = 0
    requests: int = 0
    message: str = ""


@dataclass
class SourceContext:
    http: PoliteClient
    keys: KeyStore
    report: SourceReport
    should_stop: Callable[[], bool]
    note: Callable[[str], None]
    # When the search began; None outside a search. Lists remembered for dating (listmemory)
    # are read as of this moment, so a search that runs past midnight and a twin search that
    # reads the same answers hours later (tools/twin_search.py) date a newly listed job alike.
    started_at: datetime | None = None
    # The words of each request a site answered with an ad, by the ad's ID on that site.
    words_found: dict[str, list[list[str]]] = field(default_factory=dict)
    # Optional hook for a source to retry temporarily refused sites in the background while the
    # rest of the search runs (careers.py, pipeline.py). None outside live full searches.
    defer_retry: Callable[[Callable[[Event], list[FoundJob]]], None] | None = None

    def found(self, source_job_id, words: list[str]) -> None:
        """A site answered a request for these search words (several when one request asks for
        any of them) with this ad, whether or not the ad was new in this search."""
        if source_job_id is not None and words:
            asked = self.words_found.setdefault(str(source_job_id), [])
            if words not in asked:
                asked.append(list(words))


class JobSource(ABC):
    id: str
    name: str
    kind: SourceKind
    # Increment when a reader correction makes its old cached evidence unsafe to reuse.
    detail_cache_version = 1
    # A reader may recover publication/deadline metadata despite complete list text.
    details_supply_dates = False
    # Readers without deadline data can request only a missing publication date.
    details_supply_posted_date = False
    # Some list responses omit workplace fields which the same source's details can supply.
    details_supply_locations = False
    # Hours by which this source lists ads after their date. It looks that much further back, so
    # an older copy shows that an ad found fresh elsewhere is a repost; ads dated before
    # "Posted within" began never count (filters.py).
    date_lag_hours = 0
    countries: frozenset[str] | None = None  # None means every supported country

    def covers(self, query: JobQuery) -> bool:
        return self.countries is None or bool(self.countries & set(query.countries))

    def unavailable_reason(self, keys: KeyStore) -> str | None:
        """Why this source can't run now (e.g. a missing key), or None."""
        return None

    @abstractmethod
    def search(self, query: JobQuery, ctx: SourceContext) -> Iterator[FoundJob]:
        """Yield the jobs this source finds (short versions are fine). Raise SourceError."""

    def load_details(self, job: FoundJob, ctx: SourceContext) -> FoundJob:
        """Fetch the full ad for a job that is still in the running. Default: nothing to add."""
        return job


class SourceError(Exception):
    """A plain-language problem with one source. Other sources are not affected."""
