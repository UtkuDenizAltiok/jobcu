import json
import re

import pytest

from jobcu import relevance, scoring
from jobcu.ai.base import ProviderAdapter, RawReply, Usage
from jobcu.ai.client import AIClient
from jobcu.dedupe import group_duplicates
from jobcu.location import LocationPlan
from jobcu.profile import LanguageSkill, Profile, WorkRight
from jobcu.relevance import quick_pass
from jobcu.scoring import JobScore, LanguageAsked, finish, score_groups, sponsorship_deductions
from jobcu.settings import Settings
from jobcu.sources.base import FoundJob

PROFILE = Profile.model_validate({
    "summary": "Hardware engineer.", "current_or_last_role": None, "field": "Electronics",
    "skills": [], "technical_areas": [], "years_full_time_experience": 0,
    "years_student_or_part_time_experience": 2, "experience_note": "", "seniority": "junior",
    "education": [], "languages": [], "target_roles": ["Hardware Engineer"],
    "target_fields": [], "preferences": [], "work_mode_preference": "not_stated",
    "dealbreakers": [], "work_authorisation": None, "ignored_as_application_specific": [],
})
PLAN = LocationPlan(text="", understood_as="Anywhere.", countries=["DE"], places=[],
                    not_checked_yet=[], outside_supported_area=[], broad=True)


def score_json(job_id, role=30, **evidence):
    return {"job_id": job_id, "ad_language": "English", "languages_asked": [],
            "requirement_checks": [],
            "years_required": None, "doctorate": "not_required",
            "citizenship_or_clearance": "no_such_requirement",
            "citizenship_or_clearance_words": "", "role_and_skills": role, "seniority": 15,
            "hard_requirements": 15, "location_and_preferences": 8, "reasons": ["Good match"],
            "job_type": "unclear", "work_mode": "hybrid", "fully_remote": False, **evidence}


class Scripted(ProviderAdapter):
    def __init__(self, answer):
        super().__init__("fake")
        self.answer = answer
        self.prompts = []

    def complete_json(self, **request):
        self.prompts.append(request["prompt"])
        return RawReply(json.dumps(self.answer(request)), Usage(1, 1))

    def list_models(self):
        return []


def client(adapter):
    settings = Settings()
    settings.ai.provider = "gemini"
    settings.ai.model = "m"
    return AIClient(settings, adapter=adapter)


def groups(*titles):
    jobs = [FoundJob(source="s", source_job_id=str(i), url="https://x", title=t,
                     company=f"C{i}", description="Ad text") for i, t in enumerate(titles)]
    return group_duplicates(jobs, {"s": "job_board"})


def test_total_is_added_up_in_code_and_parts_are_kept_within_their_maximum():
    raw = JobScore.model_validate({**score_json("J1", role=55), "reasons": ["a", "b", "c", "d"]})
    result = finish(raw, PROFILE)
    assert result["parts"]["role_and_skills"] == 40
    assert result["score"] == 40 + 15 + 15 + 15 + 8 and result["limits"] == []
    assert result["reasons"] == ["a", "b", "c"]
    assert result["job_type"] is None and result["work_mode"] == "hybrid"


# A made-up person: fluent English, basic German, native Turkish, no full-time years yet.
SPEAKER = PROFILE.model_copy(update={
    "languages": [
        LanguageSkill(language="English", level_as_written="Fluent", cefr="C1",
                      cefr_is_estimate=True),
        LanguageSkill(language="German", level_as_written="Basic", cefr="A2",
                      cefr_is_estimate=True),
        LanguageSkill(language="Turkish", level_as_written="Native", cefr="native",
                      cefr_is_estimate=False),
    ],
    "years_full_time_experience": 0.0,
})


def asked(language, level, must_have=True):
    return {"language": language, "level": level, "must_have": must_have}


def scored(profile=SPEAKER, **evidence):
    raw = score_json("J1", role=39, **evidence)
    raw.update({"seniority": 18, "hard_requirements": 15, "location_and_preferences": 9})
    return finish(JobScore.model_validate(raw), profile)


def test_a_language_two_levels_above_gives_no_language_points_and_limits_the_total_to_80():
    # Fictional ad asks for German B2+; the person has A2.
    result = scored(ad_language="German",
                    languages_asked=[asked("German", "B2"), asked("English", "B2")])
    assert result["parts"]["languages"] == 0
    assert result["score"] == 80  # the parts add up to 81
    assert result["limits"] == [{"at": 80, "why": "German B2 required, you have A2"}]
    assert result["required_languages"] == ["German B2", "English B2"]
    assert result["notes"] == []  # the ad said what it needs


@pytest.mark.parametrize("field", ["Electronics", "Nursing", "Teaching"])
@pytest.mark.parametrize(("required", "maximum"), [("B2", 80), ("C1", 75), ("C2", 75)])
def test_required_language_gap_limits_are_general_and_distinguish_two_from_three_levels(
        field, required, maximum):
    person = SPEAKER.model_copy(update={"field": field, "target_roles": [field]})
    result = scored(profile=person, languages_asked=[asked("German", required)])
    assert result["parts"]["languages"] == 0  # point deductions stay the same
    assert result["score"] == maximum
    assert result["limits"][0]["why"] == f"German {required} required, you have A2"


def test_multiple_required_languages_keep_the_stricter_gap_limit():
    person = SPEAKER.model_copy(update={"languages": [
        *SPEAKER.languages,
        LanguageSkill(language="French", level_as_written="Basic", cefr="A2",
                      cefr_is_estimate=False),
    ]})
    result = scored(profile=person, languages_asked=[asked("German", "B2"), asked("French", "C1")])
    assert result["score"] == 75
    assert [limit["at"] for limit in result["limits"]] == [75, 80]


def test_degree_limit_remains_stronger_than_experience_and_language_limits():
    raw = score_json("J1", role=40, seniority=5, hard_requirements=15,
                     location_and_preferences=10, doctorate="required_person_lacks_it",
                     languages_asked=[asked("German", "B2")])
    result = finish(JobScore.model_validate(raw), SPEAKER)
    assert result["score"] == 50
    assert [limit["at"] for limit in result["limits"]] == [50, 65, 80]


def test_one_level_short_or_only_a_plus_costs_some_language_points_but_sets_no_limit():
    one_short = scored(languages_asked=[asked("German", "B1")])
    assert one_short["parts"]["languages"] == 8 and one_short["limits"] == []
    a_plus = scored(languages_asked=[asked("German", "C1", must_have=False)])
    assert a_plus["parts"]["languages"] == 12 and a_plus["limits"] == []
    assert a_plus["required_languages"] == ["German C1 (a plus)"]
    met = scored(languages_asked=[asked("english", "C1"), asked("Turkish (native)", "C2")])
    assert met["parts"]["languages"] == 15


def test_a_language_the_ad_lets_someone_learn_instead_is_a_gap_not_a_blocker():
    # "Fluent English and German language skills (or strong commitment to learn)" was read as
    # German required and limited the total; a recruiter reads German to be learned on the job.
    # The reading rule says so wherever an ad's languages are read: scoring and the ad found online.
    from jobcu import jobplace

    for prompt in (scoring.SYSTEM_PROMPT, jobplace.STRUCTURE_SYSTEM):
        assert scoring.MUST_HAVE_RULES in prompt
    assert "a commitment or willingness to learn it instead" in scoring.MUST_HAVE_RULES
    # Read that way, the language costs points but never limits the total, in any ad language;
    # the ad requires English to work in, so German to be learned is a plus in either.
    for ad_language in ("English", "German"):
        learnable = scored(ad_language=ad_language, languages_asked=[
            asked("English", "C1"), asked("German", "C1", must_have=False)])
        assert learnable["parts"]["languages"] == 12 and learnable["limits"] == []
    required = scored(ad_language="English", languages_asked=[asked("German", "C1")])
    assert required["limits"] == [{"at": 75, "why": "German C1 required, you have A2"}]


