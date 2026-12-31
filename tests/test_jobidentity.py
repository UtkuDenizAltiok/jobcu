"""Fictional vacancies: recall and owner marks must survive identity ambiguities."""

import json
import sqlite3
import threading
from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from jobcu import db, jobstore
from jobcu.dedupe import JobGroup
from jobcu.filters import apply_rules
from jobcu.settings import JOB_TYPES
from jobcu.sources.base import FoundJob


def group(vacancy, title="Power Electronics Engineer", *, source="employer", kind="employer",
          country="DE", company="Example Ltd"):
    return JobGroup([FoundJob(source, vacancy, f"https://jobs.example.test/{vacancy}", title,
                             company=company, location_text="Berlin", country=country,
                             posted_at=datetime.now(UTC), date_precision="exact")],
                    source_kinds={source: kind})


def new_search():
    with db.connect() as conn:
        return conn.execute(
            "INSERT INTO searches (status, form_json) VALUES ('running', '{}')").lastrowid


def test_confirmed_decorated_copies_link_history_without_deleting_keys_or_marks():
    from jobcu.dedupe import group_duplicates

    first = group("one", "Registered Nurse", source="board", kind="job_board")
    second = group("two", "Gesucht: Registered Nurse", source="board", kind="job_board")
    for g in [first, second]:
        g.main.description = " ".join(f"Fictional nursing responsibility {i}." for i in range(60))
    ids, _ = jobstore.remember([first, second], new_search())
    assert len(set(ids)) == 2  # reproduce historical records made before decorated-title matching
    jobstore.set_state(ids[0], saved=True)
    jobstore.set_state(ids[1], applied=True, dismissed=True)
    jobstore.save_cards([{"job_id": i, "title": "Fictional Nurse"} for i in ids])
    old = datetime.now(UTC) - timedelta(days=10)
    with db.connect() as conn:
        conn.execute("UPDATE jobs SET first_seen_at=? WHERE id=?", (old.isoformat(), ids[1]))
        keys_before = [tuple(r) for r in conn.execute("SELECT * FROM job_keys ORDER BY key")]
        marks_before = [tuple(r) for r in conn.execute("SELECT * FROM job_states ORDER BY job_id")]
    confirmed = group_duplicates([first.main, second.main], {"board": "job_board"})
    assert len(confirmed) == 1
    jobstore.link_copies(confirmed)
    assert jobstore.find_job_ids(confirmed) == [ids[0]]
    assert jobstore.find_job_ids([second]) == [ids[0]]
    assert jobstore.states(ids) == {i: jobstore.JobState(True, True, True) for i in ids}
    assert jobstore.first_seen(ids) == {i: old for i in ids}
    with db.connect() as conn:
        assert [tuple(r) for r in conn.execute(
            "SELECT * FROM job_keys ORDER BY key")] == keys_before
        assert [tuple(r) for r in conn.execute(
            "SELECT * FROM job_states ORDER BY job_id")] == marks_before
        assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 2
    saved = jobstore.marked_cards("saved")
    assert len(saved) == 1 and saved[0]["job_id"] == ids[0]
    # A later explicit owner action applies to the real job through either historical ID.
    jobstore.set_state(ids[1], applied=False, dismissed=False)
    assert jobstore.states(ids) == {i: jobstore.JobState(True, False, False) for i in ids}
    assert jobstore.marked_cards("applied") == []


def test_a_recycled_board_cannot_link_two_already_known_employer_requisitions():
    old = group("old")
    board = group("board", source="board", kind="job_board")
    old.copies.append(board.main)
    old.source_kinds.update(board.source_kinds)
    (old_id,), _ = jobstore.remember([old], new_search())
    fresh = group("fresh")
    fresh.copies.append(board.main)
    fresh.source_kinds.update(board.source_kinds)
    (new_id,), _ = jobstore.remember([fresh], new_search())
    assert new_id != old_id
    jobstore.link_copies([fresh])
    assert jobstore.find_job_ids([old, fresh]) == [old_id, new_id]
    with db.connect() as conn:
        assert not conn.execute("SELECT * FROM job_aliases").fetchall()


