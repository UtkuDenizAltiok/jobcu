"""The job-finding part of a search: collecting from sources, duplicates, filters, full ads,
scoring and the result cards. search.py runs these steps and reports progress."""

import dataclasses
import json
import logging
import math
import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import datetime, timedelta

from jobcu import applications, jobplace, jobstore, travel, wordyield
from jobcu import places as place_list
from jobcu.countries import COUNTRIES
from jobcu.dedupe import (
    SOURCE_KIND_RANK,
    JobGroup,
    group_duplicates,
    normal_company,
    normal_title,
)
from jobcu.filters import REASONS, condition_fit, first_posted_by_employer, job_types_of
from jobcu.freshness import earliest_possible, freshness, parse_iso, window_start
from jobcu.jobstore import JobState
from jobcu.location import TOWN_KINDS, LocationPlan
from jobcu.placenames import countries_in
from jobcu.scoring import (
    LEGACY_ONLINE_NOTE,
    ONLINE_NOTE,
    PARTS,
    ROLE_REVIEW_NOTE,
    SPONSORSHIP_NOTE,
    evidence_priority,
    person_levels,
)
from jobcu.sources import all_sources
from jobcu.sources.base import (
    FoundJob,
    JobQuery,
    JobSource,
    SourceContext,
    SourceError,
    SourceReport,
)
from jobcu.sources.budget import BudgetExhausted
from jobcu.sources.http import Blocked, PoliteClient, RequestStopped
from jobcu.text import normalise

log = logging.getLogger(__name__)


@dataclasses.dataclass
class DeferredRetry:
    """A source retrying temporarily refused sites in the background while the rest of the search
    runs (careers.py)."""

    source_id: str
    source_name: str
    report: SourceReport
    thread: threading.Thread
    cancel: threading.Event
    done: threading.Event = dataclasses.field(default_factory=threading.Event)
    jobs: list[FoundJob] = dataclasses.field(default_factory=list)


class Collected:
    def __init__(self, jobs, reports, sources, pending_retries: list[DeferredRetry] | None = None):
        self.jobs: list[FoundJob] = jobs
        self.reports: list[SourceReport] = reports
        self.sources: dict[str, JobSource] = sources
        self.pending_retries: list[DeferredRetry] = list(pending_retries or ())

    @property
    def ads_found(self) -> int:
        """The ads found fresh: older copies only help to date the others."""
        return sum(1 for job in self.jobs if not job.older_copy)

    def cancel_retries(self, timeout: float = 5.0) -> None:
        """Stop and join any background source retries before closing the search's HTTP client."""
        for retry in self.pending_retries:
            retry.cancel.set()
        for retry in self.pending_retries:
            if retry.thread.is_alive():
                retry.thread.join(timeout=timeout)


def collect(query: JobQuery, http: PoliteClient, keys, disabled: list[str], run) -> Collected:
    """Ask every source at the same time. A failing source never stops the others."""
    sources = all_sources()
    reports: list[SourceReport] = []
    active: list[tuple[JobSource, SourceReport]] = []
    for source in sources:
        report = SourceReport(source.id, source.name)
        reports.append(report)
        if source.id in disabled:
            report.status, report.message = "skipped", "Switched off in Settings."
        elif not source.covers(query):
            report.status, report.message = "skipped", "Doesn't cover the countries searched."
        elif reason := source.unavailable_reason(keys):
            report.status, report.message = "unavailable", reason
        else:
            active.append((source, report))

    found: dict[str, list[FoundJob]] = {}
    pending_retries: list[DeferredRetry] = []
    retries_lock = threading.Lock()

    def progress() -> None:
        run.update("sources", "running", " · ".join(f"{r.name}: {r.jobs_found}" for _, r in active))

    def run_one(source: JobSource, report: SourceReport) -> None:
        def schedule_retry(retry_fn) -> None:
            cancel = threading.Event()
            done = threading.Event()
            entry: list[DeferredRetry] = []

            def worker() -> None:
                began_retry = time.monotonic()
                try:
                    late = retry_fn(cancel)
                    try:
                        wordyield.attach(late, ctx.words_found, query.terms)
                    except Exception:
                        log.exception("The search words behind %s's late ads couldn't be noted",
                                      source.id)
                    entry[0].jobs = late
                    report.jobs_found += sum(1 for job in late if not job.older_copy)
                    log.info("Source %s late retry %s after %.0f s: +%d jobs, %d total requests%s",
                             source.id, report.status, time.monotonic() - began_retry,
                             sum(1 for job in late if not job.older_copy), report.requests,
                             f" ({report.message})" if report.message else "")
                except RequestStopped:
                    pass
                except Exception:
                    log.exception("Background retry for %s failed", source.id)
                finally:
                    done.set()

            thread = threading.Thread(target=worker, name=f"retry-{source.id}", daemon=True)
            retry = DeferredRetry(source.id, source.name, report, thread, cancel, done)
            entry.append(retry)
            with retries_lock:
                pending_retries.append(retry)
            thread.start()

        ctx = SourceContext(
            http, keys, report, lambda: run.stop_requested, run.note,
            started_at=query.started_at,
            defer_retry=(schedule_retry if getattr(http, "_replay", None) is None else None),
        )
        began = time.monotonic()
        jobs: list[FoundJob] = []
        try:
            for job in source.search(query, ctx):
                jobs.append(job)
                if not job.older_copy:
                    report.jobs_found += 1
                    if report.jobs_found % 10 == 0:
                        progress()
        except RequestStopped:
            report.status = "partial" if jobs else "skipped"
            report.message = "Stopped before more requests were sent."
        except Blocked:
            report.status = "unavailable"
            report.message = "Refused Jobcu's requests right now, so it was skipped."
        except SourceError as exc:
            report.status, report.message = "failed", str(exc)
        except Exception:
            log.exception("Source %s failed", source.id)
            report.status, report.message = "failed", "Had an unexpected problem."
        report.jobs_found = sum(1 for job in jobs if not job.older_copy)
        # Which source made a search slow, and how each one ended.
        log.info("Source %s %s after %.0f s: %d jobs, %d requests%s", source.id, report.status,
                 time.monotonic() - began, report.jobs_found, report.requests,
                 f" ({report.message})" if report.message else "")
        try:
            wordyield.attach(jobs, ctx.words_found, query.terms)
        except Exception:  # a measurement only: it never costs a source its jobs
            log.exception("The search words behind %s's ads couldn't be noted", source.id)
        found[source.id] = jobs
        progress()

    if active:
        with ThreadPoolExecutor(max_workers=len(active), thread_name_prefix="source") as pool:
            list(pool.map(lambda pair: run_one(*pair), active))
    jobs = [job for source, _ in active for job in found.get(source.id, [])]
    return Collected(jobs, reports, {s.id: s for s in sources}, pending_retries=pending_retries)


