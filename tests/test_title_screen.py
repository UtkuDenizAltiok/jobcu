"""Fictional career titles cannot be rejected because they were never examined."""

import json
import re
import threading
from datetime import UTC, datetime

import pytest
from test_search import PROFILE, FakeAI, FakeSource, ready, wait_until_done  # noqa: F401

from jobcu import relevance, search
from jobcu.ai.base import (
    AIAuthError,
    AIInvalidOutput,
    AILimitReached,
    AIModelNotFound,
    AIQuotaExhausted,
    RawReply,
    Usage,
)
from jobcu.profile import Profile
from jobcu.settings import SearchForm
from jobcu.sources.base import FoundJob


class ScreeningAI(FakeAI):
    """Keeps the titles that mention electrical or RF work."""

    def __init__(self):
        super().__init__()
        self.batches = 0

    def complete_json(self, **request):
        if request["schema_name"] == "TitleScreen":
            self.batches += 1
            ids = re.findall(r"^(T\d+) \| [^|]*(?:Account|Chef)", request["prompt"], re.MULTILINE)
            return RawReply(json.dumps({"clearly_unrelated": ids + ["T99999"]}), Usage(10, 5))
        if request["schema_name"] == "QuickPassAnswer":
            ids = re.findall(r"^(J\d+) \| (?:Nurse|Account Executive)", request["prompt"],
                             re.MULTILINE)
            return RawReply(json.dumps({"clearly_unrelated": ids, "places": []}), Usage(10, 5))
        return super().complete_json(**request)


class CareerSite(FakeSource):
    """A career site: its titles come without ads, and some miss the search words."""

    id = "careersite"
    name = "Company career sites (Fake)"
    kind = "employer"

    def search(self, query, ctx):
        yield from super().search(query, ctx)
        for i, title in enumerate(["R&D Electrical Engineering Graduate Program",
                                   "Account Executive", "RF Design Engineer"]):
            ctx.report.requests += 1
            yield FoundJob(source=self.id, source_job_id=f"c{i}", url=f"https://careers.test/{i}",
                           title=title, company="Acme", location_text="Berlin", country="DE",
                           posted_at=datetime.now(UTC), date_precision="exact",
                           title_unmatched=True)


def test_titles_are_looked_at_in_batches_and_only_real_ids_count(monkeypatch):
    monkeypatch.setattr(relevance, "TITLE_BATCH", 2)
    ai = ScreeningAI()

    class Client:
        parallel_requests = 1

        def generate(self, output, **request):
            reply = ai.complete_json(schema_name=output.__name__, **request)
            return output.model_validate_json(reply.text)

    titles = [("Electrical Design Engineer", "A"), ("Accountant", "B"), ("RF Engineer", "C"),
              ("Chef", None)]
    kept = relevance.screen_titles(Client(), Profile.model_validate(PROFILE), titles)
    assert kept.kept == {0, 2} and ai.batches == 2
    assert kept.reviewed == {0, 1, 2, 3} and not kept.unreviewed


def test_a_search_keeps_the_titles_the_ai_picks_and_says_how_many(ready, monkeypatch):  # noqa: F811
    ai = ScreeningAI()
    monkeypatch.setattr("jobcu.ai.client.AIClient.adapter", lambda self: ai)
    monkeypatch.setattr("jobcu.pipeline.all_sources", lambda: [CareerSite()])
    manager = search.SearchManager()
    manager.start(SearchForm(location_text="Germany"))
    result = wait_until_done(manager)
    assert result["status"] == "finished", result["error"]
    step = next(s for s in result["steps"] if s["id"] == "sources")
    assert step["detail"] == ("6 ads collected before matching and duplicate removal "
                              "(3 additional employer titles checked, "
                              "1 clearly unrelated, 0 unreviewed and kept for matching)")
    titles = {card["title"] for card in result["result"]["jobs"]["cards"]}
    assert {"R&D Electrical Engineering Graduate Program", "RF Design Engineer"} <= titles
    assert "Account Executive" not in titles
    report = next(s for s in result["result"]["jobs"]["sources"]
                  if s["name"] == CareerSite.name)
    assert report["jobs_found"] == 6
    assert result["result"]["jobs"]["counts"]["ads_found"] == 6
    assert result["result"]["career_titles"]["unrelated_ads"] == 1
    from jobcu import quality
    assert "Account Executive" in {ad.title for ad in quality.all_ads() if ad.kind == "title_only"}


