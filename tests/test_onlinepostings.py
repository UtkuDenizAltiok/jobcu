"""Polite direct employer/ATS posting verification (onlinepostings.py)."""

import json
from datetime import UTC, datetime, timedelta

import httpx

from jobcu import onlinepostings
from jobcu.dedupe import JobGroup
from jobcu.sources.base import FoundJob
from jobcu.sources.http import PoliteClient

NOW = datetime(2026, 12, 30, 18, 0, tzinfo=UTC)


def make_group(url="https://board.example/job/1", *, link_from_web=None, source="jsearch",
               kind="aggregator", title="Clinical Nurse", company="Northwind Health"):
    copy = FoundJob(
        source=source, source_job_id="id-1", url=url, title=title, company=company,
        location_text="Bristol", country="GB", posted_at=NOW - timedelta(hours=12),
        date_precision="exact", description="Short summary.", description_is_complete=False,
    )
    return JobGroup([copy], source_kinds={source: kind}, link_from_web=link_from_web)


def make_client(routes: dict[str, tuple[int, str]]):
    def handler(request: httpx.Request) -> httpx.Response:
        target = str(request.url)
        if target in routes:
            status, body = routes[target]
            return httpx.Response(status, text=body, request=request)
        if target.endswith("/robots.txt"):
            return httpx.Response(200, text="User-agent: *\nAllow: /\n", request=request)
        return httpx.Response(404, text="Not found", request=request)

    return PoliteClient(
        transport=httpx.MockTransport(handler),
        min_intervals={},
        sleep=lambda _: None,
    )


def test_only_direct_employer_and_ats_pages_are_eligible_for_direct_reading():
    assert onlinepostings.can_read_directly("https://acme.wd5.myworkdayjobs.com/Ext/job/X/Role_1")
    assert onlinepostings.can_read_directly("https://careers.northwind.example/jobs/42")
    assert onlinepostings.can_read_directly("https://northwind.softgarden.io/job/99/nurse")
    assert onlinepostings.can_read_directly("https://app.screenloop.com/careers/northwind/job_posts/7")
    # Middleman job boards, aggregators, PPC links and NEVER_READ sites are never fetched.
    for forbidden in (
        "https://www.adzuna.co.uk/jobs/details/123456",
        "https://www.learn4good.com/jobs/london/uk/engineering/123/e/",
        "https://www.welcometothejungle.com/en/companies/acme/jobs/nurse_london",
        "https://de.talent.com/view?id=999",
        "https://de.jooble.org/jdp/12345",
        "https://www.linkedin.com/jobs/view/12345",
        "https://uk.indeed.com/viewjob?jk=abc",
        "https://www.cv-library.co.uk/job/12345",
        "https://freehire.me/api/v1/go/abc",
        "https://jobs.sap.com/job/Berlin/123",
    ):
        assert not onlinepostings.can_read_directly(forbidden), forbidden


def test_workday_direct_url_reads_cxs_start_date_title_and_description():
    url = "https://northwind.wd5.myworkdayjobs.com/Ext/job/Berlin/Ward-Nurse_1001"
    cxs = "https://northwind.wd5.myworkdayjobs.com/wday/cxs/northwind/Ext/job/Berlin/Ward-Nurse_1001"
    payload = json.dumps({
        "jobPostingInfo": {
            "title": "Ward Nurse (m/w/d)",
            "startDate": "2026-12-08",
            "postedOn": "Posted 22 Days Ago",
            "location": "Berlin, Germany",
            "jobDescription": "<p>Full nursing duties on ward 4.</p>",
            "timeType": "Full time",
            "remoteType": "Hybrid",
        }
    })
    group = make_group(
        url="https://de.talent.com/view?id=1",
        link_from_web=url,
        title="Ward Nurse (m/w/d) - For Local Resident Only",
    )
    seen_dates: dict[int, datetime] = {}
    client = make_client({cxs: (200, payload)})
    try:
        verified = onlinepostings.verify_postings(
            [group], [0], client, NOW, 48,
            on_first_posted=lambda idx, when: seen_dates.__setitem__(idx, when),
        )
    finally:
        client.close()
    assert verified == 1
    assert seen_dates[0].date().isoformat() == "2026-12-08"
    assert group.source_kinds["employer_page"] == "employer"
    assert group.main.title == "Ward Nurse (m/w/d)"
    assert group.main.description == "Full nursing duties on ward 4."
    assert group.main.older_copy is True


def test_json_ld_direct_page_reads_date_company_title_and_closing_date():
    url = "https://app.screenloop.com/careers/northwind/job_posts/77"
    page = (
        '<html><head><script type="application/ld+json">'
        + json.dumps({
            "@type": "JobPosting",
            "title": "Senior Ward Nurse (Contract)",
            "hiringOrganization": {"name": "Northwind Clinic"},
            "datePosted": "2026-01-06T12:00:00Z",
            "validThrough": "2026-12-20T00:00:00Z",
            "description": "<p>Five years of acute care nursing required.</p>",
        })
        + "</script></head><body></body></html>"
    )
    group = make_group(url="https://www.learn4good.com/jobs/london/uk/health/1/e/",
                       link_from_web=url, company="Wrong Board Name")
    seen_dates: dict[int, datetime] = {}
    client = make_client({url: (200, page)})
    try:
        verified = onlinepostings.verify_postings(
            [group], [0], client, NOW, 48,
            on_first_posted=lambda idx, when: seen_dates.__setitem__(idx, when),
        )
    finally:
        client.close()
    assert verified == 1
    assert seen_dates[0].date().isoformat() == "2026-01-06"
    assert group.main.company == "Northwind Clinic"
    assert group.main.title == "Senior Ward Nurse (Contract)"
    assert group.closes_at is not None and group.closes_at < NOW


def test_labelled_html_and_json_date_fallback_ignores_unrelated_prose_years():
    html_en = (
        '<div><strong>Post Date:</strong><span>October 21, 2026</span></div>'
        '<p>Founded in 1995.</p>'
    )
    assert onlinepostings.extract_labelled_date(html_en, NOW).date().isoformat() == "2026-10-21"
    html_json = '{"post_date":{"name":"Post Date","value":"2026-11-04T10:00:00Z"}}'
    assert onlinepostings.extract_labelled_date(html_json, NOW).date().isoformat() == "2026-11-04"
    html_de = "<p>Datum der Veröffentlichung: 08.12.2026</p>"
    assert onlinepostings.extract_labelled_date(html_de, NOW).date().isoformat() == "2026-12-08"
    prose_only = "<p>Serving patients since October 21, 2026 and founded in 1995.</p>"
    assert onlinepostings.extract_labelled_date(prose_only, NOW) is None


def test_robots_disallow_and_404_dead_link_are_handled_cleanly():
    disallowed = "https://strict.example/private/job/1"
    dead = "https://gone.example/careers/job/404"
    g_disallowed = make_group(link_from_web=disallowed)
    g_dead = make_group(link_from_web=dead)
    client = make_client({
        "https://strict.example/robots.txt": (200, "User-agent: *\nDisallow: /private/\n"),
        disallowed: (200, "<p>Post Date: October 21, 2026</p>"),
        dead: (404, "Gone"),
    })
    try:
        verified = onlinepostings.verify_postings(
            [g_disallowed, g_dead], [0, 1], client, NOW, 48)
    finally:
        client.close()
    assert verified == 0
    assert g_disallowed.link_from_web == disallowed
    assert g_dead.link_from_web == ""