def collected_again(reports: list[dict]) -> Collected:
    """An earlier search's sources, to read more full ads after that search has ended."""
    sources = all_sources()
    return Collected([], [SourceReport(**report) for report in reports],
                     {source.id: source for source in sources})


def make_groups(collected: Collected) -> list[JobGroup]:
    """The different jobs. A career site's older copy stays in a group only to give it its
    earliest date when another source found the job fresh; a group of older copies alone is no
    job of this search. Different employer requisitions stay separate; an older copy with the
    exact same source ID still establishes the original date."""
    kinds = {source_id: source.kind for source_id, source in collected.sources.items()}
    groups = group_duplicates(collected.jobs, kinds)
    kept: list[JobGroup] = []
    position: dict[int, int] = {}
    for index, group in enumerate(groups):
        fresh_sources = {copy.source for copy in group.copies if not copy.older_copy}
        if not fresh_sources:
            continue
        fresh_ids = {(copy.source, copy.source_job_id) for copy in group.copies
                     if not copy.older_copy and copy.source_job_id}
        copies = [copy for copy in group.copies
                  if not copy.older_copy or copy.source not in fresh_sources
                  or (copy.source_job_id and (copy.source, copy.source_job_id) in fresh_ids)]
        position[index] = len(kept)
        kept.append(group if len(copies) == len(group.copies)
                    else dataclasses.replace(group, copies=copies))
    return [dataclasses.replace(group, possible_duplicate_of=position.get(
        group.possible_duplicate_of)) for group in kept]


def prefer_language_versions(groups: list[JobGroup], profile) -> list[JobGroup]:
    """Of one vacancy's ads in several languages (a career site lists the job once per
    language, `FoundJob.source_context`), keeps the one the person reads best: by their level
    in its language, then the job country's own language, then the first listed.

    The versions say the same. Scored in a language the person lacks, the ad's language reads
    as a need although the employer wrote the ad in theirs too: the same job came as two cards
    12 points apart (November 2026). Versions with one text, or without a known language, stay
    as they are."""
    levels = person_levels(profile) if profile is not None else {}
    kept: list[JobGroup] = []
    for group in groups:
        versions: dict[tuple[str, str], list[FoundJob]] = {}
        for copy in group.copies:
            vacancy = copy.source_context.get("requisition")
            if vacancy and copy.source_context.get("language"):
                versions.setdefault((copy.source, vacancy), []).append(copy)
        dropped: set[int] = set()
        for copies in versions.values():
            if len({copy.source_context["language"] for copy in copies}) < 2:
                continue

            def rank(copy: FoundJob) -> tuple[int, bool]:
                language = copy.source_context["language"]
                country = COUNTRIES.get(copy.country or "")
                return levels.get(language, 0), bool(country and language in country.ad_languages)

            best = max(copies, key=rank)
            dropped.update(id(copy) for copy in copies if copy is not best)
        kept.append(group if not dropped else dataclasses.replace(
            group, copies=[copy for copy in group.copies if id(copy) not in dropped]))
    return kept


def _complete_ad(job: FoundJob) -> bool:
    return bool(job.description_is_complete and (job.description or "").strip())


