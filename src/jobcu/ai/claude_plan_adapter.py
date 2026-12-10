"""Claude models on the person's own Claude plan, through their own Claude Code (claude_code.py)
instead of a paid API key.

Each request is one Claude Code task (`claude -p`; claude_code.py keeps every run on the plan):
- a structured answer gets no tools and returns through Claude Code's checked answer format
  (`--json-schema`, read from `structured_output`);
- research gets Claude Code's web search and web fetch only. The request's search budget caps
  its searches (`CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION`) and is said in the instructions, as
  for every provider. Every page a search returned and every page fetched are the provider's own
  sources: the same search service as for an Anthropic key, whose results the model reads;
- errors keep their meaning. A usage limit stops the search, which waits for the plan
  (AIPlanLimit, with Claude's usage page). A sign-in that ended is explained. A renewal of the
  sign-in by another Claude Code process, an overload or a stuck run is asked again a few times.
"""

import json
import re
from collections.abc import Mapping

from jobcu.ai.base import (
    MSG_BAD_REQUEST,
    MSG_RATE_LIMITED,
    MSG_REFUSED,
    MSG_TRUNCATED,
    MSG_UNAVAILABLE,
    AIAuthError,
    AIBadRequest,
    AIError,
    AIInvalidOutput,
    AIModelNotFound,
    AIOutputTruncated,
    AIPlanLimit,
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
from jobcu.ai.claude_code import (
    MSG_LIMIT,
    MSG_SIGN_IN_AGAIN,
    PLAN_MODELS,
    USAGE_PAGE,
    ClaudeCode,
    RunReport,
    pause,
    plan_model_problem,
)
from jobcu.settings import Effort

# A structured answer is one call of Claude Code's answer tool, called again when the answer
# doesn't fit the format. Research is a few searches and page reads, then the answer.
STRUCTURED_TURNS = 4
RESEARCH_TOOLS = "WebSearch,WebFetch"
SEARCH_ONLY_TOOLS = "WebSearch"

MSG_FORMAT = "Claude Code didn't give an answer in the format Jobcu needs."
MSG_NOT_IN_PLAN = ("This model can't be used with your Claude plan. Please pick another one "
                   "from the model list.")
MSG_ORGANISATION = ("Your Claude organisation doesn't let this sign-in use Claude Code. Ask its "
                    "admin, or sign in to Claude Code with another Claude account.")
MSG_ON_HOLD = "Claude says your account is on hold. Please check your account on claude.ai."
MSG_BILLING = ("Claude reports a problem with your plan's billing. Please check your plan on "
               "claude.ai; Jobcu tries again later.")
MSG_RENEWING = "Claude Code was renewing your Claude sign-in. Jobcu tries again shortly."
MSG_UNFINISHED = "Claude Code didn't finish this request within the steps Jobcu allows."
MSG_STOPPED = "Claude Code stopped without an answer."
MSG_TOO_OLD = ("Your Claude Code doesn't take Jobcu's requests. In a terminal, run \"claude "
               "update\", then try again.")

_SIGNED_OUT = ("Not logged in", "Failed to authenticate", "Login expired", "OAuth token revoked",
               "Please run /login", "Authentication required")


class ClaudePlanAdapter(ProviderAdapter):
    can_search_the_web = True

    def __init__(self, api_key: str = "", base_url: str = "", timeout: float = 180.0, *,
                 claude: ClaudeCode | None = None) -> None:
        # No key: Claude Code is signed in with the person's plan, which Jobcu never sees.
        super().__init__("", timeout=timeout)
        self.claude = claude or ClaudeCode()
        self.model_labels = dict(PLAN_MODELS)  # display names for the model list
        self._checkpoint = lambda: None

    def configure_request_recovery(self, context) -> None:
        # Nothing is kept at Anthropic to recover; the search's checkpoint lets Stop end a run.
        self._checkpoint = context.checkpoint

    def complete_json(self, *, model: str, system: str, prompt: str, schema: dict,
                      schema_name: str, effort: Effort | None,
                      max_output_tokens: int) -> RawReply:
        report = self._run(model, effort, system, prompt, [
            "--tools", "", "--json-schema",
            json.dumps(schema, ensure_ascii=False, separators=(",", ":")),
            "--max-turns", str(STRUCTURED_TURNS)])
        usage = report_usage(report)
        answer = (report.result or {}).get("structured_output")
        if answer is None:  # e.g. the model declined; the client asks once more
            error = AIInvalidOutput(MSG_FORMAT, _detail(report))
            error.usage = usage
            raise error
        return RawReply(text=json.dumps(answer, ensure_ascii=False), usage=usage)

    def research(self, *, model: str, system: str, prompt: str, max_searches: int,
                 max_output_tokens: int, effort: Effort | None = None,
                 fetch_pages: bool = True) -> ResearchReply:
        allowed = max(1, max_searches)
        tools = RESEARCH_TOOLS if fetch_pages else SEARCH_ONLY_TOOLS
        # Bound multi-job WebFetch research turns (up to 28 instead of 46 on a 5-job batch)
        # so blocked pages cannot trigger runaway context-accumulation loops on a plan.
        max_turns = min(2 * allowed + 8, 28) if fetch_pages else 2 * allowed + 4
        report = self._run(model, effort, system, prompt, [
            "--tools", tools, "--allowedTools", tools,
            "--max-turns", str(max_turns)],
            env={"CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION": str(allowed)})
        usage = report_usage(report)
        found = [Source(url, title) for call in report.searches for url, title in call.pages]
        read = [Source(url) for url in report.fetched]
        if not usage.web_searches:
            usage.web_searches = (sum(call.queries or 0 for call in report.searches)
                                  or len(report.searches))
        return ResearchReply(
            text=str((report.result or {}).get("result") or ""),
            sources=unique_sources(read + found),  # the pages read first
            usage=usage,
            citations=None,  # Claude Code links no written passage to a page
            search_steps=len(report.searches),
            search_results=unique_sources(found),
        )

    def list_models(self) -> list[str]:
        """The models a Claude plan includes, for the model picker (no request needed)."""
        return list(PLAN_MODELS)

    def _run(self, model: str, effort: Effort | None, system: str, prompt: str,
             args: list[str], env: Mapping[str, str] | None = None) -> RunReport:
        problem = plan_model_problem(model)
        if problem:
            raise AIModelNotFound(problem)
        chosen = ["--model", model.strip()]
        if effort:
            # Claude has no "minimal" level; "low" is its lowest.
            chosen += ["--effort", "low" if effort == "minimal" else effort]
        report = self.claude.run([*chosen, *args], system=system, prompt=prompt, env=env,
                                 checkpoint=self._checkpoint)
        failure = self._failure(report)
        if failure is not None:
            if report.result is not None:
                failure.usage = report_usage(report)
            raise failure
        return report

    def _failure(self, report: RunReport) -> AIError | None:
        """What went wrong in a finished run, in Jobcu's terms, or None."""
        result = report.result or {}
        code = report.error_code
        detail = _detail(report)
        if (report.result is not None and not result.get("is_error")
                and result.get("subtype") == "success"):
            # A run that ended well is judged by its end, also after a step Claude Code retried.
            return AIRefused(MSG_REFUSED, detail) if result.get(
                "stop_reason") == "refusal" else None
        # A failed run from here on. Its text is Claude Code's message, never an answer.
        text = str(result.get("result") or "")
        info = report.rate_limit or {}
        if info.get("status") == "rejected" or _plan_limit_text(text):
            return pause(MSG_LIMIT, info, self.claude.now())
        if code == "rate_limit":  # a short throttle by Anthropic, not the plan's limit
            return AIRateLimited(MSG_RATE_LIMITED, detail)
        if code == "authentication_failed" or text.startswith(_SIGNED_OUT):
            # An access token that ended while another Claude Code renewed the sign-in is
            # renewed by the next run; only a sign-in that is gone stops the search.
            status = self.claude.status(refresh=True)
            if status["ready"]:
                return AIUnavailable(MSG_RENEWING, detail)
            return AIAuthError(status["problem"] or MSG_SIGN_IN_AGAIN, detail)
        if code == "oauth_org_not_allowed":
            return AIAuthError(MSG_ORGANISATION, detail)
        if code == "account_on_hold":
            return AIAuthError(MSG_ON_HOLD, detail)
        if code == "billing_error":
            return AIPlanLimit(MSG_BILLING, detail, manage_url=USAGE_PAGE)
        if code == "model_not_found":
            return AIModelNotFound(MSG_NOT_IN_PLAN, detail)
        if code == "max_output_tokens":
            return AIOutputTruncated(MSG_TRUNCATED, detail)
        if code == "invalid_request":
            return AIBadRequest(MSG_BAD_REQUEST, detail)
        if code:  # overloaded, server_error and anything new: asked again a few times
            return AIUnavailable(MSG_UNAVAILABLE, detail)
        if report.result is None:
            if report.init is None and "unknown option" in report.stderr.lower():
                return AIAuthError(MSG_TOO_OLD, detail)
            return AIUnavailable(MSG_STOPPED, detail)
        if result.get("stop_reason") == "refusal":
            return AIRefused(MSG_REFUSED, detail)
        if result.get("subtype") == "error_max_structured_output_retries":
            return AIInvalidOutput(MSG_FORMAT, detail)
        if result.get("subtype") == "error_max_turns":
            return AIInvalidOutput(MSG_UNFINISHED, detail)
        return AIUnavailable(MSG_UNAVAILABLE, detail)


def report_usage(report: RunReport) -> Usage:
    """The plan usage one run reported: every model Claude Code used (web fetch reads pages with
    a small model of its own), or its total where it gives no breakdown."""
    result = report.result or {}
    models = result.get("modelUsage")
    rows = [row for row in models.values() if isinstance(row, dict)] if isinstance(
        models, dict) else []
    if rows:
        def total(*names: str) -> int:
            return sum(_count(row.get(name)) for row in rows for name in names)

        return Usage(
            input_tokens=total("inputTokens", "cacheReadInputTokens", "cacheCreationInputTokens"),
            output_tokens=total("outputTokens"),
            cached_input_tokens=total("cacheReadInputTokens"),
            reasoning_tokens=total("thinkingTokens"),
            web_searches=total("webSearchRequests"))
    usage = result.get("usage")
    if isinstance(usage, dict):
        tools = usage.get("server_tool_use")
        return Usage(
            input_tokens=sum(_count(usage.get(name)) for name in (
                "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")),
            output_tokens=_count(usage.get("output_tokens")),
            cached_input_tokens=_count(usage.get("cache_read_input_tokens")),
            web_searches=_count(tools.get("web_search_requests")) if isinstance(
                tools, dict) else 0)
    return Usage(unreported_requests=1)


def _plan_limit_text(text: str) -> bool:
    """Claude Code's words for a reached plan limit ("You've hit your session limit · resets
    3:45pm"), not for Anthropic's short throttle ("... (not your usage limit)")."""
    lower = text.lower()
    return bool(re.search(r"hit your [\w ]*limit", lower)) or (
        "usage limit" in lower and "not your usage limit" not in lower)


def _count(value) -> int:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def _detail(report: RunReport) -> str:
    """For the log: Claude Code's own words, never the prompt."""
    result = report.result or {}
    parts = [f"code={report.error_code or '-'}",
             f"subtype={result.get('subtype') or '-'}",
             f"exit={report.exit_code}"]
    if result.get("result"):
        parts.append(f"result={str(result['result'])[:200]!r}")
    if result.get("errors"):
        parts.append(f"errors={str(result['errors'])[:200]!r}")
    if report.stderr.strip():
        parts.append(f"stderr={report.stderr.strip()[-200:]!r}")
    return " ".join(parts)