def test_later_copy_evidence_flattens_linked_history_without_cycles():
    names = ["Registered Nurse", "Gesucht: Registered Nurse", "Wanted: Registered Nurse"]
    groups = [group(str(i), name, source="board", kind="job_board")
              for i, name in enumerate(names)]
    for g in groups:
        g.main.description = " ".join(f"Fictional nursing responsibility {i}." for i in range(60))
    ids, _ = jobstore.remember(groups, new_search())
    for pair in [(1, 2), (0, 2)]:
        jobstore.link_copies([JobGroup([groups[i].main for i in pair],
                                      source_kinds={"board": "job_board"})])
    assert jobstore.find_job_ids(groups) == [ids[0]] * 3
    with db.connect() as conn:
        assert [tuple(r) for r in conn.execute("SELECT * FROM job_aliases ORDER BY job_id")] == [
            (ids[1], ids[0]), (ids[2], ids[0])]


def test_legacy_country_on_a_linked_copy_still_protects_the_whole_vacancy():
    groups = [group(str(i), title, source="board", kind="job_board", country=None)
              for i, title in enumerate(["Registered Nurse", "Gesucht: Registered Nurse"])]
    for g in groups:
        g.main.description = " ".join(f"Fictional nursing responsibility {i}." for i in range(60))
    ids, _ = jobstore.remember(groups, new_search())
    jobstore.link_copies([JobGroup([g.main for g in groups], source_kinds={"board": "job_board"})])
    jobstore.save_cards([{"job_id": ids[1], "country": "DE"}])
    foreign = group("ie-copy", "Registered Nurse", source="another", kind="job_board", country="IE")
    assert jobstore.find_job_ids([foreign]) == [None]


def test_linked_history_view_removes_proven_reposts_and_exposes_score_disagreement():
    from jobcu import pipeline

    first = group("one", "Registered Nurse", source="board", kind="job_board")
    second = group("two", "Gesucht: Registered Nurse", source="board", kind="job_board")
    for g in [first, second]:
        g.main.description = " ".join(f"Fictional nursing responsibility {i}." for i in range(60))
    ids, _ = jobstore.remember([first, second], new_search())
    confirmed = JobGroup([first.main, second.main], source_kinds={"board": "job_board"})
    jobstore.link_copies([confirmed])
    now = datetime.now(UTC)
    with db.connect() as conn:
        # First shown by this very search, at its end: not repeats of an earlier one.
        conn.execute("UPDATE jobs SET first_seen_at=?1, first_assessed_at=?1",
                     ((now + timedelta(hours=1)).isoformat(),))
    posted = (now - timedelta(minutes=30)).isoformat()
    original = {"started_at": now.isoformat(), "form": {"posted_within_hours": 24}, "result": {
        "jobs": {"cards": [{"job_id": i, "score": score, "parts": {}, "is_new": True,
                            "posted_at": posted, "date_precision": "exact",
                            "main_link": {"source": "Board", "url": f"https://example.test/{i}"}}
                           for i, score in zip(ids, [74, 76], strict=True)],
                 "date_unknown": [], "counts": {"shown": 2}}}}
    viewed = deepcopy(original)
    pipeline.history_view(viewed)
    cards = viewed["result"]["jobs"]["cards"]
    assert len(cards) == 1 and cards[0]["job_id"] == ids[0]
    assert cards[0]["score"] is None and cards[0]["is_new"]
    assert "assessed separately" in cards[0]["score_notes"][-1]
    assert len(cards[0]["also_on"]) == 1
    assert len(original["result"]["jobs"]["cards"]) == 2
    # Only the remembered proof of existence changes, never the saved source date/score.
    with db.connect() as conn:
        conn.execute("UPDATE jobs SET first_seen_at=?1, first_assessed_at=?1 WHERE id=?2",
                     ((now - timedelta(days=9)).isoformat(), ids[1]))
    viewed = deepcopy(original)
    pipeline.history_view(viewed)
    pipeline.history_view(viewed)
    assert viewed["result"]["jobs"]["cards"] == []
    assert viewed["result"]["jobs"]["counts"]["left_out"][0]["count"] == 1


