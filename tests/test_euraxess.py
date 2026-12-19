"""EURAXESS, with made-up pages shaped like the real ones."""

from datetime import UTC, datetime, timedelta

import httpx

from jobcu.keystore import KeyStore
from jobcu.keywords import SearchTerm
from jobcu.sources import euraxess
from jobcu.sources.base import JobQuery, SourceContext, SourceReport
from jobcu.sources.http import PoliteClient

NOW = datetime.now(UTC)


def result(job_id, title, posted, country="Ireland", organisation="Fake University",
           location="Dublin"):
    return f"""
    <li><div id="job-teaser-content">
      <ul class="ecl-content-block__label-container">
        <li class="ecl-content-block__label-item">
          <span class="ecl-label ecl-label--low">JOB</span></li>
        <li class="ecl-content-block__label-item">
          <span class="ecl-label ecl-label--highlight">{country}</span></li>
      </ul>
      <article class="ecl-content-item"><div class="ecl-content-block">
        <ul class="ecl-content-block__primary-meta-container">
          <li class="ecl-content-block__primary-meta-item"><a href="/x">{organisation}</a></li>
          <li class="ecl-content-block__primary-meta-item">Posted on: {posted}</li>
        </ul>
        <h3 class="ecl-content-block__title"><a href="/jobs/{job_id}"><span>{title}</span></a></h3>
        <div class="ecl-content-block__description"><p>A short summary of the job.</p></div>
        <div class="id-Work-Locations">Work Locations: Number of offers: 1,
          {country}, {location}</div>
      </div></article>
    </div></li>"""


def page(results):
    return f"<html><body><ul>{''.join(results)}</ul></body></html>"


def context(handler):
    http = PoliteClient(min_intervals={}, sleep=lambda s: None,
                        transport=httpx.MockTransport(handler))
    return SourceContext(http, KeyStore(), SourceReport("euraxess", "EURAXESS"), lambda: False,
                         lambda message: None)


def test_reads_the_newest_research_jobs_in_the_countries_searched():
    today = NOW.strftime("%d %B %Y")
    old = (NOW - timedelta(days=8)).strftime("%d %B %Y")
    asked = []

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)  # no rules
        asked.append(dict(request.url.params))
        return httpx.Response(200, text=page([
            result(1, "Postdoc in Power Electronics", today),
            result(2, "PhD in Photonics", today, country="Spain", location="Madrid"),
            result(3, "Research Engineer", old),
        ]))

    query = JobQuery(["IE"], [], [SearchTerm(text="electronics", language="en",
                                             kind="field_or_skill")], 24, NOW)
    jobs = list(euraxess.EuraxessSource().search(query, context(handler)))
    assert [job.source_job_id for job in jobs] == ["1"]  # Spain not searched, one too old
    assert asked[0]["sort[name]"] == "created" and asked[0]["sort[direction]"] == "DESC"
    assert len(asked) == 1  # a page with nothing fresh stops the paging
    job = jobs[0]
    assert job.url == "https://euraxess.ec.europa.eu/jobs/1"
    assert job.company == "Fake University" and job.country == "IE"
    assert job.location_text == "Ireland, Dublin"
    assert job.description == "A short summary of the job."


def test_the_full_ad_comes_from_the_jobs_own_page():
    job = euraxess.parse_results(page([result(1, "Postdoc", NOW.strftime("%d %B %Y"))]))[0]
    ad = ("<html><body><article><h1>Postdoc</h1>"
          "<p>Type of Contract: Temporary</p><p>Job Status: Full-time</p>"
          "<p>" + "We are looking for a postdoc in power electronics. " * 20 + "</p>"
          "</article></body></html>")
    full = euraxess.EuraxessSource().load_details(job, context(lambda request: httpx.Response(
        404) if request.url.path == "/robots.txt" else httpx.Response(200, text=ad)))
    assert full.description_is_complete
    assert "power electronics" in full.description
    assert full.job_types == ["fixed_term"]

    unchanged = euraxess.EuraxessSource().load_details(
        job, context(lambda request: httpx.Response(500, text="oops")))
    assert unchanged is job