def test_a_language_wished_for_in_its_own_ad_counts_as_the_language_of_the_work():
    # Search 15: a German ad wishing for good German gave someone two levels short 12 of 15
    # (and the job 89), where the same ad saying nothing about German gives 5.
    wished = scored(ad_language="German", languages_asked=[asked("German", "B2", must_have=False),
                                                           asked("English", "B2", must_have=False)])
    silent = scored(ad_language="German", languages_asked=[asked("English", "B2")])
    assert wished["parts"]["languages"] == silent["parts"]["languages"] == 5
    assert wished["limits"] == []  # still no limit: the ad doesn't require it
    one_short = scored(ad_language="German", languages_asked=[asked("German", "B1", False)])
    assert one_short["parts"]["languages"] == 10
    # Wished for in an ad written in another language, it stays a plus.
    english_ad = scored(ad_language="English", languages_asked=[asked("German", "B2", False)])
    assert english_ad["parts"]["languages"] == 12


def test_an_ad_that_requires_another_language_to_work_in_makes_its_own_a_plus():
    # Search 25: one vacancy posted in English and in German, both "fluent English; German is
    # a plus", gave 12 of 15 in English and 5 in German. A required working language names the
    # language of the work; the ad's own language, wished for, is then a plus like any other.
    for ad_language in ("English", "German"):
        result = scored(ad_language=ad_language, languages_asked=[
            asked("English", "C1"), asked("German", "B2", must_have=False)])
        assert result["parts"]["languages"] == 12 and result["limits"] == []
        assert result["notes"] == []
    # A required language below working level says nothing about the language of the work.
    basic = scored(ad_language="German", languages_asked=[
        asked("English", "B1"), asked("German", "B2", must_have=False)])
    assert basic["parts"]["languages"] == 5
    # Any pair of languages: a French ad requiring fluent English, French a plus.
    french = scored(ad_language="French", languages_asked=[
        asked("English", "C1"), asked("French", "B2", must_have=False)])
    assert french["parts"]["languages"] == 12


def test_an_ad_written_in_german_that_names_no_level_is_low_but_not_zero():
    result = scored(ad_language="German", languages_asked=[asked("English", "B2")])
    assert result["parts"]["languages"] == 5 and result["limits"] == []
    assert result["notes"] == [
        "The ad is written in German and doesn't say what level it needs"]
    no_german_needed = scored(ad_language="German",
                              languages_asked=[asked("German", "not_needed")])
    assert no_german_needed["parts"]["languages"] == 15 and no_german_needed["notes"] == []
    unknown_language = scored(ad_language="Dutch")
    assert unknown_language["parts"]["languages"] == 3


def test_a_language_the_cv_does_not_name_is_not_spoken():
    result = scored(languages_asked=[asked("French", "B2")])
    assert result["limits"] == [{"at": 75, "why": "French B2 required, not in your CV"}]
    # Documents that name no language at all can't be compared with the ad.
    assert scored(profile=PROFILE, ad_language="German")["parts"]["languages"] == 15


def test_a_profile_without_languages_compares_none_and_the_card_says_so():
    # Search 22: a profile read without its languages gave all 535 jobs full language points
    # and no card showed that nothing had been compared.
    asks = scored(profile=PROFILE, languages_asked=[asked("German", "C1")])
    assert asks["parts"]["languages"] == 15 and asks["limits"] == []
    assert scoring.NO_LANGUAGES_NOTE in asks["notes"]
    needs_none = scored(profile=PROFILE, languages_asked=[asked("German", "not_needed")])
    assert scoring.NO_LANGUAGES_NOTE not in needs_none["notes"]


def test_languages_named_in_the_cvs_own_language_are_recognised():
    # A German CV says "Englisch" and "Deutsch"; scoring names the ad's languages in English.
    german_cv = PROFILE.model_copy(update={"languages": [
        LanguageSkill(language="Englisch", level_as_written="verhandlungssicher", cefr="C1",
                      cefr_is_estimate=True),
        LanguageSkill(language="Deutsch (Muttersprache)", level_as_written="Muttersprache",
                      cefr="native", cefr_is_estimate=False),
    ]})
    result = scored(profile=german_cv, ad_language="German",
                    languages_asked=[asked("English", "B2"), asked("German", "C2")])
    assert result["limits"] == [] and result["parts"]["languages"] == 15
    polish_cv = PROFILE.model_copy(update={"languages": [
        LanguageSkill(language="niemiecki", level_as_written="A2", cefr="A2",
                      cefr_is_estimate=False)]})
    short = scored(profile=polish_cv, languages_asked=[asked("German", "B2")])
    assert short["limits"] == [{"at": 80, "why": "German B2 required, you have A2"}]


def test_the_owners_limits_for_citizenship_doctorate_and_experience():
    blocked = scored(citizenship_or_clearance="required_definitely_out_of_reach",
                     citizenship_or_clearance_words="UK nationals only")
    assert blocked["score"] == 30
    assert blocked["limits"] == [{"at": 30, "why": "UK nationals only: out of reach for you"}]
    unclear = scored(citizenship_or_clearance="required_possible_or_unclear")
    assert unclear["limits"] == []
    assert scored(doctorate="required_person_lacks_it")["score"] == 50
    assert scored(doctorate="required_person_has_it")["limits"] == []
    assert scored(years_required=2)["limits"] == []
    # Fictional graduate is four years short of an explicit experience requirement.
    four = scored(years_required=4)
    assert four["score"] == 80 and four["limits"][0]["why"] == (
        "Asks for 4+ years of experience, you have no full-time years yet")
    five = scored(years_required=5)
    assert five["score"] == 75 and five["limits"][0]["why"] == (
        "Asks for 5+ years of experience, you have no full-time years yet")
    assert scored(years_required=8)["score"] == 60
    # Years the person already has count: 6 full-time years against 8 asked is 2 short.
    senior = SPEAKER.model_copy(update={"years_full_time_experience": 6.0})
    assert scored(profile=senior, years_required=8)["limits"] == []
    assert scored(profile=senior, years_required=10)["score"] == 80


def test_the_lowest_limit_wins_and_every_reason_is_kept():
    result = scored(years_required=8, citizenship_or_clearance="required_definitely_out_of_reach",
                    languages_asked=[asked("German", "C1")])
    assert result["score"] == 30
    assert [limit["at"] for limit in result["limits"]] == [30, 60, 75]


def test_a_low_total_is_not_raised_by_a_limit():
    raw = score_json("J1", role=28, seniority=2, hard_requirements=12,
                     location_and_preferences=1, years_required=5)
    assert finish(JobScore.model_validate(raw), SPEAKER)["score"] == 28 + 2 + 15 + 12 + 1


OTHER_GAPS = "; other gaps lower it further"


