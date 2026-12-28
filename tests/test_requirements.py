"""Fictional eligibility comparisons: supported blockers, unknowns and later evidence."""

import json
import re
from types import SimpleNamespace

import pytest

from jobcu import jobplace, requirements, scoring
from jobcu.ai.base import ProviderAdapter, RawReply, Usage
from jobcu.ai.client import AIClient
from jobcu.countries import COUNTRIES
from jobcu.dedupe import JobGroup
from jobcu.location import LocationPlan
from jobcu.profile import Profile
from jobcu.settings import Settings
from jobcu.sources.base import FoundJob

PROFILE = Profile.model_validate({
    "summary": "A qualified nurse seeking regular ward work. Registration is pending.",
    "current_or_last_role": "Nurse", "field": "Nursing", "skills": ["Ward care"],
    "technical_areas": [], "years_full_time_experience": 2,
    "years_student_or_part_time_experience": 0, "experience_note": "Two years of ward work.",
    "seniority": "junior", "education": [], "languages": [],
    "target_roles": ["Registered Nurse"], "target_fields": ["Healthcare"],
    "preferences": ["Regular ward work"], "work_mode_preference": "not_stated",
    "dealbreakers": [], "work_authorisation": None, "ignored_as_application_specific": [],
})
AD = "Applicants must hold active professional registration. Ward-care duties."
FACT = "Registration is pending."


def check(status="not_met", ad_words="must hold active professional registration",
          profile_words=FACT, name="Active professional registration"):
    return requirements.RequirementCheck(requirement=name, ad_words=ad_words,
                                         profile_words=profile_words, status=status)


def answer(checks=None, hard=13):
    return scoring.JobScore(
        job_id="J0", ad_language="English", languages_asked=[], years_required=None,
        doctorate="not_required", citizenship_or_clearance="no_such_requirement",
        citizenship_or_clearance_words="", requirement_checks=checks,
        role_and_skills=38, seniority=18, hard_requirements=hard,
        location_and_preferences=9, reasons=["Ward-care skills overlap"],
        job_type="full_time_permanent", work_mode="on_site", fully_remote=False,
    )


def score(checks=None, hard=13, ad=AD, complete=True, profile=PROFILE):
    return scoring.finish(answer(checks, hard), profile, ad_text=ad, complete=complete)


def test_explicit_unmet_requirement_overrides_contradictory_high_points():
    result = score([check()], hard=14)
    assert result["parts"]["hard_requirements"] == 10
    assert result["score"] == 55
    assert result["limits"] == [{
        "at": 55, "why": "Active professional registration: not met by the stated profile",
    }]


@pytest.mark.parametrize("expertise", [
    "High-speed communications design", "Intensive-care ventilation", "Advanced physics teaching"])
def test_unconfirmed_central_expertise_cannot_be_called_a_direct_core_match(expertise):
    ad = f"Must have expert {expertise}."
    needed = requirements.RequirementCheck(requirement=expertise, ad_words=ad,
                                          profile_words="", status="unclear", central_to_role=True)
    limited = score([needed], ad=ad)
    assert limited["parts"]["role_and_skills"] == 35
    assert limited["score"] <= 86  # a good match at most, not one of the best
    assert f"Not confirmed: {expertise}" in limited["reasons"]
    assert not any(limit["at"] == 55 for limit in limited["limits"])
    # An unsupported invented ad requirement cannot create this restriction.
    unsupported = score([needed], ad="A different mandatory qualification.")
    assert unsupported["parts"]["role_and_skills"] == 38
    # New supported profile evidence restores the proposed role points, without stacking deductions.
    person = PROFILE.model_copy(update={"skills": [expertise]})
    grounded = requirements.ground([needed.model_copy(update={
        "profile_words": expertise, "status": "met"})], ad, person.model_dump())
    resolved = scoring.with_ad_read_online(limited, person, [], None, requirement_checks=grounded)
    assert resolved["parts"]["role_and_skills"] == 38 and resolved["score"] > 80
    assert not any(reason.startswith("Not confirmed") for reason in resolved["reasons"])


@pytest.mark.parametrize(("field", "unsupported"), [
    ("ad_words", "Must already hold a specialist qualification"),
    ("ad_words", ""),
    ("profile_words", "The person has no professional registration"),
    ("profile_words", ""),
])
def test_unsupported_quotes_become_unknown_without_a_blocker(field, unsupported):
    alleged = check().model_copy(update={field: unsupported})
    result = score([alleged], hard=0)
    assert result["evidence"]["requirement_checks"][0]["status"] == "unclear"
    assert result["parts"]["hard_requirements"] == 11
    assert result["limits"] == []
    assert "could not be confirmed" in result["notes"][0]


