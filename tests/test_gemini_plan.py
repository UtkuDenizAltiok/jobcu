"""Jobcu on the person's Gemini plan through their own Antigravity CLI (`agy`): every request runs
one at a time on the personal Google account, nothing can spill onto an API key, cloud billing or
AI credits, local/network tools are denied, saved threads are removed after each run, structured
answers use a single-turn JSON fast path with `--json-schema` fallback, limits pause until the
exhausted bucket's reset time, and Settings guides setup without AI calls. Fictional accounts and
a fake `agy` script only (stream events matching `agy` 1.5.31)."""

import json
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from jobcu import livepostings, search
from jobcu.ai import antigravity_cli
from jobcu.ai.antigravity_cli import (
    MSG_MODEL,
    MSG_NO_QUOTA,
    MSG_NOT_FOUND,
    MSG_PERMISSIONS,
    MSG_SHIM,
    MSG_SIGN_IN,
    MSG_SIGN_IN_AGAIN,
    PLAN_MODELS,
    USAGE_PAGE,
    AntigravityCLI,
    find_agy,
    parse_models,
    plan_environment,
    session_settings,
    terminal_command,
)
from jobcu.ai.base import (
    AIAuthError,
    AIInvalidOutput,
    AIModelNotFound,
    AIPlanLimit,
    AIRateLimited,
    AIRefused,
    AIUnavailable,
    Source,
)
from jobcu.ai.client import AIClient, check_setup, in_parallel
from jobcu.ai.gemini_plan_adapter import (
    MSG_ACCESS_DENIED,
    MSG_TOO_OLD,
    GeminiPlanAdapter,
)
from jobcu.ai.usage import UsageLog, estimate_cost
from jobcu.app import create_app
from jobcu.keystore import KeyStore
from jobcu.settings import AISettings, Settings

HEADERS = {"X-Jobcu": "1"}
NOW = 1_900_000_000.0
SCHEMA = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean"},
        "word": {"type": "string"},
        "note": {"anyOf": [{"type": "string"}, {"type": "null"}]},
    },
    "required": ["ok", "word", "note"],
    "additionalProperties": False,
}
SAMPLE_REDIRECT = (
    "https://vertexaisearch.cloud.google.com/grounding-api-redirect/"
    "AUZIYQFictionalToken0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
)
MODELS_TEXT = (
    "\r⠋ Fetching available models...\rgemini-4-neon-high             Gemini 4 Neon (High)\n"
    "gemini-4-neon-xhigh            Gemini 4 Neon (XHigh)\n"
    "gemini-4-carbon-medium         Gemini 4 Carbon (Medium)\n"
    "gemini-helium-low              Gemini Helium (Low)\n"
    "gemini-helium-high             Gemini Helium (High)\n"
    "gemini-4-hydrogen-low          Gemini 4 Hydrogen (Low)\n"
    "gemini-4-hydrogen-high         Gemini 4 Hydrogen (High)\n"
    "gemini-pro-orchestrator-neon   Orchestrator (Neon)\n"
    "claude-sonnet-5-5-low          Claude Sonnet 5.5 (Low)\n"
)
USAGE_OK = {
    "conversation_id": "",
    "status": "SUCCESS",
    "response": "",
    "usage": {"input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0,
              "cache_read_tokens": 0, "total_tokens": 0},
    "command": {
        "name": "usage",
        "data": {
            "groups": [
                {
                    "name": "Gemini Models",
                    "buckets": [
                        {"id": "gemini-weekly", "name": "Weekly Limit Remaining",
                         "window": "weekly", "remaining_fraction": 0.90,
                         "reset_time": "2030-03-25T10:00:00Z"},
                        {"id": "gemini-5h", "name": "Five Hour Limit Remaining",
                         "window": "5h", "remaining_fraction": 0.75,
                         "reset_time": "2030-03-20T05:00:00Z"},
                    ],
                },
                {
                    "name": "Claude and GPT models",
                    "buckets": [
                        {"id": "3p-weekly", "window": "weekly", "remaining_fraction": 1.0,
                         "reset_time": "1970-01-01T00:00:00Z"},
                    ],
                },
            ]
        },
    },
}

