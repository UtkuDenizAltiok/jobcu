import sqlite3

from jobcu import db


def test_database_is_created_and_up_to_date(temporary_data_dir):
    with db.connect() as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
    assert version == len(db.MIGRATIONS)
    assert "ai_usage" in tables
    assert (temporary_data_dir / db.DB_FILENAME).exists()


def test_connecting_again_keeps_data():
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO ai_usage (step, provider, model, input_tokens, output_tokens, "
            "cached_input_tokens, reasoning_tokens, web_searches) VALUES ('t','p','m',1,2,0,0,0)"
        )
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM ai_usage").fetchone()[0] == 1


def test_quality_evidence_migration_preserves_existing_ratings(temporary_data_dir):
    import sqlite3

    from jobcu import quality

    temporary_data_dir.mkdir(parents=True)
    conn = sqlite3.connect(temporary_data_dir / db.DB_FILENAME)
    for migration in db.MIGRATIONS[:10]:
        conn.executescript(migration)
    conn.execute("PRAGMA user_version = 10")
    conn.execute("INSERT INTO quality_ads (kind, source, source_job_id, title, url, text, rating) "
                 "VALUES ('scored', 'fake', '1', 'Fictional Engineer', '', 'Full ad', 'good')")
    conn.commit()
    conn.close()
    (ad,) = quality.all_ads()
    assert ad.description_is_complete and ad.location_plan is None
    assert ad.rating == "good" and ad.text == "Full ad"