def load_full_ads(groups, indexes, collected: Collected, http, keys, run) -> None:
    """Reuse full text across matched copies, then try available readers until one succeeds.

    Scores are never reused. Each source stays serial, independent sources run together,
    and failed/empty/incomplete responses leave the job available with its existing evidence.
    """
    reports = {r.source: r for r in collected.reports}
    pending: dict[int, list[int]] = {}
    remembered = 0

    def date_reader(copy):
        source = collected.sources.get(copy.source)
        return (((copy.posted_at is None or copy.closes_at is None)
                 and getattr(source, "details_supply_dates", False))
                or (copy.posted_at is None
                    and getattr(source, "details_supply_posted_date", False)))

    def location_reader(copy):
        return ((not copy.country or not copy.location_text)
                and getattr(collected.sources.get(copy.source), "details_supply_locations", False))

    def metadata_reader(copy):
        return date_reader(copy) or location_reader(copy)

    for index in dict.fromkeys(indexes):
        if run.stop_requested:
            return
        group = groups[index]
        # A completeness flag without text is not usable evidence.
        group.copies = [dataclasses.replace(c, description_is_complete=False)
                        if c.description_is_complete and not _complete_ad(c) else c
                        for c in group.copies]
        if (_complete_ad(group.best_description_copy)
                and not any(metadata_reader(copy) for copy in group.copies)):
            continue
        order = sorted(range(len(group.copies)), key=lambda i: SOURCE_KIND_RANK.get(
            group.source_kinds.get(group.copies[i].source,
                                   getattr(collected.sources.get(group.copies[i].source),
                                           "kind", "aggregator")), 3))
        metadata_checked = set()
        for copy_index in order:
            if (_complete_ad(group.best_description_copy)
                    and not metadata_reader(group.copies[copy_index])):
                continue
            try:
                copy = group.copies[copy_index]
                reader = collected.sources.get(copy.source)
                known = jobstore.remembered_ad(
                    copy, reader_version=getattr(reader, "detail_cache_version", 1)
                )
            except Exception:
                log.exception("Reading remembered full-ad evidence failed")
                continue
            if known is not None and _complete_ad(known):
                if _complete_ad(copy):
                    # Fresh list text outranks cached text from the same requisition.
                    known = dataclasses.replace(
                        copy, posted_at=copy.posted_at or known.posted_at,
                        date_precision=(copy.date_precision if copy.posted_at
                                        else known.date_precision),
                        closes_at=copy.closes_at or known.closes_at,
                        # Do not carry a cached country/town across an explicitly changed
                        # workplace. The detail reader can resolve the new location instead.
                        country=copy.country or (known.country if (
                            not copy.location_text or copy.location_text == known.location_text
                        ) else None),
                        location_text=copy.location_text or (known.location_text if (
                            not copy.country or copy.country == known.country
                        ) else None),
                    )
                if not location_reader(known):
                    metadata_checked.add(copy_index)
                group.copies[copy_index] = known
                remembered += 1
        if (_complete_ad(group.best_description_copy) and not any(
                metadata_reader(copy) and i not in metadata_checked
                for i, copy in enumerate(group.copies))):
            continue
        options, seen = [], set()
        for copy_index in order:
            copy = group.copies[copy_index]
            identity = (copy.source, copy.source_job_id,
                        None if copy.source_job_id else copy.url)
            source, report = collected.sources.get(copy.source), reports.get(copy.source)
            if (_complete_ad(group.best_description_copy)
                    and (not metadata_reader(copy) or copy_index in metadata_checked)):
                continue
            # A reader whose details can't add to a partial text is asked only for missing
            # dates or places (JSearch's paid details repeat a short text word for word).
            if (source is not None and not (metadata_reader(copy)
                                            and copy_index not in metadata_checked)
                    and not getattr(source, "details_may_complete", lambda job: True)(copy)):
                continue
            if (identity in seen or source is None or report is None
                    or type(source).load_details is JobSource.load_details
                    or report.status in {"skipped", "unavailable"}
                    or source.unavailable_reason(keys)):
                continue
            seen.add(identity)
            options.append(copy_index)
        if options:
            pending[index] = options
    total = len(pending)
    known_note = f", {remembered} already known" if remembered else ""
    if not total:
        run.update("details", "done", f"Nothing more to read{known_note}")
        return
    lock = threading.Lock()
    stopped = threading.Event()
    exhausted: set[str] = set()
    done, tried = [0], [0]
    completed = set()

    def run_source(source_id: str, items: list[tuple[int, int]]) -> None:
        source = collected.sources[source_id]
        ctx = SourceContext(http, keys, reports[source_id],
                            lambda: run.stop_requested or stopped.is_set(), run.note)
        for index, copy_index in items:
            if ctx.should_stop():
                return
            copy = groups[index].copies[copy_index]
            if source_id not in exhausted:
                try:
                    # Adapters may mutate their argument. Failed or mismatched responses
                    # must not mutate the retained copy or change its remembered identity.
                    requested = dataclasses.replace(copy, job_types=list(copy.job_types))
                    full = source.load_details(requested, ctx)
                    if ((full.source, full.source_job_id) != (copy.source, copy.source_job_id)
                            or (not copy.source_job_id and full.url != copy.url)):
                        raise SourceError("The full-ad response did not match the requested copy.")
                    if (not (full.description or "").strip()
                            or (not full.description_is_complete
                                and len(full.description) < len(copy.description))):
                        full = dataclasses.replace(full, description=copy.description,
                                                   description_is_complete=False)
                    groups[index].copies[copy_index] = full
                    try:
                        if not (metadata_reader(copy) and full is requested):
                            # A reader returning its unchanged argument after failure does not
                            # establish a successful metadata check, even with complete list text.
                            jobstore.remember_ad(full, reader_version=source.detail_cache_version)
                    except Exception:
                        log.exception("Keeping full-ad evidence for later searches failed")
                except RequestStopped:
                    stopped.set()
                    return
                except BudgetExhausted as exc:
                    exhausted.add(source_id)
                    reports[source_id].status, reports[source_id].message = "partial", exc.message
                except (Blocked, SourceError):
                    log.info("Full-ad reader %s could not supply this copy", source_id)
                except Exception:
                    log.exception("Reading a full ad from %s failed", source_id)
            complete = _complete_ad(groups[index].best_description_copy)
            with lock:
                tried[0] += 1
                if not pending[index] or (complete and not any(
                        metadata_reader(groups[index].copies[n]) for n in pending[index])):
                    completed.add(index)
                    done[0] = len(completed)
                if tried[0] % 5 == 0 or done[0] == total:
                    run.update("details", "running", f"{done[0]} of {total} jobs checked for full "
                               f"ads, {tried[0]} copies checked{known_note}")

    while pending and not run.stop_requested and not stopped.is_set():
        work: dict[str, list[tuple[int, int]]] = {}
        for index, options in pending.items():
            copy_index = options.pop(0)
            work.setdefault(groups[index].copies[copy_index].source, []).append((index, copy_index))
        with ThreadPoolExecutor(max_workers=len(work), thread_name_prefix="details") as pool:
            list(pool.map(lambda pair: run_source(*pair), work.items()))
        pending = {i: options for i, options in pending.items() if options and (
            not _complete_ad(groups[i].best_description_copy)
            or any(metadata_reader(groups[i].copies[n]) for n in options))}