FAKE_AGY = r'''
import json, os, sys, time
from pathlib import Path

for _stream in (sys.stdin, sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8")

place = Path(os.environ["JOBCU_FAKE_AGY"])
scenario = json.loads((place / "scenario.json").read_text(encoding="utf-8"))
args = sys.argv[1:]

# Strip leading `--settings <file>` when inspecting subcommands.
seen_settings = None
rest = []
i = 0
while i < len(args):
    if args[i] == "--settings" and i + 1 < len(args):
        seen_settings = json.loads(Path(args[i + 1]).read_text(encoding="utf-8"))
        i += 2
    else:
        rest.append(args[i])
        i += 1

if rest == ["--version"]:
    print(scenario.get("version", "1.5.31"))
    sys.exit(scenario.get("version_exit", 0))

if rest[:2] == ["login", "--status"]:
    (place / "last-login.json").write_text(json.dumps({
        "settings": seen_settings,
        "env_bad": sorted(k for k in os.environ
                          if k.upper().startswith(("GEMINI_", "GOOGLE_", "AGY_ADC", "VERTEX_"))),
    }), encoding="utf-8")
    out = scenario.get("login_stdout", "Signed in as robin@example.com (Google OAuth).")
    err = scenario.get("login_stderr", "")
    if out:
        print(out)
    if err:
        print(err, file=sys.stderr)
    sys.exit(scenario.get("login_exit", 0))

if rest[:1] == ["usage"]:
    if scenario.get("usage_stderr"):
        print(scenario["usage_stderr"], file=sys.stderr)
    payload = scenario.get("usage_payload")
    if payload is not None:
        print(json.dumps(payload))
    sys.exit(scenario.get("usage_exit", 0))

if rest[:1] == ["models"]:
    if scenario.get("models_stderr"):
        print(scenario["models_stderr"], file=sys.stderr)
    print(scenario.get("models_stdout", ""))
    sys.exit(scenario.get("models_exit", 0))

if rest[:2] == ["conversations", "clean"]:
    cleaned = place / "cleaned.json"
    items = json.loads(cleaned.read_text(encoding="utf-8")) if cleaned.exists() else []
    items.append(rest[2:])
    cleaned.write_text(json.dumps(items), encoding="utf-8")
    sys.exit(0)

# Headless stream-json run.
counter = place / "count"
index = int(counter.read_text()) if counter.exists() else 0
counter.write_text(str(index + 1))

raw_in = sys.stdin.read()
schema_data = None
if "--json-schema" in rest:
    schema_data = json.loads(Path(rest[rest.index("--json-schema") + 1]).read_text("utf-8"))

seen_env = {k: v for k, v in os.environ.items()
            if k.upper().startswith(("GEMINI_", "GOOGLE_", "AGY_", "ANTIGRAVITY_", "VERTEX_",
                                     "CLOUD_SDK_", "NO_COLOR", "JOBCU_OTHER"))}
(place / f"run-{index}.json").write_text(json.dumps({
    "args": rest,
    "settings": seen_settings,
    "schema": schema_data,
    "stdin": raw_in,
    "folder": sorted(os.listdir(".")),
    "env": seen_env,
}), encoding="utf-8")

runs = scenario.get("runs") or []
reply = runs[index] if index < len(runs) else (runs[-1] if runs else {})
if reply.get("delay"):
    time.sleep(reply["delay"])
if reply.get("stderr"):
    print(reply["stderr"], file=sys.stderr, flush=True)
if "raw_stdout" in reply:
    sys.stdout.write(reply["raw_stdout"])
    sys.stdout.flush()
    sys.exit(reply.get("exit", 0))
for event in reply.get("events", []):
    print(json.dumps(event), flush=True)
    if reply.get("event_delay"):
        time.sleep(reply["event_delay"])
sys.exit(reply.get("exit", 0))
'''


def _init(conv_id="conv-11111111-aaaa", mode="strict", model="gemini-4-hydrogen"):
    return {"event": "init", "conversation_id": conv_id,
            "init": {"model": model, "cwd": "/empty", "tools": ["search_web", "run_command"],
                     "permission_mode": mode}}