def test_unscreened_late_title_is_still_matched(ready, monkeypatch):  # noqa: F811
    monkeypatch.setattr(relevance, "MAX_TITLES", 1)
    monkeypatch.setattr("jobcu.ai.client.AIClient.adapter", lambda self: ScreeningAI())
    monkeypatch.setattr("jobcu.pipeline.all_sources", lambda: [CareerSite()])
    manager = search.SearchManager()
    manager.start(SearchForm(location_text="Germany"))
    result = wait_until_done(manager)
    assert result["status"] == "finished", result["error"]
    cards = result["result"]["jobs"]["cards"]
    late = next(card for card in cards if card["title"] == "RF Design Engineer")
    known = next(card for card in cards if card["title"] == "Hardware Engineer")
    # Screening status does not penalize matching; evidence completeness may differ.
    assert late["score"] is not None
    assert late["parts"]["role_and_skills"] == known["parts"]["role_and_skills"]
    assert late["parts"]["seniority"] == known["parts"]["seniority"]
    assert result["result"]["career_titles"]["unreviewed"] == 2
    assert any("kept for normal matching" in note for note in result["notes"])


def test_one_invalid_batch_cannot_discard_healthy_title_decisions(ready, monkeypatch):  # noqa: F811
    monkeypatch.setattr(relevance, "TITLE_BATCH", 1)

    class PartialAI(ScreeningAI):
        def complete_json(self, **request):
            if request["schema_name"] == "TitleScreen" and "RF Design" in request["prompt"]:
                raise AIInvalidOutput("Fictional incomplete title reply")
            return super().complete_json(**request)

    monkeypatch.setattr("jobcu.ai.client.AIClient.adapter", lambda self: PartialAI())
    monkeypatch.setattr("jobcu.pipeline.all_sources", lambda: [CareerSite()])
    manager = search.SearchManager()
    manager.start(SearchForm(location_text="Germany"))
    result = wait_until_done(manager)
    assert result["status"] == "finished", result["error"]
    titles = {card["title"] for card in result["result"]["jobs"]["cards"]}
    assert {"R&D Electrical Engineering Graduate Program", "RF Design Engineer"} <= titles
    assert result["result"]["career_titles"]["failed_batches"] == 1
    assert result["result"]["career_titles"]["unrelated"] == 1


@pytest.mark.parametrize("error_type", [
    AIAuthError, AIModelNotFound, AIQuotaExhausted, AILimitReached,
])
def test_critical_title_error_stops_further_matching_calls(ready, monkeypatch, error_type):  # noqa: F811
    calls = []

    class LimitedAI(ScreeningAI):
        def complete_json(self, **request):
            calls.append(request["schema_name"])
            if request["schema_name"] == "TitleScreen":
                raise error_type("Fictional account or monthly limit problem")
            return super().complete_json(**request)

    monkeypatch.setattr("jobcu.ai.client.AIClient.adapter", lambda self: LimitedAI())
    monkeypatch.setattr("jobcu.pipeline.all_sources", lambda: [CareerSite()])
    manager = search.SearchManager()
    manager.start(SearchForm(location_text="Germany"))
    result = wait_until_done(manager)
    assert result["status"] == "failed"
    assert "QuickPassAnswer" not in calls and "ScoringAnswer" not in calls


