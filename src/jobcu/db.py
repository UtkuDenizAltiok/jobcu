"""Jobcu's local database (SQLite), stored as jobcu.db in the data folder.

Each change to the tables is a numbered migration, applied once, so updating
Jobcu never loses saved data.
"""

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path

from jobcu.paths import ensure_data_dir

DB_FILENAME = "jobcu.db"

MIGRATIONS: list[str] = [
    # 1: AI usage, for the usage meter and monthly limits.
    """
    CREATE TABLE ai_usage (
        id INTEGER PRIMARY KEY,
        created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
        search_id INTEGER,
        step TEXT NOT NULL,
        provider TEXT NOT NULL,
        model TEXT NOT NULL,
        input_tokens INTEGER NOT NULL,
        output_tokens INTEGER NOT NULL,
        cached_input_tokens INTEGER NOT NULL,
        reasoning_tokens INTEGER NOT NULL,
        web_searches INTEGER NOT NULL
    );
    CREATE INDEX ai_usage_created_at ON ai_usage (created_at);
    CREATE INDEX ai_usage_search_id ON ai_usage (search_id);
    """,
    # 2: Searches, so usage and results can be linked to the search they belong to.
    """
    CREATE TABLE searches (
        id INTEGER PRIMARY KEY,
        started_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
        finished_at TEXT,
        status TEXT NOT NULL,
        form_json TEXT NOT NULL
    );
    """,
    # 3: Requests sent to job sources per day, so free daily and monthly limits are kept.
    """
    CREATE TABLE source_requests (
        day TEXT NOT NULL,
        source TEXT NOT NULL,
        count INTEGER NOT NULL,
        PRIMARY KEY (day, source)
    );
    """,
    # 4: Jobs remembered between searches: which jobs were shown
    # before (for the "New" badge), their Saved / Applied / Not interested state, and
    # each search's results so they can be shown again.
    """
    CREATE TABLE jobs (
        id INTEGER PRIMARY KEY,
        first_seen_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
        first_seen_search_id INTEGER,
        title TEXT NOT NULL,
        company TEXT
    );
    CREATE TABLE job_keys (
        key TEXT PRIMARY KEY,
        job_id INTEGER NOT NULL REFERENCES jobs (id)
    );
    CREATE INDEX job_keys_job_id ON job_keys (job_id);
    CREATE TABLE job_states (
        job_id INTEGER PRIMARY KEY REFERENCES jobs (id),
        saved INTEGER NOT NULL DEFAULT 0,
        applied INTEGER NOT NULL DEFAULT 0,
        dismissed INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
    );
    CREATE TABLE search_results (
        search_id INTEGER PRIMARY KEY REFERENCES searches (id),
        result_json TEXT NOT NULL
    );
    -- The latest card of each job, so Saved and Applied jobs can be listed any time.
    CREATE TABLE job_cards (
        job_id INTEGER PRIMARY KEY REFERENCES jobs (id),
        card_json TEXT NOT NULL,
        updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
    );
    """,
    # 5: What the AI understood from the CV and cover letter, kept only for exactly these
    # documents, prompt and model, so unchanged documents aren't read again (DECISIONS.md).
    """
    CREATE TABLE profile_cache (
        key TEXT PRIMARY KEY,
        created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
        profile_json TEXT NOT NULL
    );
    """,
    # 6: Job ad texts already downloaded, kept for a few days so the same ad isn't fetched
    # again in the next search (DECISIONS.md). Scores are never reused.
    """
    CREATE TABLE ad_texts (
        source TEXT NOT NULL,
        source_job_id TEXT NOT NULL,
        fetched_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
        details_json TEXT NOT NULL,
        PRIMARY KEY (source, source_job_id)
    );
    CREATE INDEX ad_texts_fetched_at ON ad_texts (fetched_at);
    """,
    # 7: The score check: real job ads from the user's own searches and
    # what the user thinks of each, so Jobcu's scores can be measured against their judgement.
    """
    CREATE TABLE quality_ads (
        id INTEGER PRIMARY KEY,
        kind TEXT NOT NULL,
        source TEXT NOT NULL,
        source_job_id TEXT NOT NULL,
        title TEXT NOT NULL,
        company TEXT,
        location TEXT,
        url TEXT NOT NULL,
        score INTEGER,
        text TEXT NOT NULL,
        rating TEXT,
        blockers_json TEXT,
        note TEXT,
        rated_by TEXT,
        rated_at TEXT,
        added_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
    );
    CREATE UNIQUE INDEX quality_ads_job ON quality_ads (kind, source, source_job_id, title);
    """,
    # 8: The latest search's jobs that the conditions about places decide about, so the person
    # can correct the conditions afterwards and apply them to the same jobs (pool.py).
    """
    CREATE TABLE search_pool (
        search_id INTEGER PRIMARY KEY,
        pool_json TEXT NOT NULL
    );
    """,
    # 9: The AI's travel-time estimates, remembered for 30 days (the owner's decision,
    # 2026-09-21), so repeated searches don't ask again (travel.py). Google's own times are never
    # stored here: its terms allow keeping only coordinates.
    """
    CREATE TABLE travel_memory (
        origin TEXT NOT NULL,
        destination TEXT NOT NULL,
        mode TEXT NOT NULL,
        measured_by TEXT NOT NULL,
        minutes INTEGER,
        measured_at TEXT NOT NULL,
        PRIMARY KEY (origin, destination, mode, measured_by)
    );
    """,
    # 10: Employers the person's AI found for their kind of work, whose job lists Jobcu can read
    # (employers.py), and when it last looked in each country for that kind of work.
    """
    CREATE TABLE found_employers (
        system TEXT NOT NULL,
        board TEXT NOT NULL,
        name TEXT NOT NULL,
        countries TEXT NOT NULL,
        elsewhere INTEGER NOT NULL,
        towns TEXT NOT NULL,
        found_at TEXT NOT NULL,
        PRIMARY KEY (system, board)
    );
    CREATE TABLE employer_searches (
        subject TEXT NOT NULL,
        country TEXT NOT NULL,
        searched_at TEXT NOT NULL,
        PRIMARY KEY (subject, country)
    );
    """,
    # 11: Review the same evidence and location preferences the search used. Old samples were
    # full ads; new ones may be summaries, which must never silently become full ads on rescore.
    """
    ALTER TABLE quality_ads ADD COLUMN description_is_complete INTEGER NOT NULL DEFAULT 1;
    ALTER TABLE quality_ads ADD COLUMN location_plan_json TEXT;
    """,
    # 12: Exact application links the person cannot use, reversible and device-local.
    """
    CREATE TABLE application_link_reports (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        url TEXT NOT NULL UNIQUE,
        job_id INTEGER NOT NULL REFERENCES jobs (id),
        source TEXT NOT NULL,
        reported_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
    );
    """,
    # 13: Names locate possible matches, but may belong to several distinct vacancies.
    # Preserve every legacy key and state; exact source IDs remain in job_keys.
    """
    CREATE TABLE job_fingerprints (
        key TEXT NOT NULL,
        job_id INTEGER NOT NULL REFERENCES jobs (id),
        country TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (key, job_id, country)
    );
    CREATE INDEX job_fingerprints_job_id ON job_fingerprints (job_id);
    INSERT INTO job_fingerprints (key, job_id)
        SELECT key, job_id FROM job_keys WHERE key LIKE 'job:%';
    """,
    # 14: Old discovery timestamps also included failed/blank answers, so they cannot
    # prove a completed refresh. Keep history and employers; recheck once on normal use.
    """
    ALTER TABLE employer_searches ADD COLUMN complete INTEGER NOT NULL DEFAULT 0;
    """,
    # 15: Preserve available usage from failed streams and mark missing billing evidence.
    # Historical missing requests cannot be reconstructed; do not invent their charges.
    """
    ALTER TABLE ai_usage ADD COLUMN unreported_requests INTEGER NOT NULL DEFAULT 0;
    """,
    # 16: Exact-input setup answers only. No scores, web research or route durations.
    """
    CREATE TABLE preparation_cache (
        kind TEXT NOT NULL,
        key TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
        answer_json TEXT NOT NULL,
        PRIMARY KEY (kind, key)
    );
    """,
    # 17: Confirmed copies may already have separate historical IDs. Link them without
    # deleting keys, snapshots, ratings or marks; unproved name matches never create links.
    """
    CREATE TABLE job_aliases (
        job_id INTEGER PRIMARY KEY REFERENCES jobs (id),
        canonical_id INTEGER NOT NULL REFERENCES jobs (id),
        CHECK (job_id != canonical_id)
    );
    CREATE INDEX job_aliases_canonical_id ON job_aliases (canonical_id);
    """,
    # 18: Verified original evidence is separate from board dates, owner marks and history.
    """
    CREATE TABLE vacancy_evidence (
        id INTEGER PRIMARY KEY,
        job_id INTEGER NOT NULL REFERENCES jobs (id),
        kind TEXT NOT NULL CHECK (kind IN ('closed', 'posted_before')),
        value TEXT,
        source_url TEXT NOT NULL,
        note TEXT NOT NULL,
        checked_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
        CHECK (kind != 'posted_before' OR value IS NOT NULL)
    );
    CREATE INDEX vacancy_evidence_job_id ON vacancy_evidence (job_id);
    """,
    # 19: Track temporary provider operations and reconcile their cumulative bills once.
    """
    ALTER TABLE ai_usage ADD COLUMN recovery_id TEXT;
    CREATE UNIQUE INDEX ai_usage_recovery ON ai_usage(provider, recovery_id)
        WHERE recovery_id IS NOT NULL;
    CREATE TABLE ai_recovery_requests (
        provider TEXT NOT NULL,
        interaction_id TEXT NOT NULL,
        model TEXT NOT NULL,
        search_id INTEGER,
        step TEXT NOT NULL,
        terminal INTEGER NOT NULL DEFAULT 0,
        not_before REAL NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
        PRIMARY KEY(provider, interaction_id)
    );
    """,
    # 20: Preserve ordinary/extra attribution across history deletion and receipt recovery.
    """
    ALTER TABLE ai_usage ADD COLUMN budget_id TEXT;
    ALTER TABLE searches ADD COLUMN budget_id TEXT;
    ALTER TABLE ai_recovery_requests ADD COLUMN budget_id TEXT;
    CREATE INDEX ai_usage_budget ON ai_usage (budget_id);
    """,
    # 21: Result pages billed apart from search queries, so allowances count queries alike.
    """
    ALTER TABLE ai_usage ADD COLUMN web_results INTEGER NOT NULL DEFAULT 0;
    """,
    # 22: One-time repairs of kept data that need Python (jobstore.add_town_keys), by name.
    """
    CREATE TABLE repairs_done (
        name TEXT PRIMARY KEY,
        done_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
    );
    """,
    # 23: When a job was first listed with its score and a checked place. Only that makes it
    # "shown before" (jobstore.first_assessed); kept jobs are filled in once (add_assessed_dates).
    """
    ALTER TABLE jobs ADD COLUMN first_assessed_at TEXT;
    """,
    # 24: When a running process last polled each recoverable AI request; another process may
    # clean up only requests no live process is waiting for (request_recovery.pending).
    """
    ALTER TABLE ai_recovery_requests ADD COLUMN alive_at REAL NOT NULL DEFAULT 0;
    """,
    # 25: When each job was first seen on an employer's own list, and when each list was last
    # read whole: a job's first sight dates it where its page gives no date (listmemory.py).
    """
    CREATE TABLE listed_jobs (
        source TEXT NOT NULL,
        board TEXT NOT NULL,
        job_id TEXT NOT NULL,
        first_seen_at TEXT NOT NULL,
        absent_at TEXT,
        PRIMARY KEY (source, board, job_id)
    );
    CREATE TABLE list_readings (
        source TEXT NOT NULL,
        board TEXT NOT NULL,
        read_at TEXT NOT NULL,
        PRIMARY KEY (source, board)
    );
    """,
    # 26: Career sites learned from the links of the jobs a search finds (employers.learn): each
    # checked once, when, whether it could be used, and when it may be looked at again.
    """
    CREATE TABLE learned_sites (
        system TEXT NOT NULL,
        board TEXT NOT NULL,
        checked_at TEXT NOT NULL,
        usable INTEGER NOT NULL,
        again_at TEXT NOT NULL,
        PRIMARY KEY (system, board)
    );
    """,
    # 27: An employer found by the person's AI whose own careers page lists its jobs as plain
    # links: the pattern of its job pages' addresses (sources/listpages.py).
    """
    ALTER TABLE found_employers ADD COLUMN jobs TEXT;
    """,
    # 28: Directory employers' job lists that answered "not found" (sources/careers.py): since
    # when, and the latest search that found them gone; a list that answers again is cleared.
    """
    CREATE TABLE gone_lists (
        system TEXT NOT NULL,
        board TEXT NOT NULL,
        first_gone_at TEXT NOT NULL,
        last_gone_at TEXT NOT NULL,
        PRIMARY KEY (system, board)
    );
    """,
    # 29: Which documents and note a saved profile reading is of, whatever model read them:
    # a later reading of the same documents that loses facts is not complete (profile.py).
    """
    ALTER TABLE profile_cache ADD COLUMN documents_key TEXT;
    """,
    # 30: The search words the person's AI wrote for their documents (keywords.py), so a word an
    # earlier reading wrote and a newer one drops keeps finding ads for a while: job sites match
    # words literally, and each reading words its list a little differently.
    """
    CREATE TABLE search_words_written (
        identity TEXT NOT NULL,
        language TEXT NOT NULL,
        kind TEXT NOT NULL,
        text TEXT NOT NULL,
        written_at TEXT NOT NULL,
        PRIMARY KEY (identity, language, text)
    );
    """,
    # 31: What each search word brought in a search (wordyield.py): jobs, jobs no other word
    # brought, scored, shown and good ones, and the best score. Kept like the searches' lists.
    """
    CREATE TABLE search_word_yield (
        search_id INTEGER NOT NULL,
        word TEXT NOT NULL,
        language TEXT NOT NULL,
        kind TEXT NOT NULL,
        jobs INTEGER NOT NULL,
        only_this INTEGER NOT NULL,
        scored INTEGER NOT NULL,
        shown INTEGER NOT NULL,
        good INTEGER NOT NULL,
        good_only_this INTEGER NOT NULL,
        best INTEGER,
        PRIMARY KEY (search_id, word, language)
    );
    """,
    # 32: Which documents and countries a search's word rows are of, and the words Jobcu dropped
    # or added for those documents and countries because of what they found
    # (keywords.learned_words).
    """
    ALTER TABLE search_word_yield ADD COLUMN identity TEXT;
    ALTER TABLE search_word_yield ADD COLUMN countries TEXT;
    CREATE TABLE search_words_learned (
        identity TEXT NOT NULL,
        countries TEXT NOT NULL,
        language TEXT NOT NULL,
        kind TEXT NOT NULL,
        text TEXT NOT NULL,
        status TEXT NOT NULL,
        decided_at TEXT NOT NULL,
        PRIMARY KEY (identity, countries, language, text)
    );
    """,
    # 33: Country filter IDs per Workday career site (sources/workday.py), so later searches
    # request the searched countries directly without an extra unfiltered page-0 POST per site.
    """
    CREATE TABLE IF NOT EXISTS workday_facets (
        board TEXT PRIMARY KEY,
        parameter TEXT NOT NULL,
        facets_json TEXT NOT NULL,
        checked_at TEXT NOT NULL
    );
    """,
    # 34: Ensure workday_facets exists even on databases that already reached user_version 33
    # before migration 33 shipped (for example from an unmerged local branch).
    """
    CREATE TABLE IF NOT EXISTS workday_facets (
        board TEXT PRIMARY KEY,
        parameter TEXT NOT NULL,
        facets_json TEXT NOT NULL,
        checked_at TEXT NOT NULL
    );
    """,
    # 35: When a job was most recently listed with its score and a checked place
    # (jobstore.last_assessed), so a reposted job already shown in a recent search isn't
    # shown or scored again inside the next search's window or within the repost cooldown.
    """
    ALTER TABLE jobs ADD COLUMN last_assessed_at TEXT;
    """,
    # 36: A recently checked workplace for this exact listing, independent of the search's
    # travel rules, profile and scoring settings.
    """
    CREATE TABLE workplace_memory (
        ad_key TEXT PRIMARY KEY,
        towns TEXT NOT NULL,
        checked_at TEXT NOT NULL
    );
    """,
    # 37: Unpublished progress of a fresh search. One atomic write protects both
    # the conditions and their candidates without displacing the last saved search.
    """
    CREATE TABLE search_progress (
        search_id INTEGER PRIMARY KEY REFERENCES searches (id) ON DELETE CASCADE,
        snapshot_json TEXT NOT NULL,
        pool_json TEXT NOT NULL
    );
    """,
]