@pytest.mark.parametrize("skill", ["Circuit simulation", "Ward care", "Lesson planning"])
@pytest.mark.parametrize("bullet", ["•", "●"])
def test_inline_list_markers_match_the_same_adjacent_ad_sentences(skill, bullet):
    ad = f"• {skill} is required.\n• Practical experience is required."
    words = f"{skill} is required. {bullet} Practical experience is required."
    person = PROFILE.model_copy(update={"skills": [skill]})
    found = requirements.ground([check("met", ad_words=words, profile_words=skill)],
                                 ad, person.model_dump())[0]
    assert found["status"] == "met" and found["grounding_issues"] == []
    # Formatting tolerance cannot remove negation or make a new quotation true.
    changed = words.replace("is required", "is not required", 1)
    assert requirements.ground([check("met", ad_words=changed, profile_words=skill)],
                               ad, person.model_dump())[0]["status"] == "unclear"


def test_missing_checks_are_unknown_even_for_a_complete_ad():
    result = score(None, hard=15)
    assert result["parts"]["hard_requirements"] == 14
    assert result["notes"] == ["Mandatory requirements were not fully checked"]


@pytest.mark.parametrize(("field", "value", "limit"), [
    ("doctorate", "required_person_lacks_it", 50),
    ("citizenship_or_clearance", "required_definitely_out_of_reach", 30),
])
def test_separate_known_blocker_takes_precedence_over_other_missing_evidence(field, value, limit):
    raw = answer(None, hard=0).model_copy(update={field: value})
    result = scoring.finish(raw, PROFILE, ad_text="Incomplete summary", complete=False)
    assert result["parts"]["hard_requirements"] == 0
    assert result["score"] == limit
    assert [c["at"] for c in result["limits"]] == [limit]
    assert any("requirements may be missing" in n for n in result["notes"])


def test_summary_is_incomplete_even_when_all_observed_requirements_are_met():
    result = score([], hard=15, complete=False)
    assert result["parts"]["hard_requirements"] == 14
    assert result["limits"] == []
    assert any("other requirements may be missing" in n for n in result["notes"])


def test_empty_text_cannot_establish_complete_evidence_even_if_source_claims_it():
    result = score([], hard=15, ad=" \n ", complete=True)
    assert result["parts"]["hard_requirements"] == 14
    assert result["evidence"]["requirements_complete"] is False


def test_supported_met_requirement_cannot_be_a_generic_numeric_blocker():
    registered = PROFILE.model_copy(update={"summary": "Active registration is held."})
    result = score([check("met", profile_words="Active registration is held.")],
                   hard=2, profile=registered)
    assert result["parts"]["hard_requirements"] == 15
    assert result["limits"] == []


def test_quote_validation_normalizes_case_unicode_and_whitespace():
    result = score([check(ad_words="MUST\nHOLD ACTIVE PROFESSIONAL REGISTRATION")],
                   ad="Applicants must hold active\u00a0professional registration.")
    assert result["score"] == 55


@pytest.mark.parametrize("skills", [["Circuit simulation", "PCB assembly"],
                                    ["Ward care", "Patient assessment"],
                                    ["Lesson planning", "Classroom management"]])
def test_composed_skill_quotes_accept_complete_stated_profile_values(skills):
    clause = "Required: " + " and ".join(skills)
    requirement = check("met", ad_words=clause, profile_words=", ".join(skills))
    grounded = requirements.ground([requirement], clause, {"skills": skills})
    assert grounded[0]["status"] == "met"


@pytest.mark.parametrize("quote", ["Ward care, Active registration",
                                   "Ward, care", "Ward care, Registration is active."])
def test_composed_profile_quotes_cannot_invent_facts_or_remove_negation(quote):
    requirement = check("met", profile_words=quote)
    profile = {"skills": ["Ward care"], "summary": "Registration is not active."}
    assert requirements.ground([requirement], AD, profile)[0]["status"] == "unclear"


SPECIALIST = PROFILE.model_copy(update={
    "skills": ["Altium Designer", "PCB layout and assembly", "Ward care"],
    "education": [{"degree": "MSc Physics (focus on Optics)",
                   "institution": "Fictional University of Testing (FUT)", "finished": "2026"}],
    "technical_areas": ["DC-DC converters (isolated, buck)"],
})


@pytest.mark.parametrize("quote", [
    "Altium Designer; PCB layout and assembly",  # joined with another mark than a comma
    "MSc Physics (focus on Optics), FUT",  # a degree with its university's short name
    "MSc Physics (FUT); Ward care",
    "DC-DC converters (isolated, buck), PCB layout",  # commas inside brackets, part of a fact
])
def test_models_may_join_and_shorten_stated_facts(quote):
    assert requirements._profile_quote(quote, SPECIALIST.model_dump())