def newest_first(groups: list[JobGroup], indexes: list[int]) -> list[int]:
    def key(index: int):
        posted = groups[index].posted_at
        return (posted is None, -(posted.timestamp() if posted else 0))

    return sorted(indexes, key=key)


def readable_place(job: FoundJob) -> str | None:
    """The job's place as its job site wrote it, with the town added when that's only a
    postcode ("CB22 4QR" → "CB22 4QR, near Whittlesford")."""
    text = job.location_text
    town = place_list.postcode_town(text, job.country) if text else None
    if town is None or normalise(town.name) in normalise(text):
        return text
    return f"{text}, near {town.name}"


def _unchecked_place_notes(plan: LocationPlan) -> list[str]:
    """Unchecked place notes in `not_checked_yet`, ignoring saved non-place preferences."""
    about_job = {c.text for c in plan.conditions if c.kind == "about_job"}
    return [text for text in plan.not_checked_yet if text not in about_job]


def unchecked_location_conditions(group: JobGroup, plan: LocationPlan) -> list[str]:
    """Hard location conditions must pass before scoring; unknown is not a pass.

    An unread condition is still a request the person made. Turning a condition off is
    explicit; failure to interpret or research it cannot silently remove the scoring gate.
    """
    return [*_unchecked_place_notes(plan), *(c.understood_as for c in plan.conditions
            if not c.switched_off and c.kind != "about_job"
            and (c.status == "not_checked" or condition_fit(c, group) != "yes"))]


def location_gate_view(snapshot: dict) -> None:
    """Apply today's admission rule to a response copy, without rewriting saved history.

    A saved card whose hard location condition is unchecked must not appear as a qualifying
    match: it moves to the cards waiting for location evidence, with its score kept for order.
    Conversely, cards from earlier saves that waited only on non-location preferences (`about_job`
    texts that used to land in `not_checked_yet`) return to the main sections on view.
    The recorded checks, not a guessed journey or a fresh provider request, decide this view.
    """
    result = snapshot.get("result") or {}
    jobs, plan = result.get("jobs"), result.get("location") or {}
    if not jobs:
        return
    about_job_texts = {
        c.get("text") for c in plan.get("conditions", [])
        if c.get("kind") == "about_job" and c.get("text")
    }
    raw_unread = list(plan.get("not_checked_yet") or [])
    place_unread = [t for t in raw_unread if t not in about_job_texts]
    had_about_job_unread = len(place_unread) < len(raw_unread)
    if had_about_job_unread:
        plan["not_checked_yet"] = place_unread
    hard = [c for c in plan.get("conditions", [])
            if not c.get("switched_off") and c.get("kind") != "about_job"]
    unread = bool(place_unread) or any(c.get("status") == "not_checked" for c in hard)
    pending = list(jobs.get("location_unchecked", []))
    if had_about_job_unread and not unread and pending:
        still_pending = []
        promoted_dated, promoted_undated = [], []
        for card in pending:
            checks = [c for c in card.get("location_checks", [])
                      if not (c.get("status") == "unclear" and c.get("label") in about_job_texts)]
            if hard and any(c.get("status") == "unclear" for c in checks):
                still_pending.append({**card, "location_checks": checks})
            else:
                restored = {**card, "location_pending": False, "location_checks": checks}
                if restored.get("date_known") is False:
                    promoted_undated.append(restored)
                else:
                    promoted_dated.append(restored)
        if promoted_dated:
            jobs["cards"] = sort_cards([*jobs.get("cards", []), *promoted_dated])
        if promoted_undated:
            jobs["date_unknown"] = sort_cards([*jobs.get("date_unknown", []), *promoted_undated])
        pending = still_pending
    if not hard and not unread:
        if had_about_job_unread:
            jobs["location_unchecked"] = pending
            jobs.setdefault("counts", {})["location_unchecked"] = len(pending)
        return
    for section in ("cards", "date_unknown"):
        kept = []
        for card in jobs.get(section, []):
            unknown = unread or any(c.get("status") == "unclear"
                                    for c in card.get("location_checks", []))
            if unknown:
                # Its score still shows the job's own fit; the section says it isn't a match.
                pending.append({**card, "location_pending": True})
            else:
                kept.append(card)
        jobs[section] = kept
    jobs["location_unchecked"] = pending
    jobs.setdefault("counts", {})["location_unchecked"] = len(pending)


