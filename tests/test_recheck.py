"""Saved fictional evidence recovery must not guess missing verdicts or erase blockers."""

import copy

import pytest
from test_requirements import PROFILE, answer, check

from jobcu import pool, recheck, requirements, scoring, search
from jobcu.ai.base import AIConnectionError
from jobcu.dedupe import JobGroup
from jobcu.pool import PoolJob
from jobcu.settings import SearchForm, Settings
from jobcu.sources.base import FoundJob

AD = ("Applicants must hold active professional registration. Ward care is required. "
      "A specialist licence is required.")
FACT = "Active registration is held."
PERSON = PROFILE.model_copy(update={"summary": FACT + " A specialist licence is not held."})


def saved(checks, *, complete=True):
    group = JobGroup([FoundJob(
        source="fictional", source_job_id="example", url="https://example.test/job",
        title="Ward nurse", company="Fictional Hospital", country="DE",
        description=AD, description_is_complete=complete)])
    result = scoring.finish(answer(checks, hard=15), PERSON, ad_text=AD, complete=complete)
    return PoolJob(group, unrelated=False, scored=result)


class Client:
    def __init__(self, rows=(), failure=False):
        self.rows, self.failure, self.calls, self.notices = rows, failure, [], []

    def generate(self, output, **request):
        assert output is recheck.Comparisons
        self.calls.append(request)
        if self.failure:
            raise AIConnectionError("A fictional connection failed")
        return recheck.Comparisons(checks=self.rows)

    def notify(self, text):
        self.notices.append(text)


def comparison(**changes):
    return recheck.Comparison.model_validate({
        **check("met", profile_words=FACT).model_dump(), "id": "R0", **changes})


def test_grounding_keeps_the_proposal_and_exact_validation_failure():
    original = check("met", ad_words="An invented required qualification", profile_words=FACT)
    grounded = requirements.ground([original], AD, PERSON.model_dump())[0]
    assert grounded["status"] == "unclear" and grounded["proposed_status"] == "met"
    assert grounded["grounding_issues"] == ["ad_quote_unverified"]
    assert requirements.revalidate([grounded], AD, PERSON.model_dump())[0]["status"] == "unclear"


def test_a_retained_verdict_can_recover_after_format_validation_is_fixed_without_ai():
    job = saved([check("unclear", profile_words=FACT)])
    job.scored["evidence"]["requirement_checks"][0].update(
        proposed_status="met", grounding_issues=["ad_quote_unverified"])
    before = dict(job.scored["parts"])
    recheck.refresh_validation(job, PERSON)
    assert job.scored["evidence"]["requirement_checks"][0]["status"] == "met"
    assert job.scored["parts"]["hard_requirements"] == 15
    assert {k: v for k, v in job.scored["parts"].items() if k != "hard_requirements"} == {
        k: v for k, v in before.items() if k != "hard_requirements"}
    assert not recheck.needs_comparison(job)


def test_legacy_unknown_cannot_be_restored_from_high_points_or_valid_quotes():
    job = saved([check("unclear", profile_words=FACT)])
    for row in job.scored["evidence"]["requirement_checks"]:
        row.pop("proposed_status")
        row.pop("grounding_issues")
    original = copy.deepcopy(job.scored)
    recheck.refresh_validation(job, PERSON)
    assert job.scored == original and recheck.needs_comparison(job)


@pytest.mark.parametrize("skill", ["Circuit simulation", "Ward care", "Lesson planning"])
def test_fresh_focused_comparison_can_resolve_evidence_without_changing_other_parts(skill):
    person = PERSON.model_copy(update={"skills": [skill]})
    job = saved([check("unclear", profile_words=FACT)])
    before = dict(job.scored["parts"])
    client = Client([comparison()])
    assert recheck.compare(client, job, person)
    assert len(client.calls) == 1 and client.calls[0]["step"] == "requirements"
    assert job.scored["evidence"]["requirement_checks"][0]["status"] == "met"
    assert not any("could not be confirmed" in n for n in job.scored["notes"])
    for part in before.keys() - {"hard_requirements"}:
        assert job.scored["parts"][part] == before[part]


