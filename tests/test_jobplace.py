"""Looking the best jobs up online: where they are and what they ask (jobplace.py)."""

from datetime import UTC, datetime

import pytest

from jobcu import jobplace
from jobcu.ai.base import (
    AIInvalidOutput,
    AILimitReached,
    AIUnavailable,
    ResearchReply,
    Source,
    Usage,
)
from jobcu.dedupe import JobGroup, group_duplicates
from jobcu.sources.base import FoundJob

NOW = datetime.now(UTC)


class Researcher:
    """Stands in for the AI client: answers each web look-up with the next scripted notes, and
    each structuring step with the next scripted jobs, one request at a time."""

    parallel_requests = 1

    def __init__(self, notes, structured=()):
        self.notes = list(notes)
        self.structured = list(structured)
        self.prompts = []
        self.structure_prompts = []
        self.notifications = []

    def notify(self, message):
        self.notifications.append(message)

    def research(self, **request):
        self.prompts.append(request["prompt"])
        answer = self.notes.pop(0)
        if isinstance(answer, Exception):
            raise answer
        searched = 0 if answer.startswith("FROM MEMORY") else 1
        return ResearchReply(answer, [Source("https://jobs.test/a", "Board")],
                             Usage(10, 5, web_searches=searched))

    def generate(self, output, **request):
        self.structure_prompts.append(request["prompt"])
        return output.model_validate({"jobs": self.structured.pop(0)})


def jobs(*places):
    found = [FoundJob(source="adzuna", source_job_id=str(i), url="https://x", title=f"Job {i}",
                      company="Acme", location_text=place, country=country, posted_at=NOW,
                      description="Ein spannendes Team.")
             for i, (place, country) in enumerate(places)]
    return group_duplicates(found, {"adzuna": "aggregator"})


def online(job_id, towns=(), languages=(), years=None, found=True, years_words=""):
    return {"id": job_id, "found": found, "towns": list(towns),
            "languages_asked": [{"language": language, "level": level, "must_have": must}
                                for language, level, must in languages],
            "years_required": years, "years_words": years_words, "doctorate": "not_required",
            "citizenship_or_clearance": "no_such_requirement", "citizenship_or_clearance_words": ""}


def test_only_jobs_nothing_places_are_looked_up():
    groups = jobs(("Deutschland", "DE"), ("München", "DE"), ("", None))
    assert [jobplace.needs_looking_up(g) for g in groups] == [True, False, False]
    groups[0].place_from_web = []
    assert not jobplace.needs_looking_up(groups[0])  # looked up already, never again


def test_completed_batch_is_kept_when_a_later_batch_is_interrupted():
    from jobcu.search import SearchStopped

    groups = jobs(*[("Deutschland", "DE")] * 6)
    researcher = Researcher(["Fictional complete notes", SearchStopped()],
                            [[online(f"J{i}", ["Berlin"]) for i in range(5)]])
    saved = {}
    with pytest.raises(SearchStopped):
        jobplace.find_online(researcher, groups, list(range(6)),
                             on_evidence=lambda i, value: saved.__setitem__(i, value))
    assert set(saved) == set(range(5))
    assert all(group.place_from_web == ["Berlin"] for group in groups[:5])
    assert groups[5].place_from_web is None
    restored = jobplace.saved_lookups(groups, saved)
    assert restored.asked == set(range(5))
    assert len(restored.requirements) == 5


def test_completed_online_evidence_survives_pool_storage_without_another_lookup():
    from jobcu import db, pool

    groups = jobs(("Deutschland", "DE"))
    answer = {**online("J0", ["Berlin"]), "requirement_checks": [{
        "requirement": "Registration", "ad_words": "Active registration required",
        "profile_words": "Unsupported fictional quote", "status": "met"}]}
    researcher = Researcher(["Active registration required"], [[answer]])
    saved = {}
    jobplace.find_online(researcher, groups, [0],
                         on_evidence=lambda i, value: saved.__setitem__(i, value))
    with db.connect() as conn:
        conn.execute("INSERT INTO searches (id,status,form_json) VALUES(1,'stopped','{}')")
    pool.save(pool.Pool(1, [pool.PoolJob(groups[0], online_evidence=saved[0])], {}))
    loaded = pool.load(1)
    restored = jobplace.saved_lookups([loaded.jobs[0].group], {0: loaded.jobs[0].online_evidence})
    assert restored.asked == {0} and 0 in restored.requirements
    check = restored.requirements[0].requirement_checks[0]
    assert check["status"] == "unclear" and check["proposed_status"] == "met"
    assert check["grounding_issues"] == ["profile_quote_unverified"]
    assert len(researcher.prompts) == len(researcher.structure_prompts) == 1
    assert loaded.jobs[0].group.place_from_web == ["Berlin"]