@pytest.mark.parametrize(("role", "hard", "total", "why"), [
    (36, 15, 36 + 15 + 15 + 15 + 8, None),  # the person's own kind of work: no limit
    (28, 15, 80, "A neighbouring specialisation, or clear gaps in the main work"),
    (30, 15, 80, "A neighbouring specialisation, or clear gaps in the main work"),
    # From 31 points the maximum rises with every point towards the uncapped band, so jobs
    # that are close to the person's work don't all show the same number.
    (31, 15, 83, "Close to your work, with some gaps in the main tasks"),
    (33, 15, 33 + 15 + 15 + 15 + 8, None),  # the parts add up to less than its maximum of 89
    (34, 15, 34 + 15 + 15 + 15 + 8, None),
    # Below 28 points the maximum (57, 45 and 30 here) is for a job whose other parts are all
    # full; these lack 12 points elsewhere, and their share comes off it.
    (24, 15, 52, "A related job, its daily tasks partly different from yours" + OTHER_GAPS),
    (12, 15, 41, "Only loosely related to your work" + OTHER_GAPS),
    (5, 15, 27, "Another field than yours" + OTHER_GAPS),
    (34, 8, 55, "A requirement you clearly don't meet"),  # e.g. a placement only for students
])
def test_a_job_that_fits_only_partly_is_limited_by_the_rubric_s_own_bands(role, hard, total,
                                                                          why):
    raw = score_json("J1", role=role, hard_requirements=hard)
    result = finish(JobScore.model_validate(raw), SPEAKER)
    assert result["score"] == total
    # A limit above what the parts add up to is still named: it says what kind of fit this is.
    band = {33: "Close to your work, with some gaps in the main tasks",
            34: "Very close to your work, with small gaps"}.get(role)
    expected = ([why] if why else []) + ([band] if band else [])
    assert [limit["why"] for limit in result["limits"]] == expected


def related(role, **parts):
    full = {"seniority": 20, "hard_requirements": 15, "location_and_preferences": 10}
    raw = score_json("J1", role=role, **{**full, **parts})
    return finish(JobScore.model_validate(raw), SPEAKER)


def test_role_points_inside_the_related_band_order_its_jobs():
    # One maximum for the band showed RF design beside the person's field and a field-service
    # post as the same 60. Now it rises with every point, and no related job passes 60.
    scores = [related(role)["score"] for role in range(18, 28)]
    assert scores == list(range(51, 61))
    assert related(27)["limits"] == [{"at": 60, "why": scoring.RELATED}]
    assert related(28)["score"] == 80  # the next band: the same kind of work with gaps


def test_a_related_job_with_other_gaps_scores_below_one_that_fits_otherwise():
    # Its maximum is 18 to 27 points under what its parts add up to, so without this a job
    # asking for far more experience, or a language the person lacks, kept the band's maximum.
    level = related(22, seniority=8)
    language = related(22, languages_asked=[asked("German", "C1")])
    assert related(22)["score"] == 55
    assert level["score"] == round(55 * (82 - 12) / 82) == 47
    assert language["score"] < 55 and language["limits"][0]["why"].endswith(OTHER_GAPS)
    # Two shortfalls stay below one, whatever the role points.
    assert level["score"] < related(18)["score"]


def test_the_other_gaps_count_only_below_the_same_kind_of_work():
    # From 28 points the maxima are close to what a full job adds up to, so the total already
    # counts the other parts: a neighbouring job at the person's level keeps its 80.
    assert related(30, seniority=17, location_and_preferences=7)["score"] == 80
    assert related(30, seniority=8)["score"] == 30 + 8 + 15 + 15 + 10


def test_completed_scores_reach_checkpoint_before_a_later_batch_fails():
    from jobcu.ai.base import AIAuthError

    def answer(request):
        if "JOB J1" in request["prompt"]:
            raise AIAuthError("Fictional later failure")
        return {"scores": [score_json("J0")]}

    ai = client(Scripted(answer))
    ai.parallel_requests = 1
    saved = {}
    with pytest.raises(AIAuthError):
        score_groups(ai, PROFILE, PLAN, groups("Engineer", "Engineer II"), [0, 1],
                     batch_size=1, on_result=lambda i, value: saved.__setitem__(i, value))
    assert set(saved) == {0} and "evidence" in saved[0]


def test_scores_in_an_incomplete_answer_survive_a_failed_single_job_fallback():
    from jobcu.ai.base import AIAuthError

    def answer(request):
        if "JOB J0" not in request["prompt"]:
            raise AIAuthError("Fictional fallback failure")
        return {"scores": [score_json("J0")]}

    ai, saved = client(Scripted(answer)), {}
    with pytest.raises(AIAuthError):
        score_groups(ai, PROFILE, PLAN, groups("Engineer", "Engineer II"), [0, 1],
                     batch_size=2, on_result=lambda i, value: saved.__setitem__(i, value))
    assert set(saved) == {0}


def test_completed_preliminary_checks_survive_a_later_batch_failure(monkeypatch):
    from jobcu import relevance
    from jobcu.ai.base import AIAuthError

    monkeypatch.setattr(relevance, "BATCH_SIZE", 1)
    def answer(request):
        if "J1 |" in request["prompt"]:
            raise AIAuthError("Fictional later screening failure")
        return {"clearly_unrelated": ["J0"], "places": []}

    ai, saved = client(Scripted(answer)), {}
    ai.parallel_requests = 1
    with pytest.raises(AIAuthError):
        quick_pass(ai, PROFILE, groups("Driver", "Engineer"), [0, 1],
                   on_result=lambda i, unrelated, towns: saved.__setitem__(i, unrelated))
    assert saved == {0: True}  # the unanswered job is not claimed to have been screened


@pytest.mark.parametrize("problem", ["AIRefused", "AIOutputTruncated", "AIInvalidOutput"])
def test_a_failed_batch_is_asked_job_by_job_so_one_bad_ad_leaves_only_itself_unscored(problem):
    from jobcu.ai import base

    def answer(request):
        ids = re.findall(r"JOB (J\d+)", request["prompt"])
        if "J1" in ids:  # the one ad the provider won't answer about
            raise getattr(base, problem)("Fictional refusal")
        return {"scores": [score_json(job) for job in ids]}

    adapter, notes = Scripted(answer), []
    ai = client(adapter)
    ai.parallel_requests, ai.notify = 1, notes.append
    found = groups("Hardware Engineer", "Electronics Engineer", "Test Engineer")
    results = score_groups(ai, PROFILE, PLAN, found, [0, 1, 2], batch_size=3)
    assert set(results) == {0, 2}
    # The batch, then each job on its own (a cut-off answer is first retried with more room).
    alone = [re.findall(r"JOB (J\d+)", prompt) for prompt in adapter.prompts]
    assert ["J0"] in alone and ["J1"] in alone and ["J2"] in alone
    assert notes == [scoring.NOT_SCORED]


@pytest.mark.parametrize("problem", ["AIRefused", "AIOutputTruncated", "AIInvalidOutput"])
def test_a_failed_quick_check_batch_is_halved_and_the_bad_ad_stays_in_the_search(problem):
    from jobcu.ai import base

    def answer(request):
        ids = re.findall(r"^(J\d+) \|", request["prompt"], re.M)
        if "J1" in ids:  # the one ad the provider won't answer about
            raise getattr(base, problem)("Fictional refusal")
        return {"clearly_unrelated": [job for job in ids if job == "J2"], "places": []}

    adapter = Scripted(answer)
    ai = client(adapter)
    ai.parallel_requests = 1
    result = quick_pass(ai, PROFILE, groups("Engineer", "Engineer II", "Driver"), [0, 1, 2])
    assert result.unrelated == [2]  # J1 was never judged, so it is kept
    asked = [re.findall(r"^(J\d+) \|", prompt, re.M) for prompt in adapter.prompts]
    assert ["J1"] in asked and ["J0"] in asked and ["J2"] in asked


def test_every_job_in_a_batch_gets_a_score_even_if_the_ai_skips_one():
    def answer(request):
        ids = re.findall(r"JOB (J\d+)", request["prompt"])
        return {"scores": [score_json(ids[0])]}  # always leaves out the other jobs

    adapter = Scripted(answer)
    found = groups("Hardware Engineer", "Electronics Engineer")
    results = score_groups(client(adapter), PROFILE, PLAN, found, [0, 1], batch_size=2)
    assert set(results) == {0, 1}
    assert len(adapter.prompts) == 2  # the skipped job was asked about on its own