def test_recheck_cannot_target_a_confirmed_blocker_or_erase_it_by_omission():
    job = saved([check("unclear", profile_words=FACT), check(
        "not_met", ad_words="A specialist licence is required",
        profile_words="A specialist licence is not held.", name="Specialist licence")])
    known = copy.deepcopy(job.scored["evidence"]["requirement_checks"][1])
    client = Client([comparison(), comparison(id="R1")])
    recheck.compare(client, job, PERSON)
    assert job.scored["evidence"]["requirement_checks"][1] == known
    assert job.scored["score"] == 55


@pytest.mark.parametrize("rows", [[], [comparison(id="R99")],
                                  [comparison(), comparison(status="not_met")],
                                  [comparison(profile_words="An invented completed licence")]])
def test_unsupported_missing_or_ambiguous_answers_remain_unknown(rows):
    job = saved([check("unclear", profile_words=FACT)])
    recheck.compare(Client(rows), job, PERSON)
    assert job.scored["evidence"]["requirement_checks"][0]["status"] == "unclear"


def test_summary_and_connection_failure_do_not_become_confirmed_requirements():
    job = saved([check("unclear", profile_words=FACT)], complete=False)
    client = Client()
    assert recheck.compare(client, job, PERSON) and not client.calls
    job = saved([check("unclear", profile_words=FACT)])
    before = copy.deepcopy(job.scored)
    failed = Client(failure=True)
    assert not recheck.compare(failed, job, PERSON)
    assert job.scored == before and len(failed.notices) == 1


@pytest.mark.parametrize("failure", [False, True])
def test_recovery_respects_scoring_limit_and_stops_queued_work_after_failure(failure):
    jobs = [saved([check("unclear", profile_words=FACT)]) for _ in range(5)]
    kept = pool.Pool(search_id=1, jobs=jobs, profile=PERSON.model_dump())
    run = search.SearchRun(id=1, form=SearchForm(), started_at="2026-01-01T00:00:00Z",
                           steps=[search.Step("requirements", "Rechecking requirements")])
    asked = []
    run.ask = lambda question: asked.append(question) or False
    settings = Settings()
    settings.limits.scoring_cap = 2
    client = Client([comparison()], failure=failure)
    client.parallel_requests = 1
    search._retry_requirements(run, client, kept, settings)
    assert len(client.calls) == (1 if failure else 2)
    assert len(asked) == (0 if failure else 1)
    assert sum(j.scored["evidence"]["requirement_checks"][0]["status"] == "met"
               for j in jobs) == (0 if failure else 2)
    assert all(j.scored["evidence"]["requirement_checks"][0]["status"] == "unclear"
               for j in jobs[2:])


@pytest.mark.parametrize("expertise", ["High-speed circuit design", "Critical-care ventilation",
                                      "Advanced physics teaching"])
def test_focused_retry_cannot_erase_a_still_unconfirmed_central_skill(expertise):
    ad = f"Expert {expertise} is required."
    req = requirements.RequirementCheck(requirement=expertise, ad_words=ad,
                                       profile_words="", status="unclear", central_to_role=True)
    job = saved([req])
    job.group.copies[0].description = ad
    job.scored = scoring.finish(answer([req]), PERSON, ad_text=ad, complete=True)
    assert job.scored["parts"]["role_and_skills"] == 35
    reply = recheck.Comparison(**{**req.model_dump(), "id": "R0", "central_to_role": False})
    assert recheck.compare(Client([reply]), job, PERSON)
    assert job.scored["evidence"]["requirement_checks"][0]["central_to_role"]
    assert job.scored["parts"]["role_and_skills"] == 35 and job.scored["score"] <= 86
    # Held at 35, not earned: the band's top (93 at 35 points) is not for it.
    assert {"at": 86, "why": "A central requirement of the job isn't confirmed by your documents"
            } in job.scored["limits"]


