"""The employer's own posting, found online, for good jobs whose links can't take the application
(livepostings.py)."""

import logging

import pytest

from jobcu import livepostings
from jobcu.ai.base import AILimitReached, AIRefused, AIUnavailable, ResearchReply, Source, Usage
from jobcu.dedupe import JobGroup
from jobcu.sources.base import FoundJob

UK_PAGE = "https://www.learn4good.com/jobs/luton/uk/engineering/{}/e/"
CAREERS = "https://careers.fakeco.example/jobs/{}"


class Researcher:
    """Stands in for the AI client: each web look-up answers with the next scripted notes and
    sources, each structuring step with the next scripted addresses."""

    parallel_requests = 1

    def __init__(self, replies, structured=()):
        self.replies = list(replies)
        self.structured = list(structured)
        self.prompts = []

    def research(self, **request):
        self.prompts.append(request["prompt"])
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        text, sources, searches = reply
        # A source is its address, or (address, title).
        return ResearchReply(text, [Source(*s) if isinstance(s, tuple) else Source(s)
                                    for s in sources], Usage(10, 5, web_searches=searches))

    def generate(self, output, **request):
        return output.model_validate({"jobs": self.structured.pop(0)})


def group(n, *urls):
    copies = [FoundJob(source="jsearch", source_job_id=f"{n}-{k}", url=url,
                       title="Hardware Engineer", company="FakeCo", location_text="Luton, UK",
                       country="GB", description="FakeCo in Luton builds radar test systems.")
              for k, url in enumerate(urls or [UK_PAGE.format(n)])]
    return JobGroup(copies, source_kinds={"jsearch": "aggregator"})


def test_only_good_jobs_whose_links_take_only_uk_visitors_are_looked_up():
    good = {"score": 75}
    assert livepostings.needs_posting(group(1), good)
    assert not livepostings.needs_posting(group(1), {"score": 40})
    assert not livepostings.needs_posting(group(1), None)
    assert not livepostings.needs_posting(group(1, "https://board.example.org/jobs/1"), good)
    assert not livepostings.needs_posting(group(1, UK_PAGE.format(1),
                                                "https://board.example.org/jobs/1"), good)
    # The owner's rule: a job reachable only through CV-Library stays left out, unasked.
    assert not livepostings.needs_posting(group(1, "https://www.cv-library.co.uk/job/1"), good)
    assert livepostings.needs_posting(group(1, UK_PAGE.format(1),
                                            "https://www.cv-library.co.uk/job/1"), good)
    looked_up = group(1)
    looked_up.link_from_web = ""
    assert not livepostings.needs_posting(looked_up, good)


def test_an_address_is_kept_only_when_the_provider_s_web_search_returned_it():
    groups = [group(0), group(1), group(2), group(3)]
    notes = (f"JOB J0 {CAREERS.format(0)}\nJOB J1 {CAREERS.format(1)}\n"
             "JOB J2 https://www.cv-library.co.uk/job/2\nJOB J3 NOT FOUND")
    client = Researcher(
        [(notes, [CAREERS.format(0) + "/", "https://www.cv-library.co.uk/job/2"], 3)],
        [[{"id": "J0", "url": CAREERS.format(0)}, {"id": "J1", "url": CAREERS.format(1)},
          {"id": "J2", "url": "https://www.cv-library.co.uk/job/2"}, {"id": "J3", "url": ""}]])
    assert livepostings.find_postings(client, groups, [0, 1, 2, 3]) == 1
    # J1's address appears only in the written notes; J2 is CV-Library; J3 wasn't found.
    assert [g.link_from_web for g in groups] == [CAREERS.format(0), "", "", ""]
    assert "radar test systems" in client.prompts[0]
    assert "J3 | Hardware Engineer" in client.prompts[0]


def test_an_answer_from_memory_finds_nothing_and_is_asked_again_next_time():
    groups = [group(0)]
    client = Researcher([(f"JOB J0 {CAREERS.format(0)}", [CAREERS.format(0)], 0)])
    assert livepostings.find_postings(client, groups, [0]) == 0
    assert groups[0].link_from_web is None