def test_completed_research_is_not_bought_again_after_structure_failure():
    from jobcu import db, pool
    from jobcu.ai.base import AIAuthError

    class Interrupted(Researcher):
        fail_once = True

        def generate(self, output, **request):
            if self.fail_once:
                self.fail_once = False
                raise AIAuthError("Fictional structure failure")
            return super().generate(output, **request)

    researcher = Interrupted(["Fictional completed research"], [[online("J0", ["Berlin"])]])
    cache = {}
    groups = jobs(("Deutschland", "DE"))
    first = jobplace.find_online(researcher, groups, [0], research_cache=cache)
    assert not first.asked and cache
    with db.connect() as conn:
        conn.execute("INSERT INTO searches (id,status,form_json) VALUES(1,'stopped','{}')")
    pool.save(pool.Pool(1, [pool.PoolJob(groups[0])], {}, research_notes=cache))
    loaded = pool.load(1)
    # A later safe conversion uses the original completed notes, not another web operation.
    second = jobplace.find_online(researcher, [loaded.jobs[0].group], [0],
                                  research_cache=loaded.research_notes)
    assert second.asked == {0} and loaded.jobs[0].group.place_from_web == ["Berlin"]
    assert len(researcher.prompts) == 1 and not loaded.research_notes


def test_unavailable_online_checks_explain_missing_evidence_without_clearing_jobs():
    groups = jobs(*[("Deutschland", "DE")] * 6)
    researcher = Researcher([AIUnavailable("fictional outage", "private diagnostic")])
    looked_up = jobplace.find_online(researcher, groups, list(range(6)))
    assert len(researcher.prompts) == 1  # persistent service failure stops queued requests
    assert researcher.notifications == [jobplace.INCOMPLETE_CHECKS]
    assert looked_up.asked == set() and looked_up.requirements == {}
    assert all(group.place_from_web is None for group in groups)
    assert len(groups) == 6 and "private diagnostic" not in str(researcher.notifications)


def test_online_role_reassessment_uses_this_jobs_evidence_and_existing_two_calls():
    from test_requirements import PROFILE, score

    from jobcu import scoring

    groups = jobs(("Berlin", "DE"), ("Munich", "DE"))
    words = "Design high-speed communications hardware and radio systems"
    answers = [{**online("J0"), "role_and_skills": 22, "role_words": words},
               {**online("J1"), "role_and_skills": 22, "role_words": words}]
    researcher = Researcher([f"JOB J0\n{words}.\nJOB J1\nProvide ordinary ward care."], [answers])
    found = jobplace.find_online(researcher, groups, [0, 1], PROFILE)
    assert len(researcher.prompts) == len(researcher.structure_prompts) == 1
    first, second = found.requirements[0], found.requirements[1]
    assert first.role_and_skills == 22 and second.role_and_skills is None
    updated = scoring.with_ad_read_online(score([]), PROFILE, [], None,
                                          role_and_skills=first.role_and_skills,
                                          role_words=first.role_words)
    assert updated["parts"]["role_and_skills"] == 22 and updated["score"] <= 60
    assert "A related job, its daily tasks partly different from yours" in updated["reasons"]
    restored = scoring.with_ad_read_online(
        updated, PROFILE, [], None, role_and_skills=39, role_words="Provide ordinary ward care")
    assert restored["parts"]["role_and_skills"] == 39 and restored["score"] > 80


@pytest.mark.parametrize(("points", "words", "sources", "found"), [
    (22, "Missing ad words", True, True),
    (22, "Ordinary ward care", False, True),
    (22, "Ordinary ward care", True, False),
    (41, "Ordinary ward care", True, True),
    (22, "Ordinary ward care " * 10, True, True),
])
def test_unsupported_online_role_evidence_cannot_replace_a_score(points, words, sources, found):
    answer = {**online("J0", found=found), "role_and_skills": points, "role_words": words}

    class Evidence(Researcher):
        def research(self, **request):
            reply = super().research(**request)
            if not sources:
                reply.sources.clear()
            return reply

    researcher = Evidence(["JOB J0\nOrdinary ward care."], [[answer]])
    result = jobplace._look_up(researcher, ["J0 | Ward Nurse"], 1)["J0"]
    assert result.role_and_skills is None and result.role_words == ""
    assert len(researcher.prompts) == len(researcher.structure_prompts) == 1


