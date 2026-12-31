"""What Jobcu remembers about jobs between searches.

Only this is remembered: which jobs were shown before (for the "New" badge, and so a job the
person has seen with its score need not be scored again), which the user
marked Saved, Applied or Not interested, and the **text of ads already downloaded**, for a few
days, so the same ad isn't fetched again. A job is recognised again through any
of its copies, so if one copy was marked Not interested, every copy stays hidden. Overlapping
searches can display earlier assessments within the chosen posting window (overlap.py).
"""

import dataclasses
import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from jobcu import db
from jobcu.dedupe import JobGroup, group_duplicates
from jobcu.freshness import parse_iso
from jobcu.jobidentity import (
    IdentityIndex,
    aliases,
    copy_key,
    family_ids,
    fingerprints,
    posting_url_key,
    rows,
    url_keys,
)
from jobcu.jobidentity import identity_keys as identity_keys  # preserved helper for local tools
from jobcu.sources.base import FoundJob

# How long a downloaded ad text is trusted. Job ads barely change while they are open.
AD_TEXT_DAYS = 3
# What reading the full ad adds to what a source's job list already gave.
AD_DETAIL_FIELDS = ("description", "description_is_complete", "job_types", "work_mode",
                    "employer_url", "salary_text", "company", "posted_at", "closes_at",
                    "latitude", "longitude", "title", "location_text", "country",
                    "date_precision", "application_options")
_TIMES = ("posted_at", "closes_at")


@dataclass
class JobState:
    saved: bool = False
    applied: bool = False
    dismissed: bool = False


def find_job_ids(groups: list[JobGroup]) -> list[int | None]:
    """The remembered job for each group, or None if this job was never seen."""
    return find_jobs(groups)[0]


def find_jobs(groups: list[JobGroup]) -> tuple[list[int | None], list[set[int]]]:
    """The remembered job for each group, and for a group that matches several remembered jobs
    exactly (employer, title and town) and so none of them, those jobs."""
    add_town_keys()
    if any(url_keys(group) for group in groups):
        add_posting_url_keys()
    with db.connect() as conn:
        index = IdentityIndex.load(conn, groups)
        ids = [index.resolve(group) for group in groups]
        return ids, [index.repeats.get(id(group), set()) for group in groups]


def add_posting_url_keys() -> None:
    """Once: index direct vacancy URLs already kept on saved cards, so re-scraped board copies
    pointing to the same posting are recognised as the same job."""
    with db.connect(write=True) as conn:
        if conn.execute("SELECT 1 FROM repairs_done WHERE name = 'posting_url_keys'").fetchone():
            return
        found = []
        for job_id, card_json in conn.execute("SELECT job_id, card_json FROM job_cards"):
            try:
                card = json.loads(card_json)
            except ValueError:
                continue
            main_link = card.get("main_link") or {}
            if main_link.get("direct") and (key := posting_url_key(main_link.get("url"))):
                found.append((key, job_id))
        conn.executemany("INSERT OR IGNORE INTO job_keys (key, job_id) VALUES (?, ?)", found)
        conn.execute("INSERT OR IGNORE INTO repairs_done (name) VALUES ('posting_url_keys')")


def add_town_keys() -> None:
    """Once: every remembered job also under the town its saved location names, as
    jobidentity.fingerprints now keeps new ones, so "Ireland, Cork" is found again as "Cork"."""
    with db.connect(write=True) as conn:
        if conn.execute("SELECT 1 FROM repairs_done WHERE name = 'town_keys'").fetchone():
            return
        found = []
        for job_id, title, company, card_json in conn.execute(
                "SELECT j.id, j.title, j.company, c.card_json FROM jobs j "
                "JOIN job_cards c ON c.job_id = j.id"):
            try:
                card = json.loads(card_json)
            except ValueError:
                continue
            country = card.get("country") if isinstance(card.get("country"), str) else ""
            group = JobGroup([FoundJob(source="memory", source_job_id="", url="", title=title,
                                       company=company, location_text=card.get("location"),
                                       country=country or None)])
            found.extend((key, job_id, found_country)
                         for key, found_country in fingerprints(group))
        conn.executemany(
            "INSERT OR IGNORE INTO job_fingerprints (key, job_id, country) VALUES (?, ?, ?)", found)
        conn.execute("INSERT OR IGNORE INTO repairs_done (name) VALUES ('town_keys')")


