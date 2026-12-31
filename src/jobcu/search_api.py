"""Internal API for starting a search, following its progress, and job states."""

import html
import json

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field

from jobcu import (
    applications,
    applylink,
    jobplace,
    jobstore,
    overlap,
    pipeline,
    recheck,
    search,
    vacancy_evidence,
)
from jobcu import pool as search_pool
from jobcu.ai.base import AIError
from jobcu.location import ConditionEdit, EditProblem, LocationPlan
from jobcu.profile import Profile, with_documents
from jobcu.settings import SearchForm, load_settings, save_settings

router = APIRouter(prefix="/api")


@router.get("/search/form")
def get_form() -> dict:
    return load_settings().search_form.model_dump()


@router.post("/search")
def start_search(form: SearchForm) -> dict:
    if not form.job_types:
        raise HTTPException(status_code=400, detail="Please tick at least one job type.")
    settings = load_settings()
    settings.search_form = form
    try:
        run = search.manager.start(form)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail="A search is already running.") from exc
    except AIError as exc:
        raise HTTPException(status_code=400, detail=exc.message) from exc
    save_settings(settings)
    return run.snapshot()


@router.get("/search/current")
def current_search() -> dict:
    """The running or last search. After a restart, the last saved results."""
    run = search.manager.current
    if run is not None:
        snapshot = run.snapshot()
    else:
        saved = jobstore.latest_results()
        if saved is None:
            return {"search": None}
        snapshot = json.loads(saved[1])
    return {"search": _view(snapshot, latest=True)}


@router.get("/searches")
def kept_searches() -> dict:
    """The searches whose results Jobcu keeps, newest first, to pick one to look at again."""
    return {"searches": jobstore.kept_searches()}


@router.get("/search/{search_id}")
def kept_search(search_id: int) -> dict:
    """One kept search's results. The latest is the current search, with everything that can
    still be done with it; an earlier one is shown as it finished, with today's marks."""
    current = current_search()["search"]
    if current is not None and current["id"] == search_id:
        return {"search": current}
    saved = jobstore.results_of(search_id)
    if saved is None:
        raise HTTPException(status_code=404, detail="Jobcu no longer keeps that search's results.")
    return {"search": _view(json.loads(saved), latest=False)}


def _view(snapshot: dict, *, latest: bool) -> dict:
    applications.filter_snapshot(snapshot)
    pipeline.history_view(snapshot)
    vacancy_evidence.filter_snapshot(snapshot)
    pipeline.location_gate_view(snapshot)
    overlap.add_earlier_results(snapshot)
    _refresh_states(snapshot)
    # The conditions can be corrected afterwards, and a stopped search continued, only for the
    # latest search while Jobcu keeps its jobs (search.SearchManager.reapply).
    snapshot["can_edit_conditions"] = (
        latest and snapshot["status"] != "running" and "location" in snapshot["result"]
        and "jobs" in snapshot["result"]
        and search_pool.exists(snapshot["id"])
    )
    snapshot["can_resume"] = (
        latest and snapshot["status"] in {"stopped", "failed"} and "jobs" not in snapshot["result"]
        and "location" in snapshot["result"] and search_pool.exists(snapshot["id"])
    )
    return snapshot


@router.post("/search/{search_id}/resume")
def resume_search(search_id: int) -> dict:
    """Continue a saved pre-result attempt without starting source collection again."""
    try:
        return search.manager.reapply(search_id, [], resume_only=True).snapshot()
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail="A search is already running.") from exc
    except LookupError as exc:
        raise HTTPException(status_code=404,
                            detail="This interrupted search cannot be continued.") from exc


class ConditionEdits(BaseModel):
    conditions: list[ConditionEdit] = Field(max_length=20)


@router.post("/search/{search_id}/conditions")
def change_conditions(search_id: int, body: ConditionEdits) -> dict:
    """Applies corrected location conditions to the jobs the latest search found."""
    try:
        run = search.manager.reapply(search_id, body.conditions)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail="A search is already running.") from exc
    except LookupError as exc:
        raise HTTPException(
            status_code=404,
            detail="Jobcu no longer has the jobs of that search. Please search again.",
        ) from exc
    except EditProblem as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return run.snapshot()


@router.post("/search/{search_id}/retry-checks")
def retry_checks(search_id: int) -> dict:
    """Recover incomplete checks on the saved jobs; no collection or settings reset."""
    try:
        run = search.manager.reapply(search_id, [], recheck_requirements=True,
                                     retry_missing_conditions=True)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail="A search is already running.") from exc
    except LookupError as exc:
        raise HTTPException(
            status_code=404, detail="The saved jobs are no longer available.") from exc
    except EditProblem as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return run.snapshot()


@router.get("/search/{search_id}/retry-checks")
def retry_check_summary(search_id: int) -> dict:
    snapshot = current_search()["search"]
    if (snapshot is None or snapshot["id"] != search_id or snapshot["status"] == "running"
            or "location" not in snapshot["result"]):
        raise HTTPException(status_code=409, detail="These results are no longer ready to recheck.")
    jobs = search_pool.load(search_id)
    if jobs is None:
        raise HTTPException(status_code=404, detail="The saved jobs are no longer available.")
    profile = with_documents(Profile.model_validate(jobs.profile))
    for job in jobs.jobs:
        recheck.refresh_validation(job, profile)
    plan = LocationPlan.model_validate(snapshot["result"]["location"])
    return {"saved_candidates": len(jobs.jobs),
            "full_ads": sum(recheck.needs_comparison(j) for j in jobs.jobs),
            "online_ads": sum(jobplace.needs_evidence_retry(j.group, j.scored)
                              or jobplace.needs_place_retry(j.group)
                              for j in jobs.jobs if not j.unrelated),
            "unchecked_cities": sum(v.meets is None for c in plan.conditions
                                    if not c.switched_off and c.anchor
                                    for v in c.anchor.reference_checks or [])}