def test_a_job_s_own_or_uk_visitors_only_pages_are_never_its_open_posting():
    groups = [group(0), group(1)]
    other_uk = UK_PAGE.format(99)
    client = Researcher(
        [(f"JOB J0 {UK_PAGE.format(0)}\nJOB J1 {other_uk}", [UK_PAGE.format(0), other_uk], 2)],
        [[{"id": "J0", "url": UK_PAGE.format(0)}, {"id": "J1", "url": other_uk}]])
    assert livepostings.find_postings(client, groups, [0, 1]) == 0
    assert [g.link_from_web for g in groups] == ["", ""]


def test_a_site_that_only_repeats_other_sites_ads_is_never_the_open_posting():
    # Search 17's one find was a JobLeads page: it refuses Jobcu and shows the employer only to
    # paying members, no nearer the employer than the link the job had.
    groups = [group(0), group(1), group(2), group(3)]
    pages = [
        "https://www.jobleads.com/uk/job/hardware-engineer--luton--e1",
        "https://bebee.com/gb/jobs/embedded-software-engineer--fj-123",
        "https://www.itjobswatch.co.uk/jv/ExampleAgency/Fictional-Role-UK-123",
        CAREERS.format(3),
    ]
    client = Researcher(
        [("\n".join(f"JOB J{n} {page}" for n, page in enumerate(pages)), pages, 4)],
        [[{"id": f"J{n}", "url": page} for n, page in enumerate(pages)]])
    assert livepostings.find_postings(client, groups, [0, 1, 2, 3]) == 1
    assert [g.link_from_web for g in groups] == ["", "", "", CAREERS.format(3)]
    assert "only lists other sites' ads" in livepostings.RESEARCH_SYSTEM


def test_reached_ai_limit_leaves_the_rest_unasked_and_a_cached_look_up_isn_t_paid_twice():
    groups = [group(n) for n in range(7)]
    cache = {}
    first = Researcher([(f"JOB J0 {CAREERS.format(0)}", [CAREERS.format(0)], 5),
                        AILimitReached("limit")],
                       [[{"id": "J0", "url": CAREERS.format(0)}]])
    assert livepostings.find_postings(first, groups, list(range(7)), research_cache=cache) == 1
    assert groups[0].link_from_web == CAREERS.format(0)
    assert all(g.link_from_web is None for g in groups[5:]) and len(cache) == 1
    again = [group(n) for n in range(5)]
    cached = Researcher([], [[{"id": "J0", "url": CAREERS.format(0)}]])
    assert livepostings.find_postings(cached, again, list(range(5)), research_cache=cache) == 1
    assert cached.prompts == []


def test_a_declined_answer_skips_only_its_own_jobs_and_a_lost_connection_stops():
    groups = [group(n) for n in range(10)]
    client = Researcher([AIRefused("declined"),
                         (f"JOB J5 {CAREERS.format(5)}", [CAREERS.format(5)], 5)],
                        [[{"id": "J5", "url": CAREERS.format(5)}]])
    assert livepostings.find_postings(client, groups, list(range(10))) == 1
    assert all(g.link_from_web is None for g in groups[:5])  # asked again next time
    assert groups[5].link_from_web == CAREERS.format(5)
    stopped = Researcher([AIUnavailable("down")])
    assert livepostings.find_postings(stopped, [group(n) for n in range(10)], list(range(10))) == 0
    assert len(stopped.prompts) == 1


def test_jobs_whose_found_posting_is_one_page_are_possible_duplicates_of_the_best_scored():
    groups = [group(n) for n in range(5)]
    for n, url in enumerate([CAREERS.format(1), CAREERS.format(1) + "/", CAREERS.format(2), "",
                             None]):
        groups[n].link_from_web = url
    scores = {0: 70, 1: 75, 2: 75, 3: 80, 4: 80}
    assert livepostings.same_postings(groups, [0, 1, 2, 3, 4], scores.get) == {0: 1}