def db_path(folder: Path | None = None) -> Path:
    return (folder if folder is not None else ensure_data_dir()) / DB_FILENAME


_write_locks: dict[Path, threading.RLock] = {}
_locks_guard = threading.Lock()


@contextmanager
def write_lock(folder: Path | None = None) -> Iterator[None]:
    """Serialize SQLite writers within this process, per database file.

    SQLite WAL still allows only one writer at a time. Without in-process queuing, dozens of
    concurrent source threads race on SQLite's unqueued busy-wait loop and can starve past the
    30-second lock timeout on Windows.
    """
    path = db_path(folder).resolve()
    with _locks_guard:
        lock = _write_locks.get(path)
        if lock is None:
            lock = _write_locks[path] = threading.RLock()
    with lock:
        yield


@contextmanager
def connect(folder: Path | None = None, *, write: bool = False) -> Iterator[sqlite3.Connection]:
    """Open the database, bring its tables up to date, and commit on success.

    Pass `write=True` for write transactions: acquires the per-database in-process write lock
    and starts `BEGIN IMMEDIATE` so concurrent writers queue cleanly in FIFO order.
    """
    path = db_path(folder)
    with (write_lock(folder) if write else nullcontext()):
        conn = sqlite3.connect(path, timeout=30)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            _use_write_ahead_log(conn, path)
            _migrate(conn, path)
            if write:
                conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()