def test_scoring_prompt_includes_the_profile_and_marks_short_ads():
    adapter = Scripted(lambda r: {"scores": [score_json("J0")]})
    score_groups(client(adapter), PROFILE, PLAN, groups("Hardware Engineer"), [0])
    prompt = adapter.prompts[0]
    assert "Hardware Engineer" in prompt and "THE PERSON'S PROFILE" in prompt
    assert "only the start of the ad is available" in prompt


def test_a_job_known_only_by_its_title_says_so_in_the_prompt():
    # A career site may list its jobs but keep their ads behind a human check.
    adapter = Scripted(lambda r: {"scores": [score_json("J0")]})
    found = group_duplicates([FoundJob(source="s", source_job_id="0", url="https://x",
                                       title="Graduate Electronics Engineer", company="C0")],
                             {"s": "employer"})
    score_groups(client(adapter), PROFILE, PLAN, found, [0])
    assert "only the title, employer and place are known" in adapter.prompts[0]


def test_a_clipped_full_ad_is_an_excerpt_not_complete_evidence():
    from jobcu.scoring import MAX_DESCRIPTION_CHARS

    adapter = Scripted(lambda r: {"scores": [score_json("J0")]})
    found = groups("Hardware Engineer")
    found[0].copies[0].description = "a" * MAX_DESCRIPTION_CHARS + "UNSEEN_REQUIREMENT"
    found[0].copies[0].description_is_complete = True
    result = score_groups(client(adapter), PROFILE, PLAN, found, [0])
    assert "only the start of the ad is available" in adapter.prompts[0]
    assert "UNSEEN_REQUIREMENT" not in adapter.prompts[0]
    assert "Only part of this lengthy ad was read for scoring" in result[0]["notes"]


@pytest.mark.parametrize(("title", "wanted", "kept"), [
    ("Contract Power Electronics Engineer", ["full_time_permanent", "fixed_term"], True),
    ("Hardware Engineer", ["full_time_permanent"], True),
    ("Registered Nurse (Night Shift)", ["full_time_permanent"], True),
    ("Hardware Engineer Intern", ["full_time_permanent"], False),
    ("Hardware Engineer Intern", None, True),
    ("Hardware Sales Manager", ["full_time_permanent"], False),
    ("Senior Hardware", ["full_time_permanent"], False),
])
def test_the_first_check_cannot_drop_the_person_s_own_job_titles(title, wanted, kept):
    own = ["Power Electronics Engineer", "Hardware Engineer", "Registered Nurse", "Primary Teacher"]
    assert relevance.names_own_title(title, own, wanted) is kept


def test_quick_pass_only_accepts_ids_it_was_given():
    adapter = Scripted(lambda r: {"clearly_unrelated": ["J1", "J99", "nonsense"], "places": []})
    found = groups("Hardware Engineer", "Nurse")
    assert quick_pass(client(adapter), PROFILE, found, [0, 1]).unrelated == [1]


def country_only(title, text, where="Deutschland", job_id="0"):
    return FoundJob(source="adzuna", source_job_id=job_id, url="https://x", title=title,
                    company="Rosenxt", location_text=where, country="DE", description=text)


def test_the_quick_pass_reads_the_town_an_ad_names_when_its_site_gave_only_a_country():
    jobs = [
        country_only("Hardwareentwickler (m/w/d)", "Zur Verstärkung unseres Teams suchen wir am "
                     "Standort in Wietmarschen-Lohne einen Hardwareentwickler.", job_id="0"),
        country_only("Elektroniker (m/w/d)", "Wir suchen Verstärkung in Bremen.", job_id="1"),
        country_only("Engineer", "An exciting role.", job_id="2"),  # names no town
        country_only("Nurse", "Pflege in Köln.", job_id="3"),  # unrelated: not asked about
        FoundJob(source="s", source_job_id="4", url="https://x", title="Engineer",
                 location_text="Dresden", country="DE", description="Kommen Sie nach Leipzig!"),
    ]
    found = group_duplicates(jobs, {"adzuna": "aggregator", "s": "job_board"})
    order = {group.main.source_job_id: i for i, group in enumerate(found)}
    j = {key: f"J{index}" for key, index in order.items()}
    answer = {"clearly_unrelated": [j["3"]], "places": [
        {"id": j["0"], "places": ["Wietmarschen-Lohne"]},
        # Guesses are dropped: a town the text doesn't name, a country, an unrelated job's town.
        {"id": j["1"], "places": ["Hamburg", "Deutschland", "Bremen"]},
        {"id": j["2"], "places": ["Munich"]},
        {"id": j["3"], "places": ["Köln"]},
        {"id": j["4"], "places": ["Leipzig"]},  # its site already said Dresden
    ]}
    adapter = Scripted(lambda r: answer)
    result = quick_pass(client(adapter), PROFILE, found, list(range(len(found))))
    (prompt,) = adapter.prompts
    marked = re.findall(r"^(J\d+) \|.*\| WHERE\?$", prompt, re.MULTILINE)
    assert sorted(marked) == sorted(j[key] for key in ("0", "1", "2", "3"))
    assert result.unrelated == [order["3"]]
    assert result.places == {order["0"]: ["Wietmarschen-Lohne"], order["1"]: ["Bremen"],
                             order["2"]: [], order["3"]: []}


def test_quick_pass_reads_the_town_named_in_another_merged_copys_title():
    from jobcu.dedupe import JobGroup

    # Country-only listings merged into one group: the longest copy omits the town, while a
    # merged copy names the town in its title ("... - Ulm, DE").
    primary = country_only("Ward Nurse gesucht", "North Clinic is a modern healthcare provider "
                           "with strong clinical teams across Europe.", job_id="10")
    primary.company = "North Clinic"
    with_city = country_only("Ward Nurse - Ulm, DE", "North Clinic is a modern provider.",
                             job_id="11")
    with_city.company = "North Clinic"
    group = JobGroup([primary, with_city], source_kinds={"adzuna": "aggregator"})
    adapter = Scripted(lambda r: {"clearly_unrelated": [],
                                  "places": [{"id": "J0", "places": ["Ulm", "Munich"]}]})
    result = quick_pass(client(adapter), PROFILE, [group], [0])
    assert "Ward Nurse - Ulm, DE" in adapter.prompts[0]
    assert result.places == {0: ["Ulm"]}


@pytest.mark.parametrize("title", ["Hardware Engineer", "Ward Nurse", "Primary Teacher"])
@pytest.mark.parametrize("quote", ["Workplace: Munich", "", "Workplace: Hamburg",
                                   "A later workplace: Munich"])
def test_known_feed_place_needs_its_own_supplied_workplace_quote(title, quote):
    job = country_only(title, "Workplace: Munich. Our head office is in Hamburg. "
                       + "x" * 300 + " A later workplace: Munich", where="Berlin")
    job.company = "Fictional Employer"
    found = group_duplicates([job], {"adzuna": "aggregator"})
    adapter = Scripted(lambda r: {"clearly_unrelated": [], "places": [
        {"id": "J0", "places": ["Munich"], "ad_words": quote}]})
    result = quick_pass(client(adapter), PROFILE, found, [0])
    assert result.places == ({0: ["Munich"]} if quote == "Workplace: Munich" else {})
    assert len(adapter.prompts) == 1
    assert "Source location: Berlin" in adapter.prompts[0]
    assert "A later workplace" not in adapter.prompts[0]