class Answer(BaseModel):
    yes: bool
    always: bool = False  # yes, and don't ask again in later searches


@router.post("/search/{search_id}/answer")
def answer_question(search_id: int, body: Answer) -> dict:
    run = search.manager.current
    if run is None or run.id != search_id:
        raise HTTPException(status_code=404, detail="That search isn't running any more.")
    return {"accepted": run.answer(body.yes, body.always)}


@router.post("/search/{search_id}/stop")
def stop_search(search_id: int) -> dict:
    return {"stopping": search.manager.stop(search_id)}


class StateChange(BaseModel):
    saved: bool | None = None
    applied: bool | None = None
    dismissed: bool | None = None


@router.post("/jobs/{job_id}/state")
def change_state(job_id: int, change: StateChange) -> dict:
    changes = {k: v for k, v in change.model_dump().items() if v is not None}
    if not changes:
        raise HTTPException(status_code=400, detail="Nothing to change.")
    try:
        state = jobstore.set_state(job_id, **changes)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Unknown job.") from exc
    return {"job_id": job_id, "state": state.__dict__}


@router.get("/jobs/marked/{kind}")
def marked_jobs(kind: str) -> dict:
    if kind not in ("saved", "applied"):
        raise HTTPException(status_code=404, detail="Unknown list.")
    reported = applications.reported_urls()
    cards = jobstore.marked_cards(kind)
    closed = set(vacancy_evidence.reasons([c["job_id"] for c in cards], None))
    return {"cards": [vacancy_evidence.annotate(applications.clean_card(c, reported), closed)
                      for c in cards]}


class ApplicationLinkReport(BaseModel):
    url: str = Field(min_length=1, max_length=8192)


@router.get("/jobs/{job_id}/open")
def open_job_link(job_id: int, url: str) -> RedirectResponse:
    """A click on a job's link: on to the page that takes applications when Jobcu can tell."""
    try:
        applications.link_to_open(job_id, url)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Unknown saved job.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        target = applylink.destination(url)
    except applylink.Unusable as exc:
        why = str(exc)
        # Only CV-Library is certain to be unusable, so only that link leaves the list (the owner's
        # rule); a gone or elsewhere-only page keeps the job, and a web search may find it open.
        removed = why == applylink.CV_LIBRARY_ONLY
        if removed:
            applications.report_link(job_id, url)
        return HTMLResponse(
            _unusable_page(why, removed, applications.job_search(job_id),
                           None if removed else applications.company_site(job_id)),
            headers={"Cache-Control": "no-store"})
    return RedirectResponse(target, status_code=302, headers={"Cache-Control": "no-store"})


def _unusable_page(why: str, removed: bool, search: str, site: str | None = None) -> str:
    company = (f'<a href="{html.escape(site)}" rel="noreferrer">Open the company\'s website</a>'
               " or " if site else "")
    after = ("<p>Jobcu has taken the job off your list. To bring it back, open "
             "<b>Excluded jobs and links</b> above your results.</p>" if removed else
             "<p>The job stays on your list: it may still be open on another site. "
             f'{company}<a href="{html.escape(search)}" rel="noreferrer">'
             f'{"search" if site else "Search"} the web for this job</a>.</p>')
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<title>Jobcu: link not usable</title>'
        '<link rel="stylesheet" href="/static/style.css"></head>'
        '<body><main class="unusable-link"><h1>This application link doesn\'t work for you</h1>'
        f"<p>{html.escape(why)}</p>{after}</main></body></html>")


@router.post("/jobs/{job_id}/application-link")
def report_application_link(job_id: int, body: ApplicationLinkReport) -> dict:
    try:
        applications.report_link(job_id, body.url)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Unknown saved job.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"excluded": True}


@router.get("/applications/excluded")
def excluded_application_links() -> dict:
    return {"links": applications.reports(), "evidence": vacancy_evidence.records()}


@router.delete("/jobs/evidence/{evidence_id}")
def undo_verified_evidence(evidence_id: int) -> dict:
    try:
        vacancy_evidence.undo(evidence_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Unknown evidence record.") from exc
    return {"removed": True}


@router.delete("/applications/excluded/{report_id}")
def undo_application_link_report(report_id: int) -> dict:
    try:
        applications.undo_report(report_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="That link is no longer excluded.") from exc
    return {"excluded": False}


def _refresh_states(snapshot: dict) -> None:
    jobs = (snapshot.get("result") or {}).get("jobs")
    if not jobs:
        return
    cards = (jobs["cards"] + jobs["date_unknown"] + jobs["hidden"]
             + jobs.get("location_unchecked", []))
    states = jobstore.states([card["job_id"] for card in cards])
    for card in cards:
        state = states.get(card["job_id"])
        if state is not None:
            card["state"] = state.__dict__
