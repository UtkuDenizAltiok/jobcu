"""Company career systems and the employer directory, with made-up companies and answers."""

import dataclasses
import json
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest

from jobcu import db, listmemory
from jobcu.keystore import KeyStore
from jobcu.keywords import SearchTerm
from jobcu.location import Place
from jobcu.placenames import OTHER
from jobcu.sources import (
    all_sources,
    ashby,
    careers,
    freehire,
    greenhouse,
    lever,
    recruitee,
    successfactors,
    teamtailor,
    workable,
)
from jobcu.sources import workday as wd
from jobcu.sources.base import FoundJob, JobQuery, SourceContext, SourceError, SourceReport
from jobcu.sources.budget import Limits
from jobcu.sources.careers import Employer, job_types_from_text, keep_job
from jobcu.sources.http import ASK_AGAIN_AFTER, Blocked, PoliteClient

NOW = datetime.now(UTC)


@pytest.mark.parametrize("previous_requests", [0, 1])
def test_detail_reader_created_without_search_still_shares_its_request_budget(
        monkeypatch, previous_requests):
    calls = []
    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(200, json={"content": "Full fictional requirements"})
    monkeypatch.setattr(careers, "LIMITS", Limits(per_search=1))
    source = greenhouse.GreenhouseSource()
    ctx = context(handler, source.id)
    ctx.report.requests = previous_requests
    try:
        first = source.load_details(job(), ctx)
        second = source.load_details(job(), ctx)
        assert first.description_is_complete == (previous_requests == 0)
        assert not second.description_is_complete
        assert len(calls) == 1 - previous_requests
        assert ctx.report.requests == source._budget.used_this_search == 1
        assert ctx.report.status == "partial" and "most requests" in ctx.report.message
    finally:
        ctx.http.close()


def term(text, language="en", kind="job_title"):
    return SearchTerm(text=text, language=language, kind=kind)


def context(handler, source_id="test"):
    http = PoliteClient(min_intervals={}, sleep=lambda s: None,
                        transport=httpx.MockTransport(handler))
    return SourceContext(http, KeyStore(), SourceReport(source_id, source_id), lambda: False,
                         lambda message: None)


def employer(system="greenhouse", board="fakeco", countries=("IE", "GB"), elsewhere=True,
             name="FakeCo"):
    return Employer(name, system, board, tuple(countries), elsewhere)


def job(title="Hardware Engineer", location="Dublin, Ireland", country=None, hours_ago=2,
        description=""):
    return FoundJob(source="greenhouse", source_job_id="fakeco/1", url="https://example.test/1",
                    title=title, location_text=location, country=country,
                    posted_at=NOW - timedelta(hours=hours_ago), date_precision="exact",
                    description=description)


def query(countries=("IE",), terms=None, places=(), hours=24):
    return JobQuery(list(countries), list(places), terms or [term("Hardware Engineer")], hours, NOW)


# --- Keeping the right jobs -----------------------------------------------------------


def test_a_town_s_name_alone_tells_the_country_when_it_is_big_enough():
    # GE Vernova's site gives no country: "Rugby" was dropped as unclear (search 10).
    q = query(countries=("GB", "IE", "DE"), terms=[term("Graduate")])
    start = NOW - timedelta(hours=72)
    company = employer(countries=("GB", "DE", "IE"), elsewhere=True)
    for town in ("Rugby", "Stafford", "Carrigaline"):
        kept = keep_job(job("Electrical Graduate Programme", town), company, q, start)
        assert kept is not None and kept.country == ("IE" if town == "Carrigaline" else "GB")
    # Places abroad, villages and parts of a longer name still count as unclear.
    for place in ("Salt Lake City", "Hyderabad", "Greenville", "Wilmington", "2 Locations"):
        assert keep_job(job("Electrical Graduate Programme", place), company, q, start) is None


def test_keeps_fresh_matching_jobs_in_the_countries_searched():
    q = query(["IE", "GB"])
    start = NOW - timedelta(hours=24)
    kept = keep_job(job(), employer(), q, start)
    assert kept.country == "IE" and kept.company == "FakeCo"
    assert kept.employer_url == "https://example.test/1"  # the employer's own ad
    # An older job is kept only to date the same job elsewhere, and only if its title matches.
    older = keep_job(job(hours_ago=30), employer(), q, start)
    assert older is not None and older.older_copy and not kept.older_copy
    assert keep_job(job(title="Account Executive", hours_ago=30), employer(), q, start) is None
    assert keep_job(job(location="Munich, Germany"), employer(), q, start) is None
    assert keep_job(job(location="Dublin, CA"), employer(), q, start) is None
    # A title the search words miss goes to the person's AI for a look (relevance.py).
    unmatched = keep_job(job(title="Account Executive"), employer(), q, start)
    assert unmatched is not None and unmatched.title_unmatched
    assert not kept.title_unmatched


def test_unclear_locations_depend_on_where_the_company_hires():
    q = query(["IE"])
    start = NOW - timedelta(hours=24)
    # A company that only hires in Ireland: an unclear place is taken as Ireland.
    only_ireland = employer(countries=("IE",), elsewhere=False)
    assert keep_job(job(location="Head Office"), only_ireland, q, start).country == "IE"
    # A company that also hires far away: only jobs open to Europe are kept.
    assert keep_job(job(location="Remote"), employer(), q, start) is None
    kept = keep_job(job(location="Remote - EMEA"), employer(countries=("IE", "GB")), q, start)
    assert kept is not None and kept.country == "IE"


def test_job_languages_and_places_follow_the_jobs_country():
    q = query(["DE"], terms=[term("Hardwareentwickler", "de")],
              places=[Place(name="Munich", local_name="München", country="DE", kind="city",
                            radius_km=None)])
    start = NOW - timedelta(hours=24)
    company = employer(countries=("DE",))
    assert keep_job(job("Hardwareentwickler (m/w/d)", "München, Germany"), company, q, start)
    assert keep_job(job("Hardwareentwickler (m/w/d)", "Berlin, Germany"), company, q, start) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Full-time", ["full_time_permanent", "fixed_term"]),
        ("Permanent", ["full_time_permanent"]),
        ("fulltime_permanent", ["full_time_permanent"]),
        ("fulltime_fixed_term", ["fixed_term"]),
        ("parttime_permanent", ["part_time"]),
        ("PartTime", ["part_time"]),
        ("Intern", ["internship_or_working_student"]),
        ("Werkstudent (Teilzeit)", ["internship_or_working_student", "part_time"]),
        ("Contract", ["freelance_or_contract", "fixed_term"]),
        # A graduate programme is a graduate's full-time job, not an internship.
        ("Graduate Programme 2027", []),
        ("Regular", ["full_time_permanent"]),
        ("", []),
        (None, []),
    ],
)
def test_job_types_from_career_system_wording(text, expected):
    assert job_types_from_text(text) == expected


# --- The common search ----------------------------------------------------------------


def test_one_company_failing_never_stops_the_others(monkeypatch):
    directory = (employer(board="gone"), employer(board="fakeco"), employer(board="other",
                                                                            countries=("DE",)))
    monkeypatch.setattr(careers, "load_directory", lambda: directory)

    def handler(request):
        if "/gone/" in request.url.path:
            return httpx.Response(404, json={"error": "not found"})
        return httpx.Response(200, json={"jobs": [{
            "id": 7, "title": "Hardware Engineer", "location": {"name": "Cork, Ireland"},
            "first_published": NOW.isoformat(), "absolute_url": "https://example.test/7"}]})

    source = greenhouse.GreenhouseSource()
    ctx = context(handler, "greenhouse")
    jobs = list(source.search(query(["IE"]), ctx))
    # One answer lists every job, so the company known only in Germany is asked too: its new
    # job in Cork is found the day it is posted, not after the next directory check.
    assert sorted(j.source_job_id for j in jobs) == ["fakeco/7", "other/7"]
    assert ctx.report.requests == 3
    assert ctx.report.status == "partial" and "1 of 3" in ctx.report.message

    # A system read country by country asks only the employers known to hire there.
    source.asks_every_employer = False
    assert source.covers(query(["IE"])) and not source.covers(query(["FR"]))
    ctx = context(handler, "greenhouse")
    assert [j.source_job_id for j in source.search(query(["IE"]), ctx)] == ["fakeco/7"]
    assert ctx.report.requests == 2

    monkeypatch.setattr(careers, "load_directory", lambda: directory[:1])
    with pytest.raises(SourceError):
        list(source.search(query(["IE"]), context(handler, "greenhouse")))


def test_a_directory_list_gone_in_searches_a_week_apart_rests_until_it_is_due_again(
        monkeypatch):
    directory = (employer(board="gone", name="Moved Ltd"), employer(board="fakeco"))
    monkeypatch.setattr(careers, "load_directory", lambda: directory)
    answers = {"gone": 404}

    def handler(request):
        board = request.url.path.split("/")[3]
        if answers.get(board) == 404:
            return httpx.Response(404, json={"error": "not found"})
        return httpx.Response(200, json={"jobs": [{
            "id": 7, "title": "Hardware Engineer", "location": {"name": "Cork, Ireland"},
            "first_published": NOW.isoformat(), "absolute_url": "https://example.test/7"}]})

    def search(days):
        ctx = context(handler, "greenhouse")
        at = NOW + timedelta(days=days)
        found = list(greenhouse.GreenhouseSource().search(
            JobQuery(["IE"], [], [term("Hardware Engineer")], 24 * 60, at), ctx))
        return ctx, sorted(job.source_job_id for job in found)

    # Gone in one search and in another three days later: still asked, as any failing list.
    for days in (0, 3):
        ctx, _ = search(days)
        assert ctx.report.requests == 2 and "1 of 2" in ctx.report.message
    # Gone again a week after the first time: moved or closed. The next searches don't ask it
    # and say so once.
    search(8)
    ctx, found = search(9)
    assert ctx.report.requests == 1 and found == ["fakeco/7"] and ctx.report.status == "ok"
    assert "1 company's job list gone in earlier searches wasn't asked" in ctx.report.message
    assert "Moved Ltd" in ctx.report.message and "every month" in ctx.report.message
    # A month after it was last found gone it is asked again; answering, it is read as before.
    answers["gone"] = 200
    ctx, found = search(8 + 31)
    assert found == ["fakeco/7", "gone/7"] and ctx.report.status == "ok"
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM gone_lists").fetchone()[0] == 0


CHALLENGE = ("<html><title>Security Check</title><div class='captcha-box'>Enable JavaScript and "
             "cookies to continue</div></html>")


@pytest.mark.parametrize("list_checked", [False, True])
def test_a_robots_txt_behind_a_human_check_sets_no_rules_but_a_checked_list_is_never_read(
        monkeypatch, list_checked):
    # November 2026: Cloudflare put robots.txt and the web pages of half of Workday's servers
    # (wd1, wd5) behind a check, while the job lists Jobcu reads answered as before. A robots.txt
    # answered with a 4xx status sets no rules (RFC 9309). Jobcu never gets past a check: where
    # the list itself shows one, that company isn't read, and every other company still is.
    first = employer("workday", "https://checked.wd1.myworkdayjobs.com/External", name="Checked")
    second = employer("workday", "https://open.wd3.myworkdayjobs.com/External", name="Open")
    monkeypatch.setattr(careers, "load_directory", lambda: (first, second))
    fresh = [posting("Hardware Engineer", "Posted Today", "/job/Limerick/H_1")]
    sites = {"checked": workday_handler([fresh]), "open": workday_handler([fresh])}
    asked = []

    def handler(request):
        asked.append((request.url.host, request.url.path))
        site = request.url.host.split(".")[0]
        if site == "checked" and (request.url.path == "/robots.txt" or list_checked):
            return httpx.Response(429, text=CHALLENGE, headers={"cf-mitigated": "challenge"})
        return sites[site](request)

    source = wd.WorkdaySource()
    source.parallel = 1
    ctx = context(handler, "workday")
    jobs = list(source.search(query(["IE"]), ctx))
    checked_paths = [path for host, path in asked if host.startswith("checked.")]
    if list_checked:
        assert [job.company for job in jobs] == ["Open"]
        # One standalone site retries once at 10 minutes instead of stalling the search for 30.
        assert checked_paths[0] == "/robots.txt" and len(checked_paths) == 3
        assert checked_paths[1] == checked_paths[2] != "/robots.txt"
        assert ctx.report.status == "partial" and "Checked" in ctx.report.message
    else:
        assert sorted(job.company for job in jobs) == ["Checked", "Open"]


@pytest.mark.parametrize("pattern", ["refused in a row", "one refusal among answers"])
def test_a_workday_server_that_refuses_three_companies_in_a_row_is_not_asked_again(
        monkeypatch, pattern):
    # Workday's wd1 refused every company once this computer had sent it too much (2026-11-25):
    # after three refusals in a row the server isn't asked again in that search. A company that
    # refuses alone (a list that moved gets the same check page) doesn't stop the others.
    names = ["A", "B", "C", "D", "E"]
    directory = tuple(employer("workday", f"https://{name.lower()}.wd1.myworkdayjobs.com/Jobs",
                               name=name) for name in names) + (
        employer("workday", "https://f.wd3.myworkdayjobs.com/Jobs", name="F"),)
    monkeypatch.setattr(careers, "load_directory", lambda: directory)
    fresh = [posting("Hardware Engineer", "Posted Today", "/job/Limerick/H_1")]
    refusing = {"a", "b", "c"} if pattern == "refused in a row" else {"b"}
    asked = []

    def handler(request):
        site = request.url.host.split(".")[0]
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        asked.append(site)
        if site in refusing:
            return httpx.Response(429, text=CHALLENGE, headers={"cf-mitigated": "challenge"})
        return workday_handler([fresh])(request)

    source = wd.WorkdaySource()
    source.parallel = 1
    ctx = context(handler, "workday")
    jobs = list(source.search(query(["IE"]), ctx))
    if pattern == "refused in a row":
        assert [job.company for job in jobs] == ["F"]  # another server is still read
        assert "d" not in asked and "e" not in asked
        # Asked again later in the search (ask_again, twice), it refuses again: one request
        # each time.
        assert asked.count("a") == 3 and asked.count("b") == asked.count("c") == 1
        assert ctx.http.refused_server("x.wd1.myworkdayjobs.com")
    else:
        assert sorted(job.company for job in jobs) == ["A", "C", "D", "E", "F"]
        assert not ctx.http.refused_server("x.wd1.myworkdayjobs.com")
        assert "1 of them asked for a human check" in ctx.report.message


