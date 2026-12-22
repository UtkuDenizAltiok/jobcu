"""Earlier searches' results, picked from a list and shown again (fictional searches)."""

import json

from fastapi.testclient import TestClient

from jobcu import db, jobstore, search
from jobcu.app import create_app

LINK = "https://jobs.example.test/fictional"


def saved(search_id: int, title: str, status: str = "finished") -> dict:
    return {
        "id": search_id, "status": status, "notes": [], "kind": "search",
        "started_at": f"2026-11-0{search_id}T18:00:00+00:00",
        "form": {"posted_within_hours": {1: 72, 2: 48}.get(search_id, 24)},
        "result": {"jobs": {
            "cards": [{"job_id": search_id, "title": title, "score": 80, "is_new": True,
                       "main_link": {"source": "Employer", "url": f"{LINK}/{search_id}"},
                       "also_on": []}],
            "date_unknown": [], "hidden": [], "new_count": 1,
            "counts": {"shown": 1, "left_out": []},
        }},
    }


def test_earlier_searches_are_listed_newest_first_and_open_as_they_finished(monkeypatch):
    searches = [(1, "Power Electronics Engineer", "finished"),
                (2, "Hardware Engineer", "stopped"),
                (3, "Electronics Engineer", "finished")]
    with db.connect() as conn:
        for search_id, _, status in searches:
            hours = {1: 72, 2: 48}.get(search_id, 24)
            conn.execute(
                "INSERT INTO searches (id, started_at, status, form_json) VALUES (?, ?, ?, ?)",
                (search_id, f"2026-11-0{search_id}T18:00:00+00:00", status,
                 json.dumps({"posted_within_hours": hours})))
    for search_id, title, status in searches:
        jobstore.finish_search(search_id, status, json.dumps(saved(search_id, title, status)))
    monkeypatch.setattr(search, "manager", search.SearchManager())
    client = TestClient(create_app(), base_url="http://127.0.0.1:8765")

    listed = client.get("/api/searches").json()["searches"]
    assert [s["id"] for s in listed] == [3, 2, 1]
    assert [s["posted_within_hours"] for s in listed] == [24, 48, 72]
    assert [s["status"] for s in listed] == ["finished", "stopped", "finished"]

    earlier = client.get("/api/search/1").json()["search"]
    assert [c["title"] for c in earlier["result"]["jobs"]["cards"]] == [
        "Power Electronics Engineer"]
    # Corrections and recovery belong to the latest search, whose jobs Jobcu still keeps.
    assert not earlier["can_edit_conditions"] and not earlier["can_resume"]

    latest = client.get("/api/search/3").json()["search"]
    assert latest == client.get("/api/search/current").json()["search"]
    assert client.get("/api/search/99").status_code == 404


def test_a_search_without_kept_results_is_not_listed():
    with db.connect() as conn:
        conn.execute("INSERT INTO searches (id, status, form_json) VALUES (5, 'failed', '{}')")
    assert jobstore.kept_searches() == []