def test_saved_results_leave_out_ads_dated_before_the_window():
    from jobcu import pipeline
    from jobcu.filters import REASONS

    jobs = [group(name, f"Power Electronics Engineer {name}") for name in ("late", "fresh")]
    ids, _ = jobstore.remember(jobs, new_search())
    now = datetime.now(UTC)  # first shown by this very search: not a repeat
    snapshot = {"started_at": (now - timedelta(minutes=5)).isoformat(),
                "form": {"posted_within_hours": 24}, "result": {"jobs": {"cards": [
                    {"job_id": ids[0], "score": 75, "is_new": True,
                     "posted_at": (now - timedelta(hours=60)).isoformat(),
                     "date_precision": "exact", "main_link": {"source": "A", "url": "https://a.test/1"}},
                    {"job_id": ids[1], "score": 70, "is_new": True,
                     "posted_at": (now - timedelta(hours=3)).isoformat(),
                     "date_precision": "exact", "main_link": {"source": "B", "url": "https://b.test/2"}}],
                    "date_unknown": [], "counts": {"shown": 2, "left_out": []}}}}
    pipeline.history_view(snapshot)
    jobs_now = snapshot["result"]["jobs"]
    assert [card["job_id"] for card in jobs_now["cards"]] == [ids[1]]
    assert jobs_now["counts"]["left_out"] == [{"reason": REASONS["too_old"], "count": 1}]


def test_saved_results_leave_out_jobs_an_earlier_search_showed_whatever_their_date():
    from jobcu import pipeline
    from jobcu.filters import REASONS

    jobs = [group(name, f"Power Electronics Engineer {name}") for name in ("day", "exact")]
    ids, _ = jobstore.remember(jobs, new_search())
    now = datetime.now(UTC)
    with db.connect() as conn:  # shown with scores by the search before, an hour into the window
        conn.execute("UPDATE jobs SET first_seen_at=?1, first_assessed_at=?1",
                     ((now - timedelta(hours=23)).isoformat(),))
    started_day = (now - timedelta(hours=24)).date().isoformat() + "T12:00:00+00:00"
    snapshot = {"started_at": now.isoformat(), "form": {"posted_within_hours": 24}, "result": {
        "jobs": {"cards": [
            {"job_id": ids[0], "score": 70, "is_new": False, "posted_at": started_day,
             "date_precision": "day", "main_link": {"source": "A", "url": "https://a.test/1"}},
            {"job_id": ids[1], "score": 70, "is_new": False,
             "posted_at": (now - timedelta(hours=1)).isoformat(), "date_precision": "exact",
             "main_link": {"source": "B", "url": "https://b.test/2"}}],
            "date_unknown": [], "counts": {"shown": 2, "left_out": []}}}}
    pipeline.history_view(snapshot)
    jobs_now = snapshot["result"]["jobs"]
    # A day spanning the window, or an exact time after it began: the earlier search showed both.
    assert jobs_now["cards"] == []
    assert jobs_now["counts"]["left_out"] == [{"reason": REASONS["shown_before"], "count": 2}]


@pytest.mark.parametrize("title", [
    "Power‑Supply Engineer", "Patient‑Care Nurse", "Early‑Years Teacher"])
def test_legacy_unicode_fingerprint_preserves_marks_without_rewriting_old_keys(title):
    from jobcu.dedupe import normal_title

    old = group("old", title, source="board", kind="job_board", company="Example‑Works Ltd")
    legacy_title = normal_title(title.replace("‑", ""))
    legacy_key = f"job:exampleworks|{legacy_title}|berlin"
    with db.connect() as conn:
        job_id = conn.execute("INSERT INTO jobs (title) VALUES (?)", (title,)).lastrowid
        conn.execute("INSERT INTO job_keys (key, job_id) VALUES (?, ?)", (legacy_key, job_id))
        conn.execute("INSERT INTO job_fingerprints (key, job_id, country) VALUES (?, ?, 'DE')",
                     (legacy_key, job_id))
    jobstore.set_state(job_id, saved=True, applied=True, dismissed=True)
    assert jobstore.find_job_ids([old]) == [job_id]
    ids, _ = jobstore.remember([old], new_search())
    assert ids == [job_id]
    # Once the known copy is remembered, other punctuation variants share its marks.
    spaced = group("new-copy", title.replace("‑", " "), source="another", kind="job_board",
                   company="Example Works Ltd")
    assert jobstore.find_job_ids([spaced]) == [job_id]
    assert jobstore.states([job_id])[job_id] == jobstore.JobState(True, True, True)
    with db.connect() as conn:
        assert conn.execute("SELECT job_id FROM job_keys WHERE key = ?", (legacy_key,)
                            ).fetchone()[0] == job_id