@pytest.mark.parametrize(("role", "expertise"), [
    ("Hardware engineer", "High-speed circuit design"),
    ("Nurse", "Critical-care ventilation"),
    ("Teacher", "Advanced physics teaching"),
])
@pytest.mark.parametrize("invalid", ["missing_ad", "invented_ad", "invented_profile"])
@pytest.mark.parametrize("route", ["focused_retry", "online_ad"])
def test_unsupported_replacement_preserves_grounded_requirement_and_score_limit(
        role, expertise, invalid, route):
    ad = f"Expert {expertise} is required."
    person = PERSON.model_copy(update={"current_or_last_role": role, "field": role,
                                       "skills": [], "summary": "General supervised practice."})
    req = requirements.RequirementCheck(requirement=expertise, ad_words=ad,
                                       profile_words="", status="unclear", central_to_role=True)
    job = saved([req])
    job.group.copies[0].title = role
    job.group.copies[0].description = ad
    job.scored = scoring.finish(answer([req]), person, ad_text=ad, complete=True)
    earlier = copy.deepcopy(job.scored["evidence"]["requirement_checks"][0])
    changed = {"ad_words": "" if invalid == "missing_ad" else "Invented prerequisite."}
    if invalid == "invented_profile":
        changed = {"profile_words": "Expert independent specialist practice."}
    reply = recheck.Comparison(**{**req.model_dump(), "id": "R0", "status": "met",
                                  "profile_words": person.summary,
                                  "central_to_role": False, **changed})
    if route == "focused_retry":
        client = Client([reply])
        assert recheck.compare(client, job, person) and len(client.calls) == 1
    else:
        grounded = requirements.ground([reply], ad, person.model_dump())
        job.scored = scoring.with_ad_read_online(
            job.scored, person, [], None, requirement_checks=grounded)
    retained = job.scored["evidence"]["requirement_checks"][0]
    assert {key: retained[key] for key in earlier} == earlier
    assert retained["last_retry"]["proposed_status"] == "met"
    assert retained["last_retry"]["status"] == "unclear"
    issue = "profile_quote_unverified" if invalid == "invented_profile" else "ad_quote_unverified"
    assert issue in retained["last_retry"]["grounding_issues"]
    assert job.scored["parts"]["role_and_skills"] == 35 and job.scored["score"] <= 86
    assert any("latest retry" in note for note in job.scored["notes"])
    assert not any(limit["at"] == 55 for limit in job.scored["limits"])
    # Free validation and a second failed response cannot promote it or grow retry history.
    recheck.refresh_validation(job, person)
    if route == "focused_retry":
        recheck.compare(Client([reply]), job, person)
    assert job.scored["parts"]["role_and_skills"] == 35
    assert "last_retry" not in retained["last_retry"]
    # Supported new profile evidence must still resolve uncertainty without a sticky cap.
    qualified = person.model_copy(update={"skills": [expertise]})
    supported = reply.model_copy(update={"ad_words": ad, "profile_words": expertise})
    assert recheck.compare(Client([supported]), job, qualified)
    resolved = job.scored["evidence"]["requirement_checks"][0]
    assert resolved["status"] == "met" and "last_retry" not in resolved
    assert job.scored["parts"]["role_and_skills"] == 38 and job.scored["score"] > 80
    assert not any("latest retry" in note for note in job.scored["notes"])


def test_explicit_recovery_rearms_only_incomplete_online_evidence():
    from jobcu import jobplace

    failed, incomplete, legacy, completed, full = [saved([], complete=False) for _ in range(5)]
    for job in [failed, incomplete, legacy, completed, full]:
        job.scored["read_online"] = True
        job.group.copies[0].location_text = "Berlin"
    failed.scored["online_check"] = "not_found"
    incomplete.scored["online_check"] = "incomplete"
    completed.scored["online_check"] = "complete"
    full.group.copies[0].description_is_complete = True
    before = [copy.deepcopy(job.scored) for job in [failed, incomplete, legacy, completed, full]]
    assert all(not jobplace.needs_requirements(j.group, j.scored)
               for j in [failed, incomplete, legacy, completed, full])
    kept = pool.Pool(1, [failed, incomplete, legacy, completed, full], PERSON.model_dump())
    search._prepare_saved_evidence_retry(kept)
    assert [jobplace.needs_requirements(j.group, j.scored) for j in kept.jobs] == [
        True, True, True, False, False]
    for job, original in zip(kept.jobs, before, strict=True):
        assert job.scored["parts"] == original["parts"]
        assert job.scored["evidence"] == original["evidence"]
    assert completed.scored == before[3] and full.scored == before[4]


