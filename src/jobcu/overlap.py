"""Show dated results from overlapping searches without repeating any paid work.

The collection step still skips jobs it has assessed. Sites need not return the same
vacancy twice, so use the posting date on the saved card, never its latest feed timestamp.
This only changes a response copy. An earlier card cannot extend its own lifetime.
"""

import json

from jobcu import applications, db, jobstore, pipeline, vacancy_evidence
from jobcu.filters import relist_too_old
from jobcu.freshness import earliest_possible, freshness, parse_iso, window_start
from jobcu.jobidentity import posting_url_key

_SECTIONS = ("cards", "location_unchecked")
_ALL = (*_SECTIONS, "date_unknown", "hidden", "ruled_out_by_conditions")


def _criteria(snapshot):
    """The same person and conditions, ignoring the window and job-specific journeys."""
    form = {k: v for k, v in snapshot["form"].items() if k != "posted_within_hours"}
    result = snapshot["result"]
    plan = result.get("location") or {}
    conditions = [{k: v for k, v in condition.items() if k != "travel"}
                  for condition in plan.get("conditions", [])]
    return form, result.get("profile"), {**plan, "conditions": conditions}


def _previous(snapshot, start):
    # A query over the search dates avoids loading months of large saved result lists.
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT r.result_json FROM search_results r JOIN searches s ON s.id=r.search_id "
            "WHERE s.id < ? AND julianday(s.started_at) >= julianday(?) "
            "AND s.status IN ('finished', 'stopped') ORDER BY s.id DESC",
            (snapshot["id"], start.isoformat())).fetchall()
    criteria = _criteria(snapshot)
    for row in rows:
        try:
            old = json.loads(row[0])
        except (ValueError, TypeError):
            continue
        if (not isinstance(old, dict) or not old.get("form") or not old.get("id")
                or not (old.get("result") or {}).get("jobs") or _criteria(old) != criteria):
            continue
        yield old


def _links(card):
    for link in [card.get("main_link") or {}, *card.get("also_on", [])]:
        if url := link.get("url"):
            yield card.get("country"), posting_url_key(url) or url


def add_earlier_results(snapshot: dict) -> None:
    """Return each still eligible vacancy once. Today's decisions always take precedence."""
    jobs = (snapshot.get("result") or {}).get("jobs")
    hours = (snapshot.get("form") or {}).get("posted_within_hours")
    end = parse_iso(snapshot.get("started_at"))
    if (not jobs or jobs.get("preliminary") or not snapshot.get("id") or not end or not hours
            or snapshot.get("status") not in {"finished", "stopped"}):
        return
    start = window_start(end, hours)
    current = [c for section in _ALL for c in jobs.get(section, [])]
    excluded = [*jobs.get("excluded_job_ids", []),
                *(c["job_id"] for c in current if c.get("job_id"))]
    seen = set(jobstore.canonical_ids(excluded).values()) if excluded else set()
    links = {key for card in current for key in _links(card)}
    count = 0
    for old in _previous(snapshot, start):
        earlier = old["result"]["jobs"]
        # Apply the normal display rules to the original snapshot, before combining windows.
        applications.filter_snapshot(old)
        pipeline.history_view(old)
        pipeline.location_gate_view(old)
        cards = [(section, c) for section in _SECTIONS for c in earlier.get(section, [])
                 if c.get("job_id")]
        rejected = [*earlier.get("excluded_job_ids", []),
                    *(c["job_id"] for c in earlier.get("hidden", []) if c.get("job_id"))]
        if rejected:
            seen.update(jobstore.canonical_ids(rejected).values())
        ids = [c["job_id"] for _, c in cards]
        removed = vacancy_evidence.reasons(ids, start)
        marks = jobstore.states(ids)
        for section, card in cards:
            ident = card["job_id"]
            urls = set(_links(card))
            if ident in seen or urls & links:
                continue
            seen.add(ident)
            links.update(urls)
            posted = parse_iso(card.get("posted_at"))
            precision = card.get("date_precision", "unknown")
            earliest = earliest_possible(posted, precision)
            closes = parse_iso(card.get("closes_at"))
            if (not earliest or earliest > end or freshness(posted, precision, start) != "fresh"
                    or closes and closes < end or ident in removed
                    or ident in marks and marks[ident].dismissed
                    or relist_too_old(parse_iso(card.get("first_posted_at")), end)):
                continue
            jobs.setdefault(section, []).append({
                **card, "is_new": False, "earlier_search": old["id"],
                "window_time_uncertain": earliest < start,
            })
            count += 1
    if count:
        for section in _SECTIONS:
            jobs[section] = pipeline.sort_cards(jobs.get(section, []))
        visible = [c for name in (*_SECTIONS, "date_unknown") for c in jobs.get(name, [])]
        jobs["new_count"] = sum(bool(c.get("is_new")) for c in visible)
        jobs.setdefault("counts", {}).update(shown=len(visible), from_earlier=count,
                                            location_unchecked=len(jobs["location_unchecked"]))