@pytest.mark.parametrize("quote", [
    "Ward care, DC-DC converters (isolated, buck",  # cut inside the bracket
    "DC-DC converters (isolated",
    "isolated, buck), Ward care",  # begun inside the bracket
])
def test_a_quote_cut_inside_a_bracket_still_names_only_stated_facts(quote):
    # (Each case also names a detail of a bracketed list as a fact of its own: "buck".)
    # Search 22: 31 "met" comparisons quoting a long skill's bracket, cut short, were refused.
    assert requirements._profile_quote(quote, SPECIALIST.model_dump())


@pytest.mark.parametrize("quote", ["buck, Ward care", "isolated; Altium Designer"])
def test_an_item_of_a_bracketed_list_is_a_stated_fact(quote):
    assert requirements._profile_quote(quote, SPECIALIST.model_dump())


@pytest.mark.parametrize("quote", [
    "DC-DC converters (isolated, inverters",  # an invented detail in an open bracket
    "converters, Ward care",  # a word of a value's name, not an item of its list
    "Ward care, Altium Designer (RF",
    "RF design), Ward care",
])
def test_an_open_bracket_cannot_hide_an_invented_fact(quote):
    assert not requirements._profile_quote(quote, SPECIALIST.model_dump())


@pytest.mark.parametrize("quote", [
    "Altium Designer; RF design",  # an invented skill beside a real one
    "MSc Chemistry (FUT)",  # a changed degree
    "No Altium Designer",  # changed negation
    "Designer Altium",  # a bag of words
])
def test_joined_quotes_still_cannot_invent_or_change_a_fact(quote):
    assert not requirements._profile_quote(quote, SPECIALIST.model_dump())


@pytest.mark.parametrize("quote", [
    "technical_areas: DC-DC converters (isolated, buck)",  # a field's name in front
    "MSc Physics (focus on Optics), FUT, finished 2026",  # a degree's field names and year
    "Altium Designer... Ward care",  # joined with an ellipsis
    "years_full_time_experience: 0.0",  # a number the profile states
    "Spanish: Fluent, cefr: C1",  # a stated value, then what the profile says about it
    "Spanish: Fluent",
])
def test_models_may_name_profile_fields_and_numbers_beside_stated_facts(quote):
    person = {**SPECIALIST.model_dump(), "years_full_time_experience": 0.0,
              "languages": [{"language": "Spanish", "level_as_written": "Fluent (spoken)",
                             "cefr": "C1"}]}
    assert requirements._profile_quote(quote, person)


@pytest.mark.parametrize("quote", [
    "technical_areas: RF design",  # a field's name beside an invented value
    "years_full_time_experience: 5",  # a changed number
    "finished 2019",  # a year the profile doesn't state
    "Italian: Fluent",  # a language the profile doesn't name
    "Spanish: Native",  # a changed level
])
def test_field_names_and_numbers_cannot_carry_an_invented_fact(quote):
    person = {**SPECIALIST.model_dump(), "years_full_time_experience": 0.0,
              "languages": [{"language": "Spanish", "level_as_written": "Fluent (spoken)",
                             "cefr": "C1"}]}
    assert not requirements._profile_quote(quote, person)


@pytest.mark.parametrize("quote", [
    "'Ward care', 'SPI', 'I2C'",  # quoted skill items copied from profile lists
    '"Altium Designer"; "SPI"',
    "Designed ward handover sheets; Led patient safety audits",  # two CV snippets joined with ;
    "Altium Designer; Led patient safety audits",  # profile skill plus multi-word CV phrase
    "Ward care... Led patient safety audits",  # joined with an ellipsis
])
def test_quoted_skill_items_and_joined_document_passages_are_verified(quote):
    person = {
        **SPECIALIST.model_dump(),
        "skills": [*SPECIALIST.skills, "SPI", "I2C"],
        "documents": (
            "Experience:\n"
            "- Designed ward handover sheets for night shifts.\n"
            "- Led patient safety audits across three clinics.\n"
            "- Registration is not active in Scotland.\n"
        ),
    }
    assert requirements._profile_quote(quote, person)


@pytest.mark.parametrize("quote", [
    "clinics; Ward care",  # single prose word from documents is not a stated fact
    "Registration is active in Scotland",  # negation removed from documents
    "Altium Designer; Built high-frequency radar systems",  # invented CV claim
    "'SPI', 'Verilog'",  # invented quoted skill
])
def test_joined_document_passages_still_reject_single_prose_words_and_inventions(quote):
    person = {
        **SPECIALIST.model_dump(),
        "skills": [*SPECIALIST.skills, "SPI", "I2C"],
        "documents": (
            "Experience:\n"
            "- Designed ward handover sheets for night shifts.\n"
            "- Led patient safety audits across three clinics.\n"
            "- Registration is not active in Scotland.\n"
        ),
    }
    assert not requirements._profile_quote(quote, person)


def test_part_of_a_word_is_not_a_quote():
    person = SPECIALIST.model_dump()
    assert not requirements._profile_quote("Alti; Ward care", person)
    assert not requirements._profile_quote("Design; Ward care", person)