def _result(response="", *, status="SUCCESS", structured_output=None, error="",
            conv_id="conv-11111111-aaaa", uncached=100, cached=400, output=60, thinking=25):
    body = {"conversation_id": conv_id, "status": status, "response": response, "num_turns": 1,
            "usage": {"input_tokens": uncached, "output_tokens": output,
                      "thinking_tokens": thinking, "cache_read_tokens": cached,
                      "total_tokens": uncached + output}}
    if structured_output is not None:
        body["structured_output"] = structured_output
    if error:
        body["error"] = error
    return {"event": "result", "result": body}


def _search_step(query, output=None, *, error=None):
    info = {"name": "search_web", "parameters": {"query": query}}
    if output is not None:
        info["output"] = output
    if error is not None:
        info["error"] = error
    return {"event": "step_update", "step_update": {
        "step_index": 2, "state": "DONE", "step_type": "tool", "tool_name": "search_web",
        "tool_info": info}}


@pytest.fixture(autouse=True)
def _reset_state(monkeypatch):
    monkeypatch.setattr(antigravity_cli, "_status", None)
    monkeypatch.setattr(antigravity_cli, "_paused", None)


def _fake_agy(tmp_path: Path, monkeypatch, scenario: dict, *, clock=lambda: NOW,
              config: dict | None = None):
    place = tmp_path / "fake-agy"
    place.mkdir(exist_ok=True)
    script = place / "agy.py"
    script.write_text(FAKE_AGY, encoding="utf-8")
    (place / "scenario.json").write_text(json.dumps(scenario), encoding="utf-8")
    monkeypatch.setenv("JOBCU_FAKE_AGY", str(place))
    cfg = tmp_path / "user-agy-settings.json"
    if config is not None:
        cfg.write_text(json.dumps(config), encoding="utf-8")
    return AntigravityCLI([sys.executable, str(script)], now=clock, config_path=cfg), place


def _settings(**changes) -> Settings:
    settings = Settings()
    settings.ai = AISettings(**{"provider": "gemini_plan", "model": "gemini-4-hydrogen",
                                **changes})
    return settings


def test_environment_strips_keys_cloud_and_adc_variables():
    env = plan_environment(base={
        "PATH": "/usr/bin",
        "GEMINI_API_KEY": "fake-key",
        "GOOGLE_API_KEY": "fake-google",
        "GOOGLE_GEMINI_BASE_URL": "https://proxy.example",
        "GOOGLE_APPLICATION_CREDENTIALS": "/tmp/adc.json",
        "GOOGLE_CLOUD_PROJECT": "proj-1",
        "AGY_ADC_AUTH": "true",
        "AGY_ACCOUNT": "work",
        "ANTIGRAVITY_TOKEN": "tok",
        "VERTEX_LOCATION": "us",
        "CLOUD_SDK_CONFIG": "/tmp/gcloud",
        "KEEP_ME": "yes",
    })
    assert env["KEEP_ME"] == "yes" and env["PATH"] == "/usr/bin"
    assert env["NO_COLOR"] == "1" and env["AGY_CLI_GRAPHICS"] == "off"
    for forbidden in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GEMINI_BASE_URL",
                      "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_CLOUD_PROJECT",
                      "AGY_ADC_AUTH", "AGY_ACCOUNT", "ANTIGRAVITY_TOKEN",
                      "VERTEX_LOCATION", "CLOUD_SDK_CONFIG"):
        assert forbidden not in env