def test_employer_page_becomes_the_main_link_unless_it_is_an_agency():
    from datetime import UTC, datetime

    from jobcu.pipeline import build_card

    def card_for(company):
        job = FoundJob(source="s", source_job_id="1", url="https://board.test/1",
                       title="Hardware Engineer", company=company,
                       employer_url="https://careers.example/1")
        group = group_duplicates([job], {"s": "job_board"})[0]
        return build_card(group, job_id=1, is_new=True, state=None, scored=None, plan=PLAN,
                          source_names={"s": "Board"}, possible_duplicate_of=None,
                          started_at=datetime.now(UTC), posted_within_hours=24)

    employer = card_for("Acme GmbH")
    assert employer["main_link"] == {"source": "Employer's site", "url": "https://careers.example/1",
                                     "direct": True}
    assert employer["also_on"] == [{"source": "Board", "url": "https://board.test/1",
                                    "direct": False}]
    agency = card_for("Brunel GmbH")
    assert agency["main_link"]["source"] == "Board"


def test_a_career_site_job_links_to_the_employer_once():
    from datetime import UTC, datetime

    from jobcu.pipeline import build_card

    own = FoundJob(source="greenhouse", source_job_id="acme/1", url="https://careers.example/1",
                   title="Hardware Engineer", company="Acme", location_text="Dublin, Ireland",
                   employer_url="https://careers.example/1")
    board = FoundJob(source="s", source_job_id="9", url="https://board.test/9",
                     title="Hardware Engineer", company="Acme", location_text="Dublin, Ireland")
    group = group_duplicates([board, own], {"s": "job_board", "greenhouse": "employer"})[0]
    card = build_card(group, job_id=1, is_new=True, state=None, scored=None, plan=PLAN,
                      source_names={"s": "Board", "greenhouse": "Company career sites"},
                      possible_duplicate_of=None, started_at=datetime.now(UTC),
                      posted_within_hours=24)
    assert card["main_link"] == {"source": "Employer's site", "url": "https://careers.example/1",
                                 "direct": True}
    assert card["also_on"] == [{"source": "Board", "url": "https://board.test/9", "direct": False}]


def test_the_screen_shows_the_same_rubric_parts_as_the_scoring_prompt():
    from pathlib import Path

    import jobcu
    from jobcu.scoring import PARTS

    script = (Path(jobcu.__file__).parent / "web" / "app.js").read_text(encoding="utf-8")
    block = script.split("const SCORE_PARTS = [", 1)[1].split("];", 1)[0]
    shown = dict(re.findall(r'\["(\w+)", "[^"]+", (\d+)\]', block))
    assert {key: int(most) for key, most in shown.items()} == PARTS


def test_the_full_ad_found_online_replaces_what_the_summary_suggested():
    from jobcu.scoring import LanguageAsked, with_ad_read_online

    # A German summary with no level: low for languages, no limit.
    summary = scored(ad_language="German")
    assert summary["parts"]["languages"] == 5 and summary["limits"] == []
    # The full ad online asks for good German and 3 years: now limited, and the card says why.
    online = with_ad_read_online(summary, SPEAKER,
                                 [LanguageAsked(language="German", level="B2", must_have=True)],
                                 years_required=3)
    assert online["score"] == 80 and online["parts"]["languages"] == 0
    assert online["notes"] == [
        "Online evidence used to check requirements"]
    assert online["evidence"]["years_required"] == 3
    # Or it says English is the working language: the summary's guess goes away.
    english = with_ad_read_online(
        summary, SPEAKER, [LanguageAsked(language="German", level="not_needed", must_have=True)],
        years_required=None)
    assert english["parts"]["languages"] == 15 and english["score"] == summary["score"] + 10


def test_a_citizenship_found_in_the_full_ad_online_limits_the_score():
    # Search 9: Rolls-Royce's two Adzuna summaries scored 85 and 75; its own ads say UK
    # nationals only (30).
    from jobcu.scoring import LanguageAsked, with_ad_read_online

    summary = scored(ad_language="English")
    online = with_ad_read_online(
        summary, SPEAKER, [LanguageAsked(language="English", level="C1", must_have=True)],
        years_required=None, citizenship_or_clearance="required_definitely_out_of_reach",
        citizenship_or_clearance_words="UK nationals only", doctorate="required_person_lacks_it",
        unrelated_key="ignored")
    assert online["score"] == 30
    assert [limit["why"] for limit in online["limits"]] == [
        "UK nationals only: out of reach for you", "A doctorate (PhD) is required"]
    assert "unrelated_key" not in online["evidence"]


@pytest.mark.parametrize("field,role", [("Electronics", "Hardware Engineer"),
                                         ("Hospitality", "Pastry Chef")])
def test_full_ad_without_minimum_years_removes_a_stale_summary_requirement(field, role):
    from jobcu.scoring import with_ad_read_online

    person = PROFILE.model_copy(update={"field": field, "target_roles": [role]})
    summary = finish(JobScore.model_validate(score_json("J0", role=39, years_required=8)), person)
    assert summary["score"] == 60
    online = with_ad_read_online(summary, person, [], years_required=None)
    assert online["evidence"]["years_required"] is None
    assert online["limits"] == []
    assert online["score"] == sum(online["parts"].values())
    assert online["parts"] == summary["parts"]  # one evidence correction, no rubric retuning


def test_clearing_old_years_keeps_other_confirmed_blockers():
    from jobcu.scoring import with_ad_read_online

    summary = finish(JobScore.model_validate(score_json(
        "J0", role=39, years_required=8, doctorate="required_person_lacks_it")), PROFILE)
    online = with_ad_read_online(summary, PROFILE, [], years_required=None)
    assert online["score"] == 50
    assert online["limits"] == [{"at": 50, "why": "A doctorate (PhD) is required"}]


def test_the_ad_text_decides_the_job_type_when_the_job_site_leaves_it_open():
    from jobcu.pipeline import job_types_of

    def group_with(types):
        job = FoundJob(source="s", source_job_id="1", url="https://x", title="Engineer",
                       job_types=types)
        return group_duplicates([job], {"s": "job_board"})[0]

    contract = ["fixed_term", "freelance_or_contract", "part_time"]  # Adzuna's "contract"
    assert job_types_of(group_with(contract), {"job_type": "freelance_or_contract"}) == [
        "freelance_or_contract"]
    assert job_types_of(group_with(contract), None) == sorted(contract)
    # One clear type from the site stays; a reading the site contradicts doesn't count.
    assert job_types_of(group_with(["full_time_permanent"]), {"job_type": "part_time"}) == [
        "full_time_permanent"]
    assert job_types_of(group_with(contract), {"job_type": "full_time_permanent"}) == sorted(
        contract)
    assert job_types_of(group_with([]), {"job_type": "part_time"}) == ["part_time"]
    assert job_types_of(group_with([]), {"job_type": None}) == []
    assert job_types_of(group_with([]), {"job_type": "unclear"}) == []


def test_full_time_schedule_does_not_contradict_a_student_role():
    from jobcu.pipeline import job_types_of

    job = FoundJob(source="s", source_job_id="student", url="https://jobs.test/student",
                   title="Student Engineer",
                   job_types=["full_time_permanent", "fixed_term"])
    group = group_duplicates([job], {"s": "job_board"})[0]
    assert job_types_of(group, {"job_type": "internship_or_working_student"}) == [
        "internship_or_working_student"]
    # A full-time hint still contradicts an unsupported part-time reading.
    assert job_types_of(group, {"job_type": "part_time"}) == [
        "fixed_term", "full_time_permanent"]
    job.job_types = ["full_time_permanent"]
    assert job_types_of(group, {"job_type": "internship_or_working_student"}) == [
        "full_time_permanent"]


RIGHTS = SPEAKER.model_copy(update={"work_rights": [
    WorkRight(country="UK", now="unclear", later="no", basis="Eligible for a two-year visa"),
    WorkRight(country="DE", now="yes", later="unclear", basis="Stated right to work"),
    WorkRight(country="FR", now="no", later="no", basis="Would need sponsorship"),
]})