@pytest.mark.parametrize("quote", [
    "Controlled impedance routing, Differential pair routing, Length matching",
    "controlled impedance ROUTING",
    "Controlled impedance routing ... Length matching",
    "Controlled impedance routing… Length matching",
])
def test_an_ad_s_list_may_come_back_as_one_line(quote):
    ad = ("You bring:\n• Controlled impedance routing\n• Differential pair routing\n"
          "• Length matching")
    assert requirements._ad_quote(quote, ad)


@pytest.mark.parametrize("quote", [
    "Abgeschlossenes Studium der Elektrotechnik",
    "Test und Qualitätssicherung",
    "Qualitätssicherung ... Elektrotechnik, Elektronik",
    "LabVIEW programming",
    "Gute Kenntnisse in SAP PLM",
    "Erfahrung in Planung und Inbetriebnahme",
])
def test_a_quote_counts_where_a_feed_joined_two_lines(quote):
    # A feed's text, lines joined without a space (JSearch, 2026-11-02).
    ad = ("Software, Test und QualitätssicherungAbgeschlossenes Studium der Elektrotechnik, "
          "Elektronik oder vergleichbarErfahrung mit LabVIEW programming und PCIeGute "
          "Kenntnisse in SAP PLMSehr gute Deutschkenntnisse, Anlagen bis 1 kVErfahrung in "
          "Planung und Inbetriebnahme")
    assert requirements._ad_quote(quote, ad)


@pytest.mark.parametrize("quote", ["Studium der Physik", "sicherung Abgeschlossenes Abitur"])
def test_a_joined_line_still_needs_the_ad_s_own_words(quote):
    ad = "Test und QualitätssicherungAbgeschlossenes Studium der Elektrotechnik"
    assert not requirements._ad_quote(quote, ad)


@pytest.mark.parametrize("quote", ["", "...", "Controlled routing", "routing ... Soldering"])
def test_an_ad_quote_must_still_stand_in_the_ad(quote):
    ad = "You bring:\n• Controlled impedance routing\n• Differential pair routing"
    assert not requirements._ad_quote(quote, ad)


def test_adjacent_bullet_quotes_keep_real_requirements_but_not_changed_comparisons():
    ad = "Required:\n• Circuit simulation.\n• PCB assembly.\n• Capacity > 20 units."
    profile = {"skills": ["Circuit simulation", "PCB assembly"]}
    requirement = check("met", ad_words="Circuit simulation. PCB assembly.",
                        profile_words="Circuit simulation, PCB assembly")
    assert requirements.ground([requirement], ad, profile)[0]["status"] == "met"
    changed = requirement.model_copy(update={"ad_words": "Capacity < 20 units."})
    assert requirements.ground([changed], ad, profile)[0]["status"] == "unclear"


@pytest.mark.parametrize("reverse", [False, True])
def test_conflicting_comparisons_for_one_clause_are_unknown_in_either_order(reverse):
    checks = [check("met"), check("not_met")]
    if reverse:
        checks.reverse()
    result = score(checks, hard=0)
    assert len(result["evidence"]["requirement_checks"]) == 1
    assert result["evidence"]["requirement_checks"][0]["status"] == "unclear"
    assert result["limits"] == []


@pytest.mark.parametrize("reverse", [False, True])
def test_distinct_requirements_sharing_a_compound_clause_stay_separate(reverse):
    # A compound bullet ("ward care and intravenous cannulation", "DC/DC and AC/DC converters",
    # "C and C++") names two distinct skills; quoting the same sentence must not collide them into
    # a false `conflicting_comparisons` downgrade or drop the second skill.
    ad = "Required: ward care and intravenous cannulation; DC/DC and AC/DC converter design."
    profile = {"skills": ["Ward care", "DC/DC converter design"]}
    pairs = [
        (
            requirements.RequirementCheck(
                requirement="Ward care", ad_words="ward care and intravenous cannulation",
                profile_words="Ward care", status="met", central_to_role=True,
            ),
            requirements.RequirementCheck(
                requirement="Intravenous cannulation",
                ad_words="ward care and intravenous cannulation",
                profile_words="", status="unclear", explanation="Not shown in documents",
                central_to_role=True,
            ),
        ),
        (
            requirements.RequirementCheck(
                requirement="DC/DC converter design",
                ad_words="DC/DC and AC/DC converter design",
                profile_words="DC/DC converter design", status="met", central_to_role=True,
            ),
            requirements.RequirementCheck(
                requirement="AC/DC converter design",
                ad_words="DC/DC and AC/DC converter design",
                profile_words="", status="unclear", explanation="Only DC/DC is shown",
                central_to_role=True,
            ),
        ),
    ]
    for first, second in pairs:
        checks = [second, first] if reverse else [first, second]
        grounded = requirements.ground(checks, ad, profile)
        by_name = {item["requirement"]: item for item in grounded}
        assert len(grounded) == 2
        assert by_name[first.requirement]["status"] == "met"
        assert by_name[first.requirement]["grounding_issues"] == []
        assert by_name[second.requirement]["status"] == "unclear"
        assert by_name[second.requirement]["grounding_issues"] == []


