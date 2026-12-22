import dataclasses
import json
import sqlite3

import pytest

from jobcu import db, jobstore
from jobcu.dedupe import group_duplicates
from jobcu.sources.base import FoundJob


def group(source="a", job_id="1", title="Hardware Engineer", company="Acme"):
    job = FoundJob(source=source, source_job_id=job_id, url="https://x", title=title,
                   company=company, location_text="Berlin")
    return group_duplicates([job], {source: "job_board"})[0]


def new_search() -> int:
    with db.connect() as conn:
        return conn.execute(
            "INSERT INTO searches (status, form_json) VALUES ('running', '{}')"
        ).lastrowid


def test_jobs_are_new_once_and_recognised_again_through_any_copy():
    first = new_search()
    ids, new = jobstore.remember([group("a", "1")], first)
    assert new == [True]
    second = new_search()
    # Same job, found on another source with another id: recognised by company and title.
    again, new_again = jobstore.remember([group("b", "77")], second)
    assert again == ids and new_again == [False]


def test_states_are_saved_and_listed():
    ids, _ = jobstore.remember([group()], new_search())
    jobstore.save_cards([{"job_id": ids[0], "title": "Hardware Engineer"}])
    jobstore.set_state(ids[0], saved=True)
    assert jobstore.states(ids)[ids[0]].saved
    assert [c["title"] for c in jobstore.marked_cards("saved")] == ["Hardware Engineer"]
    assert jobstore.marked_cards("applied") == []
    jobstore.set_state(ids[0], saved=False, dismissed=True)
    state = jobstore.states(ids)[ids[0]]
    assert not state.saved and state.dismissed


def test_unknown_job_state_change_is_refused():
    with pytest.raises(KeyError):
        jobstore.set_state(12345, saved=True)


def test_latest_results_and_completion_are_kept():
    search_id = new_search()
    jobstore.finish_search(search_id, "finished", json.dumps({"id": search_id}))
    assert jobstore.latest_results() == (search_id, json.dumps({"id": search_id}))
    with db.connect() as conn:
        row = conn.execute("SELECT status, finished_at FROM searches WHERE id = ?",
                           (search_id,)).fetchone()
    assert row["status"] == "finished" and row["finished_at"] is not None


def test_failed_completion_rolls_back_results_and_preserves_the_previous_save():
    search_id = new_search()
    previous = json.dumps({"id": search_id, "kind": "search"})
    jobstore.finish_search(search_id, "finished", previous)
    with db.connect() as conn:
        before = tuple(conn.execute("SELECT status, finished_at FROM searches WHERE id = ?",
                                    (search_id,)).fetchone())
        conn.execute("""
            CREATE TRIGGER fail_search_status BEFORE UPDATE ON searches
            BEGIN SELECT RAISE(FAIL, 'Simulated storage failure'); END;
        """)
    correction = json.dumps({"id": search_id, "kind": "reapply"})
    with pytest.raises(sqlite3.IntegrityError, match="Simulated storage failure"):
        jobstore.finish_search(search_id, "stopped", correction)
    assert jobstore.latest_results() == (search_id, previous)
    with db.connect() as conn:
        after = tuple(conn.execute("SELECT status, finished_at FROM searches WHERE id = ?",
                                   (search_id,)).fetchone())
    assert after == before


def test_ad_texts_are_remembered_for_a_few_days_then_forgotten():
    from datetime import UTC, datetime, timedelta

    short = FoundJob(source="greenhouse", source_job_id="acme/1", url="https://x.test/1",
                     title="Hardware Engineer", description="Short summary")
    assert jobstore.remembered_ad(short) is None

    full = dataclasses.replace(short, description="The whole ad", description_is_complete=True,
                               job_types=["full_time_permanent"], salary_text="€60,000")
    jobstore.remember_ad(full)
    known = jobstore.remembered_ad(short)
    assert known is not None
    assert known.description == "The whole ad" and known.description_is_complete
    assert known.job_types == ["full_time_permanent"] and known.salary_text == "€60,000"
    assert known.title == "Hardware Engineer"  # the job list's own fields stay

    # A summary is never kept, and another job's id is never mixed up.
    jobstore.remember_ad(short)
    assert jobstore.remembered_ad(dataclasses.replace(short, source_job_id="acme/2")) is None

    old = (datetime.now(UTC) - timedelta(days=jobstore.AD_TEXT_DAYS + 1)).isoformat()
    with db.connect() as conn:
        conn.execute("UPDATE ad_texts SET fetched_at = ?", (old,))
    assert jobstore.remembered_ad(short) is None


def placed(source, job_id, location, country="IE", title="Test Engineer", company="Flex"):
    job = FoundJob(source=source, source_job_id=job_id, url="https://x", title=title,
                   company=company, location_text=location, country=country)
    return group_duplicates([job], {source: "job_board"})[0]


def test_a_job_is_found_again_by_its_town_whatever_the_location_s_wording():
    # Search 15: a Workday "Ireland, Cork" job came back from JSearch as "Cork, County Cork".
    ids, _ = jobstore.remember([placed("workday", "WD1", "Ireland, Cork")], new_search())
    found, repeats = jobstore.find_jobs([placed("jsearch", "J9", "Cork, County Cork")])
    assert found == ids and repeats == [set()]
    found, _ = jobstore.find_jobs([placed("jsearch", "J8", "Limerick")])
    assert found == [None]


