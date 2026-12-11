"""Requests on the person's ChatGPT plan (ai/chatgpt_adapter.py) against a fictional OpenAI
Responses API: the request shape plan usage takes, the token from the sign-in, and what each plan
error means. No real account, token or network."""

import json

import httpx
import pytest
from streams import as_stream

from jobcu.ai.base import (
    AIAuthError,
    AIBadRequest,
    AIModelNotFound,
    AIPlanLimit,
    AIQuotaExhausted,
    AIReasoningUnsupported,
    AIUnavailable,
    AIWebSearchUnavailable,
)
from jobcu.ai.chatgpt_account import MSG_SIGN_IN, USAGE_PAGE, ChatGPTAccount
from jobcu.ai.chatgpt_adapter import (
    MSG_MODEL,
    MSG_NO_PLAN_SEARCH,
    MSG_NOT_ELIGIBLE,
    MSG_PERMISSION,
    MSG_PLAN_BUSY,
    MSG_PLAN_LIMIT,
    MSG_ROUTE,
    UNSUPPORTED,
    ChatGPTPlanAdapter,
)

RESPONSES = "https://api.openai.com/v1/responses"


class SignedIn:
    """A signed-in ChatGPT account; OpenAI may refuse its token before its end."""

    def __init__(self) -> None:
        self.renewed = 0

    def access_token(self) -> str:
        return f"fictional-access-{self.renewed + 1}"

    def renew_refused(self, refused: str) -> str:
        assert refused == self.access_token()
        self.renewed += 1
        return self.access_token()


def answer(text='{"fit": 80}', **changes) -> dict:
    return {"id": "resp_fictional", "object": "response", "created_at": 1, "model": "gpt-fictional",
            "status": "completed",
            "output": [{"type": "message", "id": "msg_1", "role": "assistant",
                        "status": "completed",
                        "content": [{"type": "output_text", "text": text, "annotations": []}]}],
            "usage": {"input_tokens": 120, "output_tokens": 30, "total_tokens": 150,
                      "input_tokens_details": {"cached_tokens": 20},
                      "output_tokens_details": {"reasoning_tokens": 10}},
            **changes}


def refusal(status: int, code: str, param: str | None = None) -> httpx.Response:
    return httpx.Response(status, json={"error": {
        "type": "invalid_request_error", "code": code, "param": param,
        "message": "Fictional refusal"}})


def events(*sent: dict) -> httpx.Response:
    text = "".join(f"data: {json.dumps(event)}\n\n" for event in sent) + "data: [DONE]\n\n"
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=text)


STARTED = {"type": "response.created", "sequence_number": 0,
           "response": {**answer(), "status": "in_progress", "output": [], "usage": None}}


@pytest.fixture
def plan(monkeypatch):
    """The plan adapter talking to a fictional OpenAI, which gives `replies` in turn."""
    replies: list = []
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        reply = replies.pop(0)
        if reply.headers.get("content-type") == "text/event-stream":
            return reply  # a stream written out event by event
        return as_stream(request, reply)

    monkeypatch.setattr(ChatGPTPlanAdapter, "_http",
                        httpx.Client(transport=httpx.MockTransport(handle)))
    adapter = ChatGPTPlanAdapter(account=SignedIn())
    adapter.replies, adapter.seen = replies, seen
    return adapter


def ask(adapter):
    return adapter.complete_json(model="gpt-fictional", system="Fictional rules",
                                 prompt="Fictional ad", schema={"type": "object"},
                                 schema_name="Fit", effort="low", max_output_tokens=4000)


def test_a_plan_request_streams_stores_nothing_and_leaves_out_what_plans_refuse(plan):
    plan.replies.append(httpx.Response(200, json=answer()))
    reply = ask(plan)
    assert reply.text == '{"fit": 80}'
    assert (reply.usage.input_tokens, reply.usage.output_tokens) == (120, 30)
    assert (reply.usage.cached_input_tokens, reply.usage.reasoning_tokens) == (20, 10)
    request = plan.seen[0]
    body = json.loads(request.content)
    assert str(request.url) == RESPONSES
    assert body["stream"] is True and body["store"] is False
    assert body["input"] == [{"role": "user", "content": "Fictional ad"}]
    assert body["instructions"] == "Fictional rules" and body["reasoning"] == {"effort": "low"}
    assert body["text"]["format"] == {"type": "json_schema", "name": "Fit",
                                      "schema": {"type": "object"}, "strict": True}
    assert not UNSUPPORTED & body.keys()
    assert request.headers["authorization"] == "Bearer fictional-access-1"