def test_original_employer_url_goes_with_the_best_description():
    employer = FoundJob(source="employer", source_job_id="REQ-42", title="Nurse",
                        url="https://employer.test/jobs/REQ-42", country="IE",
                        company="Example Clinic", description="Employer teaser")
    board = FoundJob(source="board", source_job_id="84", title="Nurse", company="Example Clinic",
                     url="https://board.test/84", country="IE", description="Complete nursing ad",
                     description_is_complete=True)
    group = JobGroup(copies=[board, employer],
                     source_kinds={"employer": "employer", "board": "job_board"})
    researcher = Researcher(["notes"], [[online("J0", found=False)]])
    jobplace.find_online(researcher, [group], [0])
    assert "https://employer.test/jobs/REQ-42 | Complete nursing ad" in researcher.prompts[0]
    assert "https://board.test/84" not in researcher.prompts[0]


def test_towns_found_online_count_only_when_real_and_in_the_job_s_country():
    groups = jobs(*[("Deutschland", "DE")] * 6)
    first = [online("J0", ["Freiburg im Breisgau"]),
             online("J1", ["Wietmarschen-Lohne; Berlin"]),  # two sites
             online("J2", found=False),
             online("J3", ["Bayern"]),  # a region, not a town
             online("J4", ["Vienna"])]  # not in Germany
    researcher = Researcher(["notes", "notes"], [first, []])  # J5: not answered at all
    looked_up = jobplace.find_online(researcher, groups, list(range(6)))
    assert looked_up.towns_found == 2 and looked_up.asked == set(range(6))
    assert [g.place_from_web for g in groups] == [
        ["Freiburg im Breisgau"], ["Wietmarschen-Lohne", "Berlin"], [], [], [], []]
    assert len(researcher.prompts) == 2  # five jobs per request
    assert "J0 | Job 0 | Acme | DE | https://x | Ein spannendes Team." in researcher.prompts[0]
    assert researcher.structure_prompts[0].endswith("Research notes:\nnotes")


def test_looking_up_stops_when_the_search_s_allowance_is_used():
    groups = jobs(*[("UK", "GB")] * 7)
    researcher = Researcher(["notes", AILimitReached("used up")],
                            [[online("J0", ["Leeds"])]])
    progress = []
    looked_up = jobplace.find_online(researcher, groups, list(range(7)),
                                     on_progress=lambda done, total: progress.append(done))
    assert looked_up.towns_found == 1 and looked_up.asked == set(range(5))
    assert groups[0].place_from_web == ["Leeds"]
    assert groups[5].place_from_web is None  # not looked up: can be later
    assert progress == [5]  # deferred jobs must not make the counter appear complete
    researcher.notes.append("notes")
    researcher.structured.append([online("J5", ["Leeds"])])
    offset = 7 - len(looked_up.not_asked)
    jobplace.find_online(researcher, groups, looked_up.not_asked,
                        on_progress=lambda done, total: progress.append(offset + done))
    assert progress == [5, 7]  # continuing never moves backwards or counts a job twice


def test_one_unusable_answer_loses_only_its_own_jobs_and_progress_is_counted():
    groups = jobs(*[("UK", "GB")] * 7)
    researcher = Researcher([AIInvalidOutput("not in the format"), "notes"],
                            [[online("J5", ["Leeds"])]])
    progress = []
    looked_up = jobplace.find_online(researcher, groups, list(range(7)),
                                     on_progress=lambda done, total: progress.append(done))
    assert looked_up.asked == {5, 6} and looked_up.not_asked == []
    assert groups[0].place_from_web is None  # can be looked up again later
    assert groups[5].place_from_web == ["Leeds"]
    assert progress == [5, 7]


def test_the_service_being_down_stops_the_jobs_not_asked_yet():
    groups = jobs(*[("UK", "GB")] * 12)
    researcher = Researcher([AIUnavailable("down"), "notes", "notes"])
    looked_up = jobplace.find_online(researcher, groups, list(range(12)))
    assert len(researcher.prompts) == 1 and looked_up.asked == set()
    assert looked_up.not_asked == []  # not a question of web look-ups: nothing to offer


def test_a_request_the_provider_keeps_failing_while_others_work_is_asked_again_in_parts():
    # 2026-11-13: Google failed the same five jobs five times in four minutes while ten other
    # requests worked; all five stayed unchecked for one ad the provider couldn't handle.
    groups = jobs(*[("UK", "GB")] * 12)
    down = AIUnavailable("status failed")
    researcher = Researcher(
        ["notes", down, "notes", down, down, "notes", "notes"],
        [[online(f"J{i}", ["Leeds"]) for i in range(5)],         # the first request works
         [online("J5", ["Leeds"]), online("J6", ["Leeds"])],     # first half of the failed one
         [online("J8", ["Leeds"]), online("J9", ["Leeds"])],     # what is left beside job 7
         [online("J10", ["Leeds"]), online("J11", ["Leeds"])]])  # the last request
    looked_up = jobplace.find_online(researcher, groups, list(range(12)))
    assert len(researcher.prompts) == 7
    assert looked_up.asked == set(range(12)) and looked_up.not_asked == []
    assert [g.place_from_web for g in groups] == [["Leeds"]] * 7 + [[]] + [["Leeds"]] * 4
    assert researcher.notifications == [jobplace.INCOMPLETE_CHECKS]