def placed(country, asked, profile=RIGHTS):
    raw = score_json("J1", role=39, right_to_work_required=asked,
                     right_to_work_words="" if asked == "not_stated" else "Fictional clause")
    raw.update({"seniority": 18, "hard_requirements": 15, "location_and_preferences": 9})
    return finish(JobScore.model_validate(raw), profile, ad_text="Fictional complete ad",
                  complete=True, country=country)


def test_a_lasting_right_to_work_clause_is_compared_with_the_stated_work_rights():
    lasting = placed("GB", "now_and_later")  # "no sponsorship now or in the future"
    assert lasting["limits"] == [{"at": 55, "why": (
        "Needs a lasting right to work in the United Kingdom without sponsorship; yours is "
        "time-limited")}]
    assert lasting["parts"]["hard_requirements"] <= 10 and lasting["score"] == 55 - 5
    # Asked only for now: an eligibility not yet granted stays unclear, not a blocker.
    now = placed("GB", "now")
    assert now["limits"] == [] and now["parts"]["hard_requirements"] == 14
    assert "Asks for the right to work in the United Kingdom; whether yours meets it is unclear" \
        in now["notes"]
    assert placed("FR", "now")["limits"][0]["why"] == (
        "Needs the right to work in France without visa sponsorship; your documents say you "
        "would need it")


@pytest.mark.parametrize("title", [
    "Lead Electronics Engineer (m/f/d)", "Principal Engineer R&D", "(Senior) Principal Scientist",
    "Head of Hardware Development", "Head Teacher", "Director of Nursing", "Chief Engineer",
    "Staff Engineer Device Development", "Staff Hardware Platform Engineer", "Ward Lead",
    # Search 15 scored a 7-years "Sr Staff" role at 60: three words stood between.
    "Sr Staff Analog IC Design Engineer", "Staff Mixed-Signal Digital Design Engineer - Cork",
    "Teamleiter Hardware Entwicklung", "Abteilungsleiter Pflege", "Leiter Entwicklung",
    "Projektleitung Elektrotechnik", "Senior/Principal Design Engineer",
    "Principal Engineer (Progression to Head of Engineering)",
])
@pytest.mark.parametrize("seniority,years", [("graduate_or_entry", 0), ("junior", 2)])
def test_a_leading_role_is_limited_for_someone_early_in_their_career(title, seniority, years):
    person = RIGHTS.model_copy(update={"seniority": seniority, "years_full_time_experience": years})
    limits = scoring.other_limits(JobScore.model_construct(**_no_evidence()), person, title)
    assert {"at": 50, "why": "A leading role, well above your experience"} in limits


@pytest.mark.parametrize("title", [
    "Senior Hardware Engineer", "Staff Nurse", "Head Office Administrator", "Print Head Engineer",
    "Lead-Acid Battery Engineer", "Lead Time Planner", "Halbleiter Entwickler",
    "Leiterplatten Designer", "Leitungsbau Monteur", "Principled Engineer",
    "Senior Ward Nurse - Intensive Care / Technical Lead Progression",
    "Senior Hardware Engineer (Progression to Technical Lead)",
    "Junior Developer - Path to Team Lead",
])
def test_other_titles_are_not_leading_roles(title):
    person = RIGHTS.model_copy(update={"seniority": "graduate_or_entry"})
    limits = scoring.other_limits(JobScore.model_construct(**_no_evidence()), person, title)
    assert not any(limit["at"] == 50 for limit in limits)


def test_experienced_people_and_jobs_without_a_title_have_no_such_limit():
    title = "Lead Electronics Engineer"
    senior = RIGHTS.model_copy(update={"seniority": "senior", "years_full_time_experience": 9})
    assert not scoring.other_limits(JobScore.model_construct(**_no_evidence()), senior, title)
    early = RIGHTS.model_copy(update={"seniority": "junior", "years_full_time_experience": 6})
    assert not scoring.other_limits(JobScore.model_construct(**_no_evidence()), early, title)
    person = RIGHTS.model_copy(update={"seniority": "graduate_or_entry"})
    assert not scoring.other_limits(JobScore.model_construct(**_no_evidence()), person, None)


def test_a_card_does_not_say_the_same_about_the_role_twice():
    raw = JobScore.model_validate(score_json("J1", role=20))
    result = finish(raw, RIGHTS, ad_text="Fictional ad.", complete=True, country="DE")
    result["evidence"]["role_checked_online"] = True
    again = scoring.judge(result, RIGHTS)
    assert again["reasons"][0] == "A related job, its daily tasks partly different from yours"
    assert "Daily tasks are only partly aligned" not in again["reasons"]


def test_online_posting_title_revealing_a_leading_role_limits_an_early_career_score():
    person = RIGHTS.model_copy(update={"seniority": "graduate_or_entry",
                                       "years_full_time_experience": 0})
    raw = JobScore.model_validate(score_json("J1", role=38, seniority=18, hard=15, loc=9, lang=15))
    summary = finish(raw, person, ad_text="Rewritten summary without seniority.", complete=False,
                     country="DE", title="Ward Nurse")
    assert summary["score"] >= 80
    updated = scoring.with_ad_read_online(
        summary, person, languages=[], years_required=5.0,
        online_title="Senior/Lead Ward Nurse",
    )
    assert updated["score"] <= 50
    assert {"at": 50, "why": "A leading role, well above your experience"} in updated["limits"]
    assert 'Posting title found online: "Senior/Lead Ward Nurse"' in updated["notes"]


def _no_evidence():
    return {"citizenship_or_clearance": "no_such_requirement", "doctorate": "not_required",
            "years_required": None, "citizenship_or_clearance_words": ""}


def test_only_uk_jobs_lose_points_over_sponsorship():
    def points(country, profile=RIGHTS, **evidence):
        return sum(d["points"] for d in sponsorship_deductions(
            {"job_country": country, **evidence}, profile))

    assert points("GB") == 5  # only eligible for a visa
    assert points("GB", sponsorship_confirmed=True) == 0  # the ad offers it
    assert points("GB", SPEAKER) == 5  # nothing stated
    # The owner's rule (2026-10-30): no penalty outside the UK, rights stated or not.
    for country in ("DE", "IE", "FR", "TR", None):
        assert points(country) == 0 and points(country, SPEAKER) == 0
    british = SPEAKER.model_copy(update={"work_rights": [
        WorkRight(country="GB", now="yes", later="yes", basis="British citizen")]})
    assert points("GB", british) == 0


def test_a_right_to_work_that_is_held_or_not_asked_for_costs_nothing():
    assert placed("DE", "now")["parts"]["hard_requirements"] == 15
    assert placed("GB", "not_stated")["parts"]["hard_requirements"] == 15
    assert placed("IE", "not_stated")["parts"]["hard_requirements"] == 15
    # A lasting right that isn't stated as lasting stays a note without a penalty.
    assert placed("DE", "now_and_later")["parts"]["hard_requirements"] == 15
    # When a person states their citizenship or permits without covering the job's country, an ad
    # that explicitly requires right to work without sponsorship is capped at 55 (no need to list
    # every country where sponsorship is needed).
    unlisted = placed("IE", "now")
    assert unlisted["limits"] == [{"at": 55, "why": (
        "Needs the right to work in Ireland without visa sponsorship; your documents "
        "don't list one there")}]
    # When a person states no citizenship or work rights at all, keep it as an unstated note.
    unstated = placed("IE", "now", SPEAKER)
    assert unstated["parts"]["hard_requirements"] == 15 and unstated["limits"] == []
    assert "Asks for the right to work in Ireland; yours there is not stated" in unstated["notes"]
    citizen = SPEAKER.model_copy(update={"free_movement_in_eu_eea": True})
    assert placed("FR", "now_and_later", citizen)["parts"]["hard_requirements"] == 15
    assert placed("GB", "now", citizen)["limits"][0]["at"] == 55


