"""Jobcu on the person's Claude plan through their own Claude Code: every request is a clean
Claude Code task on the plan, nothing is ever paid (no API key, no fast mode, no Fable, no extra
usage past the plan), limits wait for the plan, and Settings says what to do until Claude Code is
installed and signed in. A fictional Claude Code answers like the real one (its stream events as
Claude Code 2.1.335 printed them); fictional accounts only."""

import json
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from jobcu.ai import claude_code
from jobcu.ai.base import (
    AIAuthError,
    AIBadRequest,
    AIInvalidOutput,
    AIModelNotFound,
    AIOutputTruncated,
    AIPlanLimit,
    AIRateLimited,
    AIRefused,
    AIUnavailable,
)
from jobcu.ai.claude_code import (
    MSG_EXTRA_USAGE,
    MSG_EXTRA_USED,
    MSG_FAST_MODE,
    MSG_MODEL,
    MSG_NOT_FOUND,
    MSG_PAID_KEY,
    MSG_SHIM,
    MSG_SIGN_IN,
    MSG_TIMEOUT,
    PLAN_MODELS,
    USAGE_PAGE,
    ClaudeCode,
    plan_environment,
)
from jobcu.ai.claude_plan_adapter import MSG_RENEWING, ClaudePlanAdapter
from jobcu.ai.client import AIClient, check_setup
from jobcu.ai.usage import UsageLog, estimate_cost
from jobcu.app import create_app
from jobcu.keystore import KeyStore
from jobcu.settings import AISettings, Settings

HEADERS = {"X-Jobcu": "1"}
NOW = 1_900_000_000.0
SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}, "word": {"type": "string"}},
          "required": ["ok", "word"], "additionalProperties": False}
SIGNED_IN = {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty",
             "email": "robin@example.com", "subscriptionType": "max"}

FAKE_CLAUDE = r'''
import json, os, sys, time
from pathlib import Path

place = Path(os.environ["JOBCU_FAKE_CLAUDE"])
scenario = json.loads((place / "scenario.json").read_text(encoding="utf-8"))
args = sys.argv[1:]
if args == ["--version"]:
    print(scenario.get("version", "2.1.335 (Claude Code)"))
    sys.exit(0)
if args[:2] == ["auth", "status"]:
    auth = scenario.get("auth", {"loggedIn": False, "authMethod": "none"})
    print(json.dumps(auth))
    sys.exit(0 if auth.get("loggedIn") else 1)
prompt = sys.stdin.read()
if prompt == "/usage":
    message = {"type": "assistant", "message": {"content": [{"type": "text", "text": "Usage"}]}}
    if scenario.get("usage_report") is not None:
        message["usage_report"] = scenario["usage_report"]
    for event in ({"type": "system", "subtype": "init", "apiKeySource": "none"}, message,
                  {"type": "result", "subtype": "success", "is_error": False, "result": "Usage",
                   "local_command": "usage"}):
        print(json.dumps(event))
    sys.exit(0)
counter = place / "count"
index = int(counter.read_text()) if counter.exists() else 0
counter.write_text(str(index + 1))
instructions = Path(args[args.index("--system-prompt-file") + 1])
seen = {name: value for name, value in os.environ.items()
        if name.upper().startswith(("ANTHROPIC", "CLAUDE", "DISABLE_", "ENABLE_", "JOBCU_OTHER"))}
(place / f"run-{index}.json").write_text(json.dumps({
    "args": args, "prompt": prompt, "system": instructions.read_text(encoding="utf-8"),
    "folder": sorted(os.listdir(".")), "env": seen,
    "profiles": sorted(os.listdir(os.environ["ANTHROPIC_CONFIG_DIR"]))}), encoding="utf-8")
runs = scenario["runs"]
run = runs[min(index, len(runs) - 1)]
for event in run.get("events", []):
    if event == "WAIT":
        time.sleep(30)
        continue
    print(json.dumps(event), flush=True)
sys.stderr.write(run.get("stderr", ""))
sys.exit(run.get("exit", 0))
'''


class Answer(BaseModel):
    ok: bool
    word: str


