"""Search words earlier readings of the same documents wrote, added after the newest list's own:
job sites match words literally, and each reading words its list a little differently."""

from datetime import UTC, datetime, timedelta

from jobcu import keywords
from jobcu.keywords import SearchTerm, with_earlier_words

NOW = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)


def words(*texts, language="en", kind="job_title"):
    return [SearchTerm(text=text, language=language, kind=kind) for text in texts]


def texts(terms):
    return [term.text for term in terms]


def test_a_word_an_earlier_reading_wrote_comes_back_after_the_newest_list():
    first = [*words("Staff Nurse", "ICU Nurse"), *words("intensive care", kind="field_or_skill"),
             *words("Intensivpfleger", language="de")]
    terms, added = with_earlier_words("documents", first, ["en", "de"], now=NOW)
    assert terms == first and added == 0
    newer = [*words("Staff Nurse", "Critical Care Nurse"),
             *words("critical care", kind="field_or_skill")]
    terms, added = with_earlier_words("documents", newer, ["en", "de"],
                                      now=NOW + timedelta(days=3))
    # The newest list first, then what it lacks; each word once whatever its letter case.
    assert texts(terms) == ["Staff Nurse", "Critical Care Nurse", "critical care",
                            "ICU Nurse", "Intensivpfleger", "intensive care"]
    assert added == 3
    kinds = {term.text: term.kind for term in terms}
    assert kinds["intensive care"] == "field_or_skill" and kinds["ICU Nurse"] == "job_title"


def test_only_the_languages_searched_and_the_same_documents_count():
    with_earlier_words("documents", words("Pflegefachkraft", language="de"), ["de"], now=NOW)
    terms, added = with_earlier_words("documents", words("Staff Nurse"), ["en"],
                                      now=NOW + timedelta(days=1))
    assert texts(terms) == ["Staff Nurse"] and added == 0
    # Other documents (a new CV or note) start afresh.
    terms, added = with_earlier_words("other documents", words("Primary Teacher"), ["en", "de"],
                                      now=NOW + timedelta(days=1))
    assert texts(terms) == ["Primary Teacher"] and added == 0


def test_a_word_no_reading_wrote_for_two_months_is_left_out():
    with_earlier_words("documents", words("Ward Sister"), ["en"], now=NOW)
    later = NOW + timedelta(days=keywords.EARLIER_WORDS_DAYS + 1)
    terms, added = with_earlier_words("documents", words("Staff Nurse"), ["en"], now=later)
    assert texts(terms) == ["Staff Nurse"] and added == 0


def test_earlier_words_are_capped_per_language_and_kind():
    many = words(*[f"Nurse title {n}" for n in range(12)])
    many += words(*[f"care word {n}" for n in range(8)], kind="field_or_skill")
    with_earlier_words("documents", many, ["en"], now=NOW)
    terms, added = with_earlier_words("documents", words("Staff Nurse"), ["en"],
                                      now=NOW + timedelta(days=1))
    earlier = terms[1:]
    assert added == len(earlier) == (keywords.EARLIER_TITLES_PER_LANGUAGE
                                     + keywords.EARLIER_FIELD_WORDS_PER_LANGUAGE)
    assert sum(term.kind == "job_title" for term in earlier) == keywords.EARLIER_TITLES_PER_LANGUAGE
