"""One defensible assessment for a confirmed vacancy across every results view."""

from copy import deepcopy
from itertools import permutations

import pytest

from jobcu import assessments, pipeline


def card(i, *, location=8, summary=False, pending=False, **kwargs):
    parts = dict(role_and_skills=32, seniority=16, hard_requirements=12, languages=15,
                 location_and_preferences=location)
    return {"job_id": i, "summary_only": summary, "country": "GB", "location": "Bath",
            "location_pending": pending, "parts": parts, "limits": [], "deductions": [],
            "score": sum(parts.values()), "is_new": False, "reasons": [f"From {i}"],
            "main_link": {"url": f"https://jobs.example.test/jobs/{i}"}, "also_on": [],
            **kwargs}


@pytest.mark.parametrize("full_points,short_points", [(8, 7), (6, 9)])
def test_the_complete_assessment_wins_in_both_orders_without_cherry_picking_points(
        full_points, short_points):
    full, short = card(2, location=full_points), card(1, location=short_points, summary=True)
    old = deepcopy([full, short])
    for copies in permutations([full, short]):
        picked, result = assessments.combine(list(copies), 1)
        assert copies[picked] is full
        assert result["job_id"] == 1
        assert result["score"] == full["score"]
        assert result["reasons"] == full["reasons"]
        assert result["parts"] == full["parts"]
        assert result["also_on"] == [short["main_link"]]
        assert "full ad" in result["score_notes"][-1]
    assert [full, short] == old


def test_a_validated_score_survives_an_unscored_duplicate_without_promoting_a_waiting_job():
    checked = card(1)
    unscored = {**card(2), "score": None, "parts": None}
    assert assessments.combine([unscored, checked], 2)[1]["score"] == checked["score"]
    waiting = card(3, pending=True)
    assert assessments.combine([waiting, checked], 3)[1]["job_id"] == 3
    assert assessments.combine([waiting, checked], 3)[1]["reasons"] == ["From 1"]
    assert assessments.combine([waiting, unscored], 3)[1]["score"] is None


def test_a_conflicting_restriction_or_country_cannot_be_erased_by_a_full_ad():
    a, b = card(1), card(2, summary=True)
    b.update(score=45, limits=[{"at": 45, "why": "Specific licence required"}])
    assert assessments.combine([a, b], 1)[1]["score"] is None
    b = {**card(2), "country": "DE"}
    assert assessments.combine([a, b], 1)[1]["score"] is None


def test_the_same_decision_repeated_across_copies_wins_over_a_higher_outlier():
    copies = [card(1, location=10), card(2, location=6), card(3, location=6)]
    for order in permutations(copies):
        _, result = assessments.combine(list(order), 1)
        assert result["score"] == copies[1]["score"]
        assert len(result["also_on"]) == 2


def test_arithmetic_repair_requires_complete_valid_parts_limits_and_deductions():
    a = card(1)
    a.update(score=99, limits=[{"at": 68, "why": "Qualification"}],
             deductions=[{"points": 3, "why": "Condition"}])
    repaired = assessments.checked(a)
    assert repaired["score"] == 65 and a["score"] == 99
    assert assessments.checked(repaired) == repaired
    for invalid in [{"limits": [{"at": -1}]}, {"deductions": [{"points": False}]},
                    {"parts": {**a["parts"], "languages": 20}}]:
        assert assessments.total({**a, **invalid}) is None
    assert assessments.checked({**a, "score": None, "parts": None})["score"] is None


def test_legacy_or_forged_incomplete_cards_cannot_resolve_a_disagreement():
    a, b = card(1), card(2, location=7)
    a["parts"], b["parts"] = {}, {}
    assert assessments.combine([a, b], 1)[1]["score"] is None


def test_live_and_preview_combine_confirmed_links_but_keep_temporary_ids_separate():
    copies = [card(1, location=9, summary=True), card(1, location=6), card(0), card(0)]
    copies[0]["main_link"]["url"] += "-board"
    kept, results = assessments.combine_current([10, 11, 12, 13], copies)
    assert kept == [11, 12, 13] and [c["job_id"] for c in results] == [1, 0, 0]
    assert results[0]["also_on"] == [copies[0]["main_link"]]


def test_an_alias_on_a_higher_scoring_summary_does_not_change_the_saved_full_assessment(
        monkeypatch):
    monkeypatch.setattr(pipeline.jobstore, "canonical_ids", lambda ids: {i: 1 for i in ids})
    monkeypatch.setattr(pipeline.jobstore, "first_assessed", lambda ids: {})
    cards = [card(1, location=8, summary=True), card(2, location=7)]
    jobs = {"cards": cards, "location_unchecked": [], "counts": {}}
    pipeline.history_view({"result": {"jobs": jobs}})
    result, = jobs["cards"]
    assert result["job_id"] == 1 and result["score"] == cards[1]["score"]
    assert len(result["also_on"]) == 1 and result["reasons"] == ["From 2"]


def test_saved_and_marked_copies_choose_the_same_assessment_until_a_later_search():
    from jobcu import db, jobstore

    with db.connect(write=True) as conn:
        conn.execute("INSERT INTO searches(id,started_at,status,form_json) "
                     "VALUES(1,'2026-01-01','finished','{}')")
        for k in (1, 2):
            conn.execute("INSERT INTO jobs(id,title) VALUES(?, 'Fictional role')", (k,))
        conn.execute("INSERT INTO job_aliases VALUES(2,1)")
    full, short = card(1, location=6), card(2, location=9, summary=True)
    jobstore.save_cards([short, full])
    jobstore.set_state(2, saved=True)
    assert jobstore.marked_cards("saved")[0]["score"] == full["score"]
    assert jobstore.saved_cards([2])[2]["score"] == full["score"]
    with db.connect(write=True) as conn:
        conn.execute("UPDATE job_cards SET updated_at='2026-01-01' WHERE job_id=1")
        conn.execute("INSERT INTO searches(id,started_at,status,form_json) "
                     "VALUES(2,'2026-01-02','finished','{}')")
        conn.execute("UPDATE job_cards SET updated_at='2026-01-02' WHERE job_id=2")
    assert jobstore.saved_cards([1])[1]["score"] == short["score"]
    assert jobstore.marked_cards("saved")[0]["score"] == short["score"]
