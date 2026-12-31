import html
import json
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from jobcu import applications, applylink, db, jobstore, search
from jobcu.app import create_app
from jobcu.dedupe import JobGroup
from jobcu.sources.base import FoundJob

CV_LINK = "https://www.cv-library.co.uk/job/fictional-1"
EMPLOYER_LINK = "https://careers.example.test/jobs/fictional-1"
OPAQUE_LINK = "https://www.adzuna.co.uk/jobs/land/ad/fictional-1"
HEADERS = {"X-Jobcu": "1"}


@pytest.mark.parametrize(("url", "expected"), [
    (CV_LINK, True),
    ("https://apply.cv-library.co.uk/fictional", True),
    ("https://CV-LIBRARY.CO.UK.:443/fictional", True),
    ("https://tracker.example.test/go?url=" + quote(CV_LINK, safe=""), True),
    ("https://tracker.example.test/go?target=" + quote(
        "https://other.example.test/go?url=" + quote(CV_LINK, safe=""), safe=""), True),
    ("https://cv-library.co.uk.example.test/fictional", False),
    ("https://example.test/?note=" + quote(CV_LINK, safe=""), False),
    ("https://www.adzuna.co.uk/jobs/land/ad/fictional-1", False),
    ("https://[invalid", False),
])
def test_destination_exclusion_uses_host_boundaries_and_exposed_redirects(url, expected):
    assert applications.blocked(url) is expected


@pytest.mark.parametrize("title", ["Power Electronics Engineer", "Registered Nurse"])
def test_same_vacancy_keeps_employer_alternative_and_never_offers_cvlibrary(title):
    group = JobGroup([
        FoundJob("board", "fictional-1", CV_LINK, title, company="Example Ltd",
                 employer_url=CV_LINK, description="Full fictional ad",
                 description_is_complete=True),
        FoundJob("other", "fictional-1", "https://board.example.test/fictional-1", title,
                 company="Example Ltd", employer_url=EMPLOYER_LINK),
    ], source_kinds={"board": "job_board", "other": "aggregator"})
    assert not applications.unavailable(group)
    main, other = applications.links(group, {"other": "Other board"})
    assert main == {"source": "Employer's site", "url": EMPLOYER_LINK, "direct": True}
    assert other == [{"source": "Other board", "url": "https://board.example.test/fictional-1",
                      "direct": False}]
    assert group.best_description_copy.description == "Full fictional ad"


def test_board_alternative_is_used_and_blocked_only_vacancy_is_unavailable():
    group = JobGroup([FoundJob("board", "fictional-1", CV_LINK, "Chef")])
    assert applications.unavailable(group)
    group.copies.append(FoundJob("other", "fictional-1", EMPLOYER_LINK, "Chef"))
    assert not applications.unavailable(group)
    assert applications.links(group, {}) == (
        {"source": "other", "url": EMPLOYER_LINK, "direct": False}, [])


def test_opaque_aggregator_is_not_a_proven_alternative_to_known_cvlibrary():
    group = JobGroup([
        FoundJob("board", "fictional-1", CV_LINK, "Chef"),
        FoundJob("adzuna", "fictional-1", "https://www.adzuna.co.uk/jobs/land/ad/fictional-1",
                 "Chef"),
    ])
    assert applications.unavailable(group)
    card = {"main_link": {"source": "CV-Library", "url": CV_LINK},
            "also_on": [{"source": "Adzuna", "url": group.copies[1].url}]}
    assert applications.clean_card(card)["application_link_unavailable"]


def test_unknown_redirect_is_labelled_without_claiming_its_host_is_blocked():
    card = {"main_link": {"source": "Adzuna",
                          "url": "https://www.adzuna.co.uk/jobs/land/ad/fictional-1"},
            "also_on": []}
    cleaned = applications.clean_card(card)
    assert cleaned["main_link"] == card["main_link"]
    assert cleaned["application_destination_unverified"]
    assert not cleaned["application_link_unavailable"]


