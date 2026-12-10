"""Only qualifying workplaces enter scoring; all evidence here is fictional and offline."""

from copy import deepcopy
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from test_search import PROFILE

from jobcu import db, pipeline, pool, search, travel
from jobcu.dedupe import JobGroup
from jobcu.location import Anchor, Condition, LocationPlan, TownRef
from jobcu.places import Town
from jobcu.settings import SearchForm, Settings
from jobcu.sources.base import FoundJob


@pytest.mark.parametrize("title", ["Power Electronics Engineer", "Nurse", "Primary Teacher"])
@pytest.mark.parametrize("rule", ["0.3%", "1%", "top five"])
def test_custom_city_rules_gate_scoring_without_dropping_unresolved_jobs(monkeypatch, title, rule):
    now = datetime.now(UTC)
    city = Town("Fictional Major City", "DE", 50, 9, 2_000_000)
    anchor = (Anchor(description=rule, named=[TownRef(name=city.name, country="DE")])
              if rule == "top five" else Anchor(description=rule,
                    min_share_of_country=.003 if rule == "0.3%" else .01))
    condition = Condition(text=f"Within 50 minutes of {rule} cities", understood_as=rule,
                          status="applied", kind="near", max_minutes=50, anchor=anchor)
    plan = LocationPlan(text=rule, understood_as=rule, countries=["DE"], places=[],
                        conditions=[condition], not_checked_yet=[],
                        outside_supported_area=[], broad=False)
    groups = [JobGroup([FoundJob("fictional", str(i), f"https://jobs.example.test/{i}", title,
              company=f"Example {i}", location_text="Independent Village", country="DE",
              latitude=50, longitude=8.9, posted_at=now, date_precision="exact",
              description="Full fictional vacancy evidence.", description_is_complete=True)])
              for i in range(3)]
    jobs = [pool.PoolJob(g, unrelated=False) for g in groups]
    with db.connect() as conn:
        run_id = conn.execute("INSERT INTO searches (status, form_json) "
                              "VALUES ('running', '{}')").lastrowid
    saved_pool = pool.Pool(run_id, jobs, PROFILE, different_jobs=3)
    run = search.SearchRun(run_id, SearchForm(), now.isoformat())
    scored = []

    class Meter:
        def __init__(self, *args, **kwargs):
            pass

        def measure(self, conditions, measured_groups, indexes):
            assert conditions[0].anchor == anchor  # consume this user's interpreted rule
            for i in indexes:
                condition.travel[travel.job_key(measured_groups[i])] = {
                    "minutes": {city.name: 30 if i == 0 else 75} if i != 2 else {},
                    "by": travel.MAPS, "unchecked": i == 2}

    def score(client, profile, location, scoring_groups, indexes, **kwargs):
        scored.extend(indexes)
        return {i: {"score": 75, "parts": {}, "required_languages": [], "reasons": []}
                for i in indexes}

    monkeypatch.setattr(travel, "TravelMeter", Meter)
    monkeypatch.setattr(travel, "anchor_towns", lambda a, country: [city])
    monkeypatch.setattr(search.scoring, "score_groups", score)
    client = SimpleNamespace(web_research_unavailable_reason=lambda: "Offline test")
    search._decide(run, client, {}, None, Settings(), plan, saved_pool,
                   pipeline.Collected([], [], {}), [], lambda: None)
    # The proven failure is not scored; the unknown is scored for its own fit but stays pending.
    assert scored == [0, 2]
    result = run.result["jobs"]
    assert len(result["cards"]) == len(result["location_unchecked"]) == 1
    pending = result["location_unchecked"][0]
    assert pending["score"] == 75 and pending["location_pending"]
    assert any(check["status"] == "unclear" for check in pending["location_checks"])
    assert result["counts"]["location_unchecked"] == 1
    assert len(result["ruled_out_by_conditions"]) == 1
    assert len(pool.load(run_id).jobs) == 3  # retry/edit can still recover every candidate

    # Resolving evidence on the same retained pool makes it a match without scoring it again.
    saved_pool.jobs[2].group.copies[0].longitude = 8.91
    old_measure = Meter.measure

    def resolved(self, conditions, measured_groups, indexes):
        old_measure(self, conditions, measured_groups, indexes)
        condition.travel[travel.job_key(groups[2])] = {
            "minutes": {city.name: 25}, "by": travel.MAPS}

    monkeypatch.setattr(Meter, "measure", resolved)
    search._decide(run, client, {}, None, Settings(), plan, saved_pool,
                   pipeline.Collected([], [], {}), [], lambda: None)
    assert scored == [0, 2]
    assert not run.result["jobs"]["location_unchecked"]
    assert len(run.result["jobs"]["cards"]) == 2


