"""Eightfold career sites and the robots.txt reader, with made-up sites and answers."""

import json
from datetime import UTC, datetime, timedelta

import httpx

from jobcu.keystore import KeyStore
from jobcu.keywords import SearchTerm
from jobcu.placenames import OTHER
from jobcu.sources import all_sources, eightfold
from jobcu.sources.base import SourceContext, SourceReport
from jobcu.sources.careers import Employer
from jobcu.sources.http import PoliteClient, RobotsRules

NOW = datetime.now(UTC)
EMPLOYER = Employer("Example Semiconductors", "eightfold", "jobs.example.com/example.com",
                    ("DE",))
ROBOTS = """User-agent: *
Disallow: /
Allow: /$
Allow: /careers
Allow: /api/apply
"""


def term(text):
    return SearchTerm(text=text, language="en", kind="job_title")


def entry(job_id, slug, hours_ago=2):
    changed = (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return (f"<url><loc>https://jobs.example.com/careers/job/{job_id}-{slug}?domain=example.com"
            f"</loc><priority>1.0</priority><lastmod>{changed}</lastmod></url>")


def sitemap(*entries):
    return ('<?xml version="1.0" encoding="UTF-8"?><urlset '
            f'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{"".join(entries)}</urlset>')


def page(title, town):
    data = {"@type": "JobPosting", "title": title, "datePosted": NOW.isoformat(),
            "validThrough": "2027-03-22T10:39:53Z", "employmentType": "FULL_TIME",
            "description": "<p>Design power stages for SiC inverters.</p>",
            "hiringOrganization": {"name": "Example"},
            "jobLocation": {"address": {"addressLocality": town}}}
    return f'<html><script type="application/ld+json">{json.dumps(data)}</script></html>'


def context(handler):
    http = PoliteClient(min_intervals={}, sleep=lambda s: None,
                        transport=httpx.MockTransport(handler))
    return SourceContext(http, KeyStore(), SourceReport("eightfold", "Eightfold"),
                         lambda: False, lambda message: None)


def test_robots_rules_follow_the_standard_not_the_first_match():
    rules = RobotsRules(ROBOTS)
    assert rules.allows("https://jobs.example.com/careers/sitemap.xml?domain=example.com")
    assert rules.allows("https://jobs.example.com/")
    assert not rules.allows("https://jobs.example.com/admin")
    # The longest rule wins; an Allow wins a tie; "$" anchors; "*" matches anything.
    tie = RobotsRules("User-agent: *\nDisallow: /jobs\nAllow: /jobs")
    assert tie.allows("https://x.example/jobs/1")
    wild = RobotsRules("User-agent: *\nDisallow: /*?*feat=\nDisallow: /*.pdf$")
    assert not wild.allows("https://x.example/list?feat=1")
    assert not wild.allows("https://x.example/a.pdf") and wild.allows("https://x.example/a.pdf?x")
    # A group for Jobcu by name replaces the one for every robot.
    named = RobotsRules("User-agent: *\nDisallow: /\n\nUser-agent: Jobcu\nAllow: /")
    assert named.allows("https://x.example/anything")
    assert RobotsRules("User-agent: *\nDisallow:").allows("https://x.example/a")


def test_opens_only_recent_jobs_whose_address_matches_and_lists_the_others_by_address():
    opened = []

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS)
        if request.url.path == "/careers/sitemap.xml":
            assert request.url.params["domain"] == "example.com"
            return httpx.Response(200, text=sitemap(
                entry(1, "power-electronics-engineer-munich"),
                entry(2, "senior-accountant-munich"),  # not what was searched
                entry(3, "power-electronics-engineer-dresden", hours_ago=24 * 9)))  # old
        opened.append(request.url.path)
        return httpx.Response(200, text=page("Power Electronics Engineer (f/m/div)", "Munich"))

    jobs = list(eightfold.EightfoldSource().list_jobs(
        EMPLOYER, context(handler), countries=["DE"], start=NOW - timedelta(hours=24),
        terms=[term("Power Electronics Engineer")]))
    assert opened == ["/careers/job/1-power-electronics-engineer-munich"]
    job, listed = jobs  # the old Dresden job is left out
    # A title the words miss goes to the person's AI by its address's words, page unopened.
    assert (listed.title, listed.location_text) == ("senior accountant munich",) * 2
    assert listed.source_job_id == "jobs.example.com/2" and not listed.description_is_complete
    assert job.title == "Power Electronics Engineer (f/m/div)" and job.location_text == "Munich"
    assert job.source_job_id == "jobs.example.com/1" and job.company == "Example Semiconductors"
    assert job.date_precision == "exact" and job.description_is_complete
    assert job.closes_at == datetime(2027, 3, 22, 10, 39, 53, tzinfo=UTC)


