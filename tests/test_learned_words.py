"""Search words learn from what they found (keywords.learned_words), with fictional words and
searches: a word that found no job in the last searches of the same documents and countries is
replaced by words the person's AI writes with that evidence."""

from datetime import UTC, datetime

import pytest

from jobcu import wordyield
from jobcu.ai.base import AIInvalidOutput
from jobcu.keywords import LEARN_SEARCHES, SearchTerm, SearchWordsAnswer, learned_words
from jobcu.profile import Profile

NOW = datetime(2026, 12, 10, 18, 0, tzinfo=UTC)
PROFILE = Profile.model_validate({
    "summary": "A registered nurse in intensive care.", "current_or_last_role": "Staff Nurse",
    "field": "Nursing", "skills": ["ventilation"], "technical_areas": ["intensive care"],
    "years_full_time_experience": 4, "years_student_or_part_time_experience": 0,
    "experience_note": "", "seniority": "mid", "education": [], "languages": [],
    "target_roles": ["Staff Nurse"], "target_fields": ["Nursing"], "preferences": [],
    "work_mode_preference": "on_site", "dealbreakers": [], "work_authorisation": None,
    "ignored_as_application_specific": []})


def term(text, kind="job_title", language="en"):
    return SearchTerm(text=text, language=language, kind=kind)


TERMS = [term("Staff Nurse"), term("Ward Sister"), term("intensive care", "field_or_skill")]


def row(word, jobs, good=0, kind="job_title", language="en"):
    return {"word": word, "language": language, "kind": kind, "jobs": jobs, "only_this": 0,
            "scored": jobs, "shown": jobs, "good": good, "good_only_this": 0, "best": None}


def searched(first_id, rows_of, identity="documents", countries=("GB",)):
    for offset, rows in enumerate(rows_of):
        wordyield.save(first_id + offset, rows, identity=identity, countries=list(countries))


class Writer:
    """The person's AI, scripted: answers with these words, or fails."""

    def __init__(self, *texts, fails=False):
        self.texts, self.fails, self.prompts = texts, fails, []

    def generate(self, output, **request):
        self.prompts.append(request["prompt"])
        if self.fails:
            raise AIInvalidOutput("The AI's answer wasn't in the format Jobcu needs.")
        assert output is SearchWordsAnswer and request["reasoning"]
        return SearchWordsAnswer(terms=[term(text) for text in self.texts])


def three_searches_where_one_word_found_nothing(**where):
    searched(1, [[row("Staff Nurse", 6, good=1), row("Ward Sister", 0),
                  row("intensive care", 4, kind="field_or_skill")]] * LEARN_SEARCHES, **where)


def test_a_word_that_found_no_job_in_three_searches_is_replaced_with_the_ais_words():
    three_searches_where_one_word_found_nothing()
    writer = Writer("Charge Nurse", "Ward Sister", "Senior Staff Nurse")
    terms, dropped, added = learned_words(writer, "documents", TERMS, ["en"], ["GB"], PROFILE,
                                          now=NOW)
    # One title found nothing, so one title comes in; a word already used isn't one.
    assert [t.text for t in terms] == ["Staff Nurse", "intensive care", "Charge Nurse"]
    assert dropped == ["Ward Sister"] and added == ["Charge Nurse"]
    # The AI is shown what found good jobs and what found nothing.
    prompt = writer.prompts[0]
    assert "en | job_title | Staff Nurse | 3" in prompt
    assert "en | job_title | Ward Sister" in prompt.split("found no job")[1]
    assert "en | job_title | 1" in prompt.split("Replace")[1]


def test_the_change_stays_for_the_next_searches_without_asking_again():
    three_searches_where_one_word_found_nothing()
    learned_words(Writer("Charge Nurse"), "documents", TERMS, ["en"], ["GB"], PROFILE, now=NOW)
    writer = Writer("Matron")
    # The next reading of the documents writes the dropped word again: it stays out.
    terms, dropped, added = learned_words(writer, "documents", TERMS, ["en"], ["GB"], PROFILE,
                                          now=NOW)
    assert [t.text for t in terms] == ["Staff Nurse", "intensive care", "Charge Nurse"]
    assert dropped == added == [] and writer.prompts == []


