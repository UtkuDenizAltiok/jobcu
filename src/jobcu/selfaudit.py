"""After-search self-audit: catches silent anomalies without any AI or network calls.

A search can finish cleanly while something went quietly wrong — a job source returning 0 ads
without reporting an error when it normally returns dozens, a condition misreading trapping most
cards under "Location not verified yet", or a broken scoring or profile reading giving every job
the exact same score in one dimension. Comparing a finished search's summary against the person's
recent finished searches of the same countries flags these anomalies in plain English notes.
"""

import json
import logging
from statistics import median

from jobcu import db, jobplace

log = logging.getLogger(__name__)

HISTORY_LIMIT = 5
MIN_SOURCE_HISTORY = 2
MIN_TYPICAL_JOBS = 10
MIN_WAITING_CARDS = 5
WAITING_HARD_SHARE = 0.80
WAITING_JUMP_SHARE = 0.35
WAITING_BASELINE_MAX = 0.20
MIN_SCORED_FOR_SPREAD = 20

_PART_LABELS = {
    "role_and_skills": "Role & skills",
    "seniority": "Seniority",
    "languages": "Languages",
    "hard_requirements": "Requirements",
}
_ALWAYS_VARYING_PARTS = ("role_and_skills", "seniority")
_HISTORY_VARYING_PARTS = ("languages", "hard_requirements")


def _all_cards(jobs_result: dict) -> list[dict]:
    return [
        *(jobs_result.get("cards") or []),
        *(jobs_result.get("date_unknown") or []),
        *(jobs_result.get("location_unchecked") or []),
    ]


def _scored_cards(jobs_result: dict) -> list[dict]:
    return [
        card for card in _all_cards(jobs_result)
        if card.get("score") is not None and isinstance(card.get("parts"), dict)
    ]


def _intentionally_unlooked_up(card: dict) -> bool:
    """True when a low-scoring card (< jobplace.MIN_SCORE) waits only because its source named no
    town and Jobcu intentionally skips paid online town look-ups below MIN_SCORE."""
    if not isinstance(card, dict):
        return False
    score = card.get("score")
    if score is None or score >= jobplace.MIN_SCORE:
        return False
    checks = card.get("location_checks") or []
    unclear = [c.get("label") or "" for c in checks
               if isinstance(c, dict) and c.get("status") == "unclear"]
    return (any("doesn't say which town this job is in" in label for label in unclear)
            and all("doesn't say which town this job is in" in label
                    or label == "Location unclear" for label in unclear))


def _waiting_share(jobs_result: dict) -> tuple[int, int, float]:
    cards = jobs_result.get("cards") or []
    date_unknown = jobs_result.get("date_unknown") or []
    waiting = [card for card in (jobs_result.get("location_unchecked") or [])
               if not _intentionally_unlooked_up(card)]
    total = len(cards) + len(date_unknown) + len(waiting)
    return len(waiting), total, (len(waiting) / total if total else 0.0)


def _silent_source_drops(current_jobs: dict, previous_jobs: list[dict]) -> str | None:
    if len(previous_jobs) < MIN_SOURCE_HISTORY:
        return None
    history: dict[str, list[int]] = {}
    for prev in previous_jobs:
        for report in prev.get("sources") or []:
            if not isinstance(report, dict) or not report.get("source"):
                continue
            if report.get("status") in ("ok", "partial"):
                history.setdefault(report["source"], []).append(int(report.get("jobs_found") or 0))
    dropped: list[str] = []
    for report in current_jobs.get("sources") or []:
        if not isinstance(report, dict):
            continue
        source_id = report.get("source")
        if (not source_id or report.get("status") != "ok" or int(report.get("jobs_found") or 0) > 0
                or (report.get("message") or "").strip()):
            continue
        counts = history.get(source_id) or []
        if (len(counts) >= MIN_SOURCE_HISTORY and min(counts) > 0
                and median(counts) >= MIN_TYPICAL_JOBS):
            dropped.append(report.get("name") or source_id)
    if not dropped:
        return None
    shown = ", ".join(dropped[:5]) + ("…" if len(dropped) > 5 else "")
    verb = "returned 0 jobs without reporting a problem, though it usually finds jobs" if (
        len(dropped) == 1
    ) else "returned 0 jobs without reporting a problem, though they usually find jobs"
    return f"Unusual search result: {shown} {verb} for these countries."


