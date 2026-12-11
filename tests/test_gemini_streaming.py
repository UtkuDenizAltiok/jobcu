"""Real SDK/SSE serialization with fictional data and no network or provider calls."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from google import genai
from google.genai import types
from pydantic import BaseModel

from jobcu.ai.base import AIConnectionError, AIOutputTruncated, AIRefused, AIUnavailable, Usage
from jobcu.ai.client import AIClient
from jobcu.ai.gemini_adapter import GeminiAdapter
from jobcu.ai.usage import UsageLog
from jobcu.settings import Settings


class Events(httpx.SyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks
        self.closed = False

    def __iter__(self):
        for chunk in self.chunks:
            if isinstance(chunk, Exception):
                raise chunk
            yield ("data: " + json.dumps(chunk) + "\n\n").encode("utf-8")

    def close(self):
        self.closed = True


@pytest.fixture
def service():
    clients = []

    def make(*attempts):
        streams = [None if isinstance(chunks, Exception) else Events(chunks) for chunks in attempts]
        requests = []

        def handle(request):
            requests.append({"path": request.url.path, "body": json.loads(request.content)})
            assert request.url.path.endswith(":streamGenerateContent")
            if isinstance(attempts[len(requests) - 1], Exception):
                raise attempts[len(requests) - 1]
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                                  stream=streams[len(requests) - 1])

        adapter = GeminiAdapter("fictional-key")
        client = genai.Client(api_key="fictional-key", http_options=types.HttpOptions(
            client_args={"transport": httpx.MockTransport(handle),
                         "event_hooks": {"response": [adapter._capture_response]}},
            retry_options=types.HttpRetryOptions(attempts=1)))
        clients.append(client)
        adapter._genai_client = client
        return adapter, requests, streams

    yield make
    for client in clients:
        client.close()


def chunk(text=None, *, finish=None, grounding=None, thought=False, usage=None):
    candidate = {}
    if text is not None:
        candidate["content"] = {"parts": [{"text": text, "thought": thought}], "role": "model"}
    if finish:
        candidate["finishReason"] = finish
    if grounding:
        candidate["groundingMetadata"] = grounding
    response = {"candidates": [candidate]} if candidate else {}
    if usage:
        response["usageMetadata"] = usage
    return response


def generate(adapter):
    return adapter.complete_json(model="fictional-model", system="Compare the stated evidence",
                                 prompt="Fictional documents and ad", schema={"type": "object"},
                                 schema_name="Fit", effort="medium", max_output_tokens=16000)


def research(adapter):
    return adapter.research(model="fictional-model", system="Find original evidence",
                            prompt="Fictional ad", max_searches=4, max_output_tokens=6000,
                            effort="medium")


@pytest.mark.parametrize("profession", ["nurse", "teacher", "electronics engineer"])
def test_fragmented_json_keeps_full_evidence_medium_and_final_usage(service, profession):
    text = json.dumps({"profession": profession, "requirement": "registration unknown",
                       "town": "München"}, ensure_ascii=False)
    adapter, requests, streams = service([
        chunk("internal reasoning", thought=True),
        chunk(text[:15], usage={"promptTokenCount": 100, "candidatesTokenCount": 2}),
        chunk(text[15:]), chunk(finish="STOP"),
        chunk(usage={"promptTokenCount": 100, "candidatesTokenCount": 30,
                     "thoughtsTokenCount": 50, "cachedContentTokenCount": 10}),
    ])
    reply = generate(adapter)
    assert reply.text == text
    assert reply.usage == Usage(100, 80, 10, 50)
    assert len(requests) == 1 and streams[0].closed
    config = requests[0]["body"]["generationConfig"]
    assert config["responseMimeType"] == "application/json"
    assert config["responseJsonSchema"] == {"type": "object"}
    thinking = config["thinkingConfig"]
    assert thinking.get("thinkingLevel", thinking.get("thinking_level")) == "MEDIUM"
    assert config["maxOutputTokens"] == 16000
    assert "tools" not in requests[0]["body"]


def test_research_retains_late_sources_unique_queries_and_cumulative_usage(service):
    first = {"webSearchQueries": ["fictional qualification"], "groundingChunks": [
        {"web": {"uri": "https://example.org/ad", "title": "Original ad"}}]}
    final = {"webSearchQueries": ["fictional qualification", "fictional qualification",
                                  "fictional town"], "groundingChunks": [
        {"web": {"uri": "https://example.org/ad", "title": "Original ad"}},
        {"web": {"uri": "https://example.org/town", "title": "Town"}}]}
    adapter, requests, streams = service([
        chunk("JOB J0\n", grounding=first, usage={"promptTokenCount": 100}),
        chunk("Registration required; town unknown.", grounding=final, finish="STOP",
              usage={"promptTokenCount": 100, "candidatesTokenCount": 20,
                     "thoughtsTokenCount": 40}),
        chunk(usage={"promptTokenCount": 100, "candidatesTokenCount": 20,
                     "thoughtsTokenCount": 40}),
    ])
    reply = research(adapter)
    assert reply.text == "JOB J0\nRegistration required; town unknown."
    assert [source.url for source in reply.sources] == [
        "https://example.org/ad", "https://example.org/town"]
    assert reply.usage == Usage(100, 60, reasoning_tokens=40, web_searches=2)
    body = requests[0]["body"]
    assert body["tools"] == [{"googleSearch": {}}]
    thinking = body["generationConfig"]["thinkingConfig"]
    assert thinking.get("thinkingLevel", thinking.get("thinking_level")) == "MEDIUM"
    assert streams[0].closed


def test_source_passages_survive_late_metadata_and_utf8_stream_boundaries(service):
    words = "München's fictional library is open."
    first = {"groundingChunks": [
        {"web": {"uri": "https://example.test/opaque-a", "title": "example.test"}}]}
    grounding = {"webSearchQueries": ["fictional library"], "groundingChunks": [
        {"web": {"uri": "https://example.test/opaque-b", "title": "example.test"}}],
        "groundingSupports": [
            {"segment": {"text": words}, "groundingChunkIndices": [1]},
            {"segment": {"text": words}, "groundingChunkIndices": [-1, 99]},
            {"segment": {"text": "Not in the notes"}, "groundingChunkIndices": [0]},
            {"segment": {"text": "private thought"}, "groundingChunkIndices": [0]},
            {"segment": {"text": "Repeated."}, "groundingChunkIndices": [0]}]}
    adapter, requests, _ = service([
        chunk("private thought", thought=True), chunk(words[:3], grounding=first), chunk(words[3:]),
        chunk(" Repeated. Repeated."), chunk(finish="STOP", grounding=grounding,
            usage={"promptTokenCount": 10, "candidatesTokenCount": 20})])
    reply = research(adapter)
    assert [(c.text, c.url) for c in reply.citations] == [
        (words, "https://example.test/opaque-b")]
    assert len(requests) == 1  # provenance recovery needs no extra AI dispatch


@pytest.mark.parametrize("model,searches", [("gemini-2.5-fictional", 1),
                                            ("gemini-3-fictional", 2)])
def test_grounding_billing_unit_matches_model_generation_and_ignores_empty_queries(
        service, model, searches):
    adapter, _, _ = service([chunk("Fictional answer", finish="STOP", grounding={
        "webSearchQueries": ["", " ", "fictional city", "fictional city", "fictional service"],
    }, usage={"promptTokenCount": 10, "candidatesTokenCount": 5})])
    reply = adapter.research(model=model, system="Fictional source check", prompt="City service",
                             max_searches=4, max_output_tokens=6000, effort="medium")
    assert reply.usage.web_searches == searches


@pytest.mark.parametrize("call", [generate, research])
@pytest.mark.parametrize("finish,error", [
    ("MAX_TOKENS", AIOutputTruncated), ("SAFETY", AIRefused), ("OTHER", AIRefused)])
def test_failed_terminal_status_never_returns_partial_evidence(service, call, finish, error):
    adapter, _, streams = service([chunk('{"ok": true}'), chunk(finish=finish)])
    with pytest.raises(error):
        call(adapter)
    assert streams[0].closed


@pytest.mark.parametrize("call", [generate, research])
@pytest.mark.parametrize("chunks", [[], [chunk('{"ok": true}')]])
def test_silent_eof_is_not_a_complete_answer_even_when_text_looks_valid(service, call, chunks):
    adapter, _, streams = service(chunks)
    with pytest.raises(AIUnavailable):
        call(adapter)
    assert streams[0].closed


@pytest.mark.parametrize("research_path", [False, True])
@pytest.mark.parametrize("partial", [False, True])
def test_legacy_eof_stops_paid_repetition_through_the_shared_client(
    service, research_path, partial
):
    class Answer(BaseModel):
        ok: bool

    first = [chunk('{"ok":true}')] if partial else []
    adapter, requests, streams = service(first, [chunk('{"ok":true}', finish="STOP")])
    settings = Settings()
    settings.ai.provider, settings.ai.model = "gemini", "fictional-model"
    ledger, waits = UsageLog(), []
    client = AIClient(settings, adapter=adapter, usage_log=ledger, sleep=waits.append)

    def ask():
        if research_path:
            return client.research(step="location_research", system="Check original evidence",
                                   prompt="Fictional library hours")
        return client.generate(Answer, step="scoring", system="Use stated evidence",
                               prompt="Fictional teacher and job")

    for _ in range(2):
        with pytest.raises(AIConnectionError) as caught:
            ask()
        assert caught.value.request_sent is True
    assert len(requests) == 1 and streams[0].closed and not waits
    assert ledger.this_month()[0].usage.unreported_requests == 1


@pytest.mark.parametrize("call", [generate, research])
def test_disconnection_is_distinct_from_provider_credit_or_service_response(service, call):
    adapter, _, streams = service([
        httpx.RemoteProtocolError("Server disconnected without sending a response.")])
    with pytest.raises(AIConnectionError, match="connection.*interrupted"):
        call(adapter)
    assert streams[0].closed


@pytest.mark.parametrize("headers_received", [False, True])
def test_connection_diagnostics_distinguish_headers_from_body_without_private_text(
        service, caplog, headers_received):
    failure = httpx.RemoteProtocolError("PRIVATE_DIAGNOSTIC_TEXT")
    attempt = [chunk("PRIVATE_PARTIAL_TEXT"), failure] if headers_received else failure
    adapter, _, _ = service(attempt)
    with caplog.at_level("INFO", logger="jobcu.ai.gemini_adapter"):
        with pytest.raises(AIConnectionError):
            generate(adapter)
    assert f"headers_received={headers_received}" in caplog.text
    assert f"chunks_received={int(headers_received)}" in caplog.text
    assert "completion_received=False" in caplog.text
    assert "RemoteProtocolError" in caplog.text
    assert "PRIVATE_" not in caplog.text


@pytest.mark.parametrize("call", [generate, research])
def test_blocked_prompt_closes_stream_without_using_later_text(service, call):
    adapter, _, streams = service([
        {"promptFeedback": {"blockReason": "SAFETY"}},
        chunk('{"ok": true}', finish="STOP"),
    ])
    with pytest.raises(AIRefused):
        call(adapter)
    assert streams[0].closed


class Fit(BaseModel):
    requirement: str


@pytest.mark.parametrize("interruption", [
    httpx.RemoteProtocolError("fictional connection interruption"),
    {"error": {"code": 503, "message": "fictional service unavailable", "status": "UNAVAILABLE"}},
])
def test_interrupted_or_unavailable_request_retries_a_fresh_complete_answer(service, interruption):
    adapter, requests, streams = service(
        [chunk('{"requirement":"met"}', usage={"promptTokenCount": 900}),
         interruption],
        [chunk('{"requirement":"unknown"}', finish="STOP",
               usage={"promptTokenCount": 100, "candidatesTokenCount": 20})],
    )
    settings = Settings()
    settings.ai.provider, settings.ai.model = "gemini", "fictional-model"
    waits = []
    client = AIClient(settings, adapter=adapter, sleep=waits.append)
    if isinstance(interruption, httpx.RemoteProtocolError):
        with pytest.raises(AIConnectionError):
            client.generate(Fit, step="scoring", system="Fictional nurse",
                            prompt="Registration evidence missing")
        assert len(requests) == 1 and waits == []
        assert streams[0].closed and not streams[1].closed
        return
    answer = client.generate(Fit, step="scoring", system="Fictional nurse",
                             prompt="Registration evidence missing")
    assert answer.requirement == "unknown"
    assert len(requests) == 2 and len(waits) == 1
    assert all(stream.closed for stream in streams)
    assert requests[0]["body"] == requests[1]["body"]


def test_closing_failed_stream_does_not_interrupt_another_request():
    together = threading.Barrier(2)
    failed_closed = threading.Event()

    class ConcurrentEvents(Events):
        def __iter__(self):
            together.wait(timeout=5)
            if self.chunks[0]["candidates"][0]["finishReason"] == "STOP":
                assert failed_closed.wait(timeout=5)
                assert not self.closed
            yield from super().__iter__()

        def close(self):
            super().close()
            if self.chunks[0]["candidates"][0]["finishReason"] == "MAX_TOKENS":
                failed_closed.set()

    bad = ConcurrentEvents([chunk("partial", finish="MAX_TOKENS")])
    good = ConcurrentEvents([chunk('{"requirement":"unknown"}', finish="STOP")])
    adapter = GeminiAdapter("fictional-key")

    def handle(request):
        prompt = json.loads(request.content)["contents"][0]["parts"][0]["text"]
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                              stream=bad if prompt == "bad" else good)

    with genai.Client(api_key="fictional-key", http_options=types.HttpOptions(client_args={
            "transport": httpx.MockTransport(handle),
            "event_hooks": {"response": [adapter._capture_response]}})) as sdk:
        adapter._genai_client = sdk

        def ask(prompt):
            return adapter.complete_json(model="fictional-model", system="Fictional teacher",
                                         prompt=prompt, schema={"type": "object"},
                                         schema_name="Fit", effort="medium", max_output_tokens=500)

        with ThreadPoolExecutor(max_workers=2) as pool:
            bad_result, good_result = pool.submit(ask, "bad"), pool.submit(ask, "good")
            with pytest.raises(AIOutputTruncated):
                bad_result.result(timeout=5)
            assert good_result.result(timeout=5).text == '{"requirement":"unknown"}'
    assert bad.closed and good.closed


@pytest.mark.parametrize("profession", ["teacher", "nurse", "power electronics engineer"])
def test_disconnect_after_terminal_success_keeps_answer_without_another_paid_request(
        service, profession):
    adapter, requests, streams = service(
        [chunk('{"requirement":"unknown"}', finish="STOP",
               usage={"promptTokenCount": 100, "candidatesTokenCount": 20}),
         httpx.RemoteProtocolError("fictional late disconnect")],
        [chunk('{"requirement":"met"}', finish="STOP")],
    )
    settings = Settings()
    settings.ai.provider, settings.ai.model = "gemini", "fictional-model"
    log = UsageLog()
    client = AIClient(settings, adapter=adapter, usage_log=log, sleep=lambda seconds: None)
    answer = client.generate(Fit, step="scoring", system=f"Fictional {profession}",
                             prompt="Qualifications not stated")
    assert answer.requirement == "unknown"
    assert len(requests) == 1 and streams[0].closed
    assert log.this_month()[0].usage == Usage(100, 20, unreported_requests=1)


def test_failed_stream_usage_and_queries_survive_without_repeating_ambiguous_research(service):
    grounding = {"webSearchQueries": ["fictional registration"], "groundingChunks": [
        {"web": {"uri": "https://example.org/ad", "title": "Fictional original"}}]}
    adapter, requests, _ = service(
        [chunk("Unfinished finding", grounding=grounding,
               usage={"promptTokenCount": 100, "candidatesTokenCount": 10,
                      "thoughtsTokenCount": 20}),
         httpx.RemoteProtocolError("fictional disconnect")],
        [chunk("Current evidence unknown", grounding=grounding, finish="STOP",
               usage={"promptTokenCount": 50, "candidatesTokenCount": 5})],
    )
    settings = Settings()
    settings.ai.provider, settings.ai.model = "gemini", "fictional-model"
    settings.limits.web_search_cap = 3
    log = UsageLog()
    client = AIClient(settings, adapter=adapter, usage_log=log, sleep=lambda seconds: None)
    with pytest.raises(AIConnectionError):
        client.research(step="job_places", system="Fictional nurse",
                        prompt="Current registration evidence", max_searches=3)
    assert len(requests) == 1
    assert client.web_searches_used == 1 and client.web_searches_left() == 2
    assert log.this_month()[0].usage == Usage(100, 30, reasoning_tokens=20,
                                            web_searches=1, unreported_requests=1)


def test_usage_missing_from_a_successful_stream_is_not_a_zero_cost_receipt(service):
    adapter, _, _ = service([chunk('{"requirement":"unknown"}', finish="STOP")])
    assert generate(adapter).usage.unreported_requests == 1


@pytest.mark.parametrize("finished", [True, False])
def test_response_cleanup_failure_preserves_terminal_outcome_and_usage(service, finished):
    adapter, requests, streams = service([
        chunk('{"requirement":"unknown"}', finish="STOP" if finished else "MAX_TOKENS",
              usage={"promptTokenCount": 100, "candidatesTokenCount": 20}),
        httpx.RemoteProtocolError("fictional body disconnect"),
    ])

    def failed_close():
        streams[0].closed = True
        raise httpx.ReadError("fictional cleanup disconnect")

    streams[0].close = failed_close
    if finished:
        settings = Settings()
        settings.ai.provider, settings.ai.model = "gemini", "fictional-model"
        log = UsageLog()
        client = AIClient(settings, adapter=adapter, usage_log=log, sleep=lambda seconds: None)
        answer = client.generate(Fit, step="scoring", system="Fictional teacher",
                                 prompt="Registration unknown")
        assert answer.requirement == "unknown" and len(requests) == 1
        assert log.this_month()[0].usage == Usage(100, 20, unreported_requests=1)
    else:
        with pytest.raises(AIOutputTruncated) as caught:
            generate(adapter)
        assert caught.value.usage == Usage(100, 20, unreported_requests=1)
    assert streams[0].closed and not hasattr(adapter._stream_responses, "current")


def test_research_cleanup_failure_keeps_complete_text_citations_and_query_usage(service):
    adapter, requests, streams = service([
        chunk("Registration unknown; complete fictional finding.", finish="STOP",
              grounding={"webSearchQueries": ["fictional nurse registration"],
                         "groundingChunks": [{"web": {"uri": "https://example.org/original",
                                                      "title": "Fictional original"}}]},
              usage={"promptTokenCount": 80, "candidatesTokenCount": 10,
                     "thoughtsTokenCount": 20}),
        httpx.RemoteProtocolError("fictional body disconnect"),
    ])

    def failed_close():
        streams[0].closed = True
        raise httpx.ReadError("fictional cleanup disconnect")

    streams[0].close = failed_close
    reply = research(adapter)
    assert reply.text == "Registration unknown; complete fictional finding."
    assert reply.sources[0].url == "https://example.org/original"
    assert reply.usage == Usage(80, 30, reasoning_tokens=20, web_searches=1,
                                unreported_requests=1)
    assert len(requests) == 1 and streams[0].closed


def test_failed_terminal_frame_retains_received_usage_and_queries_without_its_answer(service):
    adapter, _, streams = service([
        chunk("Incomplete evidence", finish="MAX_TOKENS",
              grounding={"webSearchQueries": ["fictional teaching registration"]},
              usage={"promptTokenCount": 200, "candidatesTokenCount": 20,
                     "thoughtsTokenCount": 50}),
    ])
    with pytest.raises(AIOutputTruncated) as caught:
        research(adapter)
    assert caught.value.usage == Usage(200, 70, reasoning_tokens=50,
                                       web_searches=1, unreported_requests=1)
    assert streams[0].closed


def test_gemini_4_generate_content_opts_unique_requests_out_of_cache_writes_with_400_fallback(
        service):
    # A future Gemini 4 model outside EVENT_MODELS uses generateContent with cacheControl.mode OFF.
    adapter, requests, _ = service(
        [chunk('{"ok": true}', finish="STOP",
               usage={"promptTokenCount": 50, "candidatesTokenCount": 10})],
        [chunk('{"ok": true}', finish="STOP",
               usage={"promptTokenCount": 50, "candidatesTokenCount": 10})],
        [chunk("Found online.", finish="STOP",
               usage={"promptTokenCount": 50, "candidatesTokenCount": 10})],
    )
    adapter.complete_json(
        model="gemini-4-neon", system="Rules", prompt="Unique CV", schema={"type": "object"},
        schema_name="Fit", effort="low", max_output_tokens=1000, cache_writes=False)
    assert requests[0]["body"]["cacheControl"] == {"mode": "OFF"}

    adapter.complete_json(
        model="gemini-4-neon", system="Rules", prompt="Shared prefix + batch",
        schema={"type": "object"}, schema_name="Fit", effort="low", max_output_tokens=1000,
        cache_writes=True)
    assert "cacheControl" not in requests[1]["body"]

    adapter.research(
        model="gemini-4-neon", system="Look up", prompt="Job J0", max_searches=2,
        max_output_tokens=1000, effort="low")
    assert requests[2]["body"]["cacheControl"] == {"mode": "OFF"}

    # If a model refuses cacheControl with 400, retry once cleanly without it.
    refused = httpx.Response(400, json={"error": {"code": 400,
                                                  "message": "Unknown name cacheControl"}})
    adapter2, requests2, _ = service(
        [chunk('{"ok": true}', finish="STOP",
               usage={"promptTokenCount": 50, "candidatesTokenCount": 10})],
    )
    calls = 0

    def handle_fallback(request):
        nonlocal calls
        calls += 1
        requests2.append({"path": request.url.path, "body": json.loads(request.content)})
        if calls == 1:
            return refused
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                              stream=Events([chunk('{"ok": true}', finish="STOP",
                                                   usage={"promptTokenCount": 50,
                                                          "candidatesTokenCount": 10})]))

    adapter2._genai_client = genai.Client(api_key="fictional-key", http_options=types.HttpOptions(
        client_args={"transport": httpx.MockTransport(handle_fallback),
                     "event_hooks": {"response": [adapter2._capture_response]}},
        retry_options=types.HttpRetryOptions(attempts=1)))
    reply = adapter2.complete_json(
        model="gemini-4-neon", system="Rules", prompt="Unique CV", schema={"type": "object"},
        schema_name="Fit", effort="low", max_output_tokens=1000, cache_writes=False)
    assert reply.text == '{"ok": true}'
    assert requests2[0]["body"]["cacheControl"] == {"mode": "OFF"}
    assert "cacheControl" not in requests2[1]["body"]