class FakeClaude:
    """A fictional Claude Code on this computer, answering from a scenario."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.script = folder / "claude_fake.py"
        self.script.write_text(FAKE_CLAUDE, encoding="utf-8")
        self.command = [sys.executable, str(self.script)]
        self.scenario(runs=[])

    def scenario(self, *, runs: list, auth: dict | None = None, version: str | None = None,
                 usage_report: dict | None = None) -> None:
        data = {"runs": runs, "auth": SIGNED_IN if auth is None else auth}
        if version is not None:
            data["version"] = version
        if usage_report is not None:
            data["usage_report"] = usage_report
        (self.folder / "scenario.json").write_text(json.dumps(data), encoding="utf-8")

    def answers(self, *runs: list) -> None:
        self.scenario(runs=[{"events": events} for events in runs])

    def runs(self) -> int:
        counter = self.folder / "count"
        return int(counter.read_text()) if counter.exists() else 0

    def seen(self, index: int = 0) -> dict:
        return json.loads((self.folder / f"run-{index}.json").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def nothing_left_from_other_tests(monkeypatch):
    monkeypatch.setattr(claude_code, "_status", None)
    monkeypatch.setattr(claude_code, "_paused", None)


@pytest.fixture
def fake(tmp_path, monkeypatch) -> FakeClaude:
    folder = tmp_path / "fake-claude"
    folder.mkdir()
    claude = FakeClaude(folder)
    monkeypatch.setenv("JOBCU_FAKE_CLAUDE", str(folder))
    monkeypatch.setattr(claude_code, "find_claude", lambda: (claude.command, False))
    # As if a terminal found it by its name, so messages say "claude ...".
    monkeypatch.setattr(claude_code, "on_terminal_path", lambda command: True)
    return claude


@pytest.fixture
def client():
    return TestClient(create_app(), base_url="http://127.0.0.1:8765")


def init(**changes) -> dict:
    return {"type": "system", "subtype": "init", "apiKeySource": "none",
            "model": "claude-sonnet-5-5", "tools": ["StructuredOutput"], "mcp_servers": [],
            "fast_mode_state": "off", "claude_code_version": "2.1.335",
            "permissionMode": "dontAsk", **changes}


def answered(output=None, *, text: str = "", **changes) -> dict:
    return {"type": "result", "subtype": "success", "is_error": False, "result": text,
            "stop_reason": "end_turn", "num_turns": 1,
            **({"structured_output": output} if output is not None else {}),
            "usage": {"input_tokens": 1200, "cache_read_input_tokens": 3000,
                      "cache_creation_input_tokens": 0, "output_tokens": 80},
            "modelUsage": {"claude-sonnet-5-5": {
                "inputTokens": 1200, "outputTokens": 80, "cacheReadInputTokens": 3000,
                "cacheCreationInputTokens": 0, "webSearchRequests": 0, "costUSD": 0.01}},
            **changes}


def failed(text: str, code: str | None = None) -> list[dict]:
    message = {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}
    if code:
        message["error"] = code
    return [init(), message, {"type": "result", "subtype": "success", "is_error": True,
                              "result": text, "terminal_reason": "api_error"}]


def adapter(**changes) -> ClaudePlanAdapter:
    return ClaudePlanAdapter(claude=ClaudeCode(**changes))


def ask(plan: ClaudePlanAdapter, model: str = "claude-sonnet-5-5", effort="minimal"):
    return plan.complete_json(model=model, system="You are a connection test for an app.",
                              prompt='Reply with "ok" set to true and "word" set to "jobcu".',
                              schema=SCHEMA, schema_name="Answer", effort=effort,
                              max_output_tokens=2000)


def on_claude_plan(**changes) -> Settings:
    settings = Settings()
    settings.ai = AISettings(**{"provider": "claude", "model": "claude-sonnet-5-5", **changes})
    return settings


def test_a_structured_answer_is_a_clean_claude_code_task_on_the_plan(fake, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-fictional")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gateway.example.com")
    monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/fictional/claude-config")
    monkeypatch.setenv("JOBCU_OTHER_SETTING", "kept")
    fake.answers([init(), answered({"ok": True, "word": "jobcu"})])
    reply = ask(adapter())
    assert json.loads(reply.text) == {"ok": True, "word": "jobcu"}
    # Every model Claude Code used, cached reading included; no price applies to a plan.
    assert (reply.usage.input_tokens, reply.usage.output_tokens,
            reply.usage.cached_input_tokens) == (4200, 80, 3000)
    seen = fake.seen()
    args = seen["args"]
    assert args[:1] == ["-p"] and args[args.index("--output-format") + 1] == "stream-json"
    assert json.loads(args[args.index("--json-schema") + 1]) == SCHEMA
    assert args[args.index("--tools") + 1] == ""  # no tools for a structured answer
    assert args[args.index("--setting-sources") + 1] == ""  # none of the person's settings
    assert args[args.index("--permission-mode") + 1] == "dontAsk"
    for flag in ("--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence"):
        assert flag in args
    assert args[args.index("--model") + 1] == "claude-sonnet-5-5"
    assert args[args.index("--effort") + 1] == "low"  # Claude has no minimal level
    # Jobcu's instructions replace Claude Code's own; the prompt goes through standard input.
    assert seen["system"] == "You are a connection test for an app."
    assert seen["prompt"].startswith('Reply with "ok"')
    assert seen["folder"] == [] and seen["profiles"] == []  # empty folders, no ant profiles
    env = seen["env"]
    for paid in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK",
                 "CLAUDECODE"):
        assert paid not in env
    assert env["CLAUDE_CONFIG_DIR"] == "/fictional/claude-config"  # where its sign-in lives
    assert env["JOBCU_OTHER_SETTING"] == "kept"
    assert env["CLAUDE_CODE_DISABLE_FAST_MODE"] == env["DISABLE_AUTOUPDATER"] == "1"
    assert env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] == env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
    assert env["ENABLE_CLAUDEAI_MCP_SERVERS"] == "false"


def test_research_has_only_web_search_and_fetch_and_their_pages_are_its_sources(fake):
    fake.answers([
        init(tools=["WebFetch", "WebSearch"]),
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "toolu_1", "name": "WebSearch",
             "input": {"query": "Kassel population"}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result",
                                                  "tool_use_id": "toolu_1"}]},
         "tool_use_result": {"query": "Kassel population", "durationSeconds": 1.2,
                             "searchCount": 2, "results": [
                                 {"tool_use_id": "srvtoolu_1", "content": [
                                     {"title": "Kassel facts", "url": "https://example.org/a"},
                                     {"title": "City of Kassel", "url": "https://example.org/b"}]},
                                 "Kassel has about 200,000 people."]}},
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "toolu_2", "name": "WebFetch",
             "input": {"url": "https://example.org/b", "prompt": "population"}},
            {"type": "tool_use", "id": "toolu_3", "name": "WebFetch",
             "input": {"url": "https://example.org/gone", "prompt": "population"}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result",
                                                  "tool_use_id": "toolu_2"}]},
         "tool_use_result": {"url": "https://example.org/b", "code": 200, "codeText": "OK",
                             "bytes": 5120, "result": "201,000 people", "durationMs": 900}},
        {"type": "user", "message": {"content": [{"type": "tool_result",
                                                  "tool_use_id": "toolu_3"}]},
         "tool_use_result": {"url": "https://example.org/gone", "code": 404,
                             "codeText": "Not Found", "bytes": 0, "result": "",
                             "durationMs": 300}},
        answered(text="Kassel has 201,000 people (https://example.org/b).", modelUsage={
            "claude-sonnet-5-5": {"inputTokens": 9000, "outputTokens": 400,
                                  "cacheReadInputTokens": 0, "cacheCreationInputTokens": 0,
                                  "webSearchRequests": 2},
            "claude-haiku-5-5": {"inputTokens": 3000, "outputTokens": 100,
                                 "cacheReadInputTokens": 0, "cacheCreationInputTokens": 0,
                                 "webSearchRequests": 0}}),
    ])
    reply = adapter().research(model="claude-sonnet-5-5", system="Find facts.",
                               prompt="How many people live in Kassel?", max_searches=3,
                               max_output_tokens=3000, effort="medium")
    assert reply.text.startswith("Kassel has 201,000 people")
    # The page it read first, then every page its searches returned; a failed fetch is none.
    assert [s.url for s in reply.sources] == ["https://example.org/b", "https://example.org/a"]
    assert [s.url for s in reply.search_results] == ["https://example.org/a",
                                                     "https://example.org/b"]
    assert reply.citations is None and reply.search_steps == 1
    assert reply.usage.web_searches == 2
    assert (reply.usage.input_tokens, reply.usage.output_tokens) == (12000, 500)
    seen = fake.seen()
    args = seen["args"]
    assert args[args.index("--tools") + 1] == "WebSearch,WebFetch"
    assert args[args.index("--allowedTools") + 1] == "WebSearch,WebFetch"
    assert args[args.index("--effort") + 1] == "medium" and "--json-schema" not in args
    assert seen["env"]["CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION"] == "3"


def test_search_only_research_disables_webfetch_and_tightens_turns_on_the_plan(fake):
    fake.answers([
        init(),
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "toolu_1", "name": "WebSearch",
             "input": {"query": "FictionalCo Nurse Munich"}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result",
                                                  "tool_use_id": "toolu_1"}]},
         "tool_use_result": {"query": "FictionalCo Nurse Munich", "searchCount": 1, "results": [
             {"tool_use_id": "srvtoolu_1", "content": [
                 {"title": "Nurse - FictionalCo", "url": "https://careers.fictional.example/1"}]}]}},
        answered(text="JOB J0 https://careers.fictional.example/1", modelUsage={
            "claude-sonnet-5-5": {"inputTokens": 4000, "outputTokens": 120,
                                  "cacheReadInputTokens": 0, "cacheCreationInputTokens": 0,
                                  "webSearchRequests": 1}}),
    ])
    reply = adapter().research(model="claude-sonnet-5-5", system="Find posting URL.",
                               prompt="Jobs: J0", max_searches=4, max_output_tokens=2000,
                               effort="low", fetch_pages=False)
    assert [s.url for s in reply.search_results] == ["https://careers.fictional.example/1"]
    args = fake.seen()["args"]
    assert args[args.index("--tools") + 1] == "WebSearch"
    assert args[args.index("--allowedTools") + 1] == "WebSearch"
    assert args[args.index("--max-turns") + 1] == "12"
    assert args[args.index("--effort") + 1] == "low"


@pytest.mark.parametrize("source", ["ANTHROPIC_API_KEY", "apiKeyHelper", "/login managed key",
                                    None])
def test_a_run_that_would_use_an_api_key_is_stopped_before_its_answer_is_used(fake, source):
    start = init(apiKeySource=source)
    if source is None:
        del start["apiKeySource"]
    fake.answers([start, answered({"ok": True, "word": "jobcu"})])
    with pytest.raises(AIAuthError) as refused:
        ask(adapter())
    assert refused.value.message == MSG_PAID_KEY


def test_a_run_with_fast_mode_on_is_stopped(fake):
    fake.answers([init(fast_mode_state="on"), answered({"ok": True, "word": "jobcu"})])
    with pytest.raises(AIAuthError) as refused:
        ask(adapter())
    assert refused.value.message == MSG_FAST_MODE


@pytest.mark.parametrize("model", ["claude-fable-5-2", "fable", "claude-mythos-5-2", "opus[1m]",
                                   "default", "opusplan", "gpt-fictional"])
def test_models_that_can_bill_usage_credits_are_never_run_on_a_plan(fake, model):
    with pytest.raises(AIModelNotFound) as refused:
        ask(adapter(), model=model)
    assert refused.value.message == MSG_MODEL
    assert fake.runs() == 0


def test_the_plans_usage_limit_stops_and_holds_back_every_run_until_it_resets(fake):
    clock = [NOW]
    fake.answers([
        init(),
        {"type": "rate_limit_event", "rate_limit_info": {"status": "rejected",
                                                         "resetsAt": int(NOW) + 5400}},
        *failed("You've hit your session limit · resets 3:45pm", "rate_limit")[1:]])
    plan = adapter(now=lambda: clock[0])
    with pytest.raises(AIPlanLimit) as limit:
        ask(plan)
    assert limit.value.manage_url == USAGE_PAGE and " until " in limit.value.message
    with pytest.raises(AIPlanLimit):  # held back: Claude Code isn't asked again
        ask(plan)
    assert fake.runs() == 1
    clock[0] = NOW + 5401
    fake.answers([init(), answered({"ok": True, "word": "jobcu"})])
    assert json.loads(ask(plan).text)["word"] == "jobcu"


def test_near_the_limit_with_extra_usage_on_the_answer_is_kept_and_jobcu_pauses(fake):
    clock = [NOW]
    fake.answers([init(), {"type": "rate_limit_event", "rate_limit_info": {
        "status": "allowed_warning", "utilization": 0.86, "resetsAt": int(NOW) + 1800,
        "overageEnabled": True}}, answered({"ok": True, "word": "jobcu"})])
    plan = adapter(now=lambda: clock[0])
    assert json.loads(ask(plan).text)["ok"] is True  # still within the plan
    with pytest.raises(AIPlanLimit) as paused:
        ask(plan)
    assert paused.value.message.startswith(MSG_EXTRA_USAGE.split("{until}")[0])
    assert fake.runs() == 1
    assert ClaudeCode(now=lambda: clock[0]).check()["paused"] == paused.value.message
    clock[0] = NOW + 1801  # the plan's window reset
    ask(plan)
    assert fake.runs() == 2


def test_near_the_limit_with_extra_usage_off_jobcu_goes_on_to_the_plans_limit(fake):
    fake.answers([init(), {"type": "rate_limit_event", "rate_limit_info": {
        "status": "allowed_warning", "utilization": 0.86, "resetsAt": int(time.time()) + 1800,
        "overageEnabled": False}}, answered({"ok": True, "word": "jobcu"})])
    plan = adapter()
    ask(plan)
    ask(plan)
    assert fake.runs() == 2


def test_a_request_counted_as_extra_usage_stops_at_once(fake):
    fake.answers([init(), {"type": "rate_limit_event", "rate_limit_info": {
        "status": "allowed", "isUsingOverage": True, "resetsAt": int(time.time()) + 600}},
        "WAIT", answered({"ok": True, "word": "jobcu"})])
    started = time.monotonic()
    with pytest.raises(AIPlanLimit) as stopped:
        ask(adapter())
    assert stopped.value.message.startswith(MSG_EXTRA_USED.split("{until}")[0])
    assert time.monotonic() - started < 20  # not after the run's 30-second wait


def test_a_short_throttle_by_anthropic_waits_like_a_rate_limit_not_a_plan_limit(fake):
    fake.answers(failed("API Error: Server is temporarily limiting requests (not your usage "
                        "limit)", "rate_limit"))
    with pytest.raises(AIRateLimited):
        ask(adapter())
    assert claude_code.paused_until(time.time()) is None


def test_a_plan_limit_message_inside_an_answer_is_just_an_answer(fake):
    fake.answers([init(), answered(text="The usage limit of the plan: You've hit your session "
                                        "limit, said the page.")])
    reply = adapter().research(model="claude-sonnet-5-5", system="s", prompt="p",
                               max_searches=1, max_output_tokens=500)
    assert "usage limit" in reply.text


def test_an_ended_sign_in_says_how_to_sign_in_but_a_renewed_one_is_asked_again(fake):
    fake.scenario(runs=[{"events": failed("Failed to authenticate: OAuth session expired and "
                                          "could not be refreshed", "authentication_failed")}],
                  auth={"loggedIn": False, "authMethod": "none"})
    with pytest.raises(AIAuthError) as ended:
        ask(adapter())
    assert ended.value.message == MSG_SIGN_IN
    fake.scenario(runs=[{"events": failed("Failed to authenticate. API Error: 401 OAuth access "
                                          "token has expired", "authentication_failed")}])
    with pytest.raises(AIUnavailable) as renewed:  # the client asks again shortly
        ask(adapter())
    assert renewed.value.message == MSG_RENEWING


@pytest.mark.parametrize(("events", "error"), [
    (failed("API Error: model not available", "model_not_found"), AIModelNotFound),
    (failed("Response exceeded the output token maximum", "max_output_tokens"),
     AIOutputTruncated),
    (failed("API Error: 400 invalid request", "invalid_request"), AIBadRequest),
    (failed("API Error: Repeated 529 Overloaded errors", "server_error"), AIUnavailable),
    (failed("Failed to refresh OAuth token: another Claude Code process is refreshing it",
            "server_error"), AIUnavailable),
    (failed("Your account is on hold", "account_on_hold"), AIAuthError),
    (failed("A billing problem", "billing_error"), AIPlanLimit),
    ([init(), {"type": "result", "subtype": "error_max_structured_output_retries",
               "is_error": True, "errors": ["schema"]}], AIInvalidOutput),
    ([init(), {"type": "result", "subtype": "error_max_turns", "is_error": True,
               "errors": []}], AIInvalidOutput),
    ([init(), answered(stop_reason="refusal")], AIRefused),
    ([init(), answered()], AIInvalidOutput),  # finished without a structured answer
    ([init()], AIUnavailable),  # ended without any result
])
def test_failures_keep_their_meaning(fake, events, error):
    fake.answers(events)
    with pytest.raises(error):
        ask(adapter())


def test_a_run_that_ended_well_after_a_retried_step_gives_its_answer(fake):
    fake.answers([init(), {"type": "assistant", "error": "server_error", "message": {
        "content": [{"type": "text", "text": "API Error: overloaded"}]}},
        answered({"ok": True, "word": "jobcu"})])
    assert json.loads(ask(adapter()).text)["word"] == "jobcu"


def test_a_claude_code_too_old_for_jobcus_flags_says_to_update(fake):
    fake.scenario(runs=[{"events": [], "exit": 1,
                         "stderr": "error: unknown option '--json-schema'\n"}])
    with pytest.raises(AIAuthError) as old:
        ask(adapter())
    assert "claude update" in old.value.message


def test_stop_ends_a_running_claude_code_at_once(fake):
    fake.answers([init(), "WAIT", answered({"ok": True, "word": "jobcu"})])

    class Stopped(Exception):
        pass

    started = time.monotonic()

    def checkpoint():
        if time.monotonic() - started > 1:
            raise Stopped

    plan = adapter()
    plan._checkpoint = checkpoint
    with pytest.raises(Stopped):
        ask(plan)
    assert time.monotonic() - started < 15


def test_a_run_that_says_nothing_for_too_long_is_ended(fake, monkeypatch):
    monkeypatch.setattr(claude_code, "IDLE_SECONDS", 1)
    fake.answers([init(), "WAIT"])
    started = time.monotonic()
    with pytest.raises(AIUnavailable) as stuck:
        ask(adapter())
    assert stuck.value.message == MSG_TIMEOUT and time.monotonic() - started < 15


@pytest.mark.parametrize(("found", "scenario", "problem"), [
    ((None, False), {}, MSG_NOT_FOUND),
    ((None, True), {}, MSG_SHIM),
    ("fake", {"version": "2.1.280 (Claude Code)"}, "too old"),
    ("fake", {"auth": {"loggedIn": False, "authMethod": "none"}}, MSG_SIGN_IN),
    ("fake", {"auth": {"loggedIn": True, "authMethod": "api_key"}}, "Claude Console"),
    ("fake", {"auth": {"loggedIn": True, "authMethod": "third_party"}}, "cloud provider"),
])
def test_settings_say_what_to_do_until_claude_code_is_ready_with_a_plan(
        fake, monkeypatch, found, scenario, problem):
    if found != "fake":
        monkeypatch.setattr(claude_code, "find_claude", lambda: found)
    fake.scenario(runs=[], **scenario)
    status = ClaudeCode().status()
    assert not status["ready"] and status["checked"]
    assert problem in status["problem"]


def test_a_ready_claude_code_shows_the_account_its_plan_usage_and_extra_usage(fake):
    fake.scenario(runs=[], usage_report={"session": {}, "rate_limits": {
        "limits": [{"kind": "session", "group": "session", "percent": 12.4,
                    "resets_at": "2030-03-17T15:45:00Z", "severity": "normal",
                    "is_active": True},
                   {"kind": "weekly_all", "group": "weekly", "percent": 31, "resets_at": None,
                    "severity": "normal", "is_active": False}],
        "extra_usage": {"is_enabled": True, "monthly_limit": None, "used_credits": 0,
                        "utilization": None}}})
    status = ClaudeCode().status()
    assert status["ready"] and status["problem"] is None
    assert (status["version"], status["email"], status["plan"]) == ("2.1.335",
                                                                     "robin@example.com",
                                                                     "Claude Max")
    assert status["usage"] == [
        {"label": "this session", "percent": 12, "resets_at": "2030-03-17T15:45:00Z"},
        {"label": "this week", "percent": 31, "resets_at": None}]
    assert status["extra_usage"] is True
    assert fake.runs() == 0  # no AI request: only Claude Code's own commands


def test_the_check_is_kept_for_a_few_minutes_and_done_again_on_request(fake):
    clock = [NOW]
    claude = ClaudeCode(now=lambda: clock[0])
    assert claude.status()["ready"]
    fake.scenario(runs=[], auth={"loggedIn": False, "authMethod": "none"})
    assert claude.status()["ready"]  # the same check, a minute later
    assert not claude.status(refresh=True)["ready"]
    fake.scenario(runs=[])
    clock[0] += claude_code.STATUS_SECONDS + 1
    assert claude.status()["ready"]


def test_signing_in_counts_at_once_for_the_setup_check(fake):
    fake.scenario(runs=[{"events": [init(), answered({"ok": True, "word": "jobcu"})]}],
                  auth={"loggedIn": False, "authMethod": "none"})
    assert check_setup(on_claude_plan()).message == MSG_SIGN_IN
    fake.scenario(runs=[{"events": [init(), answered({"ok": True, "word": "jobcu"})]}])
    assert check_setup(on_claude_plan()).ok  # no waiting for the check to grow old


def test_settings_list_the_claude_plan_without_a_key_and_check_it_on_request(fake, client):
    data = client.get("/api/settings").json()
    plan = next(item for item in data["providers"] if item["id"] == "claude")
    assert plan["plan"] and plan["key_page"] == "" and plan["can_research"]
    assert data["claude"]["checked"] is False and data["claude"]["usage_page"] == USAGE_PAGE
    assert client.put("/api/keys/ai_claude", json={"value": "x" * 24},
                      headers=HEADERS).status_code == 404  # a plan has no key to save
    assert client.get("/api/claude").json()["ready"]
    assert client.post("/api/claude/check").status_code == 403  # Jobcu's own page only
    fake.scenario(runs=[], auth={"loggedIn": False, "authMethod": "none"})
    assert client.post("/api/claude/check", headers=HEADERS).json()["problem"] == MSG_SIGN_IN
    assert client.get("/api/settings").json()["claude"]["problem"] == MSG_SIGN_IN


def test_without_claude_code_the_setup_check_and_model_list_say_what_to_do(client, monkeypatch):
    monkeypatch.setattr(claude_code, "find_claude", lambda: (None, False))
    assert check_setup(on_claude_plan()).message == MSG_NOT_FOUND
    listed = client.post("/api/ai/models", json={"provider": "claude"}, headers=HEADERS).json()
    assert listed == {"models": [], "error": MSG_NOT_FOUND}


def test_the_model_list_offers_the_models_a_plan_includes(fake, client):
    listed = client.post("/api/ai/models", json={"provider": "claude"}, headers=HEADERS).json()
    assert listed["models"] == list(PLAN_MODELS) and listed["labels"] == PLAN_MODELS
    assert not any("fable" in model for model in listed["models"])


def test_a_saved_fable_model_is_refused_before_any_request(fake):
    assert check_setup(on_claude_plan(model="claude-fable-5-2")).message == MSG_MODEL
    assert fake.runs() == 0


def test_a_search_on_the_claude_plan_records_free_usage_outside_money_limits(fake):
    fake.answers([init(), answered({"ok": True, "word": "jobcu"})])
    log = UsageLog()
    settings = on_claude_plan()
    settings.limits.monthly_token_limit = 10  # far below one answer: never applied to a plan
    ai = AIClient(settings, KeyStore(), usage_log=log, sleep=lambda s: None)
    for _ in range(2):
        assert ai.generate(Answer, step="test", system="s", prompt="p") == Answer(ok=True,
                                                                                   word="jobcu")
    used = log.this_month()
    assert {(item.provider, item.model) for item in used} == {("claude", "claude-sonnet-5-5")}
    assert estimate_cost(used, []) == (0.0, True)


def test_a_claude_plan_does_its_own_research_never_beside_a_paid_key():
    ai = AISettings(provider="claude", model="claude-sonnet-5-5", research_provider="gemini",
                    research_model="gemini-fictional")
    assert ai.research_provider is None and ai.research_model == ""


def test_the_run_environment_drops_keys_gateways_and_providers(tmp_path):
    base = {"PATH": "/usr/bin", "HOME": "/home/robin", "HTTPS_PROXY": "http://proxy.example:8080",
            "ANTHROPIC_API_KEY": "sk-ant-fictional", "ANTHROPIC_AUTH_TOKEN": "fictional",
            "ANTHROPIC_PROFILE": "work", "ANTHROPIC_DEFAULT_OPUS_MODEL": "claude-fable-5-2",
            "CLAUDE_CODE_USE_VERTEX": "1", "CLAUDE_CODE_SIMPLE": "1",
            "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "100", "CLAUDE_CONFIG_DIR": "/home/robin/.c2",
            "CLAUDE_CODE_OAUTH_TOKEN": "fictional-plan-token"}
    env = plan_environment(tmp_path, {"CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION": "4"}, base)
    assert {name for name in env if name.startswith(("ANTHROPIC", "CLAUDE"))} == {
        "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_CONFIG_DIR",
        "CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION", *claude_code.RUN_SETTINGS} - {
        "DISABLE_AUTOUPDATER", "ENABLE_CLAUDEAI_MCP_SERVERS"}
    assert env["HTTPS_PROXY"] == "http://proxy.example:8080" and env["PATH"] == "/usr/bin"
    assert Path(env["ANTHROPIC_CONFIG_DIR"]).is_dir()
    assert not any(Path(env["ANTHROPIC_CONFIG_DIR"]).iterdir())


def test_a_claude_code_the_terminal_cant_find_by_name_is_run_by_its_full_path(monkeypatch):
    # Anthropic's installer puts Claude Code in ~/.local/bin, which a new Mac's terminal doesn't
    # search: there "claude auth login" only answers "command not found".
    monkeypatch.setattr(claude_code, "on_terminal_path", lambda command: False)
    command = claude_code.terminal_command
    home = "/home/robin"
    assert command(["/home/robin/.local/bin/claude"], "auth login", home=home,
                   windows=False) == "~/.local/bin/claude auth login"
    assert command(["/opt/my tools/claude"], "update", home=home,
                   windows=False) == "'/opt/my tools/claude' update"
    assert command([r"C:\Users\Robin\.local\bin\claude.exe"], "auth login",
                   windows=True) == r"C:\Users\Robin\.local\bin\claude.exe auth login"
    assert command([r"C:\Users\Robin Lee\.local\bin\claude.exe"], "auth login",
                   windows=True) == r'& "C:\Users\Robin Lee\.local\bin\claude.exe" auth login'
    monkeypatch.setattr(claude_code, "on_terminal_path", lambda command: True)
    assert command(["/home/robin/.local/bin/claude"], "auth login", home=home,
                   windows=False) == "claude auth login"


def test_settings_show_the_sign_in_command_a_terminal_here_can_run(fake, monkeypatch):
    monkeypatch.setattr(claude_code, "on_terminal_path", lambda command: False)
    fake.scenario(runs=[], auth={"loggedIn": False, "authMethod": "none"})
    status = ClaudeCode().status()
    assert status["sign_in_command"] != "claude auth login"
    assert status["sign_in_command"].endswith(" auth login")
    assert f'"{status["sign_in_command"]}"' in status["problem"]


def test_page_fetching_research_caps_turns_on_multi_job_batches(fake):
    fake.answers([init(), answered(text="JOB J0 Munich")])
    adapter().research(model="claude-sonnet-5-5", system="Look up ads.",
                       prompt="Jobs: J0..J4", max_searches=10, max_output_tokens=3000,
                       effort="medium", fetch_pages=True)
    args = fake.seen()["args"]
    assert args[args.index("--tools") + 1] == "WebSearch,WebFetch"
    assert args[args.index("--max-turns") + 1] == "28"

    fake.answers([init(), answered(text="JOB J0 Munich")])
    adapter().research(model="claude-sonnet-5-5", system="Look up ads.",
                       prompt="Jobs: J0", max_searches=3, max_output_tokens=3000,
                       effort="medium", fetch_pages=True)
    args2 = fake.seen(1)["args"]
    assert args2[args2.index("--max-turns") + 1] == "14"