def test_unread_or_disabled_conditions_do_not_silently_bypass_or_keep_the_gate():
    job = JobGroup([FoundJob("fictional", "1", "https://jobs.example.test/1", "Nurse")])
    condition = Condition(text="A custom condition", understood_as="A custom condition",
                          status="not_checked", kind="could_not_check")
    plan = LocationPlan(text="Custom location", understood_as="…", countries=["DE"], places=[],
                        conditions=[condition],
                        not_checked_yet=[], outside_supported_area=[], broad=False)
    assert pipeline.unchecked_location_conditions(job, plan)
    condition.switched_off = True
    assert not pipeline.unchecked_location_conditions(job, plan)
    plan.not_checked_yet = ["An uninterpreted location condition"]
    assert pipeline.unchecked_location_conditions(job, plan)


def test_saved_score_with_unknown_location_is_only_reclassified_in_the_response():
    saved = {"result": {"location": {"conditions": [
        {"kind": "near", "status": "applied", "switched_off": False}]}, "jobs": {
        "cards": [{"job_id": 1, "score": 88, "parts": {"role_and_skills": 36},
                   "location_checks": [{"status": "unclear"}]}], "date_unknown": [],
        "counts": {"shown": 1}}}}
    shown = deepcopy(saved)
    pipeline.location_gate_view(shown)
    pipeline.location_gate_view(shown)  # polling must be idempotent
    assert not shown["result"]["jobs"]["cards"]
    pending = shown["result"]["jobs"]["location_unchecked"]
    assert len(pending) == 1 and pending[0]["score"] == 88 and pending[0]["location_pending"]
    assert saved["result"]["jobs"]["cards"][0]["score"] == 88


@pytest.mark.parametrize("title", ["Power Electronics Engineer", "Ward Nurse", "Primary Teacher"])
def test_contradicting_workplaces_are_scored_but_use_no_research_or_routes(monkeypatch, title):
    now = datetime.now(UTC)
    condition = Condition(text="Near Berlin", understood_as="Within 50 minutes of Berlin",
                          status="applied", kind="near", max_minutes=50,
                          anchor=Anchor(description="Berlin",
                                        named=[TownRef(name="Berlin", country="DE")]))
    plan = LocationPlan(text="Near Berlin", understood_as="Near Berlin", countries=["DE"],
                        places=[], conditions=[condition], not_checked_yet=[],
                        outside_supported_area=[], broad=False)
    group = JobGroup([FoundJob("fictional", "1", "https://jobs.example.test/1", title,
                     company="Fictional Employer", location_text="Berlin", country="DE",
                     latitude=52.52, longitude=13.405, description="Workplace: Munich",
                     posted_at=now, date_precision="exact", description_is_complete=True)],
                     place_from_text=["Munich"])
    with db.connect() as conn:
        run_id = conn.execute("INSERT INTO searches (status, form_json) "
                              "VALUES ('running', '{}')").lastrowid
    saved_pool = pool.Pool(run_id, [pool.PoolJob(group, unrelated=False)], PROFILE)
    run = search.SearchRun(run_id, SearchForm(), now.isoformat())

    def forbidden(*args, **kwargs):
        pytest.fail("Conflicting workplace used a research or route request")

    scored = []

    def score_groups(client, profile, plan, groups, indexes, **kwargs):
        scored.extend(groups[i].main.title for i in indexes)
        return {}

    # Scoring reads the ad, not a guessed place: the job is ranked while it waits (search 22
    # left 17 jobs with several or contradicting workplaces unscored).
    monkeypatch.setattr(search.scoring, "score_groups", score_groups)
    monkeypatch.setattr(search.jobplace, "find_online", forbidden)
    monkeypatch.setattr(travel.TravelMeter, "_minutes", forbidden)
    client = SimpleNamespace(web_research_unavailable_reason=lambda: None)
    search._decide(run, client, {}, None, Settings(), plan, saved_pool,
                   pipeline.Collected([], [], {}), [], lambda: None)
    pending = run.result["jobs"]["location_unchecked"]
    assert scored == [title] and len(pending) == 1
    assert any("different workplaces" in c["label"] for c in pending[0]["location_checks"])
    assert not run.result["jobs"]["cards"]
    assert condition.travel == {} and travel.job_point(group) is None