@pytest.mark.parametrize("title", ["Power Electronics Engineer", "Registered Nurse", "Chef"])
def test_new_employer_requisition_inherits_neither_old_marks_nor_old_freshness(title):
    old, fresh = group("example/old", title), group("example/new", title)
    (old_id,), _ = jobstore.remember([old], new_search())
    jobstore.set_state(old_id, saved=True, applied=True, dismissed=True)
    with db.connect() as conn:
        conn.execute("UPDATE jobs SET first_seen_at = ? WHERE id = ?",
                     ((datetime.now(UTC) - timedelta(days=20)).isoformat(), old_id))
    assert jobstore.find_job_ids([fresh]) == [None]
    (new_id,), new = jobstore.remember([fresh], new_search())
    assert new_id != old_id and new == [True]
    assert jobstore.states([new_id]) == {}
    seen = jobstore.first_seen([new_id])
    # The search that remembered it is the one deciding (remember() runs at its end).
    outcome = apply_rules([fresh], [None], started_at=seen[new_id],
                          posted_within_hours=24, job_types=list(JOB_TYPES),
                          exclude_remote=False, countries=["DE"], first_shown=[seen[new_id]])
    assert outcome.kept == [0] and not outcome.left_out
    assert jobstore.states([old_id])[old_id].dismissed
    assert jobstore.find_job_ids([old, fresh]) == [old_id, new_id]


def test_exact_source_id_outranks_an_older_title_match():
    old = group("example/old")
    fresh = group("example/new")
    (old_id,), _ = jobstore.remember([old], new_search())
    (new_id,), _ = jobstore.remember([fresh], new_search())
    assert new_id > old_id
    jobstore.set_state(old_id, dismissed=True)
    jobstore.set_state(new_id, saved=True)
    assert jobstore.find_job_ids([fresh]) == [new_id]
    again, new = jobstore.remember([fresh], new_search())
    assert again == [new_id] and new == [False]
    assert jobstore.states(again)[new_id].saved
    assert not jobstore.states(again)[new_id].dismissed


def test_ambiguous_title_match_cannot_pick_one_of_two_known_requisitions():
    first, second = group("example/first"), group("example/second")
    ids, _ = jobstore.remember([first, second], new_search())
    assert len(set(ids)) == 2
    board = group("board-copy", source="board", kind="job_board")
    assert jobstore.find_job_ids([board]) == [None]
    (board_id,), new = jobstore.remember([board], new_search())
    assert board_id not in ids and new == [True]
    assert jobstore.find_job_ids([first, second, board]) == [*ids, board_id]


def test_unique_cross_source_copy_preserves_marks_and_same_batch_new_status():
    first = group("board-copy", source="board", kind="job_board")
    original = group("example/original")
    first.copies.append(original.main)
    first.source_kinds.update(original.source_kinds)
    ids, new = jobstore.remember([first, original], new_search())
    assert ids[0] == ids[1] and new == [True, True]
    jobstore.set_state(ids[0], saved=True, dismissed=True)
    another = group("aggregator-copy", source="aggregator", kind="aggregator")
    assert jobstore.find_job_ids([another]) == [ids[0]]
    again, flags = jobstore.remember([another], new_search())
    assert again == [ids[0]] and flags == [False]
    assert jobstore.states(again)[ids[0]].saved and jobstore.states(again)[ids[0]].dismissed


def test_memory_cannot_join_current_groups_that_full_evidence_kept_separate():
    from jobcu.dedupe import group_duplicates

    first = group("oncology", title="Registered Nurse", source="a", kind="job_board")
    second = group("community", title="Registered Nurse", source="b", kind="job_board")
    first.main.description = (
        "Provide hospital oncology care for patients receiving chemotherapy. " * 20)
    second.main.description = (
        "Visit families at home and provide community public health support. " * 20)
    first.main.description_is_complete = second.main.description_is_complete = True
    groups = group_duplicates([first.main, second.main], {"a": "job_board", "b": "job_board"})
    assert len(groups) == 2
    ids, new = jobstore.remember(groups, new_search())
    assert len(set(ids)) == 2 and new == [True, True]
    jobstore.set_state(ids[0], dismissed=True)
    assert not jobstore.states([ids[1]])
    assert jobstore.find_job_ids(groups) == ids


