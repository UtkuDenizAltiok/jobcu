"""Runs a search in the background and reports its progress.

A search is a list of steps. Each step updates what the screen shows, so the user
can see what Jobcu is doing. Only one search runs at a time. Every search starts
from the current documents and search choices, reusing valid setup answers while collecting
and judging jobs afresh.
"""

import copy
import dataclasses
import json
import logging
import math
import threading
import time
from collections import Counter
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Literal

from jobcu import (
    applications,
    assessments,
    db,
    dedupe,
    documents,
    employerpostings,
    employers,
    jobidentity,
    jobplace,
    jobstore,
    livepostings,
    onlinepostings,
    pipeline,
    preparation,
    quality,
    review_capture,
    scoring,
    selfaudit,
    source_answers,
    travel,
    wordyield,
    workplace_memory,
)
from jobcu import pool as search_pool
from jobcu.ai import budgets
from jobcu.ai.base import AIBadRequest, AIError, AIQuotaExhausted, AIWebSearchUnavailable
from jobcu.ai.client import AIClient, check_setup, in_parallel
from jobcu.ai.usage import (
    UsageLog,
    billing_days_left,
    billing_month_start,
    estimate_cost,
    free_allowances,
)
from jobcu.countries import COUNTRIES, LANGUAGE_NAMES, languages_for
from jobcu.documents import DocumentError
from jobcu.filters import (
    REASONS,
    apply_rules,
    employer_reposted,
    fails_a_condition,
    fails_named_places,
    first_posted_by_employer,
    leaves_for_job_type,
    relist_too_old,
)
from jobcu.freshness import parse_iso, window_start
from jobcu.keystore import KeyStore
from jobcu.keywords import (
    LEARN_SEARCHES,
    SearchTerm,
    generate_search_words_reusing,
    learned_words,
    with_earlier_words,
)
from jobcu.location import (
    ConditionEdit,
    LocationPlan,
    apply_edits,
    check_edits,
    collection_places,
    condition_warnings,
    interpret_location_reusing,
    needs_checking,
)
from jobcu.profile import (
    Profile,
    documents_key,
    progress_detail,
    read_profile_reusing,
    with_documents,
)
from jobcu.relevance import quick_pass, screen_titles
from jobcu.settings import PLAN_PROVIDERS, SearchForm, Settings, load_settings, save_settings
from jobcu.sources import accepted_terms, career_sources, disabled_sources
from jobcu.sources.base import JobQuery
from jobcu.sources.budget import share
from jobcu.sources.http import INTERNET_OUTAGE, PoliteClient, RequestStopped
from jobcu.vacancy_evidence import group_reasons as original_reasons

log = logging.getLogger(__name__)

STOPPING_NOTE = ("Stopping… retry waits and queued AI work are cancelled. "
                 "A request already sent may finish first.")
STOPPED_NOTE = "Search stopped. Retry waits and queued AI work were cancelled."
STOPPED_WITH_RESULTS_NOTE = (
    "Search stopped. The jobs scored until then are shown; the rest were not scored or looked "
    "up online. \"Retry incomplete checks\" finishes them.")
CONTINUATION_NOTE = "Before continuation: "


def continuation_notes(notes: list[str]) -> list[str]:
    """The earlier attempts' notes, marked once and each said once, however often the search
    was continued (search 8 showed "Before continuation: Before continuation: …" and repeats)."""
    plain = []
    for note in notes:
        while note.startswith(CONTINUATION_NOTE):
            note = note.removeprefix(CONTINUATION_NOTE)
        plain.append(note)
    return [CONTINUATION_NOTE + note for note in dict.fromkeys(plain)]

StepStatus = Literal["waiting", "running", "done", "failed", "skipped", "interrupted"]
RunStatus = Literal["running", "finished", "failed", "stopped"]

STEPS: list[tuple[str, str]] = [
    ("documents", "Reading your CV and cover letter"),
    ("profile", "Understanding your profile"),
    ("location", "Understanding where you want to work"),
    ("search_words", "Preparing search words"),
    ("employers", "Finding employers for your kind of work"),
    ("sources", "Searching job sources"),
    ("filtering", "Removing duplicates and jobs that don't fit"),
    ("details", "Reading the full job ads"),
    ("eligibility", "Checking workplaces and location conditions"),
    ("scoring", "Scoring jobs"),
    ("places", "Checking the best jobs online"),
]
# Applying corrected conditions to the jobs a search already found.
REAPPLY_STEPS: list[tuple[str, str]] = [
    ("conditions", "Checking the conditions you changed"),
    ("filtering", "Applying your conditions to the jobs found"),
    ("details", "Reading the full job ads"),
    ("eligibility", "Checking workplaces and location conditions"),
    ("scoring", "Scoring jobs that came back in"),
    ("places", "Checking the best jobs online"),
]

# How long a search waits for an answer to a question (e.g. the scoring limit) before
# carrying on without the extra work.
QUESTION_TIMEOUT_SECONDS = 3600
# Share of the free monthly web searches kept back from the per-search shares (see
# free_web_search_share): 150 of Google's 5,000.
FREE_SEARCH_MARGIN = 0.03
# How many jobs ruled out by a condition the person wrote are listed back to them.
MAX_RULED_OUT_SHOWN = 60


@dataclass
class Step:
    id: str
    label: str
    status: StepStatus = "waiting"
    detail: str = ""
    elapsed_seconds: float = 0.0