def test_grounded_online_posting_dates_require_quoted_words_in_notes():
    from datetime import UTC, datetime

    now = datetime(2026, 12, 30, 18, 0, tzinfo=UTC)
    groups = [group(0), group(1)]
    notes = (f"JOB J0 {CAREERS.format(0)} (posted 21 days ago)\n"
             f"JOB J1 {CAREERS.format(1)} (no date stated)")
    client = Researcher(
        [(notes, [CAREERS.format(0), CAREERS.format(1)], 2)],
        [[
            {"id": "J0", "url": CAREERS.format(0), "date_posted": "",
             "date_words": "21 days ago"},
            # Ungrounded hallucinated date: "2026-11-01" is absent from the notes.
            {"id": "J1", "url": CAREERS.format(1), "date_posted": "2026-11-01",
             "date_words": "2026-11-01"},
        ]],
    )
    dates: dict[int, datetime] = {}
    assert livepostings.find_postings(
        client, groups, [0, 1], started_at=now,
        on_date=lambda idx, when: dates.__setitem__(idx, when),
    ) == 2
    assert set(dates) == {0}
    assert dates[0].date().isoformat() == "2026-12-09"


def board_group(n, *urls, kinds=None):
    copies = [FoundJob(source=f"s{k}", source_job_id=f"{n}-{k}", url=url,
                       title="Hardware Engineer", company="FakeCo", location_text="Munich",
                       country="DE", description="FakeCo in Munich builds power converters.")
              for k, url in enumerate(urls)]
    return JobGroup(copies, source_kinds=kinds or {f"s{k}": "aggregator" for k in range(len(urls))})


ADZUNA = "https://www.adzuna.de/details/{}"
BA = "https://www.arbeitsagentur.de/jobsuche/jobdetail/{}"


def test_a_good_job_whose_links_all_lead_through_job_sites_gets_its_employer_page_looked_up():
    # Search 18's best jobs had only Adzuna, Arbeitsagentur and trabajo links; one ended on
    # CV-Library behind Adzuna and one on a blank page.
    good, weak = {"score": 70}, {"score": 55}
    assert livepostings.needs_posting(board_group(1, ADZUNA.format(1), BA.format(1)), good)
    assert not livepostings.needs_posting(board_group(1, ADZUNA.format(1)), weak)
    workday = "https://fakeco.wd3.myworkdayjobs.com/External/job/Munich/HW_1"
    assert not livepostings.needs_posting(board_group(1, ADZUNA.format(1), workday), good)
    own = board_group(1, "https://careers.fakeco.example/1", kinds={"s0": "employer"})
    assert not livepostings.needs_posting(own, good)
    unknown = board_group(1, "https://jobs.fakeco.example/hardware-engineer")
    assert not livepostings.needs_posting(unknown, good)  # likely the employer's own site


def test_only_the_employers_page_of_that_vacancy_counts_as_a_direct_link():
    groups = [board_group(n, ADZUNA.format(n)) for n in range(4)]
    pages = ["https://de.linkedin.com/jobs/view/hardware-engineer-1", "https://fakeco.example/jobs/",
             CAREERS.format(2), "https://fakeco.example/stellenangebote?id=77"]
    client = Researcher(
        [("\n".join(f"JOB J{n} {page}" for n, page in enumerate(pages)), pages, 4)],
        [[{"id": f"J{n}", "url": page} for n, page in enumerate(pages)]])
    assert livepostings.find_postings(client, groups, [0, 1, 2, 3]) == 2
    assert [g.link_from_web for g in groups] == ["", "", CAREERS.format(2), pages[3]]
    assert "| employer's page |" in client.prompts[0]
    uk_only = Researcher([(f"JOB J0 {CAREERS.format(0)}", [CAREERS.format(0)], 1)],
                         [[{"id": "J0", "url": CAREERS.format(0)}]])
    livepostings.find_postings(uk_only, [group(0)], [0])
    assert "| any page open to applicants from any country |" in uk_only.prompts[0]


REDIRECT = "https://redirect.search.example/r/{}"