def test_an_unknown_current_group_cannot_inherit_a_known_sibling_names_mark():
    first = group("old", source="board", kind="job_board")
    second = group("new", source="board", kind="job_board")
    (old_id,), _ = jobstore.remember([first], new_search())
    jobstore.set_state(old_id, dismissed=True)
    assert jobstore.find_job_ids([first, second]) == [old_id, None]
    ids, _ = jobstore.remember([first, second], new_search())
    assert ids[0] == old_id and ids[1] != old_id


def test_batch_name_ambiguity_keeps_proven_countries_distinct_without_losing_unique_copies():
    first = group("old-de", source="a", kind="job_board")
    second = group("old-ie", source="a", kind="job_board", country="IE")
    ids, _ = jobstore.remember([first, second], new_search())
    copies = [group("copy-de", source="b", kind="job_board"),
              group("copy-ie", source="b", kind="job_board", country="IE")]
    assert jobstore.find_job_ids(copies) == ids


def test_new_requisition_cannot_use_an_old_board_copy_to_inherit_old_identity():
    old = group("example/old")
    old.copies.append(group("board-copy", source="board", kind="job_board").main)
    (old_id,), _ = jobstore.remember([old], new_search())
    jobstore.set_state(old_id, dismissed=True)
    fresh = group("example/new")
    fresh.copies.append(old.copies[1])
    assert jobstore.find_job_ids([fresh]) == [None]
    (new_id,), _ = jobstore.remember([fresh], new_search())
    assert new_id != old_id
    assert jobstore.find_job_ids([old, fresh]) == [old_id, new_id]


def test_same_names_in_different_countries_do_not_transfer_marks():
    first = group("de-job", title="Registered Nurse", source="a", kind="job_board")
    second = group("ie-job", title="Registered Nurse", source="b", kind="job_board", country="IE")
    (first_id,), _ = jobstore.remember([first], new_search())
    jobstore.set_state(first_id, dismissed=True)
    assert jobstore.find_job_ids([second]) == [None]
    (second_id,), _ = jobstore.remember([second], new_search())
    assert first_id != second_id
    assert jobstore.find_job_ids([first, second]) == [first_id, second_id]


def test_unknown_country_does_not_rule_out_a_unique_copy():
    first = group("de-job", source="a", kind="job_board")
    second = group("copy", source="b", kind="job_board", country=None)
    (job_id,), _ = jobstore.remember([first], new_search())
    assert jobstore.find_job_ids([second]) == [job_id]


def test_legacy_identity_is_preserved_but_a_new_employer_id_stays_new():
    old = group("example/old")
    search_id = new_search()
    with db.connect() as conn:
        job_id = conn.execute("INSERT INTO jobs (title, first_seen_search_id) VALUES (?, ?)",
                              (old.main.title, search_id)).lastrowid
        conn.executemany("INSERT INTO job_keys (key, job_id) VALUES (?, ?)", [
            ("copy:employer:example/old", job_id),
            ("job:example|power electronics engineer|berlin", job_id)])
        conn.execute("INSERT INTO job_fingerprints (key, job_id) VALUES (?, ?)",
                     ("job:example|power electronics engineer|berlin", job_id))
    jobstore.set_state(job_id, saved=True)
    assert jobstore.find_job_ids([old]) == [job_id]
    assert jobstore.find_job_ids([group("example/new")]) == [None]
    assert jobstore.states([job_id])[job_id].saved
    board = group("copy", source="board", kind="job_board")
    assert jobstore.find_job_ids([board]) == [job_id]


def test_legacy_card_country_prevents_a_known_cross_country_name_match():
    search_id = new_search()
    with db.connect() as conn:
        job_id = conn.execute("INSERT INTO jobs (title, first_seen_search_id) VALUES (?, ?)",
                              ("Registered Nurse", search_id)).lastrowid
        conn.execute("INSERT INTO job_fingerprints (key, job_id) VALUES (?, ?)",
                     ("job:example|registered nurse|berlin", job_id))
    jobstore.save_cards([{"job_id": job_id, "country": "DE"}])
    foreign = group("ie-job", title="Registered Nurse", source="board", kind="job_board",
                    country="IE")
    assert jobstore.find_job_ids([foreign]) == [None]