def test_the_token_goes_only_to_openais_public_api_whatever_the_environment_says(
        plan, monkeypatch):
    monkeypatch.setenv("OPENAI_BASE_URL", "https://elsewhere.example/v1")
    monkeypatch.setenv("OPENAI_ORG_ID", "org-fictional")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "proj-fictional")
    monkeypatch.setenv("OPENAI_API_KEY", "fictional-paid-key")
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS",
                       "authorization: Bearer fictional-paid-key\nX-Fictional-Note: kept")
    plan.replies.append(httpx.Response(200, json=answer()))
    ask(plan)
    request = plan.seen[0]
    assert str(request.url) == RESPONSES
    assert request.headers.get_list("authorization") == ["Bearer fictional-access-1"]
    assert "openai-organization" not in request.headers
    assert "openai-project" not in request.headers
    assert "fictional-paid-key" not in str(request.headers.raw)


def test_plan_research_searches_the_web_and_names_its_pages(plan):
    plan.replies.append(httpx.Response(200, json=answer(output=[
        {"type": "web_search_call", "id": "ws_1", "status": "completed",
         "action": {"type": "search", "query": "fictional employer careers"}},
        {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
         "content": [{"type": "output_text", "text": "Fictional answer", "annotations": [
             {"type": "url_citation", "url": "https://employer.example/jobs/1",
              "title": "Fictional job", "start_index": 0, "end_index": 9}]}]}])))
    reply = plan.research(model="gpt-fictional", system="Fictional rules",
                          prompt="Where is the fictional job?", max_searches=3,
                          max_output_tokens=4000, effort="minimal")
    body = json.loads(plan.seen[0].content)
    # The pages found count toward the plan's usage: its look-ups bring back less of them.
    assert body["tools"] == [{"type": "web_search", "search_context_size": "low"}]
    assert not UNSUPPORTED & body.keys()
    assert body["reasoning"] == {"effort": "low"}  # web search needs at least low
    assert [source.url for source in reply.sources] == ["https://employer.example/jobs/1"]
    assert reply.text == "Fictional answer" and reply.usage.web_searches == 1


def test_plan_research_reads_an_answer_whose_items_came_only_in_the_stream(plan):
    # ChatGPT plan usage, 2026-12-03: a web search's stream ends with a final answer listing
    # no items; the searches and the message came one by one before it. Read from those, the
    # look-up keeps its text, its searches and its pages instead of seeming to have found none.
    search = {"type": "web_search_call", "id": "ws_1", "status": "completed",
              "action": {"type": "search", "query": "fictional employer careers"}}
    message = {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
               "content": [{"type": "output_text", "text": "Fictional answer", "annotations": [
                   {"type": "url_citation", "url": "https://employer.example/jobs/1",
                    "title": "Fictional job", "start_index": 0, "end_index": 9}]}]}
    plan.replies.append(events(
        STARTED,
        {"type": "response.output_item.done", "sequence_number": 1, "output_index": 0,
         "item": search},
        {"type": "response.output_item.done", "sequence_number": 2, "output_index": 1,
         "item": message},
        {"type": "response.completed", "sequence_number": 3,
         "response": answer(output=[])}))
    reply = plan.research(model="gpt-fictional", system="Fictional rules",
                          prompt="Where is the fictional job?", max_searches=3,
                          max_output_tokens=4000, effort="low")
    assert reply.text == "Fictional answer" and reply.usage.web_searches == 1
    assert [source.url for source in reply.sources] == ["https://employer.example/jobs/1"]
    # A final answer that names its items stays as it is.
    plan.replies.append(events(
        STARTED,
        {"type": "response.output_item.done", "sequence_number": 1, "output_index": 0,
         "item": search},
        {"type": "response.completed", "sequence_number": 2,
         "response": answer(output=[message])}))
    again = plan.research(model="gpt-fictional", system="Fictional rules",
                          prompt="Where is the fictional job?", max_searches=3,
                          max_output_tokens=4000, effort="low")
    assert again.text == "Fictional answer" and again.usage.web_searches == 0