def test_many_parts_of_jobcu_can_open_a_new_database_at_once():
    import threading

    errors = []

    def open_database():
        try:
            with db.connect() as conn:
                conn.execute("SELECT COUNT(*) FROM jobs").fetchone()
        except Exception as exc:  # collected so the test can show them
            errors.append(exc)

    threads = [threading.Thread(target=open_database) for _ in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []


def test_application_link_migration_preserves_existing_marks_and_ratings(temporary_data_dir):
    import sqlite3

    temporary_data_dir.mkdir(parents=True)
    conn = sqlite3.connect(temporary_data_dir / db.DB_FILENAME)
    for migration in db.MIGRATIONS[:11]:
        conn.executescript(migration)
    conn.execute("PRAGMA user_version = 11")
    conn.execute("INSERT INTO jobs (id, title) VALUES (1, 'Fictional Nurse')")
    conn.execute("INSERT INTO job_states (job_id, saved, applied) VALUES (1, 1, 1)")
    conn.execute("INSERT INTO quality_ads (kind, source, source_job_id, title, url, text, rating, "
                 "rated_by) VALUES ('scored', 'fake', '1', 'Fictional Nurse', '', 'Full ad', "
                 "'good', 'owner')")
    conn.commit()
    conn.close()
    with db.connect() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(db.MIGRATIONS)
        assert tuple(conn.execute("SELECT saved, applied FROM job_states").fetchone()) == (1, 1)
        assert tuple(conn.execute("SELECT rating, rated_by FROM quality_ads").fetchone()) == (
            "good", "owner")
        assert conn.execute("SELECT COUNT(*) FROM application_link_reports").fetchone()[0] == 0


def test_identity_migration_preserves_legacy_jobs_and_reports(temporary_data_dir):
    import sqlite3

    temporary_data_dir.mkdir(parents=True)
    conn = sqlite3.connect(temporary_data_dir / db.DB_FILENAME)
    for migration in db.MIGRATIONS[:12]:
        conn.executescript(migration)
    conn.execute("PRAGMA user_version = 12")
    conn.execute("INSERT INTO jobs (id, title) VALUES (1, 'Fictional Nurse')")
    keys = [("copy:employer:example/old", 1), ("job:example|nurse|berlin", 1)]
    conn.executemany("INSERT INTO job_keys (key, job_id) VALUES (?, ?)", keys)
    conn.execute("INSERT INTO job_states (job_id, saved, applied) VALUES (1, 1, 1)")
    conn.execute("INSERT INTO application_link_reports (url, job_id, source) VALUES "
                 "('https://jobs.example.test/old', 1, 'Example')")
    conn.commit()
    conn.close()
    with db.connect() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(db.MIGRATIONS)
        saved_keys = sorted(tuple(row) for row in conn.execute("SELECT key, job_id FROM job_keys"))
        assert saved_keys == keys
        saved_name = conn.execute("SELECT key, job_id, country FROM job_fingerprints").fetchone()
        assert tuple(saved_name) == ("job:example|nurse|berlin", 1, "")
        assert tuple(conn.execute("SELECT saved, applied FROM job_states").fetchone()) == (1, 1)
        assert conn.execute("SELECT url FROM application_link_reports").fetchone()[0] == (
            "https://jobs.example.test/old")


def test_incomplete_usage_migration_keeps_usage_searches_and_owner_ratings(temporary_data_dir):
    import sqlite3

    temporary_data_dir.mkdir(parents=True)
    conn = sqlite3.connect(temporary_data_dir / db.DB_FILENAME)
    for migration in db.MIGRATIONS[:14]:
        conn.executescript(migration)
    conn.execute("PRAGMA user_version = 14")
    conn.execute("INSERT INTO searches (id, status, form_json) VALUES (1, 'finished', '{}')")
    conn.execute("INSERT INTO ai_usage (search_id, step, provider, model, input_tokens, "
                 "output_tokens, cached_input_tokens, reasoning_tokens, web_searches) "
                 "VALUES (1, 'scoring', 'example', 'fictional', 100, 20, 0, 10, 0)")
    conn.execute("INSERT INTO quality_ads (kind, source, source_job_id, title, url, text, rating, "
                 "rated_by) VALUES ('scored', 'fake', '1', 'Fictional Teacher', '', 'Full ad', "
                 "'okay', 'owner')")
    conn.commit()
    conn.close()
    with db.connect() as conn:
        assert tuple(conn.execute("SELECT search_id, input_tokens, output_tokens, "
                                  "reasoning_tokens, unreported_requests FROM ai_usage").fetchone()
                     ) == (1, 100, 20, 10, 0)
        assert conn.execute("SELECT status FROM searches").fetchone()[0] == "finished"
        assert tuple(conn.execute("SELECT rating, rated_by FROM quality_ads").fetchone()) == (
            "okay", "owner")


def test_a_writer_never_waits_for_a_list_still_being_read(temporary_data_dir):
    with db.connect() as conn:
        conn.execute("CREATE TABLE fictional_rows (n INTEGER)")
        conn.executemany("INSERT INTO fictional_rows VALUES (?)", [(1,), (2,), (3,)])
    with db.connect() as reader:
        rows = reader.execute("SELECT n FROM fictional_rows ORDER BY n")
        assert rows.fetchone()[0] == 1  # the read goes on, as when a list is read row by row
        writer = sqlite3.connect(db.db_path(), timeout=0)
        try:
            writer.execute("INSERT INTO fictional_rows VALUES (4)")
            writer.commit()  # in rollback mode: "database is locked" at once
        finally:
            writer.close()
        assert [row[0] for row in rows] == [2, 3]  # the reader keeps the state it began with
    with db.connect() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1  # NORMAL
        assert conn.execute("SELECT COUNT(*) FROM fictional_rows").fetchone()[0] == 4


def test_many_concurrent_source_writers_never_hit_database_is_locked(temporary_data_dir):
    import threading

    from jobcu import listmemory
    from jobcu.sources.budget import Limits, RequestBudget

    errors: list[Exception] = []
    threads_count = 32
    writes_per_thread = 15

    def worker(index: int) -> None:
        try:
            budget = RequestBudget(f"source_{index % 6}", f"Source {index % 6}",
                                   Limits(per_search=1500))
            for n in range(writes_per_thread):
                budget.check()  # per_search-only limit never needs a DB open
                budget.spend()
                if n % 5 == 0:
                    listmemory.note("fictional", f"board-{index}",
                                    [f"job-{index}-{n}-{k}" for k in range(20)])
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(threads_count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    with db.connect() as conn:
        total_requests = conn.execute("SELECT SUM(count) FROM source_requests").fetchone()[0]
        total_listed = conn.execute("SELECT COUNT(*) FROM listed_jobs").fetchone()[0]
    assert total_requests == threads_count * writes_per_thread
    assert total_listed == threads_count * 3 * 20


def test_per_search_only_budget_check_does_not_open_the_database(monkeypatch, temporary_data_dir):
    from jobcu.sources.budget import BudgetExhausted, Limits, RequestBudget

    budget = RequestBudget("fictional", "Fictional Career System", Limits(per_search=2))
    monkeypatch.setattr(db, "connect", lambda *a, **kw: (_ for _ in ()).throw(
        AssertionError("check() opened SQLite without a day or month limit")))
    budget.check()
    budget.used_this_search = 2
    try:
        budget.check()
    except BudgetExhausted:
        pass
    else:
        raise AssertionError("Expected BudgetExhausted")


def test_forgetting_journal_mode_switches_back_to_wal_after_delete_mode(temporary_data_dir):
    with db.connect() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    with db.write_lock(), db.connect() as conn:
        assert conn.execute("PRAGMA journal_mode = DELETE").fetchone()[0] == "delete"
    db.forget_journal_mode()
    with db.connect() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_workday_facets_migration_recovers_database_already_at_version_33(temporary_data_dir):
    conn = sqlite3.connect(db.db_path())
    for migration in db.MIGRATIONS[:32]:
        conn.executescript(migration)
    # Simulate a database that reached user_version 33 via a different local table before
    # migration 33 added workday_facets.
    conn.execute("CREATE TABLE fictional_local_table (id INTEGER PRIMARY KEY)")
    conn.execute("PRAGMA user_version = 33")
    conn.commit()
    conn.close()

    with db.connect() as migrated:
        version = migrated.execute("PRAGMA user_version").fetchone()[0]
        tables = {row[0] for row in migrated.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert version == len(db.MIGRATIONS)
    assert "workday_facets" in tables
    assert "fictional_local_table" in tables