def test_a_workday_server_whose_human_check_ends_within_minutes_is_read_in_the_same_search(
        monkeypatch):
    # 2026-12-03: every Workday server refused a search's first list requests at once and
    # answered as usual six minutes later. Asked again ASK_AGAIN_AFTER[0] after its first
    # refusal, the server is read in the same search, its companies it never got to as well.
    names = ["A", "B", "C", "D"]
    directory = tuple(employer("workday", f"https://{name.lower()}.wd1.myworkdayjobs.com/Jobs",
                               name=name) for name in names)
    monkeypatch.setattr(careers, "load_directory", lambda: directory)
    fresh = [posting("Hardware Engineer", "Posted Today", "/job/Limerick/H_1")]
    slept, asked = [], []

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        asked.append(request.url.host.split(".")[0])
        if sum(slept) < ASK_AGAIN_AFTER[0] - 60:  # the check is over before Jobcu asks again
            return httpx.Response(429, text=CHALLENGE, headers={"cf-mitigated": "challenge"})
        return workday_handler([fresh])(request)

    source = wd.WorkdaySource()
    source.parallel = 1
    ctx = context(handler, "workday")
    ctx.http._sleep = slept.append
    jobs = list(source.search(query(["IE"]), ctx))
    assert sorted(job.company for job in jobs) == names
    assert asked[:3] == ["a", "b", "c"] and "d" in asked[3:]
    assert ASK_AGAIN_AFTER[0] - 60 <= sum(slept) < ASK_AGAIN_AFTER[1] - 60
    assert ctx.report.status == "ok" and not ctx.http.refused_server("x.wd1.myworkdayjobs.com")


def test_a_workday_server_whose_human_check_lasts_twenty_minutes_is_read_in_the_same_search(
        monkeypatch):
    # 2026-12-04: Workday's wd1 refused a search's list requests from its first company on, still
    # refused when asked ten minutes later, and answered as usual within half an hour (89 of 203
    # companies' lists went unread). Asked again ASK_AGAIN_AFTER[1] after its first refusal, the
    # server is read in the same search, one request each time it is asked.
    names = ["A", "B", "C", "D"]
    directory = tuple(employer("workday", f"https://{name.lower()}.wd1.myworkdayjobs.com/Jobs",
                               name=name) for name in names)
    monkeypatch.setattr(careers, "load_directory", lambda: directory)
    fresh = [posting("Hardware Engineer", "Posted Today", "/job/Limerick/H_1")]
    slept, asked = [], []

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        asked.append(request.url.host.split(".")[0])
        if sum(slept) < 20 * 60:  # the check is over twenty minutes after the first refusal
            return httpx.Response(429, text=CHALLENGE, headers={"cf-mitigated": "challenge"})
        return workday_handler([fresh])(request)

    source = wd.WorkdaySource()
    source.parallel = 1
    ctx = context(handler, "workday")
    ctx.http._sleep = slept.append
    ctx.http._clock = lambda: sum(slept)  # time passes only while Jobcu waits
    jobs = list(source.search(query(["IE"]), ctx))
    assert sorted(job.company for job in jobs) == names
    # Three refusals in a row, one more at the first chance, then every company read.
    assert asked[:4] == ["a", "b", "c", "a"] and sorted(set(asked[4:])) == ["a", "b", "c", "d"]
    # Half an hour after the first refusal, and the server's polite pace between requests.
    assert ASK_AGAIN_AFTER[1] - 60 <= sum(slept) <= ASK_AGAIN_AFTER[1] + 60
    assert ctx.report.status == "ok"
    assert not ctx.http.refused_server("x.wd1.myworkdayjobs.com")


def test_a_site_that_refuses_alone_is_asked_again_at_each_chance_and_no_more():
    slept, answers = [], ["check", "check", "check", "check"]

    def handler(request):
        if answers.pop(0) == "check":
            return httpx.Response(403, text=CHALLENGE, headers={"cf-mitigated": "challenge"})
        return httpx.Response(200, json={})

    http = PoliteClient(min_intervals={}, sleep=slept.append, clock=lambda: sum(slept),
                        transport=httpx.MockTransport(handler))
    url = "https://boards-api.greenhouse.io/v1/boards/fakeco/jobs"
    with pytest.raises(Blocked):
        http.get(url)
    assert http.ask_again("boards-api.greenhouse.io")
    assert ASK_AGAIN_AFTER[0] - 60 <= sum(slept) <= ASK_AGAIN_AFTER[0] + 5
    with pytest.raises(Blocked):
        http.get(url)  # still checking at the first chance
    assert http.ask_again("boards-api.greenhouse.io")
    assert ASK_AGAIN_AFTER[1] - 60 <= sum(slept) <= ASK_AGAIN_AFTER[1] + 5
    with pytest.raises(Blocked):
        http.get(url)  # still checking: this was its last chance
    assert not http.ask_again("boards-api.greenhouse.io")
    with pytest.raises(Blocked):
        http.get(url)  # not asked: the site isn't sent another request
    assert answers == ["check"]
    # A site that never refused needs no waiting.
    waited = sum(slept)
    assert http.ask_again("jobs.example.test") and sum(slept) == waited


def test_a_single_refusing_site_retries_once_at_ten_minutes_and_uses_human_check_wait_callback(
        monkeypatch):
    # A permanent human check on a single standalone company retries once at 10 minutes (fitting
    # inside a normal search) instead of holding the finished search open for 30 minutes, and
    # reports the wait via on_human_check_wait rather than as a site-requested Retry-After delay.
    from jobcu.sources import listpages

    directory = (
        Employer("BlockedCo", "listpage", "https://blocked.example.test/careers", ("DE",),
                 jobs=r"/jobs/\d+"),
        Employer("OpenCo", "listpage", "https://open.example.test/careers", ("DE",),
                 jobs=r"/jobs/\d+"),
    )
    monkeypatch.setattr(careers, "load_directory", lambda: directory)
    slept, rate_waits, hc_waits, asked = [], [], [], []

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        asked.append(request.url.host)
        if request.url.host == "blocked.example.test":
            return httpx.Response(403, text=CHALLENGE, headers={"cf-mitigated": "challenge"})
        return httpx.Response(200, text="<html><body>No openings today</body></html>")

    ctx = context(handler, "listpage")
    ctx.http._sleep = slept.append
    ctx.http._clock = lambda: sum(slept)
    ctx.http._on_wait = lambda host, sec: rate_waits.append((host, sec))
    ctx.http._on_human_check_wait = lambda host, sec: hc_waits.append((host, sec))
    list(listpages.ListPageSource().search(query(["DE"]), ctx))
    assert asked.count("blocked.example.test") == 2  # initial try + one 10-minute retry
    assert ASK_AGAIN_AFTER[0] - 60 <= sum(slept) < ASK_AGAIN_AFTER[1] - 60
    assert rate_waits == []
    assert len(hc_waits) == 1 and hc_waits[0][0] == "blocked.example.test"
    assert ctx.report.status == "partial" and "BlockedCo" in ctx.report.message


def test_single_pending_human_check_uses_singular_wording(monkeypatch):
    from jobcu.sources import listpages

    directory = (
        Employer("BlockedCo", "listpage", "https://blocked.example.test/careers", ("DE",),
                 jobs=r"/jobs/\d+"),
    )
    monkeypatch.setattr(careers, "load_directory", lambda: directory)

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(403, text=CHALLENGE, headers={"cf-mitigated": "challenge"})

    ctx = context(handler, "listpage")
    deferred = []
    ctx.defer_retry = deferred.append
    list(listpages.ListPageSource().search(query(["DE"]), ctx))
    assert len(deferred) == 1
    assert "1 company's job list asked for a human check; Jobcu will try it again" in (
        ctx.report.message
    )


def test_a_recovered_shared_server_tolerates_a_single_company_refusal_after_answering(
        monkeypatch):
    # Once a retried shared server answers again, one company's human check must not shut down
    # the remaining healthy companies on that shard (requiring REFUSALS_IN_A_ROW again), while a
    # server that refuses immediately on retry still stops after that single probe.
    names = ["A", "B", "C", "D", "E"]
    directory = tuple(employer("workday", f"https://{name.lower()}.wd3.myworkdayjobs.com/Jobs",
                               name=name) for name in names)
    monkeypatch.setattr(careers, "load_directory", lambda: directory)
    fresh = [posting("Hardware Engineer", "Posted Today", "/job/Limerick/H_1")]
    slept, asked = [], []

    def handler(request):
        site = request.url.host.split(".")[0]
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        asked.append(site)
        if sum(slept) < ASK_AGAIN_AFTER[0] - 60:
            return httpx.Response(429, text=CHALLENGE, headers={"cf-mitigated": "challenge"})
        # After the shard recovers, only company B still shows a human check.
        if site == "b":
            return httpx.Response(429, text=CHALLENGE, headers={"cf-mitigated": "challenge"})
        return workday_handler([fresh])(request)

    source = wd.WorkdaySource()
    source.parallel = 1
    ctx = context(handler, "workday")
    ctx.http._sleep = slept.append
    ctx.http._clock = lambda: sum(slept)
    jobs = list(source.search(query(["IE"]), ctx))
    assert sorted(job.company for job in jobs) == ["A", "C", "D", "E"]
    assert not ctx.http.refused_server("x.wd3.myworkdayjobs.com")
    assert "1 of 5" in ctx.report.message and "B" in ctx.report.message


def test_blocked_shared_server_skips_never_inflate_request_counts_or_fake_robots_cache(
        monkeypatch):
    # Companies skipped locally because their shared server is already blocked must not spend
    # budget, inflate ctx.report.requests, or cache allow_all robots rules without a real fetch.
    names = ["A", "B", "C", "D", "E", "F", "G"]
    directory = tuple(employer("workday", f"https://{name.lower()}.wd1.myworkdayjobs.com/Jobs",
                               name=name) for name in names)
    monkeypatch.setattr(careers, "load_directory", lambda: directory)
    network_calls = []

    def handler(request):
        network_calls.append((request.url.host, request.url.path))
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(429, text=CHALLENGE, headers={"cf-mitigated": "challenge"})

    source = wd.WorkdaySource()
    source.parallel = 1
    ctx = context(handler, "workday")
    with pytest.raises(Blocked):
        list(source.search(query(["IE"]), ctx))
    # Only real network requests count: A/B/C initial (robots + jobs = 6) + 2 probes of A (= 2).
    assert ctx.report.requests == len(network_calls) == 8
    # Skipped companies D..G were never cached in _robots without actually checking robots.txt.
    assert not any(host.startswith(("d.", "e.", "f.", "g.")) for host in source._robots)


def test_replay_mode_does_not_sleep_during_human_check_retries():
    slept = []
    answers = ["check", "ok"]

    def handler(request):
        if answers.pop(0) == "check":
            return httpx.Response(403, text=CHALLENGE, headers={"cf-mitigated": "challenge"})
        return httpx.Response(200, json={})

    class FakeReplay:
        def take(self, asked):
            return None

    http = PoliteClient(min_intervals={"jobs.example.test": 0}, sleep=slept.append,
                        clock=lambda: 100.0 + sum(slept),
                        transport=httpx.MockTransport(handler), replay=FakeReplay())
    try:
        with pytest.raises(Blocked):
            http.get("https://jobs.example.test/openings")
        slept.clear()
        assert http.ask_again("jobs.example.test")
        assert slept == []
        assert http.get("https://jobs.example.test/openings").status_code == 200
    finally:
        http.close()


def test_companies_on_one_workday_server_share_its_polite_pace():
    from jobcu.sources.http import PoliteClient, server_of

    assert server_of("acme.wd1.myworkdayjobs.com") == "wd1.myworkdayjobs.com"
    assert server_of("nxp.myworkdayjobs.com") == "myworkdayjobs.com"
    assert server_of("boards-api.greenhouse.io") == "boards-api.greenhouse.io"
    now, sleeps = [100.0], []

    def sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds

    http = PoliteClient(min_intervals={"wd1.myworkdayjobs.com": 2.0, "x.wd3.myworkdayjobs.com": 0,
                                       "wd3.myworkdayjobs.com": 0},
                        sleep=sleep, clock=lambda: now[0],
                        transport=httpx.MockTransport(lambda request: httpx.Response(200)))
    http.get("https://a.wd1.myworkdayjobs.com/x")
    http.get("https://b.wd1.myworkdayjobs.com/x")  # another company on the same server waits
    http.get("https://c.wd3.myworkdayjobs.com/x")  # another server doesn't
    assert sleeps == [2.0]