def test_the_full_ad_found_online_gives_its_languages_and_years():
    groups = jobs(("Deutschland", "DE"), ("Radeberg", "DE"), ("Dresden", "DE"))
    answer = [online("J0", ["Radeberg"], [("German", "B2", True), ("English", "B2", False)], 3,
                     years_words="mindestens 3 Jahre Berufserfahrung"),
              online("J1"),
              online("J2", found=False)]
    notes = ("J0: Radeberg. Deutsch B2, Englisch von Vorteil, mindestens 3 Jahre "
             "Berufserfahrung.\nJ1: no requirements found.\nJ2: not found.")
    looked_up = jobplace.find_online(Researcher([notes], [answer]), groups, [0, 1, 2])
    found = looked_up.requirements
    assert set(found) == {0, 1}
    assert [(a.language, a.level, a.must_have) for a in found[0].languages] == [
        ("German", "B2", True), ("English", "B2", False)]
    assert found[0].years_required == 3
    assert found[1].languages == [] and found[1].years_required is None
    assert found[0].blockers == {"years_words": "mindestens 3 Jahre Berufserfahrung",
                                 "doctorate": "not_required",
                                 "citizenship_or_clearance": "no_such_requirement",
                                 "citizenship_or_clearance_words": "",
                                 "visa_sponsorship": "unclear", "visa_sponsorship_words": "",
                                 "right_to_work_required": "not_stated",
                                 "right_to_work_words": "", "versions_differ": "",
                                 "sponsorship_confirmed": False}
    # Only the job without a town gets one from the answer; the others keep theirs.
    assert groups[0].place_from_web == ["Radeberg"]
    assert all(g.place_from_web is None for g in groups[1:])


def test_online_requirement_audit_survives_structured_model_conversion():
    from test_search import PROFILE

    from jobcu.profile import Profile

    group = jobs(("Berlin", "DE"))[0]
    row = online("J0")
    row["requirement_checks"] = [{
        "requirement": "PCB layout", "ad_words": "An invented required skill",
        "profile_words": "PCB layout", "status": "met"}]
    researcher = Researcher(["JOB J0\nPCB layout is required."], [[row]])
    result = jobplace.find_online(researcher, [group], [0], Profile.model_validate(PROFILE))
    check = result.requirements[0].requirement_checks[0]
    assert check["status"] == "unclear" and check["proposed_status"] == "met"
    assert check["grounding_issues"] == ["ad_quote_unverified"]


def test_an_answer_given_without_searching_the_web_is_asked_again_then_ignored():
    groups = jobs(("Deutschland", "DE"), ("Deutschland", "DE"))
    answer = [online("J0", ["Hamburg"], [("German", "B2", True)]), online("J1")]
    researcher = Researcher(["FROM MEMORY", "notes"], [answer])
    looked_up = jobplace.find_online(researcher, groups, [0, 1])
    assert len(researcher.prompts) == 2 and set(looked_up.requirements) == {0, 1}
    assert groups[0].place_from_web == ["Hamburg"]

    groups = jobs(("Deutschland", "DE"), ("Deutschland", "DE"))
    researcher = Researcher(["FROM MEMORY", "FROM MEMORY"])
    looked_up = jobplace.find_online(researcher, groups, [0, 1])
    assert len(researcher.prompts) == 2 and not researcher.structure_prompts
    assert looked_up.requirements == {} and looked_up.asked == {0, 1}
    assert [g.place_from_web for g in groups] == [[], []]  # asked, nothing to trust


def test_summaries_that_could_make_the_list_are_looked_up_for_their_requirements():
    group = jobs(("Dresden", "DE"))[0]
    scored = {"score": 50, "evidence": {}}
    assert jobplace.needs_requirements(group, scored)
    assert not jobplace.needs_requirements(group, {**scored, "score": 49})
    assert not jobplace.needs_requirements(group, {**scored, "read_online": True})
    assert not jobplace.needs_requirements(group, {"score": 80})  # scored by an older Jobcu
    group.copies[0].description_is_complete = True
    assert not jobplace.needs_requirements(group, scored)