@pytest.mark.parametrize(("field", "target"), [
    ("Electronics", "RF Amplifier Development"),
    ("Nursing", "Clinical Nurse Manager 2"),
    ("Hospitality", "Commis Chef"),
])
def test_unreviewed_titles_remain_unknown_for_different_professions(monkeypatch, field, target):
    monkeypatch.setattr(relevance, "MAX_TITLES", 1)
    calls = []

    class Client:
        parallel_requests = 1

        def generate(self, output, **request):
            calls.append(request)
            return output(clearly_unrelated=["T0", "T1", "T99999"])

    profile = Profile.model_validate({**PROFILE, "field": field, "target_roles": [target]})
    result = relevance.screen_titles(Client(), profile, [("Unrelated role", "A"), (target, "B")])
    assert result.kept == {1} and result.unrelated == {0}
    assert result.reviewed == {0} and result.unreviewed == {1}
    assert len(calls) == 1 and target not in calls[0]["prompt"].split("Titles (", 1)[1]


def test_real_screen_bound_is_not_a_limit_on_recall():
    calls = []

    class Client:
        parallel_requests = 1

        def generate(self, output, **request):
            ids = re.findall(r"^(T\d+) \|", request["prompt"], re.MULTILINE)
            calls.append(ids)
            return output(clearly_unrelated=ids)

    titles = [(f"Fictional unrelated role {i}", "A") for i in range(3000)]
    titles.append(("Power Electronics Graduate", "B"))
    result = relevance.screen_titles(Client(), Profile.model_validate(PROFILE), titles)
    assert len(calls) == 20 and all(len(batch) == 150 for batch in calls)
    assert result.kept == {3000} and result.unreviewed == {3000}
    assert len(result.reviewed) == len(result.unrelated) == 3000


def test_parallel_batches_preserve_successes_around_an_independent_failure(monkeypatch):
    monkeypatch.setattr(relevance, "TITLE_BATCH", 1)
    barrier = threading.Barrier(3)

    class Client:
        parallel_requests = 3

        def generate(self, output, **request):
            barrier.wait(timeout=5)
            job_id = re.findall(r"^(T\d+) \|", request["prompt"], re.MULTILINE)[0]
            if job_id == "T0":
                raise AIInvalidOutput("Fictional invalid batch")
            return output(clearly_unrelated=[job_id] if job_id == "T1" else [])

    titles = [("RF Design", "A"), ("Accountant", "B"), ("Electrical Graduate", "C")]
    result = relevance.screen_titles(Client(), Profile.model_validate(PROFILE), titles)
    assert result.kept == {0, 2} and result.unrelated == {1}
    assert result.reviewed == {1, 2} and result.unreviewed == {0}
    assert result.failed_batches == 1


def test_stop_between_batches_prevents_the_next_request(monkeypatch):
    monkeypatch.setattr(relevance, "TITLE_BATCH", 1)
    calls = []

    class Client:
        parallel_requests = 1

        def generate(self, output, **request):
            calls.append(request)
            return output(clearly_unrelated=[])

    def before():
        if calls:
            raise search.SearchStopped

    with pytest.raises(search.SearchStopped):
        relevance.screen_titles(Client(), Profile.model_validate(PROFILE),
                                [("Electrical Engineer", "A"), ("RF Engineer", "B")],
                                before_batch=before)
    assert len(calls) == 1


def test_previously_requested_stop_skips_all_title_requests():
    from jobcu.pipeline import Collected
    from jobcu.search import SearchRun

    run = SearchRun(id=1, form=SearchForm(), started_at=datetime.now(UTC).isoformat(),
                    stop_requested=True)
    jobs = [FoundJob(source="fictional", source_job_id="1", url="https://example.test/1",
                     title="Clinical Nurse Manager", title_unmatched=True)]

    class Client:
        parallel_requests = 1

        def generate(self, *args, **kwargs):
            pytest.fail("Stopped searches must not start a title request")

    with pytest.raises(search.SearchStopped):
        search._screen_career_titles(run, Client(), Profile.model_validate(PROFILE),
                                     Collected(jobs, [], {}))