@pytest.mark.parametrize("where", [{"identity": "other documents"}, {"countries": ("DE",)}])
def test_searches_of_other_documents_or_countries_dont_count(where):
    three_searches_where_one_word_found_nothing(**where)
    writer = Writer("Charge Nurse")
    terms, dropped, added = learned_words(writer, "documents", TERMS, ["en"], ["GB"], PROFILE,
                                          now=NOW)
    assert terms == TERMS and dropped == added == [] and writer.prompts == []


def test_a_word_that_was_not_searched_once_is_not_judged():
    searched(1, [[row("Staff Nurse", 6, good=1), row("Ward Sister", 0)],
                 [row("Staff Nurse", 5)],  # Ward Sister wasn't one of this search's words
                 [row("Staff Nurse", 4), row("Ward Sister", 0)]])
    writer = Writer("Charge Nurse")
    assert learned_words(writer, "documents", TERMS, ["en"], ["GB"], PROFILE,
                         now=NOW) == (TERMS, [], [])
    assert writer.prompts == []


def test_fewer_searches_than_needed_change_nothing():
    searched(1, [[row("Staff Nurse", 6), row("Ward Sister", 0)]] * (LEARN_SEARCHES - 1))
    writer = Writer("Charge Nurse")
    assert learned_words(writer, "documents", TERMS, ["en"], ["GB"], PROFILE,
                         now=NOW) == (TERMS, [], [])
    assert writer.prompts == []


@pytest.mark.parametrize("writer", [Writer(fails=True), Writer("Ward Sister", "Staff Nurse")])
def test_an_answer_that_fails_or_adds_nothing_new_keeps_the_words(writer):
    three_searches_where_one_word_found_nothing()
    assert learned_words(writer, "documents", TERMS, ["en"], ["GB"], PROFILE,
                         now=NOW) == (TERMS, [], [])
    # Nothing was decided: the next search asks again.
    assert learned_words(Writer("Charge Nurse"), "documents", TERMS, ["en"], ["GB"], PROFILE,
                         now=NOW)[2] == ["Charge Nurse"]


def test_a_dropped_word_is_never_added_back():
    three_searches_where_one_word_found_nothing()
    learned_words(Writer("Charge Nurse"), "documents", TERMS, ["en"], ["GB"], PROFILE, now=NOW)
    # Three later searches where the new word found nothing either: the AI suggests the word
    # dropped first, in another word order, which isn't taken.
    searched(10, [[row("Staff Nurse", 6, good=1), row("Charge Nurse", 0),
                   row("intensive care", 4, kind="field_or_skill")]] * LEARN_SEARCHES)
    terms, dropped, added = learned_words(Writer("Sister Ward", "Theatre Nurse"), "documents",
                                          TERMS, ["en"], ["GB"], PROFILE, now=NOW)
    assert dropped == ["Charge Nurse"] and added == ["Theatre Nurse"]
    assert [t.text for t in terms] == ["Staff Nurse", "intensive care", "Theatre Nurse"]


def test_a_title_that_only_adds_words_to_a_title_in_use_is_not_added():
    three_searches_where_one_word_found_nothing()
    terms, dropped, added = learned_words(Writer("Junior Staff Nurse", "Charge Nurse"),
                                          "documents", TERMS, ["en"], ["GB"], PROFILE, now=NOW)
    assert added == ["Charge Nurse"]


def test_learned_words_note_uses_singular_and_plural_grammar():
    from jobcu.search import _learned_words_note

    one = _learned_words_note(["Ward Sister"], ["Charge Nurse"])
    assert "1 that found no job in your last 3 searches was replaced by 1" in one
    many = _learned_words_note(["Ward Sister", "Matron"], ["Charge Nurse", "Theatre Nurse"])
    assert "2 that found no job in your last 3 searches were replaced by 2" in many