def test_years_found_online_count_only_when_the_notes_quote_an_amount():
    # Search 18: an ad asking for "strong experience" became "3+ years" in scoring (#263); an
    # online look-up's number needs the same: its words, in the notes, naming an amount.
    groups = jobs(("Deutschland", "DE"), ("Deutschland", "DE"), ("Deutschland", "DE"))
    notes = ("J0: Strong experience in power electronics development.\n"
             "J1: Mindestens zwei Jahre Erfahrung in der Hardwareentwicklung.\n"
             "J2: Several years of experience are required.")
    answer = [online("J0", years=3, years_words="Strong experience in power electronics"),
              online("J1", years=2, years_words="Mindestens zwei Jahre Erfahrung"),
              online("J2", years=3, years_words="Ten years of experience")]  # not in the notes
    found = jobplace.find_online(Researcher([notes], [answer]), groups, [0, 1, 2]).requirements
    assert [found[i].years_required for i in range(3)] == [None, 2, None]


def _listed(country: str, place: str) -> JobGroup:
    return JobGroup([FoundJob(source="adzuna", source_job_id="1", url="https://x",
                              title="Nurse", company="Example Clinic", location_text=place,
                              country=country)])


def _answer(country: str, towns: list[str]) -> jobplace.OnlineJob:
    return jobplace.OnlineJob.model_validate({
        "id": "J0", "found": True, "towns": towns, "country": country, "languages_asked": [],
        "years_required": None, "doctorate": "not_required",
        "citizenship_or_clearance": "no_such_requirement",
        "citizenship_or_clearance_words": ""})


@pytest.mark.parametrize("country,towns,abroad", [
    ("US", ["Mountain View, CA", "San Francisco, CA"], True),
    ("NL", ["Arnhem"], True),
    ("US", [], False),  # a country alone could be a slip
    ("US", ["Cambridge"], False),  # a town the listed country has too: kept
    ("GB", ["Atlantis"], False),  # the listed country: an unknown village of it, not abroad
    ("XX", ["Mountain View, CA"], False),  # no real country code
])
def test_a_job_counts_as_found_abroad_only_with_a_country_and_towns_outside_its_listed_one(
        country, towns, abroad):
    found = jobplace.found_elsewhere(_listed("GB", "UK"), _answer(country, towns))
    assert (found is not None) == abroad
    if abroad:
        assert found == {"country": country, "towns": towns}


def test_jobplace_reuses_confirmed_employer_posting_url_and_skips_livepostings():
    from jobcu import db, livepostings, pool

    adzuna_url = "https://www.adzuna.de/details/12345"
    direct_url = "https://careers.acme-fictional.example/jobs/hardware-42"
    groups = group_duplicates(
        [FoundJob(source="adzuna", source_job_id="12345", url=adzuna_url,
                  title="Hardware Engineer", company="Acme Fictional",
                  location_text="Deutschland", country="DE", posted_at=NOW,
                  description="Short summary.")],
        {"adzuna": "aggregator"},
    )

    class SourcingResearcher(Researcher):
        def research(self, **request):
            self.prompts.append(request["prompt"])
            return ResearchReply(
                f"JOB J0\nMunich. {direct_url}",
                [Source(direct_url, "Acme Fictional Careers")],
                Usage(10, 5, web_searches=1),
            )

    researcher = SourcingResearcher(
        [], [[{**online("J0", ["Munich"]), "posting_url": direct_url}]])
    saved = {}
    jobplace.find_online(researcher, groups, [0],
                         on_evidence=lambda i, value: saved.__setitem__(i, value))
    assert groups[0].link_from_web == direct_url
    # Because jobplace already confirmed the employer URL, livepostings skips re-searching it.
    assert not livepostings.needs_posting(groups[0], {"score": 82})

    # The confirmed posting URL also survives pool save/load and saved_lookups.
    with db.connect() as conn:
        conn.execute("INSERT INTO searches (id,status,form_json) VALUES(2,'stopped','{}')")
    groups[0].link_from_web = None
    pool.save(pool.Pool(2, [pool.PoolJob(groups[0], online_evidence=saved[0])], {}))
    loaded = pool.load(2)
    jobplace.saved_lookups([loaded.jobs[0].group], {0: loaded.jobs[0].online_evidence})
    assert loaded.jobs[0].group.link_from_web == direct_url