@pytest.mark.parametrize("reverse", [False, True])
def test_reworded_short_and_long_labels_on_the_same_clause_still_conflict(reverse):
    checks = [
        check("met", name="Registration"),
        check("not_met", name="Active professional registration"),
    ]
    if reverse:
        checks.reverse()
    grounded = requirements.ground(checks, AD, PROFILE.model_dump())
    assert len(grounded) == 1
    assert grounded[0]["status"] == "unclear"
    assert grounded[0]["grounding_issues"] == ["conflicting_comparisons"]


@pytest.mark.parametrize("later", [None, [], [check("unclear").model_dump()]])
def test_incomplete_online_notes_do_not_erase_a_known_blocker(later):
    initial = score([check()], complete=False)
    updated = scoring.with_ad_read_online(initial, PROFILE, [], None,
                                         requirement_checks=later)
    assert updated["score"] == 55
    assert updated["evidence"]["requirement_checks"][0]["status"] == "not_met"


def test_explicit_later_resolution_recomputes_points_without_a_sticky_penalty():
    initial = score([check()], complete=False)
    later = check("met", ad_words="Applicants awaiting registration are accepted").model_dump()
    updated = scoring.with_ad_read_online(initial, PROFILE, [], None,
                                         requirement_checks=[later])
    assert updated["limits"] == []
    assert updated["parts"]["hard_requirements"] == 13
    assert updated["score"] == 93
    assert any("incomplete" in n for n in updated["notes"])


def test_legacy_result_keeps_its_original_blocker_on_an_online_update():
    legacy = scoring.finish(answer(None, hard=5), PROFILE)
    updated = scoring.with_ad_read_online(legacy, PROFILE, [], None,
                                         requirement_checks=[check("unclear").model_dump()])
    assert updated["score"] == 55
    assert updated["parts"]["hard_requirements"] == 5


@pytest.mark.parametrize(("field", "fact", "clause", "requirement"), [
    ("Electronics", "graduate_or_entry", "Must be currently enrolled in a degree",
     "Current degree enrolment"),
    ("Teaching", "Teacher registration is pending", "Must hold active teacher registration",
     "Teacher registration"),
    ("Hospitality", "Food hygiene certificate has expired", "Must hold a current food certificate",
     "Current food hygiene certificate"),
])
def test_same_rubric_applies_across_professions(field, fact, clause, requirement):
    profile = PROFILE.model_copy(update={"field": field, "summary": fact,
                                         "seniority": "graduate_or_entry",
                                         "target_roles": [{"Electronics": "Hardware Engineer",
                                                           "Teaching": "Teacher",
                                                           "Hospitality": "Chef"}[field]]})
    result = score([check(ad_words=clause, profile_words=fact, name=requirement)],
                   ad=clause, profile=profile)
    assert result["score"] == 55


class Scripted(ProviderAdapter):
    def __init__(self, checks):
        super().__init__("fake")
        self.checks = checks
        self.calls = []

    def complete_json(self, **request):
        self.calls.append(request)
        ids = re.findall(r"JOB (J\d+)", request["prompt"])
        return RawReply(json.dumps({"scores": [
            answer(self.checks).model_copy(update={"job_id": i}).model_dump() for i in ids
        ]}), Usage(1, 1))

    def list_models(self):
        return []


@pytest.mark.parametrize("country", list(COUNTRIES))
def test_scoring_integration_preserves_every_country_without_extra_ai_calls(country):
    adapter = Scripted([check()])
    settings = Settings()
    settings.ai.provider = "gemini"
    settings.ai.model = "fictional-model"
    client = AIClient(settings, adapter=adapter)
    group = JobGroup(copies=[FoundJob(source="fictional", source_job_id="nurse-1",
                                     title="Ward Nurse", url="https://example.test/nurse-1",
                                     country=country, description=AD,
                                     description_is_complete=True)])
    plan = LocationPlan(text="", understood_as="Anywhere", countries=[country], places=[],
                        broad=True, not_checked_yet=[], outside_supported_area=[])
    result = scoring.score_groups(client, PROFILE, plan, [group], [0])
    assert result[0]["score"] == (50 if country == "GB" else 55)
    assert len(adapter.calls) == 1
    assert "requirement_checks" in adapter.calls[0]["system"]