def history_view(snapshot: dict) -> None:
    """Reflect confirmed copy links and repost age without rewriting saved assessments."""
    jobs = (snapshot.get("result") or {}).get("jobs")
    if not jobs:
        return
    sections = [s for s in ("cards", "date_unknown", "location_unchecked") if s in jobs]
    cards = [card for section in sections for card in jobs[section]]
    if not cards:
        return
    canonical = jobstore.canonical_ids([c["job_id"] for c in cards])
    seen = jobstore.first_assessed(list(canonical.values()))
    started = parse_iso(snapshot.get("started_at"))
    hours = (snapshot.get("form") or {}).get("posted_within_hours")
    start = window_start(started, hours) if started and hours else None
    groups = {}
    for section in sections:
        for card in jobs[section]:
            root = canonical[card["job_id"]]
            # New cards have no saved ID until the last site answers. Their shared
            # placeholder (0) says nothing about whether they are the same vacancy.
            key = (root, 0 if root else len(groups))
            groups.setdefault(key, []).append((section, card))

    def too_old(card) -> bool:
        # Saved before "Posted within" became strict (filters._reason): ads sites listed late.
        return bool(start) and freshness(parse_iso(card.get("posted_at")),
                                         card.get("date_precision") or "unknown",
                                         start) == "too_old"

    def shown_before(first, card) -> bool:
        # The search's own rule (filters._reason): shown by an earlier search, whatever its date
        # says. Saved results made before the rule follow it.
        return bool(started and start and first and first < started)

    if (len(groups) == len(cards) and all(canonical[c["job_id"]] == c["job_id"] for c in cards)
            and not any(start and seen.get(root) and seen[root] < start for root, _ in groups)
            and not any(c.get("is_new") and started and seen.get(c["job_id"])
                        and seen[c["job_id"]] < started for c in cards)
            and not any(shown_before(seen.get(c["job_id"]), c) for c in cards)
            and not any(too_old(c) for c in cards)):
        return
    for section in sections:
        jobs[section] = []
    reposts, earlier, older, combined = 0, 0, 0, 0
    for (root, _), entries in groups.items():
        first = seen.get(root)
        combined += len(entries) - 1
        # Listed as reposted on purpose (search._reposts_to_assess): Jobcu showed it long before.
        listed_again = any(card.get("reposted") for _, card in entries)
        if start and first and first < start and not listed_again:
            reposts += 1
            continue
        if not listed_again and any(shown_before(first, card) for _, card in entries):
            earlier += 1
            continue
        if all(too_old(card) for _, card in entries):
            older += 1
            continue
        section, original = min(entries, key=lambda pair: (
            applications.opaque((pair[1].get("main_link") or {}).get("url")),
            pair[1].get("summary_only", True), pair[1]["job_id"] != root))
        card = {**original, "job_id": root}
        if started and first and first < started:
            card["is_new"] = False
        if len(entries) > 1:
            links = []
            main = card.get("main_link") or {}
            urls = {main.get("url")}
            for _, copy in entries:
                for link in [copy.get("main_link") or {}, *copy.get("also_on", [])]:
                    if link.get("url") and link["url"] not in urls:
                        urls.add(link["url"])
                        links.append(link)
            card["also_on"] = links
            assessments = {json.dumps([c.get("score"), c.get("parts"), c.get("limits")],
                                      sort_keys=True) for _, c in entries}
            if len(assessments) > 1:
                note = ("These copies were assessed separately. A new assessment is needed "
                        "for one consistent match score.")
                card.update(score=None, parts=None, limits=[], deductions=[], reasons=[],
                            score_notes=[*card.get("score_notes", []), note],
                            score_checks=[*card.get("score_checks", []),
                                          {"text": note, "status": "unclear"}])
        jobs[section].append(card)
    counts = jobs.setdefault("counts", {})
    visible = [c for section in sections for c in jobs[section]]
    counts["shown"] = len(visible)
    if "location_unchecked" in jobs:
        counts["location_unchecked"] = len(jobs["location_unchecked"])
    jobs["new_count"] = sum(bool(c.get("is_new")) for c in visible)
    if reposts or earlier or older:
        left_out = Counter()
        for item in counts.get("left_out", []):
            left_out[item["reason"]] += item["count"]
        left_out[REASONS["repost"]] += reposts
        left_out[REASONS["shown_before"]] += earlier
        left_out[REASONS["too_old"]] += older
        counts["left_out"] = [{"reason": reason, "count": count}
                              for reason, count in left_out.items() if count]
    if combined:
        counts["historical_copies_combined"] = (
            counts.get("historical_copies_combined", 0) + combined)


def _bare_country(text: str | None, country: str | None) -> bool:
    """True when a place string names only a country without any town ("UK", "Deutschland")."""
    return bool(text and countries_in(text)) and place_list.locate(text, country) is None


_MAX_CARD_PLACES = 4
_SHOWN_CARD_PLACES = 3
_MAX_CARD_PLACE_CHARS = 140


def _format_place_list(items: list[str], separator: str, max_chars: int | None = None) -> str:
    if len(items) <= _SHOWN_CARD_PLACES or (
            len(items) <= _MAX_CARD_PLACES
            and (max_chars is None or len(separator.join(items)) <= max_chars)):
        return separator.join(items)
    shown = items[:_SHOWN_CARD_PLACES]
    extra = len(items) - len(shown)
    noun = "location" if extra == 1 else "locations"
    return f"{separator.join(shown)} (+{extra} more {noun})"


