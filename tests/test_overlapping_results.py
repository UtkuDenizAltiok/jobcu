"""Overlapping windows keep eligible cards in view without another scoring run."""

import json
from datetime import UTC, datetime, timedelta

from jobcu import db, jobstore, search_api
from jobcu.dedupe import JobGroup
from jobcu.sources.base import FoundJob

NOW = datetime.now(UTC).replace(microsecond=0)


def snapshot(when, hours, *, area="GB", role="Baker"):
    form = {"posted_within_hours": hours, "job_types": ["fixed_term"], "location_text": area,
            "about_you": "", "exclude_remote": False}
    with db.connect(write=True) as conn:
        ident = conn.execute("INSERT INTO searches (started_at, status, form_json) "
                             "VALUES (?, 'running', ?)", (when.isoformat(), json.dumps(form))
                             ).lastrowid
    jobs = {"cards": [], "date_unknown": [], "hidden": [], "location_unchecked": [],
            "ruled_out_by_conditions": [], "new_count": 0, "counts": {"shown": 0}}
    return {"id": ident, "started_at": when.isoformat(), "status": "finished", "form": form,
            "result": {"profile": {"field": role}, "location": {"countries": [area],
                       "conditions": [{"kind": "near", "max_minutes": 20,
                                       "travel": {str(ident): {"minutes": {}}}}]},
                       "jobs": jobs}}


def card(old, key, age=30, **fields):
    title = f"Baker {key}"
    url = f"https://careers.example.org/jobs/{10000 + key}"
    job = FoundJob(source="example", source_job_id=str(key), url=url, title=title,
                   company=f"Example {key}", country="GB", location_text="Bath")
    ids, _ = jobstore.remember([JobGroup([job])], old["id"])
    return {"job_id": ids[0], "title": title, "company": job.company, "country": "GB",
            "posted_at": (NOW - timedelta(hours=age)).isoformat(), "date_precision": "exact",
            "state": {}, "main_link": {"url": url, "source": "Example"}, "also_on": [],
            "location_checks": [], "score": 74, "is_new": True, **fields}


def save(s, *cards, pending=()):
    s["result"]["jobs"].update(cards=list(cards), location_unchecked=list(pending))
    jobstore.finish_search(s["id"], "finished", json.dumps(s))


def view(s):
    return search_api._view(s, latest=True)["result"]["jobs"]


def test_a_longer_window_keeps_yesterdays_matches_even_if_the_source_drops_them():
    old = snapshot(NOW - timedelta(hours=24), 24)
    keep = card(old, 1)
    jobstore.set_state(keep["job_id"], saved=True)
    save(old, keep, card(old, 2, 49), card(old, 3, 48),
         card(old, 4, posted_at=None, date_precision="unknown"),
         card(old, 5, closes_at=(NOW - timedelta(hours=1)).isoformat()),
         card(old, 6, age=-1), pending=[card(old, 7, location_pending=True)])
    current = snapshot(NOW, 48)
    original = jobstore.results_of(old["id"])
    jobs = view(current)
    assert {c["title"] for c in jobs["cards"]} == {"Baker 1", "Baker 3"}
    assert all(c["earlier_search"] == old["id"] and not c["is_new"] for c in jobs["cards"])
    assert next(c for c in jobs["cards"] if c["title"] == "Baker 1")["state"]["saved"]
    assert [c["title"] for c in jobs["location_unchecked"]] == ["Baker 7"]
    assert jobs["new_count"] == 0 and jobs["counts"]["shown"] == 3
    assert jobs["counts"]["from_earlier"] == 3
    assert jobstore.results_of(old["id"]) == original


def test_newer_results_rejections_and_hidden_jobs_win_over_older_matches():
    old = snapshot(NOW - timedelta(hours=24), 24)
    cards = [card(old, i) for i in range(6)]
    save(old, *cards)
    jobstore.set_state(cards[1]["job_id"], dismissed=True)
    current = snapshot(NOW, 48)
    j = current["result"]["jobs"]
    j["cards"] = [{**cards[0], "score": 52, "is_new": False}]
    j["location_unchecked"] = [{**cards[2], "location_pending": True, "is_new": False}]
    j["ruled_out_by_conditions"] = [{**cards[3], "job_id": 0}]
    j["excluded_job_ids"] = [cards[4]["job_id"]]
    result = view(current)
    assert [(c["title"], c["score"]) for c in result["cards"]] == [
        ("Baker 5", 74), ("Baker 0", 52)]
    assert len(result["location_unchecked"]) == 1


