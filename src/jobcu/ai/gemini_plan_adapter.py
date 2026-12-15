"""Gemini models on the person's own Google AI / Gemini plan, through their own Antigravity CLI
(`antigravity_cli.py`) instead of a paid API key.

Each request is one headless `agy` run (antigravity_cli.py keeps every run on the personal plan,
one at a time, with local/network tools denied):
- structured answers ask once for plain JSON matching the compact schema (without `--json-schema`),
  check that the parsed JSON matches the schema shape locally, and fall back to `--json-schema`
  (`structured_output`) only when it doesn't. Live measurement on `agy` 1.5.31 (2026-12-15) showed
  passing `--json-schema` unconditionally adds a second turn that re-emits the entire JSON answer
  (doubling visible output tokens and latency), whereas prompt-guided JSON succeeds in one turn;
- research runs with `toolPermission: "request-review"` (local files, commands, MCP, browser and
  `read_url` still denied) so `search_web` can run. Sources come from `tool_info.output` when
  present; on `agy` 1.5.31, which omits `tool_info.output` for `search_web`, only signed Google
  grounding redirect links (`vertexaisearch.cloud.google.com/grounding-api-redirect/...`) echoed
  after a completed `search_web` tool call are extracted — never ordinary URLs from prose. Because
  `applications.search_link` marks those redirect links as naming no page, direct-posting look-ups
  skip cleanly after one check, matching the native Gemini API;
- `agy` reports `input_tokens` excluding `cache_read_tokens` and `output_tokens` including
  `thinking_tokens`, so total input is `input_tokens + cache_read_tokens`.
"""

import json
import re

from jobcu.ai.antigravity_cli import (
    MSG_LIMIT,
    MSG_SIGN_IN_AGAIN,
    PLAN_MODELS,
    AntigravityCLI,
    RunReport,
    has_effort_suffix,
    pause,
    plan_model_problem,
)
from jobcu.ai.base import (
    MSG_RATE_LIMITED,
    MSG_REFUSED,
    MSG_UNAVAILABLE,
    AIAuthError,
    AIError,
    AIInvalidOutput,
    AIModelNotFound,
    AIRateLimited,
    AIRefused,
    AIUnavailable,
    ProviderAdapter,
    RawReply,
    ResearchReply,
    Source,
    Usage,
    unique_sources,
)
from jobcu.ai.schema import extract_json
from jobcu.settings import Effort

MSG_FORMAT = "Antigravity CLI didn't give an answer in the format Jobcu needs."
MSG_NOT_IN_PLAN = ("This model can't be used with your Gemini plan in Antigravity CLI. Please "
                   "pick another one from the model list.")
MSG_ACCESS_DENIED = ("Antigravity says this account can't access the service right now (for "
                     "example, access suspended or ineligible). Check Antigravity or its terms "
                     "and appeal link before continuing.")
MSG_STOPPED = "Antigravity CLI stopped without an answer."
MSG_TOO_OLD = ("Your Antigravity CLI doesn't take Jobcu's requests. In a terminal, run \"agy "
               "update\", then try again.")

_REDIRECT_PREFIX = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/"
_MD_REDIRECT = re.compile(
    r"\[([^\]]{1,120})\]\((https://vertexaisearch\.cloud\.google\.com/grounding-api-redirect/"
    r"[A-Za-z0-9_=-]{40,})\)"
)
_BARE_REDIRECT = re.compile(
    r"https://vertexaisearch\.cloud\.google\.com/grounding-api-redirect/[A-Za-z0-9_=-]{40,}"
)
_SITE_NAME = re.compile(r"(?:[a-z0-9-]+\.)+[a-z]{2,}")

