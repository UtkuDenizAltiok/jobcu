"""The demo (tools/demo.py) runs a complete search with made-up data and no requests, so a
newcomer's first look and the documentation's screenshots keep working as Jobcu changes."""

import importlib.util
from pathlib import Path

import httpx
import httpx2

from jobcu import pipeline, search
from jobcu.ai import client

ROOT = Path(__file__).resolve().parent.parent


def load_demo():
    spec = importlib.util.spec_from_file_location("demo", ROOT / "tools" / "demo.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_demo_runs_a_whole_search_with_made_up_data_and_no_requests(tmp_path, monkeypatch):
    # The demo replaces these for its own process; the test puts them back afterwards.
    for owner, name in ((client.AIClient, "adapter"), (pipeline, "all_sources"),
                        (search, "_find_employers"), (httpx.Client, "send"),
                        (httpx2.Client, "send")):
        monkeypatch.setattr(owner, name, getattr(owner, name))
    demo = load_demo()
    demo.use_folder(tmp_path / "demo")
    demo.prepare()
    result = demo.run_search()
    assert result["status"] == "finished", result.get("error")
    jobs = result["result"]["jobs"]
    cards = jobs["cards"]
    # Every made-up ad the AI keeps becomes a card, best first; the two titles its first look
    # drops don't, and the ad on two sites is one card with both links.
    assert [card["company"] for card in cards[:2]] == ["Nordlicht Energie GmbH",
                                                       "Spreeblick Mobility GmbH"]
    assert len(cards) == 7 and jobs["counts"]["unrelated"] == 2
    assert cards[0]["also_on"] and cards[0]["score"] > cards[-1]["score"]
    steps = {step["id"]: step["status"] for step in result["steps"]}
    assert steps["employers"] == steps["scoring"] == "done"


def test_the_demo_refuses_a_folder_that_holds_something_else(tmp_path):
    demo = load_demo()
    folder = tmp_path / "someone's"
    folder.mkdir()
    (folder / "settings.json").write_text("{}", encoding="utf-8")
    try:
        demo.use_folder(folder)
    except SystemExit as stop:
        assert "isn't empty" in str(stop)
    else:
        raise AssertionError("the demo took a folder that holds something else")
    assert (folder / "settings.json").exists()