def states(job_ids: list[int]) -> dict[int, JobState]:
    if not job_ids:
        return {}
    with db.connect() as conn:
        linked = aliases(conn)
        found: dict[int, JobState] = {}
        for row in rows(
            conn, "SELECT job_id, saved, applied, dismissed FROM job_states WHERE job_id IN ({})",
            family_ids(job_ids, linked)):
            state = found.setdefault(linked.get(row[0], row[0]), JobState())
            state.saved |= bool(row[1])
            state.applied |= bool(row[2])
            state.dismissed |= bool(row[3])
        return {job_id: found[root] for job_id in job_ids
                if (root := linked.get(job_id, job_id)) in found}


def _link_copies(conn, groups: list[JobGroup]) -> None:
    groups = [g for g in groups if len(g.copies) > 1]
    if not groups:
        return
    linked = aliases(conn)
    keys = [copy_key(c.source, c.source_job_id)
            for g in groups for c in g.copies if c.source_job_id]
    known = {r[0]: r[1] for r in rows(
        conn, "SELECT key, job_id FROM job_keys WHERE key IN ({})", keys)}
    for group in groups:
        ids = {linked.get(known[key], known[key]) for c in group.copies if c.source_job_id
               and (key := copy_key(c.source, c.source_job_id)) in known}
        if len(ids) < 2 or len(group_duplicates(group.copies, group.source_kinds)) != 1:
            continue
        employer_ids = defaultdict(set)
        for row in rows(conn, "SELECT key, job_id FROM job_keys WHERE job_id IN ({}) "
                             "AND key LIKE 'copy:%'", family_ids(ids, linked)):
            _, source, vacancy = row[0].split(":", 2)
            if group.source_kinds.get(source) == "employer":
                employer_ids[source].add(vacancy)
        if any(len(vacancies) > 1 for vacancies in employer_ids.values()):
            continue  # a recycled board copy cannot bridge two employer requisitions
        root = min(ids)
        children = family_ids(ids, linked) - {root}
        conn.executemany("INSERT OR REPLACE INTO job_aliases (job_id, canonical_id) VALUES (?, ?)",
                         [(child, root) for child in children])
        linked.update({child: root for child in children})


def link_copies(groups: list[JobGroup]) -> None:
    """Link only currently confirmed duplicate copies before filtering or paid assessment."""
    if not any(len(g.copies) > 1 for g in groups):
        return
    with db.connect(write=True) as conn:
        _link_copies(conn, groups)


def remember(groups: list[JobGroup], search_id: int) -> tuple[list[int], list[bool]]:
    """Record the jobs shown in a search. Returns each job's id and whether it's new."""
    ids: list[int] = []
    new: list[bool] = []
    with db.connect(write=True) as conn:
        # Serialize identity allocation, so another writer cannot register these copies
        # between the lookup and bulk save. Owner marks are never rewritten here.
        _link_copies(conn, groups)
        index = IdentityIndex.load(conn, groups)
        existing = [job_id for group in groups if (job_id := index.resolve(group)) is not None]
        first_search = {row[0]: row[1] for row in rows(
            conn, "SELECT id, first_seen_search_id FROM jobs WHERE id IN ({})", existing)}
        copy_rows, name_rows = [], []
        for group in groups:
            job_id = index.resolve(group)
            if job_id is None:
                job_id = conn.execute(
                    "INSERT INTO jobs (first_seen_search_id, title, company) VALUES (?, ?, ?)",
                    (search_id, group.main.title, group.main.company),
                ).lastrowid
                first_search[job_id] = search_id
            new.append(first_search[job_id] == search_id)
            copy_rows.extend((copy_key(c.source, c.source_job_id), job_id)
                             for c in group.copies if c.source_job_id)
            copy_rows.extend((key, job_id) for key in url_keys(group))
            name_rows.extend((key, job_id, country) for key, country in index.name_entries(group))
            index.register(group, job_id)
            ids.append(job_id)
        conn.executemany("INSERT OR IGNORE INTO job_keys (key, job_id) VALUES (?, ?)", copy_rows)
        conn.executemany(
            "INSERT OR IGNORE INTO job_fingerprints (key, job_id, country) VALUES (?, ?, ?)",
            name_rows)
    return ids, new