@dataclass
class SearchRun:
    id: int
    form: SearchForm
    started_at: str
    kind: Literal["search", "reapply", "resume"] = "search"
    status: RunStatus = "running"
    steps: list[Step] = field(default_factory=lambda: [Step(i, label) for i, label in STEPS])
    notes: list[str] = field(default_factory=list)
    error: str | None = None
    # Where the person sees and manages the plan limit that stopped this search (a subscription
    # plan's usage limit, not money): the page offers it as "Manage usage".
    manage_usage: str | None = None
    result: dict = field(default_factory=dict)
    stop_requested: bool = False
    # Stop arrived once jobs were scored: the search ended early and built its results.
    stopped_with_results: bool = False
    question: dict | None = None
    # The person answered "always": do it now, and without asking in later searches.
    answered_always: bool = False
    _answer: bool = False
    _answered: threading.Event = field(default_factory=threading.Event, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _step_started: dict[str, float] = field(default_factory=dict, repr=False)
    _waiting_since: float | None = field(default=None, repr=False)
    waiting_seconds: float = 0.0
    reference_research_cache: dict = field(default_factory=dict, repr=False)
    capture: review_capture.Capture | None = field(default=None, repr=False)
    # A twin search's earlier answers from the job sites (tools/twin_search.py).
    replay: source_answers.Replay | None = field(default=None, repr=False)

    collected_evidence: dict | None = field(default=None, repr=False)
    # Career sites learned from this search's job links, checked beside the later steps.
    learning: threading.Thread | None = field(default=None, repr=False)

    def ensure_step(self, step_id: str, label: str) -> None:
        with self._lock:
            if not any(s.id == step_id for s in self.steps):
                self.steps.append(Step(step_id, label))

    def step(self, step_id: str) -> Step:
        return next(s for s in self.steps if s.id == step_id)

    def update(self, step_id: str, status: StepStatus, detail: str = "") -> None:
        with self._lock:
            step = self.step(step_id)
            now = time.monotonic()
            if status == "running" and step_id not in self._step_started:
                self._step_started[step_id] = now
            elif status != "running" and step_id in self._step_started:
                step.elapsed_seconds += max(0, now - self._step_started.pop(step_id))
            step.status = status
            step.detail = detail

    def set_result(self, key: str, value) -> None:
        with self._lock:
            self.result[key] = value

    def note(self, message: str) -> None:
        """Something worth telling the person, once per search however many steps say it."""
        with self._lock:
            if message not in self.notes:
                self.notes.append(message)

    def replace_notes(self, earlier: list[str], current: list[str]) -> None:
        """Retire resolved condition warnings while preserving unrelated search history."""
        with self._lock:
            retired = set(earlier) - set(current)
            self.notes = [note for note in self.notes if note not in retired]
            for note in current:
                if note not in self.notes:
                    self.notes.append(note)

    def ask(self, question: dict) -> bool:
        """Show a yes/no question on the screen and wait for the answer. A question with an
        "always" button can also be answered "yes, and from now on" (`answered_always`)."""
        with self._lock:
            self.question = question
            self.answered_always = False
            self._answered.clear()
            self._waiting_since = time.monotonic()
        if self.capture:
            self.capture.event("answer_wait_start", question=question)
        answered = self._answered.wait(QUESTION_TIMEOUT_SECONDS)
        with self._lock:
            self.waiting_seconds += max(0, time.monotonic() - self._waiting_since)
            self._waiting_since = None
            self.question = None
            result = answered and self._answer and not self.stop_requested
        if self.capture:
            self.capture.event("answer_wait_end", accepted=result, answered=answered)
        return result

    def answer(self, value: bool, always: bool = False) -> bool:
        with self._lock:
            if self.question is None:
                return False
            self._answer = value
            self.answered_always = value and always and "always" in self.question
        self._answered.set()
        return True

    def snapshot(self) -> dict:
        with self._lock:
            now = time.monotonic()
            steps = [{**asdict(step), "elapsed_seconds": round(step.elapsed_seconds +
                      (max(0, now - self._step_started[step.id])
                       if step.id in self._step_started else 0), 3)} for step in self.steps]
            return {
                "id": self.id,
                "form": self.form.model_dump(),
                "started_at": self.started_at,
                "kind": self.kind,
                "status": self.status,
                "steps": steps,
                "waiting_seconds": round(self.waiting_seconds + (max(0, now - self._waiting_since)
                    if self._waiting_since is not None else 0), 3),
                "notes": list(self.notes),
                "error": self.error,
                "manage_usage": self.manage_usage,
                "question": self.question,
                "result": json.loads(json.dumps(self.result)),
            }


class SearchStopped(Exception):
    pass


# An AI provider that refuses for money (a spending cap reached, credit used up, a daily allowance
# spent) leaves the search saved where it stopped (the owner, 2026-11-27, after a monthly spend
# cap stopped a live search at scoring: "if jobcu stops due to this api token usage thing it should
# recover search shouldnt go waste"). Jobcu asks the provider again every PROVIDER_CHECK_SECONDS
# with one small connection test (a refusal costs nothing, an answer a few hundred tokens) and
# continues the search by itself once the provider answers, for PROVIDER_WAIT_HOURS, unless the
# person starts another search or continues this one first.
PROVIDER_CHECK_SECONDS = 600
PROVIDER_WAIT_HOURS = 24
PROVIDER_WAIT_NOTE = (
    "Jobcu has kept everything this search found and continues it by itself once the AI provider "
    "accepts requests again: it checks every 10 minutes for a day. \"Continue saved search\" "
    "continues it at once.")


def _provider_answers() -> bool:
    """Whether the person's AI provider accepts requests again: one small connection test."""
    return check_setup(load_settings(), usage_log=UsageLog()).ok


def _resumable(run: "SearchRun") -> bool:
    """A search stopped before its cards, whose collected jobs are kept: it can be continued."""
    return ("location" in run.result and "jobs" not in run.result
            and search_pool.exists(run.id))


RECOVERED_NOTE = ("Jobcu closed during this search. The last saved jobs and checks were "
                  "recovered. Continue saved search can finish the remaining checks. "
                  "Unfinished site retries may need a new search.")
PROGRESS_WARNING = "Jobcu couldn't save a recovery copy. Keep the app open until it finishes."
PROGRESS_JOBS = 25
PROGRESS_SECONDS = 60


def _recover_progress(conn, keep_id: int | None) -> None:
    """Only the newest original search can replace the last editable candidate pool.
    The caller closes the orphan in this same transaction. No provider is contacted."""
    row = conn.execute("""
        SELECT p.search_id, p.snapshot_json, COALESCE(c.pool_json, p.pool_json) AS candidates
        FROM search_progress p JOIN searches s ON s.id = p.search_id
        LEFT JOIN search_pool c ON c.search_id = p.search_id
        WHERE s.status = 'running' AND s.id = (SELECT MAX(id) FROM searches)
          AND NOT EXISTS (SELECT 1 FROM search_results WHERE search_id = s.id)
          AND NOT EXISTS (SELECT 1 FROM search_pool WHERE search_id > s.id)
          AND s.id != ?
    """, (keep_id or 0,)).fetchone()
    if row is not None:
        search_id = row["search_id"]
        try:
            snapshot = json.loads(row["snapshot_json"])
            if (snapshot["id"] != search_id or snapshot["kind"] != "search"
                    or snapshot["status"] != "running"):
                raise ValueError("Mismatched progress")
            SearchForm.model_validate(snapshot["form"])
            datetime.fromisoformat(snapshot["started_at"])
            LocationPlan.model_validate(snapshot["result"]["location"])
            progress = search_pool.read_progress(row["candidates"], search_id)
            Profile.model_validate(progress.profile)
            snapshot["result"].pop("jobs", None)  # a preview is never a completed list
            snapshot.update(status="stopped", question=None, error=None)
            snapshot["notes"].append(RECOVERED_NOTE)
            for step in snapshot["steps"]:
                if step["status"] == "running":
                    step["status"] = "interrupted"
                elif step["status"] == "waiting":
                    step["status"] = "skipped"
        except (ValueError, KeyError, TypeError, AttributeError, IndexError):
            log.warning("Search %s had invalid progress. Keeping the last search.", search_id)
        else:
            conn.execute("DELETE FROM search_pool WHERE search_id != ?", (search_id,))
            conn.execute("INSERT OR REPLACE INTO search_pool VALUES (?, ?)",
                         (search_id, row["candidates"]))
            conn.execute("INSERT INTO search_results VALUES (?, ?)",
                         (search_id, json.dumps(snapshot)))
            log.info("Recovered search %s with %d collected jobs", search_id, len(progress.jobs))
    conn.execute("DELETE FROM search_progress WHERE search_id != ?", (keep_id or 0,))


def _close_orphaned_searches(conn=None, *, keep_id: int | None = None) -> int:
    """Mark leftover DB rows stuck in 'running' (e.g. after a crash or closed terminal) as
    'stopped' so they don't linger indefinitely."""
    finished_at = datetime.now(UTC).isoformat(timespec="seconds")
    sql = ("UPDATE searches SET status = 'stopped', finished_at = COALESCE(finished_at, ?) "
           "WHERE status = 'running'")
    params: tuple = (finished_at,)
    if keep_id is not None:
        sql += " AND id != ?"
        params = (finished_at, keep_id)
    if conn is not None:
        _recover_progress(conn, keep_id)
        return conn.execute(sql, params).rowcount
    with db.connect(write=True) as own:
        _recover_progress(own, keep_id)
        return own.execute(sql, params).rowcount


class SearchManager:
    """Keeps track of the current search. One per running Jobcu."""

    def __init__(self, runner: Callable[[SearchRun], None] | None = None, *,
                 sleep: Callable[[float], None] = time.sleep,
                 provider_answers: Callable[[], bool] | None = None,
                 replay: source_answers.Replay | None = None) -> None:
        self._lock = threading.Lock()
        self._current: SearchRun | None = None
        self._runner = runner or run_search
        self._sleep = sleep
        self._provider_answers = provider_answers or _provider_answers
        # A twin search's manager gives its searches the job sites' earlier answers.
        self._replay = replay
        self._waiting: set[int] = set()  # saved searches waiting for their AI provider

    @property
    def current(self) -> SearchRun | None:
        return self._current

    def start(self, form: SearchForm, *, started_at: datetime | None = None) -> SearchRun:
        """Starts a search in the background. A twin search gives the first search's start
        (`started_at`), so both look at the same window of new ads."""
        with self._lock:
            if self._current is not None and self._current.status == "running":
                raise RuntimeError("A search is already running.")
            settings = load_settings()
            budget_id = budgets.for_setup(settings, form)
            AIClient(settings, usage_log=UsageLog(free_searches=free_allowances(settings)),
                     budget_id=budget_id).check_search_budget()
            budgets.check_preparation(budget_id)
            started = (started_at or datetime.now(UTC)).astimezone(UTC)
            with db.connect(write=True) as conn:
                if closed := _close_orphaned_searches(conn):
                    log.info("Closed %d unfinished search record(s) from an earlier session",
                             closed)
                cursor = conn.execute(
                    "INSERT INTO searches (status, form_json, budget_id, started_at) "
                    "VALUES ('running', ?, ?, ?)",
                    (form.model_dump_json(), budget_id,
                     started.isoformat(timespec="milliseconds").replace("+00:00", "Z")),
                )
                search_id = cursor.lastrowid
                if removed := jobstore.make_room_for_a_new_search(conn, search_id):
                    log.info("Removed the result lists of %d older searches (the last %d stay)",
                             removed, jobstore.KEPT_SEARCH_LISTS)
            run = SearchRun(id=search_id, form=form,
                            started_at=started.isoformat(timespec="seconds"), replay=self._replay)
            self._current = run
        threading.Thread(
            target=self._run, args=(run, self._runner), daemon=True, name="search"
        ).start()
        return run

    def reapply(self, search_id: int, edits: list[ConditionEdit], *,
                recheck_requirements: bool = False, retry_missing_conditions: bool = False,
                resume_only: bool = False,
                ) -> SearchRun:
        """Applies corrected conditions to the jobs the latest search found, in the background.

        Raises LookupError when those jobs aren't kept any more, and EditProblem when the
        corrections can't be used."""
        with self._lock:
            current = self._current
            if current is not None and current.status == "running":
                raise RuntimeError("A search is already running.")
            if current is not None and current.id == search_id:
                snapshot = current.snapshot()
            else:
                saved = jobstore.latest_results()
                snapshot = json.loads(saved[1]) if saved and saved[0] == search_id else None
            job_pool = search_pool.load(search_id) if snapshot else None
            required = {"location"} if resume_only else {"jobs", "location"}
            if job_pool is None or not required <= set(snapshot["result"]):
                raise LookupError(search_id)
            if resume_only and (snapshot["status"] not in {"stopped", "failed"}
                                or "jobs" in snapshot["result"]):
                raise LookupError(search_id)
            snapshot = copy.deepcopy(snapshot)
            if retry_missing_conditions:
                plan = LocationPlan.model_validate(snapshot["result"]["location"])
                edits = [ConditionEdit(text=c.text, original=i, check_again=True)
                         for i, c in enumerate(plan.conditions)
                         if not c.switched_off and c.kind != "about_job" and (
                             c.status == "not_checked" or c.reference_status != "applied"
                             or any(v.meets is None for v in
                                    ((c.anchor.reference_checks or []) if c.anchor else [])))]
            check_edits(LocationPlan.model_validate(snapshot["result"]["location"]), edits)
            earlier_notes = [note for note in snapshot.get("notes", [])
                             if note not in {STOPPING_NOTE, STOPPED_NOTE,
                                             STOPPED_WITH_RESULTS_NOTE, RECOVERED_NOTE}]
            if snapshot.get("error"):
                earlier_notes.append(snapshot["error"])
            run = SearchRun(
                id=search_id,
                form=SearchForm.model_validate(snapshot["form"]),
                started_at=snapshot["started_at"],
                kind="resume" if resume_only else "reapply",
                notes=continuation_notes(earlier_notes) if resume_only else [],
                steps=[Step(i, label) for i, label in (
                    [*REAPPLY_STEPS[:4], ("requirements", "Rechecking uncertain requirements"),
                     *REAPPLY_STEPS[4:]] if recheck_requirements else REAPPLY_STEPS)],
                result=snapshot["result"],
                reference_research_cache=(current.reference_research_cache
                                          if current is not None and current.id == search_id
                                          else {}),
                replay=self._replay,
            )
            if resume_only:
                run.step("conditions").label = "Using saved search conditions"
                run.step("scoring").label = "Scoring remaining jobs"
                run.capture = review_capture.resume(search_id, run.note)
                if run.capture:
                    run.capture.event("continuation", previous_snapshot=snapshot)
            self._current = run
        threading.Thread(
            target=self._run,
            args=(run, lambda run: reapply_conditions(
                run, job_pool, edits, recheck_requirements=recheck_requirements)),
            daemon=True,
            name="search",
        ).start()
        return run

    def _run(self, run: SearchRun, runner: Callable[[SearchRun], None]) -> None:
        status: RunStatus = "finished"
        error = None
        provider_stop = False
        started = time.monotonic()
        settings = log_search_start(run.id)
        try:
            runner(run)
            if run.stopped_with_results:
                status = "stopped"
        except SearchStopped:
            status = "stopped"
        except (AIError, DocumentError) as exc:
            status = "failed"
            error = getattr(exc, "message", None) or str(exc)
            provider_stop = isinstance(exc, AIQuotaExhausted)
            with run._lock:
                run.manage_usage = getattr(exc, "manage_url", None) or None
            log.warning("Search %s failed: %s", run.id, getattr(exc, "detail", "") or error)
        except Exception:  # a bug: keep Jobcu running and tell the user plainly
            log.exception("Search %s failed unexpectedly", run.id)
            status = "failed"
            error = "Something went wrong in Jobcu. Please try again."

        if status in {"failed", "stopped"} and run.collected_evidence is not None:
            run.set_result("collected_evidence", run.collected_evidence)
        _mark_remaining(run, "failed" if status == "failed" else "skipped",
                        stopped=status == "stopped")
        if status == "stopped":
            stopped_note = STOPPED_WITH_RESULTS_NOTE if run.stopped_with_results else STOPPED_NOTE
            with run._lock:
                run.notes = [stopped_note if note == STOPPING_NOTE else note for note in run.notes]
        if status == "finished":
            _forget_source_waits(run)  # waits while reading full ads, after the sources
        wait_until = None
        if provider_stop and _resumable(run):
            wait_until = (datetime.now(UTC) + timedelta(hours=PROVIDER_WAIT_HOURS)).isoformat(
                timespec="seconds")
            error = f"{error} {PROVIDER_WAIT_NOTE}"
        try:
            # Polling and new searches must still see "running" until the save commits.
            snapshot = {**run.snapshot(), "status": status, "error": error}
            if wait_until:
                snapshot["provider_wait_until"] = wait_until
            # A stopped/failed attempt must survive reopening even before it has cards;
            # otherwise the previous search silently becomes the apparent current run.
            jobstore.finish_search(run.id, status, json.dumps(snapshot))
        except Exception:
            log.exception("Search %s could not be saved", run.id)
            status = "failed"
            message = ("Jobcu couldn't save this search. Keep Jobcu open to view any results; "
                       "they may be lost when you close it. Please try again.")
            error = f"{error} {message}" if error else message
        if run.capture:
            # Before the search says it's done, so whoever sees it done finds the capture
            # complete (CI read it a moment too early, 2026-11-02).
            run.capture.event("finished",
                              snapshot={**run.snapshot(), "status": status, "error": error})
        with run._lock:
            run.error = error
            run.status = status
        log.info("Search %s ended: %s after %.0f s", run.id, status, time.monotonic() - started)
        log_plan_meters(run.id, "end", settings)
        if wait_until:
            self._wait_for_provider(run.id)

    def continue_waiting_search(self) -> None:
        """At Jobcu's start: clean up any search left marked 'running' when Jobcu previously
        closed, and resume waiting if a saved search is waiting for its AI provider."""
        with self._lock:
            keep_id = (self._current.id
                       if self._current is not None and self._current.status == "running"
                       else None)
        if closed := _close_orphaned_searches(keep_id=keep_id):
            log.info("Closed %d unfinished search record(s) from an earlier session", closed)
        saved = jobstore.latest_results()
        if saved and self._waiting_until(saved[0]) is not None:
            self._wait_for_provider(saved[0])

    def _wait_for_provider(self, search_id: int) -> None:
        with self._lock:
            if search_id in self._waiting:
                return  # watched already; the saved search carries its deadline
            self._waiting.add(search_id)
        threading.Thread(target=self._continue_when_provider_answers, args=(search_id,),
                         daemon=True, name="provider-wait").start()

    def _continue_when_provider_answers(self, search_id: int) -> None:
        try:
            while self._waiting_until(search_id) is not None:
                self._sleep(PROVIDER_CHECK_SECONDS)
                if self._waiting_until(search_id) is None:
                    return
                try:
                    answers = self._provider_answers()
                except Exception:  # noqa: BLE001 - a check that fails is another "not yet"
                    log.exception("Checking whether the AI provider answers again failed")
                    answers = False
                if not answers:
                    continue
                try:
                    self.reapply(search_id, [], resume_only=True)
                    log.info("Search %s continues by itself: the AI provider accepts requests "
                             "again", search_id)
                except (RuntimeError, LookupError):
                    pass  # another search runs, or this one was continued or replaced meanwhile
                return
        finally:
            with self._lock:
                self._waiting.discard(search_id)

    def _waiting_until(self, search_id: int) -> datetime | None:
        """Until when this saved search waits for its AI provider, or None when it doesn't (any
        more): continued, replaced by a newer search, past its day, or a search is running."""
        current = self._current
        if current is not None and current.status == "running":
            return None
        saved = jobstore.latest_results()
        if not saved or saved[0] != search_id:
            return None
        snapshot = json.loads(saved[1])
        until = snapshot.get("provider_wait_until")
        if snapshot.get("status") != "failed" or not until or "jobs" in snapshot.get("result", {}):
            return None
        deadline = datetime.fromisoformat(until)
        return deadline if datetime.now(UTC) < deadline else None

    def stop(self, search_id: int) -> bool:
        run = self._current
        if run is None or run.id != search_id or run.status != "running":
            return False
        run.stop_requested = True
        run.note(STOPPING_NOTE)
        run.answer(False)
        return True

    def reset(self, action: Callable[[], bool], *, clear_search: bool) -> bool:
        """Keep starts/corrections out until a deliberate local reset finishes."""
        with self._lock:
            if self._current is not None and self._current.status == "running":
                raise RuntimeError("Wait for your search to finish, or stop it first.")
            completed = action()
            if clear_search:
                self._current = None
            return completed


def _mark_remaining(run: SearchRun, status: StepStatus, *, stopped: bool = False) -> None:
    for step in run.steps:
        if step.status == "running":
            run.update(step.id, "interrupted" if stopped else status)
        elif step.status == "waiting":
            run.update(step.id, "skipped")


def _learned_words_note(dropped: list[str], added: list[str]) -> str:
    verb = "was" if len(dropped) == 1 else "were"
    return (f"Search words: {len(dropped)} that found no job in your last "
            f"{LEARN_SEARCHES} searches {verb} replaced by {len(added)} your AI suggested "
            f"({', '.join(added[:6])}{'…' if len(added) > 6 else ''}).")


def run_search(run: SearchRun) -> None:
    """The search steps, in order."""
    settings = load_settings()
    run.capture = review_capture.claim(run.id, run.note)
    if run.capture:
        run.capture.event("inputs", form=run.form.model_dump(),
                          ai=settings.ai.model_dump(exclude={"base_url"}))
    budget_id = budgets.for_search(run.id)
    if (budget_id is not None and budgets.get(budget_id).capture_required
            and run.capture is None):
        raise AIBadRequest("Comparison capture could not start. No job-site or AI request "
                           "has been sent; keep this attempt and repair its preparation.")
    client = AIClient(
        settings, KeyStore(), usage_log=UsageLog(free_searches=free_allowances(settings)),
        search_id=run.id, notify=run.note,
        checkpoint=lambda: _checkpoint(run),
        on_wait=lambda seconds: _ai_wait_note(run, seconds),
        on_progress=lambda message: _ai_progress_note(run, message),
        reference_research_cache=run.reference_research_cache,
        capture=run.capture,
        free_web_search_share=free_web_search_share(
            settings, hours=run.form.posted_within_hours),
    )
    if note := free_searches_note(settings):
        run.note(note)

    def checkpoint() -> None:
        _checkpoint(run)

    run.update("documents", "running")
    cv_text = documents.read_text("cv")
    cover_letter_text = documents.read_text("cover_letter")
    if run.capture:
        run.capture.event("documents", cv=cv_text, cover_letter=cover_letter_text)
    run.update("documents", "done")
    checkpoint()

    run.update("profile", "running")
    profile, reused = read_profile_reusing(client, cv_text, cover_letter_text,
                                           run.form.about_you, notify=run.note)
    run.set_result("profile", profile.model_dump())
    run.update("profile", "done", progress_detail(profile, reused))
    checkpoint()

    run.update("location", "running", "Reading what you wrote")
    plan, reused = interpret_location_reusing(client, run.form.location_text,
                                              defer_reference_checks=True)
    run.set_result("location", plan.model_dump())
    names = [COUNTRIES[code].name for code in plan.countries]
    detail = f"{len(names)} countries" if plan.broad else ", ".join(names)
    place_count = sum(1 for c in plan.conditions if not c.switched_off and c.kind != "about_job")
    pref_count = sum(1 for c in plan.conditions if not c.switched_off and c.kind == "about_job")
    if place_count:
        detail += f" · {place_count} location condition{'s' if place_count > 1 else ''}"
    if pref_count:
        detail += f" · {pref_count} job preference{'s' if pref_count > 1 else ''}"
    if reused:
        detail += " · Using saved location understanding"
    warnings = condition_warnings(plan)
    if warnings:
        detail += " · some details are unchecked"
    run.update("location", "done", detail)
    for warning in warnings:
        run.note(warning)
    checkpoint()

    run.update("search_words", "running")
    languages = languages_for(plan.countries, plan.places)
    terms, reused = generate_search_words_reusing(
        client, profile, languages, setup_identity=preparation.input_identity(
            cv_text, cover_letter_text, run.form.about_you, run.form.location_text,
        ),
    )
    identity = documents_key(cv_text, cover_letter_text, run.form.about_you)
    terms, earlier = with_earlier_words(identity, terms, languages)
    terms, dropped, added = learned_words(client, identity, terms, languages, plan.countries,
                                          profile)
    # What each word brings is kept for these documents and countries (_note_word_yield).
    run.set_result("search_words_for", {"identity": identity, "countries": plan.countries})
    run.set_result("search_words", [term.model_dump() for term in terms])
    run.set_result("languages", [{"code": c, "name": LANGUAGE_NAMES[c]} for c in languages])
    run.set_result("country_names", names)
    detail = f"{len(terms)} search words in {len(languages)} languages"
    if reused:
        detail += " · Using saved search words"
    if earlier:
        detail += f" · {earlier} kept from earlier readings of your documents"
    if added:
        detail += (f" · {len(added)} new in place of "
                   f"{'a word' if len(dropped) == 1 else 'words'} that found nothing lately")
        run.note(_learned_words_note(dropped, added))
    run.update("search_words", "done", detail)
    checkpoint()

    keys = KeyStore()
    started_at = datetime.fromisoformat(run.started_at)
    query = JobQuery(
        countries=plan.countries,
        places=collection_places(plan),
        terms=terms,
        posted_within_hours=run.form.posted_within_hours,
        started_at=started_at,
    )
    http = _polite_client(run, settings)
    try:
        _find_and_score(run, settings, client, keys, http, profile, plan, query, checkpoint)
    finally:
        if run.learning is not None:
            run.learning.join(timeout=LEARN_WAIT_SECONDS)
        http.close()
        _save_usage(run, settings)


def _polite_client(run: SearchRun, settings) -> PoliteClient:
    """The search's client for job sites; it keeps their answers for a comparison capture and
    gives a twin search the answers kept earlier."""
    return PoliteClient(
        should_stop=lambda: run.stop_requested,
        on_wait=lambda host, seconds: _source_wait_note(run, host, seconds),
        on_human_check_wait=lambda host, seconds: _human_check_wait_note(run, host, seconds),
        accepted_terms=accepted_terms(settings),
        record=run.capture.source_answers() if run.capture else None,
        replay=run.replay,
    )


def _screen_career_titles(run, client, profile, collected) -> str:
    """Career-site titles the search words missed: the person's AI decides which deserve a
    closer look. Only explicitly unrelated titles are dropped; unknown titles keep matching."""
    unmatched = [job for job in collected.jobs if job.title_unmatched]
    if not unmatched:
        return ""
    run.update("sources", "running",
               f"Your AI is looking at {len(unmatched)} more job titles from company career sites")
    # Each title of each company is looked at once, however many places list it.
    pairs = list(dict.fromkeys((job.title.strip(), job.company) for job in unmatched))
    checked = screen_titles(client, profile, pairs, before_batch=lambda: _checkpoint(run),
                            job_types=run.form.job_types)
    picked = {pairs[index] for index in checked.kept}
    keep = {id(job) for job in unmatched if (job.title.strip(), job.company) in picked}
    rejected = [{"source": job.source, "source_job_id": job.source_job_id, "title": job.title,
                 "company": job.company, "location": job.location_text, "url": job.url}
                for job in unmatched if id(job) not in keep and not job.older_copy]
    collected.jobs = [job for job in collected.jobs if not job.title_unmatched or id(job) in keep]
    run.set_result("career_titles", {
        "total": len(pairs), "reviewed": len(checked.reviewed),
        "unrelated": len(checked.unrelated), "unreviewed": len(checked.unreviewed),
        "failed_batches": checked.failed_batches,
        "unrelated_ads": len(rejected), "left_out": rejected,
    })
    if rejected:
        try:
            quality.collect_from_search([], rejected)
        except Exception:  # evaluation storage must not turn a successful search into a failure
            log.exception("Keeping career-title decisions for the score check failed")
    if checked.unreviewed:
        unknown = len(checked.unreviewed)
        subject = "It was" if unknown == 1 else "They were"
        run.note(f"{unknown} additional employer title{'s' if unknown != 1 else ''} couldn't be "
                 f"checked early. {subject} kept for normal matching, which may use more AI. "
                 "Your existing scoring and monthly limits still apply.")
    return (f" ({len(checked.reviewed)} additional employer "
            f"title{'s' if len(checked.reviewed) != 1 else ''} checked, "
            f"{len(checked.unrelated)} clearly unrelated, "
            f"{len(checked.unreviewed)} unreviewed and kept for matching)")


def _find_employers(run, settings, client, http, profile, plan) -> None:
    """The person's AI finds employers for their kind of work every few weeks (employers.py);
    their job lists are read with the others. A problem here never stops the search."""
    run.update("employers", "running")
    if not settings.use_web_search:
        run.update("employers", "skipped", "Looking things up on the web is off in Settings")
        return
    try:
        if reason := client.web_research_unavailable_reason():
            run.update("employers", "skipped", reason)
            return
        found = employers.find(client, http, profile, plan.countries, plan.places,
                               on_progress=lambda text: run.update("employers", "running", text),
                               systems=_usable_systems(settings))
    except AIWebSearchUnavailable as exc:
        run.update("employers", "skipped", exc.message)
        return
    except AIError as exc:
        log.info("Finding employers failed: %s", exc)
        run.update("employers", "failed", exc.message)
        return
    run.set_result("employers", {"named": found.named, "new": found.new, "known": found.known,
                                 "read": found.read, "not_read": found.not_read,
                                 "failed_countries": found.failed_countries})
    if found.looked:
        detail = (f"Your AI named {found.named} employers: {len(found.new)} more job lists Jobcu "
                  "can read" + (f" ({_listed(found.new)})" if found.new else "")
                  + f", {found.known} read already")
    elif found.since is not None:
        detail = (f"{found.read} employers your AI found on {found.since.day} "
                  f"{found.since:%B} are read")
    else:
        detail = ""
    if found.failed_countries:
        detail += "; some employer lookups are incomplete"
        run.note("Finding employers was incomplete in "
                 + ", ".join(COUNTRIES[code].name for code in found.failed_countries)
                 + ". Jobcu will try those countries again on your next search; "
                 "existing employer job lists are still read.")
    run.update("employers", "done", detail)


def _listed(names: list[str], most: int = 5) -> str:
    shown = ", ".join(names[:most])
    return shown + (f" and {len(names) - most} more" if len(names) > most else "")


# How long the end of a search waits for the career sites learned from its job links: the
# check runs beside the later steps and is usually done long before (employers.learn).
LEARN_WAIT_SECONDS = 120


def _usable_systems(settings) -> set[str]:
    """The career systems whose readers this person uses: those not switched off, and of those
    whose site terms restrict automated reading only the ones the person accepted (Settings).
    Employers on them are found and learned by themselves too."""
    off = set(disabled_sources(settings))
    return {source.system for source in career_sources() if source.id not in off}


def _learn_career_sites(run, settings, jobs, http) -> None:
    """Checks the employers' own career sites that this search's job links name, beside the later
    steps; usable ones are read from the next search on. Never on systems the person switched off
    or whose terms they haven't accepted, and a problem here never touches the search."""
    systems = _usable_systems(settings)
    # The search goes on with its jobs meanwhile: the check reads its own copies of the links.
    links = [replace(job, application_options=list(job.application_options)) for job in jobs]

    def learn() -> None:
        try:
            added = employers.learn(links, http, systems)
        except RequestStopped:
            return
        except Exception:  # noqa: BLE001 - learning is extra; the search goes on without it
            log.exception("Learning career sites from job links failed")
            return
        if added:
            run.note(learned_note(added))

    run.learning = threading.Thread(target=learn, name="learn-sites", daemon=True)
    run.learning.start()


def learned_note(added: list[str]) -> str:
    """The search's note about the employers' own job lists found in its jobs' links."""
    if len(added) == 1:
        return (f"Jobcu found one more employer's own job list in the links of this search's "
                f"jobs ({added[0]}). It is read from your next search on.")
    return (f"Jobcu found {len(added)} more employers' own job lists in the links of this "
            f"search's jobs ({_listed(added)}). They are read from your next search on.")


def _find_and_score(run, settings, client, keys, http, profile, plan, query, checkpoint) -> None:
    form = run.form
    _find_employers(run, settings, client, http, profile, plan)
    checkpoint()
    run.update("sources", "running")
    collected = pipeline.collect(query, http, keys, disabled_sources(settings), run)
    try:
        _learn_career_sites(run, settings, collected.jobs, http)
        if run.capture:
            run.capture.event("collected", jobs=collected.jobs, reports=collected.reports)
        run.collected_evidence = {
            "stage": "before_title_screening", "ads_found": collected.ads_found,
            "jobs": [{**asdict(job),
                      "posted_at": job.posted_at.isoformat() if job.posted_at else None,
                      "closes_at": job.closes_at.isoformat() if job.closes_at else None}
                     for job in collected.jobs],
            "reports": [asdict(report) for report in collected.reports],
        }
        ads_found = collected.ads_found  # source collection count, before the title filter
        names = {source_id: source.name for source_id, source in collected.sources.items()}
        working = [r for r in collected.reports if r.status in ("ok", "partial")]
        _forget_source_waits(run)
        deferred = {retry.source_id for retry in collected.pending_retries}
        for report in collected.reports:
            if (report.source not in deferred and report.message
                    and report.status in ("partial", "failed", "unavailable")):
                run.note(report.message if report.message.startswith(report.name)
                         else f"{report.name}: {report.message}")
        checkpoint()
        screened = _screen_career_titles(run, client, profile, collected)
        run.update("sources", "done" if working else "failed",
                   f"{ads_found} ads collected before matching and duplicate removal" + screened)
        checkpoint()

        run.update("filtering", "running")
        groups = pipeline.make_groups(collected)
        jobstore.link_copies(groups)
        remembered, repeats = jobstore.find_jobs(groups)
        # The memory knows a job by any language's listing of it; the search goes on with one.
        groups = pipeline.prefer_language_versions(groups, profile)
        states = jobstore.states([job_id for job_id in remembered if job_id])
        remembered_states = [states.get(job_id) if job_id else None for job_id in remembered]
        looked_ids = ([job_id for job_id in remembered if job_id]
                      + [job_id for same in repeats for job_id in same])
        shown = jobstore.first_assessed(looked_ids)
        last = jobstore.last_assessed(looked_ids)

        def first_shown(job_id, same):
            # Several remembered jobs with this employer, title and town: no saved state is shared,
            # but it isn't new either (SALT AND PEPPER's ad came back as a fifth "new" job).
            dates = [shown[i] for i in ([job_id] if job_id else same) if i in shown]
            return min(dates) if dates else None

        def recent_shown(job_id, same):
            dates = [last[i] for i in ([job_id] if job_id else same) if i in last]
            return max(dates) if dates else None

        shown_at = [first_shown(job_id, same)
                    for job_id, same in zip(remembered, repeats, strict=True)]
        last_shown_at = [recent_shown(job_id, same)
                         for job_id, same in zip(remembered, repeats, strict=True)]
        outcome = apply_rules(
            groups,
            remembered_states,
            first_shown=shown_at,
            last_shown=last_shown_at,
            started_at=query.started_at,
            posted_within_hours=form.posted_within_hours,
            job_types=form.job_types,
            exclude_remote=form.exclude_remote,
            countries=plan.countries,
        )
        reposts = _reposts_to_assess(groups, outcome.reposted, remembered, remembered_states,
                                     shown_at, query.started_at, last_shown_at=last_shown_at)
        if reposts:
            outcome.left_out["repost"] -= len(reposts)
            if not outcome.left_out["repost"]:
                del outcome.left_out["repost"]
        kept = sorted([*outcome.kept, *reposts])
        hidden = [i for i, s in enumerate(remembered_states) if s is not None and s.dismissed]
        if run.capture:
            run.capture.event("rules", groups=groups, kept=outcome.kept,
                              left_out=outcome.left_out, dismissed=hidden)
        hidden_ids, hidden_new = jobstore.remember([groups[i] for i in hidden], run.id)
        hidden_states = jobstore.states(hidden_ids)
        reported_links = applications.reported_urls()
        hidden_cards = [
            pipeline.build_card(
                groups[index], job_id=job_id, is_new=is_new, state=hidden_states.get(job_id),
                scored=None, plan=plan, source_names=names, possible_duplicate_of=None,
                started_at=query.started_at, posted_within_hours=form.posted_within_hours,
                reported_links=reported_links,
            )
            for index, job_id, is_new in zip(hidden, hidden_ids, hidden_new, strict=True)
        ]
        # Every job that passed these rules is kept together with what the search learns about it:
        # the conditions about places decide the rest, and the person may correct those later.
        position = {index: n for n, index in enumerate(kept)}
        job_pool = search_pool.Pool(
            search_id=run.id,
            jobs=[
                search_pool.PoolJob(dataclasses.replace(
                    group, possible_duplicate_of=position.get(group.possible_duplicate_of)
                ), reposted_first_seen=reposts.get(index))
                for index, group in ((index, groups[index]) for index in kept)
            ],
            profile=profile.model_dump(),
            left_out=dict(outcome.left_out),
            source_names=names,
            ads_found=ads_found,
            different_jobs=len(groups),
            hidden_cards=hidden_cards,
        )
        try:
            _decide(run, client, keys, http, settings, plan, job_pool, collected, hidden_cards,
                    checkpoint)
        except Exception:
            _preserve_interrupted_pool(run, job_pool)
            raise
    finally:
        collected.cancel_retries()


# A job Jobcu showed at least a week before and really posted again inside the window: the
# employer is still looking. It's assessed again with today's ads, places and links, like a new job,
# and labelled "Reposted", when its earlier assessment was worth a look and the person hasn't
# applied. An employer's verified later publication need not wait a week. Ordinary overlaps
# reuse earlier scores at display time. Reusing
# the earlier card instead (search 18) kept October's place checks and an Adzuna link ending on
# CV-Library, and stopped the search on a card older than its fields.
REPOSTED_AFTER = timedelta(days=7)
REPOSTED_MIN_SCORE = 55


def _reposts_to_assess(groups, indexes, remembered, states, shown_at,
                       started_at, *, last_shown_at=None) -> dict[int, str]:
    """The reposted jobs to assess again, each with when Jobcu first showed it."""
    picked: dict[int, int] = {}
    confirmed = set()
    for index in indexes:
        job_id, shown, state = remembered[index], shown_at[index], states[index]
        recent = (last_shown_at[index] if last_shown_at is not None else shown) or shown
        if employer_reposted(groups[index], recent, started_at):
            confirmed.add(index)
        if (job_id and shown and recent
                and (index in confirmed or started_at - recent >= REPOSTED_AFTER)
                and not (state and (state.applied or state.dismissed))
                and job_id not in picked.values()):
            picked[index] = job_id
    saved = jobstore.saved_cards(list(picked.values()))
    return {index: shown_at[index].isoformat() for index, job_id in picked.items()
            if index in confirmed or (
                (earlier := saved.get(job_id)) is not None
                and (earlier.get("score") or 0) >= REPOSTED_MIN_SCORE
                and not earlier.get("location_pending"))}


def _shown_before_in_found_town(groups, job_pool, indexes, started_at,
                                posted_within_hours, joined=()) -> dict[int, str]:
    """Jobs an earlier search showed, recognised only now that Jobcu found their town itself
    or joined their two ads.

    When a search begins, a job is matched to Jobcu's memory by its job sites' own numbers or by
    employer, title and town. A site that names no town ("Deutschland") or a neighbouring one
    leaves nothing to match, so the job looked new until its town was found in the ad's text or
    online, after that check. And two ads of one search with the same employer, title and town
    match no remembered job, since either could be it: an ad found on two sites, one without
    its text, looked like two new jobs although an earlier search had shown it. Once the full
    ads join them (`joined`: the jobs that took in another), the one job is looked up again.
    Returns why each such job leaves (a filters.REASONS key), by the rules a job recognised at
    the start follows; one really posted again long after it was shown stays and is labelled a
    repost (_reposts_to_assess)."""
    asked = [i for i in indexes if (jobidentity.found_town(groups[i]) or i in joined)
             and not job_pool.jobs[i].reposted_first_seen]
    if not asked:
        return {}
    remembered, repeats = jobstore.find_jobs([groups[i] for i in asked])
    looked_ids = ([job_id for job_id in remembered if job_id]
                  + [job_id for same in repeats for job_id in same])
    shown = jobstore.first_assessed(looked_ids)
    last = jobstore.last_assessed(looked_ids)
    states = jobstore.states([job_id for job_id in remembered if job_id])
    start = window_start(started_at, posted_within_hours)
    reasons: dict[int, str] = {}
    before_window: list[int] = []  # positions in `asked`
    shown_at: list[datetime | None] = []
    last_shown_at: list[datetime | None] = []
    for position, (index, job_id, same) in enumerate(zip(asked, remembered, repeats,
                                                         strict=True)):
        dates = [shown[i] for i in ([job_id] if job_id else same) if i in shown]
        first = min(dates) if dates else None
        last_dates = [last[i] for i in ([job_id] if job_id else same) if i in last]
        recent = max(last_dates) if last_dates else first
        shown_at.append(first)
        last_shown_at.append(recent)
        state = states.get(job_id) if job_id else None
        if state is not None and state.dismissed:
            reasons[index] = "dismissed"
        elif first is None or first >= started_at:
            continue  # never shown with a score and a checked place, or shown by this search
        elif employer_reposted(groups[index], recent, started_at):
            reasons[index] = "repost"
            before_window.append(position)
        elif recent is not None and start <= recent < started_at:
            reasons[index] = "shown_before"
        elif first < start:
            reasons[index] = "repost"
            before_window.append(position)
        else:
            reasons[index] = "shown_before"
    # One card for a job posted again: not a second one beside a repost the search kept already.
    kept_reposts = [job.group for job in job_pool.jobs if job.reposted_first_seen]
    already = set(jobstore.find_job_ids(kept_reposts)) if before_window and kept_reposts else set()
    reposts = _reposts_to_assess(
        [groups[i] for i in asked], [p for p in before_window if remembered[p] not in already],
        remembered, [states.get(job_id) if job_id else None for job_id in remembered],
        shown_at, started_at, last_shown_at=last_shown_at)
    for position, first_shown in reposts.items():
        job_pool.jobs[asked[position]].reposted_first_seen = first_shown
        del reasons[asked[position]]
    if reasons or reposts:
        log.info("Recognised once their town was found or their ads were joined: %d jobs shown "
                 "before leave, %d posted again stay", len(reasons), len(reposts))
    return reasons


def _record_first_posted_online(job_pool, index: int, when: datetime) -> None:
    """Keep the earliest verified online/employer posting date discovered for this pool job."""
    existing = parse_iso(job_pool.jobs[index].first_posted_online)
    if existing is None or when < existing:
        job_pool.jobs[index].first_posted_online = when.isoformat()


def _verify_direct_pages(run, groups, job_pool, candidates, http, started_at,
                         plan, measured, travel_meter, pending) -> None:
    """An employer copy can become the main ad after scoring and travel are already done."""
    indexes = [i for i in candidates if onlinepostings.needs_verification(
        groups[i], job_pool.jobs[i].scored, http.accepted_terms)]
    if not indexes:
        return
    run.update("places", "running",
               f"Checking {len(indexes)} direct employer postings")
    old_keys = {i: travel.job_key(groups[i]) for i in indexes}
    old_points = {i: travel.job_point(groups[i]) for i in indexes}

    def direct_date(index, when):
        # The employer's actual page takes precedence over a date in search notes.
        job_pool.jobs[index].first_posted_online = when.isoformat() if when else None

    def reject(index):
        direct_date(index, None)
        if saved := job_pool.jobs[index].online_evidence:
            saved["posting_url"] = ""  # Edit must not restore a rejected address.

    onlinepostings.verify_postings(
        groups, indexes, http, started_at, run.form.posted_within_hours,
        should_stop=lambda: run.stop_requested,
        on_first_posted=direct_date, on_rejected=reject,
    )
    _carry_travel_entries(plan, groups, old_keys, old_points)
    changed = [i for i in indexes if travel.job_key(groups[i]) != old_keys[i]]
    # Skip journeys for jobs that the employer has already confirmed too old or closed.
    start = window_start(started_at, run.form.posted_within_hours)
    moved = [i for i in changed
             if not _expired_posting(groups[i], job_pool.jobs[i], start, started_at)
             and _needs_travel_measure(groups[i], old_points[i], measured, check_point=True)]
    try:
        if moved and not run.stop_requested:
            travel_meter.measure(measured, groups, moved)
    finally:
        for i in changed:
            if pipeline.unchecked_location_conditions(groups[i], plan):
                pending.add(i)
            else:
                pending.discard(i)


def _score_verified_originals(run, client, profile, plan, groups, job_pool, candidates):
    """An employer's full ad can arrive after a summary was scored. Only retained,
    verified originals with a complete text merit another assessment."""
    pending = []
    for index in candidates:
        group, previous = groups[index], job_pool.jobs[index].scored
        best = group.best_description_copy
        if (previous and previous.get("evidence", {}).get("requirements_complete") is False
                and not previous.get("full_ad_check_pending")
                and best.source == "employer_page"
                and group.source_kinds.get(best.source) == "employer"
                and scoring._description(group)[1]):
            pending.append(index)
    if not pending or run.stop_requested:
        return

    def keep(index, revised):
        job = job_pool.jobs[index]
        if scoring.replaces_summary(job.scored, revised):
            job.scored = {
                **{k: job.scored[k] for k in ("read_online", "online_check") if k in job.scored},
                **revised, "assessed_employer_ad": True,
                "notes": [scoring.FULL_AD_NOTE, *revised["notes"]],
            }

    for step in run.steps:
        if step.id in ("places", "late_retries") and step.status == "running":
            run.update(step.id, "running",
                       f"Checking scores against {len(pending)} full employer ads")
            break
    already_unscored = scoring.NOT_SCORED in run.notes
    try:
        scoring.score_groups(client, profile, plan, groups, pending, on_result=keep)
    except AIError as exc:
        # Keep completed improvements and the first assessment for everything else.
        run.note("Some full employer ads could not be assessed. " + exc.message)
    finally:
        if not already_unscored:
            run.replace_notes([scoring.NOT_SCORED], [])
        for index in pending:
            job = job_pool.jobs[index]
            if not job.scored.get("assessed_employer_ad"):
                job.scored = {**job.scored, "full_ad_check_pending": True,
                              "notes": list(dict.fromkeys([*job.scored.get("notes", []),
                                                          scoring.FULL_AD_PENDING]))}


def _expired_posting(group, job, start, started_at) -> str | None:
    if group.closes_at is not None and group.closes_at < started_at:
        return "closed"
    online_date = parse_iso(job.first_posted_online)
    first = first_posted_by_employer(group, start, online_date=online_date)
    return "too_old" if relist_too_old(first, started_at) else None


def _filter_verified_postings(groups, job_pool, indexes, started_at,
                              posted_within_hours) -> dict[int, str]:
    """Drop jobs whose verified employer/online posting is closed, older than MAX_RELISTED_AGE
    (30 days), or already shown and ineligible to reappear as a repost.

    A job posted <= 30 days ago that was genuinely reposted inside the search window stays and is
    clearly labelled as reposted with the employer's original posting date (never "New") when it
    passes the normal repost rules (_reposts_to_assess) or has never been shown before."""
    if not indexes:
        return {}
    start = window_start(started_at, posted_within_hours)
    reasons: dict[int, str] = {}
    still_in: list[int] = []
    for index in indexes:
        group = groups[index]
        if reason := _expired_posting(group, job_pool.jobs[index], start, started_at):
            reasons[index] = reason
            continue
        still_in.append(index)
    # Re-check job memory now that canonical posting URLs or verified employer titles exist.
    check_memory = [
        i for i in still_in
        if not job_pool.jobs[i].reposted_first_seen
        and (groups[i].link_from_web or any(c.source == "employer_page" for c in groups[i].copies))
    ]
    if not check_memory:
        return reasons
    remembered, repeats = jobstore.find_jobs([groups[i] for i in check_memory])
    looked_ids = ([job_id for job_id in remembered if job_id]
                  + [job_id for same in repeats for job_id in same])
    shown = jobstore.first_assessed(looked_ids)
    last = jobstore.last_assessed(looked_ids)
    states = jobstore.states([job_id for job_id in remembered if job_id])
    before_window: list[int] = []
    shown_at: list[datetime | None] = []
    last_shown_at: list[datetime | None] = []
    for position, (index, job_id, same) in enumerate(zip(check_memory, remembered, repeats,
                                                         strict=True)):
        dates = [shown[i] for i in ([job_id] if job_id else same) if i in shown]
        first = min(dates) if dates else None
        last_dates = [last[i] for i in ([job_id] if job_id else same) if i in last]
        recent = max(last_dates) if last_dates else first
        shown_at.append(first)
        last_shown_at.append(recent)
        state = states.get(job_id) if job_id else None
        if state is not None and state.dismissed:
            reasons[index] = "dismissed"
        elif first is None or first >= started_at:
            continue
        elif employer_reposted(groups[index], recent, started_at):
            reasons[index] = "repost"
            before_window.append(position)
        elif recent is not None and start <= recent < started_at:
            reasons[index] = "shown_before"
        elif first < start:
            reasons[index] = "repost"
            before_window.append(position)
        else:
            reasons[index] = "shown_before"
    if before_window:
        kept_reposts = [job.group for job in job_pool.jobs if job.reposted_first_seen]
        already = set(jobstore.find_job_ids(kept_reposts)) if kept_reposts else set()
        reposts = _reposts_to_assess(
            [groups[i] for i in check_memory],
            [p for p in before_window if remembered[p] not in already],
            remembered, [states.get(job_id) if job_id else None for job_id in remembered],
            shown_at, started_at, last_shown_at=last_shown_at)
        for position, first_shown in reposts.items():
            job_pool.jobs[check_memory[position]].reposted_first_seen = first_shown
            del reasons[check_memory[position]]
    if reasons:
        log.info("Filtered after verifying employer postings: %s", dict(Counter(reasons.values())))
    return reasons


def _preserve_interrupted_pool(run, job_pool) -> None:
    """Keep completed evidence without masking the failure or starting more work."""
    if run.capture:
        run.capture.event("pool_checkpoint", pool=job_pool, interrupted=True)
    try:
        search_pool.save(job_pool)
    except Exception:
        log.exception("Keeping interrupted candidate evidence failed")
        run.note("Jobcu couldn't keep all candidate evidence from this interrupted search. "
                 "Previously saved jobs and marks are unchanged.")


def _decide(run, client, keys, http, settings, plan, job_pool, collected, hidden_cards,
            checkpoint, *, retry_requirements: bool = False) -> None:
    """Applies the conditions about places to the kept jobs, then checks, reads and scores the
    ones still in the running, and builds the results.

    A search does this once. Correcting the conditions afterwards does it again for the same
    jobs, reusing every answer already worked out, so only jobs that come back in cost AI.
    """
    form = run.form
    started_at = datetime.fromisoformat(run.started_at)
    profile = with_documents(Profile.model_validate(job_pool.profile))
    groups = [job.group for job in job_pool.jobs]
    last_save, last_count = 0.0, 0

    def save_progress(done: int | None = None) -> None:
        # Only the search thread serialises a checkpoint. Each worker publishes
        # whole research replies. Freeze the mapping before walking its values.
        nonlocal last_save, last_count
        if run.kind != "search" or not job_pool.jobs or run.stop_requested:
            return
        if (done is not None and last_count and done - last_count < PROGRESS_JOBS
                and time.monotonic() - last_save < PROGRESS_SECONDS):
            return
        last_save, last_count = time.monotonic(), done or 0
        try:
            job_pool.reports = [asdict(report) for report in collected.reports]
            snapshot = run.snapshot()
            snapshot["result"]["location"] = plan.model_dump()
            snapshot["result"].pop("jobs", None)
            snapshot["notes"] = [note for note in snapshot["notes"] if note != PROGRESS_WARNING]
            frozen = replace(job_pool, research_notes=job_pool.research_notes.copy())
            search_pool.save_progress(frozen, snapshot)
            run.replace_notes([PROGRESS_WARNING], [])
        except Exception:
            log.exception("Search %s could not save its progress", run.id)
            run.note(PROGRESS_WARNING)

    save_progress()
    deferred_references = any(c.anchor is not None and c.anchor.reference_deferred
                              and not c.switched_off for c in plan.conditions)
    # Travel times cost a request each, so they're measured last, only for jobs still worth a
    # closer look; everything else about places is worked out at once.
    measured = [c for c in plan.conditions if c.kind == "near" and c.max_minutes and c.filters]
    travel_meter = (travel.TravelMeter(client, keys, http, settings, note=run.note,
                                      hours=run.form.posted_within_hours,
                                      departure_from=started_at)
                    if measured else None)
    at_once = [c for c in plan.conditions if all(c is not m for m in measured)]
    ruled_out = [i for i, group in enumerate(groups) if fails_a_condition(group, at_once)]
    reported_links = applications.reported_urls()
    unavailable_routes = {i: reason for i, group in enumerate(groups)
                          if (reason := applications.exclusion_key(group, reported_links))}
    original = original_reasons(groups, window_start(started_at, form.posted_within_hours))
    ruled_out = [i for i in ruled_out if i not in unavailable_routes and i not in original]
    # A job that an earlier pass found to be another one of this pool (_join_same_jobs).
    joined = {i for i, job in enumerate(job_pool.jobs) if job.same_as is not None}
    ruled_out = [i for i in ruled_out if i not in joined]
    excluded = set(ruled_out) | set(unavailable_routes) | set(original) | joined
    in_running = [i for i in range(len(groups)) if i not in excluded]
    unchecked = [i for i in in_running if job_pool.jobs[i].unrelated is None]
    if unchecked:
        def keep_preliminary(index, unrelated, towns):
            job_pool.jobs[index].unrelated = unrelated
            if towns is not None:
                groups[index].place_from_text = towns

        own_titles = [*profile.target_roles, *(
            term["text"] for term in run.result.get("search_words", [])
            if term.get("kind") == "job_title")]
        checked = quick_pass(client, profile, groups, unchecked, on_result=keep_preliminary,
                             job_types=form.job_types, own_titles=own_titles)
        for index in unchecked:
            job_pool.jobs[index].unrelated = index in checked.unrelated
        for index, places in checked.places.items():
            groups[index].place_from_text = places
        # Where the ad's text named the town, the conditions about places can decide now.
        placed = [i for i, places in checked.places.items() if places]
        newly_out = [i for i in placed
                     if fails_a_condition(groups[i], at_once)
                     or fails_named_places(groups[i], plan)]
        ruled_out = sorted([*ruled_out, *newly_out])
        in_running = [i for i in in_running if i not in set(newly_out)]
    unrelated = [i for i in in_running if job_pool.jobs[i].unrelated]
    candidates = [i for i in in_running if not job_pool.jobs[i].unrelated]
    if measured and candidates and not deferred_references:
        run.update("filtering", "running", "Measuring travel times")
        if not keys.get(travel.KEY_NAME):
            run.note("Travel times are AI estimates. A Google Maps key in Settings gives real "
                     "ones.")
        travel_meter.measure(measured, groups, candidates)
        too_far = {i for i in candidates if fails_a_condition(groups[i], measured)}
        candidates = [i for i in candidates if i not in too_far]
        ruled_out += sorted(too_far)
    run.update(
        "filtering",
        "done",
        f"{job_pool.different_jobs} different jobs, {len(candidates)} worth a closer look",
    )
    checkpoint()

    to_score = [i for i in candidates if job_pool.jobs[i].scored is None]
    points_before_details = {i: travel.job_point(groups[i]) for i in to_score}
    keys_before_details = {i: travel.job_key(groups[i]) for i in to_score}
    run.update("details", "running")
    # A job only job sites listed, of an employer whose career site Jobcu reads: its own posting
    # gives the employer's link, full ad and date (an older one makes it a labelled repost).
    if any(employerpostings.needs_posting(groups[i]) for i in to_score):
        run.update("details", "running", "Looking for employers' own postings")
        found = employerpostings.find(
            groups, to_score, collected.sources, http, keys,
            {report.source: report for report in collected.reports},
            lambda: run.stop_requested, run.note,
            window_start(started_at, form.posted_within_hours))
        if found:
            log.info("Employers' own postings joined %d jobs found only on job sites", found)
    pipeline.load_full_ads(groups, to_score, collected, http, keys, run)
    run.update("details", "done", "Full ads read where available")
    checkpoint()
    run.update("eligibility", "running")

    # Full or remembered text can reveal an original date, closing date or other objective
    # fact absent from the list summary. Recheck those facts before spending AI on scoring.
    detail_rules = apply_rules(
        [groups[i] for i in candidates], [None] * len(candidates), started_at=started_at,
        posted_within_hours=form.posted_within_hours, job_types=form.job_types,
        exclude_remote=form.exclude_remote, countries=plan.countries,
    )
    candidates = [candidates[i] for i in detail_rules.kept]
    # Full vacancy text and direct employer copies get the first say. A remembered
    # workplace must still meet this search's travel and other location conditions.
    workplace_memory.recall(groups, candidates)
    joined_now = _join_same_jobs(groups, job_pool, candidates, plan, points_before_details)
    candidates = [i for i in candidates if i not in joined_now]
    kept = set(candidates)
    to_score = [i for i in to_score if i in kept]

    # A job whose town nobody gave is scored first and looked up online afterwards, only when it
    # is worth it (below). A look-up costs several scorings: before scoring, search 22 looked up
    # 103 towns, and 47 of those jobs then scored under 50 (ROADMAP 97). Look-ups an earlier
    # pass of this search finished are used again, never bought twice. If the reference facts
    # themselves failed, a town can't decide a condition about places: its look-up waits.
    hard_conditions = [c for c in plan.conditions
                       if not c.switched_off and c.kind != "about_job"]
    about_job_texts = {c.text for c in plan.conditions if c.kind == "about_job"}
    unread_place_notes = [t for t in plan.not_checked_yet if t not in about_job_texts]
    reference_ready = (not unread_place_notes and all(
        c.status != "not_checked" and (c.kind != "near" or c.reference_status == "applied"
                                      or c.anchor is not None and c.anchor.reference_deferred)
        for c in hard_conditions))
    online_done = 0

    def keep_online(index: int, evidence: dict) -> None:
        nonlocal online_done
        job_pool.jobs[index].online_evidence = evidence
        online_done += 1
        save_progress(online_done)

    early_lookup = jobplace.saved_lookups(groups, {
        i: job.online_evidence for i, job in enumerate(job_pool.jobs)
        if job.online_evidence is not None})

    # A town found in the ad's text or online can show that an earlier search listed this job.
    seen_again = _shown_before_in_found_town(groups, job_pool, candidates, started_at,
                                             form.posted_within_hours,
                                             joined=set(joined_now.values()))
    candidates = [i for i in candidates if i not in seen_again]
    to_score = [i for i in to_score if i not in seen_again]

    # Joining an employer's own posting or another copy can switch group.main (and thus job_key)
    # without moving the workplace; carry the already-measured travel entry onto the new key so
    # it stays valid without re-asking Google Maps.
    _carry_travel_entries(plan, groups, keys_before_details, points_before_details)

    # Original metadata or newly joined multi-site copies may move the workplace or leave a site
    # without a matching travel entry; measure only those changed or missing entries again.
    moved = [i for i in candidates if _needs_travel_measure(
        groups[i], points_before_details.get(i), measured,
        check_point=i in points_before_details and (i in to_score or i in joined_now.values()),
    )]
    if deferred_references:
        from jobcu import reference_places

        run.update("eligibility", "running", "Checking reachable living cities")
        # A retry or edit the person asked for looks up recently unknown cities again.
        reference_places.resolve_for_jobs(client, plan, [groups[i] for i in candidates],
                                          retry_unknown=run.kind == "reapply")
        run.set_result("location", plan.model_dump())
        for warning in condition_warnings(plan):
            run.note(warning)
        checkpoint()
        if measured and candidates:
            run.update("eligibility", "running", "Measuring travel times")
            travel_meter.measure(measured, groups, candidates)
    elif measured and moved:
        run.update("eligibility", "running", "Measuring travel times")
        travel_meter.measure(measured, groups, moved)
    detail_location_failures = {i for i in candidates
                                if fails_a_condition(groups[i], plan.conditions)
                                or fails_named_places(groups[i], plan)}
    ruled_out = sorted(set(ruled_out) | detail_location_failures)
    candidates = [i for i in candidates if i not in detail_location_failures]
    location_pending = {i for i in candidates
                        if pipeline.unchecked_location_conditions(groups[i], plan)}
    # A job whose location condition still lacks evidence is scored too, so its own fit can be
    # judged meanwhile: search 9 listed 125 of 179 jobs without any order, and search 14 left
    # close fits whose ads name only a state among 21 jobs nobody could rank. It stays out of the
    # matches until the evidence arrives, and the online checks still wait for it. A job whose
    # places contradict each other is scored too: scoring reads the ad, not a guessed place (17
    # related jobs with several workplaces were never scored in search 22).
    to_score = [i for i in to_score if i in candidates]
    run.update("eligibility", "done", (
        f"{len(location_pending)} jobs still need location evidence" if location_pending
        else "Location conditions checked for the remaining jobs"))

    if retry_requirements:
        eligible = [i for i in candidates if i not in location_pending
                    and _ad_exclusion(groups[i], job_pool.jobs[i].scored, form) is None]
        _retry_requirements(run, client, job_pool, settings, indexes=eligible)

    run.update("scoring", "running")
    save_progress()
    order = pipeline.newest_first(groups, to_score)
    cap = settings.limits.scoring_cap or len(order)  # None: no limit
    scored_now: dict[int, dict] = {}
    def keep_score(index, result):
        job_pool.jobs[index].scored = result
        scored_now[index] = result

    # Stop, once jobs are scored, shows them: the person expects to keep what the search worked
    # out (a search stopped late in its look-ups had no cards at all, only "Continue"). From
    # here on a stop ends the remaining AI and network work, the results are built from what is
    # done, and "Retry incomplete checks" finishes the rest. With nothing scored, and when
    # corrections to a finished search are stopped, the attempt ends without results as before.
    stopped = False

    @contextmanager
    def until_stopped():
        """Work that a stop ends early; each use starts with a checkpoint."""
        nonlocal stopped
        try:
            yield
        except (SearchStopped, RequestStopped):
            if run.kind == "reapply" or all(job.scored is None for job in job_pool.jobs):
                raise
            stopped = run.stopped_with_results = True

    position = 0
    while position < len(order) and not stopped:
        chunk = order[position : position + cap] if position == 0 else order[position:]
        if position > 0:
            remaining = len(order) - position
            wants_more = run.ask({
                "kind": "scoring_cap",
                "message": (
                    f"Jobcu has scored {position} jobs, the limit you set for one search. "
                    f"{remaining} more jobs are waiting. Score them too? This uses more AI."
                ),
                "yes": f"Score {remaining} more",
                "always": "Always score them all",
                "no": "Show results now",
            })
            if not wants_more:
                break
            if run.answered_always:
                _no_limit("scoring_cap", run, "Jobcu scores every job in every search from now on")
                cap = len(order)
            chunk = order[position : position + cap]

        def progress(done, total, base=position):
            run.update("scoring", "running", f"{base + done} of {len(order)} jobs")
            if done < total or base + done < len(order):
                save_progress(base + done)

        with until_stopped():
            scored_now.update(scoring.score_groups(client, profile, plan, groups, chunk,
                                                  on_progress=progress, on_result=keep_score))
            position += len(chunk)
            checkpoint()
    for index, result in scored_now.items():
        job_pool.jobs[index].scored = result
    nothing_new = not scored_now and run.kind == "reapply"
    with until_stopped():
        checkpoint()
    if stopped:
        run.update("scoring", "interrupted",
                   f"{len(scored_now)} of {len(order)} jobs scored before you stopped")
    else:
        run.update("scoring", "done",
                   "Nothing new to score" if nothing_new else f"{len(scored_now)} jobs scored")

    # The best jobs whose town nobody gave, and those near the top scored from a short summary:
    # the person's AI finds their ads online. The conditions about places then decide about
    # them too, and the rules for languages and experience are applied to the full ad.
    run.update("places", "running")
    save_progress()
    for index in candidates:
        if job_pool.jobs[index].scored is not None:
            job_pool.jobs[index].scored = scoring.with_location_confidence(
                job_pool.jobs[index].scored, profile, plan, groups[index],
            )
    eligible = [i for i in candidates
                if _ad_exclusion(groups[i], job_pool.jobs[i].scored, form) is None]
    research_candidates = [i for i in eligible if i not in location_pending]
    # The town of every job worth it when a place condition or named place needs it, or when the
    # ad is only a summary (which also looks up the full ad's requirements). When a search has no
    # location conditions and already has the full ad, looking up a missing town online would burn
    # searches without affecting eligibility.
    needs_town_for_filter = bool(hard_conditions or plan.places)
    later_towns = [i for i in eligible if jobplace.needs_looking_up(groups[i])
                   and (needs_town_for_filter
                        or not groups[i].best_description_copy.description_is_complete)
                   and not travel.workplace_conflict(groups[i])
                   and (i not in location_pending or reference_ready)
                   and scoring.evidence_priority(job_pool.jobs[i].scored) >= jobplace.MIN_SCORE]
    need_requirements = [i for i in research_candidates
                         if i not in early_lookup.asked
                         if jobplace.needs_requirements(groups[i], job_pool.jobs[i].scored)]
    need_town = later_towns
    worth_it = sorted(set(later_towns) | set(need_requirements),
                      key=lambda i: -scoring.evidence_priority(job_pool.jobs[i].scored))
    looked_up = early_lookup
    with until_stopped():
        checkpoint()
        looked_up = _look_up_online(run, client, settings, groups, job_pool, profile, worth_it,
                                    early_lookup, keep_online)
    if stopped:
        # What the interrupted look-ups had finished is in the pool already (keep_online).
        looked_up = jobplace.saved_lookups(groups, {
            i: job.online_evidence for i, job in enumerate(job_pool.jobs)
            if job.online_evidence is not None})
    for index in looked_up.asked:
        scored = job_pool.jobs[index].scored
        found = looked_up.requirements.get(index)
        if scored and "evidence" in scored:
            # A full ad Jobcu already read says more than what the AI found about it online.
            summary = not groups[index].best_description_copy.description_is_complete
            if found is not None and summary:
                scored = scoring.with_ad_read_online(scored, profile, found.languages,
                                                     found.years_required,
                                                     role_and_skills=found.role_and_skills,
                                                     role_words=found.role_words,
                                                     requirement_checks=found.requirement_checks,
                                                     **found.blockers)
            status = ("not_found" if found is None else "complete"
                      if found.role_and_skills is not None and found.requirement_checks is not None
                      else "incomplete")
            job_pool.jobs[index].scored = {**scored, "read_online": True, "online_check": status}
    placed = [i for i in later_towns if groups[i].place_from_web]
    if placed and not stopped and _references_needed(plan, [groups[i] for i in placed]):
        # Cities near a town found only now were never needed before: their facts are looked
        # up like those near the other workplaces (each fact once, earlier ones kept).
        from jobcu import reference_places

        for condition in plan.conditions:
            if condition.kind == "near" and condition.anchor is not None and (
                    condition.anchor.look_up and not condition.switched_off):
                condition.anchor.reference_deferred = True
        with until_stopped():
            checkpoint()
            reference_places.resolve_for_jobs(client, plan, [groups[i] for i in placed])
        run.set_result("location", plan.model_dump())
    fails = [i for i in placed
             if fails_a_condition(groups[i], at_once) or fails_named_places(groups[i], plan)]
    if measured and placed:
        in_reach = [i for i in placed if i not in fails]
        with until_stopped():
            checkpoint()
            travel_meter.measure(measured, groups, in_reach)
        fails += [i for i in in_reach if fails_a_condition(groups[i], measured)]
        if stopped:
            # A journey the stop left unmeasured is a condition still without evidence.
            location_pending |= {i for i in in_reach if i not in fails
                                 and pipeline.unchecked_location_conditions(groups[i], plan)}
    # The ad found online places the job in a country the person didn't search (Adzuna's UK
    # list carried US, Canadian and Australian jobs as "UK"): it leaves like any job abroad, and
    # its card says where the ad is.
    abroad = [i for i in candidates if i in looked_up.asked and groups[i].found_elsewhere
              and groups[i].found_elsewhere.get("country") not in plan.countries]
    fails = list(dict.fromkeys([*fails, *abroad]))
    ruled_out = sorted([*ruled_out, *fails])
    candidates = [i for i in candidates if i not in set(fails)]
    # A town resolved online can show that two cards are copies of the same vacancy (for example
    # one board using an unrecognised foreign city spelling while another used the local name).
    joined_web = (
        _join_same_jobs(groups, job_pool, candidates, plan, points_before_details)
        if placed else {}
    )
    if joined_web:
        candidates = [i for i in candidates if i not in joined_web]
    # Research can settle a missing town or call an earlier journey into question.
    location_pending = {i for i in candidates
                        if pipeline.unchecked_location_conditions(groups[i], plan)}
    seen_again.update(_shown_before_in_found_town(
        groups, job_pool, candidates, started_at, form.posted_within_hours,
        joined=set(joined_web.values()),
    ))
    candidates = [i for i in candidates if i not in seen_again]
    found_online = []
    if need_town:
        towns = sum(1 for i in need_town if groups[i].place_from_web)
        found_online.append(f"the town of {towns} of {len(need_town)} jobs")
    if need_requirements:
        read = sum(1 for i in need_requirements if i in looked_up.requirements)
        found_online.append(f"the requirements of {read} of {len(need_requirements)} jobs")
    # Good jobs whose links take applications only from visitors in the UK stay; the employer's
    # own posting is looked for online (livepostings.py).
    need_posting = sorted(
        (i for i in candidates
         if livepostings.needs_posting(groups[i], job_pool.jobs[i].scored)),
        key=lambda i: (i in location_pending, -_score(job_pool.jobs[i])),
    )
    if need_posting and not stopped and not client.web_research_unavailable_reason():
        run.update("places", "running",
                   f"Looking for the employers' own postings of {len(need_posting)} jobs")
        with until_stopped():
            checkpoint()
            posted = livepostings.find_postings(
                client, groups, need_posting,
                research_cache=job_pool.research_notes,
                started_at=started_at,
                on_date=lambda idx, when: _record_first_posted_online(job_pool, idx, when),
            )
            found_online.append(
                f"the employer's posting for {posted} of {len(need_posting)} jobs")
    if http is not None and not stopped:
        with until_stopped():
            _verify_direct_pages(run, groups, job_pool, candidates, http, started_at,
                                 plan, measured, travel_meter, location_pending)
    verified_fails = {i for i in candidates if groups[i].main.source == "employer_page"
                      and (fails_a_condition(groups[i], plan.conditions)
                           or fails_named_places(groups[i], plan))}
    if verified_fails:
        ruled_out = sorted(set(ruled_out) | verified_fails)
        candidates = [i for i in candidates if i not in verified_fails]
        location_pending -= verified_fails
    verified_dropped = _filter_verified_postings(
        groups, job_pool, candidates, started_at, form.posted_within_hours)
    if verified_dropped:
        seen_again.update(verified_dropped)
        candidates = [i for i in candidates if i not in verified_dropped]
        location_pending = {i for i in location_pending if i not in verified_dropped}
    if not stopped:
        with until_stopped():
            _score_verified_originals(run, client, profile, plan, groups, job_pool, candidates)
    unavailable = client.web_research_unavailable_reason()
    if stopped:
        run.update("places", "interrupted", "Found online before you stopped: "
                   + ", ".join(found_online) if found_online else "Stopped before any look-up")
    elif worth_it and unavailable:
        run.update("places", "skipped", unavailable)
    else:
        run.update("places", "done", "Found online: " + ", ".join(found_online)
                   if found_online else "Nothing needed looking up")

    save_progress()
    # Overlapped background source retries (e.g. Workday hosts waiting out a temporary human check)
    # have been ticking during filtering, full ads, scoring and look-ups; fold any recovered jobs
    # into the single final card build below.
    if collected.pending_retries:
        # Capture the original career-titles suffix so updating the collected count later keeps it.
        prior_sources = next((s.detail for s in run.steps if s.id == "sources"), "")
        sources_suffix = (prior_sources[prior_sources.index(" ("):]
                          if " (" in prior_sources else "")
        waited_for_retries = False
        if not stopped and any(not retry.done.is_set() for retry in collected.pending_retries):
            waited_for_retries = True
            # Append a dedicated final step instead of flipping step 6 ("Searching job sources")
            # backwards to running after step 11 already finished.
            run.ensure_step("late_retries", "Retrying refused job sites")
            # Scoring and online checks are already complete for the initial collection: show
            # those cards immediately as read-only preliminary results so a fast AI provider
            # doesn't leave the person staring at a blank results screen during a long retry wait.
            _publish_preliminary_results(
                run, form, profile, plan, job_pool, collected, groups, candidates,
                ruled_out, abroad, unrelated, location_pending, hidden_cards,
                detail_rules.left_out, unavailable_routes, original, seen_again,
                started_at,
            )
            with until_stopped():
                for retry in collected.pending_retries:
                    if not retry.done.is_set():
                        run.update(
                            "late_retries", "running",
                            f"Waiting to retry {retry.source_name} — "
                            "results found so far are shown below; Stop finishes now with them",
                        )
                        while not retry.done.wait(timeout=0.25):
                            checkpoint()
                # The background retry thread can observe stop_requested and set retry.done
                # before wait() times out; check once more so Stop always records stopped status.
                checkpoint()
        _forget_source_waits(run)
        for retry in collected.pending_retries:
            if (retry.done.is_set() and retry.report.message
                    and retry.report.status in ("partial", "failed", "unavailable")):
                run.note(retry.report.message if retry.report.message.startswith(retry.report.name)
                         else f"{retry.report.name}: {retry.report.message}")
        late_jobs = [job for retry in collected.pending_retries if retry.done.is_set()
                     for job in retry.jobs]
        if late_jobs and not stopped:
            if waited_for_retries:
                run.update("late_retries", "running", "Checking recovered jobs")
            with until_stopped():
                late_result = _assess_late_jobs(
                    run, client, keys, http, settings, profile, plan, job_pool, collected,
                    groups, candidates, hidden_cards, late_jobs, started_at, travel_meter,
                    measured, at_once, deferred_references, reference_ready, reported_links,
                    points_before_details, checkpoint,
                )
                candidates = late_result["candidates"]
                ruled_out = sorted(set(ruled_out) | set(late_result["ruled_out"]))
                unrelated = [*unrelated, *late_result["unrelated"]]
                location_pending = location_pending | late_result["location_pending"]
                unavailable_routes.update(late_result["unavailable_routes"])
                original.update(late_result["original"])
                seen_again.update(late_result["seen_again"])
                detail_rules.left_out.update(late_result["detail_left_out"])
                abroad = list(dict.fromkeys([*abroad, *late_result["abroad"]]))
                unchecked = [*unchecked, *late_result["unchecked"]]
                scored_now.update(late_result["scored_now"])
                save_progress()
        working_now = [r for r in collected.reports if r.status in ("ok", "partial")]
        unfinished_retries = [retry for retry in collected.pending_retries
                              if not retry.done.is_set()]
        if stopped and (unfinished_retries or (waited_for_retries and not late_jobs)):
            run.note("Late retries of refused sites were skipped when you stopped the search.")
        if waited_for_retries:
            recovered_ads = sum(1 for job in late_jobs if not job.older_copy)
            if stopped:
                run.update("late_retries", "interrupted",
                           "Stopped; results found earlier are kept")
            elif recovered_ads:
                noun = "ad" if recovered_ads == 1 else "ads"
                run.update("late_retries", "done",
                           f"{recovered_ads} more {noun} recovered and checked")
            else:
                run.update("late_retries", "done",
                           "Refused sites still couldn't be read; Jobcu tries again next search")
        if any(retry.done.is_set() for retry in collected.pending_retries) or unfinished_retries:
            run.update("sources", "done" if working_now else "failed",
                       f"{job_pool.ads_found} ads collected before matching and duplicate removal"
                       + sources_suffix)

    if not stopped:
        with until_stopped():
            _repair_rejected_quotes(run, client, profile, [
                job_pool.jobs[i] for i in candidates if i in scored_now
                and i not in location_pending
                and _ad_exclusion(groups[i], job_pool.jobs[i].scored, form) is None])

    # Facts only the ad text revealed can still rule a job out.
    left_out = Counter(job_pool.left_out)
    left_out.update(detail_rules.left_out)
    left_out.update(unavailable_routes.values())
    left_out.update(original.values())
    left_out.update(seen_again.values())
    if ruled_out:
        left_out["location_condition"] = len(set(ruled_out) - set(abroad))
        left_out["country"] += len(abroad)
    shown: list[int] = []
    # Reports can be added while a search runs; full ads may also expose another route.
    reported_links = applications.reported_urls()
    for index in candidates:
        result = job_pool.jobs[index].scored
        if result is not None:
            result = scoring.with_location_confidence(result, profile, plan, groups[index])
            job_pool.jobs[index].scored = result
        if route := applications.exclusion_key(groups[index], reported_links):
            left_out[route] += 1
        elif reason := _ad_exclusion(groups[index], result, form):
            left_out[reason] += 1
        else:
            shown.append(index)

    job_ids, new_flags = jobstore.remember([groups[i] for i in shown], run.id)
    id_of = dict(zip(shown, job_ids, strict=True))
    new_of = dict(zip(shown, new_flags, strict=True))
    same_posting = livepostings.same_postings(groups, shown,
                                              lambda index: _score(job_pool.jobs[index]))
    elsewhere = dedupe.same_ad_elsewhere(groups, shown)
    try:
        posters = pipeline.same_vacancy_posters(groups, shown)
    except Exception:  # a note only: it never costs the search its cards
        log.exception("Recruiters' copies of one vacancy couldn't be told apart")
        posters = {}
    states = jobstore.states(job_ids)
    first_seen = jobstore.first_seen(job_ids)
    names = job_pool.source_names

    def card(index: int) -> dict:
        duplicate = groups[index].possible_duplicate_of
        if duplicate is None:
            duplicate = same_posting.get(index)
        return pipeline.build_card(
            groups[index],
            job_id=id_of[index],
            is_new=new_of[index],
            state=states.get(id_of[index]),
            scored=job_pool.jobs[index].scored,
            location_pending=index in location_pending,
            plan=plan,
            source_names=names,
            possible_duplicate_of=id_of.get(duplicate) if duplicate is not None else None,
            started_at=started_at,
            posted_within_hours=form.posted_within_hours,
            first_seen_at=first_seen.get(id_of[index]),
            reported_links=reported_links,
            reposted_first_seen=job_pool.jobs[index].reposted_first_seen,
            first_posted_online=parse_iso(job_pool.jobs[index].first_posted_online),
            same_ad_in=[place for other in elsewhere.get(index, [])
                        if (place := pipeline.card_place(groups[other], plan.countries))],
            same_vacancy_posters=posters.get(index),
        )

    shown, cards = assessments.combine_current(shown, [card(i) for i in shown])
    # Reposted cards kept by a search before reposts were assessed again (an interrupted pool);
    # a mark made since can still hide them.
    marks = jobstore.states([c["job_id"] for c in job_pool.reposted_cards])
    for reposted in job_pool.reposted_cards:
        mark = marks.get(reposted["job_id"])
        if not (mark and (mark.applied or mark.dismissed)):
            # Also cards kept in an interrupted pool from before reposts were assessed again.
            cards.append({"deductions": [], "score_checks": [], **reposted,
                          "location_pending": False, "state": asdict(mark or jobstore.JobState())})
    # Jobs a condition the person wrote ruled out are listed (without scores), so they can see
    # what the condition did and judge whether the AI read it right.
    ruled_out_cards = [
        pipeline.build_card(
            groups[index], job_id=0, is_new=False, state=None, scored=None, plan=plan,
            source_names=names, possible_duplicate_of=None, started_at=started_at,
            posted_within_hours=form.posted_within_hours, ruled_out=True,
            reported_links=reported_links,
        )
        for index in ruled_out[:MAX_RULED_OUT_SHOWN]
    ]
    for index in shown:
        workplace_memory.remember_employer(groups[index])
    jobstore.save_cards(cards)
    job_pool.reports = [asdict(report) for report in collected.reports]
    unique = pipeline.unique_counts(groups, shown)
    reasons = {**REASONS, "remote_text": "Fully remote, according to the ad text",
               "job_type_text": "A job type you didn't tick, according to the ad text"}
    run.set_result("location", plan.model_dump())
    # The sample of rejected cards is capped for display. Keep every known rejected ID
    # so an overlapping search cannot restore one that failed the current conditions.
    excluded = [i for i in ruled_out if i < len(groups)]
    excluded.extend(i for i, why in seen_again.items() if why != "shown_before")
    excluded.extend(i for i in candidates if i not in id_of)
    excluded_ids = jobstore.find_job_ids([groups[i] for i in set(excluded)]) if excluded else []
    jobs_result = {
        "excluded_job_ids": sorted({i for i in excluded_ids if i}),
        "cards": pipeline.sort_cards([c for c in cards if c["date_known"]
                                      and not c.get("location_pending")]),
        "date_unknown": pipeline.sort_cards([c for c in cards if not c["date_known"]
                                             and not c.get("location_pending")]),
        "location_unchecked": pipeline.sort_cards([c for c in cards
                                                   if c.get("location_pending")]),
        "hidden": hidden_cards,
        "ruled_out_by_conditions": ruled_out_cards,
        "new_count": sum(1 for c in cards if c["is_new"]),
        "counts": {
            "ads_found": job_pool.ads_found,
            "different_jobs": job_pool.different_jobs,
            "left_out": [{"reason": reasons[k], "count": v} for k, v in left_out.items() if v],
            "unrelated": len(unrelated),
            "unrelated_titles": sorted({groups[i].main.title for i in unrelated})[:200],
            "not_scored": sum(c.get("score") is None and not c.get("location_pending")
                              for c in cards),
            "location_unchecked": sum(bool(c.get("location_pending")) for c in cards),
            "shown": len(cards),
        },
        "sources": [
            {**report, "unique": unique.get(report["source"], 0)} for report in job_pool.reports
        ],
    }
    run.set_result("jobs", jobs_result)
    if not stopped:
        for audit_note in selfaudit.audit_search(jobs_result, plan.countries, run.id):
            run.note(audit_note)
    search_pool.save(job_pool)
    _note_word_yield(run, groups, job_pool, shown)
    if run.capture:
        run.capture.event("decided", pool=job_pool)
    # Only what this pass worked out is new for the score check.
    worked_on = set(unchecked) | set(scored_now)
    _keep_for_the_score_check(
        groups,
        [i for i in shown if i in worked_on],
        {i: job_pool.jobs[i].scored for i in worked_on if job_pool.jobs[i].scored},
        {i for i in unrelated if i in worked_on},
        plan,
    )


def _publish_preliminary_results(
    run, form, profile, plan, job_pool, collected, groups, candidates, ruled_out, abroad,
    unrelated, location_pending, hidden_cards, detail_left_out, unavailable_routes, original,
    seen_again, started_at,
) -> None:
    """Show already-scored results while background source retries finish, without writing to
    jobstore (so late-recovered jobs see the exact same remembered history)."""
    left_out = Counter(job_pool.left_out)
    left_out.update(detail_left_out)
    left_out.update(unavailable_routes.values())
    left_out.update(original.values())
    left_out.update(seen_again.values())
    if ruled_out:
        left_out["location_condition"] = len(set(ruled_out) - set(abroad))
        left_out["country"] += len(abroad)
    reported_links = applications.reported_urls()
    scored_preview: dict[int, dict | None] = {}
    shown: list[int] = []
    for index in candidates:
        result = job_pool.jobs[index].scored
        if result is not None:
            result = scoring.with_location_confidence(result, profile, plan, groups[index])
        scored_preview[index] = result
        if route := applications.exclusion_key(groups[index], reported_links):
            left_out[route] += 1
        elif reason := _ad_exclusion(groups[index], result, form):
            left_out[reason] += 1
        else:
            shown.append(index)

    known_ids = jobstore.find_job_ids([groups[i] for i in shown])
    id_of = {index: (job_id or 0) for index, job_id in zip(shown, known_ids, strict=True)}
    new_of = {index: (job_id is None) for index, job_id in zip(shown, known_ids, strict=True)}
    same_posting = livepostings.same_postings(groups, shown,
                                              lambda index: _score(job_pool.jobs[index]))
    elsewhere = dedupe.same_ad_elsewhere(groups, shown)
    try:
        posters = pipeline.same_vacancy_posters(groups, shown)
    except Exception:
        log.exception("Recruiters' copies of one vacancy couldn't be told apart")
        posters = {}
    existing_ids = [job_id for job_id in id_of.values() if job_id]
    states = jobstore.states(existing_ids)
    first_seen = jobstore.first_seen(existing_ids)
    names = job_pool.source_names

    def card(index: int) -> dict:
        duplicate = groups[index].possible_duplicate_of
        if duplicate is None:
            duplicate = same_posting.get(index)
        dup_id = id_of.get(duplicate) if duplicate is not None else None
        return pipeline.build_card(
            groups[index],
            job_id=id_of[index],
            is_new=new_of[index],
            state=states.get(id_of[index]) if id_of[index] else None,
            scored=scored_preview[index],
            location_pending=index in location_pending,
            plan=plan,
            source_names=names,
            possible_duplicate_of=dup_id or None,
            started_at=started_at,
            posted_within_hours=form.posted_within_hours,
            first_seen_at=first_seen.get(id_of[index]) if id_of[index] else None,
            reported_links=reported_links,
            reposted_first_seen=job_pool.jobs[index].reposted_first_seen,
            first_posted_online=parse_iso(job_pool.jobs[index].first_posted_online),
            same_ad_in=[place for other in elsewhere.get(index, [])
                        if (place := pipeline.card_place(groups[other], plan.countries))],
            same_vacancy_posters=posters.get(index),
        )

    shown, cards = assessments.combine_current(shown, [card(i) for i in shown])
    ruled_out_cards = [
        pipeline.build_card(
            groups[index], job_id=0, is_new=False, state=None, scored=None, plan=plan,
            source_names=names, possible_duplicate_of=None, started_at=started_at,
            posted_within_hours=form.posted_within_hours, ruled_out=True,
            reported_links=reported_links,
        )
        for index in ruled_out[:MAX_RULED_OUT_SHOWN]
    ]
    reports = [asdict(report) for report in collected.reports]
    unique = pipeline.unique_counts(groups, shown)
    reasons = {**REASONS, "remote_text": "Fully remote, according to the ad text",
               "job_type_text": "A job type you didn't tick, according to the ad text"}
    run.set_result("location", plan.model_dump())
    run.set_result("jobs", {
        "preliminary": True,
        "cards": pipeline.sort_cards([c for c in cards if c["date_known"]
                                      and not c.get("location_pending")]),
        "date_unknown": pipeline.sort_cards([c for c in cards if not c["date_known"]
                                             and not c.get("location_pending")]),
        "location_unchecked": pipeline.sort_cards([c for c in cards
                                                   if c.get("location_pending")]),
        "hidden": hidden_cards,
        "ruled_out_by_conditions": ruled_out_cards,
        "new_count": sum(1 for c in cards if c["is_new"]),
        "counts": {
            "ads_found": job_pool.ads_found,
            "different_jobs": job_pool.different_jobs,
            "left_out": [{"reason": reasons[k], "count": v} for k, v in left_out.items() if v],
            "unrelated": len(unrelated),
            "unrelated_titles": sorted({groups[i].main.title for i in unrelated})[:200],
            "not_scored": sum(c.get("score") is None and not c.get("location_pending")
                              for c in cards),
            "location_unchecked": sum(bool(c.get("location_pending")) for c in cards),
            "shown": len(cards),
        },
        "sources": [{**report, "unique": unique.get(report["source"], 0)} for report in reports],
    })


def _assess_late_jobs(
    run, client, keys, http, settings, profile, plan, job_pool, collected, groups,
    existing_candidates, hidden_cards, late_jobs, started_at, travel_meter, measured, at_once,
    deferred_references, reference_ready, reported_links, points_before_details, checkpoint,
) -> dict:
    """Fold jobs recovered from background source retries through the same screening, dedupe,
    full-ad, location, scoring and online-check rules as the initial collection."""
    form = run.form
    names = job_pool.source_names
    late_collected = pipeline.Collected(list(late_jobs), collected.reports, collected.sources)
    late_ads_found = late_collected.ads_found
    unmatched = [job for job in late_collected.jobs if job.title_unmatched]
    if unmatched:
        target_step = ("late_retries" if any(s.id == "late_retries" for s in run.steps)
                       else "sources")
        run.update(target_step, "running",
                   f"Checking {len(unmatched)} job titles recovered from retried sites")
        pairs = list(dict.fromkeys((job.title.strip(), job.company) for job in unmatched))
        checked = screen_titles(client, profile, pairs, before_batch=checkpoint,
                                job_types=form.job_types)
        picked = {pairs[index] for index in checked.kept}
        keep = {id(job) for job in unmatched if (job.title.strip(), job.company) in picked}
        late_collected.jobs = [job for job in late_collected.jobs
                               if not job.title_unmatched or id(job) in keep]

    late_groups = pipeline.make_groups(late_collected)
    existing_keys = {(c.source, c.source_job_id) for g in groups for c in g.copies
                     if c.source_job_id}
    late_groups = [
        g for g in late_groups
        if not any(c.source_job_id and (c.source, c.source_job_id) in existing_keys
                   for c in g.copies)
    ]
    job_pool.ads_found += late_ads_found
    if not late_groups:
        return {
            "candidates": existing_candidates, "ruled_out": [], "unrelated": [],
            "location_pending": set(), "unavailable_routes": {}, "original": {},
            "seen_again": {}, "detail_left_out": Counter(), "abroad": [],
            "unchecked": [], "scored_now": {},
        }

    jobstore.link_copies(late_groups)
    remembered, repeats = jobstore.find_jobs(late_groups)
    late_groups = pipeline.prefer_language_versions(late_groups, profile)
    states = jobstore.states([job_id for job_id in remembered if job_id])
    remembered_states = [states.get(job_id) if job_id else None for job_id in remembered]
    looked_ids = ([job_id for job_id in remembered if job_id]
                  + [job_id for same in repeats for job_id in same])
    shown_prev = jobstore.first_assessed(looked_ids)
    last_prev = jobstore.last_assessed(looked_ids)
    shown_at = [
        min(dates) if (dates := [shown_prev[i] for i in ([job_id] if job_id else same)
                                 if i in shown_prev]) else None
        for job_id, same in zip(remembered, repeats, strict=True)
    ]
    last_shown_at = [
        max(dates) if (dates := [last_prev[i] for i in ([job_id] if job_id else same)
                                 if i in last_prev]) else None
        for job_id, same in zip(remembered, repeats, strict=True)
    ]
    outcome = apply_rules(
        late_groups, remembered_states, first_shown=shown_at, last_shown=last_shown_at,
        started_at=started_at, posted_within_hours=form.posted_within_hours,
        job_types=form.job_types, exclude_remote=form.exclude_remote, countries=plan.countries,
    )
    reposts = _reposts_to_assess(late_groups, outcome.reposted, remembered, remembered_states,
                                 shown_at, started_at, last_shown_at=last_shown_at)
    if reposts:
        outcome.left_out["repost"] -= len(reposts)
        if not outcome.left_out["repost"]:
            del outcome.left_out["repost"]
    kept_late = sorted([*outcome.kept, *reposts])
    hidden_late = [i for i, s in enumerate(remembered_states) if s is not None and s.dismissed]
    if hidden_late:
        h_ids, h_new = jobstore.remember([late_groups[i] for i in hidden_late], run.id)
        h_states = jobstore.states(h_ids)
        for idx, job_id, is_new in zip(hidden_late, h_ids, h_new, strict=True):
            hidden_cards.append(pipeline.build_card(
                late_groups[idx], job_id=job_id, is_new=is_new, state=h_states.get(job_id),
                scored=None, plan=plan, source_names=names, possible_duplicate_of=None,
                started_at=started_at, posted_within_hours=form.posted_within_hours,
                reported_links=reported_links,
            ))
    for reason, count in outcome.left_out.items():
        job_pool.left_out[reason] = job_pool.left_out.get(reason, 0) + count
    job_pool.different_jobs += len(late_groups)

    base = len(groups)
    position = {idx: base + n for n, idx in enumerate(kept_late)}
    for idx in kept_late:
        group = dataclasses.replace(
            late_groups[idx],
            possible_duplicate_of=position.get(late_groups[idx].possible_duplicate_of),
        )
        job_pool.jobs.append(search_pool.PoolJob(group, reposted_first_seen=reposts.get(idx)))
        groups.append(group)
    late_indexes = list(range(base, len(groups)))
    if not late_indexes:
        return {
            "candidates": existing_candidates, "ruled_out": [], "unrelated": [],
            "location_pending": set(), "unavailable_routes": {}, "original": {},
            "seen_again": {}, "detail_left_out": Counter(), "abroad": [],
            "unchecked": [], "scored_now": {},
        }

    late_ruled_out = [i for i in late_indexes if fails_a_condition(groups[i], at_once)]
    late_unavailable = {i: reason for i in late_indexes
                        if (reason := applications.exclusion_key(groups[i], reported_links))}
    late_original_map = original_reasons([groups[i] for i in late_indexes],
                                         window_start(started_at, form.posted_within_hours))
    late_original = {late_indexes[pos]: reason for pos, reason in late_original_map.items()}
    late_ruled_out = [i for i in late_ruled_out
                      if i not in late_unavailable and i not in late_original]
    excluded = set(late_ruled_out) | set(late_unavailable) | set(late_original)
    in_running = [i for i in late_indexes if i not in excluded]

    late_unchecked = list(in_running)
    if late_unchecked:
        def keep_preliminary(index, unrelated_flag, towns):
            job_pool.jobs[index].unrelated = unrelated_flag
            if towns is not None:
                groups[index].place_from_text = towns

        own_titles = [*profile.target_roles, *(
            term["text"] for term in run.result.get("search_words", [])
            if term.get("kind") == "job_title")]
        checked = quick_pass(client, profile, groups, late_unchecked, on_result=keep_preliminary,
                             job_types=form.job_types, own_titles=own_titles)
        for index in late_unchecked:
            job_pool.jobs[index].unrelated = index in checked.unrelated
        for index, places in checked.places.items():
            groups[index].place_from_text = places
        placed = [i for i, places in checked.places.items() if places]
        newly_out = [i for i in placed
                     if fails_a_condition(groups[i], at_once)
                     or fails_named_places(groups[i], plan)]
        late_ruled_out = sorted([*late_ruled_out, *newly_out])
        in_running = [i for i in in_running if i not in set(newly_out)]

    late_unrelated = [i for i in in_running if job_pool.jobs[i].unrelated]
    late_candidates = [i for i in in_running if not job_pool.jobs[i].unrelated]
    if measured and late_candidates and not deferred_references:
        travel_meter.measure(measured, groups, late_candidates)
        too_far = {i for i in late_candidates if fails_a_condition(groups[i], measured)}
        late_candidates = [i for i in late_candidates if i not in too_far]
        late_ruled_out += sorted(too_far)
    checkpoint()

    keys_before_late: dict[int, str] = {}
    for i in late_candidates:
        points_before_details[i] = travel.job_point(groups[i])
        keys_before_late[i] = travel.job_key(groups[i])
    if late_candidates:
        pipeline.load_full_ads(groups, late_candidates, collected, http, keys, run)
        run.update("details", "interrupted" if run.stop_requested else "done",
                   "Full ads read where available")
    checkpoint()

    late_detail_rules = apply_rules(
        [groups[i] for i in late_candidates], [None] * len(late_candidates), started_at=started_at,
        posted_within_hours=form.posted_within_hours, job_types=form.job_types,
        exclude_remote=form.exclude_remote, countries=plan.countries,
    )
    late_candidates = [late_candidates[i] for i in late_detail_rules.kept]
    # Full vacancy text and direct employer copies get the first say. A remembered
    # workplace must still meet this search's travel and other location conditions.
    workplace_memory.recall(groups, late_candidates)
    # Join late employer copies with existing jobs (keeping already-scored ones) or with each other.
    joined_now = _join_same_jobs(groups, job_pool, [*existing_candidates, *late_candidates],
                                 plan, points_before_details)
    existing_candidates = [i for i in existing_candidates if i not in joined_now]
    late_candidates = [i for i in late_candidates if i not in joined_now]
    late_seen_again = _shown_before_in_found_town(
        groups, job_pool, late_candidates, started_at, form.posted_within_hours,
        joined=set(joined_now.values()) & set(late_candidates),
    )
    late_candidates = [i for i in late_candidates if i not in late_seen_again]

    _carry_travel_entries(plan, groups, keys_before_late, points_before_details)

    moved = [i for i in late_candidates if _needs_travel_measure(
        groups[i], points_before_details.get(i), measured, check_point=True,
    )]
    if deferred_references and late_candidates:
        from jobcu import reference_places

        reference_places.resolve_for_jobs(client, plan, [groups[i] for i in late_candidates],
                                          retry_unknown=run.kind == "reapply")
        if measured:
            travel_meter.measure(measured, groups, late_candidates)
    elif measured and moved:
        travel_meter.measure(measured, groups, moved)

    detail_loc_fails = {i for i in late_candidates
                        if fails_a_condition(groups[i], plan.conditions)
                        or fails_named_places(groups[i], plan)}
    late_ruled_out = sorted(set(late_ruled_out) | detail_loc_fails)
    late_candidates = [i for i in late_candidates if i not in detail_loc_fails]
    late_location_pending = {i for i in late_candidates
                             if pipeline.unchecked_location_conditions(groups[i], plan)}

    late_scored_now: dict[int, dict] = {}
    if late_candidates:
        run.update("scoring", "running",
                   f"Scoring {len(late_candidates)} jobs recovered from retried sites")

        def keep_late_score(index, result):
            job_pool.jobs[index].scored = result
            late_scored_now[index] = result

        order = pipeline.newest_first(groups, late_candidates)
        late_scored_now.update(scoring.score_groups(client, profile, plan, groups, order,
                                                    on_result=keep_late_score))
        for index, result in late_scored_now.items():
            job_pool.jobs[index].scored = result
        total_scored = sum(job.scored is not None for job in job_pool.jobs)
        run.update("scoring", "done",
                   f"{total_scored} jobs scored ({len(late_scored_now)} recovered)")

    for index in late_candidates:
        if job_pool.jobs[index].scored is not None:
            job_pool.jobs[index].scored = scoring.with_location_confidence(
                job_pool.jobs[index].scored, profile, plan, groups[index],
            )
    eligible = [i for i in late_candidates
                if _ad_exclusion(groups[i], job_pool.jobs[i].scored, form) is None]
    research_candidates = [i for i in eligible if i not in late_location_pending]
    hard_conditions = [c for c in plan.conditions
                       if not c.switched_off and c.kind != "about_job"]
    needs_town = bool(hard_conditions or plan.places)
    later_towns = [i for i in eligible if jobplace.needs_looking_up(groups[i])
                   and (needs_town or not groups[i].best_description_copy.description_is_complete)
                   and not travel.workplace_conflict(groups[i])
                   and (i not in late_location_pending or reference_ready)
                   and scoring.evidence_priority(job_pool.jobs[i].scored) >= jobplace.MIN_SCORE]
    need_reqs = [i for i in research_candidates
                 if jobplace.needs_requirements(groups[i], job_pool.jobs[i].scored)]
    worth_it = sorted(set(later_towns) | set(need_reqs),
                      key=lambda i: -scoring.evidence_priority(job_pool.jobs[i].scored))

    def keep_online(index: int, evidence: dict) -> None:
        job_pool.jobs[index].online_evidence = evidence

    looked_up = jobplace.LookedUp()
    if worth_it:
        looked_up = _look_up_online(run, client, settings, groups, job_pool, profile, worth_it,
                                    jobplace.LookedUp(), keep_online)
        for index in looked_up.asked:
            scored = job_pool.jobs[index].scored
            found = looked_up.requirements.get(index)
            if scored and "evidence" in scored:
                summary = not groups[index].best_description_copy.description_is_complete
                if found is not None and summary:
                    scored = scoring.with_ad_read_online(
                        scored, profile, found.languages, found.years_required,
                        role_and_skills=found.role_and_skills, role_words=found.role_words,
                        requirement_checks=found.requirement_checks, **found.blockers,
                    )
                status = ("not_found" if found is None else "complete"
                          if found.role_and_skills is not None
                          and found.requirement_checks is not None else "incomplete")
                job_pool.jobs[index].scored = {**scored, "read_online": True,
                                               "online_check": status}
    placed_late = [i for i in later_towns if groups[i].place_from_web]
    if placed_late and _references_needed(plan, [groups[i] for i in placed_late]):
        from jobcu import reference_places

        for condition in plan.conditions:
            if condition.kind == "near" and condition.anchor is not None and (
                    condition.anchor.look_up and not condition.switched_off):
                condition.anchor.reference_deferred = True
        reference_places.resolve_for_jobs(client, plan, [groups[i] for i in placed_late])
    fails = [i for i in placed_late
             if fails_a_condition(groups[i], at_once) or fails_named_places(groups[i], plan)]
    if measured and placed_late:
        in_reach = [i for i in placed_late if i not in fails]
        travel_meter.measure(measured, groups, in_reach)
        fails += [i for i in in_reach if fails_a_condition(groups[i], measured)]
    late_abroad = [i for i in late_candidates if i in looked_up.asked and groups[i].found_elsewhere
                   and groups[i].found_elsewhere.get("country") not in plan.countries]
    fails = list(dict.fromkeys([*fails, *late_abroad]))
    late_ruled_out = sorted([*late_ruled_out, *fails])
    late_candidates = [i for i in late_candidates if i not in set(fails)]
    late_location_pending = {i for i in late_candidates
                             if pipeline.unchecked_location_conditions(groups[i], plan)}
    late_seen_again.update(_shown_before_in_found_town(
        groups, job_pool, late_candidates, started_at, form.posted_within_hours))
    late_candidates = [i for i in late_candidates if i not in late_seen_again]
    need_posting = sorted(
        (i for i in late_candidates
         if livepostings.needs_posting(groups[i], job_pool.jobs[i].scored)),
        key=lambda i: (i in late_location_pending, -_score(job_pool.jobs[i])),
    )
    if need_posting and not client.web_research_unavailable_reason():
        livepostings.find_postings(
            client, groups, need_posting,
            research_cache=job_pool.research_notes,
            started_at=started_at,
            on_date=lambda idx, when: _record_first_posted_online(job_pool, idx, when),
        )
    if http is not None:
        _verify_direct_pages(run, groups, job_pool, late_candidates, http, started_at,
                             plan, measured, travel_meter, late_location_pending)
    late_fails = {i for i in late_candidates if groups[i].main.source == "employer_page"
                  and (fails_a_condition(groups[i], plan.conditions)
                       or fails_named_places(groups[i], plan))}
    if late_fails:
        late_ruled_out = sorted(set(late_ruled_out) | late_fails)
        late_candidates = [i for i in late_candidates if i not in late_fails]
        late_location_pending -= late_fails
    late_verified_dropped = _filter_verified_postings(
        groups, job_pool, late_candidates, started_at, form.posted_within_hours)
    if late_verified_dropped:
        late_seen_again.update(late_verified_dropped)
        late_candidates = [i for i in late_candidates if i not in late_verified_dropped]
        late_location_pending = {i for i in late_location_pending
                                 if i not in late_verified_dropped}

    _score_verified_originals(run, client, profile, plan, groups, job_pool, late_candidates)
    return {
        "candidates": [*existing_candidates, *late_candidates],
        "ruled_out": late_ruled_out,
        "unrelated": late_unrelated,
        "location_pending": late_location_pending,
        "unavailable_routes": late_unavailable,
        "original": late_original,
        "seen_again": late_seen_again,
        "detail_left_out": late_detail_rules.left_out,
        "abroad": late_abroad,
        "unchecked": late_unchecked,
        "scored_now": late_scored_now,
    }


def _references_needed(plan, groups) -> bool:
    """Whether a reference city near one of these workplaces has no checked facts yet."""
    return any(not condition.switched_off and condition.kind == "near"
               and condition.anchor is not None and condition.anchor.look_up
               and travel.unchecked_reference_in_reach(condition, group)
               for condition in plan.conditions for group in groups)


def _look_up_online(run, client, settings, groups, job_pool, profile, worth_it, early_lookup,
                    keep_online):
    """Finds the ads of the jobs worth it online, best first, within the search's web look-ups;
    past its own limit the person is asked. Returns what was looked up, earlier look-ups
    included."""
    # Counted over both rounds, when the person says yes to more web look-ups in between.
    looked_before = 0

    def looking(done: int, total: int) -> None:
        run.update("places", "running", f"{looked_before + done} of {len(worth_it)} jobs")

    if worth_it:
        looking(0, len(worth_it))
    looking_since = time.monotonic()
    unavailable = client.web_research_unavailable_reason()
    looked_up = early_lookup.add(
        jobplace.find_online(client, groups, worth_it, profile, looking, on_evidence=keep_online,
                             research_cache=job_pool.research_notes)
        if worth_it and not unavailable else jobplace.LookedUp())
    # Look-ups sent together can find the allowance held by others still running; those jobs get
    # another turn while look-ups are left (a test search on 2026-10-01 skipped 100 of 115 jobs
    # without asking).
    while looked_up.not_asked and client.web_searches_left() > 0:
        waiting = len(looked_up.not_asked)
        looked_before = len(worth_it) - waiting
        looked_up = looked_up.add(
            jobplace.find_online(client, groups, looked_up.not_asked, profile, looking,
                                 on_evidence=keep_online, research_cache=job_pool.research_notes))
        if len(looked_up.not_asked) >= waiting:
            break
    if looked_up.not_asked and client.free_share_reached():
        # The free searches are the budget: past this search's share Jobcu neither pays nor asks,
        # so searches run without anyone watching (2026-11-07). The best jobs were looked up
        # first; later searches get their own share, and "free web searches" in Settings can be
        # raised or cleared.
        left = len(looked_up.not_asked)
        run.note(f"This search used its share of this month's free web searches "
                 f"({_free_searches_left(settings)}); {left} lower-ranked "
                 f"{'job was' if left == 1 else 'jobs were'} not looked up online, so nothing "
                 "was paid for web searches.")
    elif looked_up.not_asked:
        # One question for every job left, counted in jobs (search 9 asked four times, each
        # "yes" adding web look-ups for only about 25 of the jobs its button promised).
        left = len(looked_up.not_asked)
        jobs, their = ("job", "its") if left == 1 else ("jobs", "their")
        free_share = False
        used = f"Jobcu has used this search's {settings.limits.web_search_cap} web look-ups. "
        wants_more = run.ask({
            "kind": "web_search_cap",
            "message": (
                used + f"{left} more {jobs} could be read online, for {their} town or full ad ("
                + _look_up_estimate(client, settings, time.monotonic() - looking_since,
                                    len(looked_up.asked), left)
                + "). Look them up too?"),
            "yes": f"Look up {left} more",
            "always": "Always look them up",
            "no": "Show results now",
        })
        if run.answered_always:
            _no_limit("free_web_searches" if free_share else "web_search_cap", run,
                      "Jobcu looks up every job worth reading online in every search from now on")
        while wants_more and looked_up.not_asked:
            waiting = len(looked_up.not_asked)
            looked_before = len(worth_it) - waiting
            client.allow_more_web_searches(jobplace.SEARCHES_PER_JOB * waiting)
            looked_up = looked_up.add(
                jobplace.find_online(client, groups, looked_up.not_asked, profile, looking,
                                     on_evidence=keep_online,
                                     research_cache=job_pool.research_notes))
            if len(looked_up.not_asked) >= waiting:
                break  # no progress: stop rather than loop
    return looked_up


def _join_same_jobs(groups, job_pool, indexes, plan, points) -> dict[int, int]:
    """Joins jobs that the full ads show to be one, and returns the ones that joined another,
    each with the job it joined.

    Duplicates are first looked for in what the job sites' lists gave. An agency's ad counts as
    another site's copy only when the texts match, and some sites list an ad without its text:
    one search showed four such ads twice, scored separately (77 and 74, 70 and 66), and seven
    more under two spellings of the employer's name. The job already scored stays, else the
    earlier one; it takes the other's copies, so its links and dates are all there, and it is
    scored once. `points` gets where each such job was before, so a place that a new copy
    changes is measured again; a journey already measured for the same place is kept."""
    order = sorted(indexes, key=lambda i: (job_pool.jobs[i].scored is None, i))
    same = dedupe.same_jobs(groups, order)
    for kept in dict.fromkeys(same.values()):
        points.setdefault(kept, travel.job_point(groups[kept]))
    keys = {kept: travel.job_key(groups[kept]) for kept in same.values()}
    for duplicate, kept in same.items():
        seen = {(c.source, c.source_job_id) for c in groups[kept].copies if c.source_job_id}
        groups[kept].copies.extend(
            copy for copy in groups[duplicate].copies
            if not copy.source_job_id or (copy.source, copy.source_job_id) not in seen)
        job_pool.jobs[duplicate].same_as = kept
        if not groups[kept].link_from_web and groups[duplicate].link_from_web:
            groups[kept].link_from_web = groups[duplicate].link_from_web
        if not groups[kept].place_from_web and groups[duplicate].place_from_web:
            groups[kept].place_from_web = groups[duplicate].place_from_web
        if not groups[kept].other_workplace:
            groups[kept].other_workplace = groups[duplicate].other_workplace
        if job_pool.jobs[kept].reposted_first_seen is None:
            job_pool.jobs[kept].reposted_first_seen = job_pool.jobs[duplicate].reposted_first_seen
    for kept, key in keys.items():
        # Journeys are kept under the main copy's name, which a better copy can change. Replace a
        # stale entry whose stored point no longer matches the merged group's workplace point.
        now = travel.job_key(groups[kept])
        point = travel.job_point(groups[kept])
        if now != key and point is not None and point == points[kept]:
            for condition in plan.conditions:
                if key in condition.travel:
                    existing = condition.travel.get(now)
                    if existing is None or existing.get("point") not in {None, point.key}:
                        condition.travel[now] = condition.travel[key]
    if same:
        for job in job_pool.jobs:
            if job.group.possible_duplicate_of in same:
                job.group.possible_duplicate_of = same[job.group.possible_duplicate_of]
        job_pool.different_jobs -= len(same)
        log.info("Full ads showed %d jobs to be copies of others in this search", len(same))
    return same


def _carry_travel_entries(plan, groups, before_keys: dict[int, str],
                          before_points: dict[int, travel.Point | None]) -> None:
    """Carry an existing travel entry onto the new `job_key` when reading full ads or joining an
    employer copy switched `group.main` without changing the workplace point."""
    for index, old_key in before_keys.items():
        if index >= len(groups):
            continue
        group = groups[index]
        now_key = travel.job_key(group)
        point = travel.job_point(group)
        if now_key == old_key or point is None or point != before_points.get(index):
            continue
        for condition in plan.conditions:
            if old_key not in condition.travel:
                continue
            existing = condition.travel.get(now_key)
            if existing is None or existing.get("point") not in {None, point.key}:
                condition.travel[now_key] = condition.travel[old_key]


def _entry_missing_or_stale(condition, group) -> bool:
    if condition.reference_status != "applied" or travel._outside_countries(condition, group):
        return False
    point = travel.job_point(group)
    if point is None:
        return False
    entry = condition.travel.get(travel.job_key(group))
    return entry is None or entry.get("point") not in {None, point.key}


def _needs_travel_measure(group, before_point, measured, *, check_point: bool) -> bool:
    """True when a job's workplace changed, split into multiple sites, or lost its travel entry."""
    if not measured:
        return False
    sites = travel.job_sites(group)
    if sites[0] is not group:
        return any(_entry_missing_or_stale(condition, site)
                   for site in sites for condition in measured)
    point = travel.job_point(group)
    if point is None:
        return False
    if check_point and point != before_point:
        return True
    return any(_entry_missing_or_stale(condition, group) for condition in measured)


def _ad_exclusion(group, scored, form: SearchForm) -> str | None:
    """Use the same proven ad facts before online work and when building final cards."""
    if scored and form.exclude_remote and scored.get("fully_remote"):
        return "remote_text"
    if leaves_for_job_type(group, scored, form.job_types):
        return "job_type_text"
    return None


def reapply_conditions(run: SearchRun, job_pool: search_pool.Pool,
                       edits: list[ConditionEdit], *, recheck_requirements: bool = False) -> None:
    """The person corrected the conditions after a search: check what they reworded, then
    decide again about the jobs that search found."""
    settings = load_settings()
    client = AIClient(
        settings, KeyStore(), usage_log=UsageLog(free_searches=free_allowances(settings)),
        search_id=run.id, notify=run.note,
        checkpoint=lambda: _checkpoint(run),
        on_wait=lambda seconds: _ai_wait_note(run, seconds),
        on_progress=lambda message: _ai_progress_note(run, message),
        reference_research_cache=run.reference_research_cache,
        capture=run.capture,
        free_web_search_share=free_web_search_share(
            settings, hours=run.form.posted_within_hours),
    )
    if note := free_searches_note(settings):
        run.note(note)
    http = _polite_client(run, settings)
    try:
        run.update("conditions", "running")
        plan = LocationPlan.model_validate(run.result["location"])
        earlier_warnings = condition_warnings(plan)
        rechecked = sum(1 for edit in edits if needs_checking(edit, plan.conditions))
        if run.kind != "resume":
            plan = apply_edits(client, plan, edits, defer_reference_checks=True)
        run.set_result("location", plan.model_dump())
        detail = f"{rechecked} condition{'s' if rechecked != 1 else ''} read again" if rechecked \
            else "Nothing to look up"
        warnings = condition_warnings(plan)
        if warnings:
            detail += " · some details are unchecked"
        run.update("conditions", "done", detail)
        run.replace_notes(earlier_warnings, warnings)
        _checkpoint(run)
        if recheck_requirements:
            _prepare_saved_evidence_retry(job_pool)
        collected = pipeline.collected_again(job_pool.reports)
        _decide(run, client, KeyStore(), http, settings, plan, job_pool, collected,
                run.result.get("jobs", {}).get("hidden", job_pool.hidden_cards),
                lambda: _checkpoint(run),
                retry_requirements=recheck_requirements)
    except Exception:
        # _decide saves successful passes; preserve only an interrupted pass here.
        _preserve_interrupted_pool(run, job_pool)
        raise
    finally:
        http.close()
        _save_usage(run, settings)


def _prepare_saved_evidence_retry(job_pool) -> None:
    """Explicit recovery reopens missing evidence, preserving all existing judgements."""
    for job in job_pool.jobs:
        if job.unrelated:
            continue
        if job.scored:
            job.scored.pop("full_ad_check_pending", None)
        if jobplace.needs_evidence_retry(job.group, job.scored):
            job.online_evidence = None
            job.scored = {**job.scored, "read_online": False}
        if jobplace.needs_place_retry(job.group):
            job.online_evidence = None
            job.group.place_from_web = None


def _repair_rejected_quotes(run, client, profile, jobs) -> None:
    """Repair only a rejected comparison from this pass. Ordinary unknowns need new facts."""
    from jobcu import recheck

    pending = [job for job in jobs if recheck.needs_repair(job)]
    if not pending:
        return
    run.ensure_step("quotes", "Verifying quoted requirements")
    repaired = 0
    try:
        for i, job in enumerate(pending):
            run.update("quotes", "running", f"{i + 1} of {len(pending)} jobs")
            _checkpoint(run)
            if not recheck.compare(client, job, profile, automatic=True):
                run.update("quotes", "interrupted", "Some comparisons remain unconfirmed")
                return  # do not multiply a service outage
            if not any(c.get("grounding_issues") for c in
                       job.scored["evidence"]["requirement_checks"]):
                repaired += 1
        run.update("quotes", "done", f"Resolved the disputed evidence for "
                   f"{repaired} of {len(pending)} jobs")
    except (SearchStopped, RequestStopped):
        run.update("quotes", "interrupted")
        raise


def _retry_requirements(run, client, job_pool, settings, *, indexes=None) -> None:
    from jobcu import recheck

    run.update("requirements", "running", "Checking retained evidence")
    profile = with_documents(Profile.model_validate(job_pool.profile))
    for job in job_pool.jobs:
        _checkpoint(run)
        recheck.refresh_validation(job, profile)
    admitted = (job_pool.jobs if indexes is None else [job_pool.jobs[i] for i in indexes])
    pending = sorted((j for j in admitted if recheck.needs_comparison(j)),
                     key=lambda j: -((j.scored or {}).get("score") or 0))
    cap = settings.limits.scoring_cap or len(pending)
    done = 0
    stopped = threading.Event()
    for start in range(0, len(pending), cap or 1):
        if start and not run.ask({
            "kind": "scoring_cap", "message": (
                f"Jobcu rechecked {start} jobs, your per-search scoring limit. "
                f"{len(pending) - start} more have uncertain requirements. Recheck them too? "
                "This uses more AI."), "yes": "Recheck the remaining jobs", "no": "Keep results",
        }):
            break

        def check(job):
            if stopped.is_set():
                return None
            result = recheck.compare(client, job, profile)
            if not result:
                stopped.set()  # preserve completed work without multiplying a service outage
            return result

        def progress(job, result):
            nonlocal done
            if result is None:
                return
            done += 1
            run.update("requirements", "running", f"{done} of {len(pending)} jobs")

        list(in_parallel(client, check, pending[start:start + cap], progress,
                         can_wait=True))
        if stopped.is_set():
            break
    run.update("requirements", "done", f"{done} of {len(pending)} jobs attempted")


def _ai_progress_note(run: SearchRun, message: str) -> None:
    if run.stop_requested:
        return
    with run._lock:
        active = next((step.id for step in run.steps if step.status == "running"), None)
    if active:
        run.update(active, "running", message)


def _ai_wait_note(run: SearchRun, seconds: float) -> None:
    if run.stop_requested:
        return
    with run._lock:
        active = next((step.id for step in run.steps if step.status == "running"), None)
    if active:
        detail = (f"AI provider: waiting about {seconds:.0f} seconds before retrying. "
                  "Stop cancels waiting.") if seconds else "Retrying an AI request"
        run.update(active, "running", detail)


SOURCE_WAIT_NOTE = "Requests to {host} needed retry waits. "
HUMAN_CHECK_WAIT_NOTE = "Waiting before trying {host} again after a human check"
INTERNET_OUTAGE_NOTE = (
    "Your internet connection was interrupted. Jobcu is waiting for it to come back "
    "before continuing; Stop cancels waiting."
)


def _wait_duration(seconds: float) -> str:
    """Plain-English wait length: minutes from two minutes up, otherwise seconds."""
    if seconds >= 120:
        return f"{round(seconds / 60)} minutes"
    whole = round(seconds)
    return "1 second" if whole == 1 else f"{whole} seconds"


def _forget_source_waits(run: SearchRun) -> None:
    """A site's wait is news while it lasts. Once the sources are read their own notes say what
    the waits cost: search 25 ended with twelve lines about Workday servers that all but one
    answered a few minutes later, which the Workday note already said."""
    start, marker = SOURCE_WAIT_NOTE.split("{host}")
    hc_start, hc_marker = HUMAN_CHECK_WAIT_NOTE.split("{host}")
    with run._lock:
        run.notes[:] = [note for note in run.notes
                        if note != INTERNET_OUTAGE_NOTE
                        and not (note.startswith(start) and marker in note)
                        and not (note.startswith(hc_start) and hc_marker in note)]


def _human_check_wait_note(run: SearchRun, host: str, seconds: float) -> None:
    if capture := getattr(run, "capture", None):
        capture.event("source_wait_requested", host=host, seconds=seconds)
    prefix = HUMAN_CHECK_WAIT_NOTE.format(host=host)
    message = (f"{prefix} (about {_wait_duration(seconds)}). "
               "Other sites continue; Stop cancels waiting.")
    with run._lock:
        run.notes[:] = [note for note in run.notes if not note.startswith(prefix)]
        run.notes.append(message)


def _source_wait_note(run: SearchRun, host: str, seconds: float) -> None:
    if capture := getattr(run, "capture", None):
        capture.event("source_wait_requested", host=host, seconds=seconds)
    if host == INTERNET_OUTAGE:
        with run._lock:
            run.notes[:] = [note for note in run.notes if note != INTERNET_OUTAGE_NOTE]
            if seconds > 0:
                run.notes.append(INTERNET_OUTAGE_NOTE)
        return
    if host == "routes.googleapis.com":
        run.note("Google Maps delayed requests. Jobcu retries within your route limit; "
                 "the current step shows waits, and Stop cancels waiting.")
        with run._lock:
            active = next((step.id for step in run.steps if step.status == "running"), None)
        if active:
            run.update(active, "running",
                       f"Google Maps: waiting about {_wait_duration(seconds)} "
                       "before retrying. Click Stop to cancel waiting.")
        return
    prefix = SOURCE_WAIT_NOTE.format(host=host)
    message = (prefix + f"Its most recent requested wait was about {_wait_duration(seconds)} "
               "because the site was temporarily unavailable or limiting requests. "
               "Other sites can continue; Stop cancels waiting. "
               "The final source report shows any missing coverage.")
    with run._lock:
        run.notes[:] = [note for note in run.notes if not note.startswith(prefix)]
        run.notes.append(message)


def free_web_search_share(settings, now: datetime | None = None,
                          hours: float = 24) -> int | None:
    """This search's equal part of the research provider's free web searches left this billing
    month (budget.share: the planned searches still to come; a 72-hour search gets three).

    It holds whatever the paid limits say, and past it the search looks nothing more up: it
    neither pays nor asks. With paid limits that only tell, a search once used about three times
    its share in paid searches unasked. FREE_SEARCH_MARGIN of the allowance is kept back for what
    the share can't see: the monthly employer step's own look-ups, and searches the provider
    counts that Jobcu doesn't (tools run outside Jobcu, requests that failed)."""
    allowance = settings.limits.free_web_searches
    provider = settings.ai.research_provider or settings.ai.provider
    if allowance is None or provider is None or provider in PLAN_PROVIDERS:
        return None  # a subscription plan's searches are part of the plan
    now = now or datetime.now(UTC)
    usable = math.floor(allowance * (1 - FREE_SEARCH_MARGIN))
    left = max(0, usable - UsageLog().web_searches_this_month(provider, now))
    start = billing_month_start(now)
    end = billing_month_start(now + timedelta(days=billing_days_left(now)))
    return min(left, math.ceil(share(left, start, end, now, hours)))


def free_searches_note(settings, now: datetime | None = None) -> str | None:
    """When paid limits only tell: a note once this month's free web searches are used up."""
    allowance = settings.limits.free_web_searches
    provider = settings.ai.research_provider or settings.ai.provider
    if (allowance is None or provider is None or provider in PLAN_PROVIDERS
            or settings.limits.paid_limits != "tell"):
        return None
    used = UsageLog().web_searches_this_month(provider, now or datetime.now(UTC))
    if used < allowance:
        return None
    return (f"This month's {allowance:,} free web searches are used up ({used:,} so far): "
            "further look-ups are paid at your provider's search price. Jobcu goes on, as you "
            "chose (paid limits only tell).")


def _free_searches_left(settings) -> str:
    provider = settings.ai.research_provider or settings.ai.provider
    allowance = settings.limits.free_web_searches or 0
    left = max(0, allowance - UsageLog().web_searches_this_month(provider))
    return f"{left:,} of {allowance:,} left this month"


def _no_limit(name: str, run: SearchRun, message: str) -> None:
    """The person answered "always": the limit in Settings goes, so no later search asks,
    however big (search 11: raising it to this search's size alone would ask again in a bigger
    one). The monthly limits still hold, and a number can be set again in Settings."""
    settings = load_settings()
    setattr(settings.limits, name, None)
    save_settings(settings)
    run.note(message + ", with no limit (Settings, Limits).")


def _score(job) -> int:
    return (job.scored or {}).get("score", -1)


def _note_word_yield(run, groups, job_pool, shown: list[int]) -> None:
    """What each search word brought in this search (wordyield.py): a measurement only, so a
    problem here never costs the search its cards."""
    try:
        terms = [SearchTerm.model_validate(term) for term in run.result.get("search_words", [])]
        scores = {index: (job.scored or {}).get("score")
                  for index, job in enumerate(job_pool.jobs) if job.scored is not None}
        meant = run.result.get("search_words_for") or {}
        wordyield.save(run.id, wordyield.summarise(groups, scores, shown, terms),
                       identity=meant.get("identity"), countries=meant.get("countries"))
    except Exception:
        log.exception("What the search words brought couldn't be saved")


def _checkpoint(run: SearchRun) -> None:
    if run.stop_requested:
        raise SearchStopped


def _keep_for_the_score_check(groups, shown, scored, unrelated, plan) -> None:
    """Keep a sample of scored ads and left-out titles for the score check.

    It costs nothing: everything is already in hand.
    """
    ads = []
    for index in shown:
        if index not in scored:
            continue
        best = groups[index].best_description_copy
        ads.append({
            "source": best.source, "source_job_id": best.source_job_id, "title": best.title,
            "company": best.company, "location": best.location_text, "url": best.url,
            "score": (scored.get(index) or {}).get("score"), "text": best.description,
            "description_is_complete": best.description_is_complete,
            "location_plan": plan.model_dump(),
        })
    titles = [
        {"source": groups[i].main.source, "source_job_id": groups[i].main.source_job_id,
         "title": groups[i].main.title, "company": groups[i].main.company,
         "location": groups[i].main.location_text, "url": groups[i].main.url}
        for i in sorted(unrelated)
    ]
    try:
        quality.collect_from_search(ads, titles)
    except Exception:  # the score check is a helper, never a reason for a search to fail
        log.exception("Keeping ads for the score check failed")


manager = SearchManager()


def _save_usage(run, settings) -> None:
    """What each step of the search used, for "Search details": tokens as reported, the web
    searches the provider bills (the usage record keeps every search seen), and what the step
    cost by the prices in Settings, so the person sees where the money goes (owner, 2026-11-26:
    spend it efficiently, never at the cost of the jobs found or their scores)."""
    log = UsageLog(free_searches=free_allowances(settings))
    billed = log.billed_searches_by_step(run.id)
    currencies = {price.currency.strip().upper() for price in settings.prices}
    currency = currencies.pop() if len(currencies) == 1 else None
    usage = {}
    for step, used in log.for_search(run.id).items():
        usage[step] = {**asdict(used), "billed_web_searches": billed.get(step, 0)}
        cost, complete = estimate_cost(log.for_search_by_model(run.id, step=step),
                                       settings.prices)
        if currency and cost:
            usage[step].update(cost=round(cost, 4), cost_complete=complete, currency=currency)
    run.set_result("usage", usage)


def _look_up_estimate(client: AIClient, settings, seconds: float, asked: int, left: int) -> str:
    """Roughly how long looking up `left` more jobs takes, and what it costs when the model's
    prices are entered in Settings, from the jobs looked up so far in this search."""
    minutes = max(1, round(seconds / max(asked, 1) * left / 60))
    text = f"about {minutes} minute{'' if minutes == 1 else 's'}"
    if asked and client.usage_log is not None and client.search_id is not None:
        used = client.usage_log.for_search_by_model(client.search_id, step="job_places")
        cost, complete = estimate_cost(used, settings.prices)
        currencies = {price.currency for price in settings.prices}
        if cost and complete and len(currencies) == 1:
            text += f", about {cost / asked * left:.2f} {currencies.pop()}"
    return text


# The log tells a search's story by itself, for whoever helps with it (Settings → Get help →
# Save a copy for help carries the log): what ran the search, how it ended, and on a Claude plan
# how much of the plan it used.
def setup_summary(settings: Settings) -> str:
    """A search's AI setup, sources and saved keys by name: never a key itself."""
    ai = settings.ai
    research = ai.research_provider or "same"
    if ai.research_model:
        research += f"/{ai.research_model}"
    return (f"provider={ai.provider or '-'} model={ai.model or '-'} "
            f"careful_model={ai.reasoning_model or 'same'} everyday={ai.scoring_effort or '-'} "
            f"careful={ai.reasoning_effort or '-'} research={research} "
            f"flex={'on' if ai.flex_processing else 'off'} "
            f"sources_off={','.join(sorted(settings.sources_disabled)) or 'none'} "
            f"opted_in={','.join(sorted(settings.source_opt_ins)) or 'none'} "
            f"keys={','.join(KeyStore().names()) or 'none'}")


def log_search_start(search_id: int) -> Settings | None:
    try:
        settings = load_settings()
        log.info("Search %s started: %s", search_id, setup_summary(settings))
    except Exception:  # writing the log never stops a search
        log.exception("Search %s started; its setup couldn't be written here", search_id)
        return None
    log_plan_meters(search_id, "start", settings)
    return settings


def log_plan_meters(search_id: int, moment: str, settings: Settings | None) -> None:
    """On a CLI-backed plan (Claude or Gemini): the plan's meters as the search starts and ends.
    Reading them makes no AI request."""
    provider = settings.ai.provider if settings is not None else None
    if provider not in {"claude", "gemini_plan"}:
        return
    label = "Claude plan" if provider == "claude" else "Gemini plan"
    try:
        if provider == "claude":
            from jobcu.ai.claude_code import ClaudeCode

            meters = ClaudeCode().status(refresh=True).get("usage") or []
        else:
            from jobcu.ai.antigravity_cli import AntigravityCLI

            meters = AntigravityCLI().status(refresh=True).get("usage") or []
        shown = ", ".join(f"{row['label']} {row['percent']}%" for row in meters)
    except Exception as exc:  # a meter reading never stops a search
        shown = f"not read ({type(exc).__name__})"
    log.info("Search %s: %s at the %s: %s", search_id, label, moment, shown or "no meters shown")
