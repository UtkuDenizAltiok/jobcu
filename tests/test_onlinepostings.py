"""Polite direct employer/ATS posting verification (onlinepostings.py)."""

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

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


def public_addresses(host):
    return [(None, None, None, None, ("8.8.8.8", 443))]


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
        resolve=public_addresses,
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


@pytest.mark.parametrize("destination", [
    "/private/job/2", "/job/1/apply", "https://www.indeed.com/viewjob?jk=abc",
    "https://www.adzuna.co.uk/jobs/details/123456", "https://jobs.smartrecruiters.com/Acme/1",
    "https://127.0.0.1/job/2", "https://internal.example/job/2",
])
def test_a_redirect_never_requests_a_disallowed_page_or_a_private_host(destination):
    seen = []
    url = "https://careers.example/job/1"

    def resolve(host):
        answers = public_addresses(host)
        if host == "internal.example":
            answers.append((None, None, None, None, ("127.0.0.1", 443)))
        return answers

    def answer(request):
        seen.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private/")
        return httpx.Response(302, headers={"Location": destination})

    client = PoliteClient(transport=httpx.MockTransport(answer), resolve=resolve,
                          sleep=lambda _: None)
    group = make_group(link_from_web=url)
    try:
        assert onlinepostings.verify_postings([group], [0], client, NOW, 48) == 0
    finally:
        client.close()
    assert seen == ["https://careers.example/robots.txt", url]
    assert group.link_from_web == url and len(group.copies) == 1


def test_a_move_to_an_allowed_career_site_checks_its_own_rules_first():
    seen = []
    url = "https://careers.example/job/1"
    target = "https://jobs.smartrecruiters.com/Acme/1"

    def answer(request):
        seen.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        if str(request.url) == url:
            return httpx.Response(301, headers={"Location": target})
        return httpx.Response(200, text="<p>Post Date: December 30, 2026</p>")

    client = PoliteClient(transport=httpx.MockTransport(answer), resolve=public_addresses,
                          accepted_terms=frozenset({"smartrecruiters"}), sleep=lambda _: None)
    try:
        group = make_group(link_from_web=url)
        assert onlinepostings.verify_postings([group], [0], client, NOW, 48) == 1
    finally:
        client.close()
    assert seen == ["https://careers.example/robots.txt", url,
                    "https://jobs.smartrecruiters.com/robots.txt", target]


def test_a_robots_redirect_cannot_send_the_reader_to_an_application_link():
    seen = []

    def answer(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"Location": "https://de.talent.com/redirect/1"})

    client = PoliteClient(transport=httpx.MockTransport(answer), resolve=public_addresses,
                          sleep=lambda _: None)
    try:
        group = make_group(link_from_web="https://careers.example/job/1")
        assert onlinepostings.verify_postings([group], [0], client, NOW, 48) == 0
    finally:
        client.close()
    assert seen == ["https://careers.example/robots.txt"]


def test_unexpected_workday_fields_do_not_interrupt_the_other_checks():
    url = "https://northwind.wd5.myworkdayjobs.com/Ext/job/Role_1"
    valid = "https://careers.example/job/2"
    groups = [make_group(link_from_web=page) for page in (url, valid)]
    client = make_client({
        onlinepostings.workday_cxs_url(url): (200, '{"jobPostingInfo":{"title":{"foo":"bar"}}}'),
        valid: (200, "<p>Post Date: December 30, 2026</p>"),
    })
    try:
        assert onlinepostings.verify_postings(groups, [0, 1], client, NOW, 48) == 1
    finally:
        client.close()
    assert len(groups[0].copies) == 1


@pytest.mark.parametrize("postings", [
    [{"title": "Pastry Chef"}],
    [{"title": "Clinical Nurse", "jobLocation": {"address": {"addressCountry": "SE"}}}],
    [{"title": "Clinical Nurse"}, {"title": "Ward Supervisor"}],
])
def test_another_vacancy_cannot_close_or_redate_the_job(postings):
    url = "https://northwind.example/jobs/7"
    page = [dict(item, **{"@type": "JobPosting", "datePosted": "2026-01-05",
                           "validThrough": "2026-01-30"}) for item in postings]
    html = '<script type="application/ld+json">' + json.dumps(page) + '</script>'
    group = make_group(link_from_web=url)
    client = make_client({url: (200, html)})
    rejected = []
    try:
        assert onlinepostings.verify_postings(
            [group], [0], client, NOW, 48, on_rejected=rejected.append) == 0
    finally:
        client.close()
    assert group.link_from_web == "" and rejected == [0]
    assert group.main.title == "Clinical Nurse" and len(group.copies) == 1
    assert group.closes_at is None


def test_several_labelled_dates_on_a_page_are_not_one_vacancys_age():
    html = "Post Date: July 2, 2026 <br> Post Date: December 29, 2026"
    assert onlinepostings.extract_labelled_date(html, NOW) is None


def test_verifying_the_same_workplace_preserves_the_journey_and_corrects_the_date():
    from types import SimpleNamespace

    from jobcu import location, pool, search, travel

    url = "https://northwind.example/jobs/8"
    group = make_group(link_from_web=url)
    item = pool.PoolJob(group, scored={"score": 87}, first_posted_online="2026-10-04")
    job_pool = pool.Pool(search_id=1, jobs=[item], profile={})
    plan = location.LocationPlan(
        text="Near Bristol", understood_as="Near Bristol", countries=["GB"], places=[],
        not_checked_yet=[], outside_supported_area=[], broad=False,
        conditions=[location.Condition(
            text="Near Bristol", understood_as="Near Bristol", status="applied",
            reference_status="applied", kind="near", max_minutes=25, travel_mode="transit",
            anchor=location.Anchor(named=[location.TownRef(name="Bristol", country="GB")]),
        )],
    )
    cond = plan.conditions[0]
    cond.travel[travel.job_key(group)] = {"minutes": {"Bristol": 0}, "by": "distance",
                                          "from": "town"}
    page = {"@type": "JobPosting", "title": "Lead Clinical Nurse", "datePosted": "2026-12-29"}
    client = make_client({url: (200, '<script type="application/ld+json">' + json.dumps(page)
                                + '</script>')})
    run = SimpleNamespace(update=lambda *_: None, stop_requested=False,
                          form=SimpleNamespace(posted_within_hours=48))
    pending = set()
    try:
        search._verify_direct_pages(run, [group], job_pool, [0], client, NOW,
                                    plan, [cond], None, pending)
    finally:
        client.close()
    assert group.main.source == "employer_page"
    assert item.first_posted_online.startswith("2026-12-29")
    assert travel.answer(cond, group) == "yes"
    assert not pending
