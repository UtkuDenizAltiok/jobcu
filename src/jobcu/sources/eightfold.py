"""Eightfold career sites (Infineon, Qualcomm, Ericsson, Vodafone and others), checked
2026-09-24.

An Eightfold career site publishes a sitemap of every open job, `https://{host}/careers/
sitemap.xml?domain={domain}`, with the time each job last changed and its title and place in the
address ("/careers/job/563808972057566-staff-specialist-scenario-planning-dresden"). Each job's
page carries the standard job data (schema.org JobPosting): the exact posting time, the place,
the full ad and the closing date. Their robots.txt closes most of the site but explicitly allows
`/careers` for every crawler.

Jobcu reads the sitemap and keeps the jobs changed since the window began. It opens the pages of
those whose address matches the search words; the others go by their address's words (title and
town) to the person's AI with the other career-site titles the words miss, and a page is opened
only for a job the AI keeps (`load_details`). Employers name their jobs their own way: in 23
searches up to 1 December 2026 the search words matched no recent Infineon, STMicroelectronics or
Eaton address ("staff engineer product application munich"), and Eightfold gave no job at all.
The board is written "host/domain", for example "jobs.infineon.com/infineon.com".
"""

import dataclasses
import logging
import re
import threading
import xml.etree.ElementTree as ElementTree
from collections.abc import Iterator
from datetime import datetime, timedelta
from urllib.parse import unquote

from jobcu.freshness import parse_iso
from jobcu.jobposting import find_job_posting
from jobcu.sources.base import FoundJob, JobQuery, SourceContext, SourceError
from jobcu.sources.careers import CareerSystemSource, Employer
from jobcu.sources.matching import term_matches
from jobcu.sources.sitemaps import posting_country

log = logging.getLogger(__name__)

_NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
_JOB = re.compile(r"/careers/job/(?P<id>\d+)-?(?P<slug>[^?]*)")
# Eightfold sitemaps normally rebuild once a day; if every entry's lastmod is older than two full
# days before the search window began, the employer's sitemap itself has stopped refreshing.
STALE_SITEMAP_MARGIN = timedelta(days=2)


class EightfoldSource(CareerSystemSource):
    id = "eightfold"
    detail_cache_version = 2  # retain separate original JobPosting requirements
    name = "Company career sites (Eightfold)"
    system = "eightfold"
    parallel = 4  # every employer has its own host

    def search(self, query: JobQuery, ctx: SourceContext) -> Iterator[FoundJob]:
        self._stale_lock = threading.Lock()
        self._stale: list[str] = []
        yield from super().search(query, ctx)
        with self._stale_lock:
            stale = sorted(dict.fromkeys(self._stale))
        if stale:
            noun = "1 company's job list" if len(stale) == 1 else (
                f"{len(stale)} companies' job lists")
            shown = ", ".join(stale[:5]) + ("…" if len(stale) > 5 else "")
            note = (f"{self.name}: {noun} had no updates since before your search window "
                    f"({shown}); their job lists may not have been refreshed recently.")
            ctx.report.message = f"{ctx.report.message} {note}" if ctx.report.message else note
            if ctx.report.status == "ok":
                ctx.note(note)

    def list_jobs(self, employer: Employer, ctx: SourceContext, *, countries=None, start=None,
                  terms=None) -> Iterator[FoundJob]:
        host, _, domain = employer.board.partition("/")
        sitemap = f"https://{host}/careers/sitemap.xml?domain={domain or host}"
        if not self.allowed(sitemap, ctx):
            raise SourceError(f"{employer.name}'s career site doesn't allow automated reading.")
        try:
            root = ElementTree.fromstring(self.get(sitemap, ctx).text)
        except ElementTree.ParseError:
            raise SourceError(f"{employer.name}'s job list couldn't be read.") from None
        since = start - timedelta(days=1) if start else None
        newest: datetime | None = None
        for entry in root.iter(f"{_NS}url"):
            url = (entry.findtext(f"{_NS}loc") or "").strip()
            found = _JOB.search(url)
            if not found:
                continue
            words = " ".join(unquote(found.group("slug")).replace("-", " ").split())
            changed = parse_iso((entry.findtext(f"{_NS}lastmod") or "").strip())
            if changed is not None and (newest is None or changed > newest):
                newest = changed
            # The address's words name the title and the place ("staff engineer product
            # application munich").
            listed = FoundJob(source="eightfold", source_job_id=f"{host}/{found.group('id')}",
                              url=url, title=words, company=employer.name, location_text=words)
            if start is None and terms is None:
                yield listed  # the directory check: the address says enough about the place
                continue
            if since and changed and changed < since:
                continue
            if terms and not any(term_matches(term.text, words) for term in terms
                                 if term.kind == "job_title"):
                # Its address's words go to the person's AI with the other titles the search
                # words miss (careers.keep_job); its page waits until the AI keeps it.
                yield listed
                continue
            job = self._read(listed, ctx)
            if job is not None:
                yield job
        if start is not None and newest is not None and newest < start - STALE_SITEMAP_MARGIN:
            log.info("%s: %s's sitemap hasn't updated since %s (before window %s)",
                     self.name, employer.name, newest.date().isoformat(), start.date().isoformat())
            if (lock := getattr(self, "_stale_lock", None)) is not None:
                with lock:
                    self._stale.append(employer.name)

    def load_details(self, job: FoundJob, ctx: SourceContext) -> FoundJob:
        """The page of a job listed by its address alone, once the person's AI kept it."""
        if job.description_is_complete:
            return job
        return self._read(job, ctx) or job

    def _read(self, job: FoundJob, ctx: SourceContext) -> FoundJob | None:
        """The job with its page's title, place, dates and whole ad; None when the page has
        no job data."""
        try:
            posting = find_job_posting(self.get(job.url, ctx).text)
        except SourceError:
            return None
        if posting is None or not posting.title:
            return None
        return dataclasses.replace(
            job,
            title=posting.title,
            location_text=posting.location_text or job.location_text,
            # The page's own country: an address's town can be another town of that name
            # (Applied Materials' "gloucester ma" in Massachusetts read as Gloucester, England).
            country=posting_country(posting) or job.country,
            posted_at=posting.date_posted,
            date_precision=("exact" if posting.date_has_time else "day")
            if posting.date_posted else "unknown",
            description=posting.description,
            description_is_complete=posting.description_is_complete,
            job_types=posting.job_types,
            work_mode="remote" if posting.remote else None,
            closes_at=posting.valid_through,
        )