@pytest.mark.parametrize(("reply", "error", "message"), [
    (refusal(403, "subscription_sharing_user_not_eligible"), AIAuthError, MSG_NOT_ELIGIBLE),
    (refusal(503, "subscription_sharing_usage_unavailable"), AIUnavailable, MSG_PLAN_BUSY),
    (refusal(503, "subscription_sharing_user_unavailable"), AIUnavailable, MSG_PLAN_BUSY),
    (refusal(400, "subscription_sharing_unsupported_capability", "reasoning.effort"),
     AIReasoningUnsupported, None),
    (refusal(400, "subscription_sharing_unsupported_capability", "tools[0].type"),
     AIWebSearchUnavailable, MSG_NO_PLAN_SEARCH),
    (refusal(400, "subscription_sharing_unsupported_capability", "model"), AIModelNotFound,
     MSG_MODEL),
    (refusal(400, "subscription_sharing_unsupported_capability", "text.format"), AIBadRequest,
     None),
    (refusal(403, "subscription_sharing_route_not_supported"), AIBadRequest, MSG_ROUTE),
    (refusal(403, "chatpass_v2_fictional_reason"), AIAuthError, MSG_PERMISSION),
    (httpx.Response(403, json={"detail": "Fictional admission refusal"}), AIAuthError,
     "OpenAI didn't admit this ChatGPT plan request: Fictional admission refusal"),
    (httpx.Response(503, json={"detail": "Fictional outage"}), AIUnavailable, None),
], ids=["not-eligible", "usage-unavailable", "user-unavailable", "no-reasoning", "no-search",
        "model", "other-capability", "route", "permission", "admission", "outage"])
def test_each_plan_error_keeps_its_meaning(plan, reply, error, message):
    plan.replies.append(reply)
    with pytest.raises(error) as caught:
        ask(plan)
    assert type(caught.value) is error
    if message is not None:
        assert caught.value.message == message
    assert len(plan.seen) == 1  # never asked again the same way at once


def test_a_usage_limit_stops_the_search_to_wait_for_the_plan_not_for_money(plan):
    plan.replies.append(refusal(429, "subscription_sharing_usage_limit_exceeded"))
    with pytest.raises(AIPlanLimit) as caught:
        ask(plan)
    # A provider stop: the search keeps what it found and continues once the plan allows.
    assert isinstance(caught.value, AIQuotaExhausted)
    assert caught.value.manage_url == USAGE_PAGE and caught.value.message == MSG_PLAN_LIMIT


@pytest.mark.parametrize("sent", [
    [STARTED, {"type": "response.failed", "sequence_number": 1, "response": {
        **answer(), "status": "failed", "output": [], "usage": None,
        "error": {"code": "subscription_sharing_usage_limit_exceeded",
                  "message": "Fictional limit"}}}],
    [STARTED, {"type": "error", "sequence_number": 1, "param": None,
               "code": "subscription_sharing_usage_limit_exceeded", "message": "Fictional"}],
    [STARTED, {"error": {"code": "subscription_sharing_usage_limit_exceeded",
                         "message": "Fictional limit"}}],
], ids=["failed-response", "error-event", "error-data"])
def test_a_usage_limit_reported_inside_the_stream_still_waits_for_the_plan(plan, sent):
    plan.replies.append(events(*sent))
    with pytest.raises(AIPlanLimit) as caught:
        ask(plan)
    assert caught.value.manage_url == USAGE_PAGE
    assert caught.value.usage.unreported_requests == 1  # its usage report never came


@pytest.mark.parametrize("refused", [
    refusal(401, "subscription_sharing_invalid_user"),
    httpx.Response(401, json={"detail": "Fictional expired token"}),
])
def test_a_refused_token_is_renewed_once_and_the_request_asked_again(plan, refused):
    plan.replies.extend([refused, httpx.Response(200, json=answer())])
    assert ask(plan).text == '{"fit": 80}'
    assert [request.headers["authorization"] for request in plan.seen] == [
        "Bearer fictional-access-1", "Bearer fictional-access-2"]
    assert plan.account.renewed == 1


def test_a_token_refused_again_after_renewal_asks_the_person_to_sign_in_again(plan):
    plan.replies.extend([refusal(401, "subscription_sharing_invalid_user")] * 2)
    with pytest.raises(AIAuthError) as caught:
        ask(plan)
    assert caught.value.message == MSG_PERMISSION
    assert plan.account.renewed == 1 and len(plan.seen) == 2