# EURAXESS's robots.txt as read on 2026-12-03 (the lines that decide /jobs addresses).
CLOSED = "User-agent: *\nAllow: /core/*.css$\nAllow: /jobs\nDisallow: /core/\nDisallow: /jobs/*\n"


def test_a_job_search_its_robots_txt_closes_is_never_asked_and_the_note_says_why():
    asked = []

    def handler(request):
        asked.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=CLOSED)
        return httpx.Response(403, text="<title>Sorry</title>")

    query = JobQuery(["DE"], [], [SearchTerm(text="electronics", language="en",
                                             kind="field_or_skill")], 24, NOW)
    source = euraxess.EuraxessSource()
    try:
        list(source.search(query, context(handler)))
    except euraxess.SourceError as exc:
        assert str(exc) == "EURAXESS asks automated tools not to read its job search."
    else:
        raise AssertionError("the closed search must be reported")
    assert asked == ["/robots.txt"]
    job = euraxess.parse_results(page([result(1, "Postdoc", NOW.strftime("%d %B %Y"))]))[0]
    assert source.load_details(job, context(handler)) is job
    assert asked == ["/robots.txt"]  # read once per search; the job's page isn't asked either


def test_a_robots_txt_the_site_cannot_serve_allows_nothing_this_time():
    def handler(request):
        return httpx.Response(503)

    source = euraxess.EuraxessSource()
    ctx = context(handler)
    ctx.http._sleep = lambda seconds: None
    assert not source._allowed(f"{euraxess.SITE}/jobs/search", ctx)
    query = JobQuery(["DE"], [], [SearchTerm(text="electronics", language="en",
                                             kind="field_or_skill")], 24, NOW)
    try:
        list(source.search(query, ctx))
    except euraxess.SourceError as exc:
        assert "couldn't be reached to check its robots rules" in str(exc)
    else:
        raise AssertionError("an unreachable robots.txt must report the connection problem")


# EURAXESS's robots.txt as read on 2026-12-03 at night (the lines that decide /jobs addresses).
OPEN_AGAIN = ("User-agent: *\nDisallow: /core/\nDisallow: /*?\nAllow: /jobs\n"
              "Allow: /jobs/search?page=\n")


def test_a_search_the_site_refuses_is_asked_once_and_the_note_calls_it_a_refusal():
    asked = []

    def handler(request):
        asked.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=OPEN_AGAIN)
        return httpx.Response(403, text="<title>Sorry</title>")

    query = JobQuery(["DE"], [], [SearchTerm(text=word, language="en", kind="field_or_skill")
                                  for word in ("electronics", "power electronics")], 24, NOW)
    try:
        list(euraxess.EuraxessSource().search(query, context(handler)))
    except euraxess.SourceError as exc:
        assert str(exc) == ("EURAXESS refused Jobcu's requests (code 403). Jobcu asks again in "
                            "the next search.")
    else:
        raise AssertionError("the refusal must be reported")
    assert asked == ["/robots.txt", "/jobs/search"]  # nothing more after the first refusal


def test_each_ad_notes_the_search_word_whose_results_brought_it():
    today = NOW.strftime("%d %B %Y")

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        both = result(1, "Postdoc in Power Electronics", today)
        more = ([result(2, "Research Engineer", today)]
                if request.url.params.get("keywords") == "converter" else [])
        return httpx.Response(200, text=page([both, *more]))

    ctx = context(handler)
    query = JobQuery(["IE"], [], [SearchTerm(text="electronics", language="en",
                                             kind="field_or_skill"),
                                  SearchTerm(text="converter", language="en",
                                             kind="field_or_skill")], 24, NOW)
    jobs = list(euraxess.EuraxessSource().search(query, ctx))
    assert [job.source_job_id for job in jobs] == ["1", "2"]
    # The first ad came back for both words: both are noted, though it is kept once.
    assert ctx.words_found == {"1": [["electronics"], ["converter"]], "2": [["converter"]]}