def test_unseen_quote_at_end_of_long_ad_is_not_treated_as_read():
    adapter = Scripted([check()])
    settings = Settings()
    settings.ai.provider = "gemini"
    settings.ai.model = "fictional-model"
    client = AIClient(settings, adapter=adapter)
    group = JobGroup(copies=[FoundJob(source="fictional", source_job_id="long-1",
                                     title="Ward Nurse", url="https://example.test/long-1",
                                     description="x" * scoring.MAX_DESCRIPTION_CHARS + AD,
                                     description_is_complete=True)])
    plan = LocationPlan(text="", understood_as="Anywhere", countries=[], places=[], broad=True,
                        not_checked_yet=[], outside_supported_area=[])
    result = scoring.score_groups(client, PROFILE, plan, [group], [0])[0]
    assert result["limits"] == []
    assert result["evidence"]["requirement_checks"][0]["status"] == "unclear"
    assert "Only part of this lengthy ad was read for scoring" in result["notes"]


@pytest.mark.parametrize("supported", [True, False])
def test_online_structure_checks_quotes_in_research_notes_and_full_profile(supported):
    class Client:
        def research(self, **kwargs):
            return SimpleNamespace(text=AD if supported else "The vacancy was found.",
                                   sources=[],
                                   usage=Usage(1, 1, web_searches=1))

        def generate(self, schema, **kwargs):
            assert "Registration is pending" in (
                kwargs.get("prompt_prefix", "") + kwargs["prompt"]
            )
            return jobplace.OnlineAnswer(jobs=[jobplace.OnlineJob(
                id="J0", found=True, towns=[], languages_asked=[], years_required=None,
                doctorate="not_required", citizenship_or_clearance="no_such_requirement",
                citizenship_or_clearance_words="", requirement_checks=[check()],
            )])

    result = jobplace._look_up(Client(), ["J0 | Ward Nurse"], 1, PROFILE)["J0"]
    assert result.requirement_checks[0].status == ("not_met" if supported else "unclear")


@pytest.mark.parametrize(("notes", "job_id", "jobs", "expected"), [
    ("JOB J0\nA clause.\nJOB J1\nAnother clause.", "J0", 2, "A clause."),
    ("JOB J0\nA clause.\nJOB J1\nAnother clause.", "J1", 2, "Another clause."),
    ("## JOB J0\nA clause.", "J0", 1, "A clause."),
    ("J0: A clause.\nJ1: Another clause.", "J0", 2, ": A clause."),
    ("A clause without an ID.", "J0", 1, "A clause without an ID."),
    ("A clause without an ID.", "J0", 2, ""),
    ("JOB J0\nOne.\nJOB J0\nTwo.", "J0", 2, ""),
    ("JOB J1\nAnother clause.", "J0", 2, ""),
])
def test_research_quotes_are_scoped_to_one_identifiable_job(notes, job_id, jobs, expected):
    assert jobplace._job_notes(notes, job_id, jobs).strip() == expected


def test_another_jobs_research_clause_cannot_become_a_blocker():
    notes = "JOB J0\nWard work; requirements unclear.\nJOB J1\n" + AD
    checks = requirements.ground([check()], jobplace._job_notes(notes, "J0", 2),
                                str(PROFILE.model_dump()))
    assert checks[0]["status"] == "unclear"
    assert requirements.judge({"requirements_complete": False,
                               "requirement_checks": checks}, 0).limits == []



def test_a_check_may_quote_the_persons_own_cv_and_an_invented_quote_still_counts_for_nothing():
    from jobcu import profile as profile_module
    from jobcu.ai.schema import strict_json_schema

    person = Profile.model_validate({
        "summary": "Fictional embedded engineer.", "current_or_last_role": None,
        "field": "Electronics", "skills": ["C++", "Python"], "technical_areas": [],
        "years_full_time_experience": 2, "years_student_or_part_time_experience": 0,
        "experience_note": "One full-time job.", "seniority": "junior", "education": [],
        "languages": [], "target_roles": ["Embedded Engineer"], "target_fields": [],
        "preferences": [], "work_mode_preference": "not_stated", "dealbreakers": [],
        "work_authorisation": None, "ignored_as_application_specific": [],
    })
    person.documents = profile_module.documents_text(
        "Working languages: VHDL, C/C++,\nPython.\nBuilt C++ test tools for a fictional lab.",
        "I enjoy hardware-near software.")
    # The documents are never asked of the AI, and never saved with the profile.
    assert "documents" not in strict_json_schema(Profile)["properties"]
    assert "documents" not in person.model_dump()
    plan = LocationPlan(text="Germany", understood_as="Anywhere in Germany", countries=["DE"],
                        places=[], not_checked_yet=[], outside_supported_area=[], broad=False)
    background = scoring._background(person, plan)
    assert "Built C++ test tools for a fictional lab." in background
    assert "I enjoy hardware-near software." in background

    ad = "We ask for very good C++ skills and Rust."
    from_cv = requirements.RequirementCheck(
        requirement="C++", ad_words="very good C++ skills",
        profile_words="Working languages: VHDL, C/C++, Python.", status="met")
    invented = requirements.RequirementCheck(
        requirement="Rust", ad_words="Rust", profile_words="Five years of Rust at a bank",
        status="met")
    facts = profile_module.comparison_facts(person)
    grounded = requirements.ground([from_cv, invented], ad, facts)
    assert grounded[0]["status"] == "met" and grounded[0]["grounding_issues"] == []
    assert grounded[1]["status"] == "unclear"
    assert "profile_quote_unverified" in grounded[1]["grounding_issues"]