def test_robots_txt_follows_the_standard_for_each_answer():
    from jobcu.sources.base import SourceReport
    from jobcu.sources.http import PoliteClient

    answers = {"missing.example": httpx.Response(404), "refused.example": httpx.Response(403),
               "failing.example": httpx.Response(503),
               "rules.example": httpx.Response(200, text="User-agent: *\nDisallow: /private/\n")}

    def handler(request):
        return answers[request.url.host]

    http = PoliteClient(min_intervals={}, sleep=lambda s: None,
                        transport=httpx.MockTransport(handler))
    ctx = SourceContext(http, KeyStore(), SourceReport("workday", "Workday"), lambda: False,
                        lambda m: None)
    source = wd.WorkdaySource()
    assert source.allowed("https://missing.example/jobs", ctx)
    assert source.allowed("https://refused.example/jobs", ctx)  # 4xx: no rules (RFC 9309)
    assert not source.allowed("https://failing.example/jobs", ctx)  # unreachable: nothing
    assert source.allowed("https://rules.example/jobs", ctx)
    assert not source.allowed("https://rules.example/private/x", ctx)

    with pytest.raises(SourceError, match="couldn't be reached to check its robots rules"):
        source.require_allowed("https://failing.example/jobs", ctx, subject="failing.example")
    with pytest.raises(SourceError, match="asks automated tools not to read its job list"):
        source.require_allowed("https://rules.example/private/x", ctx, subject="rules.example")


def test_the_crawl_delay_a_site_s_robots_txt_asks_for_is_kept_between_its_requests():
    from jobcu.sources.http import RobotsRules

    rules = RobotsRules("User-agent: *\nCrawl-delay: 10\nDisallow: /accounts\n\n"
                        "User-agent: AhrefsBot\nDisallow: /\n")
    assert rules.crawl_delay == 10 and rules.allows("https://career.example/12-x/job.html")
    # Jobcu's own group, without a delay, replaces the one for every robot.
    assert RobotsRules("User-agent: *\nCrawl-delay: 5\n\nUser-agent: Jobcu\nAllow: /\n"
                       ).crawl_delay is None
    # A group that allows everything keeps that: the next robot's rules are its own (before,
    # an empty "Disallow:" left the group open and every robot took "Disallow: /").
    open_to_all = RobotsRules("User-agent: *\nDisallow:\n\nUser-agent: BadBot\nDisallow: /\n")
    assert open_to_all.allows("https://career.example/jobs") and open_to_all.crawl_delay is None

    now, sleeps = [100.0], []

    def sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nCrawl-delay: 10\n")
        return httpx.Response(200, text="<html></html>")

    http = PoliteClient(min_intervals={}, sleep=sleep, clock=lambda: now[0],
                        transport=httpx.MockTransport(handler))
    ctx = SourceContext(http, KeyStore(), SourceReport("workday", "Workday"), lambda: False,
                        lambda m: None)
    assert wd.WorkdaySource().allowed("https://career.example/12-x/job.html", ctx)
    http.get("https://career.example/12-x/job.html")
    http.get("https://career.example/13-y/job.html")
    http.get("https://other.example/jobs")  # another site keeps its own pace
    assert sleeps == [10.0, 10.0]


def test_a_system_whose_shared_server_refuses_jobcu_is_asked_again_later_and_no_more(
        monkeypatch):
    directory = (employer(board="first"), employer(board="second"), employer(board="third"))
    monkeypatch.setattr(careers, "load_directory", lambda: directory)
    asked = []

    def handler(request):
        asked.append(request.url.path)
        return httpx.Response(403, text=CHALLENGE)

    with pytest.raises(Blocked):
        list(greenhouse.GreenhouseSource().search(query(["IE"]), context(handler, "greenhouse")))
    # The other companies weren't asked once the server refused; asked again later in the
    # search (ask_again, at each chance), it refused again, and nothing more was sent.
    assert len(asked) == 1 + len(ASK_AGAIN_AFTER)


def test_career_systems_are_part_of_every_search():
    ids = {source.id for source in all_sources()}
    assert {"greenhouse", "lever", "ashby", "workable", "recruitee", "successfactors",
            "teamtailor", "workday"} <= ids


def test_the_shipped_directory_is_valid():
    entries = careers.load_directory()
    systems = {source.system for source in all_sources() if hasattr(source, "system")}
    for entry in entries:
        assert entry.system in systems
        assert entry.countries and set(entry.countries) <= set(careers.COUNTRIES)
        # Only the Workday reader reads an employer's own copy of an ad (workday.py).
        assert entry.ads is None or (entry.system == "workday"
                                     and entry.ads.startswith("https://"))
    boards = [(e.system, e.board.lower()) for e in entries]
    assert len(boards) == len(set(boards))


# --- Greenhouse -----------------------------------------------------------------------


def test_greenhouse_lists_jobs_and_reads_the_full_ad():
    listing = {"jobs": [{"id": 11, "title": "Electronics Engineer",
                         "location": {"name": "Dublin, Ireland (Hybrid)"},
                         "first_published": "2026-09-16T09:30:00-04:00",
                         "updated_at": "2026-09-17T10:00:00-04:00",
                         "absolute_url": "https://job-boards.greenhouse.io/fakeco/jobs/11"}]}
    details = {"id": 11, "content": "&lt;p&gt;Design &amp;amp; test boards&lt;/p&gt;",
               "offices": [{"name": "Dublin", "location": "Dublin, Ireland"}]}

    def handler(request):
        assert request.url.host == "boards-api.greenhouse.io"
        if request.url.path == "/v1/boards/fakeco/jobs":
            return httpx.Response(200, json=listing)
        assert request.url.path == "/v1/boards/fakeco/jobs/11"
        return httpx.Response(200, json=details)

    source = greenhouse.GreenhouseSource()
    ctx = context(handler)
    found = list(source.list_jobs(employer(), ctx))[0]
    assert found.posted_at == datetime(2026, 9, 16, 13, 30, tzinfo=UTC)
    assert found.work_mode == "hybrid" and found.company == "FakeCo"
    full = source.load_details(found, ctx)
    assert full.description == "Design & test boards" and full.description_is_complete


# --- Lever ----------------------------------------------------------------------------


def test_lever_reads_country_full_ad_and_eu_servers():
    item = {"id": "abc", "text": "Power Electronics Engineer", "country": "DE",
            "categories": {"location": "Munich", "commitment": "Permanent"},
            "createdAt": int(datetime(2026, 9, 17, 8, 0, tzinfo=UTC).timestamp() * 1000),
            "descriptionPlain": "Build inverters.", "workplaceType": "on-site",
            "lists": [{"text": "Requirements", "content": "<li>EE degree</li>"}],
            "additionalPlain": "Equal opportunity.", "hostedUrl": "https://jobs.eu.lever.co/x/abc"}
    hosts = []

    def handler(request):
        hosts.append((request.url.host, request.url.path, request.url.params.get("mode")))
        return httpx.Response(200, json=[item])

    found = list(lever.LeverSource().list_jobs(employer("lever", "eu/fakeco"), context(handler)))
    assert hosts == [("api.eu.lever.co", "/v0/postings/fakeco", "json")]
    job_ = found[0]
    assert job_.country == "DE" and job_.work_mode == "on_site"
    assert job_.job_types == ["full_time_permanent"] and job_.description_is_complete
    assert "Build inverters." in job_.description and "• EE degree" in job_.description
    assert job_.posted_at == datetime(2026, 9, 17, 8, 0, tzinfo=UTC)


# --- Ashby, Workable, Recruitee -------------------------------------------------------


def test_ashby_joins_places_and_countries():
    item = {"id": "a1", "title": "Hardware Engineer", "location": "Office",
            "address": {"postalAddress": {"addressCountry": "Ireland"}},
            "secondaryLocations": [{
                "location": "London",
                "address": {"postalAddress": {"addressCountry": "United Kingdom"}}}],
            "publishedAt": "2026-09-17T08:00:00.000+00:00", "employmentType": "FullTime",
            "workplaceType": "Hybrid", "jobUrl": "https://jobs.ashbyhq.com/fakeco/a1",
            "descriptionPlain": "Boards and more."}
    found = ashby.to_found_job(item, employer("ashby"))
    assert found.location_text == "Office, Ireland; London, United Kingdom"
    assert found.work_mode == "hybrid" and found.description_is_complete
    assert found.job_types == ["full_time_permanent", "fixed_term"]


def test_workable_gives_days_and_reads_the_full_ad():
    listing = {"jobs": [{"title": "Test Engineer", "shortcode": "AB12",
                         "published_on": "2026-09-16",
                         "employment_type": "Full-time", "telecommuting": False,
                         "url": "https://apply.workable.com/j/AB12",
                         "locations": [{"city": "Galway", "country": "Ireland",
                                        "countryCode": "IE"}]}]}

    def handler(request):
        if request.url.path == "/api/v1/widget/accounts/fakeco":
            return httpx.Response(200, json=listing)
        assert request.url.path == "/api/v2/accounts/fakeco/jobs/AB12"
        return httpx.Response(200, json={"description": "<p>Test boards</p>",
                                         "requirements": "<ul><li>EE</li></ul>"})

    source = workable.WorkableSource()
    ctx = context(handler)
    found = list(source.list_jobs(employer("workable"), ctx))[0]
    assert found.country == "IE" and found.date_precision == "day"
    assert found.posted_at.date() == date(2026, 9, 16)
    assert source.load_details(found, ctx).description == "Test boards\n\n• EE"


def test_recruitee_reads_places_types_and_dates():
    item = {"id": 5, "title": "Firmware Engineer", "status": "published",
            "published_at": "2026-09-15 08:11:57 UTC", "employment_type_code": "fulltime_permanent",
            "hybrid": True, "careers_url": "https://fakeco.recruitee.com/o/firmware",
            "description": "<p>Firmware</p>", "requirements": "<p>C</p>",
            "locations": [{"city": "Amsterdam", "country": "Netherlands", "country_code": "NL"}]}
    found = recruitee.to_found_job(item, employer("recruitee"))
    assert found.country == "NL" and found.work_mode == "hybrid"
    assert found.posted_at == datetime(2026, 9, 15, 8, 11, 57, tzinfo=UTC)
    assert found.description == "Firmware\n\nC" and found.job_types == ["full_time_permanent"]


# --- Teamtailor -----------------------------------------------------------------------

TEAMTAILOR_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:tt="https://teamtailor.com/locations"><channel>
  <item>
    <title>Electronics Hardware Engineer</title>
    <description>&lt;p&gt;Design &lt;b&gt;power electronics&lt;/b&gt;.&lt;/p&gt;</description>
    <pubDate>{posted}</pubDate>
    <link>https://fakeco.teamtailor.com/jobs/1-electronics-hardware-engineer</link>
    <remoteStatus>hybrid</remoteStatus>
    <guid>aaaa-1111</guid>
    <tt:locations>
      <tt:location><tt:city>Dublin</tt:city><tt:country>Ireland</tt:country></tt:location>
    </tt:locations>
  </item>
  <item>
    <title>Hardware Engineer</title>
    <description>&lt;p&gt;Boards.&lt;/p&gt;</description>
    <pubDate>{posted}</pubDate>
    <link>https://fakeco.teamtailor.com/jobs/2-hardware-engineer</link>
    <remoteStatus>none</remoteStatus>
    <guid>bbbb-2222</guid>
    <tt:locations>
      <tt:location><tt:city>London</tt:city><tt:country>United Kingdom</tt:country></tt:location>
      <tt:location><tt:city>Austin</tt:city><tt:country>United States</tt:country></tt:location>
    </tt:locations>
  </item>
</channel></rss>"""


def test_teamtailor_reads_the_feed_with_places_times_and_remote_status():
    from email.utils import format_datetime

    requested = []

    def handler(request):
        requested.append(str(request.url))
        feed = TEAMTAILOR_FEED.replace("{posted}", format_datetime(NOW - timedelta(hours=3)))
        return httpx.Response(200, content=feed.encode(),
                              headers={"content-type": "application/rss+xml"})

    source = teamtailor.TeamtailorSource()
    jobs = list(source.list_jobs(employer("teamtailor"), context(handler)))
    assert requested == ["https://fakeco.teamtailor.com/jobs.rss"]
    dublin, london = jobs
    assert dublin.location_text == "Dublin, Ireland" and dublin.country == "IE"
    assert dublin.description == "Design power electronics." and dublin.description_is_complete
    assert dublin.work_mode == "hybrid" and dublin.date_precision == "exact"
    assert abs((dublin.posted_at - (NOW - timedelta(hours=3))).total_seconds()) < 2
    assert dublin.source_job_id == "fakeco/aaaa-1111"
    assert london.country == "GB" and london.work_mode == "on_site"
    # A company with its own career-site address.
    assert teamtailor.feed_url("careers.fake.example") == "https://careers.fake.example/jobs.rss"


# --- SuccessFactors -------------------------------------------------------------------

SF_FEED = """<?xml version="1.0" encoding="UTF-8" ?>
<rss version="2.0" xmlns:g="http://base.google.com/ns/1.0"><channel><title>Jobs at FakeCo</title>
<item><title>Hardware Engineer (Walldorf, DE, 69190)</title>
  <description><![CDATA[&lt;p&gt;Design &lt;b&gt;boards&lt;/b&gt;.&lt;/p&gt;]]></description>
  <link>https://jobs.fake.example/job/Walldorf-Hardware-Engineer/111/</link><guid>111</guid>
  <g:expiration_date>2026-12-01</g:expiration_date><g:employer>FakeCo</g:employer>
  <g:location>Walldorf, DE, 69190</g:location></item>
<item><title>Hardware Engineer (Dresden, DE, 01067)</title>
  <description><![CDATA[&lt;p&gt;Old job.&lt;/p&gt;]]></description>
  <link>https://jobs.fake.example/job/Dresden-Hardware-Engineer/222/</link><guid>222</guid>
  <g:location>Dresden, DE, 01067</g:location></item>
<item><title>Hardware Engineer (Burlington, MA, US, 01803)</title>
  <description><![CDATA[&lt;p&gt;Far away.&lt;/p&gt;]]></description>
  <link>https://jobs.fake.example/job/Burlington-Hardware-Engineer/333/</link><guid>333</guid>
  <g:location>Burlington, MA, US, 01803</g:location></item>