def _shorten_card_place(place: str | None,
                        countries: list[str] | tuple[str, ...] | set[str] | None = None
                        ) -> str | None:
    """Summarise long semicolon-separated multi-office location strings for card display,
    putting offices in searched countries first, without changing the job's stored location text."""
    if not place or ";" not in place:
        return place
    parts: list[str] = []
    seen: set[str] = set()
    for raw in place.split(";"):
        cleaned = " ".join(raw.split())
        key = cleaned.casefold()
        if cleaned and key not in seen:
            seen.add(key)
            parts.append(cleaned)
    if len(parts) <= 1 or (len(parts) <= _MAX_CARD_PLACES and len(place) <= _MAX_CARD_PLACE_CHARS):
        return place
    wanted = set(countries or ())
    if wanted:
        in_country = [part for part in parts if countries_in(part) & wanted]
        other = [part for part in parts if not (countries_in(part) & wanted)]
        parts = in_country + other
    return _format_place_list(parts, "; ", max_chars=_MAX_CARD_PLACE_CHARS)


def card_place(group: JobGroup,
               countries: list[str] | tuple[str, ...] | set[str] | None = None) -> str | None:
    """The place a card names: a town Jobcu found when the job sites gave only a country, in
    the ad's text (relevance.py) or online (jobplace.py), else the most specific place among the
    job's copies (so a copy naming a town wins over a main copy that says only "UK"). Long
    multi-office lists are shortened for display with searched countries listed first."""
    if found := travel.found_places(group):
        sites = travel.several_workplaces(group)
        if len(sites) > len(found):
            wanted = set(countries or ())
            ordered = (sorted(sites, key=lambda town: town.country not in wanted)
                       if wanted else sites)
            return _format_place_list([town.name for town in ordered], ", ")
        return _format_place_list(list(found), ", ")
    main_place = readable_place(group.main)
    if main_place and not _bare_country(main_place, group.main.country):
        return _shorten_card_place(main_place, countries)
    for copy in group.copies:
        if copy is group.main:
            continue
        place = readable_place(copy)
        if place and not _bare_country(place, copy.country):
            return _shorten_card_place(place, countries)
    return _shorten_card_place(main_place, countries)


# Words in an ad that say its poster recruits for a client, in the languages of the supported
# countries (as `normalise` writes them). An employer's own "we are recruiting" says nothing.
_FOR_A_CLIENT = re.compile(
    r"arbeitnehmeruberlassung|personaldienstleist|personalvermittl|direktvermittl"
    r"|fur unseren kunden|unseres kunden|im auftrag unser|on behalf of (?:our|a) client"
    r"|\bour client\b|nostro cliente|per conto (?:di )?(?:un )?(?:nostro|nostra)"
    r"|pour le compte d|notre client|voor (?:onze|een) (?:opdrachtgever|klant)|onze klant")
# Words in a company's name that say it recruits for others.
_RECRUITER_NAME = re.compile(
    r"\brecruit\w*|\bstaffing\b|\bpersonnel\b|\bpersonal(?:dienst|vermittl|service)\w*"
    r"|\bzeitarbeit\b|\btalent\b|\bcareers\b|\bsearch\b|\bresourcing\b|\bheadhunt\w*")
# Words that don't tell one job title from another: gender markers, joining words, levels.
_TITLE_FILLER = frozenset({
    "m", "w", "d", "f", "x", "i", "all", "gender", "genders", "and", "und", "or", "oder", "in",
    "im", "fur", "for", "the", "der", "die", "das", "mit", "with", "als", "zum", "zur", "of",
    "senior", "junior", "a", "an", "en", "et", "de", "du", "la", "le", "el", "y"})
# A group this big posting one title in one town on one day is recruiters for a client,
# whatever their names say; two posters need an identical title and a recruiter among them.
SWARM = 3


def same_vacancy_posters(groups: list[JobGroup], indexes: list[int]) -> dict[int, list[str]]:
    """For each of these jobs, the other companies that posted the same job title in the same
    town on the same day, when that looks like recruiters offering one client's vacancy: three
    or more posters of titles one within the other, or two posters of one title of which one
    says it recruits for a client (its ad) or is a recruiter (its name). Agencies rarely name the
    client and their texts differ, so such cards are never merged; the person is told, as a
    recruiter would tell them that a second submission for one vacancy can rule them out (a
    real search: nine agencies' cards for one power-electronics title in one town, 74-79). One
    company under two names (a brand and its full name) is one poster."""
    buckets: dict[tuple, list[tuple[int, frozenset[str], str]]] = {}
    for index in indexes:
        group, main = groups[index], groups[index].main
        company = normal_company(main.company)
        point = travel.job_point(group)
        if (not company or point is None or not point.town or main.posted_at is None
                or main.date_precision == "unknown"):
            continue
        town = set(normalise(point.town).split())
        core = frozenset(word for word in normalise(normal_title(main.title)).split()
                         if word not in _TITLE_FILLER and word not in town and len(word) > 1)
        if len(core) >= 2:
            key = (point.country, normalise(point.town), main.posted_at.date())
            buckets.setdefault(key, []).append((index, core, company))
    found: dict[int, list[str]] = {}
    for members in buckets.values():
        recruits = {index: bool(_RECRUITER_NAME.search(normalise(groups[index].main.company))
                                or _FOR_A_CLIENT.search(normalise(
                                    groups[index].best_description_copy.description)))
                    for index, _, _ in members}
        for index, core, company in members:
            related = [(other, other_core, other_company)
                       for other, other_core, other_company in members
                       if not _one_company(company, other_company)
                       and (core <= other_core or other_core <= core)]
            posters = {company}
            for _, _, other_company in related:
                if not any(_one_company(other_company, known) for known in posters):
                    posters.add(other_company)
            same_title = [item for item in related if item[1] == core]
            if len(posters) >= SWARM:
                others = related
            elif same_title and (recruits[index] or any(recruits[other]
                                                       for other, _, _ in same_title)):
                others = same_title
            else:
                continue
            found[index] = sorted({(groups[other].main.company or "").strip()
                                   for other, _, _ in others} - {""})
    return found


