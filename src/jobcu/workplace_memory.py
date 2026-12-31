"""Re-use a recently sourced workplace only for a matching, unchanged vacancy.

A company name or job title alone can point to many different sites. Remember the
listing ID and content together. Do not copy a previous journey, score or decision.
"""

import hashlib
import json
import logging
import sqlite3
from datetime import UTC, datetime, timedelta

from jobcu import db, places, travel
from jobcu.dedupe import JobGroup
from jobcu.jobidentity import rows
from jobcu.text import normalise

log = logging.getLogger(__name__)
KEEP = timedelta(days=30)


def _keys(group: JobGroup) -> set[str]:
    keys = set()
    for ad in group.copies:
        if not (ad.country and ad.source_job_id and ad.company and ad.title):
            continue
        identity = [ad.source, ad.source_job_id, ad.country, normalise(ad.company),
                    normalise(ad.title), normalise(ad.location_text), normalise(ad.description)]
        keys.add(hashlib.sha256(json.dumps(identity).encode()).hexdigest())
    return keys


def _towns(group: JobGroup, names: list[str]) -> list[str]:
    country = travel.job_country(group)
    if not country or not isinstance(names, list) or not names or len(names) > travel.MAX_SITES:
        return []
    if not all(isinstance(s, str) and places.locate(s, country) for s in names):
        return []  # never silently drop one of the alternatives
    return list(dict.fromkeys(names))


def remember(group: JobGroup, names: list[str], *, now: datetime | None = None) -> None:
    """Store only evidence tied to the vacancy by the caller, never an inferred office."""
    towns = _towns(group, names)
    if not towns or group.other_workplace or group.found_elsewhere or group.site:
        return
    if travel.workplace_conflict(group) and not travel.several_workplaces(group):
        return
    keys = _keys(group)
    if not keys:
        return
    stamp = now or datetime.now(UTC)
    try:
        with db.connect(write=True) as conn:
            conn.execute("DELETE FROM workplace_memory WHERE checked_at < ?",
                         ((stamp - KEEP).isoformat(),))
            conn.executemany(
                "INSERT OR REPLACE INTO workplace_memory (ad_key, towns, checked_at) "
                "VALUES (?, ?, ?)", [(key, json.dumps(towns), stamp.isoformat()) for key in keys])
    except sqlite3.Error:
        log.warning("Could not save a workplace for a later search", exc_info=True)


def remember_employer(group: JobGroup) -> None:
    """An employer posting added to a job board summary may settle its missing town."""
    if len(group.copies) < 2 or not (country := travel.job_country(group)):
        return
    town = travel.employers_town(group, country)
    if town and not travel.several_workplaces(group):
        remember(group, [town.name])


def recall(groups: list[JobGroup], indexes: list[int], *, now: datetime | None = None) -> int:
    """Fresh source evidence always wins. Two different saved answers settle nothing."""
    wanted = {i: _keys(groups[i]) for i in indexes if groups[i].place_from_web is None
              and not groups[i].place_from_text and not groups[i].found_elsewhere
              and not groups[i].other_workplace and travel.job_point(groups[i]) is None
              and not travel.several_workplaces(groups[i])
              and not travel.workplace_conflict(groups[i])}
    if not wanted:
        return 0
    stamp = now or datetime.now(UTC)
    since = (stamp - KEEP).isoformat()
    try:
        with db.connect() as conn:
            saved = {k: v for k, v, t in rows(
                conn, "SELECT ad_key, towns, checked_at FROM workplace_memory WHERE ad_key IN ({})",
                [key for keys in wanted.values() for key in keys])
                if since <= t <= stamp.isoformat()}
    except sqlite3.Error:
        log.warning("Could not check previous workplaces", exc_info=True)
        return 0
    count = 0
    for i, keys in wanted.items():
        answers = {saved[k] for k in keys if k in saved}
        if len(answers) != 1:
            continue
        try:
            towns = _towns(groups[i], json.loads(answers.pop()))
        except (ValueError, TypeError):
            continue
        if towns:
            groups[i].place_from_web = towns
            count += 1
    return count