def test_online_notes_that_omit_a_right_to_work_clause_keep_the_one_in_the_ad():
    from jobcu.scoring import with_ad_read_online

    result = placed("GB", "now_and_later")
    again = with_ad_read_online(result, RIGHTS, [], None, right_to_work_required="not_stated",
                                right_to_work_words="")
    assert again["evidence"]["right_to_work_required"] == "now_and_later"
    assert again["limits"][0]["at"] == 55


def test_a_requirement_check_that_restates_the_right_to_work_clause_is_not_judged_twice():
    clause = "Must have the right to work in the UK without sponsorship now or in the future"
    restated = {"requirement": "Right to work in UK without sponsorship", "ad_words": clause,
                "profile_words": "Eligible for a two-year visa", "status": "not_met",
                "central_to_role": False}
    other = {"requirement": "Fictional licence", "ad_words": "A fictional licence",
             "profile_words": "", "status": "unclear", "central_to_role": False}

    def ad(asked):
        raw = score_json("J1", role=39, right_to_work_required=asked, right_to_work_words=clause
                         if asked != "not_stated" else "", requirement_checks=[restated, other])
        raw.update({"seniority": 18, "hard_requirements": 15, "location_and_preferences": 9})
        return finish(JobScore.model_validate(raw), RIGHTS,
                      ad_text=f"{clause}. A fictional licence.", complete=True, country="GB")

    lasting = ad("now_and_later")
    assert [limit["why"] for limit in lasting["limits"]] == [
        "Needs a lasting right to work in the United Kingdom without sponsorship; yours is "
        "time-limited"]
    assert "Fictional licence: could not be confirmed" in lasting["notes"]
    # Asked only for now, an eligibility is unclear: the model's own "not met" doesn't decide it.
    assert ad("now")["limits"] == []
    # Without the dedicated field, the check stays the only evidence, as before.
    assert ad("not_stated")["limits"][0]["why"] == (
        "Right to work in UK without sponsorship: not met by the stated profile")


def test_an_ad_found_online_in_two_versions_says_the_stricter_one_is_used():
    from jobcu.scoring import with_ad_read_online

    result = placed("DE", "not_stated")
    again = with_ad_read_online(result, RIGHTS, [LanguageAsked(**asked("German", "B2"))], 3,
                                versions_differ="German only in one version")
    assert ("Found online in versions that differ (German only in one version); the stricter "
            "one is used") in again["notes"]
    assert again["limits"][0]["why"] == "German B2 required, you have A2"
    long = with_ad_read_online(result, RIGHTS, [], None, versions_differ="word " * 40)
    assert len(next(n for n in long["notes"] if n.startswith("Found online"))) <= 150


def test_the_role_rubric_counts_entry_routes_by_discipline_and_never_lifts_other_work():
    # The person (2026-11-05): explicit junior, graduate and training-programme roles in their
    # discipline are worth a look even outside their specialist field; the same rubric reaches
    # scoring and the online role re-check.
    from jobcu import jobplace

    for prompt in (scoring.SYSTEM_PROMPT, jobplace.STRUCTURE_SYSTEM):
        assert scoring.ROLE_RULES in prompt
    rules = scoring.ROLE_RULES
    entry = rules[rules.index("Entry routes:"):]
    assert "graduate or trainee programme" in entry and "(28-35)" in entry
    for not_lifted in ("sales", "another profession", "technician", "field-service",
                       "Apprenticeships, internships, placements"):
        assert not_lifted in entry


def test_years_count_only_when_the_ads_own_words_state_an_amount():
    # A fictional power electronics ad asked for "strong experience" and named no number; the
    # model read 3 years and the card said "Asks for 3+ years".
    ad = ("Your profile: Strong experience in the development of power electronic components. "
          "Mindestens 3 Jahre Berufserfahrung im Bereich Leistungselektronik sind ein Plus.")

    def years(**answer):
        result = finish(JobScore.model_validate(score_json("J0", role=39, **answer)), PROFILE,
                        ad_text=ad, complete=True)
        return result["evidence"]["years_required"], [cap["why"] for cap in result["limits"]]

    assert years(years_required=3, years_words="Strong experience in the development") == (
        None, [])
    assert years(years_required=3, years_words="5+ years of experience") == (None, [])  # not in ad
    assert years(years_required=3, years_words="")[0] is None
    stated, limits = years(years_required=3, years_words="Mindestens 3 Jahre Berufserfahrung")
    assert stated == 3 and limits == [
        "Asks for 3+ years of experience, you have no full-time years yet"]
    assert years(years_required=None, years_words="") == (None, [])
    assert "years_words" in scoring.SYSTEM_PROMPT


def test_a_uk_card_without_the_sponsorship_deduction_says_that_the_ad_offers_it():
    # November 2026: a UK job showed no deduction and no reason; its ad offered sponsorship.
    ad = ("Design power converters in Harwell. Visa sponsorship is available for overseas "
          "applicants who require it.")
    raw = score_json("J1", role=38, visa_sponsorship="available_for_this_job",
                     visa_sponsorship_words="Visa sponsorship is available for overseas "
                                            "applicants who require it")
    said = 'The ad offers visa sponsorship: "Visa sponsorship is available for overseas ' \
           'applicants who require it"'
    offered = finish(JobScore.model_validate(raw), SPEAKER, ad_text=ad, complete=True,
                     country="GB")
    assert offered["deductions"] == [] and offered["notes"] == [said]
    # Without the offer the deduction says why; elsewhere nothing is said about sponsorship.
    silent = finish(JobScore.model_validate(score_json("J1", role=38)), SPEAKER,
                    ad_text=ad, complete=True, country="GB")
    assert [d["points"] for d in silent["deductions"]] == [5] and silent["notes"] == []
    german = finish(JobScore.model_validate(raw), SPEAKER, ad_text=ad, complete=True,
                    country="DE")
    assert german["deductions"] == [] and german["notes"] == []


@pytest.mark.parametrize(("role", "most"), [(30, 80), (32, 86), (35, 86)])
def test_a_job_with_an_unconfirmed_central_requirement_can_be_good_but_not_among_the_best(
        role, most):
    # An early-careers programme named areas of work the person hadn't done yet; held at 80
    # with every such job, it sat below unheld jobs of its own kind.
    assert scoring_limits(role, held=True) == most
    assert scoring_limits(role, held=False) >= most


def scoring_limits(role, *, held):
    from jobcu.scoring import fit_limits
    return fit_limits({"role_and_skills": role}, role_held=held)[0]["at"]


def test_a_wish_about_language_level_or_requirements_takes_points_only_in_its_own_part():
    # A non-German speaker who asks for English at work lost points twice for a German-speaking
    # job: under languages and again under location & wishes. A plan of countries only also
    # took wish points, although every job in those countries fits it.
    assert "takes no points here" in scoring.SYSTEM_PROMPT
    assert "A plan that names only countries is fitted by any job in them" in scoring.SYSTEM_PROMPT