def test_restored_recommendations_remove_blocked_routes_without_rewriting_history(monkeypatch):
    snapshot = {
        "id": 1, "status": "finished", "notes": [], "result": {"jobs": {
            "cards": [
                {"job_id": 1, "title": "Engineer", "score": 95, "is_new": True,
                 "main_link": {"source": "Board", "url": CV_LINK}, "also_on": []},
                {"job_id": 2, "title": "Nurse", "score": 90, "is_new": False,
                 "main_link": {"source": "Board", "url": CV_LINK},
                 "also_on": [{"source": "Employer", "url": EMPLOYER_LINK}]},
            ], "date_unknown": [], "hidden": [], "new_count": 1,
            "counts": {"shown": 2, "left_out": []},
        }},
    }
    with db.connect() as conn:
        conn.execute("INSERT INTO searches (id, status, form_json) VALUES (1, 'finished', '{}')")
    original = json.dumps(snapshot)
    jobstore.finish_search(1, "finished", original)
    monkeypatch.setattr(search, "manager", search.SearchManager())
    client = TestClient(create_app(), base_url="http://127.0.0.1:8765")
    jobs = client.get("/api/search/current").json()["search"]["result"]["jobs"]
    assert [c["job_id"] for c in jobs["cards"]] == [2]
    assert jobs["cards"][0]["score"] == 90
    assert jobs["cards"][0]["main_link"]["url"] == EMPLOYER_LINK
    assert jobs["counts"]["shown"] == 1 and jobs["new_count"] == 0
    assert jobs["counts"]["left_out"] == [{"reason": applications.EXCLUSION_REASON, "count": 1}]
    assert jobstore.latest_results()[1] == original


def test_saved_application_history_keeps_state_and_disables_blocked_link(monkeypatch):
    card = {"job_id": 1, "title": "Chef", "score": 95,
            "state": {"saved": True, "applied": False, "dismissed": False},
            "main_link": {"source": "Board", "url": CV_LINK}, "also_on": []}
    monkeypatch.setattr(jobstore, "marked_cards", lambda kind: [card])
    client = TestClient(create_app(), base_url="http://127.0.0.1:8765")
    shown = client.get("/api/jobs/marked/saved").json()["cards"][0]
    assert shown["state"] == card["state"] and shown["score"] == 95
    assert not shown["main_link"]["url"] and shown["application_link_unavailable"]
    assert card["main_link"]["url"] == CV_LINK


def saved_card(title="Power Electronics Engineer", url=OPAQUE_LINK, also_on=None):
    group = JobGroup([FoundJob("board", "fictional-1", url, title, company="Example Ltd")])
    with db.connect() as conn:
        search_id = conn.execute(
            "INSERT INTO searches (status, form_json) VALUES ('running', '{}')"
        ).lastrowid
    (job_id,), _ = jobstore.remember([group], search_id)
    card = {"job_id": job_id, "title": title, "score": 93, "is_new": True,
            "state": {"saved": True, "applied": True, "dismissed": False},
            "main_link": {"source": "Board", "url": url}, "also_on": also_on or []}
    jobstore.save_cards([card])
    jobstore.set_state(job_id, saved=True, applied=True)
    snapshot = {"id": search_id, "status": "finished", "notes": [], "result": {"jobs": {
        "cards": [card], "date_unknown": [], "hidden": [], "new_count": 1,
        "counts": {"shown": 1, "left_out": []},
    }}}
    original = json.dumps(snapshot)
    jobstore.finish_search(search_id, "finished", original)
    return group, card, original