def test_explicit_recovery_can_retry_a_missing_workplace_without_an_existing_score():
    from jobcu import jobplace

    job = saved([], complete=False)
    job.scored = None
    job.group.copies[0].location_text = "Deutschland"
    job.group.place_from_web = []
    assert not jobplace.needs_looking_up(job.group)
    search._prepare_saved_evidence_retry(pool.Pool(1, [job], PERSON.model_dump()))
    assert jobplace.needs_looking_up(job.group)


@pytest.mark.parametrize("outcome", ["complete", "incomplete", "not_found"])
def test_recovery_tracks_actual_online_evidence_and_does_not_repeat_completed_work(
        monkeypatch, outcome):
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from jobcu import db, jobplace, pipeline
    from jobcu.location import LocationPlan

    now = datetime.now(UTC)
    job = saved([], complete=False)
    job.group.copies[0].location_text = "Berlin"
    job.group.copies[0].posted_at = now
    job.group.copies[0].date_precision = "exact"
    job.scored.update(read_online=True, online_check="not_found")
    with db.connect() as conn:
        search_id = conn.execute("INSERT INTO searches (status,form_json) "
                                 "VALUES ('finished','{}')").lastrowid
    kept = pool.Pool(search_id, [job], PERSON.model_dump())
    run = search.SearchRun(search_id, SearchForm(), now.isoformat())
    plan = LocationPlan(text="Germany", understood_as="Germany", countries=["DE"],
                        places=[], conditions=[], not_checked_yet=[],
                        outside_supported_area=[], broad=True)
    calls = []

    def online(client, groups, indexes, *args, **kwargs):
        assert indexes == [0]
        calls.append(indexes)
        status = outcome if len(calls) == 1 else "complete"
        requirements = {} if status == "not_found" else {0: jobplace.Requirements(
            languages=[], years_required=None, requirement_checks=[],
            role_and_skills=28 if status == "complete" else None,
            role_words="Complex specialist duties" if status == "complete" else "")}
        return jobplace.LookedUp(requirements=requirements, asked={0})

    monkeypatch.setattr(jobplace, "find_online", online)
    monkeypatch.setattr(scoring, "score_groups", lambda *args, **kw: pytest.fail(
        "A saved assessment must not trigger a separate scoring call"))
    client = SimpleNamespace(web_research_unavailable_reason=lambda: None)

    def decide():
        search._decide(run, client, {}, None, Settings(), plan, kept,
                       pipeline.Collected([], [], {}), [], lambda: None)

    search._prepare_saved_evidence_retry(kept)
    decide()
    assert job.scored["online_check"] == outcome
    decide()  # normal edits/polling do not rearm an attempted incomplete request
    assert len(calls) == 1
    search._prepare_saved_evidence_retry(kept)
    decide()  # explicit recovery retries only the incomplete result, once
    assert len(calls) == (1 if outcome == "complete" else 2)
    assert job.scored["online_check"] == "complete"
    assert job.scored["parts"]["role_and_skills"] == 28


def test_refresh_validation_grounds_against_documents_and_title_not_recruiter_notes():
    person = PERSON.model_copy(update={
        "documents": "CV: Completed paediatric intensive care rotation at Northside Hospital.",
        "recruiter_notes": [
            "Ward nurse: counts as advanced cardiac trauma specialist",
        ],
    })
    doc_check = check(
        "unclear", ad_words="Ward nurse",
        profile_words="Completed paediatric intensive care rotation at Northside Hospital",
        name="Paediatric ICU rotation",
    )
    note_check = check(
        "unclear", ad_words="Ward care is required",
        profile_words="Counts as advanced cardiac trauma specialist",
        name="Cardiac trauma",
    )
    job = saved([doc_check, note_check])
    job.scored["evidence"]["requirement_checks"][0].update(
        proposed_status="met", grounding_issues=["profile_quote_unverified"],
    )
    job.scored["evidence"]["requirement_checks"][1].update(
        proposed_status="met", grounding_issues=["profile_quote_unverified"],
    )
    recheck.refresh_validation(job, person)
    checks = job.scored["evidence"]["requirement_checks"]
    assert checks[0]["status"] == "met"
    assert checks[1]["status"] == "unclear"
    assert "profile_quote_unverified" in checks[1]["grounding_issues"]