def test_a_job_the_ai_keeps_by_its_address_is_read_from_its_page():
    from jobcu.sources.base import JobQuery
    from jobcu.sources.careers import keep_job

    opened = []

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS)
        if request.url.path == "/careers/sitemap.xml":
            return httpx.Response(200, text=sitemap(
                entry(7, "staff-engineer-product-application-m%C3%BCnchen"),
                entry(8, "staff-engineer-test-engineering-singapore")))
        opened.append(request.url.path)
        return httpx.Response(200, text=page("Staff Engineer Product Application", "München"))

    ctx = context(handler)
    source = eightfold.EightfoldSource()
    start = NOW - timedelta(hours=24)
    query = JobQuery(["DE"], [], [term("Power Electronics Engineer")], 24, NOW)
    kept = [found for listed in source.list_jobs(EMPLOYER, ctx, countries=["DE"], start=start,
                                                 terms=query.terms)
            if (found := keep_job(listed, EMPLOYER, query, start)) is not None]
    # The Singapore job is abroad; the Munich one waits for the person's AI, unopened.
    assert [job.title for job in kept] == ["staff engineer product application münchen"]
    assert kept[0].title_unmatched and kept[0].country == "DE" and opened == []
    full = source.load_details(kept[0], ctx)
    assert opened == ["/careers/job/7-staff-engineer-product-application-münchen"]
    assert full.title == "Staff Engineer Product Application" and full.location_text == "München"
    assert full.source_job_id == kept[0].source_job_id and full.description_is_complete
    assert full.date_precision == "exact"
    # An ad read already is not asked for again.
    assert source.load_details(full, ctx) is full and len(opened) == 1


def test_the_page_s_country_decides_for_a_town_of_the_same_name_abroad():
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS)
        data = {"@type": "JobPosting", "title": "Plasma Etch Engineer",
                "datePosted": NOW.isoformat(), "description": "<p>Etch.</p>",
                "jobLocation": {"address": {"addressLocality": "Gloucester",
                                            "addressRegion": "MA", "addressCountry": "US"}}}
        return httpx.Response(
            200, text=f'<script type="application/ld+json">{json.dumps(data)}</script>')

    listed = eightfold.FoundJob(
        source="eightfold", source_job_id="jobs.example.com/9", title="plasma etch engineer "
        "gloucester ma", company="Example Semiconductors", location_text="plasma etch engineer "
        "gloucester ma", country="GB",
        url="https://jobs.example.com/careers/job/9-plasma-etch-engineer-gloucester-ma")
    full = eightfold.EightfoldSource().load_details(listed, context(handler))
    assert full.title == "Plasma Etch Engineer" and full.country == OTHER


def test_the_directory_check_reads_places_from_the_addresses_alone():
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS)
        if request.url.path == "/careers/sitemap.xml":
            return httpx.Response(200, text=sitemap(entry(1, "test-engineer-dresden")))
        raise AssertionError("no job page is opened for the directory check")

    survey = eightfold.EightfoldSource().survey(EMPLOYER, context(handler))
    assert survey.counts["DE"] == 1


def test_a_site_whose_robots_txt_forbids_it_is_skipped():
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /")
        raise AssertionError("nothing else may be asked")

    try:
        list(eightfold.EightfoldSource().list_jobs(EMPLOYER, context(handler), start=NOW,
                                                   terms=[term("Engineer")]))
    except eightfold.SourceError as exc:
        assert "asks automated tools not to read" in str(exc)
    else:
        raise AssertionError("a closed site must raise SourceError")


def test_it_is_a_career_system_with_employers_in_the_directory():
    assert any(isinstance(source, eightfold.EightfoldSource) for source in all_sources())
    assert len(eightfold.EightfoldSource().employers(["DE", "GB", "IE"])) >= 4


def test_stale_eightfold_sitemaps_are_noted_on_the_report_and_search_notes(monkeypatch):
    from jobcu.sources import careers
    from jobcu.sources.base import JobQuery

    stale_employer = Employer("Example Stale Co", "eightfold", "stale.example.test/stale.test",
                              ("DE",))
    weekend_employer = Employer("Example Weekend Co", "eightfold",
                                "weekend.example.test/weekend.test", ("DE",))
    fresh_employer = Employer("Example Fresh Co", "eightfold", "fresh.example.test/fresh.test",
                              ("DE",))
    monkeypatch.setattr(careers, "load_directory",
                        lambda: (stale_employer, weekend_employer, fresh_employer))
    monkeypatch.setattr(careers, "found_employers", lambda: ())

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS)
        if request.url.host == "stale.example.test":
            return httpx.Response(200, text=sitemap(
                entry(1, "hardware-engineer-munich", hours_ago=24 * 8),
                entry(2, "firmware-engineer-dresden", hours_ago=24 * 7),
            ))
        if request.url.host == "weekend.example.test":
            # A Friday update checked on Monday/Tuesday is within the weekend margin, not stale.
            return httpx.Response(200, text=sitemap(
                entry(4, "hardware-engineer-munich", hours_ago=24 * 3),
            ))
        return httpx.Response(200, text=sitemap(
            entry(3, "hardware-engineer-munich", hours_ago=4),
        ))

    notes = []
    http = PoliteClient(min_intervals={}, sleep=lambda s: None,
                        transport=httpx.MockTransport(handler))
    ctx = SourceContext(http, KeyStore(),
                        SourceReport("eightfold", "Company career sites (Eightfold)"),
                        lambda: False, notes.append)
    query = JobQuery(["DE"], [], [term("Software Architect")], 24, NOW)
    source = eightfold.EightfoldSource()
    source.parallel = 1
    list(source.search(query, ctx))
    assert "Example Stale Co" in ctx.report.message
    assert "Example Weekend Co" not in ctx.report.message
    assert "Example Fresh Co" not in ctx.report.message
    assert "1 company's job list had no updates" in ctx.report.message
    assert any("Example Stale Co" in note for note in notes)
    # A directory survey (no window) never flags staleness.
    survey_notes = []
    survey_ctx = SourceContext(http, KeyStore(), SourceReport("eightfold", "Eightfold"),
                               lambda: False, survey_notes.append)
    source.survey(stale_employer, survey_ctx)
    assert not survey_ctx.report.message and not survey_notes