def test_find_agy_rejects_windows_script_shims_and_finds_exe(tmp_path, monkeypatch):
    monkeypatch.setattr(antigravity_cli.Path, "home", staticmethod(lambda: tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    shim = tmp_path / "Local" / "agy.cmd"
    shim.parent.mkdir(parents=True)
    shim.write_text("@echo off\n")
    monkeypatch.setattr(antigravity_cli.shutil, "which", lambda name: str(shim))
    assert find_agy(windows=True) == (None, True)
    exe = tmp_path / "Local" / "agy" / "bin" / "agy.exe"
    exe.parent.mkdir(parents=True)
    exe.write_text("exe")
    assert find_agy(windows=True) == ([str(exe)], False)


def test_terminal_command_uses_full_path_when_not_on_path(monkeypatch):
    monkeypatch.setattr(antigravity_cli.shutil, "which", lambda name: None)
    assert terminal_command(["/Users/robin/.local/bin/agy"], "login",
                            home="/Users/robin", windows=False) == "~/.local/bin/agy login"
    assert terminal_command(["C:\\Users\\Robin Lee\\AppData\\Local\\agy\\bin\\agy.exe"], "login",
                            windows=True) == (
        '& "C:\\Users\\Robin Lee\\AppData\\Local\\agy\\bin\\agy.exe" login')


def test_parse_models_collapses_effort_suffixes_and_skips_orchestrator_and_third_party():
    assert parse_models(MODELS_TEXT) == {
        "gemini-helium": "Gemini Helium",
        "gemini-4-hydrogen": "Gemini 4 Hydrogen",
        "gemini-4-carbon": "Gemini 4 Carbon",
        "gemini-4-neon": "Gemini 4 Neon",
    }
    assert list(parse_models(MODELS_TEXT))[0] == "gemini-helium"


def test_check_handles_missing_old_signed_out_paid_and_ready_states(tmp_path, monkeypatch):
    monkeypatch.setattr(antigravity_cli, "find_agy", lambda **kw: (None, False))
    assert AntigravityCLI().check()["problem"] == MSG_NOT_FOUND
    monkeypatch.setattr(antigravity_cli, "find_agy", lambda **kw: (None, True))
    assert AntigravityCLI().check()["problem"] == MSG_SHIM

    cli, _ = _fake_agy(tmp_path, monkeypatch, {"version": "1.5.20"})
    old = cli.check()
    assert old["installed"] and not old["ready"] and "1.5.20" in old["problem"]

    cli, _ = _fake_agy(tmp_path, monkeypatch, {"login_stdout": "Not signed in.", "login_exit": 1})
    assert cli.check()["problem"] == MSG_SIGN_IN.replace('"agy login"',
                                                         f'"{cli.check()["sign_in_command"]}"')

    for stdout in ("Signed in via Gemini API key (GEMINI_API_KEY).",
                   "Signed in as robin@example.com (Google Cloud).",
                   "Signed in as robin@example.com (Gemini Enterprise)."):
        cli, _ = _fake_agy(tmp_path, monkeypatch, {"login_stdout": stdout, "login_exit": 0})
        status = cli.check()
        assert not status["ready"] and "pay-per-use" in status["problem"].lower()

    cli, _ = _fake_agy(tmp_path, monkeypatch, {
        "usage_exit": 2,
        "usage_stderr": "error: usage is not available with a Gemini API key",
    })
    assert "pay-per-use" in cli.check()["problem"].lower()

    cli, _ = _fake_agy(tmp_path, monkeypatch, {
        "usage_payload": {"status": "SUCCESS", "command": {"data": {"groups": []}}},
    })
    assert cli.check()["problem"] == MSG_NO_QUOTA

    cli, _ = _fake_agy(tmp_path, monkeypatch, {"usage_payload": USAGE_OK},
                       config={"useG1Credits": True})
    ready = cli.check()
    assert ready["ready"] and ready["version"] == "1.5.31"
    assert ready["email"] == "robin@example.com" and ready["extra_usage"] is True
    assert [(m["label"], m["percent"]) for m in ready["usage"]] == [
        ("this 5-hour window", 25), ("this week", 10)]


def test_complete_json_uses_single_turn_fast_path_and_cleans_conversation(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "must-not-leak")
    monkeypatch.setenv("AGY_ADC_AUTH", "true")
    monkeypatch.setenv("JOBCU_OTHER", "kept")
    cli, place = _fake_agy(tmp_path, monkeypatch, {
        "runs": [{
            "events": [
                _init("conv-aaaa1111-bbbb", mode="strict"),
                _result('{"ok": true, "word": "jobcu", "note": null}',
                        conv_id="conv-aaaa1111-bbbb", uncached=120, cached=880,
                        output=90, thinking=50),
            ],
        }],
    })
    adapter = GeminiPlanAdapter(cli=cli)
    reply = adapter.complete_json(model="gemini-4-hydrogen", system="Be brief.", prompt="Ping",
                                  schema=SCHEMA, schema_name="Probe", effort="minimal",
                                  max_output_tokens=500)
    assert json.loads(reply.text) == {"ok": True, "word": "jobcu", "note": None}
    # `agy` reports non-cached `input_tokens`, so total input is uncached + cached.
    assert reply.usage.input_tokens == 1000
    assert reply.usage.cached_input_tokens == 880
    assert reply.usage.output_tokens == 90
    assert reply.usage.reasoning_tokens == 50

    seen = json.loads((place / "run-0.json").read_text(encoding="utf-8"))
    assert "--json-schema" not in seen["args"]
    assert ["--model", "gemini-4-hydrogen", "--effort", "low"] == seen["args"][-4:]
    assert seen["settings"] == session_settings(research=False)
    assert seen["folder"] == []
    assert seen["env"] == {"NO_COLOR": "1", "AGY_CLI_GRAPHICS": "off", "AGY_CLI_OSC94": "off",
                           "JOBCU_OTHER": "kept"}
    sent = json.loads(seen["stdin"])
    assert sent["event"] == "user" and "Ping" in sent["message"]["content"]
    assert not (place / "run-1.json").exists()
    assert json.loads((place / "cleaned.json").read_text()) == [["--yes", "conv-aaaa1111-bbbb"]]


def test_complete_json_falls_back_to_json_schema_and_combines_usage(tmp_path, monkeypatch):
    cli, place = _fake_agy(tmp_path, monkeypatch, {
        "runs": [
            {"events": [_init("conv-11110001"), _result("not json at all",
                                                        conv_id="conv-11110001",
                                                        uncached=50, cached=100, output=10)]},
            {"events": [_init("conv-11110002"),
                        _result('{"ok":true,"word":"jobcu","note":null}',
                                structured_output={"ok": True, "word": "jobcu", "note": None},
                                conv_id="conv-11110002", uncached=70, cached=200, output=20)]},
        ],
    })
    reply = GeminiPlanAdapter(cli=cli).complete_json(
        model="gemini-4-hydrogen-low", system="", prompt="Ping", schema=SCHEMA,
        schema_name="Probe", effort="high", max_output_tokens=500)
    assert json.loads(reply.text) == {"ok": True, "word": "jobcu", "note": None}
    assert reply.usage.input_tokens == 420 and reply.usage.cached_input_tokens == 300
    assert reply.usage.output_tokens == 30
    first = json.loads((place / "run-0.json").read_text())
    second = json.loads((place / "run-1.json").read_text())
    assert "--effort" not in first["args"]  # explicit `-low` slug is preserved
    assert "--json-schema" not in first["args"] and "--json-schema" in second["args"]
    assert second["schema"] == SCHEMA
    assert json.loads((place / "cleaned.json").read_text()) == [
        ["--yes", "conv-11110001"], ["--yes", "conv-11110002"]]


def test_complete_json_rejects_wrong_schema_type_including_bool_for_int(tmp_path, monkeypatch):
    int_schema = {"type": "object", "properties": {"n": {"type": "integer"}},
                  "required": ["n"], "additionalProperties": False}
    cli, place = _fake_agy(tmp_path, monkeypatch, {
        "runs": [
            {"events": [_init("conv-22220001"), _result('{"n": true}', conv_id="conv-22220001")]},
            {"events": [_init("conv-22220002"),
                        _result("", structured_output=None, conv_id="conv-22220002")]},
        ],
    })
    with pytest.raises(AIInvalidOutput) as exc:
        GeminiPlanAdapter(cli=cli).complete_json(
            model="gemini-4-hydrogen", system="", prompt="N", schema=int_schema,
            schema_name="N", effort="low", max_output_tokens=100)
    assert exc.value.usage is not None and exc.value.usage.input_tokens == 1000
    assert (place / "run-1.json").exists()


def test_complete_json_refuses_unsafe_permission_mode_and_still_cleans(tmp_path, monkeypatch):
    cli, place = _fake_agy(tmp_path, monkeypatch, {
        "runs": [{"events": [_init("conv-unsafe01", mode="always-proceed"),
                             _result('{"ok": true}', conv_id="conv-unsafe01")]}],
    })
    with pytest.raises(AIAuthError) as exc:
        GeminiPlanAdapter(cli=cli).complete_json(
            model="gemini-4-hydrogen", system="", prompt="Ping", schema=SCHEMA,
            schema_name="Probe", effort="low", max_output_tokens=100)
    assert exc.value.message == MSG_PERMISSIONS
    assert json.loads((place / "cleaned.json").read_text()) == [["--yes", "conv-unsafe01"]]


def test_research_extracts_tool_output_sources_and_falls_back_only_to_redirect_links(
        tmp_path, monkeypatch):
    # 1. Tool output present: uses real URLs from tool_info.output.
    cli, place = _fake_agy(tmp_path, monkeypatch, {
        "runs": [{"events": [
            _init("conv-res00001", mode="request-review"),
            _search_step("acme careers", "Sources:\n[1] [Acme](https://acme.example/jobs/1)\n"),
            _result("Acme has a role.", conv_id="conv-res00001"),
        ]}],
    })
    reply = GeminiPlanAdapter(cli=cli).research(
        model="gemini-4-hydrogen", system="Check.", prompt="Find role.", max_searches=3,
        max_output_tokens=500, effort="low")
    assert [(s.url, s.title) for s in reply.sources] == [("https://acme.example/jobs/1", "Acme")]
    assert reply.usage.web_searches == 1 and reply.search_steps == 1
    seen = json.loads((place / "run-0.json").read_text())
    assert seen["settings"] == session_settings(research=True)

    # 2. Tool output omitted (agy 1.5.31): takes signed grounding redirect links, never plain URLs.
    cli, _ = _fake_agy(tmp_path, monkeypatch, {
        "runs": [{"events": [
            _init("conv-res00002", mode="request-review"),
            _search_step("geonames about"),
            _result(f"See [geonames.org]({SAMPLE_REDIRECT}) and https://ungrounded.example/page.",
                    conv_id="conv-res00002"),
        ]}],
    })
    reply = GeminiPlanAdapter(cli=cli).research(
        model="gemini-4-hydrogen", system="Check.", prompt="Find.", max_searches=2,
        max_output_tokens=500)
    assert [(s.url, s.title) for s in reply.sources] == [(SAMPLE_REDIRECT, "geonames.org")]
    assert livepostings.names_no_page(reply.sources[0])
    assert livepostings.names_no_page(Source(SAMPLE_REDIRECT, ""))

    # 3. No search_web call: ignores even redirect URLs written from memory.
    cli, _ = _fake_agy(tmp_path, monkeypatch, {
        "runs": [{"events": [
            _init("conv-res00003", mode="request-review"),
            _result(f"From memory: [example.org]({SAMPLE_REDIRECT})", conv_id="conv-res00003"),
        ]}],
    })
    reply = GeminiPlanAdapter(cli=cli).research(
        model="gemini-4-hydrogen", system="Check.", prompt="Find.", max_searches=2,
        max_output_tokens=500)
    assert reply.sources == [] and reply.usage.web_searches == 0


def test_quota_limit_reads_reset_time_and_pauses_without_spawning_again(tmp_path, monkeypatch):
    exhausted = json.loads(json.dumps(USAGE_OK))
    exhausted["command"]["data"]["groups"][0]["buckets"][1]["remaining_fraction"] = 0.0
    cli, place = _fake_agy(tmp_path, monkeypatch, {
        "usage_payload": exhausted,
        "runs": [{"events": [_init("conv-lim00001"),
                             _result("", status="ERROR", error="RESOURCE_EXHAUSTED: 5-hour limit",
                                     conv_id="conv-lim00001")], "exit": 1}],
    })
    adapter = GeminiPlanAdapter(cli=cli)
    with pytest.raises(AIPlanLimit) as first:
        adapter.complete_json(model="gemini-4-hydrogen", system="", prompt="A", schema=SCHEMA,
                              schema_name="P", effort="low", max_output_tokens=100)
    assert first.value.manage_url == USAGE_PAGE and "until" in first.value.message
    with pytest.raises(AIPlanLimit):
        adapter.complete_json(model="gemini-4-hydrogen", system="", prompt="B", schema=SCHEMA,
                              schema_name="P", effort="low", max_output_tokens=100)
    assert not (place / "run-1.json").exists()


@pytest.mark.parametrize(("events", "stderr", "expected", "snippet"), [
    ([_init(), _result("", status="ERROR", error="HTTP 429 too many requests")], "",
     AIRateLimited, ""),
    ([_init(), _result("", status="ERROR", error="authentication required")], "",
     AIAuthError, MSG_SIGN_IN_AGAIN),
    ([_init(), _result("", status="ERROR", error="PERMISSION_DENIED: account suspended")], "",
     AIAuthError, MSG_ACCESS_DENIED),
    ([_init(), _result("", status="ERROR", error="invalid model selection: bad")], "",
     AIModelNotFound, ""),
    ([_init(), _result("", status="ERROR", error="blocked by safety policy")], "",
     AIRefused, ""),
    ([], "flag provided but not defined: --settings", AIAuthError, MSG_TOO_OLD),
    ([_init(), _result("", status="CANCELED")], "", AIUnavailable, ""),
])
def test_errors_map_to_jobcu_ai_errors(tmp_path, monkeypatch, events, stderr, expected, snippet):
    cli, _ = _fake_agy(tmp_path, monkeypatch,
                       {"runs": [{"events": events, "stderr": stderr, "exit": 1}]})
    with pytest.raises(expected) as exc:
        GeminiPlanAdapter(cli=cli).complete_json(
            model="gemini-4-hydrogen", system="", prompt="P", schema=SCHEMA,
            schema_name="P", effort="low", max_output_tokens=100)
    if snippet:
        assert snippet in exc.value.message


def test_orchestrator_and_third_party_models_are_refused():
    adapter = GeminiPlanAdapter()
    for bad in ("gemini-pro-orchestrator-neon", "gemini-low", "claude-sonnet-5-5",
                "gpt-6.2-sol", ""):
        with pytest.raises(AIModelNotFound) as exc:
            adapter.complete_json(model=bad, system="", prompt="P", schema=SCHEMA,
                                  schema_name="P", effort="low", max_output_tokens=100)
        assert exc.value.message == MSG_MODEL


def test_list_models_falls_back_to_plan_models_when_empty(tmp_path, monkeypatch):
    cli, _ = _fake_agy(tmp_path, monkeypatch, {"models_stdout": MODELS_TEXT})
    adapter = GeminiPlanAdapter(cli=cli)
    assert adapter.list_models() == [
        "gemini-helium", "gemini-4-hydrogen", "gemini-4-carbon", "gemini-4-neon",
    ]
    assert adapter.model_labels["gemini-helium"] == "Gemini Helium"
    assert adapter.model_labels["gemini-4-hydrogen"] == "Gemini 4 Hydrogen"

    cli, _ = _fake_agy(tmp_path, monkeypatch, {"models_stdout": ""})
    assert GeminiPlanAdapter(cli=cli).list_models() == list(PLAN_MODELS)


def test_checkpoint_stops_a_running_agy_process_promptly(tmp_path, monkeypatch):
    cli, _ = _fake_agy(tmp_path, monkeypatch, {
        "runs": [{"events": [_init("conv-stop0001")], "delay": 10}],
    })
    started = time.monotonic()

    class Stopped(RuntimeError):
        pass

    def stop():
        if time.monotonic() - started > 0.2:
            raise Stopped()

    with pytest.raises(Stopped):
        cli.run(["--model", "gemini-4-hydrogen"], prompt="Wait", checkpoint=stop)
    assert time.monotonic() - started < 5.0


def test_client_caps_gemini_plan_to_one_request_at_a_time():
    active = peak = 0
    lock = threading.Lock()
    client = AIClient(_settings(), KeyStore())
    assert client.parallel_requests == 1 and client.at_once(can_wait=True) == 1

    def work(item):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.05)
        with lock:
            active -= 1
        return item * 2

    assert in_parallel(client, work, [1, 2, 3, 4], can_wait=True) == [2, 4, 6, 8]
    assert peak == 1


def test_settings_api_models_setup_check_usage_and_meter_logging(tmp_path, monkeypatch, caplog):
    cli, _ = _fake_agy(tmp_path, monkeypatch, {
        "usage_payload": USAGE_OK,
        "models_stdout": MODELS_TEXT,
        "runs": [{"events": [
            _init("conv-check001"),
            _result('{"ok": true, "word": "jobcu"}', conv_id="conv-check001",
                    uncached=100, cached=200, output=20),
        ]}],
    })
    monkeypatch.setattr("jobcu.gemini_plan_api.AntigravityCLI", lambda: cli)
    monkeypatch.setattr("jobcu.ai.providers.AntigravityCLI", lambda: cli)
    monkeypatch.setattr("jobcu.ai.gemini_plan_adapter.AntigravityCLI", lambda: cli)
    monkeypatch.setattr("jobcu.ai.antigravity_cli.AntigravityCLI", lambda: cli)

    # Plan strips any separate paid research provider.
    ai = AISettings(provider="gemini_plan", model="gemini-4-hydrogen",
                    research_provider="gemini", research_model="gemini-4-hydrogen")
    assert ai.research_provider is None and ai.research_model == ""

    http = TestClient(create_app(), base_url="http://127.0.0.1:8765")
    data = http.get("/api/settings").json()
    plan = next(item for item in data["providers"] if item["id"] == "gemini_plan")
    assert plan["plan"] is True and plan["can_research"] is True
    assert data["gemini_plan"]["checked"] is False
    assert data["gemini_plan"]["usage_page"] == USAGE_PAGE

    checked = http.post("/api/gemini-plan/check", headers=HEADERS).json()
    assert checked["ready"] is True and checked["email"] == "robin@example.com"
    assert http.get("/api/gemini-plan").json()["ready"] is True

    listed = http.post("/api/ai/models", json={"provider": "gemini_plan"}, headers=HEADERS).json()
    assert listed["models"] == [
        "gemini-helium", "gemini-4-hydrogen", "gemini-4-carbon", "gemini-4-neon",
    ]
    assert listed["labels"]["gemini-helium"] == "Gemini Helium"
    assert listed["labels"]["gemini-4-neon"] == "Gemini 4 Neon"

    usage_log = UsageLog()
    probe = check_setup(_settings(), KeyStore(), usage_log=usage_log)
    assert probe.ok is True
    used = usage_log.this_month()
    assert {(item.provider, item.model) for item in used} == {("gemini_plan", "gemini-4-hydrogen")}
    assert estimate_cost(used, []) == (0.0, True)

    with caplog.at_level("INFO", logger="jobcu.search"):
        search.log_plan_meters(9, "start", _settings())
    assert ("Search 9: Gemini plan at the start: this 5-hour window 25%, this week 10%"
            in [record.getMessage() for record in caplog.records])


def test_base_adapter_generate_validates_strict_schema_end_to_end(tmp_path, monkeypatch):
    class Pair(BaseModel):
        ok: bool
        word: str
        note: str | None

    cli, _ = _fake_agy(tmp_path, monkeypatch, {
        "usage_payload": USAGE_OK,
        "runs": [{"events": [_init("conv-e2e00001"),
                             _result('```json\n{"ok": true, "word": "hi", "note": "x"}\n```',
                                     conv_id="conv-e2e00001")]}],
    })
    monkeypatch.setattr("jobcu.ai.providers.AntigravityCLI", lambda: cli)
    monkeypatch.setattr("jobcu.ai.gemini_plan_adapter.AntigravityCLI", lambda: cli)
    answer = AIClient(_settings(), KeyStore()).generate(
        Pair, step="scoring", system="Sys", prompt="P", max_output_tokens=200)
    assert answer == Pair(ok=True, word="hi", note="x")


def test_structured_calls_use_shorter_idle_timeout_than_research_calls(tmp_path, monkeypatch):
    from jobcu.ai import antigravity_cli

    script = tmp_path / "slow-agy.py"
    script.write_text(
        "import json, sys, time\n"
        "delay = float(sys.argv[sys.argv.index('--delay') + 1])\n"
        "sys.stdin.read()\n"
        "time.sleep(delay)\n"
        "print(json.dumps({'event': 'init', 'conversation_id': 'conv-slow0001',"
        " 'init': {'permission_mode': 'request-review'}}), flush=True)\n"
        "print(json.dumps({'event': 'result', 'conversation_id': 'conv-slow0001',"
        " 'result': {'status': 'SUCCESS', 'response': 'ok'}}), flush=True)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(antigravity_cli, "STRUCTURED_IDLE_SECONDS", 0.4)
    monkeypatch.setattr(antigravity_cli, "IDLE_SECONDS", 5.0)
    cli = AntigravityCLI(command=[sys.executable, str(script)])
    with pytest.raises(AIUnavailable):
        cli.run(["--delay", "1.5"], prompt="hi", research=False)
    report = cli.run(["--delay", "0.7"], prompt="hi", research=True)
    assert (report.result or {}).get("response") == "ok"