_AUTH_MARKERS = (
    "authentication required", "not signed in", "not logged in", "unauthenticated",
    "login expired", "token expired", "invalid_grant", "please sign in", "please run agy login",
    "status 401", "http 401", " 401 ",
)
_DENIED_MARKERS = (
    "permission_denied", "permissiondenied", "suspended", "not eligible", "ineligible",
    "terms of service", "account is disabled", "age verification", "status 403", "http 403",
)
_QUOTA_MARKERS = (
    "resource_exhausted", "quota", "weekly limit", "five hour limit", "five-hour limit",
    "5-hour limit", "usage limit", "reached your limit", "hit your limit", "out of credits",
    "insufficient credits", "allowance",
)
_RATE_MARKERS = ("rate limit", "rate_limit", "too many requests", "slow down", "status 429",
                 "http 429")
_MODEL_MARKERS = (
    "invalid model selection", "not recognized as a known model", "model not found",
    "not available on your plan", "requires a paid google ai", "unknown model",
)
_REFUSAL_MARKERS = ("safety", "blocked by", "refused", "cannot fulfill", "content policy")
_OLD_FLAG_MARKERS = ("flag provided but not defined", "unknown flag", "unknown option")


class GeminiPlanAdapter(ProviderAdapter):
    can_search_the_web = True
    max_parallel_requests = 1

    def __init__(self, api_key: str = "", base_url: str = "", timeout: float = 180.0, *,
                 cli: AntigravityCLI | None = None) -> None:
        # No key: `agy` is signed in with the person's Google account, which Jobcu never sees.
        super().__init__("", timeout=timeout)
        self.cli = cli or AntigravityCLI()
        self.model_labels = dict(PLAN_MODELS)
        self._checkpoint = lambda: None

    def configure_request_recovery(self, context) -> None:
        # Nothing is kept server-side to resume; the checkpoint lets Stop terminate `agy` promptly.
        self._checkpoint = context.checkpoint

    def complete_json(self, *, model: str, system: str, prompt: str, schema: dict,
                      schema_name: str, effort: Effort | None,
                      max_output_tokens: int) -> RawReply:
        args = _model_args(model, effort)
        first = self._run(args, prompt=_structured_prompt(system, prompt, schema), research=False)
        usage = report_usage(first)
        parsed = _valid_json_answer(str((first.result or {}).get("response") or ""), schema)
        if parsed is not None:
            return RawReply(text=json.dumps(parsed, ensure_ascii=False), usage=usage)

        # Prompt-guided JSON missed the schema: retry once with `agy`'s own `--json-schema`
        # enforcement and combine both runs' usage so nothing is hidden.
        try:
            second = self._run(args, prompt=_structured_prompt(system, prompt, None),
                               research=False, schema=schema)
        except AIError as exc:
            exc.usage = usage + exc.usage if exc.usage is not None else usage
            raise
        usage = usage + report_usage(second)
        answer = (second.result or {}).get("structured_output")
        if answer is None:
            error = AIInvalidOutput(MSG_FORMAT, _detail(second))
            error.usage = usage
            raise error
        return RawReply(text=json.dumps(answer, ensure_ascii=False), usage=usage)

    def research(self, *, model: str, system: str, prompt: str, max_searches: int,
                 max_output_tokens: int, effort: Effort | None = None,
                 fetch_pages: bool = True) -> ResearchReply:
        allowed = max(1, max_searches)
        full_prompt = _research_prompt(system, prompt, allowed)
        report = self._run(_model_args(model, effort), prompt=full_prompt, research=True)
        usage = report_usage(report)
        text = str((report.result or {}).get("response") or "")
        found = [Source(url, title) for call in report.searches for url, title in call.pages]
        read = [Source(url) for url in report.fetched]
        if report.searches and not found and not read:
            # `agy` 1.5.31 omits `tool_info.output` on `search_web`. Only signed Google grounding
            # redirect URLs echoed after an actual completed `search_web` call are taken here;
            # ordinary URLs in prose are never accepted as provider sources.
            found = _grounding_redirect_sources(text)
        usage.web_searches = len(report.searches)
        return ResearchReply(
            text=text,
            sources=unique_sources(read + found),
            usage=usage,
            citations=None,
            search_steps=len(report.searches),
            search_results=unique_sources(found),
        )

    def list_models(self) -> list[str]:
        """Gemini models available to the signed-in account, for the model picker (no AI call)."""
        models = self.cli.list_models()
        self.model_labels = dict(models)
        return list(models)

    def _run(self, args: list[str], *, prompt: str, research: bool,
             schema: dict | None = None) -> RunReport:
        report = self.cli.run(args, prompt=prompt, research=research, schema=schema,
                              checkpoint=self._checkpoint)
        failure = self._failure(report)
        if failure is not None:
            if report.result is not None:
                failure.usage = report_usage(report)
            raise failure
        return report

    def _failure(self, report: RunReport) -> AIError | None:
        result = report.result or {}
        status = str(result.get("status") or "").upper()
        error_text = str(result.get("error") or "").strip()
        if report.result is not None and status == "SUCCESS" and not error_text:
            return None
        detail = _detail(report)
        combined = f" {error_text} {report.stderr} ".lower()
        if report.result is None and report.init is None and _has_any(combined, _OLD_FLAG_MARKERS):
            return AIAuthError(MSG_TOO_OLD, detail)
        if _has_any(combined, _QUOTA_MARKERS):
            reset_at = self.cli.refresh_quota_reset()
            return pause(MSG_LIMIT, reset_at, self.cli.now(), detail)
        if _has_any(combined, _RATE_MARKERS):
            return AIRateLimited(MSG_RATE_LIMITED, detail)
        if _has_any(combined, _AUTH_MARKERS):
            return AIAuthError(MSG_SIGN_IN_AGAIN, detail)
        if _has_any(combined, _DENIED_MARKERS):
            return AIAuthError(MSG_ACCESS_DENIED, detail)
        if _has_any(combined, _MODEL_MARKERS):
            return AIModelNotFound(MSG_NOT_IN_PLAN, detail)
        if _has_any(combined, _REFUSAL_MARKERS):
            return AIRefused(MSG_REFUSED, detail)
        if report.result is None or status in {"CANCELED", "INTERRUPTED", "WAITING"}:
            return AIUnavailable(MSG_STOPPED, detail)
        return AIUnavailable(MSG_UNAVAILABLE, detail)


