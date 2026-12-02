"""A search's job-site answers, kept and given again to a twin search; fictional sites only."""

import sqlite3

import httpx
import pytest

from jobcu import review_capture, source_answers
from jobcu.sources import http as source_http

HOST = "jobs.example.test"
# Parts of fictional requests that must never be written down.
PRIVATE_PART = "fictional-private-part-4711"
PRIVATE_HEADER = "fictional-header-part-0815"


def polite(handler, **options):
    return source_http.PoliteClient(
        min_intervals={HOST: 0, "other.example.test": 0}, sleep=lambda seconds: None,
        transport=httpx.MockTransport(handler), **options)


def never(request):
    pytest.fail(f"The twin search asked {request.url.host} again")


@pytest.fixture
def recorder(tmp_path):
    notes = []
    keeper = source_answers.Recorder(tmp_path, notes.append)
    keeper.notes = notes
    return keeper


def site(request):
    if request.url.path == "/list":
        return httpx.Response(200, json={"jobs": [f"Hardware Engineer {request.url.params['q']}"]},
                              headers={"X-Site": "fictional"})
    if request.url.path == "/search":
        return httpx.Response(200, text=f"found {request.read().decode()}")
    return httpx.Response(404, text="No such job")


def test_a_twin_search_gets_each_answer_the_first_search_had_without_asking_the_site(recorder):
    first = polite(site, record=recorder)
    listed = first.get(f"https://{HOST}/list", params={"q": "Berlin"})
    posted = first.post(f"https://{HOST}/search", json={"title": "Electronics Engineer"})
    missing = first.get(f"https://{HOST}/gone")
    first.close()

    twin = polite(never, replay=source_answers.Replay(recorder.path))
    again = twin.get(f"https://{HOST}/list", params={"q": "Berlin"})
    assert again.json() == listed.json() == {"jobs": ["Hardware Engineer Berlin"]}
    assert again.headers["X-Site"] == "fictional"
    assert twin.post(f"https://{HOST}/search", json={"title": "Electronics Engineer"}).text \
        == posted.text == 'found {"title":"Electronics Engineer"}'
    gone = twin.get(f"https://{HOST}/gone")
    assert gone.status_code == missing.status_code == 404 and gone.text == "No such job"
    with pytest.raises(httpx.HTTPStatusError):
        gone.raise_for_status()
    assert twin.request_count == {} and twin.replayed_count == {HOST: 3}


def test_a_request_the_first_search_never_sent_goes_to_the_site_as_usual(recorder):
    first = polite(site, record=recorder)
    first.get(f"https://{HOST}/list", params={"q": "Berlin"})
    first.close()
    asked = []

    def live(request):
        asked.append(str(request.url))
        return site(request)

    replay = source_answers.Replay(recorder.path)
    twin = polite(live, replay=replay)
    assert twin.get(f"https://{HOST}/list", params={"q": "Munich"}).json() == {
        "jobs": ["Hardware Engineer Munich"]}
    assert twin.get(f"https://{HOST}/list", params={"q": "Berlin"}).json() == {
        "jobs": ["Hardware Engineer Berlin"]}
    assert asked == [f"https://{HOST}/list?q=Munich"]
    assert twin.request_count == {HOST: 1} and twin.replayed_count == {HOST: 1}
    assert replay.total == 1 and replay.left() == 0


def test_answers_to_a_request_sent_twice_come_back_in_their_order(recorder):
    answers = iter(["first edition", "second edition"])
    first = polite(lambda request: httpx.Response(200, text=next(answers)), record=recorder)
    url = f"https://{HOST}/feed"
    assert [first.get(url, cache=False).text for _ in range(2)] == [
        "first edition", "second edition"]
    first.close()
    later = []

    def live(request):
        later.append(request.url.path)
        return httpx.Response(200, text="third edition")

    twin = polite(live, replay=source_answers.Replay(recorder.path))
    assert [twin.get(url, cache=False).text for _ in range(3)] == [
        "first edition", "second edition", "third edition"]
    assert later == ["/feed"]


def test_keys_in_addresses_and_headers_are_never_written_down(recorder):
    first = polite(lambda request: httpx.Response(200, json={"jobs": []}), record=recorder)
    first.get(f"https://{HOST}/api", params={"app_key": PRIVATE_PART, "what": "engineer"},
              headers={"X-Api-Key": PRIVATE_HEADER})
    first.close()
    saved = recorder.path.read_bytes()
    assert PRIVATE_PART.encode() not in saved and PRIVATE_HEADER.encode() not in saved
    # The same request finds its answer by what it asks, keys included.
    twin = polite(never, replay=source_answers.Replay(recorder.path))
    assert twin.get(f"https://{HOST}/api", params={"app_key": PRIVATE_PART, "what": "engineer"},
                    headers={"X-Api-Key": PRIVATE_HEADER}).json() == {"jobs": []}