@pytest.mark.parametrize("title", ["Power Electronics Engineer", "Ward Nurse", "Physics Teacher"])
def test_saved_requirement_retry_runs_only_after_current_location_admission(monkeypatch, title):
    from test_recheck import PERSON, check, saved

    now = datetime.now(UTC)
    city = Town("Fictional Major City", "DE", 50, 9, 2_000_000)
    condition = Condition(text="Near a major city", understood_as="Within 50 minutes",
                          status="applied", kind="near", max_minutes=50,
                          anchor=Anchor(description="a large city", min_share_of_country=.003))
    plan = LocationPlan(text="Near a city", understood_as="Near a city", countries=["DE"],
                        places=[], conditions=[condition], not_checked_yet=[],
                        outside_supported_area=[], broad=False)
    jobs = [saved([check("unclear")]) for _ in range(3)]
    for i, job in enumerate(jobs):
        copy = job.group.copies[0]
        copy.source_job_id = str(i)
        copy.company = f"Fictional Employer {i}"  # three jobs, not one ad three times
        copy.title, copy.location_text = title, "Fictional Village"
        copy.latitude, copy.longitude = 50, 8.9
        copy.posted_at, copy.date_precision = now, "exact"
    with db.connect() as conn:
        run_id = conn.execute("INSERT INTO searches (status, form_json) "
                              "VALUES ('running', '{}')").lastrowid
    kept = pool.Pool(run_id, jobs, PERSON.model_dump())
    run = search.SearchRun(run_id, SearchForm(), now.isoformat())
    run.steps.append(search.Step("requirements", "Rechecking requirements"))
    compared = []

    class Meter:
        def __init__(self, *args, **kwargs):
            pass

        def measure(self, conditions, groups, indexes):
            for i in indexes:
                condition.travel[travel.job_key(groups[i])] = {
                    "minutes": {city.name: 30 if i == 0 else 75} if i != 2 else {},
                    "by": travel.MAPS, "unchecked": i == 2}

    def compare(client, job, profile):
        assert travel.answer(condition, job.group) == "yes"
        compared.append(job.group.main.source_job_id)
        return True

    monkeypatch.setattr(travel, "TravelMeter", Meter)
    monkeypatch.setattr(travel, "anchor_towns", lambda *args: [city])
    monkeypatch.setattr(search, "_checkpoint", lambda *args: None)
    monkeypatch.setattr("jobcu.recheck.compare", compare)
    monkeypatch.setattr(search.scoring, "score_groups", lambda *args, **kw: pytest.fail(
        "The existing assessment must be reused"))
    client = SimpleNamespace(parallel_requests=1,
                             web_research_unavailable_reason=lambda: "Offline test")
    search._decide(run, client, {}, None, Settings(), plan, kept,
                   pipeline.Collected([], [], {}), [], lambda: None, retry_requirements=True)
    assert compared == ["0"]  # not the failed or unchecked location, even on explicit retry
    assert len(run.result["jobs"]["location_unchecked"]) == 1


def test_job_preferences_in_location_box_never_trap_cards_as_location_unchecked():
    from jobcu.location import ConditionEdit, apply_edits

    about_job = Condition(text="no agencies", understood_as="No staffing agencies",
                          status="not_checked", kind="about_job")
    plan = LocationPlan(text="Germany, no agencies", understood_as="Germany", countries=["DE"],
                        places=[], conditions=[about_job], not_checked_yet=[],
                        outside_supported_area=[], broad=False)
    job = JobGroup([FoundJob("fictional", "1", "https://jobs.example.test/1", "Nurse",
                             location_text="Hamburg", country="DE")])
    assert pipeline.unchecked_location_conditions(job, plan) == []

    # Editing conditions keeps about_job out of not_checked_yet.
    edited = apply_edits(SimpleNamespace(), plan, [ConditionEdit(original=0, text="no agencies",
                                                                 use=True)])
    assert edited.not_checked_yet == []

    # Legacy saved searches that stored about_job texts in not_checked_yet still pass the gate.
    legacy = plan.model_copy(update={"not_checked_yet": ["no agencies"]})
    assert pipeline.unchecked_location_conditions(job, legacy) == []