def test_the_newest_compatible_assessment_wins_and_the_badge_survives_a_repost():
    old = snapshot(NOW - timedelta(hours=28), 24)
    c = card(old, 1, reposted=True)
    save(old, c)
    newer = snapshot(NOW - timedelta(hours=22), 24)
    save(newer, {**c, "score": 61})
    different = snapshot(NOW - timedelta(hours=12), 24, role="Pilot")
    save(different, card(different, 2, 16))
    current = snapshot(NOW, 48)
    only, = view(current)["cards"]
    assert only["reposted"] and only["score"] == 61 and only["earlier_search"] == newer["id"]


def test_location_edits_or_a_shorter_interval_never_restore_unsuitable_jobs():
    old = snapshot(NOW - timedelta(hours=20), 24)
    save(old, card(old, 1))
    assert view(snapshot(NOW, 24))["cards"] == []
    edited = snapshot(NOW, 48)
    edited["result"]["location"]["conditions"][0]["max_minutes"] = 5
    assert view(edited)["cards"] == []
    assert view(snapshot(NOW, 48, area="IE"))["cards"] == []


def test_day_precision_keeps_the_boundary_visible_with_a_warning():
    old = snapshot(NOW - timedelta(hours=20), 48)
    save(old, card(old, 1, age=48, date_precision="day"))
    c, = view(snapshot(NOW, 48))["cards"]
    assert c["window_time_uncertain"]


def test_a_genuine_new_employer_publication_can_be_reconsidered_without_a_weekly_delay():
    from jobcu import filters, search

    old = snapshot(NOW - timedelta(hours=25), 24)
    saved = card(old, 1, score=37)
    ident = saved["job_id"]
    jobstore.save_cards([saved])
    when = NOW - timedelta(hours=25)
    ad = FoundJob(source="vacancies", source_job_id="new", url="https://example.org/jobs/200",
                  title="Baker", company="Example", country="GB",
                  posted_at=NOW - timedelta(hours=4),
                  date_precision="exact")
    group = JobGroup([ad], source_kinds={"vacancies": "employer"})

    def picked():
        outcome = filters.apply_rules([group], [None], started_at=NOW, posted_within_hours=48,
                                      job_types=[], countries=["GB"], exclude_remote=False,
                                      first_shown=[when], last_shown=[when])
        return search._reposts_to_assess([group], outcome.reposted, [ident], [None], [when], NOW)

    assert picked() == {0: when.isoformat()}
    group.source_kinds["vacancies"] = "aggregator"
    assert picked() == {}
    group.source_kinds["vacancies"] = "employer"
    ad.posted_at = NOW + timedelta(hours=2)
    assert picked() == {}
    ad.posted_at = NOW - timedelta(hours=27)
    assert picked() == {}


def test_a_closed_vacancy_and_an_excluded_route_cannot_return_from_an_earlier_search():
    from jobcu import vacancy_evidence

    old = snapshot(NOW - timedelta(hours=20), 24)
    closed = card(old, 1)
    dead = card(old, 2, main_link={"url": "https://www.cv-library.co.uk/job/55555555"})
    keep = card(old, 3)
    save(old, closed, dead, keep)
    vacancy_evidence.record(closed["job_id"], "closed", closed["main_link"]["url"], "Closed")
    result = view(snapshot(NOW, 48))
    assert [c["job_id"] for c in result["cards"]] == [keep["job_id"]]


def test_an_unfinished_preview_does_not_mix_in_prior_results():
    old = snapshot(NOW - timedelta(hours=20), 24)
    save(old, card(old, 1))
    current = snapshot(NOW, 48)
    current["status"] = "running"
    assert not view(current)["cards"]