def _waiting_card_spike(current_jobs: dict, previous_jobs: list[dict]) -> str | None:
    waiting, total, share = _waiting_share(current_jobs)
    if waiting < MIN_WAITING_CARDS or total == 0:
        return None
    spike = share >= WAITING_HARD_SHARE
    if not spike and share >= WAITING_JUMP_SHARE:
        prev_shares = [
            prev_share for prev in previous_jobs
            for _, prev_total, prev_share in (_waiting_share(prev),)
            if prev_total >= 10
        ]
        if prev_shares and median(prev_shares) < WAITING_BASELINE_MAX:
            spike = True
    if not spike:
        return None
    percent = round(share * 100)
    return (f"Unusual search result: {waiting} of {total} jobs ({percent}%) are waiting for "
            "location verification; check your location conditions or travel-time setup.")


def _constant_score_parts(current_jobs: dict, previous_jobs: list[dict]) -> str | None:
    scored = _scored_cards(current_jobs)
    if len(scored) < MIN_SCORED_FOR_SPREAD:
        return None
    prev_varied: set[str] = set()
    for prev in previous_jobs:
        prev_scored = _scored_cards(prev)
        if len(prev_scored) < MIN_SCORED_FOR_SPREAD:
            continue
        for part in _HISTORY_VARYING_PARTS:
            values = {card["parts"].get(part) for card in prev_scored
                      if card["parts"].get(part) is not None}
            if len(values) >= 2:
                prev_varied.add(part)
    flat: list[str] = []
    for part in (*_ALWAYS_VARYING_PARTS, *_HISTORY_VARYING_PARTS):
        if part in _HISTORY_VARYING_PARTS and part not in prev_varied:
            continue
        values = {card["parts"].get(part) for card in scored if card["parts"].get(part) is not None}
        if len(values) == 1:
            flat.append(_PART_LABELS[part])
    if not flat:
        return None
    joined = ", ".join(flat)
    return (f"Unusual search result: every scored job received the exact same score for {joined}, "
            "which can happen when a profile reading or scoring step misses details.")


def check_anomalies(current_jobs: dict, previous_jobs: list[dict]) -> list[str]:
    """Plain-English notes for anomalies in `current_jobs` compared with `previous_jobs`."""
    notes = [
        _silent_source_drops(current_jobs, previous_jobs),
        _waiting_card_spike(current_jobs, previous_jobs),
        _constant_score_parts(current_jobs, previous_jobs),
    ]
    return [note for note in notes if note]


def _recent_matching_results(countries: list[str], before_search_id: int) -> list[dict]:
    wanted = sorted(countries)
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT r.result_json FROM searches s "
            "JOIN search_results r ON r.search_id = s.id "
            "WHERE s.id < ? AND s.status = 'finished' "
            "ORDER BY s.id DESC LIMIT 30",
            (before_search_id,),
        ).fetchall()
    matched: list[dict] = []
    for (raw,) in rows:
        try:
            snap = json.loads(raw)
        except (TypeError, ValueError):
            continue
        res = snap.get("result") or {}
        prev_countries = sorted((res.get("location") or {}).get("countries") or [])
        if prev_countries != wanted:
            continue
        jobs = res.get("jobs")
        if isinstance(jobs, dict):
            matched.append(jobs)
            if len(matched) >= HISTORY_LIMIT:
                break
    return matched


def audit_search(current_jobs: dict, countries: list[str], search_id: int) -> list[str]:
    """Checks a finished search against recent finished searches of the same countries."""
    try:
        previous = _recent_matching_results(countries, search_id)
        return check_anomalies(current_jobs, previous)
    except Exception:  # self-audit is purely advisory and must never fail a search
        log.exception("Post-search self-audit failed")
        return []