def test_scoring_trims_standalone_boilerplate_while_preserving_requirements_and_quotes():
    from jobcu.text import trim_ad_boilerplate

    ad = "\n\n".join([
        "Design power converters and test prototypes in our Berlin engineering lab.",
        "Requirements: MSc in Electrical Engineering, fluent German (C1) and 3+ years experience.",
        "Equal opportunity: security clearance and EU/EEA citizenship are mandatory for this role.",
        "As an Equal Opportunity Employer, Example Corp provides equal employment opportunity "
        "without regard to race, color, religion, sex, gender, age, or protected veteran status.",
        "Wir legen Wert auf Chancengleichheit und freuen uns über Bewerbungen von Menschen mit "
        "Behinderung.",
        "We do not accept unsolicited resumes or CVs from recruitment agencies without a signed "
        "agreement in place.",
        "We process your personal data in accordance with GDPR for recruitment purposes; see our "
        "privacy notice for details.",
        "Due to ITAR export control rules, right to work without visa sponsorship is required.",
    ])
    trimmed = trim_ad_boilerplate(ad)
    assert "Equal Opportunity Employer" not in trimmed
    assert "Chancengleichheit" not in trimmed
    assert "unsolicited resumes" not in trimmed
    assert "GDPR" not in trimmed
    # Every substantive requirement, language, clearance, ITAR and task line stays verbatim.
    assert "Design power converters" in trimmed
    assert "fluent German (C1)" in trimmed
    assert "security clearance and EU/EEA citizenship are mandatory" in trimmed
    assert "ITAR export control rules, right to work without visa sponsorship" in trimmed

    job = FoundJob(source="s", source_job_id="1", url="https://x.test/1",
                   title="Hardware Engineer", company="Example Corp",
                   description=ad, description_is_complete=True)
    grp = group_duplicates([job], {"s": "employer"})[0]
    block = scoring._job_block("J0", grp)
    assert "Equal Opportunity Employer" not in block
    assert "ITAR export control rules" in block
    assert "fluent German (C1)" in block


def test_quotes_from_the_job_title_are_grounded_without_marking_title_only_ads_complete():
    from jobcu import requirements

    check = requirements.RequirementCheck(
        requirement="VHDL verification", ad_words="VHDL, SystemC",
        profile_words="Fictional VHDL", status="met", central_to_role=True,
    )
    person = SPEAKER.model_copy(update={"skills": ["Fictional VHDL"]})
    raw = score_json("J1", role=38, requirement_checks=[check.model_dump()])
    result = finish(JobScore.model_validate(raw), person, ad_text="", complete=False,
                    title="Verification Engineer | VHDL, SystemC (m/w/d)")
    grounded = result["evidence"]["requirement_checks"][0]
    assert grounded["status"] == "met" and grounded["grounding_issues"] == []
    assert result["evidence"]["requirements_complete"] is False


@pytest.mark.parametrize(("role", "expected"), [
    (34, scoring.VERY_CLOSE),
    (32, scoring.CLOSE),
    (29, scoring.NEIGHBOURING),
])
def test_online_role_reassessment_reason_matches_role_band_granularity(role, expected):
    raw = score_json("J1", role=38)
    initial = finish(JobScore.model_validate(raw), SPEAKER, ad_text="Short ad.", complete=False)
    updated = scoring.with_ad_read_online(
        initial, SPEAKER, [], None, role_and_skills=role,
        role_words="Design fictional widgets and verify prototypes",
    )
    assert updated["reasons"] == [expected]


@pytest.mark.parametrize("title,leading", [
    ("Lead Clinical Nurse", True),
    ("Clinical Nurse (Progression to Team Lead)", False),
])
def test_the_final_score_uses_the_employer_title_even_when_it_arrives_last(title, leading):
    from jobcu.dedupe import JobGroup

    person = RIGHTS.model_copy(update={"seniority": "graduate_or_entry",
                                       "years_full_time_experience": 0})
    summary = finish(JobScore.model_validate(score_json("J1", role=39)), person,
                     ad_text="Short summary.", complete=False, country="DE", title="Clinical Nurse")
    direct = FoundJob(source="employer_page", source_job_id="example", title=title, country="DE",
                      url="https://careers.example/job/1", company="Oak Clinic")
    group = JobGroup([direct], source_kinds={"employer_page": "employer"})
    final = scoring.with_location_confidence(summary, person, PLAN, group)
    assert summary["score"] > 80
    assert final["score"] == (50 if leading else summary["score"])
    assert scoring.with_location_confidence(final, person, PLAN, group) == final


@pytest.mark.parametrize(("words", "right", "wrong"), [
    ("3–5 years of product development", 3, 5),
    ("at least five years", 5, 3),
    ("mindestens drei Jahre Erfahrung", 3, 8),
    ("0 to 2 years of experience", 0, 2),
    ("mehrjährige Berufserfahrung", 3, 7),
    ("extensive design experience", 5, 10),
    ("1.5 years of experience", 1.5, 5),
    ("18 months of experience", 1.5, 18),
    ("5+ years of ISO 9001 work", 5, 9),
    ("4 or more years", 4, 7),
    ("3 à 5 ans d’expérience", 3, 5),
    ("2 tot 4 jaar ervaring", 2, 4),
])
def test_the_minimum_must_agree_with_the_experience_quote(words, right, wrong):
    assert scoring.years_grounded(right, words, words)
    assert not scoring.years_grounded(wrong, words, words)


@pytest.mark.parametrize("words", ["years of experience", "knowledge of ISO 9001", "C1 German"])
def test_a_bare_unit_or_unrelated_number_cannot_be_a_minimum(words):
    assert not scoring.years_grounded(3, words, words)


def test_online_experience_keeps_its_own_words_and_explains_an_estimate():
    first = finish(JobScore.model_validate(score_json(
        "J0", role=39, years_required=8, years_words="8 years")),
        PROFILE, ad_text="8 years", complete=False)
    again = scoring.with_ad_read_online(first, PROFILE, [], 3, years_words="several years")
    assert again["evidence"]["years_words"] == "several years"
    assert again["score"] == 80
    why = again["limits"][0]["why"]
    assert "several years" in why and "estimates 3 years" in why
    assert "Asks for 3+" not in why
    removed = scoring.with_ad_read_online(again, PROFILE, [], None)
    assert not removed["evidence"]["years_words"] and not removed["limits"]


@pytest.mark.parametrize("bad_rows", [
    [score_json("J1", role=24), score_json("J1"), score_json("J1", role=24)],
    [score_json("J1", role=41)],
    [score_json("J1", hard_requirements=-1)],
    [score_json("J1", fully_remote=True, work_mode="on_site")],
])
def test_one_inconsistent_score_is_repaired_alone_and_saved_once(bad_rows):
    def answer(request):
        if "J0" in request["prompt"]:
            return {"scores": [score_json("J0"), *bad_rows, score_json("J0"), score_json("J9")]}
        return {"scores": [score_json("J1", role=34)]}

    adapter, kept = Scripted(answer), []
    scores = score_groups(client(adapter), PROFILE, PLAN, groups("A", "B"), [0, 1],
                          on_result=lambda i, result: kept.append(i))
    assert len(adapter.prompts) == 2 and "J0" not in adapter.prompts[1]
    assert kept == [0, 1] and scores[1]["parts"]["role_and_skills"] == 34


@pytest.mark.parametrize("rows", [[], [score_json("J0", role=33), score_json("J0", role=12)]])
def test_a_persistently_missing_or_ambiguous_score_cannot_win_by_order_or_retry_forever(rows):
    adapter = Scripted(lambda request: {"scores": rows})
    ai = client(adapter)
    alerts = []
    ai.notify = alerts.append
    assert score_groups(ai, PROFILE, PLAN, groups("A"), [0]) == {}
    assert len(adapter.prompts) == 2 and alerts == [scoring.NOT_SCORED]


def test_two_different_towns_for_one_id_do_not_arbitrarily_decide_the_first_check():
    found = groups("A")
    found[0].main.description = "This post is in Berlin or Munich."
    found[0].main.location_text, found[0].main.country = "Deutschland", "DE"
    adapter = Scripted(lambda r: {"clearly_unrelated": [], "places": [
        {"id": "J0", "places": ["Berlin"]}, {"id": "J0", "places": ["Munich"]}]})
    result = quick_pass(client(adapter), PROFILE, found, [0])
    assert not result.unrelated and not result.places.get(0)