def test_jobs_remembered_before_town_keys_are_repaired_once():
    ids, _ = jobstore.remember([placed("workday", "WD1", "Ireland, Cork")], new_search())
    with db.connect() as conn:  # memory written before town keys: only the first word kept
        conn.execute("DELETE FROM job_fingerprints")
        conn.execute("INSERT INTO job_fingerprints VALUES ('job:flex|test engineer|ireland',?,"
                     "'IE')", (ids[0],))
        conn.execute("INSERT INTO job_cards (job_id, card_json) VALUES (?, ?) ON CONFLICT "
                     "(job_id) DO UPDATE SET card_json = excluded.card_json",
                     (ids[0], json.dumps({"location": "Ireland, Cork", "country": "IE"})))
        conn.execute("DELETE FROM repairs_done")
    assert jobstore.find_jobs([placed("jsearch", "J9", "Cork")])[0] == ids
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM repairs_done").fetchone()[0] == 1


def test_several_remembered_jobs_with_one_name_count_as_shown_before_but_none_is_chosen():
    # Search 15: SALT AND PEPPER's ad was remembered four times, so a fifth copy was "new".
    key = "job:salt and pepper|entwicklungsingenieur elektronik|bremen"
    with db.connect() as conn:
        for job_id in (41, 42):
            conn.execute("INSERT INTO jobs (id, title, company) VALUES (?, ?, ?)",
                         (job_id, "Entwicklungsingenieur Elektronik", "Salt and Pepper"))
            conn.execute("INSERT INTO job_fingerprints VALUES (?, ?, 'DE')", (key, job_id))
        conn.execute("INSERT INTO repairs_done (name) VALUES ('town_keys')")
    copy = placed("c", "3", "Bremen", "DE", "Entwicklungsingenieur Elektronik", "Salt and Pepper")
    found, repeats = jobstore.find_jobs([copy])
    assert found == [None] and repeats == [{41, 42}]
    assert set(jobstore.first_seen([41, 42])) == {41, 42}


def test_a_job_counts_as_shown_once_a_card_showed_its_score_with_its_place_checked():
    ids, _ = jobstore.remember([group("a", str(n), f"Hardware Engineer {n}") for n in range(3)],
                               new_search())
    scored, pending, unscored = ids
    jobstore.save_cards([{"job_id": scored, "score": 72, "location_pending": False},
                         {"job_id": pending, "score": 75, "location_pending": True},
                         {"job_id": unscored, "score": None}])
    first = jobstore.first_assessed(ids)
    assert set(first) == {scored}
    jobstore.save_cards([{"job_id": pending, "score": 75, "location_pending": False},
                         {"job_id": scored, "score": 40}])
    again = jobstore.first_assessed(ids)
    assert set(again) == {scored, pending}
    assert again[scored] == first[scored]  # the first such listing counts, not the latest
    assert set(jobstore.first_seen(ids)) == set(ids)  # every listing is still remembered


def test_jobs_kept_from_before_count_as_shown_only_if_their_saved_card_had_a_score():
    with db.connect() as conn:
        for job_id, card in [(51, {"score": 70}), (52, {"score": 70, "location_pending": True}),
                             (53, {"score": None}), (54, "not a card")]:
            conn.execute("INSERT INTO jobs (id, first_seen_at, title, company) VALUES "
                         "(?, '2026-10-01T10:00:00Z', 'Hardware Engineer', 'Acme')", (job_id,))
            conn.execute("INSERT INTO job_cards (job_id, card_json) VALUES (?, ?)",
                         (job_id, json.dumps(card) if isinstance(card, dict) else card))
    first = jobstore.first_assessed([51, 52, 53, 54])
    assert {job_id: when.isoformat() for job_id, when in first.items()} == {
        51: "2026-10-01T10:00:00+00:00"}
    with db.connect() as conn:
        conn.execute("UPDATE jobs SET first_assessed_at = NULL")
    assert jobstore.first_assessed([51]) == {}  # filled in once only


def test_last_assessed_updates_on_repeat_showing_and_backfills_from_saved_card():
    with db.connect() as conn:
        conn.execute("INSERT INTO jobs (id, first_seen_at, first_assessed_at, title, company) "
                     "VALUES (61, '2026-10-01T10:00:00Z', '2026-10-01T10:00:00Z', 'Chef', 'Acme')")
        conn.execute("INSERT INTO job_cards (job_id, card_json, updated_at) "
                     "VALUES (61, ?, '2026-10-20T18:00:00Z')",
                     (json.dumps({"score": 80, "location_pending": False, "reposted": True}),))
        conn.execute("INSERT INTO jobs (id, first_seen_at, first_assessed_at, title, company) "
                     "VALUES (62, '2026-10-01T10:00:00Z', '2026-10-01T10:00:00Z', 'Nurse', 'Acme')")
    last = jobstore.last_assessed([61, 62])
    assert last[61].isoformat() == "2026-10-20T18:00:00+00:00"
    assert last[62].isoformat() == "2026-10-01T10:00:00+00:00"
    jobstore.save_cards([{"job_id": 62, "score": 78, "location_pending": False}])
    assert jobstore.first_assessed([62])[62].isoformat() == "2026-10-01T10:00:00+00:00"
    assert jobstore.last_assessed([62])[62] > jobstore.first_assessed([62])[62]