<item><title>Account Executive (Berlin, DE, 10557)</title>
  <description><![CDATA[&lt;p&gt;Sales.&lt;/p&gt;]]></description>
  <link>https://jobs.fake.example/job/Berlin-Account-Executive/444/</link><guid>444</guid>
  <g:location>Berlin, DE, 10557</g:location></item>
</channel></rss>"""


def sf_page(day):
    stamp = day.strftime("%a %b %d 02:00:00 UTC %Y")
    return f'<html><meta itemprop="datePosted" content="{stamp}"><h1>Job</h1></html>'


def test_successfactors_reads_the_feed_and_dates_only_the_jobs_still_in_the_running(monkeypatch):
    requested = []
    pages = {"111": sf_page(NOW - timedelta(days=1)), "222": sf_page(NOW - timedelta(days=40))}

    def handler(request):
        requested.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /services/\n")
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, content=SF_FEED.encode(),
                                  headers={"content-type": "text/xml"})
        return httpx.Response(200, text=pages[request.url.path.rstrip("/").split("/")[-1]])

    fake = employer("successfactors", board="jobs.fake.example", countries=("DE",))
    monkeypatch.setattr(careers, "load_directory", lambda: (fake,))
    source = successfactors.SuccessFactorsSource()
    jobs = list(source.search(query(["DE"], hours=72), context(handler, "successfactors")))
    assert [job.source_job_id for job in jobs if not job.older_copy] == ["jobs.fake.example/111"]
    # The 40-day-old job only dates the same job elsewhere.
    assert [job.source_job_id for job in jobs if job.older_copy] == ["jobs.fake.example/222"]
    walldorf = jobs[0]
    assert walldorf.title == "Hardware Engineer" and walldorf.country == "DE"
    assert walldorf.location_text == "Walldorf, Germany"
    assert walldorf.description == "Design boards." and walldorf.date_precision == "day"
    assert walldorf.posted_at.date() == (NOW - timedelta(days=1)).date()
    # Only the matching jobs in Germany had their pages opened; the far-away and unrelated
    # ones didn't cost a request.
    assert sorted(requested) == ["/job/Dresden-Hardware-Engineer/222/",
                                 "/job/Walldorf-Hardware-Engineer/111/", "/robots.txt",
                                 "/sitemap.xml"]

    # The next search takes the dates it already knows instead of opening the pages again.
    requested.clear()
    again = list(source.search(query(["DE"], hours=72), context(handler, "successfactors")))
    assert [job.source_job_id for job in again if not job.older_copy] == ["jobs.fake.example/111"]
    assert requested.count("/job/Walldorf-Hardware-Engineer/111/") == 0


SF_ADDRESSES = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.google.com/schemas/sitemap/0.9">
<url><loc>https://jobs.fake.example/job/B%C3%BChl-Hardware-Engineer-%28mwd%29-77815/555/</loc>
  <lastmod>2026-09-19</lastmod></url>
<url><loc>https://jobs.fake.example/job/Anting-Hardware-Engineer-201805/666/</loc>
  <lastmod>2026-09-19</lastmod></url>
<url><loc>https://jobs.fake.example/job/Herzogenaurach-Controller-%28mwd%29-91074/777/</loc>
  <lastmod>2026-09-19</lastmod></url>
</urlset>"""


def sf_full_page(title, place, day, text="Design boards."):
    stamp = day.strftime("%a %b %d 02:00:00 UTC %Y")
    return (f'<html><span itemprop="jobLocation"><span itemprop="address">'
            f'<meta itemprop="streetAddress" content="{place}"></span></span>'
            f'<meta itemprop="datePosted" content="{stamp}">'
            f'<meta itemprop="hiringOrganization" content="FakeCo">'
            f'<h1><span itemprop="title">{title} </span></h1>'
            f'<span itemprop="description"><p>{text}</p></span></html>')


def test_successfactors_address_lists_open_only_pages_whose_title_matches(monkeypatch):
    requested = []
    pages = {"555": sf_full_page("Hardware Engineer (m/w/d)", "Bühl, DE, 77815",
                                 NOW - timedelta(days=1)),
             "666": sf_full_page("Hardware Engineer", "Anting, CN, 201805",
                                 NOW - timedelta(days=1))}

    def handler(request):
        requested.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, content=SF_ADDRESSES.encode(),
                                  headers={"content-type": "text/xml"})
        return httpx.Response(200, text=pages[request.url.path.rstrip("/").split("/")[-1]])

    fake = employer("successfactors", board="jobs.fake.example", countries=("DE",))
    monkeypatch.setattr(careers, "load_directory", lambda: (fake,))
    jobs = list(successfactors.SuccessFactorsSource().search(
        query(["DE"], hours=72), context(handler, "successfactors")))
    assert [job.source_job_id for job in jobs] == ["jobs.fake.example/555"]
    buehl = jobs[0]
    assert buehl.title == "Hardware Engineer (m/w/d)" and buehl.company == "FakeCo"
    assert buehl.location_text == "Bühl, Germany" and buehl.country == "DE"
    assert buehl.description == "Design boards." and buehl.description_is_complete
    assert buehl.date_precision == "day"
    assert "/job/Herzogenaurach-Controller-%28mwd%29-91074/777/" not in requested

    # The directory check sees every job, and learns the towns from the addresses alone.
    requested.clear()
    survey = successfactors.SuccessFactorsSource().survey(fake, context(handler))
    assert requested == ["/robots.txt", "/sitemap.xml"]
    assert survey.counts["DE"] == 2 and "Bühl" in survey.towns["DE"]


def test_a_job_posted_for_several_towns_takes_the_town_its_address_names(monkeypatch):
    # The page lists every town, in no set order; the address names the job's main town.
    sitemap = ('<?xml version="1.0" encoding="UTF-8"?><urlset '
               'xmlns="http://www.google.com/schemas/sitemap/0.9"><url><loc>'
               'https://jobs.fake.example/job/Hamburg-Hardware-Engineer-22419/888/'
               '</loc></url></urlset>')
    page = sf_full_page("Hardware Engineer", "Sarriguren, ES, 31621",
                        NOW - timedelta(days=1)).replace(
        '</span></span>', '</span></span><span itemprop="jobLocation"><span itemprop="address">'
        '<meta itemprop="streetAddress" content="Rostock, DE, 18057"></span></span>'
        '<span itemprop="jobLocation"><span itemprop="address"><meta itemprop="streetAddress" '
        'content="Hamburg, DE, 22419"></span></span>', 1)

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, content=sitemap.encode(),
                                  headers={"content-type": "text/xml"})
        return httpx.Response(200, text=page)

    fake = employer("successfactors", board="jobs.fake.example", countries=("DE",))
    monkeypatch.setattr(careers, "load_directory", lambda: (fake,))
    jobs = list(successfactors.SuccessFactorsSource().search(
        query(["DE"], hours=72), context(handler, "successfactors")))
    assert [(job.location_text, job.country) for job in jobs] == [("Hamburg, Germany", "DE")]


@pytest.mark.parametrize(("address", "town", "country", "title"), [
    # The mark of a double name is dropped from the address (Derry~Londonderry).
    ("https://jobs.fake.example/job/DerryLondonderry-Graduate-Process-Engineer/1/",
     "Derry", "GB", "Graduate Process Engineer"),
    ("https://jobs.fake.example/job/Bühl-Praktikum-HR-(dmw)-77815/2/",
     "Bühl", "DE", "Praktikum HR"),
    ("https://jobs.fake.example/job/Tettnang-Embedded-Developer-(mwd)-BW-88069/4/",
     "Tettnang", "DE", "Embedded Developer"),
    # A word made of capitalised pieces that are no town stays unplaced.
    ("https://jobs.fake.example/job/FooBar-Hardware-Engineer/3/", None, OTHER,
     "FooBar Hardware Engineer"),
])
def test_a_job_address_tells_its_town_also_when_a_double_name_is_joined(
        address, town, country, title):
    fake = employer("successfactors", board="jobs.fake.example", countries=("DE",))
    job = successfactors.from_page_address(address, fake)
    assert (job.location_text, job.country) == (town, country)
    assert successfactors._title_after_town(job.title) == title


def test_successfactors_page_without_a_heading_strips_town_and_state_from_fallback_title():
    fake = employer("successfactors", board="jobs.fake.example", countries=("DE",))
    url = "https://jobs.fake.example/job/Tettnang-Embedded-Developer-(mwd)-BW-88069/4/"
    listed = successfactors.from_page_address(url, fake)
    body = ('<html><body><div class="jobDisplayShell" itemscope>'
            '<span itemprop="description">Design embedded firmware for industrial sensors.</span>'
            '</div></body></html>')
    source = successfactors.SuccessFactorsSource()
    ctx = context(lambda req: httpx.Response(200, text=body))
    full = source._from_page(listed, ctx)
    assert full is not None and full.title == "Embedded Developer"


def test_successfactors_respects_robots_txt(monkeypatch):
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /\n")
        raise AssertionError("nothing else may be read")

    fake = employer("successfactors", board="jobs.fake.example", countries=("DE",))
    monkeypatch.setattr(careers, "load_directory", lambda: (fake,))
    with pytest.raises(SourceError):
        list(successfactors.SuccessFactorsSource().search(query(["DE"]), context(handler)))


@pytest.mark.parametrize(("text", "expected"), [
    ("Walldorf, DE, 69190", ("Walldorf, Germany", "DE")),
    ("Burlington, MA, US, 01803", ("Burlington, MA", "US")),
    ("London, UK, SW1A 1AA", ("London, United Kingdom", "GB")),
    ("", (None, None)),
])
def test_successfactors_places(text, expected):
    assert successfactors.place(text) == expected


def test_successfactors_page_dates():
    assert successfactors.date_posted(sf_page(datetime(2026, 9, 9, tzinfo=UTC))).day == 9
    json_ld = ('<script type="application/ld+json">{"@type": "JobPosting", "title": "X", '
               '"datePosted": "2026-09-10"}</script>')
    assert successfactors.date_posted(json_ld).day == 10
    assert successfactors.date_posted("<html></html>") is None


def test_successfactors_keeps_all_original_sections_and_ignores_other_objects():
    page = '''<main itemscope itemtype="https://schema.org/JobPosting">
      <h1 itemprop="title">Power Hardware Engineer</h1>
      <section itemprop="description"><p>Join Example Devices.</p></section>
      <section itemprop="description"><h2>Your work</h2><p>Design motor controllers.</p>
        <div itemprop="description">Test isolation barriers.</div>
        <div itemprop="hiringOrganization" itemscope itemtype="https://schema.org/Organization">
          <p itemprop="description">Nested company boilerplate.</p></div></section>
      <section itemprop="qualifications"><p>German C1 required; English helpful.</p></section>
      <meta itemprop="experienceRequirements" content="Five years required.">
      <div itemprop="hiringOrganization" itemscope itemtype="https://schema.org/Organization">
        <p itemprop="description">We employ a million people.</p></div>
      <aside itemscope itemtype="https://schema.org/JobPosting">
        <span itemprop="title">Other job</span>
        <p itemprop="description">Unrelated job requirements.</p></aside>
      </main>'''
    found = successfactors.read_page(page)
    assert 'Design motor controllers.' in found['description']
    assert found['description'].count('Test isolation barriers.') == 1
    assert 'German C1 required; English helpful.' in found['description']
    assert 'Five years required.' in found['description']
    assert 'million' not in found['description']
    assert 'Unrelated' not in found['description']
    assert 'boilerplate' not in found['description']
    assert found['title'] == 'Power Hardware Engineer'


def sf_own_layout_page(title, text):
    """A site's own job layout: the ad sits in a block that names no type and gives no date."""
    return f'''<html><body><div class="jobDisplayShell" itemscope="itemscope">
      <div class="joblayouttoken"><span itemprop="title">{title}</span></div>
      <div class="joblayouttoken"><span class="joblayouttoken-label">Site: </span>
        <span>Fictional Town</span></div>
      <div class="joblayouttoken"><span itemprop="description"><h2>Your tasks</h2>
        <ul><li>{text}</li></ul></span></div>
      </div><footer itemscope itemtype="https://schema.org/Organization">
        <p itemprop="description">We employ a million people.</p></footer></body></html>'''


@pytest.mark.parametrize('title,text', [
    ('Hardware Engineer (m/w/d)', 'Design gate driver boards.'),
    ('Community Nurse', 'A nursing registration is required.'),
    ('Primary Teacher', 'A teaching qualification is required.'),
])
def test_successfactors_reads_the_ad_from_a_job_block_that_names_no_type(title, text):
    # November 2026: five of the 49 employers read used such a layout; their jobs came in with
    # the page address as the title and no text at all.
    found = successfactors.read_page(sf_own_layout_page(title, text))
    assert found['title'] == title
    assert text in found['description'] and 'Your tasks' in found['description']
    assert found['has_description']
    assert 'million' not in found['description']
    # A block of another named type is still not the job.
    other = ('<html><div itemscope itemtype="https://schema.org/Organization">'
             f'<p itemprop="description">{text}</p></div></html>')
    assert not successfactors.read_page(other)['description']