@pytest.mark.parametrize("title", ["Power Electronics Engineer", "Registered Nurse", "Chef"])
def test_reported_opaque_route_survives_restart_and_undo_preserves_history(monkeypatch, title):
    group, card, original = saved_card(title)
    monkeypatch.setattr(search, "manager", search.SearchManager())
    client = TestClient(create_app(), base_url="http://127.0.0.1:8765")
    path = f"/api/jobs/{card['job_id']}/application-link"
    response = client.post(path, json={"url": OPAQUE_LINK}, headers=HEADERS)
    assert response.json() == {"excluded": True}
    # A second report is idempotent; a fresh app/manager reads the persisted choice.
    assert client.post(path, json={"url": OPAQUE_LINK}, headers=HEADERS).status_code == 200
    client = TestClient(create_app(), base_url="http://127.0.0.1:8765")
    assert applications.unavailable(group)
    jobs = client.get("/api/search/current").json()["search"]["result"]["jobs"]
    assert jobs["cards"] == [] and jobs["new_count"] == 0
    assert jobs["counts"] == {"shown": 0, "left_out": [
        {"reason": applications.REPORTED_EXCLUSION_REASON, "count": 1}]}
    for kind in ("saved", "applied"):
        (shown,) = client.get(f"/api/jobs/marked/{kind}").json()["cards"]
        assert shown["application_link_unavailable"] and not shown["main_link"]["url"]
        assert shown["score"] == card["score"] and shown["state"] == card["state"]
    (report,) = client.get("/api/applications/excluded").json()["links"]
    assert report["title"] == title and report["url"] == OPAQUE_LINK
    response = client.delete(f"/api/applications/excluded/{report['id']}", headers=HEADERS)
    assert response.status_code == 200
    assert applications.reports() == [] and not applications.unavailable(group)
    restored = client.get("/api/search/current").json()["search"]["result"]["jobs"]
    assert restored["cards"][0]["main_link"]["url"] == OPAQUE_LINK
    assert restored["cards"][0]["score"] == 93
    assert jobstore.latest_results()[1] == original
    with db.connect() as conn:
        stored_card = json.loads(conn.execute("SELECT card_json FROM job_cards").fetchone()[0])
    assert stored_card == card


def test_reporting_chooses_same_vacancy_alternative_and_preserves_unknown_jobs():
    group, card, _ = saved_card(also_on=[{"source": "Employer", "url": EMPLOYER_LINK}])
    applications.report_link(card["job_id"], OPAQUE_LINK)
    cleaned = applications.clean_card(card)
    assert cleaned["main_link"]["url"] == EMPLOYER_LINK and cleaned["score"] == 93
    assert not cleaned["application_link_unavailable"]
    group.copies.append(FoundJob("employer", "fictional-1", EMPLOYER_LINK, group.main.title))
    assert applications.links(group, {})[0]["url"] == EMPLOYER_LINK
    other = JobGroup([FoundJob("board", "fictional-2", OPAQUE_LINK + "-other", group.main.title,
                              company=group.main.company)])
    assert not applications.unavailable(other)
    assert applications.links(other, {})[0]["url"] == OPAQUE_LINK + "-other"
    assert applications.clean_card({"main_link": {"url": OPAQUE_LINK + "-other"}})[
        "application_destination_unverified"]


def test_another_opaque_redirect_does_not_prove_an_alternative_to_a_reported_route():
    group, card, _ = saved_card()
    applications.report_link(card["job_id"], OPAQUE_LINK)
    group.copies.append(FoundJob("other", "fictional-2", OPAQUE_LINK + "-other", "Engineer"))
    assert applications.unavailable(group)


def test_only_saved_links_can_be_reported_and_local_header_is_required():
    _, card, _ = saved_card()
    client = TestClient(create_app(), base_url="http://127.0.0.1:8765")
    path = f"/api/jobs/{card['job_id']}/application-link"
    assert client.post(path, json={"url": OPAQUE_LINK}).status_code == 403
    assert client.post(path, json={"url": OPAQUE_LINK}, headers={
        **HEADERS, "Origin": "https://elsewhere.example.test"}).status_code == 403
    assert client.post(path, json={"url": EMPLOYER_LINK}, headers=HEADERS).status_code == 400
    assert client.post(path, json={"url": "javascript:void(0)"}, headers=HEADERS).status_code == 400
    assert client.post("/api/jobs/9999/application-link", json={"url": OPAQUE_LINK},
                       headers=HEADERS).status_code == 404
    assert applications.reports() == []
    client.post(path, json={"url": OPAQUE_LINK}, headers=HEADERS)
    (report,) = applications.reports()
    undo = f"/api/applications/excluded/{report['id']}"
    assert client.delete(undo).status_code == 403
    assert client.delete(undo, headers=HEADERS).status_code == 200
    assert client.delete(undo, headers=HEADERS).status_code == 404