def test_large_lookup_and_state_reads_fit_lower_sqlite_parameter_limits(monkeypatch):
    groups = [group(f"example/{i}", company=f"Example {i}") for i in range(1000)]
    first = new_search()
    ids, _ = jobstore.remember(groups, first)
    assert len(set(ids)) == len(groups)
    with db.connect() as conn:
        conn.executemany("INSERT INTO job_states (job_id, saved) VALUES (?, 1)",
                         [(i,) for i in ids])
    original = db.connect
    statements = []

    @contextmanager
    def limited(*args, **kwargs):
        with original(*args, **kwargs) as conn:
            conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 64)
            conn.set_trace_callback(statements.append)
            yield conn

    monkeypatch.setattr(db, "connect", limited)
    assert jobstore.find_job_ids(groups[::-1]) == ids[::-1]
    lookups = [s for s in statements
               if s.startswith("SELECT key, job_id FROM job_keys WHERE key IN")]
    assert len(lookups) <= 20  # batch queries, rather than one query for every job
    assert len(jobstore.states([*ids, *ids])) == len(ids)
    assert all(state.saved for state in jobstore.states(ids).values())
    assert len(jobstore.first_seen(ids)) == len(ids)
    again, new = jobstore.remember(groups, new_search())
    assert again == ids and new == [False] * len(groups)


def test_failed_identity_save_rolls_back_new_jobs_and_preserves_old_history():
    (job_id,), _ = jobstore.remember([group("example/old")], new_search())
    jobstore.set_state(job_id, saved=True, applied=True)
    original = {"job_id": job_id, "title": "Fictional Engineer", "score": 91}
    jobstore.save_cards([original])
    with db.connect() as conn:
        conn.execute("""
            CREATE TRIGGER fail_identity BEFORE INSERT ON job_fingerprints
            BEGIN SELECT RAISE(FAIL, 'Simulated identity storage failure'); END;
        """)
    with pytest.raises(sqlite3.IntegrityError, match="Simulated identity storage failure"):
        jobstore.remember([group("example/new")], new_search())
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM job_keys").fetchone()[0] == 1
        assert json.loads(conn.execute("SELECT card_json FROM job_cards").fetchone()[0]) == original
    state = jobstore.states([job_id])[job_id]
    assert state.saved and state.applied


def test_simultaneous_saves_allocate_one_identity_for_the_same_vacancy():
    search_id = new_search()
    start = threading.Barrier(8)
    results, errors = [], []

    def save():
        try:
            start.wait(timeout=10)
            results.append(jobstore.remember([group("example/same")], search_id))
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=save) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)
    assert not any(thread.is_alive() for thread in threads)
    assert not errors and len(results) == 8
    assert len({ids[0] for ids, _ in results}) == 1
    assert all(new == [True] for _, new in results)
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM job_keys").fetchone()[0] == 1


def located(vacancy, title, town, *, source="board", company="Example Power GmbH"):
    return JobGroup([FoundJob(source, vacancy, f"https://jobs.example.test/{vacancy}", title,
                             company=company, location_text=town, country="DE",
                             posted_at=datetime.now(UTC), date_precision="day")],
                    source_kinds={source: "job_board"})


def test_a_specific_title_saved_without_a_town_is_the_same_job_at_a_named_town():
    # Terepco (2026-10-30): saved as "Deutschland", then JSearch's late copy named a town and
    # came back as a new job two weeks after Jobcu first showed it.
    title = "Hardwareentwickler - Leistungselektronik / Schaltnetzteile (m/w/d)"
    (saved,), _ = jobstore.remember([located("a-1", title, "Deutschland")], new_search())
    jobstore.set_state(saved, dismissed=True)
    late = located("jsearch-1", title, "Radeberg", source="jsearch")
    assert jobstore.find_job_ids([late]) == [saved]
    assert jobstore.states([saved])[saved].dismissed  # the earlier mark still applies
    # And the other way round: a town-less copy of a job saved at a town.
    (at_town,), _ = jobstore.remember(
        [located("b-1", "Embedded Hardware Engineer Power Systems", "Dresden")], new_search())
    assert jobstore.find_job_ids([located(
        "b-2", "Embedded Hardware Engineer Power Systems", "Germany", source="other")]) == [
        at_town]