def test_successfactors_search_takes_the_title_and_text_of_a_job_block_without_a_type(
        monkeypatch):
    pages = {"555": sf_own_layout_page("Hardware-Engineer – Drives (m/w/d)",
                                       "Design gate driver boards.")}

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, content=SF_ADDRESSES.encode(),
                                  headers={"content-type": "text/xml"})
        return httpx.Response(200, text=pages[request.url.path.rstrip("/").split("/")[-1]])

    fake = employer("successfactors", board="jobs.fake.example", countries=("DE",))
    monkeypatch.setattr(careers, "load_directory", lambda: (fake,))
    monkeypatch.setitem(pages, "666", sf_own_layout_page("Hardware Engineer", "Far away."))
    jobs = list(successfactors.SuccessFactorsSource().search(
        query(["DE"], hours=72), context(handler, "successfactors")))
    assert [job.source_job_id for job in jobs] == ["jobs.fake.example/555"]
    buehl = jobs[0]
    # The page's own title, not the words of its address ("Bühl Hardware Engineer (mwd)").
    assert buehl.title == "Hardware-Engineer – Drives (m/w/d)"
    assert "Design gate driver boards." in buehl.description and buehl.description_is_complete
    # Such a layout gives no place or date of its own: the address's town stands, undated.
    assert buehl.location_text == "Bühl" and buehl.country == "DE"
    assert buehl.posted_at is None and buehl.date_precision == "unknown"


def sf_site(pages, addresses=SF_ADDRESSES):
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, content=addresses.encode(),
                                  headers={"content-type": "text/xml"})
        page = pages.get(request.url.path.rstrip("/").split("/")[-1])
        return httpx.Response(200, text=page) if page else httpx.Response(404)
    return handler


def test_a_successfactors_job_without_a_date_is_dated_by_its_first_sight_on_the_list(
        monkeypatch):
    # November 2026: 13 of 49 sites gave no posting date, so every job of theirs, however
    # new, stayed under "Posting date unknown".
    undated = sf_own_layout_page("Hardware Engineer (m/w/d)", "Design gate driver boards.")
    fake = employer("successfactors", board="jobs.fake.example", countries=("DE",))
    monkeypatch.setattr(careers, "load_directory", lambda: (fake,))
    source = successfactors.SuccessFactorsSource()

    def search():
        return list(source.search(query(["DE"], hours=24),
                                  context(sf_site({"555": undated}), "successfactors")))

    # Yesterday's reading of the whole list didn't have the job; today's does.
    listmemory.note("successfactors", "jobs.fake.example",
                    ["jobs.fake.example/666", "jobs.fake.example/777"],
                    NOW - timedelta(hours=25))
    new = search()[0]
    assert (new.posted_at.date(), new.date_precision) == (datetime.now(UTC).date(), "day")
    assert not new.older_copy
    with db.connect() as conn:  # every listed job is remembered, not only the matching one
        assert conn.execute("SELECT count(*) FROM listed_jobs").fetchone()[0] == 3
    # A page with its own date keeps it.
    dated = sf_full_page("Hardware Engineer (m/w/d)", "Bühl, DE, 77815", NOW - timedelta(days=9))
    own = list(source.search(query(["DE"], hours=24),
                             context(sf_site({"555": dated}), "successfactors")))[0]
    assert own.posted_at.date() == (NOW - timedelta(days=9)).date() and own.older_copy


def test_a_successfactors_job_listed_since_before_the_window_is_an_older_copy(monkeypatch):
    # Without a date, such a job could not show that a job site's fresh copy is a repost.
    undated = sf_own_layout_page("Hardware Engineer (m/w/d)", "Design gate driver boards.")
    fake = employer("successfactors", board="jobs.fake.example", countries=("DE",))
    monkeypatch.setattr(careers, "load_directory", lambda: (fake,))
    listmemory.note("successfactors", "jobs.fake.example", ["jobs.fake.example/555"],
                    NOW - timedelta(days=5))
    found = successfactors.SuccessFactorsSource().search(
        query(["DE"], hours=24), context(sf_site({"555": undated}), "successfactors"))
    jobs = {job.source_job_id.rsplit("/", 1)[-1]: job for job in found}
    assert jobs["555"].older_copy
    assert jobs["555"].posted_at == (NOW - timedelta(days=5)).replace(microsecond=0)


def test_a_successfactors_job_new_since_a_reading_days_ago_goes_to_the_title_check(monkeypatch):
    # Searches four days apart: every job new on the list since the last reading was dropped,
    # as its day wasn't known (932 on one system's lists in one search). New is new: its page
    # or the window check after the full ads dates it.
    fake = employer("successfactors", board="jobs.fake.example", countries=("DE",))
    monkeypatch.setattr(careers, "load_directory", lambda: (fake,))
    listmemory.note("successfactors", "jobs.fake.example", ["jobs.fake.example/555"],
                    NOW - timedelta(days=4))
    found = successfactors.SuccessFactorsSource().search(
        query(["DE"], hours=24), context(sf_site({}), "successfactors"))
    jobs = {job.source_job_id.rsplit("/", 1)[-1]: job for job in found}
    assert jobs["777"].title == "Controller"
    assert (jobs["777"].posted_at, jobs["777"].date_precision) == (None, "unknown")
    assert "666" not in jobs  # not in a searched country


def test_a_new_successfactors_title_the_search_words_miss_goes_to_the_title_check(monkeypatch):
    # Other career sites' titles the search words miss go to the person's AI; this site's were
    # dropped unseen. Titles that missed the words gave a search's best card elsewhere.
    fake = employer("successfactors", board="jobs.fake.example", countries=("DE",))
    monkeypatch.setattr(careers, "load_directory", lambda: (fake,))
    requested = []
    site = sf_site({"555": sf_full_page("Hardware Engineer (m/w/d)", "Bühl, DE, 77815",
                                        NOW - timedelta(days=30)),
                    "777": sf_own_layout_page("Controller (m/w/d)", "Design motor controls.")})

    def handler(request):
        requested.append(request.url.path)
        return site(request)

    source = successfactors.SuccessFactorsSource()
    # Yesterday's reading didn't have the Herzogenaurach job (777) or the one in China (666).
    listmemory.note("successfactors", "jobs.fake.example", ["jobs.fake.example/555"],
                    NOW - timedelta(hours=25))
    jobs = {job.source_job_id: job for job in source.search(
        query(["DE"], hours=24), context(handler, "successfactors"))}
    assert set(jobs) == {"jobs.fake.example/555", "jobs.fake.example/777"}
    new = jobs["jobs.fake.example/777"]
    assert new.title_unmatched and new.title == "Controller" and not new.description
    assert (new.posted_at.date(), new.date_precision) == (datetime.now(UTC).date(), "day")
    assert not any(path.endswith("/777/") for path in requested)  # its page waits for the AI
    # Kept by the title check, its page is read; with no date of its own, the first sight stays.
    full = source.load_details(new, context(handler, "successfactors"))
    assert full.title == "Controller (m/w/d)" and "motor controls" in full.description
    assert full.posted_at == new.posted_at and full.date_precision == "day"


def test_successfactors_titles_already_listed_or_abroad_are_not_sent_to_the_title_check(
        monkeypatch):
    fake = employer("successfactors", board="jobs.fake.example", countries=("DE",))
    monkeypatch.setattr(careers, "load_directory", lambda: (fake,))
    source = successfactors.SuccessFactorsSource()

    def unmatched():
        return [job.source_job_id for job in source.search(
            query(["DE"], hours=24), context(sf_site({}), "successfactors"))]

    # The list's first reading dates nothing: every title would look new.
    assert unmatched() == []
    # Read again a day later with nothing new: the Herzogenaurach job is an old one.
    with db.connect() as conn:
        conn.execute("UPDATE listed_jobs SET first_seen_at = ?, absent_at = NULL",
                     ((NOW - timedelta(days=9)).isoformat(),))
        conn.execute("UPDATE list_readings SET read_at = ?",
                     ((NOW - timedelta(hours=25)).isoformat(),))
    assert unmatched() == []


def test_a_successfactors_site_is_readable_by_its_ad_and_past_a_closed_jobs_notice():
    gone = ('<html><div class="jobDisplayShell" itemscope><div class="job"><p>Sorry, this '
            'position has been filled.</p></div></div></html>')
    undated = sf_own_layout_page("Hardware Engineer", "Design gate driver boards.")
    title_only = '<html><div class="jobDisplayShell" itemscope><h1 itemprop="title">X</h1></div>'
    fake = employer("successfactors", board="jobs.fake.example", countries=("DE",))
    source = successfactors.SuccessFactorsSource()
    assert source.readable(fake, context(sf_site({"555": gone, "666": undated})))
    assert not source.readable(fake, context(sf_site({"555": gone, "666": title_only})))
    assert not source.readable(fake, context(sf_site({"555": gone, "666": gone, "777": gone})))


def test_a_successfactors_title_marked_twice_on_the_page_is_one_title():
    # November 2026: one employer's eight jobs came in as "Electronics Developer (w/m/d)
    # Electronics Developer (w/m/d)", so the copies job sites listed stayed separate cards.
    page = ('<main itemscope itemtype="https://schema.org/JobPosting">'
            '<h1 itemprop="title">Electronics Developer (w/m/d)</h1>'
            '<span itemprop="title">Electronics Developer (w/m/d) </span>'
            '<div itemprop="description">Design boards.</div></main>')
    assert successfactors.read_page(page)['title'] == 'Electronics Developer (w/m/d)'


def test_successfactors_takes_the_title_of_an_untyped_job_block_whose_ad_the_site_fills_in_later():
    page = ('<html><div class="jobDisplayShell" itemscope="itemscope"><div class="job">'
            '<h1><span itemprop="title">Power Electronics Intern </span></h1>'
            '<a href="/talentcommunity/apply/1/">Apply now</a></div></div></html>')
    found = successfactors.read_page(page)
    assert found['title'] == 'Power Electronics Intern' and not found.get('gone')
    assert not found['has_description']


@pytest.mark.parametrize('notice', [
    '<div class="jobTitle"> </div><div class="job"><p><strong>Sorry, this position has been '
    'filled.</strong></p></div>',
    '<div class="job"><p class="jobErrMsg"><strong>You can\'t view this job because it\'s not '
    'available at this time.</strong></p></div>',
])
def test_a_successfactors_page_that_only_says_the_job_is_gone_is_no_job(monkeypatch, notice):
    # November 2026: sitemaps still listed closed jobs, whose pages answer normally with a
    # notice where the ad was. Each became a job without text or date under its address.
    gone = ('<html><body><nav><a href="/">Search jobs</a></nav><div class="jobDisplayShell" '
            f'itemscope="itemscope"><div class="jobDisplay"><div class="content">{notice}'
            '</div></div></div><footer>Fictional Works</footer></body></html>')
    assert successfactors.read_page(gone) == {"gone": "yes"}
    pages = {"555": gone, "666": gone}

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, content=SF_ADDRESSES.encode(),
                                  headers={"content-type": "text/xml"})
        return httpx.Response(200, text=pages[request.url.path.rstrip("/").split("/")[-1]])

    fake = employer("successfactors", board="jobs.fake.example", countries=("DE",))
    monkeypatch.setattr(careers, "load_directory", lambda: (fake,))
    assert not list(successfactors.SuccessFactorsSource().search(
        query(["DE"], hours=72), context(handler, "successfactors")))
    # A page the site fills in later, or one with little to read, still shows a job.
    for kept in ('<div class="customPlugin"><csb-loader page="posting"></csb-loader></div>',
                 '<div class="joblayouttoken">Hardware Engineer</div>',
                 '<p>Hardware Engineer</p><a href="/talentcommunity/apply/1/">Apply now</a>'):
        page = f'<html><div class="jobDisplayShell" itemscope>{kept}</div></html>'
        assert not successfactors.read_page(page).get("gone")
    assert not successfactors.read_page(sf_full_page("Hardware Engineer", "Bühl, DE, 77815",
                                                     NOW)).get("gone")


@pytest.mark.parametrize('title,requirement', [
    ('Electronics Engineer', 'Design power converters.'),
    ('Community Nurse', 'A nursing registration is required.'),
    ('Primary Teacher', 'A teaching qualification is required.'),
])
def test_successfactors_comments_cannot_discard_an_employers_jobs(title, requirement):
    page = f'''<!-- site navigation -->
      <main itemscope itemtype="https://schema.org/JobPosting">
        <!-- ad heading --><h1 itemprop="title">{title}</h1>
        <div itemprop="description">Full role description. <!-- separator -->
          <span>{requirement}</span></div>
        <meta itemprop="addressLocality" content="Dublin">
      </main><!-- footer -->'''
    found = successfactors.read_page(page)
    assert found['title'] == title
    assert requirement in found['description']
    assert found['has_description']


def test_successfactors_reads_json_ld_only_pages_without_an_extra_request():
    page = ('<script type="application/ld+json">' + json.dumps({
        '@type': 'JobPosting', 'title': 'Community Nurse',
        'description': 'Provide patient care.', 'qualifications': 'Registration required.',
        'hiringOrganization': {'name': 'Example Clinic'},
        'jobLocation': {'address': {'addressLocality': 'Cork', 'addressCountry': 'IE'}},
    }) + '</script>')
    found = successfactors.read_page(page)
    assert found['title'] == 'Community Nurse'
    assert 'Provide patient care.' in found['description']
    assert 'Registration required.' in found['description']
    assert found['company'] == 'Example Clinic'
    assert found['place'] == 'Cork, IE'


@pytest.mark.parametrize('micro_body', ['', '<p itemprop="description">Join Example.</p>'])
def test_successfactors_partial_microdata_cannot_hide_the_structured_full_body(micro_body):
    body = '<p itemprop="qualifications">Registration preferred.</p>' + micro_body
    body += '<script type="application/ld+json">' + json.dumps({
        '@type': 'JobPosting', 'title': 'Nurse',
        'description': 'Provide patient care. Current license required.',
        'skills': 'Clinical assessment',
    }) + '</script>'
    found = successfactors.read_page(body)
    assert 'Registration preferred.' in found['description']
    assert 'Current license required.' in found['description']
    assert 'Clinical assessment' in found['description']
    if micro_body:
        assert 'Join Example.' in found['description']