def _one_company(one: str, other: str) -> bool:
    """Two normalised names of one company: the same, or one the start of the other ("ultra",
    "ultra intelligence communications")."""
    return one == other or other.startswith(one + " ") or one.startswith(other + " ")


def build_card(
    group: JobGroup,
    *,
    job_id: int,
    is_new: bool,
    state: JobState | None,
    scored: dict | None,
    plan: LocationPlan,
    source_names: dict[str, str],
    possible_duplicate_of: int | None,
    started_at,
    posted_within_hours: int,
    ruled_out: bool = False,
    first_seen_at: datetime | None = None,
    reposted_first_seen: str | None = None,
    first_posted_online: datetime | None = None,
    reported_links: set[str] | None = None,
    location_pending: bool = False,
    same_ad_in: list[str] | None = None,
    same_vacancy_posters: list[str] | None = None,
) -> dict:
    main = group.main
    best = group.best_description_copy
    stated_types = sorted({t for c in group.copies for t in c.job_types})
    job_types = job_types_of(group, scored)
    work_mode = next((c.work_mode for c in group.copies if c.work_mode), None) or (
        scored or {}
    ).get("work_mode")
    reported_links = applications.reported_urls() if reported_links is None else reported_links
    names_map = {"employer_page": "Employer's site", **source_names}
    main_link, also_on = applications.links(group, names_map, reported_links)
    country = main.country or next((c.country for c in group.copies if c.country), None)
    checks = []
    elsewhere = group.found_elsewhere
    if ruled_out and elsewhere:
        where = ", ".join(elsewhere.get("towns") or []) or elsewhere.get("country", "")
        checks.append({"label": f"The ad found online is for a job in {where}, outside the "
                                "countries you searched", "status": "fails",
                       "source": "Found online", "whole_sentence": True})
    elif ruled_out:
        pass  # the country is fine for these: a condition about places left them out
    elif country and country in plan.countries:
        checks.append({
            "label": f"In {COUNTRIES[country].name}" if country in COUNTRIES else country,
            "status": "verified",
            "source": names_map.get(main.source, main.source),
        })
    elif not country:
        checks.append({"label": "Location unclear", "status": "unclear", "source": None})
    # What the conditions the person wrote say about this job. When its town
    # isn't known, one line says so instead of one "couldn't be checked" per condition.
    town_known = any(travel.job_point(site) is not None for site in travel.job_sites(group))
    unanswered = 0
    for condition in [] if ruled_out and elsewhere else plan.conditions:
        if not condition.filters:
            if location_pending and not condition.switched_off and condition.kind != "about_job":
                checks.append({"label": condition.understood_as, "status": "unclear",
                               "source": None, "note": condition.note})
            continue
        if condition.kind in (*TOWN_KINDS, "near") and condition.countries and country and (
                country not in condition.countries):
            continue
        answer = condition_fit(condition, group)
        # A job left out by a condition only shows what left it out.
        if ruled_out and answer != "no":
            continue
        if answer == "unknown" and not town_known:
            unanswered += 1
            continue
        found = travel.detail(condition, group)
        measured_by = found[1] if found else None
        status = {"yes": "verified", "unknown": "unclear"}.get(answer, "fails")
        reference = condition.reference_status if condition.kind == "near" else "applied"
        if answer == "yes":
            if reference == "not_checked":
                status = "unclear"
            elif reference == "estimate" or measured_by == "AI estimate" or (
                condition.kind != "near" and condition.status == "estimate"
            ):
                status = "estimate"
        checks.append({
            "label": condition.understood_as,
            "status": status,
            "source": _checked_by(condition, measured_by),
            "detail": found[0] if found else None,
            "note": (condition.note or (
                "Reference-place facts couldn't be checked." if reference == "not_checked"
                else "Reference-place facts are uncertain; please check."
            )) if reference != "applied" else "",
        })
    if unanswered and not ruled_out:
        where = next((c.location_text for c in group.copies
                      if c.location_text and not countries_in(c.location_text)), None)
        conditions = "your condition about places" if unanswered == 1 else (
            "your conditions about places")
        checks.append({
            "label": (f"The job site lists {main.location_text}, but the ad found online "
                      f"names {group.other_workplace}. The workplace needs confirmation."
                      if group.other_workplace and travel.workplace_conflict(group) else
                      "The source and ad name different workplaces; location eligibility "
                      "needs confirmation" if travel.workplace_conflict(group)
                      and not travel.several_workplaces(group) else
                      f"Jobcu doesn't know where \"{where}\" is, so {conditions} couldn't be "
                      "checked" if where else
                      f"{names_map.get(main.source, main.source)} doesn't say which town "
                      f"this job is in, nor does its text, so {conditions} couldn't be checked"),
            "status": "unclear", "source": None, "detail": None, "whole_sentence": True,
        })
        if (location_pending and not travel.workplace_conflict(group)
                and not travel.found_places(group)):
            if group.place_from_web == []:
                checks[-1]["label"] += ". The online check couldn't confirm a town"
            elif scored and evidence_priority(scored) < jobplace.MIN_SCORE:
                checks[-1]["label"] += (
                    f". Jobcu saves online town checks for jobs with a fit of at least "
                    f"{jobplace.MIN_SCORE} before deductions")
    if location_pending:
        checks.extend({"label": text, "status": "unclear", "source": None}
                      for text in _unchecked_place_notes(plan))
    start = window_start(started_at, posted_within_hours)
    state = state or JobState()
    # A job the employer posted before the window and posted again inside it shows the day it
    # was posted again, and says when the employer first posted it (filters.py).
    first_posted = first_posted_by_employer(group, start, online_date=first_posted_online)
    dated = min((c for c in group.copies
                 if freshness(c.posted_at, c.date_precision, start) == "fresh"),
                key=lambda c: earliest_possible(c.posted_at, c.date_precision)
                ) if first_posted else group.earliest_copy
    posted_at = dated.posted_at if dated else None
    precision = dated.date_precision if dated else "unknown"
    # An old ad posted again looks fresh; Jobcu's memory knows when it first showed this job.
    earliest = earliest_possible(posted_at, precision)
    reposted = bool(first_seen_at and earliest and first_seen_at < earliest - timedelta(days=1))
    # A pending card keeps its score for order: its section says it isn't a match yet.
    location = card_place(group, plan.countries)
    return {
        "job_id": job_id,
        "is_new": bool(is_new and not first_posted and not reposted_first_seen),
        "state": asdict(state),
        "title": main.title,
        "company": main.company,
        "location": location,
        "location_from_ad_text": bool(group.place_from_text),
        "location_found_online": bool(group.place_from_web),
        "country": country,
        "work_mode": work_mode,
        "job_types": job_types,
        "job_types_from_ad_text": job_types != stated_types and bool(job_types),
        "posted_at": posted_at.isoformat() if posted_at else None,
        "date_precision": precision,
        "date_known": freshness(posted_at, precision, start) != "unknown",
        "first_seen_at": (reposted_first_seen or first_seen_at.isoformat()) if (
            reposted or reposted_first_seen) else None,
        **({"first_posted_at": first_posted.isoformat()} if first_posted else {}),
        **({"reposted": True} if reposted_first_seen or first_posted else {}),
        "closes_at": group.closes_at.isoformat() if group.closes_at else None,
        "score": scored["score"] if scored else None,
        "location_pending": location_pending,
        "parts": scored["parts"] if scored else None,
        # Blockers that hold the score below what its parts add up to (scoring.py).
        "limits": (scored or {}).get("limits", []),
        "deductions": (scored or {}).get("deductions", []),
        "score_notes": (scored or {}).get("notes", []),
        # What Jobcu did or found is information; anything else is still to be checked.
        "score_checks": [{"text": ONLINE_NOTE if note == LEGACY_ONLINE_NOTE else note,
                          "status": "info" if note in {ONLINE_NOTE, LEGACY_ONLINE_NOTE}
                          or note.startswith((ROLE_REVIEW_NOTE, SPONSORSHIP_NOTE))
                          else "unclear"}
                         for note in (scored or {}).get("notes", [])],
        "reasons": scored["reasons"] if scored else [],
        "required_languages": scored["required_languages"] if scored else [],
        "main_link": main_link,
        "also_on": also_on,
        "application_link_unavailable": applications.unavailable(group, reported_links),
        "application_destination_unverified": applications.opaque(main_link["url"]),
        "possible_duplicate_of": possible_duplicate_of,
        # Other places the same poster listed this same ad for (dedupe.same_ad_elsewhere).
        "same_ad_in": sorted(set(same_ad_in or []) - {location}),
        # Others posting this title in this town the same day (same_vacancy_posters).
        "same_vacancy_posters": list(same_vacancy_posters or []),
        "summary_only": not best.description_is_complete,
        "salary": best.salary_text or main.salary_text,
        "location_checks": checks,
    }