def first_seen(job_ids: list[int]) -> dict[int, datetime]:
    """When Jobcu first listed each job, in any section, to label an old ad posted again."""
    return _earliest(job_ids, "first_seen_at")


def first_assessed(job_ids: list[int]) -> dict[int, datetime]:
    """When Jobcu first listed each job with its score and a checked place. Only that makes a
    job "shown before" (filters._reason): one listed while its place was still being checked, or
    without a score, is judged again if it comes back, so a check that didn't finish can't hide
    a job for good (searches 14-17 listed 15-21 such jobs each)."""
    add_assessed_dates()
    return _earliest(job_ids, "first_assessed_at")


def last_assessed(job_ids: list[int]) -> dict[int, datetime]:
    """When Jobcu most recently listed each job with its score and a checked place. Falls back
    to `first_assessed_at` when a job has only been shown once, so a reposted job shown again
    starts a fresh cooldown while keeping its original `first_assessed_at` label."""
    add_assessed_dates()
    add_last_assessed_dates()
    if not job_ids:
        return {}
    with db.connect() as conn:
        linked = aliases(conn)
        found: dict[int, datetime] = {}
        for row in rows(conn, "SELECT id, COALESCE(last_assessed_at, first_assessed_at) "
                        "FROM jobs WHERE id IN ({})", family_ids(job_ids, linked)):
            if (when := parse_iso(row[1])) is not None:
                root = linked.get(row[0], row[0])
                found[root] = max(found.get(root, when), when)
        return {job_id: found[root] for job_id in job_ids
                if (root := linked.get(job_id, job_id)) in found}


def add_last_assessed_dates() -> None:
    """Once: jobs that were already re-shown as reposted cards before `last_assessed_at` existed
    take their saved assessed card's `updated_at` when it is later than `first_assessed_at`."""
    with db.connect(write=True) as conn:
        if conn.execute("SELECT 1 FROM repairs_done WHERE name = 'last_assessed_dates'").fetchone():
            return
        updates = []
        for job_id, first_at, card_json, updated_at in conn.execute(
                "SELECT j.id, j.first_assessed_at, c.card_json, c.updated_at FROM jobs j "
                "JOIN job_cards c ON c.job_id = j.id "
                "WHERE j.first_assessed_at IS NOT NULL AND j.last_assessed_at IS NULL"):
            try:
                card = json.loads(card_json)
            except ValueError:
                continue
            first_dt = parse_iso(first_at)
            updated_dt = parse_iso(updated_at)
            if (isinstance(card, dict) and is_assessed(card) and card.get("reposted")
                    and first_dt is not None and updated_dt is not None and updated_dt > first_dt):
                updates.append((updated_at, job_id))
        conn.executemany("UPDATE jobs SET last_assessed_at = ? "
                         "WHERE id = ? AND last_assessed_at IS NULL", updates)
        conn.execute("INSERT OR IGNORE INTO repairs_done (name) VALUES ('last_assessed_dates')")


def is_assessed(card: dict) -> bool:
    """A card that showed the person its score, with the job's place checked."""
    return card.get("score") is not None and not card.get("location_pending")


def add_assessed_dates() -> None:
    """Once: jobs remembered before first_assessed_at existed get the date they were first shown,
    when their saved card (the last one listed) has a score and a checked place."""
    with db.connect(write=True) as conn:
        if conn.execute("SELECT 1 FROM repairs_done WHERE name = 'assessed_dates'").fetchone():
            return
        assessed = []
        for job_id, card_json in conn.execute("SELECT job_id, card_json FROM job_cards"):
            try:
                card = json.loads(card_json)
            except ValueError:
                continue
            if isinstance(card, dict) and is_assessed(card):
                assessed.append((job_id,))
        conn.executemany("UPDATE jobs SET first_assessed_at = first_seen_at "
                         "WHERE id = ? AND first_assessed_at IS NULL", assessed)
        conn.execute("INSERT OR IGNORE INTO repairs_done (name) VALUES ('assessed_dates')")


def _earliest(job_ids: list[int], column: str) -> dict[int, datetime]:
    """The earliest `column` date of each job and the jobs linked to it as the same vacancy."""
    if not job_ids:
        return {}
    with db.connect() as conn:
        linked = aliases(conn)
        found = {}
        for row in rows(conn, f"SELECT id, {column} FROM jobs WHERE id IN ({{}})",
                        family_ids(job_ids, linked)):
            if (when := parse_iso(row[1])) is not None:
                root = linked.get(row[0], row[0])
                found[root] = min(found.get(root, when), when)
        return {job_id: found[root] for job_id in job_ids
                if (root := linked.get(job_id, job_id)) in found}