@pytest.mark.parametrize('address', [
    'https://jobs.sap.com/sitemap.xml', 'https://SAP.COM./job/1',
])
def test_sap_website_terms_stop_requests_before_robots_or_budgets(address):
    ctx = context(lambda request: pytest.fail('held website must not be requested'))
    source = successfactors.SuccessFactorsSource()
    try:
        for method in (source.allowed, source.get):
            with pytest.raises(SourceError, match="terms do not permit"):
                method(address, ctx)
        assert ctx.report.requests == 0
    finally:
        ctx.http.close()


def test_sap_hold_does_not_block_other_employers_or_similar_host_names():
    for host in ('careers.devices.example', 'sap.com.example', 'devices.successfactors.com'):
        careers._check_terms('https://' + host + '/job/1')


def test_permanently_terms_denied_career_hosts_are_skipped_by_employers_list(monkeypatch):
    shipped = {(e.system, e.board) for e in careers.load_directory()}
    assert ('successfactors', 'jobs.sap.com') not in shipped
    assert ('eightfold', 'apply.hp.com/hp.com') not in shipped
    denied = careers.Employer('HeldCo', 'successfactors', 'jobs.sap.com', ('DE',))
    allowed = careers.Employer('OpenCo', 'successfactors', 'jobs.openco.example', ('DE',))
    monkeypatch.setattr(careers, 'load_directory', lambda: (denied, allowed))
    monkeypatch.setattr(careers, 'found_employers', lambda: ())
    listed = successfactors.SuccessFactorsSource().employers(['DE'])
    assert [e.name for e in listed] == ['OpenCo']


def test_a_redirect_cannot_request_a_terms_held_website_or_stop_other_employers():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        assert request.url.host != 'jobs.sap.com'
        return httpx.Response(302, headers={'Location': 'https://jobs.sap.com/job/1'}) \
            if request.url.path == '/redirect' else httpx.Response(200, text='Allowed ad')

    ctx = context(handler)
    source = successfactors.SuccessFactorsSource()
    try:
        with pytest.raises(SourceError, match='terms do not permit'):
            source.get('https://careers.example/redirect', ctx)
        assert source.get('https://other.example/job/1', ctx).text == 'Allowed ad'
        assert seen == ['https://careers.example/redirect', 'https://other.example/job/1']
    finally:
        ctx.http.close()


@pytest.mark.parametrize('has_date', [True, False])
def test_feed_page_supplies_requirements_even_when_date_is_missing(has_date):
    from jobcu import jobstore

    original = job(description='Join Example Devices.')
    original.source = 'successfactors'
    original.source_job_id = 'jobs.fake.example/99'
    original.url = 'https://jobs.fake.example/job/hardware/99/'
    original.posted_at = None
    original.description_is_complete = True
    jobstore.remember_ad(original, reader_version=1)
    body = sf_full_page('Hardware Engineer', 'Bühl, DE, 77815', NOW,
                        'Design boards. German C1 required.')
    if not has_date:
        body = body.replace('itemprop="datePosted"', 'name="unrelated"')
    requests = []

    def handler(request):
        requests.append(request.url.path)
        return httpx.Response(404) if request.url.path == '/robots.txt' \
            else httpx.Response(200, text=body)

    ctx = context(handler, 'successfactors')
    try:
        source = successfactors.SuccessFactorsSource()
        found = source._dated(original, ctx)
        assert 'German C1 required.' in found.description
        assert 'Join Example Devices.' in found.description
        assert (found.posted_at is not None) == has_date
        assert requests == ['/robots.txt', '/job/hardware/99/']
        if has_date:
            requests.clear()
            assert source._dated(original, ctx).description == found.description
            assert requests == []
    finally:
        ctx.http.close()


# --- Workday --------------------------------------------------------------------------


def test_workday_addresses_and_relative_dates():
    site = wd.parse_board("https://fakeco.wd3.myworkdayjobs.com/en-US/FakeCo_Careers")
    assert (site.host, site.tenant, site.site) == ("fakeco.wd3.myworkdayjobs.com", "fakeco",
                                                   "FakeCo_Careers")
    assert site.api == "https://fakeco.wd3.myworkdayjobs.com/wday/cxs/fakeco/FakeCo_Careers"
    today = date(2026, 9, 17)
    assert wd.posted_day("Posted Today", today) == today
    assert wd.posted_day("Posted Yesterday", today) == date(2026, 9, 16)
    assert wd.posted_day("Posted 3 Days Ago", today) == date(2026, 9, 14)
    assert wd.posted_day("Posted 30+ Days Ago", today) == date(2026, 8, 18)
    assert wd.posted_day("", today) is None


def test_workday_counts_posting_ages_from_the_day_it_answered():
    # A list answered just before midnight and read again after it (a twin search's kept
    # answer): "Posted Today" is still the day Workday said it.
    listed = [posting("Analog Design Engineer", "Posted Today", "/job/Limerick/A_1"),
              posting("Power Electronics Engineer", "Posted Yesterday", "/job/Limerick/P_1")]

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(200, json={"total": 2, "jobPostings": listed},
                              headers={"Date": "Tue, 13 Oct 2026 23:58:00 GMT"})

    source = wd.WorkdaySource()
    board = employer("workday", "https://fakeco.wd1.myworkdayjobs.com/External")
    ctx = context(handler)
    days = [date(2026, 10, 13), date(2026, 10, 12)]
    assert [job.posted_at.date() for job in source.list_jobs(board, ctx)] == days
    found = source.find_by_title(board, "Analog Design Engineer", ctx)
    assert [job.posted_at.date() for job in found] == days
    # Without a readable Date header, the computer's day.
    unreadable = httpx.Response(200, headers={"Date": "sometime"})
    assert wd.answered_on(unreadable) == wd.answered_on(httpx.Response(200)) \
        == datetime.now(UTC).date()


def workday_handler(pages, robots="User-agent: *\nAllow: /External/\n", seen=None):
    facets = [{"facetParameter": "locationMainGroup", "values": [
        {"facetParameter": "locationCountry", "values": [
            {"descriptor": "Ireland", "id": "ie-id", "count": 30},
            {"descriptor": "United States of America", "id": "us-id", "count": 70}]},
        {"facetParameter": "locations", "values": [
            {"descriptor": "Ireland, Limerick", "id": "ie-lim", "count": 25},
            {"descriptor": "Ireland, Cork", "id": "ie-cork", "count": 5},
            {"descriptor": "United States of America, Austin", "id": "us-aus", "count": 70}]}]}]

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=robots)
        if request.method == "GET":
            return httpx.Response(200, json={"jobPostingInfo": {
                "jobDescription": "<p>Design analog circuits</p>", "startDate": "2026-09-15",
                "timeType": "Full time", "remoteType": "Hybrid"}})
        body = json.loads(request.content)
        if seen is not None:
            seen.append(body)
        if not body["appliedFacets"]:
            return httpx.Response(200, json={"total": 100, "facets": facets, "jobPostings": []})
        page = body["offset"] // wd.PAGE_SIZE
        return httpx.Response(200, json={"total": 30, "jobPostings": pages[page]
                                         if page < len(pages) else []})

    return handler


def posting(title, posted, path):
    return {"title": title, "externalPath": path, "locationsText": "Ireland, Limerick",
            "postedOn": posted}


def test_a_workday_employer_known_elsewhere_is_asked_and_its_first_job_here_found(monkeypatch):
    # Known only in Germany when the directory was checked; today its list has a job in Ireland.
    known_in_germany = employer("workday", "https://fakeco.wd1.myworkdayjobs.com/External",
                                countries=("DE",))
    monkeypatch.setattr(careers, "load_directory", lambda: (known_in_germany,))
    fresh = [posting("Power Electronics Engineer", "Posted Today", "/job/Limerick/P_1")]
    source = wd.WorkdaySource()
    jobs = list(source.search(query(["IE"]), context(workday_handler([fresh]), "workday")))
    assert [(job.title, job.country) for job in jobs] == [("Power Electronics Engineer", "IE")]


def test_workday_reads_the_searched_countries_newest_first_and_stops_at_old_jobs():
    fresh = [posting("Analog Design Engineer", "Posted Today", f"/job/Limerick/A_{i}")
             for i in range(20)]
    old = [posting("Analog Design Engineer", "Posted 30+ Days Ago", f"/job/Limerick/B_{i}")
           for i in range(20)]
    seen = []
    source = wd.WorkdaySource()
    ctx = context(workday_handler([fresh, old, old], seen=seen))
    board = employer("workday", "https://fakeco.wd1.myworkdayjobs.com/External")
    start = NOW - timedelta(hours=24)
    jobs = list(source.list_jobs(board, ctx, countries=["IE", "GB"], start=start))
    assert [body["appliedFacets"] for body in seen] == [{}, {"locationCountry": ["ie-id"]},
                                                         {"locationCountry": ["ie-id"]}]
    assert len(jobs) == 40 and jobs[0].country == "IE"
    assert jobs[0].url == "https://fakeco.wd1.myworkdayjobs.com/External/job/Limerick/A_0"

    full = source.load_details(jobs[0], ctx)
    assert full.description == "Design analog circuits"
    assert full.posted_at.date() == date(2026, 9, 15)
    assert full.work_mode == "hybrid" and full.job_types == ["full_time_permanent", "fixed_term"]

    survey = wd.WorkdaySource().survey(board, context(workday_handler([])))
    assert survey.counts == {"IE": 30, "other": 70}


def test_a_workday_site_whose_places_name_no_country_still_records_its_towns():
    # NCR Atleos-like: the location filter writes "DUNDEE-GBR" with no country's name.
    facets = [{"facetParameter": "locationCountry", "values": [
        {"descriptor": "United Kingdom", "id": "gb", "count": 37},
        {"descriptor": "Germany", "id": "de", "count": 2}]},
        {"facetParameter": "locations", "values": [
            {"descriptor": "DUNDEE-GBR", "id": "dun", "count": 30},
            {"descriptor": "Warrington, United Kingdom", "id": "war", "count": 7},
            {"descriptor": "Office 2", "id": "o2", "count": 2}]}]

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, json={"total": 39, "jobPostings": [], "facets": facets})

    board = employer("workday", "https://fakeco.wd1.myworkdayjobs.com/External")
    survey = wd.WorkdaySource().survey(board, context(handler))
    assert survey.counts == {"GB": 37, "DE": 2}
    assert survey.towns == {"GB": {"Dundee", "Warrington"}}


@pytest.mark.parametrize('title', ['Hardware Engineer', 'Community Nurse', 'Primary Teacher'])
@pytest.mark.parametrize('body', ['<p>Complete fictional requirements</p>', None])
def test_workday_reuses_workplaces_in_the_same_detail_response(title, body):
    from jobcu.dedupe import JobGroup
    from jobcu.jobplace import needs_looking_up

    calls = []
    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(200, json={'jobPostingInfo': {
            'location': 'Ireland, Dublin', 'additionalLocations': ['Ireland, Cork', None, {}],
            'jobDescription': body}})

    job = FoundJob(source='workday', source_job_id='https://jobs.example/detail',
                   url='https://jobs.example/ad', title=title, country='IE')
    assert needs_looking_up(JobGroup([job]))
    full = wd.WorkdaySource().load_details(job, context(handler))
    assert full.location_text == 'Ireland, Dublin; Ireland, Cork'
    assert full.country == 'IE'
    assert not needs_looking_up(JobGroup([full]))
    assert full.description_is_complete is bool(body)
    assert calls == ['/detail']  # Existing full-ad response, no extra source/AI lookup.


@pytest.mark.parametrize('location,additional', [(None, None), ({}, []), (' ', 'Dublin')])
def test_workday_missing_workplace_metadata_cannot_erase_a_known_location(location, additional):
    def handler(request):
        return httpx.Response(200, json={'jobPostingInfo': {
            'location': location, 'additionalLocations': additional,
            'jobDescription': '<p>Complete fictional ad</p>'}})
    job = FoundJob(source='workday', source_job_id='https://jobs.example/detail',
                   url='https://jobs.example/ad', title='Nurse', country='IE',
                   location_text='Ireland, Limerick')
    full = wd.WorkdaySource().load_details(job, context(handler))
    assert full.location_text == job.location_text and full.description_is_complete


def test_workday_record_without_a_title_or_link_is_no_job():
    # Search 12: MSD's list held one, which became a blank card in the results.
    page = [posting("Analog Design Engineer", "Posted Today", "/job/Cork/A_1"),
            {"title": "", "postedOn": "Posted Today"},
            {"title": "Analog Designer", "postedOn": "Posted Today"}]
    board = employer("workday", "https://fakeco.wd1.myworkdayjobs.com/External")
    jobs = list(wd.WorkdaySource().list_jobs(board, context(workday_handler([page])),
                                             countries=["IE"], start=NOW - timedelta(hours=24)))
    assert [job.title for job in jobs] == ["Analog Design Engineer"]


def test_workday_stops_when_a_site_answers_every_page_with_the_same_jobs():
    # 2026-09-24 night: some sites return the first page for every offset, so the same titles
    # came 25 times (the page limit) and cost hundreds of requests.
    same = [posting("Digital Verification Engineer", "Posted Today", f"/job/Cork/V_{i}")
            for i in range(20)]
    seen = []
    ctx = context(workday_handler([same] * 30, seen=seen))
    board = employer("workday", "https://fakeco.wd1.myworkdayjobs.com/External")
    jobs = list(wd.WorkdaySource().list_jobs(board, ctx, countries=["IE"],
                                             start=NOW - timedelta(hours=72)))
    assert len(jobs) == 20 and len({job.source_job_id for job in jobs}) == 20
    assert len(seen) == 3  # the country filter, its first page, and one repeat