def test_the_log_counts_postings_kept_why_the_others_weren_t_and_sources_naming_no_page(caplog):
    # Gemini lists its search sources as Google redirect links titled with the page's site: they
    # name no page, so they can't confirm an address, and Jobcu never follows them to find out.
    groups = [group(n) for n in range(4)]
    cv_library = "https://www.cv-library.co.uk/job/2"
    notes = (f"JOB J0 {CAREERS.format(0)}\nJOB J1 {CAREERS.format(1)}\nJOB J2 {cv_library}\n"
             "JOB J3 NOT FOUND")
    sources = [CAREERS.format(0), (REDIRECT.format(1), "careers.fakeco.example"),
               (REDIRECT.format(2), "jobs.otherco.example"), (cv_library, "CV-Library: job 2")]
    client = Researcher([(notes, sources, 4)],
                        [[{"id": "J0", "url": CAREERS.format(0)},
                          {"id": "J1", "url": CAREERS.format(1)},
                          {"id": "J2", "url": cv_library}, {"id": "J3", "url": ""}]])
    with caplog.at_level(logging.INFO, logger="jobcu.livepostings"):
        assert livepostings.find_postings(client, groups, [0, 1, 2, 3]) == 1
    assert [g.link_from_web for g in groups] == [CAREERS.format(0), "", "", ""]
    assert ("Open postings: 1 of 4 jobs kept (not kept: 1 not among the provider's sources, "
            "1 CV-Library or a blocked site, 1 no address named); the provider's 4 sources "
            "include 2 that name no page") in caplog.text


def test_a_source_names_no_page_only_when_its_title_is_another_site():
    assert livepostings.names_no_page(Source(REDIRECT.format(1), "careers.fakeco.example"))
    assert livepostings.names_no_page(Source(REDIRECT.format(1), "www.FakeCo.example"))
    page = CAREERS.format(1)
    for title in ("careers.fakeco.example", "fakeco.example", "Hardware Engineer - FakeCo", ""):
        assert not livepostings.names_no_page(Source(page, title))
    assert not livepostings.names_no_page(Source("https://www.fakeco.example/jobs/1",
                                                 "fakeco.example"))


@pytest.mark.parametrize(("job", "url", "why"), [
    (group(0), "careers.fakeco.example/jobs/9", "not a web address"),
    (board_group(0, ADZUNA.format(0)), "https://www.stepstone.de/stellenangebote--9",
     "a job site's page, not the employer's"),
    (board_group(0, ADZUNA.format(0)), "https://fakeco.example/karriere/", "a list of jobs, "
     "not one vacancy"),
    (group(0), "https://careers.fakeco.example/jobs/unlisted", "not among the provider's sources"),
    (group(0), "https://www.cv-library.co.uk/job/9", "CV-Library or a blocked site"),
    (group(0), UK_PAGE.format(9), "takes only visitors in the UK"),
    (group(0), "https://www.jobleads.com/uk/job/hardware-engineer--e9",
     "a site that only repeats other sites' ads"),
    (group(0, UK_PAGE.format(0), CAREERS.format(0)), CAREERS.format(0),
     "one of the job's own links"),
    (group(0), CAREERS.format(9), ""),
])
def test_each_address_that_can_t_be_the_posting_says_why(job, url, why):
    listed = ["careers.fakeco.example/jobs/9", "https://www.stepstone.de/stellenangebote--9",
              "https://fakeco.example/karriere/", "https://www.cv-library.co.uk/job/9",
              UK_PAGE.format(9), "https://www.jobleads.com/uk/job/hardware-engineer--e9",
              CAREERS.format(0), CAREERS.format(9)]
    reply = ResearchReply("notes", [Source(page) for page in listed], Usage(10, 5, web_searches=1))
    assert livepostings.why_not_usable(url, reply, job) == why
    assert livepostings.usable(url, reply, job) is (why == "")


class NamedResearcher(Researcher):
    """A client that says which provider and model do its web research, and keeps its notes."""

    def __init__(self, replies, structured=(), model="model-a"):
        super().__init__(replies, structured)
        self.model, self.notes = model, []

    def research_endpoint(self):
        return "fictional", self.model, None

    def notify(self, message):
        self.notes.append(message)