def _model_args(model: str, effort: Effort | None) -> list[str]:
    problem = plan_model_problem(model)
    if problem:
        raise AIModelNotFound(problem)
    chosen = model.strip()
    args = ["--model", chosen]
    if effort and not has_effort_suffix(chosen):
        # Antigravity CLI's lowest effort level is "low" (no "minimal").
        args += ["--effort", "low" if effort == "minimal" else effort]
    return args


def _structured_prompt(system: str, prompt: str, schema: dict | None) -> str:
    parts = [system.strip()] if system.strip() else []
    parts.append("Do not call any tools, read or write files, or run commands.")
    if schema is not None:
        encoded = json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
        parts.append("Respond with ONLY a single valid JSON object matching this exact JSON "
                     f"Schema (no markdown fences, no extra text):\n{encoded}")
    else:
        parts.append("Respond with ONLY a single valid JSON object matching the required JSON "
                     "schema.")
    parts.append(prompt)
    return "\n\n".join(parts)


def _research_prompt(system: str, prompt: str, allowed: int) -> str:
    parts = [system.strip()] if system.strip() else []
    parts.append(
        f"Use only the search_web tool (at most {allowed} search"
        f"{'es' if allowed != 1 else ''}). Do not run commands, read or write files, or open a "
        "browser. Include the exact markdown source links returned by search_web (do not invent "
        "URLs)."
    )
    parts.append(prompt)
    return "\n\n".join(parts)


def _valid_json_answer(text: str, schema: dict) -> dict | None:
    if not text.strip():
        return None
    try:
        parsed = extract_json(text)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) and _matches_schema(parsed, schema) else None