def test_generic_titles_different_towns_and_two_candidates_stay_separate_jobs():
    jobstore.remember([located("g-1", "Hardwareentwickler (m/w/d)", "Deutschland")], new_search())
    # A generic title is used for many vacancies: no match without the same town.
    assert jobstore.find_job_ids([located("g-2", "Hardwareentwickler (m/w/d)", "Ulm")]) == [None]
    # Two different named towns are two vacancies.
    title = "Senior Power Electronics Design Engineer"
    jobstore.remember([located("t-1", title, "Munich")], new_search())
    assert jobstore.find_job_ids([located("t-2", title, "Hamburg", source="x")]) == [None]
    # A town-less copy cannot choose between two known jobs with that title.
    jobstore.remember([located("t-3", title, "Hamburg", source="y")], new_search())
    assert jobstore.find_job_ids([located("t-4", title, "Deutschland", source="z")]) == [None]


def test_a_town_jobcu_found_itself_identifies_a_job_whose_site_named_none_or_another():
    # Search 19: two cards were "new" though earlier searches had shown the same employer's same
    # title in that town. One site wrote only the country, the other a neighbouring town; Jobcu
    # found the real town online, after its memory had been asked.
    shown = group("one", "Hardware Engineer", source="board", kind="job_board")  # in Berlin
    ids, _ = jobstore.remember([shown], new_search())

    nameless = group("two", "Hardware Engineer", source="other", kind="aggregator")
    nameless.main.location_text = "Deutschland"
    assert jobstore.find_job_ids([nameless]) == [None]
    nameless.place_from_web = ["Berlin"]
    assert jobstore.find_job_ids([nameless]) == ids

    neighbour = group("three", "Hardware Engineer", source="other", kind="aggregator")
    neighbour.main.location_text = "Potsdam"
    neighbour.place_from_text = ["Berlin"]
    assert jobstore.find_job_ids([neighbour]) == ids

    several = group("four", "Hardware Engineer", source="other", kind="aggregator")
    several.main.location_text = "Deutschland"
    several.place_from_web = ["Berlin", "Hamburg"]  # no single workplace: nothing to go by
    assert jobstore.find_job_ids([several]) == [None]

    # A job remembered with a found town is found again by a site that names that town.
    found = group("five", "Test Engineer", source="other", kind="aggregator")
    found.main.location_text = "Deutschland"
    found.place_from_web = ["Leipzig"]
    found_ids, _ = jobstore.remember([found], new_search())
    later = group("six", "Test Engineer", source="board", kind="job_board")
    later.main.location_text = "Leipzig"
    assert jobstore.find_job_ids([later]) == found_ids


def test_canonical_posting_url_matches_resraped_copy_with_changed_title_and_company():
    from jobcu.jobidentity import posting_url_key

    assert posting_url_key(
        "https://careers.northwind.example/job/777/ward-nurse?jobDbPVId=111&l=en&utm_source=ai"
    ) == "url:careers.northwind.example/job/777/ward-nurse"
    assert posting_url_key("https://careers.northwind.example/jobs/") is None
    assert posting_url_key("https://www.adzuna.co.uk/jobs/details/12345") is None

    first = group("b1", "Ward Nurse", source="jsearch", kind="aggregator",
                  company="Northwind Clinic Ltd")
    first.link_from_web = "https://careers.northwind.example/job/777/ward-nurse?l=en"
    ids, _ = jobstore.remember([first], new_search())

    later = group("b2", "Acute Care Nurse (Reworded)", source="jsearch", kind="aggregator",
                  company="Wrong Aggregator Name")
    later.link_from_web = (
        "https://www.careers.northwind.example/job/777/ward-nurse/?utm_source=openai&tab=overview"
    )
    assert jobstore.find_job_ids([later]) == ids


def test_saved_cards_direct_url_backfill_and_eligibility_title_suffix_match_memory():
    first = group("c1", "Surgical Nurse (m/w/d)", source="jsearch", kind="aggregator",
                  company="Northwind Health")
    ids, _ = jobstore.remember([first], new_search())
    jobstore.save_cards([{
        "job_id": ids[0],
        "main_link": {
            "source": "Employer's site, found online",
            "url": "https://northwind.wd5.myworkdayjobs.com/Ext/job/Berlin/Nurse_900",
            "direct": True,
        },
    }])
    # Force the one-time backfill to run against the saved card.
    with db.connect(write=True) as conn:
        conn.execute("DELETE FROM repairs_done WHERE name = 'posting_url_keys'")
    by_url = group("c2", "Different Rewritten Title", source="adzuna", kind="aggregator",
                   company="Another Name")
    by_url.link_from_web = "https://northwind.wd5.myworkdayjobs.com/Ext/job/Berlin/Nurse_900/"
    assert jobstore.find_job_ids([by_url]) == ids

    with_suffix = group("c3", "Surgical Nurse (m/w/d) - For Local Resident Only",
                        source="jsearch", kind="aggregator", company="Northwind Health")
    assert jobstore.find_job_ids([with_suffix]) == ids