def test_a_click_opens_only_saved_links_and_needs_no_page_header(monkeypatch):
    _, card, _ = saved_card(url="https://board.example.org/jobs/1", also_on=[
        {"source": "Other", "url": "https://other.example.org/2"}])
    monkeypatch.setattr("jobcu.applylink.destination",
                        lambda url: f"https://careers.example.com/?{url[-1]}")
    client = TestClient(create_app(), base_url="http://127.0.0.1:8765")

    def opened(job_id, url):
        return client.get(f"/api/jobs/{job_id}/open?url={quote(url, safe='')}",
                          follow_redirects=False)

    for url, ending in (("https://board.example.org/jobs/1", "1"),
                        ("https://other.example.org/2", "2")):
        reply = opened(card["job_id"], url)
        assert reply.status_code == 302 and reply.headers["cache-control"] == "no-store"
        assert reply.headers["location"] == f"https://careers.example.com/?{ending}"
    # Never a way to send someone anywhere else.
    assert opened(card["job_id"], "https://evil.example.net/").status_code == 400
    assert opened(card["job_id"], "javascript:alert(1)").status_code == 400
    assert opened(9999, "https://board.example.org/jobs/1").status_code == 404


@pytest.mark.parametrize(("why", "removed"), [
    (applylink.ELSEWHERE_ONLY, False), (applylink.GONE, False), (applylink.CV_LIBRARY_ONLY, True)])
def test_a_click_on_a_link_that_can_t_take_the_application_explains_and_keeps_all_but_cv_library(
        monkeypatch, why, removed):
    # The owner's rule (2026-11-03): only a certainly dead job or CV-Library leaves the list.
    _, card, _ = saved_card(url="https://board.example.org/jobs/1")

    def refuse(url):
        raise applylink.Unusable(why)

    monkeypatch.setattr("jobcu.applylink.destination", refuse)
    client = TestClient(create_app(), base_url="http://127.0.0.1:8765")
    reply = client.get(f"/api/jobs/{card['job_id']}/open?url="
                       f"{quote('https://board.example.org/jobs/1', safe='')}",
                       follow_redirects=False)
    assert reply.status_code == 200 and reply.headers["cache-control"] == "no-store"
    assert html.escape(why) in reply.text
    if removed:
        assert "Excluded jobs and links" in reply.text
        assert applications.reported_urls() == {"https://board.example.org/jobs/1"}
    else:
        assert "Search the web for this job" in reply.text and "google.com/search" in reply.text
        assert applications.reported_urls() == set()


def test_a_link_that_can_t_take_the_application_also_offers_the_company_s_own_website(
        monkeypatch):
    # November 2026: two of one list's three best jobs had only a link that takes applications
    # from visitors in one country; the click offered nothing but a web search.
    site = "https://www.fakeco.example"
    _, card, _ = saved_card(url="https://board.example.org/jobs/1", also_on=[
        {"source": applications.COMPANY_SITE, "url": site, "direct": True}])

    def refuse(url):
        raise applylink.Unusable(applylink.ELSEWHERE_ONLY)

    monkeypatch.setattr("jobcu.applylink.destination", refuse)
    client = TestClient(create_app(), base_url="http://127.0.0.1:8765")
    reply = client.get(f"/api/jobs/{card['job_id']}/open?url="
                       f"{quote('https://board.example.org/jobs/1', safe='')}",
                       follow_redirects=False)
    assert f'<a href="{site}" rel="noreferrer">Open the company\'s website</a> or ' in reply.text
    assert "search the web for this job" in reply.text


@pytest.mark.parametrize(("url", "uk_visitors_only"), [
    ("https://www.learn4good.com/jobs/luton/uk/engineering/5578855491/e/", True),
    ("https://www.learn4good.com/jobs/deutschland/ingenieure_and_ingenieur/5573628955/g/", False),
    ("https://board.example.org/jobs/uk/1", False),
])
def test_learn4good_s_uk_pages_take_only_uk_visitors_but_are_not_excluded(url, uk_visitors_only):
    assert applications.uk_visitors_only(url) is uk_visitors_only
    assert applications.blocked(url) is False