def canonical_ids(job_ids: list[int]) -> dict[int, int]:
    with db.connect() as conn:
        linked = aliases(conn)
        return {job_id: linked.get(job_id, job_id) for job_id in job_ids}


def set_state(job_id: int, **changes: bool) -> JobState:
    allowed = {"saved", "applied", "dismissed"}
    changes = {k: bool(v) for k, v in changes.items() if k in allowed}
    with db.connect(write=True) as conn:
        if conn.execute("SELECT 1 FROM jobs WHERE id = ?", (job_id,)).fetchone() is None:
            raise KeyError(job_id)
        linked = aliases(conn)
        members = family_ids([job_id], linked)
        conn.executemany("INSERT OR IGNORE INTO job_states (job_id) VALUES (?)",
                         [(member,) for member in members])
        for name, value in changes.items():
            conn.executemany(
                f"UPDATE job_states SET {name} = ?, "
                "updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') WHERE job_id = ?",
                [(int(value), member) for member in members],
            )
    return states([job_id])[job_id]


# The result lists of the last 90 searches stay (the owner's choice, 2026-11-04: about 1.7 MB a
# list, 600 MB a year at one search a day). Older ones go only when the person starts a new
# search, never otherwise: a list is there to apply from until then. Job memory, saved cards and
# the person's marks are kept always.
KEPT_SEARCH_LISTS = 90


def make_room_for_a_new_search(conn: sqlite3.Connection, search_id: int) -> int:
    """Deletes the result lists older than the newest KEPT_SEARCH_LISTS - 1, as search
    `search_id` starts, so that with its own there are KEPT_SEARCH_LISTS. Returns how many."""
    return conn.execute(
        "DELETE FROM search_results WHERE search_id != ? AND search_id NOT IN ("
        "SELECT search_id FROM search_results WHERE search_id != ? "
        "ORDER BY search_id DESC LIMIT ?)",
        (search_id, search_id, KEPT_SEARCH_LISTS - 1),
    ).rowcount


def finish_search(search_id: int, status: str, result_json: str | None) -> None:
    """Commit the final results and search status together, before reporting completion."""
    with db.connect(write=True) as conn:
        conn.execute("DELETE FROM search_progress WHERE search_id = ?", (search_id,))
        if result_json is not None:
            conn.execute(
                "INSERT OR REPLACE INTO search_results (search_id, result_json) VALUES (?, ?)",
                (search_id, result_json),
            )
        conn.execute(
            "UPDATE searches SET status = ?, finished_at = ? WHERE id = ?",
            (status, datetime.now(UTC).isoformat(timespec="seconds"), search_id),
        )


def kept_searches() -> list[dict]:
    """The searches whose result lists Jobcu keeps (KEPT_SEARCH_LISTS), newest first: when
    each started, how far back it looked and how it ended, without reading the lists."""
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT s.id, s.started_at, s.finished_at, s.status, s.form_json FROM searches s "
            "JOIN search_results r ON r.search_id = s.id ORDER BY s.id DESC").fetchall()
    kept = []
    for search_id, started, finished, status, form_json in rows:
        try:
            hours = json.loads(form_json or "{}").get("posted_within_hours")
        except ValueError:
            hours = None
        kept.append({"id": search_id, "started_at": started, "finished_at": finished,
                     "status": status, "posted_within_hours": hours})
    return kept


def results_of(search_id: int) -> str | None:
    """One kept search's saved results, as it finished."""
    with db.connect() as conn:
        row = conn.execute("SELECT result_json FROM search_results WHERE search_id = ?",
                           (search_id,)).fetchone()
    return row[0] if row else None


def latest_results() -> tuple[int, str] | None:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT search_id, result_json FROM search_results ORDER BY search_id DESC LIMIT 1"
        ).fetchone()
    return (row[0], row[1]) if row else None