def test_a_redirect_keeps_where_it_ended_without_private_parameters(recorder):
    def moved(request):
        if request.url.path == "/job/7":
            return httpx.Response(302, headers={
                "Location": f"https://{HOST}/posting?id=7&session={PRIVATE_PART}"})
        return httpx.Response(200, text="Hardware Engineer, Berlin")

    first = polite(moved, record=recorder)
    assert str(first.get(f"https://{HOST}/job/7").url).startswith(f"https://{HOST}/posting?id=7")
    first.close()
    assert PRIVATE_PART.encode() not in recorder.path.read_bytes()
    again = polite(never, replay=source_answers.Replay(recorder.path)).get(f"https://{HOST}/job/7")
    assert again.text == "Hardware Engineer, Berlin"
    assert again.url == httpx.URL(f"https://{HOST}/posting?id=7&session=-")


def test_a_human_check_and_a_network_failure_come_back_as_they_happened(recorder):
    def guarded(request):
        if request.url.host == HOST:
            return httpx.Response(403, text="Please complete the captcha")
        raise httpx.ConnectError("Fictional connection reset", request=request)

    first = polite(guarded, record=recorder, resolve=lambda host: True)
    with pytest.raises(source_http.Blocked):
        first.get(f"https://{HOST}/list")
    with pytest.raises(httpx.ConnectError):
        first.get("https://other.example.test/list", retry_transport=False)
    first.close()

    twin = polite(never, replay=source_answers.Replay(recorder.path))
    with pytest.raises(source_http.Blocked):
        twin.get(f"https://{HOST}/list")
    with pytest.raises(source_http.Blocked):
        twin.get(f"https://{HOST}/other-page")  # the site isn't asked again in this search
    with pytest.raises(httpx.ConnectError, match="Fictional connection reset"):
        twin.get("https://other.example.test/list", retry_transport=False)


def test_a_replayed_answer_keeps_to_the_sources_the_person_accepted(recorder):
    url = "https://jobboerse.arbeitsagentur.de/list"
    first = polite(lambda request: httpx.Response(200, text="Stellen"), record=recorder,
                   accepted_terms=frozenset({"bundesagentur"}))
    first.get(url)
    first.close()
    twin = polite(never, replay=source_answers.Replay(recorder.path))
    with pytest.raises(source_http.SourceTermsDenied):
        twin.get(url)


def test_cookies_from_a_replayed_answer_go_with_the_requests_sent_after_it(recorder):
    def visit(request):
        return httpx.Response(200, text="Jobs", headers={"Set-Cookie": "visit=fictional; Path=/"})

    first = polite(visit, record=recorder)
    first.get(f"https://{HOST}/start")
    first.close()
    sent = []

    def live(request):
        sent.append(request.headers.get("cookie"))
        return httpx.Response(200, text="Page two")

    twin = polite(live, replay=source_answers.Replay(recorder.path))
    twin.get(f"https://{HOST}/start")
    twin.get(f"https://{HOST}/page-2")
    assert sent == ["visit=fictional"]


def test_a_problem_keeping_answers_never_touches_the_search(tmp_path):
    notes = []
    blocked = tmp_path / "not-a-folder"
    blocked.write_text("a file where the capture folder should be")
    keeper = source_answers.Recorder(blocked, notes.append)
    first = polite(site, record=keeper)
    for town in ("Berlin", "Munich"):
        assert first.get(f"https://{HOST}/list", params={"q": town}).status_code == 200
    assert notes == [source_answers.STOPPED_NOTE]
    assert keeper.kept == 0


def test_a_captured_search_keeps_the_answers_beside_its_events():
    review_capture.arm_next_search()
    notes = []
    capture = review_capture.claim(3, notes.append)
    first = polite(site, record=capture.source_answers())
    first.get(f"https://{HOST}/list", params={"q": "Berlin"})
    first.close()
    assert capture.source_answers() is capture.source_answers()
    path = capture.folder / source_answers.FILENAME
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT host, outcome, status FROM answers").fetchall() == [
            (HOST, "answer", 200)]
    assert notes == []


def test_requests_without_a_capture_or_twin_are_sent_as_before():
    sent = []

    def live(request):
        sent.append(request.url.path)
        return httpx.Response(200, text="ok")

    plain = polite(live)
    plain.get(f"https://{HOST}/one")
    plain.get(f"https://{HOST}/one")  # remembered during the search, as always
    assert sent == ["/one"] and plain.replayed_count == {}
