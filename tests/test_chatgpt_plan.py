"""Jobcu on the person's ChatGPT plan: everything runs on the plan or nothing does, the plan
costs no money and is never held by Jobcu's spending limits, and signing in happens from
Settings. Fictional accounts, tokens and replies only."""

import json
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel
from streams import as_stream
from test_chatgpt_account import FictionalOpenAI, asked_for
from test_chatgpt_adapter import answer

from jobcu import search
from jobcu.ai import chatgpt_account
from jobcu.ai.base import AILimitReached, ProviderAdapter, RawReply, Usage
from jobcu.ai.chatgpt_account import ISSUER, MSG_SIGN_IN, SCOPES, USAGE_PAGE, ChatGPTAccount
from jobcu.ai.chatgpt_adapter import ChatGPTPlanAdapter
from jobcu.ai.client import AIClient, check_setup
from jobcu.ai.usage import ModelUsage, UsageLog, estimate_cost, free_allowances
from jobcu.app import create_app
from jobcu.keystore import KeyStore
from jobcu.settings import AISettings, ModelPrice, Settings

HEADERS = {"X-Jobcu": "1"}
GOOD = '{"ok": true, "word": "jobcu"}'


class Answer(BaseModel):
    ok: bool
    word: str


class Scripted(ProviderAdapter):
    def __init__(self) -> None:
        super().__init__("")

    def complete_json(self, **request):
        return RawReply(text=GOOD, usage=Usage(input_tokens=10, output_tokens=5))

    def list_models(self):
        return []


@pytest.fixture(autouse=True)
def nothing_left_from_other_tests(monkeypatch):
    monkeypatch.setattr(chatgpt_account, "_attempts", {})
    monkeypatch.setattr(chatgpt_account, "_keys", {})
    monkeypatch.setattr(chatgpt_account, "_last_result", None)


@pytest.fixture
def client():
    return TestClient(create_app(), base_url="http://127.0.0.1:8765")


def on_plan(**changes) -> Settings:
    settings = Settings()
    settings.ai = AISettings(provider="chatgpt", model="gpt-fictional", **changes)
    return settings


def signed_in() -> None:
    """A ChatGPT sign-in saved on this computer, with fictional tokens."""
    ChatGPTAccount()._save({
        "version": 1, "host_id": "urn:uuid:00000000-0000-4000-8000-000000000001",
        "active": "oaiapp_fictional1", "welcome": False, "welcomed": [],
        "registrations": [{
            "client_id": "oaiapp_fictional1", "subject": "user-fictional-1",
            "email": "alex@example.com", "issuer": ISSUER,
            "ext_agent_host_id": "urn:uuid:00000000-0000-4000-8000-000000000001",
            "id_token": "fictional-id-token", "access_token": "fictional-access-1",
            "refresh_token": "fictional-refresh-1", "token_type": "Bearer", "expires_in": 3600,
            "earliest_refresh_at": None, "scopes": sorted(SCOPES),
            "saved_at": datetime.now(UTC).isoformat(timespec="seconds")}]})


def test_a_plan_does_its_own_research_never_beside_a_paid_key():
    ai = AISettings(provider="chatgpt", model="gpt-fictional", research_provider="gemini",
                    research_model="gemini-fictional")
    assert ai.research_provider is None and ai.research_model == ""
    paid = AISettings(provider="openai", model="gpt-fictional", research_provider="gemini",
                      research_model="gemini-fictional")
    assert paid.research_provider == "gemini"  # unchanged for paid keys


def test_plan_usage_costs_nothing_and_keeps_the_estimate_complete():
    used = [ModelUsage("chatgpt", "gpt-fictional", Usage(2_000_000, 300_000, web_searches=40))]
    assert estimate_cost(used, []) == (0.0, True)
    priced = [ModelPrice(provider="gemini", model="gemini-fictional", input_per_million=1,
                         output_per_million=2)]
    both = used + [ModelUsage("gemini", "gemini-fictional", Usage(1_000_000, 0))]
    assert estimate_cost(both, priced) == (1.0, True)


def test_plan_usage_never_counts_toward_jobcus_money_limits_nor_stops_at_them():
    log = UsageLog()
    plan = on_plan()
    plan.limits.monthly_token_limit = 20
    on_plan_ai = AIClient(plan, adapter=Scripted(), usage_log=log, sleep=lambda s: None)
    for _ in range(3):  # 45 tokens on the plan, past the limit: never stopped
        on_plan_ai.generate(Answer, step="test", system="s", prompt="p")
    paid = Settings()
    paid.ai = AISettings(provider="gemini", model="gemini-fictional")
    paid.limits.monthly_token_limit = 20
    paid_ai = AIClient(paid, adapter=Scripted(), usage_log=log, sleep=lambda s: None)
    paid_ai.generate(Answer, step="test", system="s", prompt="p")  # the plan's 45 don't count
    paid_ai.generate(Answer, step="test", system="s", prompt="p")
    with pytest.raises(AILimitReached):
        paid_ai.generate(Answer, step="test", system="s", prompt="p")