def test_a_uk_visitors_only_link_comes_last_and_a_web_search_is_added_when_nothing_better_exists():
    uk = "https://www.learn4good.com/jobs/luton/uk/engineering/1/e/"
    other = "https://board.example.org/jobs/2"

    def group(*urls, found=None):
        copies = [FoundJob(source=f"s{n}", source_job_id=str(n), url=url,
                           title="Hardware Engineer (m/w/d)", company="FakeCo",
                           location_text="Luton, UK", country="GB")
                  for n, url in enumerate(urls)]
        return JobGroup(copies, source_kinds={"s0": "aggregator", "s1": "aggregator"},
                        link_from_web=found)

    main, also = applications.links(group(uk, other), {}, set())
    assert main["url"] == other and [link["url"] for link in also] == [uk]
    main, also = applications.links(group(uk), {}, set())
    assert main["url"] == uk and also[0]["source"] == "Web search"
    assert "Hardware+Engineer" in also[0]["url"] and "m%2Fw%2Fd" not in also[0]["url"]
    # The company's own website, when a job site names it, comes before the web search.
    known = group(uk)
    known.copies[0].employer_site = "https://www.fakeco.example"
    main, also = applications.links(known, {}, set())
    assert main["url"] == uk and [link["source"] for link in also] == [
        applications.COMPANY_SITE, "Web search"]
    assert also[0] == {"source": applications.COMPANY_SITE, "url": "https://www.fakeco.example",
                       "direct": True}
    # With a link that can take the application, the card needs neither.
    usable = group(uk, other)
    usable.copies[0].employer_site = "https://www.fakeco.example"
    assert [link["url"] for link in applications.links(usable, {}, set())[1]] == [uk]
    found = "https://careers.fakeco.example/jobs/9"
    main, also = applications.links(group(uk, found=found), {}, set())
    # The employer's own page found online opens as it is (the click skips Jobcu).
    assert main == {"source": applications.FOUND_EMPLOYER, "url": found, "direct": True}
    assert applications.exclusion_key(group(uk), set()) is None


def test_failed_report_rolls_back_without_affecting_saved_results():
    import sqlite3

    _, card, original = saved_card()
    with db.connect() as conn:
        conn.execute("""
            CREATE TRIGGER fail_link_report BEFORE INSERT ON application_link_reports
            BEGIN SELECT RAISE(FAIL, 'Simulated storage failure'); END;
        """)
    with pytest.raises(sqlite3.IntegrityError, match="Simulated storage failure"):
        applications.report_link(card["job_id"], OPAQUE_LINK)
    assert applications.reports() == [] and jobstore.latest_results()[1] == original


def test_stale_undo_cannot_remove_a_different_new_report():
    _, card, _ = saved_card(also_on=[{"source": "Employer", "url": EMPLOYER_LINK}])
    applications.report_link(card["job_id"], OPAQUE_LINK)
    old_id = applications.reports()[0]["id"]
    applications.undo_report(old_id)
    applications.report_link(card["job_id"], EMPLOYER_LINK)
    with pytest.raises(KeyError):
        applications.undo_report(old_id)
    assert applications.reported_urls() == {EMPLOYER_LINK}


@pytest.mark.parametrize("path", ["details", "land/ad", "jobs/details", "jobs/land/ad"])
@pytest.mark.parametrize("title", ["Hardware Engineer", "Registered Nurse"])
def test_unusable_advertisement_report_survives_tracking_changes_but_undo_restores(path, title):
    first = "https://www.adzuna.co.uk/jobs/land/ad/123?se=old&v=old&utm_source=first"
    changed = f"https://adzuna.co.uk/{path}/123?se=new&v=new&utm_source=second"
    group, card, original = saved_card(title, first)
    applications.report_link(card["job_id"], first)
    group.copies[0].url = changed
    current = {**card, "main_link": {"source": "Board", "url": changed}}
    assert applications.unavailable(group)
    assert applications.clean_card(current)["application_link_unavailable"]
    assert applications.clean_card(current)["application_link_reported"]
    (report,) = applications.reports()
    applications.undo_report(report["id"])
    assert not applications.unavailable(group)
    assert applications.clean_card(current)["main_link"]["url"] == changed
    assert jobstore.latest_results()[1] == original


@pytest.mark.parametrize("other", [
    "https://www.adzuna.co.uk/jobs/details/124?utm_source=new",
    "https://www.adzuna.de/details/123?utm_source=new",
    "https://www.adzuna.co.uk/jobs/details/123?destination=different",
    "https://www.adzuna.co.uk:8443/jobs/details/123",
    "https://www.adzuna.co.uk/jobs/details/fictional-123",
    "https://board.example.test/jobs/details/123",
])
def test_unverified_advertisement_alias_never_becomes_a_reported_destination(other):
    first = "https://www.adzuna.co.uk/jobs/details/123?utm_source=old"
    cleaned = applications.clean_card({"main_link": {"url": other}}, {first})
    assert not cleaned["application_link_unavailable"]
    assert not cleaned["application_link_reported"]
    assert cleaned["main_link"]["url"] == other