def test_the_provider_s_own_link_to_a_result_is_never_kept_as_the_posting(caplog):
    # 2026-11-13: four answers named the search provider's redirect link itself. It was "among the
    # sources", so four cards showed it as "Employer's site, found online", destination unknown.
    groups = [group(0)]
    client = Researcher([(f"JOB J0 {REDIRECT.format(0)}",
                          [(REDIRECT.format(0), "careers.fakeco.example")], 3)],
                        [[{"id": "J0", "url": REDIRECT.format(0)}]])
    with caplog.at_level(logging.INFO, logger="jobcu.livepostings"):
        assert livepostings.find_postings(client, groups, [0]) == 0
    assert groups[0].link_from_web == ""
    assert "not kept: 1 a search link that names no page" in caplog.text
    google = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/FICTIONAL"
    reply = ResearchReply("notes", [Source(google)], Usage(10, 5, web_searches=1))
    assert livepostings.why_not_usable(google, reply, group(0)) == (
        "a search link that names no page")


def test_a_provider_whose_sources_name_no_pages_isn_t_asked_for_more_postings():
    # Each such look-up of five jobs used about 30 web searches and could confirm nothing.
    groups = [group(n) for n in range(12)]
    redirects = [(REDIRECT.format(n), "careers.fakeco.example") for n in range(3)]
    client = NamedResearcher([("JOB J0 NOT FOUND", redirects, 30)],
                             [[{"id": f"J{n}", "url": ""} for n in range(5)]])
    assert livepostings.find_postings(client, groups, list(range(12))) == 0
    assert len(client.prompts) == 1 and client.notes == [livepostings.NO_PAGES_NOTE]
    assert [g.link_from_web for g in groups] == [""] * 5 + [None] * 7  # the rest: not asked

    again = NamedResearcher([])  # remembered: the next search spends nothing on it
    assert livepostings.find_postings(again, groups, list(range(5, 12))) == 0
    assert again.prompts == [] and again.notes == [livepostings.NO_PAGES_NOTE]

    # Another model's sources are its own matter, and sources naming pages keep it asked.
    other = NamedResearcher(
        [(f"JOB J5 {CAREERS.format(5)}", [CAREERS.format(5)], 2),
         ("JOB J10 NOT FOUND", [CAREERS.format(10)], 2)],
        [[{"id": "J5", "url": CAREERS.format(5)}], [{"id": "J10", "url": ""}]], model="model-b")
    assert livepostings.find_postings(other, groups, list(range(5, 12))) == 1
    assert len(other.prompts) == 2 and other.notes == []
    assert groups[5].link_from_web == CAREERS.format(5)


class SearchingResearcher(NamedResearcher):
    """A provider whose web searches list every page they returned, cited or not: each reply is
    (notes, cited addresses, pages found, web searches)."""

    def research(self, **request):
        self.prompts.append(request["prompt"])
        text, cited, found, searches = self.replies.pop(0)
        return ResearchReply(text, [Source(url) for url in cited],
                             Usage(10, 5, web_searches=searches),
                             search_results=[Source(url) for url in found])


def test_an_address_named_without_a_citation_counts_when_the_search_found_that_page():
    # A provider may name a posting's address as plain text and cite nothing (one plan's eight
    # look-ups kept 0 of 36 jobs that way); the pages its searches returned show it is real.
    groups = [group(0), group(1)]
    notes = f"JOB J0 {CAREERS.format(0)}\nJOB J1 {CAREERS.format(1)}"
    client = SearchingResearcher(
        [(notes, [], [CAREERS.format(0), "https://jobs.otherco.example/list"], 4)],
        [[{"id": "J0", "url": CAREERS.format(0)}, {"id": "J1", "url": CAREERS.format(1)}]])
    assert livepostings.find_postings(client, groups, [0, 1]) == 1
    # J1's address is neither cited nor among the pages found: written from memory.
    assert [g.link_from_web for g in groups] == [CAREERS.format(0), ""]
    assert client.notes == []