def test_free_web_search_allowances_are_not_shared_out_on_a_plan():
    settings = on_plan()
    settings.limits.free_web_searches = 5000
    assert free_allowances(settings) == {}
    assert search.free_web_search_share(settings) is None
    assert search.free_searches_note(settings) is None


def test_a_search_on_the_plan_sends_the_saved_sign_ins_token_and_records_free_usage(
        monkeypatch):
    signed_in()
    seen: list[httpx.Request] = []

    def handle(request):
        seen.append(request)
        return as_stream(request, httpx.Response(200, json=answer(GOOD)))

    monkeypatch.setattr(ChatGPTPlanAdapter, "_http",
                        httpx.Client(transport=httpx.MockTransport(handle)))
    log = UsageLog()
    ai = AIClient(on_plan(), KeyStore(), usage_log=log, sleep=lambda s: None)
    assert ai.generate(Answer, step="test", system="s", prompt="p") == Answer(ok=True,
                                                                               word="jobcu")
    assert seen[0].headers["authorization"] == "Bearer fictional-access-1"
    assert json.loads(seen[0].content)["store"] is False
    used = log.this_month()
    assert [(item.provider, item.model) for item in used] == [("chatgpt", "gpt-fictional")]
    assert estimate_cost(used, []) == (0.0, True)


def test_without_a_sign_in_the_setup_check_and_model_list_say_to_sign_in(client):
    assert check_setup(on_plan()).message == MSG_SIGN_IN
    listed = client.post("/api/ai/models", json={"provider": "chatgpt"}, headers=HEADERS).json()
    assert listed == {"models": [], "error": MSG_SIGN_IN}


def test_settings_show_the_chatgpt_sign_in_without_any_token(client):
    signed_in()
    data = client.get("/api/settings")
    plan = next(item for item in data.json()["providers"] if item["id"] == "chatgpt")
    assert plan["plan"] and plan["key_page"] == ""
    status = data.json()["chatgpt"]
    assert status["signed_in"] and status["email"] == "alex@example.com"
    assert status["usage_page"] == USAGE_PAGE
    assert not any(token in data.text for token in ("fictional-access-1",
                                                     "fictional-refresh-1",
                                                     "fictional-id-token"))
    refused = client.put("/api/keys/ai_chatgpt", json={"value": "x" * 24}, headers=HEADERS)
    assert refused.status_code == 404  # a plan has no key to save


def test_signing_in_from_settings_comes_back_to_this_jobcu_and_saves_the_sign_in(
        client, monkeypatch):
    service = FictionalOpenAI()
    fictional = service.client()

    @contextmanager
    def through_fictional_openai(self):
        yield fictional

    monkeypatch.setattr(ChatGPTAccount, "_client", through_fictional_openai)
    assert client.post("/api/chatgpt/sign-in", json={}).status_code == 403  # Jobcu's page only
    asked = asked_for(client.post("/api/chatgpt/sign-in", json={}, headers=HEADERS).json()["url"])
    assert asked["redirect_uri"] == "http://127.0.0.1:8765/auth/callback"
    service.nonce = asked["nonce"]
    back = {"state": asked["state"], "code": "code-fictional", "client_id": "oaiapp_fictional1"}
    returned = client.get("/auth/callback", params=back, follow_redirects=False)
    assert returned.status_code == 303 and returned.headers["location"] == "/?chatgpt=1#/settings"
    status = client.get("/api/chatgpt").json()
    assert status["signed_in"] and status["plan_allowed"] and status["last_result"]["ok"]
    again = client.get("/auth/callback", params=back, follow_redirects=False)
    assert again.status_code == 303  # the same answer twice changes nothing
    assert not client.get("/api/chatgpt").json()["last_result"]["ok"]
    assert client.get("/api/chatgpt").json()["signed_in"]
    signed_out = client.post("/api/chatgpt/sign-out", headers=HEADERS).json()
    assert not signed_out["signed_in"] and signed_out["message"].startswith("Signed out.")


def test_signing_out_waits_until_no_search_runs(client, monkeypatch):
    signed_in()
    monkeypatch.setattr(search, "manager",
                        SimpleNamespace(current=SimpleNamespace(status="running")))
    response = client.post("/api/chatgpt/sign-out", headers=HEADERS)
    assert response.status_code == 409
    assert response.json()["detail"] == "Stop the running search first, then sign out."
    assert ChatGPTAccount().status()["signed_in"]


def test_the_note_about_plan_use_is_closed_from_settings(client):
    signed_in()
    data = json.loads(ChatGPTAccount().path.read_text(encoding="utf-8"))
    data["welcome"] = True
    ChatGPTAccount()._save(data)
    assert client.get("/api/chatgpt").json()["welcome"]
    closed = client.post("/api/chatgpt/welcome-seen", headers=HEADERS).json()
    assert not closed["welcome"]