def test_tracking_alias_exclusion_keeps_an_independent_employer_link_and_exact_urls():
    first = "https://www.adzuna.co.uk/jobs/details/123?utm_source=first"
    changed = "https://www.adzuna.co.uk/jobs/land/ad/123?utm_source=second&se=new"
    group, card, _ = saved_card(url=first)
    applications.report_link(card["job_id"], first)
    group.copies[0].url = changed
    group.copies.append(FoundJob("employer", "fictional-1", EMPLOYER_LINK, group.main.title))
    assert not applications.unavailable(group)
    assert applications.links(group, {})[0]["url"] == EMPLOYER_LINK
    cleaned = applications.clean_card({**card, "main_link": {"url": changed},
                                      "also_on": [{"url": EMPLOYER_LINK}]})
    assert cleaned["main_link"]["url"] == EMPLOYER_LINK and cleaned["score"] == card["score"]
    assert group.copies[0].url == changed  # provider advertiser URL is never normalized away


@pytest.mark.parametrize("title", ["Power Design Engineer", "Ward Nurse", "Primary Teacher",
                                   "Pastry Chef"])
def test_saved_independent_employer_link_becomes_primary_without_resolving_adzuna(title):
    _, card, original = saved_card(title)
    card["also_on"] = [{"source": "Employer's site", "url": EMPLOYER_LINK}]
    before = json.dumps(card)
    shown = applications.clean_card(card)
    assert shown["main_link"] == card["also_on"][0]
    assert shown["also_on"] == [card["main_link"]]
    assert not shown["application_destination_unverified"]
    assert shown["score"] == card["score"]
    assert json.dumps(card) == before and jobstore.latest_results()[1] == original
    assert applications.clean_card(shown) == shown  # repeated display is stable


@pytest.mark.parametrize("alternative", [
    {"source": "Employer's site", "url": CV_LINK},
    {"source": "Employer's site", "url": OPAQUE_LINK + "-other"},
    {"source": "Another board", "url": EMPLOYER_LINK},
])
def test_unproven_or_blocked_alternative_does_not_claim_a_direct_employer_route(alternative):
    card = {"main_link": {"source": "Adzuna", "url": OPAQUE_LINK},
            "also_on": [alternative]}
    shown = applications.clean_card(card, set())
    if alternative["url"] == CV_LINK:
        assert shown["application_link_unavailable"]
    else:
        assert shown["main_link"] == card["main_link"]
        assert shown["application_destination_unverified"]


def test_reported_independent_employer_route_is_never_promoted_over_adzuna():
    card = {"main_link": {"source": "Adzuna", "url": OPAQUE_LINK},
            "also_on": [{"source": "Employer's site", "url": EMPLOYER_LINK}]}
    shown = applications.clean_card(card, {EMPLOYER_LINK})
    assert shown["application_link_unavailable"]
    assert not shown["main_link"]["url"]


def test_the_employers_own_page_leads_and_opens_without_jobcu_in_between():
    linkedin = "https://de.linkedin.com/jobs/view/hardware-engineer-1"
    workday = "https://fakeco.wd3.myworkdayjobs.com/External/job/Munich/HW_1"
    job = FoundJob("jsearch", "1", linkedin, "Hardware Engineer", company="FakeCo",
                   application_options=[{"source": "FakeCo careers", "url": workday}])
    main, also = applications.links(JobGroup([job]), {"jsearch": "JSearch"}, set())
    assert main == {"source": "FakeCo careers", "url": workday, "direct": True}
    assert also == [{"source": "JSearch", "url": linkedin, "direct": False}]
    assert applications.middleman(linkedin) and not applications.middleman(workday)
    assert applications.application_system(workday)