def test_a_provider_whose_searches_list_no_pages_isn_t_asked_for_more_postings():
    # It searched and named addresses but listed no page at all: it can confirm none of them,
    # so the rest of the search's posting look-ups would buy nothing.
    groups = [group(n) for n in range(12)]
    client = SearchingResearcher(
        [(f"JOB J0 {CAREERS.format(0)}", [], [], 9)],
        [[{"id": "J0", "url": CAREERS.format(0)}] + [{"id": f"J{n}", "url": ""}
                                                      for n in range(1, 5)]])
    assert livepostings.find_postings(client, groups, list(range(12))) == 0
    assert len(client.prompts) == 1 and client.notes == [livepostings.NO_PAGES_NOTE]
    assert [g.link_from_web for g in groups] == [""] * 5 + [None] * 7  # the rest: not asked
    again = SearchingResearcher([])  # remembered: the next search spends nothing on it
    assert livepostings.find_postings(again, groups, list(range(5, 12))) == 0
    assert again.prompts == [] and again.notes == [livepostings.NO_PAGES_NOTE]


def test_an_answer_naming_no_address_and_listing_no_page_keeps_the_provider_asked():
    # "NOT FOUND" for every job says nothing about whether the provider can name pages.
    groups = [group(n) for n in range(7)]
    client = SearchingResearcher(
        [("JOB J0 NOT FOUND", [], [], 5),
         (f"JOB J5 {CAREERS.format(5)}", [], [CAREERS.format(5)], 2)],
        [[{"id": "J5", "url": CAREERS.format(5)}]])
    assert livepostings.find_postings(client, groups, list(range(7))) == 1
    assert len(client.prompts) == 2 and client.notes == []
    assert groups[5].link_from_web == CAREERS.format(5)


def test_a_cached_look_up_keeps_the_pages_its_searches_found():
    cache: dict = {}
    client = SearchingResearcher([(f"JOB J0 {CAREERS.format(0)}", [], [CAREERS.format(0)], 2)],
                                 [[{"id": "J0", "url": CAREERS.format(0)}]])
    reply, _ = livepostings._look_up(client, ["J0 | Hardware Engineer"], 1, cache)
    assert reply.search_results == [Source(CAREERS.format(0))]
    again = SearchingResearcher([], [[{"id": "J0", "url": CAREERS.format(0)}]])
    cached, answer = livepostings._look_up(again, ["J0 | Hardware Engineer"], 1, cache)
    assert again.prompts == [] and cached.search_results == [Source(CAREERS.format(0))]
    assert answer.jobs[0].url == CAREERS.format(0)


def test_posting_look_ups_use_search_only_everyday_effort_and_parallel_batches_after_probe():
    import re

    from jobcu.settings import AISettings, Settings

    requests = []

    class ParallelResearcher:
        parallel_requests = 3
        settings = Settings(ai=AISettings(scoring_effort="low", reasoning_effort="medium"))

        def research(self, **request):
            requests.append(request)
            first_id = re.search(r"J(\d+)", request["prompt"]).group(1)
            url = CAREERS.format(first_id)
            return ResearchReply(f"JOB J{first_id} {url}", [Source(url)],
                                 Usage(10, 5, web_searches=2))

        def generate(self, output, **request):
            first_id = re.search(r"JOB J(\d+)", request["prompt"]).group(1)
            return output.model_validate({"jobs": [{"id": f"J{first_id}",
                                                    "url": CAREERS.format(first_id)}]})

    groups = [group(n) for n in range(12)]
    client = ParallelResearcher()
    assert livepostings.find_postings(client, groups, list(range(12))) == 3
    assert len(requests) == 3
    assert all(req["fetch_pages"] is False for req in requests)
    assert all(req["effort"] == "low" for req in requests)
    assert groups[0].link_from_web == CAREERS.format(0)
    assert groups[5].link_from_web == CAREERS.format(5)
    assert groups[10].link_from_web == CAREERS.format(10)


@pytest.mark.parametrize("url", [
    "https://app.usemimi.com/jobs/fictional-1",
    "https://de.jobted.com/job/fictional-2",
    "https://magnet.me/en/jobs/fictional-3",
    "https://www.get-in-it.de/jobsuche/p12345",
    "https://remotely.de/jobs/fictional-4",
    "https://startup.jobs/fictional-5",
    "https://www.efinancialcareers.co.uk/jobs-fictional-6",
])
def test_employer_posting_lookup_rejects_aggregators_and_job_boards(url):
    reply = ResearchReply("notes", [Source(url)], Usage(10, 5, web_searches=1))
    assert not livepostings.usable(url, reply, board_group(0, ADZUNA.format(0)))


