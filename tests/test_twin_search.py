"""tools/twin_search.py with fictional data folders: what a twin gets, when a search can be run
again in it, and the comparison of the two results."""

import importlib.util
import json
from pathlib import Path

import pytest
from conftest import FAKE_CV_LINES, make_pdf

from jobcu import db, documents, jobstore, paths, review_capture, source_answers
from jobcu.ai import chatgpt_account
from jobcu.keystore import KeyStore
from jobcu.settings import SearchForm, Settings, load_settings, save_settings

spec = importlib.util.spec_from_file_location(
    "twin_search", Path(__file__).resolve().parent.parent / "tools" / "twin_search.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

FORM = SearchForm(location_text="Berlin", posted_within_hours=24)
STARTED = "2026-12-03T08:00:00+00:00"


def saved_search(status="finished", cards=(), extra=None) -> int:
    """A search saved like Jobcu saves one, in the current data folder."""
    with db.connect() as conn:
        search_id = conn.execute("INSERT INTO searches (status, form_json) VALUES ('running', ?)",
                                 (FORM.model_dump_json(),)).lastrowid
    snapshot = {"id": search_id, "started_at": STARTED, "status": status, "form": FORM.model_dump(),
                "steps": [{"id": "scoring", "label": "Scoring jobs", "status": "done",
                           "detail": f"{len(cards)} jobs scored", "elapsed_seconds": 120.0}],
                "result": {"search_words": [{"language": "en", "text": "Hardware Engineer",
                                             "kind": "job_title"}],
                           "jobs": {"cards": list(cards), "counts": {"shown": len(cards)},
                                    **(extra or {})}}}
    jobstore.finish_search(search_id, status, json.dumps(snapshot))
    return search_id


@pytest.fixture
def first(temporary_data_dir, monkeypatch):
    """The person's data folder, with a key of each kind, a ChatGPT sign-in and other private
    things the twin must never get."""
    documents.save_upload("cv", "cv.pdf", make_pdf(FAKE_CV_LINES))
    settings = Settings()
    settings.ai.provider, settings.ai.model = "gemini", "fictional-model"
    save_settings(settings)
    keys = KeyStore()
    keys.set("ai_gemini", "fictional-gemini-key")
    keys.set("google_maps", "fictional-maps-key")
    keys.set("jsearch_api_key", "fictional-jobs-key")
    saved_search()
    folder = paths.ensure_data_dir()
    (folder / chatgpt_account.FILENAME).write_text("{}", encoding="utf-8")
    (folder / "logs").mkdir()
    (folder / "logs" / "jobcu.log").write_text("fictional log", encoding="utf-8")
    review_capture.arm_next_search()
    return folder


def test_a_twin_gets_what_a_search_needs_and_nothing_private(first, tmp_path):
    twin = tmp_path / "twin"
    notes = tool.prepare(first, twin)
    assert sorted(path.name for path in twin.iterdir()) == [
        "documents", "jobcu.db", "keys.json", "settings.json"]
    assert sorted(KeyStore(twin).names()) == ["google_maps", "jsearch_api_key"]
    assert load_settings(twin).ai.provider == "gemini"  # until the person chooses the twin's
    assert any("Choose the twin's AI setup" in note for note in notes)
    with db.connect(twin) as conn:
        assert conn.execute("SELECT COUNT(*) FROM searches").fetchone()[0] == 1
    assert (twin / "documents").is_dir() and any((twin / "documents").iterdir())


def test_a_twin_prepared_again_keeps_its_own_ai_setup_sign_in_and_keys(first, tmp_path):
    twin = tmp_path / "twin"
    tool.prepare(first, twin)
    own = load_settings(twin)
    own.ai.provider, own.ai.model = "chatgpt", "fictional-plan-model"
    save_settings(own, twin)
    KeyStore(twin).set("ai_openrouter", "fictional-twin-key")
    (twin / chatgpt_account.FILENAME).write_text('{"twin": true}', encoding="utf-8")
    KeyStore(first).set("google_maps", "fictional-newer-maps-key")
    saved_search()

    notes = tool.prepare(first, twin)
    assert load_settings(twin).ai.provider == "chatgpt"
    assert "fictional-plan-model" in notes[0]
    assert KeyStore(twin).get("ai_openrouter") == "fictional-twin-key"
    assert KeyStore(twin).get("ai_gemini") is None
    assert KeyStore(twin).get("google_maps") == "fictional-newer-maps-key"
    assert (twin / chatgpt_account.FILENAME).read_text(encoding="utf-8") == '{"twin": true}'
    with db.connect(twin) as conn:
        assert conn.execute("SELECT COUNT(*) FROM searches").fetchone()[0] == 2


def test_a_twin_is_never_made_inside_the_data_folder_or_during_a_search(first, tmp_path):
    with pytest.raises(SystemExit, match="apart from the data folder"):
        tool.prepare(first, first / "twin")
    with db.connect() as conn:
        conn.execute("INSERT INTO searches (status, form_json) VALUES ('running', '{}')")
    with pytest.raises(SystemExit, match="A search is running"):
        tool.prepare(first, tmp_path / "twin")


def test_a_search_is_rerun_only_with_its_kept_answers_in_a_twin_copied_right_before_it(
        first, tmp_path):
    twin = tmp_path / "twin"
    tool.prepare(first, twin)  # after search 1, before search 2
    search_id = saved_search()
    with pytest.raises(SystemExit, match="no capture with the job sites' answers"):
        tool.first_search(first, search_id)
    capture = review_capture.claim(search_id, lambda note: None)
    capture.source_answers()._keep("fictional-request", "https://jobs.example.test/list",
                                   "answer", lambda: {"status": 200, "body": b""})
    form, started, answers = tool.first_search(first, search_id)
    assert form == FORM and started.isoformat() == STARTED
    assert answers == capture.folder / source_answers.FILENAME
    tool.check_twin(twin, search_id)
    with pytest.raises(SystemExit, match="copied after search 1, not right before search 3"):
        tool.check_twin(twin, search_id + 1)
    tool._remember_rerun(twin, search_id, 2)
    with pytest.raises(SystemExit, match="rerun search 2 already"):
        tool.check_twin(twin, search_id)


def card(title, score, url, **more):
    return {"title": title, "company": "Fictional GmbH", "location": "Berlin", "score": score,
            "main_link": {"url": url, "source": "fake", "direct": True}, "also_on": [], **more}


def test_the_comparison_pairs_jobs_by_their_links_and_says_what_the_other_made_of_the_rest(
        first, tmp_path, monkeypatch):
    twin = tmp_path / "twin"
    tool.prepare(first, twin)
    search_id = saved_search(cards=[
        card("Hardware Engineer", 82, "https://jobs.example.test/1"),
        card("Power Electronics Engineer", 75, "https://jobs.example.test/2"),
        card("Test Engineer", 60, "https://jobs.example.test/3"),
    ])
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(twin))
    twin_id = saved_search(cards=[
        card("Hardware Engineer", 78, "https://jobs.example.test/1"),
        card("Power Electronics Engineer", 79, "https://jobs.example.test/2"),
        card("Embedded Engineer", 70, "https://jobs.example.test/4"),
    ], extra={"ruled_out_by_conditions": [card("Test Engineer", 58, "https://jobs.example.test/3")]})

    report = tool.compare(first, search_id, twin, twin_id)
    assert "both 2, only the first 1, only the twin 1" in report
    assert "the twin's minus the first's +0.0 on average, 4.0 apart, 2 of 2 within 5" in report
    assert "| 82 | 78 | Hardware Engineer | Fictional GmbH | Berlin |" in report
    assert ("| 60 | Test Engineer | Fictional GmbH | Berlin | ruled out by a condition about "
            "places (score 58) |") in report
    assert "| 70 | Embedded Engineer | Fictional GmbH | Berlin | not among the cards" in report