def test_verifying_a_page_again_with_other_tracking_does_not_create_a_new_job():
    url = "https://careers.example.org/jobs/5683/clinic-manager"
    first = group(url + "?utm_source=feed", "Clinic Manager", source="employer_page")
    first.main.url = first.main.source_job_id
    later = group(url + "/?lang=en", "Clinic Manager", source="employer_page")
    later.main.url = later.main.source_job_id
    ids, _ = jobstore.remember([first], new_search())
    assert jobstore.find_job_ids([later]) == ids
    distinct = group(url + "-2", "Clinic Manager", source="employer_page")
    distinct.main.url = distinct.main.source_job_id
    assert jobstore.find_job_ids([distinct]) == [None]


def test_an_employer_listing_is_remembered_for_a_later_reworded_board_copy():
    first = group("req-a", "Clinic Manager")
    first.main.url = "https://careers.example.org/opening/5683"
    ids, _ = jobstore.remember([first], new_search())
    later = group("b2", "Office Coordinator", source="board", kind="job_board", company="Agency")
    later.link_from_web = first.main.url + "?utm_medium=news"
    assert jobstore.find_job_ids([later]) == ids
    later.main.country = "SE"
    assert jobstore.find_job_ids([later]) == [None]

    # A real requisition ID has priority even if the employer reused the old address.
    another = group("req-b", "Clinic Manager")
    another.main.url = first.main.url
    assert jobstore.find_job_ids([another]) == [None]


def test_shared_employer_landing_pages_cannot_transfer_job_marks():
    first = group("req-a", "Veterinary Nurse")
    first.main.url = "https://team2025.example.org/open-roles?utm_source=campaign888"
    jobstore.remember([first], new_search())
    later = group("b2", "Dental Nurse", source="board", kind="job_board")
    later.link_from_web = "https://team2025.example.org/open-roles"
    assert jobstore.find_job_ids([later]) == [None]


@pytest.mark.parametrize("with_older_card", [False, True])
def test_preliminary_cards_keep_separate_scores_links_and_sections(with_older_card):
    from jobcu import search_api

    now = datetime.now(UTC)

    def preview(number, *, dated=True):
        return {
            "job_id": 0, "title": "Clinic Coordinator", "score": 90 - number, "is_new": True,
            "main_link": {"source": "Board", "url": f"https://careers.example/job/{number}"},
            "also_on": [], "posted_at": now.isoformat() if dated else None,
            "date_precision": "exact" if dated else "unknown",
        }

    jobs = {"preliminary": True, "cards": [preview(1), preview(2)],
            "date_unknown": [preview(3, dated=False)], "location_unchecked": [preview(4)],
            "hidden": [], "counts": {"shown": 4}, "new_count": 4}
    if with_older_card:
        # Force the history pass to rebuild the lists, including their counts.
        jobs["cards"].append({**preview(5), "posted_at": (now - timedelta(days=5)).isoformat()})
        jobs["counts"]["shown"] += 1
        jobs["new_count"] += 1
    snapshot = {"id": 5, "status": "running", "started_at": now.isoformat(),
                "form": {"posted_within_hours": 24}, "result": {"jobs": jobs}}
    for _ in range(2):  # polling must keep the same score and links every time
        view = search_api._view(snapshot, latest=True)["result"]["jobs"]
        assert [c["score"] for c in view["cards"]] == [89, 88]
        assert [c["score"] for c in view["date_unknown"]] == [87]
        assert [c["score"] for c in view["location_unchecked"]] == [86]
        assert view["counts"]["shown"] == view["new_count"] == 4
        assert not view["counts"].get("historical_copies_combined")
        for number, card in enumerate(view["cards"] + view["date_unknown"]
                                      + view["location_unchecked"], start=1):
            assert card["job_id"] == 0 and not card["also_on"]
            assert card["main_link"]["url"].endswith(f"/{number}")