def test_a_search_provider_s_own_link_is_never_shown_as_a_job_s_page():
    # 2026-11-13: four cards showed a Google grounding link as "Employer's site, found online".
    # Where such a link leads is unknown until it is opened.
    search_link = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/FICTIONAL"
    board = "https://board.example.test/fictional-1"
    assert applications.search_link(search_link) and not applications.search_link(board)
    group = JobGroup([FoundJob("other", "fictional-1", board, "Registered Nurse",
                               company="Example Ltd")], source_kinds={"other": "aggregator"})
    group.link_from_web = search_link
    main, other = applications.links(group, {"other": "Other board"})
    assert main == {"source": "Other board", "url": board, "direct": False} and other == []

    # A card saved with such a link opens the next link it kept.
    saved = {"job_id": 1, "title": "Registered Nurse",
             "main_link": {"source": applications.FOUND_EMPLOYER, "url": search_link,
                           "direct": True},
             "also_on": [{"source": "Other board", "url": board, "direct": False}]}
    cleaned = applications.clean_card(saved)
    assert cleaned["main_link"]["url"] == board and cleaned["also_on"] == []
    assert not cleaned["application_link_unavailable"]


@pytest.mark.parametrize(("url", "is_middleman", "is_repeater"), [
    ("https://app.usemimi.com/jobs/fictional-1", True, True),
    ("https://de.jobted.com/job/fictional-2", True, True),
    ("https://www.misujob.com/de/job/fictional-3", True, True),
    ("https://www.kimeta.de/stelle/fictional-4", True, True),
    ("https://drimble.nl/vacature/fictional/100/job.html", True, True),
    ("https://www.werkzoeken.nl/vacature/101-fictional/", True, True),
    ("https://jobs.co.uk/job/fictional-role-103", True, True),
    ("https://genaujobs.de/jobs/104", True, True),
    ("https://www.jobs-im-allgaeu.de/job/fictional-105", True, True),
    ("https://leeds.ujob.uk/jobs/view/108.html", True, True),
    ("https://yourjobs.co.uk/job/fictional-109/1", True, True),
    ("https://www.jobbird.com/uk/job/110-fictional", True, True),
    ("https://www.jobilize.com/job/fictional-112", True, True),
    ("https://german.topstatecareers.com/job/fictional-113", True, True),
    ("https://haystackapp.io/jobs/fictional-111", True, False),
    ("https://jobs.womenforhire.com/job/fictional-114", True, False),
    ("https://jobs.thesun.co.uk/jobs/fictional-115", True, False),
    ("https://www.heyjobs.co/en-de/jobs/fictional-116", True, False),
    ("https://www.experteer.de/career/fictional-117", True, False),
    ("https://www.experteer.co.uk/career/fictional-121", True, False),
    ("https://devjobs.de/job/fictional-118", True, False),
    ("https://salutemyjob.com/job/fictional-119", True, False),
    ("https://talents.studysmarter.de/jobs/fictional-120", True, False),
    ("https://talents.studysmarter.co.uk/jobs/fictional-122", True, False),
    ("https://www.jobvector.de/job/fictional-123", True, False),
    ("https://www.recruit.net/job/fictional-124", True, True),
    ("https://north.uk.expertini.com/job/fictional-125", True, True),
    ("https://www.jobs24.co.uk/job/fictional-126", True, False),
    ("https://www.careerstructure.com/job/fictional-127", True, False),
    ("https://www.fish4.co.uk/jobs/fictional-128", True, False),
    ("https://uniroles.co.uk/display-job/129/fictional", True, False),
    ("https://www.hiredonline.co.uk/jobs/130-fictional-role/example-agency", True, False),
    ("https://stellenmarkt.faz.net/job/detail/fictional-role.131.html", True, False),
    ("https://jobs.theengineer.co.uk/job/fictional-role/132", True, False),
    ("https://builtin.com/job/fictional-role/133", True, False),
    ("https://www.fusionenergybase.com/job/fictional-role-134", True, False),
    ("https://www.metaintro.com/jobs/fictional-role-135", True, True),
    ("https://www.kununu.com/de/job/fictional-106", True, False),
    ("https://portal.oproma.de/jobs/fictional-107", True, False),
    ("https://magnet.me/en/jobs/fictional-5", True, False),
    ("https://www.get-in-it.de/jobsuche/p12345", True, False),
    ("https://remotely.de/jobs/fictional-6", True, False),
    ("https://startup.jobs/fictional-role-7", True, False),
    ("https://www.stellenonline.de/stellenangebote/fictional-102", True, False),
    ("https://www.workwise.io/jobs/fictional-8", True, False),
    ("https://www.efinancialcareers.co.uk/jobs-fictional-9", True, False),
    # Real employer domains sharing a common word must never be misclassified.
    ("https://careers.magnet.example.com/jobs/1", False, False),
    ("https://jobs.startup.example.org/openings/2", False, False),
])
def test_domain_matched_job_boards_and_aggregators_are_not_mistaken_for_employer_sites(
        url, is_middleman, is_repeater):
    assert applications.middleman(url) is is_middleman
    assert applications.repeats_ads(url) is is_repeater
    if is_middleman:
        group = JobGroup([FoundJob("adzuna", "1", OPAQUE_LINK, "Pastry Chef",
                                   company="North Bakery")],
                         source_kinds={"adzuna": "aggregator"}, link_from_web=url)
        main, _ = applications.links(group, {"adzuna": "Adzuna"}, set())
        assert main["source"] == "Found online"
        assert main["source"] != applications.FOUND_EMPLOYER