def _checked_by(condition, measured_by: str | None = None) -> str:
    if measured_by == "Not checked":
        return measured_by
    if measured_by == "AI estimate":
        return "AI estimate"
    if measured_by == "Google Maps":
        return "Google Maps"
    if condition.changed_by_you:
        return "Changed by you"
    if condition.status == "estimate" and measured_by is None:
        return "AI estimate"
    if condition.kind in ("town_size", "near"):
        return "Worked out by Jobcu"
    return "Checked on the web"


def sort_cards(cards: list[dict]) -> list[dict]:
    """Highest score, then strongest weakest fit area, then newer evidence."""
    return sorted(
        cards,
        key=lambda c: (
            c.get("score") is None,
            -(c.get("score") or 0),
            -_weakest_fit(c),
            -(_timestamp(c.get("posted_at"))),
        ),
    )


def _weakest_fit(card: dict) -> float:
    parts = card.get("parts") or {}
    if not all(type(parts.get(name)) in {int, float} and math.isfinite(parts[name])
               for name in PARTS):
        return 0  # incomplete legacy breakdown: keep the existing date tie-break
    return min(parts[name] / maximum for name, maximum in PARTS.items())


def _timestamp(iso: str | None) -> float:
    from jobcu.freshness import parse_iso

    parsed = parse_iso(iso)
    return parsed.timestamp() if parsed else 0.0


def unique_counts(groups: list[JobGroup], shown: list[int]) -> Counter:
    """Jobs found only by one source, per source."""
    counts: Counter = Counter()
    for index in shown:
        sources = {copy.source for copy in groups[index].copies}
        if len(sources) == 1:
            counts[next(iter(sources))] += 1
    return counts