def _matches_schema(value: object, schema: object) -> bool:
    """Lightweight check for Jobcu's `strict_json_schema` subset before falling back to
    `--json-schema`. Pydantic still runs full validation afterwards."""
    if not isinstance(schema, dict):
        return True
    if "anyOf" in schema and isinstance(schema["anyOf"], list):
        if not any(_matches_schema(value, branch) for branch in schema["anyOf"]):
            return False
    if "oneOf" in schema and isinstance(schema["oneOf"], list):
        if sum(_matches_schema(value, branch) for branch in schema["oneOf"]) != 1:
            return False
    if "const" in schema and value != schema["const"]:
        return False
    if "enum" in schema and isinstance(schema["enum"], list) and value not in schema["enum"]:
        return False
    expected = schema.get("type")
    if expected is not None:
        types = expected if isinstance(expected, list) else [expected]
        if not any(_matches_type(value, kind) for kind in types):
            return False
    if isinstance(value, dict):
        required = schema.get("required") or ()
        if any(key not in value for key in required):
            return False
        properties = schema.get("properties")
        properties = properties if isinstance(properties, dict) else {}
        if schema.get("additionalProperties") is False:
            if any(key not in properties for key in value):
                return False
        for key, item in value.items():
            if key in properties and not _matches_schema(item, properties[key]):
                return False
    elif isinstance(value, list) and "items" in schema:
        if not all(_matches_schema(item, schema["items"]) for item in value):
            return False
    return True


def _matches_type(value: object, kind: object) -> bool:
    if kind == "null":
        return value is None
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == "string":
        return isinstance(value, str)
    if kind == "array":
        return isinstance(value, list)
    if kind == "object":
        return isinstance(value, dict)
    return True


def _grounding_redirect_sources(text: str) -> list[Source]:
    """Extract only signed Google grounding redirect links from `text`, keeping a label as title
    only when it looks like a plain site hostname (matching `GeminiAdapter`)."""
    if _REDIRECT_PREFIX not in text:
        return []
    sources: list[Source] = []
    seen: set[str] = set()
    for label, url in _MD_REDIRECT.findall(text):
        cleaned = label.strip().lower().removeprefix("www.")
        title = label.strip() if _SITE_NAME.fullmatch(cleaned) else ""
        if url not in seen:
            seen.add(url)
            sources.append(Source(url, title))
    for url in _BARE_REDIRECT.findall(text):
        if url not in seen:
            seen.add(url)
            sources.append(Source(url, ""))
    return sources


def report_usage(report: RunReport) -> Usage:
    """Turn `agy`'s result `usage` object into Jobcu's `Usage`. `agy` reports `input_tokens`
    excluding `cache_read_tokens`, and `output_tokens` including `thinking_tokens`."""
    usage = (report.result or {}).get("usage")
    if not isinstance(usage, dict):
        return Usage(unreported_requests=1)
    uncached = _count(usage.get("input_tokens"))
    cached = _count(usage.get("cache_read_tokens"))
    return Usage(
        input_tokens=uncached + cached,
        output_tokens=_count(usage.get("output_tokens")),
        cached_input_tokens=cached,
        reasoning_tokens=_count(usage.get("thinking_tokens")),
    )


def _count(value: object) -> int:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def _has_any(text: str, markers: tuple[str, ...]) -> bool:
    return any(marker in text for marker in markers)


def _detail(report: RunReport) -> str:
    """For the log: `agy`'s own status and error text, never the prompt."""
    result = report.result or {}
    parts = [f"status={result.get('status') or '-'}", f"exit={report.exit_code}"]
    if result.get("error"):
        parts.append(f"error={str(result['error'])[:200]!r}")
    if report.stderr.strip():
        parts.append(f"stderr={report.stderr.strip()[-200:]!r}")
    return " ".join(parts)