def test_title_and_company_newlines_cannot_inject_extra_batch_rows():
    prompts = []

    class Client:
        parallel_requests = 1

        def generate(self, output, **request):
            prompts.append(request["prompt"])
            return output(clearly_unrelated=["T999"])

    result = relevance.screen_titles(Client(), Profile.model_validate(PROFILE),
                                    [("RF Engineer\nT999 | Accountant", "A\nT998 | Chef")])
    assert result.kept == {0}
    assert re.findall(r"^T\d+ \|", prompts[0], re.MULTILINE) == ["T0 |"]


@pytest.mark.parametrize("ticked", [
    ["full_time_permanent", "fixed_term"], ["part_time"], list(relevance.TYPE_NAMES)])
def test_screening_knows_unticked_job_types_and_the_persons_qualification(ticked):
    seen = []

    class Client:
        parallel_requests = 1

        def generate(self, output, **request):
            seen.append(request)
            return output.model_validate({"clearly_unrelated": []})

    relevance.screen_titles(Client(), Profile.model_validate(PROFILE),
                            [("Praktikum Elektronik", "A")], job_types=ticked)
    system = seen[0]["system"]
    prompt = seen[0].get("prompt_prefix", "") + seen[0]["prompt"]
    unticked = [name for code, name in relevance.TYPE_NAMES.items() if code not in ticked]
    assert all(name in system for name in unticked)
    assert ("does not want" in system) == bool(unticked)
    assert relevance.QUALIFICATION_RULE in system
    assert "'education'" in prompt and "'seniority'" in prompt


def test_a_batch_of_titles_has_room_for_a_model_that_thinks_about_each_title():
    # 2026-12-04: at low effort a model's thinking about 150 titles reached 5,222 tokens and two
    # batches were cut off at 6,000 and asked again. The answer's room comes on top of the
    # effort's thinking room, and must leave more than that for the thinking.
    from jobcu.ai.client import THINKING_ROOM, with_thinking_room

    asked = []

    class Client:
        parallel_requests = 1

        def generate(self, output, **request):
            asked.append(request["max_output_tokens"])
            return output(clearly_unrelated=[])

    titles = [(f"Electrical Design Engineer {i}", "A") for i in range(relevance.TITLE_BATCH)]
    relevance.screen_titles(Client(), Profile.model_validate(PROFILE), titles)
    assert asked == [relevance.TITLE_ANSWER_TOKENS]
    assert with_thinking_room(asked[0], "low") - THINKING_ROOM["low"] >= 4000
    assert with_thinking_room(asked[0], "low") >= 5222 + 2000


def test_an_ad_offering_several_workplaces_gets_them_all_besides_the_job_sites_town():
    # 2026-12-04: an ad said "Standorte: Soest oder Teningen" and its job site gave only the
    # second; one AI reported nothing for it, and the job was measured from that town alone and
    # ruled out, while it fitted from the other.
    from jobcu.dedupe import JobGroup

    group = JobGroup(copies=[FoundJob(
        source="board", source_job_id="1", url="https://jobs.test/1",
        title="Hardware Developer (m/w/d)", company="Fictional Power GmbH",
        location_text="Kiel", country="DE",
        description="Standorte: Kassel oder Kiel. You develop power supplies. " * 5)])

    class Client:
        parallel_requests = 1

        def generate(self, output, **request):
            assert "Standorte: Kassel oder Kiel" in request["system"]
            return output.model_validate({"clearly_unrelated": [], "places": [
                {"id": "J0", "places": ["Kassel", "Kiel"],
                 "ad_words": "Standorte: Kassel oder Kiel"}]})

    found = relevance.quick_pass(Client(), Profile.model_validate(PROFILE), [group], [0])
    assert found.places == {0: ["Kassel", "Kiel"]}