def test_a_document_quote_across_a_bullet_the_pdf_glued_to_a_word_is_the_persons_own_words():
    from jobcu import profile as profile_module

    person = Profile.model_validate({
        "summary": "Fictional engineer.", "current_or_last_role": None, "field": "Mechanics",
        "skills": [], "technical_areas": [], "years_full_time_experience": 0,
        "years_student_or_part_time_experience": 1, "experience_note": "", "seniority": "junior",
        "education": [], "languages": [], "target_roles": ["Design Engineer"],
        "target_fields": [], "preferences": [], "work_mode_preference": "not_stated",
        "dealbreakers": [], "work_authorisation": None, "ignored_as_application_specific": [],
    })
    # PDF text often glues a list's bullet to the next word, or uses a symbol font's bullet.
    person.documents = profile_module.documents_text(
        "Education 10/2023 – 07/2026\nMSc in Mechanical Engineering, Example University (EU)"
        " •Thesis on gearbox vibration \uf0b7Lab work on test rigs", "")
    facts = profile_module.comparison_facts(person)
    quoted = requirements.RequirementCheck(
        requirement="Engineering degree", ad_words="degree in engineering",
        profile_words="MSc in Mechanical Engineering, Example University (EU) Thesis on gearbox"
                      " vibration Lab work on test rigs", status="met")
    invented = requirements.RequirementCheck(
        requirement="Engineering degree", ad_words="degree in engineering",
        profile_words="PhD in Mechanical Engineering, Example University", status="met")
    grounded = requirements.ground([quoted], "A degree in engineering.", facts)
    assert grounded[0]["status"] == "met" and grounded[0]["grounding_issues"] == []
    refused = requirements.ground([invented], "A degree in engineering.", facts)
    assert refused[0]["status"] == "unclear"


def test_recruiter_notes_guide_the_checks_but_never_confirm_one():
    from jobcu import profile as profile_module

    person = Profile.model_validate({
        "summary": "Fictional nurse.", "current_or_last_role": None, "field": "Nursing",
        "skills": ["Wound care"], "technical_areas": [], "years_full_time_experience": 0,
        "years_student_or_part_time_experience": 1, "experience_note": "", "seniority": "junior",
        "education": [], "languages": [], "target_roles": ["Staff Nurse"], "target_fields": [],
        "preferences": [], "work_mode_preference": "not_stated", "dealbreakers": [],
        "work_authorisation": None, "ignored_as_application_specific": [],
        "recruiter_notes": ["Clinical placements on a surgical ward count as practical ward "
                            "experience, not as full-time years"],
    })
    person.documents = profile_module.documents_text(
        "Clinical placement: surgical ward, 6 months, wound care and patient assessment.", "")
    plan = LocationPlan(text="Ireland", understood_as="Anywhere in Ireland", countries=["IE"],
                        places=[], not_checked_yet=[], outside_supported_area=[], broad=False)
    background = scoring._background(person, plan)
    # Shown as guidance apart from the profile's facts, so it is never quoted as evidence.
    assert "count as practical ward experience" in background
    assert "recruiter_notes" not in background
    facts = profile_module.comparison_facts(person)
    assert "recruiter_notes" not in facts
    ad = "Practical ward experience is essential."
    from_note = requirements.RequirementCheck(
        requirement="Ward experience", ad_words="Practical ward experience",
        profile_words="count as practical ward experience", status="met")
    from_cv = requirements.RequirementCheck(
        requirement="Ward experience", ad_words="Practical ward experience",
        profile_words="Clinical placement: surgical ward, 6 months", status="met")
    assert requirements.ground([from_note], ad, facts)[0]["status"] == "unclear"
    assert requirements.ground([from_cv], ad, facts)[0]["status"] == "met"


def test_a_reading_saved_before_recruiter_notes_is_still_read():
    saved = PROFILE.model_dump(exclude={"recruiter_notes"})
    assert Profile.model_validate(saved).recruiter_notes == []