def test_hosted_ats_links_do_not_trigger_employer_posting_lookup():
    good = {"score": 82}
    for ats in (
        "https://acme.dvinci-hr.com/en/jobs/42/role",
        "https://acme.eightfold.ai/careers/job/43",
        "https://fa-acme.fa.em2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX/job/44",
        "https://careers-acme.icims.com/jobs/45/role/job",
    ):
        assert not livepostings.needs_posting(board_group(1, ADZUNA.format(1), ats), good)


def _group_in(location_text: str, country: str = "DE", title: str = "Ward Nurse",
              company: str = "North Clinic") -> JobGroup:
    copy = FoundJob(source="jsearch", source_job_id="1",
                    url="https://de.linkedin.com/jobs/view/fictional-1",
                    title=title, company=company, location_text=location_text,
                    country=country, description=f"{company} in {location_text}.")
    return JobGroup([copy], source_kinds={"jsearch": "aggregator"})


@pytest.mark.parametrize(("job_loc", "country", "url"), [
    ("Berlin", "DE",
     "https://careers.northclinic.example/job/M%C3%BCnchen-Ward-Nurse-BY-81371/1448248933/"),
    ("Köln", "DE",
     "https://careers.northclinic.example/job/M%C3%BCnchen-Ward-Nurse-BY-81371/1448248933/"),
    ("Berlin", "DE",
     "https://northclinic.wd3.myworkdayjobs.com/Careers/job/Munich/Ward-Nurse_R1"),
    ("Leeds", "GB",
     "https://careers.northclinic.example/jobs/ward-nurse-bristol"),
])
def test_posting_url_for_a_different_distant_city_is_rejected(job_loc, country, url):
    reply = ResearchReply("notes", [Source(url)], Usage(10, 5, web_searches=1))
    job = _group_in(job_loc, country)
    assert livepostings.why_not_usable(url, reply, job) == "a posting in a different city"
    assert not livepostings.usable(url, reply, job)


@pytest.mark.parametrize(("job_loc", "country", "url", "title", "company"), [
    # Same city matches.
    ("Munich", "DE",
     "https://careers.northclinic.example/job/M%C3%BCnchen-Ward-Nurse-BY-81371/1448248933/",
     "Ward Nurse", "North Clinic"),
    # Nearby commuter town within 60 km matches (Beaconsfield is ~9 km from High Wycombe).
    ("High Wycombe", "GB",
     "https://careers.northclinic.example/job-details/ward-nurse-beaconsfield",
     "Ward Nurse", "North Clinic"),
    # Multi-city job accepts a posting for any one of its listed cities (semicolon or comma).
    ("Hamburg; Munich", "DE",
     "https://northclinic.wd3.myworkdayjobs.com/Careers/job/Hamburg/Ward-Nurse_R1",
     "Ward Nurse", "North Clinic"),
    ("St. Wendel, Bad Homburg", "DE",
     "https://northclinic.wd3.myworkdayjobs.com/Careers/job/St-Wendel-Germany/Ward-Nurse_R1",
     "Ward Nurse", "North Clinic"),
    # Country-only job (town not yet known) is not rejected on city.
    ("Deutschland", "DE",
     "https://careers.northclinic.example/job/M%C3%BCnchen-Ward-Nurse-BY-81371/1448248933/",
     "Ward Nurse", "North Clinic"),
    # Generic job/slug words ("stelle", "reading", "essen") and street addresses never false-fire.
    ("Darmstadt", "DE",
     "https://careers.northclinic.example/job/stelle-ward-nurse-darmstadt",
     "Ward Nurse", "North Clinic"),
    ("Berlin", "DE",
     "https://careers.northclinic.example/job/stelle-ward-nurse-full-time",
     "Ward Nurse", "North Clinic"),
    ("London", "GB",
     "https://northclinic.wd3.myworkdayjobs.com/Careers/job/GBGlasgow2-Atlantic-Square-York-Street/Ward-Nurse_R1",
     "Ward Nurse", "North Clinic"),
    # A city word that is part of the job title or company name is ignored.
    ("Berlin", "DE",
     "https://careers.northclinic.example/jobs/hamburg-clinic-ward-nurse",
     "Ward Nurse", "Hamburg Clinic GmbH"),
])
def test_posting_url_location_guard_keeps_same_nearby_multi_city_and_generic_urls(
        job_loc, country, url, title, company):
    reply = ResearchReply("notes", [Source(url)], Usage(10, 5, web_searches=1))
    job = _group_in(job_loc, country, title=title, company=company)
    assert livepostings.why_not_usable(url, reply, job) == ""
    assert livepostings.usable(url, reply, job)