@pytest.mark.parametrize(("url", "source_list", "source_kind"), [
    # Model-invented URL not in provider sources.
    ("https://careers.acme.example/jobs/1", [Source("https://other.example/x", "Other")],
     "aggregator"),
    # Job board middleman URL when employer's own page is wanted.
    ("https://www.stepstone.de/stellenangebote--Hardware--123.html",
     [Source("https://www.stepstone.de/stellenangebote--Hardware--123.html", "StepStone")],
     "aggregator"),
    # Careers index page, not a single vacancy.
    ("https://careers.acme.example/jobs/",
     [Source("https://careers.acme.example/jobs/", "Acme")], "aggregator"),
    # Redirect link that names no page (Gemini style).
    ("https://redirect.search.example/r/1",
     [Source("https://redirect.search.example/r/1", "acme.example")], "aggregator"),
    # Job already on an employer source: never overwrite link_from_web.
    ("https://careers.acme.example/jobs/2",
     [Source("https://careers.acme.example/jobs/2", "Acme")], "employer"),
])
def test_jobplace_rejects_unusable_or_unneeded_posting_urls(url, source_list, source_kind):
    from jobcu import livepostings

    orig = ("https://www.adzuna.de/details/99" if source_kind == "aggregator"
            else "https://careers.acme.example/jobs/original")
    groups = group_duplicates(
        [FoundJob(source="src", source_job_id="99", url=orig,
                  title="Hardware Engineer", company="Acme Fictional",
                  location_text="Deutschland", country="DE", posted_at=NOW,
                  description="Short summary.")],
        {"src": source_kind},
    )

    class CustomResearcher(Researcher):
        def research(self, **request):
            return ResearchReply(f"JOB J0\nMunich. {url}", source_list,
                                 Usage(10, 5, web_searches=1))

    researcher = CustomResearcher([], [[{**online("J0", ["Munich"]), "posting_url": url}]])
    jobplace.find_online(researcher, groups, [0])
    assert groups[0].link_from_web is None
    if source_kind == "aggregator":
        assert livepostings.needs_posting(groups[0], {"score": 82})


def test_jobplace_research_uses_scoring_effort():
    from jobcu.settings import Settings

    efforts = []

    class EffortResearcher(Researcher):
        settings = Settings()

        def research(self, **request):
            efforts.append(request.get("effort"))
            return super().research(**request)

    researcher = EffortResearcher(["JOB J0\nMunich."], [[online("J0", ["Munich"])]])
    researcher.settings.ai.scoring_effort = "low"
    researcher.settings.ai.reasoning_effort = "high"
    jobplace.find_online(researcher, jobs(("Deutschland", "DE")), [0])
    assert efforts == ["low"]


def test_online_role_reassessment_accepts_search_results_when_inline_citations_are_absent():
    # ChatGPT plan web searches often list returned pages in search_results with empty sources.
    class SearchResultsOnly(Researcher):
        def research(self, **request):
            return ResearchReply(
                "JOB J0\nMunich. Design power converters and run lab validation on boards.",
                sources=[],
                usage=Usage(10, 5, web_searches=1),
                search_results=[Source("https://careers.acme.example/jobs/7", "Acme")],
            )

    row = {**online("J0", ["Munich"]), "role_and_skills": 37,
           "role_words": "Design power converters and run lab validation on boards"}
    found = jobplace.find_online(SearchResultsOnly([], [[row]]), jobs(("Deutschland", "DE")), [0])
    assert found.requirements[0].role_and_skills == 37
    assert found.requirements[0].role_words == (
        "Design power converters and run lab validation on boards")


@pytest.mark.parametrize("country,towns", [
    ("US", ["Washington, DC"]),
    ("US", ["Cambridge, MA"]),
    ("CA", ["London, Ontario"]),
])
def test_a_foreign_qualified_homonym_town_is_found_abroad_not_in_the_listed_country(
        country, towns):
    group = _listed("GB", "UK")
    looked_up = jobplace.LookedUp()
    jobplace._keep_answer(group, 0, _answer(country, towns), looked_up)
    assert group.place_from_web == []
    assert group.found_elsewhere == {"country": country, "towns": towns}
    assert looked_up.towns_found == 0


def test_a_job_with_several_known_workplaces_does_not_need_town_lookup():
    group = _listed("DE", "Deutschland")
    group.place_from_text = ["Munich", "Berlin"]
    assert not jobplace.needs_looking_up(group)


def test_unfound_board_job_is_not_researched_a_second_time_for_employer_posting():
    from jobcu import livepostings

    adzuna_url = "https://www.adzuna.de/details/555"
    uk_only_url = "https://www.learn4good.com/jobs/luton/uk/engineering/555/e/"
    board = group_duplicates(
        [FoundJob(source="adzuna", source_job_id="555", url=adzuna_url,
                  title="Registered Nurse", company="North Clinic",
                  location_text="Deutschland", country="DE", posted_at=NOW,
                  description="Short summary.")],
        {"adzuna": "aggregator"},
    )[0]
    uk_only = group_duplicates(
        [FoundJob(source="jsearch", source_job_id="556", url=uk_only_url,
                  title="Registered Nurse", company="North Clinic",
                  location_text="Luton, UK", country="GB", posted_at=NOW,
                  description="Short summary.")],
        {"jsearch": "aggregator"},
    )[0]
    missed_board = group_duplicates(
        [FoundJob(source="adzuna", source_job_id="557", url="https://www.adzuna.de/details/557",
                  title="Registered Nurse", company="North Clinic",
                  location_text="Deutschland", country="DE", posted_at=NOW,
                  description="Short summary.")],
        {"adzuna": "aggregator"},
    )[0]
    not_found_0 = {**online("J0", []), "found": False}
    not_found_1 = {**online("J1", []), "found": False}
    researcher = Researcher(
        ["JOB J0\nNot found.\nJOB J1\nNot found.\nJOB J2\nNo notes."],
        [[not_found_0, not_found_1]],
    )
    jobplace.find_online(researcher, [board, uk_only, missed_board], [0, 1, 2])
    # Already searched and unfound with a working job-site link: livepostings skips it.
    assert board.link_from_web == ""
    assert not livepostings.needs_posting(board, {"score": 82})
    # UK-only Learn4Good link still needs livepostings because its saved link is unusable abroad.
    assert uk_only.link_from_web is None
    assert livepostings.needs_posting(uk_only, {"score": 82})
    # Missing structured answer (answer is None): livepostings may still check it.
    assert missed_board.link_from_web is None
    assert livepostings.needs_posting(missed_board, {"score": 82})