def test_a_workday_list_that_names_no_posting_day_dates_its_jobs_by_their_first_sight():
    # MBDA's German site lists no "Posted ..." at all (2026-11-26): its jobs are dated by when
    # Jobcu first saw them on the list, as on SuccessFactors sites, so only new ones count.
    from jobcu.freshness import freshness

    def undated(*numbers):
        return [{"title": f"Hardware Engineer {n}", "externalPath": f"/job/Limerick/H_{n}",
                 "locationsText": "Ireland, Limerick"} for n in numbers]

    board = employer("workday", "https://fakeco.wd3.myworkdayjobs.com/External")
    start = NOW - timedelta(hours=24)
    source = wd.WorkdaySource()
    first = list(source.list_jobs(board, context(workday_handler([undated(1, 2)])),
                                  countries=["IE"], start=start))
    assert [(job.title, job.date_precision) for job in first] == [
        ("Hardware Engineer 1", "unknown"), ("Hardware Engineer 2", "unknown")]
    # That reading was a little more than a day ago.
    earlier = (NOW - timedelta(hours=30)).isoformat(timespec="seconds")
    with db.connect() as conn:
        conn.execute("UPDATE list_readings SET read_at = ?", (earlier,))
        conn.execute("UPDATE listed_jobs SET first_seen_at = ?", (earlier,))
    later = list(source.list_jobs(board, context(workday_handler([undated(3, 1, 2)])),
                                  countries=["IE"], start=start))
    assert {job.title: freshness(job.posted_at, job.date_precision, start) for job in later} == {
        "Hardware Engineer 3": "fresh", "Hardware Engineer 1": "too_old",
        "Hardware Engineer 2": "too_old"}
    # Without a search's window (the directory check) nothing is remembered or dated.
    checked = list(source.list_jobs(board, context(workday_handler([undated(4)])),
                                    countries=["IE"]))
    assert [job.date_precision for job in checked] == ["unknown"]


def test_workday_respects_robots_txt():
    source = wd.WorkdaySource()
    ctx = context(workday_handler([], robots="User-agent: *\nDisallow: /wday/\n"))
    board = employer("workday", "https://fakeco.wd1.myworkdayjobs.com/External")
    with pytest.raises(SourceError):
        list(source.list_jobs(board, ctx, countries=["IE"]))


@pytest.mark.parametrize(("item", "number"), [
    ({"bulletFields": ["R5045614"], "externalPath": "/job/Cork/X_R5045614-2"}, "R5045614"),
    ({"bulletFields": ["R-01376627", "Fictional Division"]}, "R-01376627"),
    ({"bulletFields": ["Full time"], "externalPath": "/job/Cork/X_JR000678"}, "JR000678"),
    ({"externalPath": "/job/Cork/X_R5045614-2"}, "R5045614"),
    ({"bulletFields": ["1234"], "externalPath": "/job/Cork/Nurse"}, None),
])
def test_workday_vacancy_numbers_come_from_the_list_or_the_address(item, number):
    assert wd.vacancy_number(item) == number


def own_site_handler(listed_title, page_title=None, number_in_sitemap=True, robots_own="",
                     pages=None):
    """A wd5 site whose ads are behind a check, and the employer's own site listing the same
    vacancy (R1234567) in its job sitemap, once in English and once under /fr/."""
    pages = [] if pages is None else pages
    listed = "R1234567" if number_in_sitemap else "R7654321"
    sitemap = ("<urlset>"
               f"<url><loc>https://own.example/fr/poste/job/{listed}</loc></url>"
               f"<url><loc>https://own.example/the-job/job/{listed}</loc></url>"
               "<url><loc>https://own.example/another/job/R1234567999</loc></url>"
               "</urlset>")
    page = ('<script type="application/ld+json">' + json.dumps({
        "@type": "JobPosting", "title": page_title or listed_title, "datePosted": "2026-09-01",
        "description": "<p>The full fictional ad: duties and requirements.</p>",
        "jobLocation": {"address": {"addressLocality": "Limerick", "addressCountry": "IE"}},
    }) + "</script>")
    listing = [dict(posting(listed_title, "Posted 3 Days Ago", "/job/Limerick/The-Job_R1234567-2"),
                    bulletFields=["R1234567"])]

    def handler(request):
        host, path = request.url.host, request.url.path
        if host == "own.example":
            if path == "/robots.txt":
                return httpx.Response(200 if robots_own else 404, text=robots_own)
            if path == "/sitemap.xml":
                return httpx.Response(200, text=sitemap)
            pages.append(path)
            return httpx.Response(200, text=page)
        if request.method == "GET" and path.startswith("/wday/"):
            return httpx.Response(429, text=CHALLENGE, headers={"cf-mitigated": "challenge"})
        return workday_handler([listing])(request)

    return handler


@pytest.mark.parametrize("title", ["Hardware Engineer", "Community Nurse"])
def test_workday_reads_an_ad_behind_a_check_from_the_employers_own_page(title):
    # November 2026: the ads on Workday's wd1 and wd5 servers are behind a human check, never
    # passed. GE Vernova's own site lists every vacancy under the same number, with the full ad.
    pages = []
    ctx = context(own_site_handler(title, pages=pages), "workday")
    board = dataclasses.replace(employer("workday", "https://fakeco.wd5.myworkdayjobs.com/External"),
                                ads="https://own.example/sitemap.xml")
    source = wd.WorkdaySource()
    [listed] = source.list_jobs(board, ctx, countries=["IE"], start=NOW - timedelta(days=7))
    assert listed.source_context == {"number": "R1234567", "ads": board.ads}
    full = source.load_details(listed, ctx)
    assert full.description == "The full fictional ad: duties and requirements."
    assert full.description_is_complete
    assert pages == ["/the-job/job/R1234567"]  # the version without a language path
    assert full.location_text == "Limerick" and full.country == "IE"
    # The employer's earlier date shows the job is older than Workday's list says.
    assert full.posted_at.date() == date(2026, 9, 1)


@pytest.mark.parametrize("case", ["another title", "not listed", "robots", "no own site"])
def test_workday_keeps_an_ad_behind_a_check_unread_without_the_same_vacancy_on_its_own_site(
        case):
    ctx = context(own_site_handler("Hardware Engineer",
                                   page_title="Barista" if case == "another title" else None,
                                   number_in_sitemap=case != "not listed",
                                   robots_own="User-agent: *\nDisallow: /\n"
                                   if case == "robots" else ""), "workday")
    board = employer("workday", "https://fakeco.wd5.myworkdayjobs.com/External")
    if case != "no own site":
        board = dataclasses.replace(board, ads="https://own.example/sitemap.xml")
    source = wd.WorkdaySource()
    [listed] = source.list_jobs(board, ctx, countries=["IE"], start=NOW - timedelta(days=7))
    with pytest.raises(Blocked):
        source.load_details(listed, ctx)


def freehire_copy(company="FakeCo", title="Hardware Engineer (m/w/d)", source="workday",
                  path="/External/job/Elsewhere/Another-Address_R7", text=None):
    return {"source": source, "company": company, "title": title,
            "url": f"https://fakeco.wd5.myworkdayjobs.com{path}",
            "description": text or "<p>The whole fictional ad as FreeHire keeps it.</p>" * 20}


def freehire_handler(items, asked):
    def handler(request):
        if request.url.host == "freehire.me":
            asked.append(dict(request.url.params))
            return httpx.Response(200, json={"data": items})
        return own_site_handler("Hardware Engineer")(request)

    return handler


@pytest.mark.parametrize("copy", [
    # The same address: FreeHire names the employer and the title its own way.
    freehire_copy(company="FakeCo Holding Ltd", title="Something else",
                  path="/en-US/External/job/Limerick/The-Job_R1234567-2"),
    # Another address, the same employer and title.
    freehire_copy(),
])
def test_workday_reads_an_ad_behind_a_check_from_freehire_s_copy_of_the_same_vacancy(copy):
    # 27 Nov 2026: every ad of Workday's wd1 and wd3 servers was behind a human check (never
    # passed); FreeHire, which reads Workday itself, had 7 of 8 such jobs with their whole ad.
    asked = []
    someone_else = freehire_copy(company="Another Co", title="Hardware Engineer")
    ctx = context(freehire_handler([someone_else, copy], asked), "workday")
    board = employer("workday", "https://fakeco.wd5.myworkdayjobs.com/External")
    source = wd.WorkdaySource()
    [listed] = source.list_jobs(board, ctx, countries=["IE"], start=NOW - timedelta(days=7))
    full = source.load_details(listed, ctx)
    assert full.description.startswith("The whole fictional ad as FreeHire keeps it.")
    assert full.description_is_complete and full.source == "workday"
    assert asked == [{"q": 'title:"Hardware Engineer"', "countries": "ie", "limit": "20"}]


@pytest.mark.parametrize(("known", "used"), [
    # FreeHire's source list names Eightfold among the employers' own systems.
    (frozenset({"workday", "eightfold"}), True),
    # Its list wasn't read in this run: only the same career system counts.
    (frozenset(), False),
])
def test_workday_reads_an_ad_behind_a_check_from_the_employers_other_career_system(
        monkeypatch, known, used):
    # FreeHire kept the employer's ad from its other career site, without an address; the
    # employer and the title are the same in the job's country.
    monkeypatch.setattr(freehire, "_employer_sources", known)
    copy = freehire_copy(source="eightfold", path="")
    copy["url"] = ""
    asked = []
    ctx = context(freehire_handler([copy], asked), "workday")
    board = employer("workday", "https://fakeco.wd5.myworkdayjobs.com/External")
    source = wd.WorkdaySource()
    [listed] = source.list_jobs(board, ctx, countries=["IE"], start=NOW - timedelta(days=7))
    if not used:
        with pytest.raises(Blocked):
            source.load_details(listed, ctx)
        return
    full = source.load_details(listed, ctx)
    assert full.description.startswith("The whole fictional ad as FreeHire keeps it.")
    assert full.description_is_complete and full.source == "workday"


def test_freehire_s_source_list_tells_which_copies_are_employers_own(monkeypatch):
    from test_freehire import ad, answering, query
    from test_freehire import context as freehire_context

    monkeypatch.setattr(freehire, "_employer_sources", frozenset())
    handler = answering([ad("a")], originals=("greenhouse", "eightfold"))
    list(freehire.FreeHireSource().search(query(), freehire_context(handler)))
    assert freehire._employer_sources == frozenset({"greenhouse", "eightfold"})
    # A list that couldn't be read keeps the one read before.
    failing = answering([ad("a")], facets_status=503)
    list(freehire.FreeHireSource().search(query(), freehire_context(failing)))
    assert freehire._employer_sources == frozenset({"greenhouse", "eightfold"})


@pytest.mark.parametrize("case", ["job board's copy", "summary", "switched off", "spent"])
def test_freehire_gives_no_ad_without_the_whole_ad_from_the_same_career_system(case):
    from jobcu.settings import Settings, save_settings

    copy = freehire_copy(source="adzuna" if case == "job board's copy" else "workday",
                         text="A short summary." if case == "summary" else None)
    if case == "switched off":
        settings = Settings()
        settings.sources_disabled = ["freehire"]
        save_settings(settings)
    asked = []
    ctx = context(freehire_handler([copy], asked), "workday")
    board = employer("workday", "https://fakeco.wd5.myworkdayjobs.com/External")
    source = wd.WorkdaySource()
    if case == "spent":
        source._freehire = {"asked": freehire.SAME_AD_REQUESTS, "on": True}
    [listed] = source.list_jobs(board, ctx, countries=["IE"], start=NOW - timedelta(days=7))
    with pytest.raises(Blocked):
        source.load_details(listed, ctx)
    assert len(asked) == (0 if case in {"switched off", "spent"} else 1)


def test_workday_finds_the_country_filter_whatever_it_is_called():
    # Some sites have a plain country filter, some a "Locations" list of countries, and some
    # only sites like "Ireland, Limerick". Places that name no country are ignored.
    facets = [{"facetParameter": "locationMainGroup", "values": [
        {"facetParameter": "locationHierarchy2", "values": [
            {"descriptor": "Office", "id": "office", "count": 10},
            {"descriptor": "Remote", "id": "remote", "count": 5}]},
        {"facetParameter": "locationHierarchy1", "values": [
            {"descriptor": "Ireland", "id": "ie", "count": 8},
            {"descriptor": "United States of America", "id": "us", "count": 40}]},
        {"facetParameter": "locations", "values": [
            {"descriptor": "Ireland, Limerick", "id": "ie-lim", "count": 5},
            {"descriptor": "Ireland, Cork", "id": "ie-cork", "count": 3},
            {"descriptor": "United States of America, Austin", "id": "us-aus", "count": 40}]}]}]
    parameter, values = wd._country_facet(facets)
    assert parameter == "locationHierarchy1"
    assert wd.country_facets({"facets": facets}) == {"ie": {"IE"}, "us": set()}
    assert len(values) == 2

    only_sites = [{"facetParameter": "locations", "values": [
        {"descriptor": "Germany, Munich", "id": "de-muc", "count": 2},
        {"descriptor": "Germany, Berlin", "id": "de-ber", "count": 1}]}]
    assert wd._country_facet(only_sites)[0] == "locations"
    assert wd.country_facets({"facets": only_sites}) == {"de-muc": {"DE"}, "de-ber": {"DE"}}
    assert wd._country_facet([{"facetParameter": "timeType", "values": [
        {"descriptor": "Full time", "id": "ft", "count": 3}]}]) == ("", [])