def saved_cards(job_ids: list[int]) -> dict[int, dict]:
    """The best-scored saved card of each job, or of a job linked to it as the same vacancy."""
    if not job_ids:
        return {}
    with db.connect() as conn:
        linked = aliases(conn)
        family = family_ids(job_ids, linked)
        found = [(row[0], json.loads(row[1])) for row in rows(
            conn, "SELECT job_id, card_json FROM job_cards WHERE job_id IN ({})", family)]
    best: dict[int, dict] = {}
    for job_id, card in found:
        root = linked.get(job_id, job_id)
        if root not in best or (card.get("score") or 0) > (best[root].get("score") or 0):
            best[root] = card
    return {job_id: best[root] for job_id in job_ids
            if (root := linked.get(job_id, job_id)) in best}


def save_cards(cards: list[dict]) -> None:
    with db.connect(write=True) as conn:
        conn.executemany(
            "INSERT OR REPLACE INTO job_cards (job_id, card_json) VALUES (?, ?)",
            [(card["job_id"], json.dumps(card)) for card in cards],
        )
        assessed_ids = [(card["job_id"],) for card in cards if is_assessed(card)]
        conn.executemany(
            "UPDATE jobs SET last_assessed_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') "
            "WHERE id = ? AND first_assessed_at IS NOT NULL",
            assessed_ids,
        )
        conn.executemany(
            "UPDATE jobs SET first_assessed_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') "
            "WHERE id = ? AND first_assessed_at IS NULL",
            assessed_ids,
        )


def marked_cards(kind: str) -> list[dict]:
    """Cards of every job marked Saved or Applied, newest change first."""
    if kind not in ("saved", "applied"):
        return []
    with db.connect() as conn:
        linked = aliases(conn)
        rows = conn.execute(
            f"SELECT c.card_json, s.saved, s.applied, s.dismissed FROM job_states s "
            f"JOIN job_cards c ON c.job_id = s.job_id WHERE s.{kind} = 1 "
            "ORDER BY s.updated_at DESC"
        ).fetchall()
        stored_cards = {row[0]: row[1] for row in conn.execute(
            "SELECT job_id, card_json FROM job_cards WHERE job_id IN ("
            "SELECT canonical_id FROM job_aliases)")}
    cards = []
    seen = set()
    for row in rows:
        card = json.loads(row[0])
        root = linked.get(card["job_id"], card["job_id"])
        if root in seen:
            continue
        seen.add(root)
        card = json.loads(stored_cards[root]) if root in stored_cards else card
        card["job_id"] = root
        cards.append(card)
    combined = states([c["job_id"] for c in cards])
    for card in cards:
        card["state"] = dataclasses.asdict(combined.get(card["job_id"], JobState()))
    return cards


def remember_ad(job: FoundJob, *, reader_version: int = 1) -> None:
    """Keeps the text of a full ad, so the next search doesn't download it again."""
    if not job.description_is_complete or not job.source_job_id:
        return
    details = {field: getattr(job, field) for field in AD_DETAIL_FIELDS}
    details["_reader_version"] = reader_version
    for name in _TIMES:
        details[name] = details[name].isoformat() if details[name] else None
    with db.connect(write=True) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO ad_texts (source, source_job_id, fetched_at, details_json) "
            "VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), ?)",
            (job.source, job.source_job_id, json.dumps(details)),
        )
        conn.execute(
            "DELETE FROM ad_texts WHERE fetched_at < ?",
            ((datetime.now(UTC) - timedelta(days=AD_TEXT_DAYS)).isoformat(),),
        )


def remembered_ad(job: FoundJob, *, reader_version: int = 1) -> FoundJob | None:
    """The same ad's text from an earlier search, if it was downloaded in the last few days."""
    if not job.source_job_id:
        return None
    since = (datetime.now(UTC) - timedelta(days=AD_TEXT_DAYS)).isoformat()
    with db.connect() as conn:
        row = conn.execute(
            "SELECT details_json FROM ad_texts WHERE source = ? AND source_job_id = ? "
            "AND fetched_at >= ?",
            (job.source, job.source_job_id, since),
        ).fetchone()
    if row is None:
        return None
    try:
        details = json.loads(row["details_json"])
    except ValueError:
        return None
    if not isinstance(details, dict) or details.get("_reader_version", 1) != reader_version:
        return None
    details = {field: value for field, value in details.items()
               if field in AD_DETAIL_FIELDS and value not in (None, "", [])}
    if not details.get("description"):
        return None
    for name in _TIMES:
        if name in details:
            details[name] = parse_iso(details[name]) or getattr(job, name)
    return dataclasses.replace(job, **details)