@pytest.mark.parametrize(("ad", "quote"), [
    # CamelCase tool name inside a line-joined feed clause.
    ("QualifikationPraktische Erfahrung mit Tools wie Altium Designer, KiCad oder ähnlich",
     "Praktische Erfahrung mit Tools wie Altium Designer, KiCad"),
    # Glued preposition + acronym + CamelCase in one clause.
    ("Simulationstools wie LTSpice oderPSpice sowie Altium Designer",
     "Simulationstools wie LTSpice oder PSpice sowie Altium Designer"),
    # Pluralised uppercase acronym ("ICs") beside line-joined boundaries.
    ("MessgerätenKenntnisse zu hochintegrierten ICs, z. B. TransceivernSehr gute Kenntnisse",
     "Kenntnisse zu hochintegrierten ICs, z. B. Transceivern"),
    # Soft hyphens and zero-width spaces in job-board feeds.
    ("Erfahrung in der Schaltungs\u00adentwicklung und Leiter\u200bplattenlayout.",
     "Erfahrung in der Schaltungsentwicklung und Leiterplattenlayout"),
])
def test_ad_quote_handles_camelcase_acronyms_and_invisible_format_characters(ad, quote):
    assert requirements._ad_quote(quote, ad)


def test_merge_drops_unverified_summary_checks_once_online_reading_supplies_grounded_checks():
    stale = {
        "requirement": "Unverified summary guess",
        "ad_words": "Missing text",
        "profile_words": "Ward care",
        "status": "unclear",
        "proposed_status": "met",
        "grounding_issues": ["ad_quote_unverified"],
        "central_to_role": True,
    }
    grounded_blocker = {
        "requirement": "Active licence",
        "ad_words": "Active licence required",
        "profile_words": "No licence",
        "status": "not_met",
        "proposed_status": "not_met",
        "grounding_issues": [],
        "central_to_role": False,
    }
    later = [{
        "requirement": "Ward care",
        "ad_words": "Experience in ward care",
        "profile_words": "Ward care",
        "status": "met",
        "proposed_status": "met",
        "grounding_issues": [],
        "central_to_role": True,
    }]
    merged = requirements.merge([stale, grounded_blocker], later)
    names = [item["requirement"] for item in merged]
    assert "Unverified summary guess" not in names
    assert "Active licence" in names  # grounded earlier blockers are never erased
    assert "Ward care" in names


def test_empty_profile_quote_downgrade_shows_clear_explanation_while_invented_quote_warns():
    # Model proposes not_met with empty profile_words because the certificate isn't in the CV,
    # alongside a clear plain-English explanation: still downgraded to unclear (no 55 blocker),
    # and the user sees the explanation instead of a confusing unverified-quote message.
    absent = requirements.RequirementCheck(
        requirement="Clinical safety certificate",
        ad_words="must hold active professional registration",
        profile_words="",
        status="not_met",
        explanation="No clinical safety certificate is mentioned in the documents.",
    )
    result = score([absent], hard=14)
    stored = result["evidence"]["requirement_checks"][0]
    assert stored["status"] == "unclear"
    assert stored["grounding_issues"] == ["profile_quote_unverified"]
    assert result["limits"] == []
    assert result["notes"] == [
        "Clinical safety certificate: could not be confirmed — "
        "No clinical safety certificate is mentioned in the documents."
    ]

    # When profile_words IS non-empty and invented, keep the unverified-quote warning even if
    # an explanation was also provided.
    invented = absent.model_copy(update={"profile_words": "Applicant lacks any certificate"})
    warned = score([invented], hard=14)
    assert "the supporting profile wording could not be verified" in warned["notes"][0]

    # When profile_words is empty AND explanation is empty, keep the unverified-quote warning.
    bare = absent.model_copy(update={"explanation": ""})
    bare_result = score([bare], hard=14)
    assert "the supporting profile wording could not be verified" in bare_result["notes"][0]


@pytest.mark.parametrize("quote", [
    "Triage, wound care, and medication administration; Patient handover, charting, and escalation",
    "skills: Triage, wound care, and medication administration; "
    "Patient handover, charting, and escalation",
    "wound care, and medication administration; Patient handover, charting",
    "Lesson planning, grading, and pastoral care... Classroom management",
])
def test_comma_containing_profile_values_joined_with_semicolons_verify_cleanly(quote):
    person = {
        **PROFILE.model_dump(),
        "skills": [
            "Triage, wound care, and medication administration",
            "Patient handover, charting, and escalation",
            "Lesson planning, grading, and pastoral care",
            "Classroom management",
        ],
    }
    assert requirements._profile_quote(quote, person)


@pytest.mark.parametrize("quote", [
    "Triage, wound care, and surgical robotics; Patient handover, charting, and escalation",
    "grading; Classroom management",  # single word lifted from a comma list is not standalone
    "Triage, wound, care",  # fabricated comma inside a multi-word phrase
    "No triage, wound care, and medication administration",
])
def test_comma_containing_profile_clause_check_still_rejects_inventions_and_fragments(quote):
    person = {
        **PROFILE.model_dump(),
        "skills": [
            "Triage, wound care, and medication administration",
            "Patient handover, charting, and escalation",
            "Lesson planning, grading, and pastoral care",
            "Classroom management",
        ],
    }
    assert not requirements._profile_quote(quote, person)