def test_the_model_list_is_the_accounts_listed_models_in_openais_order(plan):
    plan.replies.append(httpx.Response(200, json={"models": [
        {"slug": "gpt-fictional-b", "display_name": "Fictional B", "visibility": "list"},
        {"slug": "gpt-fictional-hidden", "display_name": "Hidden", "visibility": "hide"},
        {"slug": "gpt-fictional-a", "visibility": "list"},
        {"display_name": "No slug", "visibility": "list"},
        "not a model"]}))
    assert plan.list_models() == ["gpt-fictional-b", "gpt-fictional-a"]
    assert plan.model_labels == {"gpt-fictional-b": "Fictional B",
                                 "gpt-fictional-a": "gpt-fictional-a"}
    assert str(plan.seen[0].url) == "https://api.openai.com/v1/models"
    assert plan.seen[0].headers["authorization"] == "Bearer fictional-access-1"


def test_without_a_sign_in_nothing_is_sent(plan):
    plan.account = ChatGPTAccount()  # nothing saved on this computer
    with pytest.raises(AIAuthError) as caught:
        ask(plan)
    assert caught.value.message == MSG_SIGN_IN and plan.seen == []


def test_plan_research_lists_every_page_its_searches_found(plan):
    # An answer may name an address without citing it; the pages the searches returned show
    # whether it is a page found on the web or one written from memory.
    plan.replies.append(httpx.Response(200, json=answer(output=[
        {"type": "web_search_call", "id": "ws_1", "status": "completed",
         "action": {"type": "search", "query": "fictional employer careers", "sources": [
             {"type": "url", "url": "https://employer.example/jobs/1"},
             {"type": "url", "url": "https://board.example/ad/7"}]}},
        {"type": "web_search_call", "id": "ws_2", "status": "completed",
         "action": {"type": "search", "query": "fictional job", "sources": [
             {"type": "url", "url": "https://board.example/ad/7"}]}},
        {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
         "content": [{"type": "output_text", "annotations": [],
                      "text": "JOB J0 https://employer.example/jobs/1"}]}])))
    reply = plan.research(model="gpt-fictional", system="Fictional rules",
                          prompt="Where is the fictional job?", max_searches=3,
                          max_output_tokens=4000, effort="low")
    body = json.loads(plan.seen[0].content)
    assert body["include"] == ["web_search_call.action.sources"]
    assert reply.sources == []  # nothing cited: shown as evidence nowhere
    assert [page.url for page in reply.search_results] == [
        "https://employer.example/jobs/1", "https://board.example/ad/7"]
    assert reply.usage.web_searches == 2


def test_a_service_that_won_t_list_its_searches_pages_is_asked_without_that_option(plan):
    plan.replies.append(refusal(400, "invalid_value", "include"))
    plan.replies.append(httpx.Response(200, json=answer(output=[
        {"type": "web_search_call", "id": "ws_1", "status": "completed",
         "action": {"type": "search", "query": "fictional employer careers"}},
        {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
         "content": [{"type": "output_text", "text": "Fictional answer", "annotations": []}]}])))
    plan.replies.append(httpx.Response(200, json=answer()))
    research = dict(model="gpt-fictional", system="Fictional rules",
                    prompt="Where is the fictional job?", max_searches=3,
                    max_output_tokens=4000, effort="low")
    reply = plan.research(**research)
    assert reply.text == "Fictional answer" and reply.search_results == []
    first, second = (json.loads(request.content) for request in plan.seen)
    assert "include" in first and "include" not in second
    plan.research(**research)  # never sent the same way again
    assert "include" not in json.loads(plan.seen[2].content)


def test_listing_models_renews_a_refused_token_once(plan):
    plan.replies.extend([
        refusal(401, "subscription_sharing_invalid_user"),
        httpx.Response(200, json={"models": [
            {"slug": "gpt-fictional-a", "display_name": "Fictional A", "visibility": "list"}]}),
    ])
    assert plan.list_models() == ["gpt-fictional-a"]
    assert plan.account.renewed == 1
    assert [req.headers["authorization"] for req in plan.seen] == [
        "Bearer fictional-access-1", "Bearer fictional-access-2"]


def test_a_plan_limit_reported_in_the_error_type_still_waits_for_the_plan(plan):
    plan.replies.append(httpx.Response(429, json={"error": {
        "type": "subscription_sharing_usage_limit_exceeded",
        "code": None, "message": "Fictional plan limit"}}))
    with pytest.raises(AIPlanLimit) as caught:
        ask(plan)
    assert caught.value.manage_url == USAGE_PAGE and caught.value.message == MSG_PLAN_LIMIT