def test_jobplace_structuring_passes_person_as_cacheable_prompt_prefix():
    from jobcu.profile import Profile

    seen = []

    class RecordingResearcher(Researcher):
        def generate(self, output, **request):
            seen.append(request)
            return super().generate(output, **request)

    researcher = RecordingResearcher(["JOB J0\nMunich."], [[online("J0", ["Munich"])]])
    profile = Profile.model_validate({
        "summary": "Pediatric nurse with three years of ward experience.",
        "current_or_last_role": "Nurse", "field": "Nursing", "skills": ["Ward care"],
        "technical_areas": [], "years_full_time_experience": 3,
        "years_student_or_part_time_experience": 0, "experience_note": "Three years of ward work.",
        "seniority": "mid", "education": [], "languages": [],
        "target_roles": ["Pediatric Nurse"], "target_fields": ["Healthcare"],
        "preferences": [], "work_mode_preference": "not_stated",
        "dealbreakers": [], "work_authorisation": None, "ignored_as_application_specific": [],
    })
    jobplace.find_online(researcher, jobs(("Deutschland", "DE")), [0], profile=profile)
    assert len(seen) == 1
    assert seen[0]["prompt_prefix"].startswith("The person: ")
    assert "Pediatric nurse" in seen[0]["prompt_prefix"]
    assert "The person:" not in seen[0]["prompt"]


def test_online_posting_title_is_grounded_in_research_notes_and_kept_in_blockers():
    notes = "JOB J0\nLondon. Actual posting title: Senior/Lead Ward Nurse. Needs 5+ years."
    found_lead = {**online("J0", ["London"]), "posting_title": "Senior/Lead Ward Nurse"}
    ungrounded = {**online("J0", ["London"]), "posting_title": "Chief Surgeon"}

    ok = jobplace.find_online(Researcher([notes], [[found_lead]]), jobs(("London", "GB")), [0])
    assert ok.requirements[0].blockers["online_title"] == "Senior/Lead Ward Nurse"

    bad = jobplace.find_online(Researcher([notes], [[ungrounded]]), jobs(("London", "GB")), [0])
    assert "online_title" not in bad.requirements[0].blockers


def test_a_second_town_in_the_vacancy_and_its_address_reopens_a_checked_journey():
    from jobcu import location, pipeline, pool, travel

    group, = jobs(("Bristol", "GB"))
    group.main.url = "https://jobs.test/gb-bath-nurse-11"
    group.main.description_is_complete = False
    plan = location.LocationPlan(
        text="Near Bristol", understood_as="Near Bristol", countries=["GB"], places=[],
        not_checked_yet=[], outside_supported_area=[], broad=False,
        conditions=[location.Condition(
            text="Near Bristol", understood_as="Near Bristol", status="applied", kind="near",
            reference_status="applied", max_minutes=30, travel_mode="transit",
            anchor=location.Anchor(named=[location.TownRef(name="Bristol", country="GB")]),
        )],
    )
    plan.conditions[0].travel[travel.job_key(group)] = {
        "minutes": {"Bristol": 0}, "by": "distance", "from": "town"}
    assert not pipeline.unchecked_location_conditions(group, plan)
    before = pool.group_to_dict(group)
    saved = {}
    reader = Researcher(["J0 Work in Bath."], [[{**online("J0", ["Bath"]), "country": "GB"}]])
    jobplace.find_online(reader, [group], [0], on_evidence=lambda i, data: saved.update({i: data}))
    replay = pool.group_from_dict(before)
    jobplace.saved_lookups([replay], saved)
    for checked in [group, pool.group_from_dict(pool.group_to_dict(group)), replay]:
        assert pipeline.unchecked_location_conditions(checked, plan) == ["Near Bristol"]
        assert travel.job_point(checked) is None
        assert not jobplace.needs_looking_up(checked)
        card = pipeline.build_card(checked, job_id=1, is_new=True, scored=None, state=None,
                                   plan=plan, source_names={}, possible_duplicate_of=None,
                                   started_at=NOW, posted_within_hours=24, location_pending=True)
        assert any("Bath" in c["label"] and "Bristol" in c["label"]
                   for c in card["location_checks"])
        assert not pipeline.unchecked_location_conditions(checked, plan.model_copy(
            update={"conditions": []}))
    # The employer can still resolve the disagreement later.
    from dataclasses import replace
    group.copies.append(replace(group.main, source="career", location_text="Bath"))
    group.source_kinds["career"] = "employer"
    assert travel.job_point(group).town == "Bath"