def test_saved_cards_trapped_only_by_about_job_notes_return_to_results_on_view():
    saved = {
        "result": {
            "location": {
                "conditions": [{"text": "no agencies", "understood_as": "No staffing agencies",
                                "kind": "about_job", "status": "not_checked",
                                "switched_off": False}],
                "not_checked_yet": ["no agencies"],
            },
            "jobs": {
                "cards": [],
                "date_unknown": [],
                "location_unchecked": [
                    {"job_id": 1, "score": 82, "date_known": True, "location_pending": True,
                     "location_checks": [
                         {"label": "In Germany", "status": "verified"},
                         {"label": "no agencies", "status": "unclear"}]},
                    {"job_id": 2, "score": 74, "date_known": False, "location_pending": True,
                     "location_checks": [
                         {"label": "In Germany", "status": "verified"},
                         {"label": "no agencies", "status": "unclear"}]},
                    {"job_id": 3, "score": 68, "date_known": True, "location_pending": True,
                     "location_checks": [
                         {"label": "Location unclear", "status": "unclear"},
                         {"label": "no agencies", "status": "unclear"}]},
                ],
                "counts": {"shown": 3, "location_unchecked": 3},
            },
        }
    }
    shown = deepcopy(saved)
    pipeline.location_gate_view(shown)
    after_first = deepcopy(shown)
    pipeline.location_gate_view(shown)  # polling must remain idempotent
    assert shown == after_first
    assert shown["result"]["location"]["not_checked_yet"] == []
    # Without any active place conditions, even a card with missing country returns to Results.
    assert [c["job_id"] for c in shown["result"]["jobs"]["cards"]] == [1, 3]
    assert all(not c["location_pending"] for c in shown["result"]["jobs"]["cards"])
    assert [c["job_id"] for c in shown["result"]["jobs"]["date_unknown"]] == [2]
    assert shown["result"]["jobs"]["location_unchecked"] == []
    assert shown["result"]["jobs"]["counts"]["location_unchecked"] == 0
    assert saved["result"]["jobs"]["counts"]["location_unchecked"] == 3  # original untouched

    # When a real place condition IS active, a card with an unclear place check stays pending.
    with_hard = deepcopy(saved)
    with_hard["result"]["location"]["conditions"].append(
        {"text": "big cities", "understood_as": "Towns with at least 100,000 people",
         "kind": "town_size", "status": "applied", "switched_off": False}
    )
    pipeline.location_gate_view(with_hard)
    assert [c["job_id"] for c in with_hard["result"]["jobs"]["cards"]] == [1]
    assert [c["job_id"] for c in with_hard["result"]["jobs"]["location_unchecked"]] == [3]


def test_explicit_no_location_preference_phrases_are_ignored_not_treated_as_errors():
    from jobcu.location import (
        check_conditions,
        interpret_location,
        is_no_location_preference,
    )

    for phrase in (
        "no preference",
        "No location preference",
        "no specific city preferences",
        "anywhere in Germany",
        "any city in the Netherlands",
        "doesn't matter where",
        "open to any location",
        "egal wo",
    ):
        assert is_no_location_preference(phrase), phrase

    for real_condition in (
        "anywhere within 50 km of Munich",
        "any city with at least 100,000 people",
        "no cities with far-right above average",
        "no agencies",
        "avoid small towns under 20,000 inhabitants",
        "not near London",
    ):
        assert not is_no_location_preference(real_condition), real_condition

    # Checking a pure no-preference phrase makes no AI call and creates no unchecked blocker.
    class NoAICall:
        def generate(self, *args, **kwargs):
            raise AssertionError("No AI call should run for a no-preference phrase")

    assert check_conditions(NoAICall(), ["no city preference", "anywhere in Germany"], ["DE"]) == []

    # An empty location box produces zero conditions and never traps cards.
    empty = interpret_location(NoAICall(), "")
    assert empty.conditions == [] and empty.not_checked_yet == []
    job = JobGroup([FoundJob("fictional", "9", "https://jobs.example.test/9", "Technician",
                             location_text=None, country=None)])
    assert pipeline.unchecked_location_conditions(job, empty) == []