def test_a_date_in_the_next_jobs_notes_cannot_hide_a_fresh_posting():
    from datetime import UTC, datetime

    now = datetime(2026, 10, 12, 16, tzinfo=UTC)
    url, other = CAREERS.format(7), CAREERS.format(8)
    notes = f"JOB J0 {url} (no date)\n**JOB J1** {other} (posted 68 days ago)"
    client = Researcher(
        [(notes, [url, other], 2)],
        [[{"id": "J0", "url": url, "date_words": "68 days ago"},
          {"id": "J1", "url": other, "date_words": "68 days ago"}]],
    )
    dates = {}
    assert livepostings.find_postings(
        client, [group(0), group(1)], [0, 1], started_at=now,
        on_date=dates.__setitem__,
    ) == 2
    assert set(dates) == {1}


@pytest.mark.parametrize("day,quote,notes", [
    ("", "6 days ago", "posted 76 days ago"),
    ("2026-02-02", "2026", "open since 2026"),
    ("2026-02-02", "posted 2 March 2026", "posted 2 March 2026"),
    ("", "9999999999 days ago", "9999999999 days ago"),
])
def test_partial_or_conflicting_date_quotes_do_not_establish_an_age(day, quote, notes):
    from datetime import UTC, datetime

    now = datetime(2026, 10, 12, 16, tzinfo=UTC)
    assert livepostings.parse_online_date(day, quote, notes, now) is None


def test_a_freehire_forwarding_link_still_needs_an_employer_posting():
    from jobcu import onlinepostings

    url = "https://freehire.me/api/v1/go/fictional-vacancy?src=api"
    job = group(0, url)
    assert livepostings.needs_posting(job, {"score": 77})
    assert livepostings.wants_posting_url(job)
    assert not onlinepostings.can_read_directly(url)
    assert not livepostings.needs_posting(group(0, url, CAREERS.format(0)), {"score": 77})
    job.link_from_web = CAREERS.format(0)
    assert not livepostings.needs_posting(job, {"score": 77})


def test_a_sourced_address_for_a_different_job_cannot_migrate_within_the_batch():
    groups = [group(0), group(1)]
    a, b = CAREERS.format(1), CAREERS.format(10)
    notes = f"JOB J0 [Here]({b})\nJOB J1 {a}."
    client = Researcher([(notes, [a, b], 2)], [[{"id": "J0", "url": a}, {"id": "J1", "url": a}]])
    assert livepostings.find_postings(client, groups, [0, 1]) == 1
    assert groups[0].link_from_web is None and groups[1].link_from_web == a


def test_only_the_uniquely_grounded_address_resolves_a_conflict_and_no_disputed_date_survives():
    from datetime import UTC, datetime

    a, b = CAREERS.format(0), CAREERS.format(1)
    groups = [group(0), group(1)]
    notes = f"JOB J0 [{a}]({a}) 7 days ago\nJOB J1 {b}"
    client = Researcher([(notes, [a, b], 2)], [[
        {"id": "J0", "url": a, "date_words": "7 days ago"}, {"id": "J0", "url": b},
        {"id": "J1", "url": ""}, {"id": "J1", "url": b}]])
    dates = {}
    assert livepostings.find_postings(client, groups, [0, 1], started_at=datetime.now(UTC),
                                      on_date=dates.__setitem__) == 1
    assert groups[0].link_from_web == a and groups[1].link_from_web is None and not dates