def test_the_directory_knows_where_a_company_hires_and_far_away_ones_are_skipped(monkeypatch):
    """Asking hundreds of big employers costs requests, so companies with no site anywhere near
    the place someone asked for are left out (unless the directory doesn't know their towns)."""
    munich = Place(name="Munich", local_name="München", country="DE", kind="city", radius_km=50)
    near = Employer("Near", "greenhouse", "near", ("DE",), towns={"DE": ("Garching",)})
    far = Employer("Far", "greenhouse", "far", ("DE",), towns={"DE": ("Hamburg", "Berlin")})
    unknown = Employer("Unknown", "greenhouse", "unknown", ("DE",))
    monkeypatch.setattr(careers, "load_directory", lambda: (near, far, unknown))
    source = greenhouse.GreenhouseSource()
    assert [e.name for e in source.employers(["DE"], [munich])] == ["Near", "Unknown"]
    # Without a named place every company is asked, and so is a company in another searched
    # country.
    assert len(source.employers(["DE"], [])) == 3
    dublin = Place(name="Dublin", local_name="Dublin", country="IE", kind="city", radius_km=None)
    assert [e.name for e in source.employers(["DE", "IE"], [munich, dublin])] == ["Near", "Unknown"]


def test_the_shipped_directory_towns_are_real_places():
    from jobcu import places

    for entry in careers.load_directory():
        for country, towns in entry.towns.items():
            assert country in entry.countries
            for town in towns:
                assert places.find(town, country) is not None, f"{entry.name}: {town}"


def test_systems_surveyed_from_a_sample_record_no_towns_so_no_search_skips_them():
    # A sitemap's newest twenty pages named 6 of Rheinmetall's German towns: recorded, they
    # made a search near its other sites skip it (hires_near).
    assert all(not entry.towns for entry in careers.load_directory()
               if entry.system in ("sitemap", "avature"))
    group = Employer("Group", "sitemap", "https://group.test/sitemap.xml", ("DE",))
    munich = Place(name="Munich", local_name="München", country="DE", kind="city", radius_km=None)
    assert careers.hires_near(group, ["DE"], [munich])


def test_a_recruitee_career_site_on_the_employers_own_address_is_read_there():
    from jobcu.sources.careerlinks import own_address_board

    page = ('<link rel="shortcut icon" href="https://careers.recruiteecdn.com/image/upload/'
            'production/images/x.png">')
    assert own_address_board("https://careers.fakeco.example/", page) == (
        "recruitee", "careers.fakeco.example")
    asked = []
    offer = {"id": 7, "title": "Hardware Engineer", "status": "published",
             "published_at": "2026-09-15 08:11:57 UTC", "careers_url":
             "https://careers.fakeco.example/o/hardware-engineer", "description": "<p>Boards</p>",
             "locations": [{"city": "Gilching", "country": "Germany", "country_code": "DE"}]}

    def answer(request):
        asked.append(str(request.url))
        return httpx.Response(200, json={"offers": [offer]})

    jobs = list(recruitee.RecruiteeSource().list_jobs(
        employer("recruitee", "careers.fakeco.example", ("DE",)), context(answer)))
    assert asked == ["https://careers.fakeco.example/api/offers/"]
    assert jobs[0].country == "DE" and jobs[0].source_job_id == "careers.fakeco.example/7"
    list(recruitee.RecruiteeSource().list_jobs(employer("recruitee", "fakeco"), context(answer)))
    assert asked[-1] == "https://fakeco.recruitee.com/api/offers/"


def test_workday_caches_country_facets_skips_unfiltered_page_and_self_heals():
    fresh = [posting("Analog Design Engineer", "Posted Today", "/job/Limerick/A_1")]
    board = employer("workday", "https://fakeco.wd1.myworkdayjobs.com/External")
    source = wd.WorkdaySource()
    start = NOW - timedelta(hours=24)

    # First search: cache miss -> reads unfiltered page 0, caches facets, then filtered page 0.
    seen = []
    ctx = context(workday_handler([fresh], seen=seen))
    ctx.started_at = NOW
    jobs = list(source.list_jobs(board, ctx, countries=["IE"], start=start))
    assert len(jobs) == 1
    assert [b["appliedFacets"] for b in seen] == [{}, {"locationCountry": ["ie-id"]}]

    # Second search for the same country: cache hit -> skips unfiltered page 0 (50% fewer POSTs).
    seen.clear()
    ctx2 = context(workday_handler([fresh], seen=seen))
    ctx2.started_at = NOW + timedelta(hours=12)
    jobs2 = list(source.list_jobs(board, ctx2, countries=["IE"], start=start))
    assert len(jobs2) == 1
    assert [b["appliedFacets"] for b in seen] == [{"locationCountry": ["ie-id"]}]

    # Search including a country absent from the cache fetches unfiltered page 0 so newly opened
    # countries are discovered immediately.
    seen.clear()
    ctx3 = context(workday_handler([fresh], seen=seen))
    ctx3.started_at = NOW + timedelta(days=1)
    jobs3 = list(source.list_jobs(board, ctx3, countries=["IE", "DE"], start=start))
    assert len(jobs3) == 1 and seen[0]["appliedFacets"] == {}

    # Expired cache (> 14 days old) refreshes via unfiltered page 0.
    seen.clear()
    ctx4 = context(workday_handler([fresh], seen=seen))
    ctx4.started_at = NOW + wd.FACET_CACHE_TTL + timedelta(days=1)
    list(source.list_jobs(board, ctx4, countries=["IE"], start=start))
    assert seen[0]["appliedFacets"] == {}

    # Self-healing on rotated facet ID (cached ID returns 0 postings): falls back to unfiltered
    # page 0, updates cache to the new ID, and still finds the job.
    rotated_seen = []
    rotated_facets = [{"facetParameter": "locationCountry", "values": [
        {"descriptor": "Ireland", "id": "ie-v2", "count": 1}]}]

    def rotated_handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        body = json.loads(request.content)
        rotated_seen.append(body["appliedFacets"])
        if not body["appliedFacets"]:
            return httpx.Response(200, json={
                "total": 1, "facets": rotated_facets, "jobPostings": [],
            })
        if body["appliedFacets"] == {"locationCountry": ["ie-v2"]}:
            return httpx.Response(200, json={"total": 1, "jobPostings": fresh})
        return httpx.Response(200, json={"total": 0, "jobPostings": []})

    ctx5 = context(rotated_handler)
    ctx5.started_at = NOW + wd.FACET_CACHE_TTL + timedelta(days=2)
    healed = list(source.list_jobs(board, ctx5, countries=["IE"], start=start))
    assert len(healed) == 1
    assert rotated_seen == [{"locationCountry": ["ie-id"]}, {}, {"locationCountry": ["ie-v2"]}]

    # Self-healing on changed facet parameter (cached parameter returns HTTP 400).
    renamed_seen = []
    renamed_facets = [{"facetParameter": "locationHierarchy1", "values": [
        {"descriptor": "Ireland", "id": "ie-h1", "count": 1}]}]

    def renamed_handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        body = json.loads(request.content)
        renamed_seen.append(body["appliedFacets"])
        if not body["appliedFacets"]:
            return httpx.Response(200, json={
                "total": 1, "facets": renamed_facets, "jobPostings": [],
            })
        if "locationHierarchy1" in body["appliedFacets"]:
            return httpx.Response(200, json={"total": 1, "jobPostings": fresh})
        return httpx.Response(400, json={"error": "unknown facet"})

    ctx6 = context(renamed_handler)
    ctx6.started_at = NOW + wd.FACET_CACHE_TTL + timedelta(days=3)
    healed2 = list(source.list_jobs(board, ctx6, countries=["IE"], start=start))
    assert len(healed2) == 1
    assert renamed_seen == [{"locationCountry": ["ie-v2"]}, {}, {"locationHierarchy1": ["ie-h1"]}]


def test_workday_interleaves_employers_round_robin_across_shards():
    employers = [
        employer("workday", "https://a.wd3.myworkdayjobs.com/Jobs", name="A"),
        employer("workday", "https://b.wd3.myworkdayjobs.com/Jobs", name="B"),
        employer("workday", "https://c.wd3.myworkdayjobs.com/Jobs", name="C"),
        employer("workday", "https://d.wd1.myworkdayjobs.com/Jobs", name="D"),
        employer("workday", "https://e.wd1.myworkdayjobs.com/Jobs", name="E"),
        employer("workday", "https://f.wd5.myworkdayjobs.com/Jobs", name="F"),
    ]
    ordered = wd.WorkdaySource()._order_employers(employers)
    assert [e.name for e in ordered] == ["A", "D", "F", "B", "E", "C"]


def test_workday_load_details_skips_doomed_request_on_already_blocked_host():
    asked = []
    sitemap_handler = own_site_handler("Hardware Engineer")

    def handler(request):
        asked.append((request.url.host, request.url.path))
        return sitemap_handler(request)

    ctx = context(handler, "workday")
    board = dataclasses.replace(
        employer("workday", "https://fakeco.wd5.myworkdayjobs.com/External"),
        ads="https://own.example/sitemap.xml",
    )
    source = wd.WorkdaySource()
    [listed] = source.list_jobs(board, ctx, countries=["IE"], start=NOW - timedelta(days=7))
    # Simulate an earlier detail refusal that already marked the host blocked.
    ctx.http._refused("fakeco.wd5.myworkdayjobs.com")
    asked.clear()
    before_requests = ctx.report.requests
    full = source.load_details(listed, ctx)
    assert full.description_is_complete and "full fictional ad" in full.description
    # Zero requests sent to the already-blocked Workday host; only the employer sitemap was read.
    assert not any(host.endswith("myworkdayjobs.com") for host, _ in asked)
    assert ctx.report.requests == before_requests + len(asked)


def test_workday_falls_back_cleanly_when_facet_cache_table_is_missing(monkeypatch):
    from jobcu import db as jobcu_db

    with jobcu_db.connect(write=True) as conn:
        conn.execute("DROP TABLE workday_facets")
    monkeypatch.setattr(wd, "_facet_cache_warned", False)

    fresh = [posting("Analog Design Engineer", "Posted Today", "/job/Limerick/A_1")]
    board = employer("workday", "https://fakeco.wd1.myworkdayjobs.com/External")
    seen = []
    ctx = context(workday_handler([fresh], seen=seen))
    ctx.started_at = NOW
    jobs = list(wd.WorkdaySource().list_jobs(board, ctx, countries=["IE"],
                                             start=NOW - timedelta(hours=24)))
    assert len(jobs) == 1
    assert [b["appliedFacets"] for b in seen] == [{}, {"locationCountry": ["ie-id"]}]


@pytest.mark.parametrize("failure", [
    SourceError("Second page unavailable."),
    careers.EmployerNotFound("Later page missing."),
    careers.BudgetExhausted("Search allowance spent."),
])
def test_an_employers_later_failure_preserves_earlier_jobs_and_the_board(monkeypatch, failure):
    source = greenhouse.GreenhouseSource()
    monkeypatch.setattr(careers, "load_directory", lambda: (employer(),))
    gone = []
    monkeypatch.setattr(careers, "_note_gone", lambda *args: gone.append(args))

    def pages(*args, **kwargs):
        yield job("Clinic Manager")
        yield job("Receptionist", location="Paris, France", country="FR")
        raise failure

    monkeypatch.setattr(source, "list_jobs", pages)
    ctx = context(lambda _: pytest.fail("No network needed"), source.id)
    try:
        kept = list(source.search(query(terms=[term("Clinic Manager")]), ctx))
    finally:
        ctx.http.close()
    assert [j.title for j in kept] == ["Clinic Manager"]
    assert ctx.report.status == "partial"
    assert not gone


@pytest.mark.parametrize("background", [True, False])
def test_a_recovered_list_adds_only_jobs_not_already_returned(monkeypatch, background):
    source = greenhouse.GreenhouseSource()
    monkeypatch.setattr(careers, "load_directory", lambda: (employer(),))
    attempts = []

    def pages(*args, **kwargs):
        attempts.append(1)
        yield job("Clinic Manager")
        if len(attempts) == 1:
            raise Blocked("clinic.example")
        yield dataclasses.replace(job("Clinic Manager"), source_job_id="fakeco/2",
                                  url="https://example.test/2")

    monkeypatch.setattr(source, "list_jobs", pages)
    ctx = context(lambda _: pytest.fail("No network needed"), source.id)
    deferred = []
    if background:
        ctx.defer_retry = deferred.append
    try:
        kept = list(source.search(query(terms=[term("Clinic Manager")]), ctx))
        if background:
            assert [j.source_job_id for j in kept] == ["fakeco/1"]
            assert ctx.report.status == "partial"
            kept += deferred[0]()
    finally:
        ctx.http.close()
    assert [j.source_job_id for j in kept] == ["fakeco/1", "fakeco/2"]
    assert ctx.report.status == "ok" and len(attempts) == 2


def test_a_human_check_cannot_mask_another_companys_connection_failure(monkeypatch):
    boards = (employer(name="Orchard", board="orchard"), employer(name="Cove", board="cove"))
    monkeypatch.setattr(careers, "load_directory", lambda: boards)
    source = greenhouse.GreenhouseSource()

    def pages(company, ctx, **kwargs):
        if company.board == "orchard":
            raise Blocked("orchard.example")
        source.require_allowed("https://cove.example/jobs", ctx)
        return []

    def never_connects(request):
        assert request.url.path == "/robots.txt"
        raise httpx.ConnectTimeout("Timeout", request=request)

    monkeypatch.setattr(source, "list_jobs", pages)
    ctx = context(never_connects, source.id)
    deferred = []
    ctx.defer_retry = deferred.append
    try:
        assert not list(source.search(query(), ctx))
        assert ctx.report.requests == 1
        assert ctx.report.status == "partial"
        assert "2 of 2" in ctx.report.message and "Cove" in ctx.report.message
        assert "1 of them asked for a human check" in ctx.report.message
        assert deferred[0]() == []
        assert ctx.report.status == "failed"
        assert "2 of 2" in ctx.report.message and "Cove" in ctx.report.message
        assert "1 of them asked for a human check" in ctx.report.message
    finally:
        ctx.http.close()