_switched: set[Path] = set()
_switching = threading.Lock()


def forget_journal_mode(folder: Path | None = None) -> None:
    """Clear the cached WAL-switch flag (used when reset switches back to DELETE mode)."""
    path = db_path(folder).resolve()
    with _switching:
        _switched.discard(path)


def _use_write_ahead_log(conn: sqlite3.Connection, path: Path) -> None:
    """Many parts of a search write at once: every source counts each request it sends. In
    SQLite's default rollback mode a reader holds writers back, and every commit creates,
    flushes and deletes a journal file. On Windows that was slow enough that sources waited
    over 30 seconds for their turn and failed, and a search lost three of its sources. In WAL
    mode a reader and a writer never wait for each other, and with synchronous NORMAL a commit
    doesn't wait for the disk: a power cut can lose the last commits, never the database.

    The switch is made once per process. A data reset turns WAL off for its secure deletion,
    and nothing may turn it back on while the reset works."""
    resolved = path.resolve()
    mode = None
    with _switching:
        if resolved not in _switched:
            try:
                mode = conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]
                _switched.add(resolved)
            except sqlite3.OperationalError:
                pass  # busy, e.g. another program has it open: the next connection tries again
    if mode is None:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    if mode == "wal":
        conn.execute("PRAGMA synchronous = NORMAL")


def _migrate(conn: sqlite3.Connection, path: Path) -> None:
    if conn.execute("PRAGMA user_version").fetchone()[0] >= len(MIGRATIONS):
        return
    # Several parts of Jobcu may open the database at the same moment. The per-database write
    # lock plus BEGIN IMMEDIATE lets only one update the tables; others wait, then see it done.
    with write_lock(path.parent):
        previous = conn.isolation_level
        conn.isolation_level = None
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                current = conn.execute("PRAGMA user_version").fetchone()[0]
                for number, script in enumerate(MIGRATIONS[current:], start=current + 1):
                    for statement in _statements(script):
                        conn.execute(statement)
                    conn.execute(f"PRAGMA user_version = {number}")
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.isolation_level = previous


def _statements(script: str) -> list[str]:
    statements, pending = [], ""
    for line in script.splitlines(keepends=True):
        pending += line
        if sqlite3.complete_statement(pending):
            if pending.strip():
                statements.append(pending.strip())
            pending = ""
    if pending.strip() and not all(
        part.strip().startswith("--") or not part.strip() for part in pending.splitlines()
    ):
        statements.append(pending.strip())
    return statements
