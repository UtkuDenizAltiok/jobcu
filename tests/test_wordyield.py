"""Which search words brought which jobs (wordyield.py), with fictional ads and words."""

from datetime import UTC, datetime

from jobcu import pipeline, wordyield
from jobcu.dedupe import JobGroup
from jobcu.keywords import SearchTerm
from jobcu.sources.base import FoundJob, JobQuery, SourceReport

NOW = datetime.now(UTC)


def term(text, kind="job_title", language="en"):
    return SearchTerm(text=text, language=language, kind=kind)


def ad(job_id, title, description="", source="board", older=False, found_by=()):
    return FoundJob(source=source, source_job_id=job_id, url=f"https://jobs.example/{job_id}",
                    title=title, description=description, older_copy=older,
                    found_by=list(found_by))


TERMS = [term("Registered Nurse"), term("Staff Nurse"), term("intensive care", "field_or_skill"),
         term("Ward Sister")]


def test_an_ad_carries_the_words_of_the_requests_a_site_answered_with_it():
    jobs = [ad("1", "Staff Nurse, Intensive Care"), ad("2", "Charge Nurse")]
    wordyield.attach(jobs, {
        "1": [["Staff Nurse"], ["intensive care", "Ward Sister"]],
        # Any of two words, neither visibly in the ad: the site's matching found it.
        "2": [["intensive care", "Ward Sister"]],
    }, TERMS)
    # Of a request for any of several words, the ad shows only one: that one is credited.
    assert jobs[0].found_by == ["Staff Nurse", "intensive care"]
    assert jobs[1].found_by == ["intensive care", "Ward Sister"]


def test_a_word_a_site_was_sent_tidied_counts_as_the_word_the_search_wrote():
    jobs = [ad("1", "Nurse")]
    wordyield.attach(jobs, {"1": [["registered  nurse"]]}, TERMS)
    assert jobs[0].found_by == ["Registered Nurse"]


def test_an_ad_from_a_list_read_whole_carries_the_words_its_title_or_text_match():
    jobs = [ad("1", "Registered Nurse (Night shifts)", "Our intensive care unit needs you."),
            ad("2", "Head Chef", "A registered nurse is on site."),
            ad("3", "Porter")]
    wordyield.attach(jobs, {}, TERMS)
    # Job titles match the title only; field words also the ad's text.
    assert jobs[0].found_by == ["Registered Nurse", "intensive care"]
    assert jobs[1].found_by == []
    assert jobs[2].found_by == []


def group(*copies):
    return JobGroup(list(copies), source_kinds={"board": "job_board", "list": "employer"})


def test_each_word_counts_its_jobs_the_ones_only_it_brought_and_how_good_they_were():
    groups = [
        group(ad("a", "Staff Nurse", found_by=["Staff Nurse", "Registered Nurse"])),
        group(ad("b", "Staff Nurse", found_by=["Staff Nurse"]),
              ad("b2", "Staff Nurse", source="list", found_by=["Staff Nurse"])),
        group(ad("c", "Ward Sister", found_by=["Ward Sister"])),
        group(ad("d", "Nurse Practitioner", source="list")),  # no word: the title check
        group(ad("e", "Staff Nurse", older=True, found_by=["Staff Nurse"])),  # not this search's
    ]
    scores = {0: 82, 1: 64, 2: 40, 3: 75}
    rows = {row["word"]: row for row in wordyield.summarise(groups, scores, [0, 1, 3], TERMS)}
    assert rows["Staff Nurse"] == {
        "word": "Staff Nurse", "language": "en", "kind": "job_title", "jobs": 2,
        "only_this": 1, "scored": 2, "shown": 2, "good": 1, "good_only_this": 0, "best": 82}
    assert rows["Registered Nurse"]["jobs"] == 1 and rows["Registered Nurse"]["only_this"] == 0
    assert rows["Ward Sister"]["good"] == 0 and rows["Ward Sister"]["best"] == 40
    # A word that brought nothing is still a row: that is what tells it apart.
    assert rows["intensive care"] == {
        "word": "intensive care", "language": "en", "kind": "field_or_skill", "jobs": 0,
        "only_this": 0, "scored": 0, "shown": 0, "good": 0, "good_only_this": 0, "best": None}
    assert rows[wordyield.NO_WORD]["kind"] == "none"
    assert rows[wordyield.NO_WORD]["good"] == 1 and rows[wordyield.NO_WORD]["good_only_this"] == 1


def test_a_search_s_rows_replace_the_ones_it_had():
    first = wordyield.summarise([group(ad("a", "Staff Nurse", found_by=["Staff Nurse"]))],
                                {0: 90}, [0], TERMS)
    wordyield.save(7, first)
    wordyield.save(7, [row for row in first if row["word"] == "Staff Nurse"])
    wordyield.save(8, first)
    assert [row["word"] for row in wordyield.of_search(7)] == ["Staff Nurse"]
    # The words that brought most good jobs come first.
    assert wordyield.of_search(8)[0] == next(row for row in first if row["word"] == "Staff Nurse")
    assert len(wordyield.of_search(8)) == len(first)


class Source:
    id, name, kind = "board", "Fictional board", "job_board"

    def covers(self, query):
        return True

    def unavailable_reason(self, keys):
        return None

    def search(self, query, ctx):
        ctx.found("1", ["Staff Nurse"])
        yield ad("1", "Staff Nurse")
        yield ad("2", "Registered Nurse in intensive care")


class Run:
    stop_requested = False

    def update(self, *args):
        pass

    def note(self, message):
        pass


def test_collected_ads_carry_their_words_and_a_fault_in_noting_them_loses_no_ad(monkeypatch):
    monkeypatch.setattr(pipeline, "all_sources", lambda: [Source()])
    query = JobQuery(["GB"], [], TERMS, 24, NOW)
    collected = pipeline.collect(query, None, None, [], Run())
    assert [job.found_by for job in collected.jobs] == [
        ["Staff Nurse"], ["Registered Nurse", "intensive care"]]

    def broken(*args):
        raise ValueError("fictional fault")

    monkeypatch.setattr(wordyield, "attach", broken)
    collected = pipeline.collect(query, None, None, [], Run())
    assert len(collected.jobs) == 2
    assert [report.status for report in collected.reports] == ["ok"]
    assert isinstance(collected.reports[0], SourceReport)