@pytest.mark.parametrize(("path", "notes", "country", "towns"), [
    ("bath-role", "J0 Work here. https://jobs.test/bath-role", "GB", ["Bath"]),
    ("bath-role", "J0 Town unclear.\nJ1 Work in Bath.", "GB", ["Bath"]),
    ("role?near=Bath", "J0 Work in Bath.", "GB", ["Bath"]),
    ("bathing-role", "J0 Work in Bath.", "GB", ["Bath"]),
    ("bath-role", "J0 Work in Bath.", "US", ["Bath"]),
    ("bath-role", "J0 Work in Bath or Bristol.", "GB", ["Bath", "Bristol"]),
    ("bristol-role", "J0 Work in Bristol.", "GB", ["Bristol"]),
])
def test_unconfirmed_towns_do_not_displace_a_known_workplace(path, notes, country, towns):
    from jobcu import travel

    group, = jobs(("Bristol", "GB"))
    group.main.url = "https://jobs.test/" + path
    group.main.description_is_complete = False
    reader = Researcher([notes], [[{**online("J0", towns), "country": country}]])
    jobplace.find_online(reader, [group], [0])
    assert travel.job_point(group).town == "Bristol"


def test_conflicting_workplaces_are_rechecked_from_only_that_jobs_notes_without_searching_again():
    groups = jobs(("Germany", "DE"), ("Germany", "DE"))
    client = Researcher(["JOB J0\nMunich.\nJOB J1\nBremen."], [
        [online("J0", ["Munich"]), online("J1", ["Munich"]), online("J1", ["Bremen"])],
        [online("J1", ["Bremen"])]])
    result = jobplace.find_online(client, groups, [0, 1])
    assert result.asked == {0, 1} and groups[1].place_from_web == ["Bremen"]
    assert len(client.prompts) == 1 and len(client.structure_prompts) == 2
    assert "Munich" not in client.structure_prompts[-1] and "J0" not in client.structure_prompts[-1]


def test_an_unresolved_conflict_is_never_saved_as_an_unsuccessful_lookup():
    groups = jobs(("Germany", "DE"), ("Germany", "DE"))
    rows = [online("J1", ["Bremen"]), online("J1", found=False)]
    client = Researcher(["JOB J0\nMunich.\nJOB J1\nBremen."], [
        [online("J0", ["Munich"]), *rows], rows])
    saved = {}
    result = jobplace.find_online(client, groups, [0, 1], on_evidence=saved.__setitem__)
    assert result.asked == set(saved) == {0}
    assert groups[1].place_from_web is None and groups[1].link_from_web is None
    assert client.notifications == [jobplace.INCOMPLETE_CHECKS]


def test_a_skipped_workplace_with_a_cited_paragraph_gets_one_more_chance():
    groups = jobs(("Germany", "DE"))
    client = Researcher(["JOB J0\nBremen. https://jobs.test/a"], [[], [online("J0", ["Bremen"])]])
    jobplace.find_online(client, groups, [0])
    assert groups[0].place_from_web == ["Bremen"] and len(client.prompts) == 1


def test_an_outage_during_an_isolated_retry_preserves_other_answers_and_stops_new_calls():
    class FailsOnRetry(Researcher):
        def generate(self, output, **request):
            if self.structure_prompts:
                raise AIUnavailable("Offline")
            return super().generate(output, **request)

    groups = jobs(*[("Germany", "DE")] * 6)
    client = FailsOnRetry(["JOB J0\nMunich.\nJOB J1\nBremen."], [
        [online("J0", ["Munich"]), online("J1", ["Munich"]), online("J1", ["Bremen"])]])
    saved, cache = {}, {}
    jobplace.find_online(client, groups, list(range(6)), on_evidence=saved.__setitem__,
                         research_cache=cache)
    assert 0 in saved and 1 not in saved and 5 not in saved
    assert len(client.prompts) == 1 and cache