@pytest.mark.parametrize("url", [
    "https://acme.dvinci-hr.com/en/jobs/101/fictional-role",
    "https://acme.eightfold.ai/careers/job/102",
    "https://fa-acme.fa.em2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX/job/103",
    "https://careers-acme.icims.com/jobs/104/fictional-role/job",
    "https://acme.avature.net/careers/JobDetail/105",
    "https://acme.bamboohr.com/careers/106",
    "https://wd3.myworkday.com/acme/d/inst/107",
    "https://acme.pinpointhq.com/en/postings/108",
    "https://acme.jobs.hr.cloud.sap/job/109",
    "https://www.careers-page.com/acme/job/110",
    "https://acme-fictional.onlyfy.jobs/job/111",
    "https://recruitingapp-1234.de.umantis.com/Vacancies/112/Description/1",
    "https://app.screenloop.com/careers/example-studio/job_posts/113",
])
def test_hosted_employer_application_systems_count_as_direct_links(url):
    assert applications.application_system(url)
    assert not applications.middleman(url)


def test_middleman_employer_url_is_never_labelled_as_the_employers_site():
    reed_url = "https://www.reed.co.uk/jobs/ward-nurse/1001"
    job = FoundJob("reed", "1001", reed_url, "Ward Nurse", company="North Clinic",
                   employer_url=reed_url)
    main, also = applications.links(JobGroup([job], source_kinds={"reed": "job_board"}),
                                    {"reed": "Reed"}, set())
    assert main == {"source": "Reed", "url": reed_url, "direct": False}
    assert also == []

    # A real employer URL or hosted ATS on employer_url still leads as "Employer's site".
    ats_url = "https://northclinic.wd3.myworkdayjobs.com/External/job/Leeds/Nurse_1"
    job_ats = FoundJob("reed", "1002", reed_url, "Ward Nurse", company="North Clinic",
                       employer_url=ats_url)
    main_ats, also_ats = applications.links(
        JobGroup([job_ats], source_kinds={"reed": "job_board"}), {"reed": "Reed"}, set()
    )
    assert main_ats == {"source": "Employer's site", "url": ats_url, "direct": True}
    assert also_ats == [{"source": "Reed", "url": reed_url, "direct": False}]


def test_a_combined_history_card_accepts_only_links_saved_on_its_confirmed_copies():
    alternative = "https://careers.example.test/jobs/fictional-2"
    unrelated = "https://careers.example.test/jobs/fictional-3"
    with db.connect(write=True) as conn:
        for index, url in enumerate([EMPLOYER_LINK, alternative, unrelated], 1):
            conn.execute("INSERT INTO jobs(id, title) VALUES (?, 'Example role')", (index,))
            card = {"job_id": index, "main_link": {"url": url, "source": "Example"}}
            conn.execute("INSERT INTO job_cards(job_id, card_json) VALUES (?, ?)",
                         (index, json.dumps(card)))
        conn.execute("INSERT INTO job_aliases VALUES (2, 1)")
    assert applications.link_to_open(1, alternative)["url"] == alternative
    assert applications.link_to_open(2, EMPLOYER_LINK)["url"] == EMPLOYER_LINK
    applications.report_link(1, alternative)
    assert applications.reported_urls() == {alternative}
    for other in (unrelated, alternative + "?extra=1"):
        with pytest.raises(ValueError):
            applications.link_to_open(1, other)
        with pytest.raises(ValueError):
            applications.report_link(1, other)
    with pytest.raises(KeyError):
        applications.link_to_open(8, alternative)