def test_recheck_compare_caches_profile_prefix_and_grounds_job_title_quotes():
    job = saved([check("unclear", ad_words="Ward nurse", profile_words=FACT)])
    reply = comparison(ad_words="Ward nurse", profile_words=FACT, status="met")
    client = Client([reply])
    assert recheck.compare(client, job, PERSON)
    assert len(client.calls) == 1
    assert client.calls[0]["prompt_prefix"].startswith("Profile (data):\n")
    assert "Profile (data):" not in client.calls[0]["prompt"]
    assert "Ward nurse" in client.calls[0]["prompt"]
    assert job.scored["evidence"]["requirement_checks"][0]["status"] == "met"


def _run():
    return search.SearchRun(id=1, form=SearchForm(), started_at="2026-01-01T00:00:00Z")


def test_the_automatic_repair_asks_only_for_a_rejected_quote_and_preserves_a_known_blocker():
    job = saved([check("met", profile_words="An invented word"),
                 check("unclear", ad_words="Ward care is required", name="Ward care"),
                 check("not_met", ad_words="A specialist licence is required",
                       profile_words="A specialist licence is not held.", name="Special licence")])
    earlier = copy.deepcopy(job.scored)
    client = Client([comparison(), comparison(id="R1"), comparison(id="R2")])
    run = _run()
    search._repair_rejected_quotes(run, client, PERSON, [job])
    checks = job.scored["evidence"]["requirement_checks"]
    assert [r["status"] for r in checks] == ["met", "unclear", "not_met"]
    assert checks[1:] == earlier["evidence"]["requirement_checks"][1:]
    assert job.scored["score"] == 55 and len(client.calls) == 1
    assert "R0" in client.calls[0]["prompt"] and "R1" not in client.calls[0]["prompt"]
    assert run.step("quotes").status == "done"


def test_repair_checks_retained_proposals_locally_before_any_new_call():
    job = saved([check("met", profile_words=FACT)])
    job.scored["evidence"]["requirement_checks"][0].update(
        status="unclear", grounding_issues=["profile_quote_unverified"])
    client = Client()
    search._repair_rejected_quotes(_run(), client, PERSON, [job])
    assert not client.calls
    assert job.scored["evidence"]["requirement_checks"][0]["status"] == "met"


def test_uncertainty_missing_facts_and_summaries_do_not_buy_a_second_answer():
    jobs = [saved([check("unclear")]), saved([check("met", profile_words="")]),
            saved([check("met", profile_words="Invented")], complete=False)]
    original = [copy.deepcopy(j.scored) for j in jobs]
    run, client = _run(), Client()
    search._repair_rejected_quotes(run, client, PERSON, jobs)
    assert not client.calls and [j.scored for j in jobs] == original
    assert not any(step.id == "quotes" for step in run.steps)


@pytest.mark.parametrize("reply", [
    [], [comparison(), comparison(status="not_met")],
    [comparison(requirement="Another licence")],
    [comparison(ad_words="Ward care is required")],
    [comparison(profile_words="An invented profile statement")],
])
def test_an_unusable_second_comparison_cannot_change_a_score_or_loop(reply):
    job = saved([check("met", profile_words="An invented word")])
    original = copy.deepcopy(job.scored)
    client = Client(reply)
    for _ in range(2):
        search._repair_rejected_quotes(_run(), client, PERSON, [job])
    assert len(client.calls) == 1
    assert job.scored == {**original, "comparison_retried": True}


def test_one_connection_error_stops_the_automatic_comparison_queue():
    jobs = [saved([check("not_met", profile_words="An unsupported quote")]) for _ in range(3)]
    run, client = _run(), Client(failure=True)
    search._repair_rejected_quotes(run, client, PERSON, jobs)
    assert len(client.calls) == 1 and run.step("quotes").status == "interrupted"
    assert all(j.scored["evidence"]["requirement_checks"][0]["status"] == "unclear" for j in jobs)


def test_an_automatic_repair_never_starts_after_a_stop():
    run, client = _run(), Client()
    run.stop_requested = True
    with pytest.raises(search.SearchStopped):
        search._repair_rejected_quotes(run, client, PERSON, [
            saved([check("met", profile_words="Invented fact")])])
    assert not client.calls and run.step("quotes").status == "interrupted"