def test_a_captured_search_reruns_in_its_twin_and_the_two_are_compared(
        temporary_data_dir, monkeypatch, tmp_path):
    import functools
    from datetime import UTC, datetime

    import httpx
    from test_search import FakeAI, FakeSource, wait_until_done

    from jobcu import pipeline, search
    from jobcu.ai.client import CheckResult
    from jobcu.sources import http as source_http
    from jobcu.sources.base import FoundJob

    class PageSource(FakeSource):
        def search(self, query, ctx):
            page = ctx.http.get("https://jobs.example.test/list", params={"what": "engineer"})
            for key, title in enumerate(page.json()["titles"]):
                ctx.report.requests += 1
                yield FoundJob(source="fake", source_job_id=str(key), title=title,
                               url=f"https://jobs.example.test/{key}", company=f"Company {key}",
                               location_text="Berlin", country="DE", posted_at=datetime.now(UTC),
                               date_precision="exact", description="Short")

    sites = {"answer": lambda request: httpx.Response(
        200, json={"titles": ["Hardware Engineer", "Electronics Engineer"]})}
    monkeypatch.setattr(pipeline, "all_sources", lambda: [PageSource()])
    monkeypatch.setattr(search, "PoliteClient", functools.partial(
        source_http.PoliteClient, min_intervals={"jobs.example.test": 0},
        sleep=lambda seconds: None,
        transport=httpx.MockTransport(lambda request: sites["answer"](request))))
    monkeypatch.setattr("jobcu.ai.client.AIClient.adapter", lambda self: FakeAI())
    monkeypatch.setattr("jobcu.ai.client.check_setup",
                        lambda settings, **options: CheckResult(True, "Fictional AI answers"))
    documents.save_upload("cv", "cv.pdf", make_pdf(FAKE_CV_LINES))
    documents.save_upload("cover_letter", "letter.txt", b"I enjoy hardware design work. " * 5)
    settings = Settings()
    settings.ai.provider, settings.ai.model = "gemini", "model-a"
    save_settings(settings)
    with db.connect():
        pass  # Jobcu's database, as after its first start
    first, twin = paths.ensure_data_dir(), tmp_path / "twin"
    tool.prepare(first, twin)
    own = load_settings(twin)
    own.ai.model = "model-b"
    save_settings(own, twin)

    review_capture.arm_next_search()
    manager = search.SearchManager()
    monkeypatch.setattr(search, "manager", manager)
    started = manager.start(FORM)
    assert wait_until_done(manager)["status"] == "finished"

    def never(request):
        pytest.fail("The twin asked the job site again")

    sites["answer"] = never
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(twin))
    run = tool.rerun(first, twin, started.id)
    done = wait_until_done(search.manager)
    assert done["status"] == "finished", done["error"]
    assert run.started_at == started.started_at and run.replay.left() == 0
    assert tool._reruns(twin) == {str(started.id): run.id}
    assert len(list((twin / "review-captures").glob(f"search-{run.id}-*"))) == 1
    with pytest.raises(SystemExit, match="rerun search 1 already"):
        tool.rerun(first, twin, started.id)

    report = tool.compare(first, started.id, twin, run.id)
    shown = len(done["result"]["jobs"]["cards"])
    assert f"both {shown}, only the first 0, only the twin 0" in report
