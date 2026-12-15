"""The one place where Jobcu asks an AI anything.

Every AI request in Jobcu goes through `AIClient.generate`, which:
- picks the provider and model from the user's settings
- checks the user's monthly limit first
- waits and retries on rate limits and short outages, without losing progress
- sends a few requests at a time for steps with many (`in_parallel`), and only one at a time
  once the provider has said "too many requests"
- preserves explicit custom reasoning controls; handles legacy native model settings
- checks the answer against the expected format, and asks once more if it's wrong
- records the tokens used
"""

import hashlib
import inspect
import json
import logging
import random
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from dataclasses import dataclass
from typing import ClassVar, TypeVar
from uuid import uuid4

from pydantic import BaseModel, ValidationError

from jobcu.ai import budgets
from jobcu.ai.base import (
    MSG_NO_WEB_SEARCH,
    MSG_RATE_LIMITED,
    AIAuthError,
    AIConnectionError,
    AIError,
    AIInvalidOutput,
    AILimitReached,
    AIOutputTruncated,
    AIQuotaExhausted,
    AIRateLimited,
    AIReasoningUnsupported,
    AIUnavailable,
    AIUnsourcedAnswer,
    AIUsageUncertain,
    AIWebSearchUnavailable,
    ProviderAdapter,
    ResearchReply,
    Usage,
)
from jobcu.ai.providers import PROVIDERS, configured_adapter, setup_problem
from jobcu.ai.request_recovery import RecoveryContext
from jobcu.ai.schema import extract_json, strict_json_schema
from jobcu.ai.usage import UsageLog, billed_searches, estimate_cost, price_for, total_tokens
from jobcu.keystore import KeyStore
from jobcu.settings import PLAN_PROVIDERS, Effort, ModelPrice, Settings, settings_path

log = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

MAX_RATE_LIMIT_WAITS = 10
MAX_OUTAGE_RETRIES = 4
MAX_WAIT_SECONDS = 300

# Requests sent at the same time by a step with many of them (scoring, the quick check, the look
# at career-site titles, the online look-up). One at a time, search 10 (2026-09-30) spent 36 of
# its 46 minutes waiting for them. Paid tiers allow far more than this; a free tier may not, so
# the first "too many requests" answer puts the rest of the search back to one at a time.
PARALLEL_REQUESTS = 4
# Requests that may wait for the provider's batch service at the same time (while Flex is
# refused): one batch job gathers those waiting, so a step's requests share a few jobs instead
# of waiting one job each. They hold no place among the PARALLEL_REQUESTS.
WAITING_AT_ONCE = 100
# Bulk structured steps that run many requests together (`in_parallel(..., can_wait=True)`),
# so they share a Batch job at half price when Flex is busy. Serial single-request steps
# (profile, location, search words, structuring after staggered web lookups, travel estimates)
# would otherwise wait minutes each in 1-request Batch jobs for a few cents saved.
BATCHABLE_STEPS = frozenset({"scoring", "quick_pass", "requirements"})


# Thinking counts towards the output limit with every provider, but only what is used is paid
# for. Each request gets this room on top of its answer: without it, medium thinking cut off the
# answer of the step that sorts location conditions (2,000 tokens), and Jobcu fell back to
# looking everything up on the web (2026-09-24).
THINKING_ROOM = {"minimal": 1_000, "low": 4_000, "medium": 12_000, "high": 16_000}
MAX_OUTPUT_TOKENS = 32_000  # within every current provider's own limit
# Web look-ups allowed in one search when Settings has no limit (the person answered "Always").
NO_LIMIT = 1_000_000


def with_thinking_room(max_output_tokens: int, effort: Effort | None) -> int:
    return min(max_output_tokens + THINKING_ROOM.get(effort or "", 0),
               max(max_output_tokens, MAX_OUTPUT_TOKENS))


def with_search_budget(system: str, allowed: int) -> str:
    """The request's web search budget, said to the model itself.

    Some providers cap searches natively (Anthropic max_uses, OpenAI max_tool_calls, MiMo's
    keyword count); Gemini's search tool has no such control, so Gemini searched as it liked: 4 to
    10 searches a job where 2 were allowed (search 19, 2026-11-06), each one billed past the free
    monthly searches. Said in the request, the budget holds for every provider.

    The budget is counted in queries, the unit providers bill: told "at most 10 searches", three
    requests each sent 32 to 36 queries (2026-11-12). One search step can send several queries
    at once, so a budget in "searches" can be read as steps."""
    queries = "1 search query" if allowed == 1 else f"{allowed} search queries"
    return (f"{system}\n\nWeb search budget for this request: at most {queries} in total. "
            "Every query you send counts, also each of several sent in one search step. Plan "
            "your queries first, cover several items or facts with one query where you can, and "
            "stop searching as soon as you have what you need.")


class AIClient:
    # Explicitly unsupported native reasoning controls with a successful fallback.
    _effort_unsupported: ClassVar[set[tuple[str, str]]] = set()

    def __init__(
        self,
        settings: Settings,
        keys: KeyStore | None = None,
        *,
        usage_log: UsageLog | None = None,
        search_id: int | None = None,
        notify: Callable[[str], None] | None = None,
        patient: bool = True,
        sleep: Callable[[float], None] = time.sleep,
        adapter: ProviderAdapter | None = None,
        research_adapter: ProviderAdapter | None = None,
        checkpoint: Callable[[], None] | None = None,
        on_wait: Callable[[float], None] | None = None,
        on_progress: Callable[[str], None] | None = None,
        reference_research_cache: dict | None = None,
        capture=None,
        budget_id: str | None = None,
        free_web_search_share: int | None = None,
    ) -> None:
        self.settings = settings
        self.keys = keys or KeyStore()
        self.usage_log = usage_log
        self.search_id = search_id
        self.budget_id = budget_id or (budgets.for_search(search_id)
                                       if search_id is not None else None)
        self.notify = notify or (lambda message: None)
        self._told: set[str] = set()  # limit notes already given in this search
        self.patient = patient  # False for quick checks: report limits instead of waiting
        self.sleep = sleep
        self.checkpoint = checkpoint or (lambda: None)
        self._cancellable = checkpoint is not None
        self.on_wait = on_wait or (lambda seconds: None)
        self.on_progress = on_progress or (lambda message: None)
        self.capture = capture
        self._adapter = adapter
        self._session_id = str(uuid4())
        self._research_adapter = research_adapter
        self._reasoning_note_sent = False
        self._native_reasoning_notices: set[str] = set()
        # Web look-ups used in this search, against the cap in Settings, and those promised to
        # requests still running, so requests sent together never go past the cap.
        # Employer discovery has its own allowance (own_web_searches), also after reopening.
        self.web_searches_used = (
            usage_log.web_searches_of_search(search_id, without_step="employers")
            if usage_log is not None and search_id is not None else 0)
        self._web_searches_reserved = 0
        # This search's share of the month's free web searches (Settings), counted on top of
        # what it used before being continued.
        self.free_web_search_limit = (None if free_web_search_share is None
                                      else self.web_searches_used + free_web_search_share)
        # How many requests may be waiting for an answer at the same time (see `_slot`).
        info = PROVIDERS.get(settings.ai.provider or "")
        cap = getattr(adapter or (info.adapter if info else None), "max_parallel_requests", None)
        self.parallel_requests = min(PARALLEL_REQUESTS, cap) if cap else PARALLEL_REQUESTS
        self._requests_running = 0
        self._requests_waiting = 0  # sent to the batch service
        self._endpoint_running: dict[tuple[str, str, bool], int] = {}
        self._connection_recovery: set[tuple[str, str, bool]] = set()
        self._uncertain_requests: dict[tuple[str, str, bool], AIError] = {}
        self._gate = threading.Condition()
        self._adapter_lock = threading.Lock()
        # Remember a definite capability refusal for this search only. A later search
        # gets a fresh client, so changing a model or enabling billing takes effect.
        self._web_unavailable: str | None = None
        self._quota_errors: dict[tuple[str, str], AIQuotaExhausted] = {}
        self._failed_research: set[str] = set()
        # Transient same-search recovery only: never serialized, shared with another search
        # or used as a general provider-answer/scoring cache.
        self.reference_research_cache = (reference_research_cache
                                         if reference_research_cache is not None else {})

    @property
    def provider_id(self) -> str:
        provider = self.settings.ai.provider
        if provider is None:
            raise AIAuthError("Please choose an AI provider in Settings first.")
        return provider

    def model_for(self, reasoning: bool) -> str:
        ai = self.settings.ai
        model = (ai.reasoning_model if reasoning and ai.reasoning_model else ai.model).strip()
        if not model:
            raise AIAuthError("Please choose an AI model in Settings first.")
        return model

    def adapter(self) -> ProviderAdapter:
        with self._adapter_lock:
            if self._adapter is None:
                self._adapter = self._make_adapter(self.provider_id)
        return self._adapter

    def _make_adapter(self, provider: str) -> ProviderAdapter:
        info = PROVIDERS[provider]
        key = "" if info.plan else self.keys.get(info.key_name) or ""
        problem = setup_problem(provider, key, self.settings.ai)
        if problem:
            raise AIAuthError(problem)
        return configured_adapter(provider, key, self.settings.ai, session_id=self._session_id)

    def research_endpoint(self) -> tuple[str, str, ProviderAdapter]:
        ai = self.settings.ai
        if ai.research_provider is None:
            return self.provider_id, self.model_for(True), self.adapter()
        model = ai.research_model.strip()
        if not model:
            raise AIAuthError("Please choose the online research model in Settings first.")
        with self._adapter_lock:
            if self._research_adapter is None:
                self._research_adapter = self._make_adapter(ai.research_provider)
        return ai.research_provider, model, self._research_adapter

    def at_once(self, *, can_wait: bool = False) -> int:
        """How many items of a step `in_parallel` may run now. Work whose requests can wait
        (structured answers only, no web look-ups) runs many at a time while the provider takes
        such requests in batches, so they share a batch job."""
        if can_wait and self.batching():
            return WAITING_AT_ONCE
        return self.parallel_requests

    def batching(self) -> bool:
        """Whether structured requests now go to the provider's batch service."""
        try:
            batching = getattr(self.adapter(), "batching", None)
            return batching is not None and (
                batching(self.model_for(False)) or batching(self.model_for(True)))
        except AIError:
            return False

    @contextmanager
    def _waiting_slot(self) -> Iterator[None]:
        """A place among the requests waiting for the batch service."""
        with self._gate:
            while self._requests_waiting >= WAITING_AT_ONCE:
                self.checkpoint()
                self._gate.wait(timeout=0.25)
            self.checkpoint()
            self._requests_waiting += 1
        try:
            yield
        finally:
            with self._gate:
                self._requests_waiting -= 1
                self._gate.notify_all()

    @contextmanager
    def _slot(self, endpoint: tuple[str, str, bool], *, waits: bool = False) -> Iterator[None]:
        """Keep interrupted paths to one real request until a complete answer restores them."""
        if waits:
            with self._waiting_slot():
                yield
            return
        with self._gate:
            recovery_wait = 0.0
            try:
                while True:
                    recovering = (endpoint in self._connection_recovery
                                  and self._endpoint_running.get(endpoint, 0) >= 1)
                    if self._requests_running < self.parallel_requests and not recovering:
                        break
                    self.checkpoint()
                    started = time.monotonic()
                    try:
                        self._gate.wait(timeout=0.25)
                    finally:
                        if recovering:
                            recovery_wait += max(0, time.monotonic() - started)
                self.checkpoint()
            finally:
                if recovery_wait:
                    log.info("AI connection recovery queue wait finished: elapsed=%.3fs "
                             "request_kind=%s", recovery_wait,
                             "research" if endpoint[2] else "structured")
            self._requests_running += 1
            self._endpoint_running[endpoint] = self._endpoint_running.get(endpoint, 0) + 1
        try:
            yield
        finally:
            with self._gate:
                self._requests_running -= 1
                self._endpoint_running[endpoint] -= 1
                self._gate.notify_all()

    @contextmanager
    def _request(self, step: str, provider: str, model: str,
                 *, research: bool = False, waits: bool = False) -> Iterator[None]:
        """Every dispatch, including repairs/retries, obeys Stop and recorded limits."""
        self.checkpoint()
        endpoint = provider, model, research
        with self._slot(endpoint, waits=waits):
            with self._gate:
                quota = self._quota_errors.get((provider, model))
                uncertain = self._uncertain_requests.get(endpoint)
            if quota is not None:
                raise quota
            if uncertain is not None:
                raise uncertain
            self._check_monthly_limit(provider=provider, model=model, research=research)
            attempt = uuid4().hex[:12]
            started = time.monotonic()
            outcome = "complete"
            request_kind = "research" if research else "structured"
            log.info("AI attempt started: id=%s step=%s request_kind=%s",
                     attempt, step, request_kind)
            try:
                yield
            except AIError as exc:
                outcome = type(exc).__name__
                if exc.detail:  # the provider's reason, kept in the log for audits
                    outcome += f" detail={exc.detail[:300]!r}"
                if isinstance(exc, AIUsageUncertain):
                    with self._gate:
                        self._uncertain_requests[endpoint] = exc
                    self.notify(exc.message)
                if isinstance(exc, AIConnectionError):
                    with self._gate:
                        self._connection_recovery.add(endpoint)
                        if exc.request_sent is True:
                            self._uncertain_requests[endpoint] = exc
                    if exc.request_sent is True:
                        self.notify("The AI provider may already have charged for the interrupted "
                                    "request. Jobcu kept completed work and stopped automatic "
                                    "requests on this path. Retry incomplete checks explicitly "
                                    "after checking service and billing.")
                usage = exc.usage
                if usage is None and isinstance(exc, (AIUnavailable, AIOutputTruncated)):
                    unsent = isinstance(exc, AIConnectionError) and exc.request_sent is False
                    usage = Usage(unreported_requests=0 if unsent else 1)
                guard = None
                if (research and isinstance(exc, (AIUnavailable, AIRateLimited))
                        and usage is not None and billed_searches(provider, usage) > 0
                        and usage.unreported_requests and self._limits_stop_work()
                        and not (isinstance(exc, AIConnectionError)
                                 and exc.request_sent is True)):
                    # A tool ran before a service/rate failure. Repeating it may buy the
                    # same research again, while its missing bill defeats the local cap.
                    # Where the provider bills nothing for a request it failed
                    # (usage.billed_searches), no bill is missing: the failure is an
                    # ordinary outage, and pausing left every later place, requirement and
                    # posting unchecked over a look-up that had cost nothing.
                    # When paid limits only tell, there is no cap to defeat: the failure is
                    # an ordinary outage (bounded retries), its searches count against the
                    # allowance where the provider bills them (usage.billed_searches), and
                    # the incomplete bill is noted. Stopping every later online
                    # check instead left a whole search's places and postings unchecked
                    # (2026-11-06).
                    guard = AIUsageUncertain(
                        "Online research failed after using search tools, without complete "
                        "usage. Jobcu kept completed work and stopped automatic research on "
                        "this path. Check service and billing before explicitly retrying "
                        "incomplete checks.", exc.detail)
                    guard.usage = usage
                    guard.recovery_id = exc.recovery_id
                    with self._gate:
                        first = endpoint not in self._uncertain_requests
                        self._uncertain_requests[endpoint] = guard
                    if first:
                        self.notify(guard.message)
                if usage is not None:
                    self._record(step, provider, model, usage, recovery_id=exc.recovery_id)
                    if research:
                        with self._gate:
                            self.web_searches_used += billed_searches(provider, usage)
                if isinstance(exc, AIQuotaExhausted):
                    with self._gate:
                        first = (provider, model) not in self._quota_errors
                        self._quota_errors[(provider, model)] = exc
                    if first:
                        # Discovery/ad checks can retain partial results after an account
                        # refusal. Surface its reason even when their caller catches it.
                        self.notify(exc.message)
                if guard is not None:
                    outcome = type(guard).__name__
                    raise guard from exc
                raise
            except BaseException as exc:
                # Stop can cancel a background request which already incurred a bill.
                outcome = type(exc).__name__
                usage = getattr(exc, "usage", None)
                if isinstance(usage, Usage):
                    self._record(step, provider, model, usage,
                                 recovery_id=getattr(exc, "recovery_id", None))
                    if research:
                        with self._gate:
                            self.web_searches_used += billed_searches(provider, usage)
                raise
            else:
                with self._gate:
                    self._connection_recovery.discard(endpoint)
            finally:
                log.info("AI attempt finished: id=%s step=%s elapsed=%.3fs outcome=%s "
                         "request_kind=%s", attempt, step,
                         max(0, time.monotonic() - started), outcome, request_kind)

    def _one_at_a_time(self) -> None:
        """The provider said "too many requests": the rest of this search asks one at a time,
        as a free tier's per-minute limit expects."""
        with self._gate:
            self.parallel_requests = 1

    def generate(
        self,
        output: type[T],
        *,
        step: str,
        system: str,
        prompt: str,
        prompt_prefix: str = "",
        reasoning: bool = False,
        max_output_tokens: int = 4000,
    ) -> T:
        provider = self.provider_id
        model = self.model_for(reasoning)
        adapter = self.adapter()
        self._note_native_reasoning(adapter)
        self._check_monthly_limit()

        effort = self.settings.ai.reasoning_effort if reasoning else self.settings.ai.scoring_effort
        if not getattr(adapter, "strict_reasoning", False) and (
                (provider, model) in self._effort_unsupported):
            effort = None
        if provider == "openai_compatible":
            self._note_custom_reasoning()
        schema = strict_json_schema(output)
        uses_prefix = bool(prompt_prefix and getattr(adapter, "supports_prompt_prefix", False))
        base_prompt = prompt if uses_prefix else (prompt_prefix + prompt)
        request_prompt = base_prompt
        rate_waits = outage_retries = 0
        effort_dropped = truncation_retried = repair_used = False

        can_batch = step in BATCHABLE_STEPS
        while True:
            # While the provider takes structured requests in batches, bulk requests wait with the
            # others for a batch job (half price) instead of taking a place among those sent now.
            waits = bool(can_batch and getattr(adapter, "batching", lambda model: False)(model))
            extra = {}
            if uses_prefix:
                extra["prompt_prefix"] = prompt_prefix
            if waits:
                extra["batch"] = True
            if (not can_batch and getattr(adapter, "can_batch", False)
                    and _accepts_argument(adapter.complete_json, "allow_batch")):
                extra["allow_batch"] = False
            if getattr(adapter, "supports_cache_control", False):
                extra["cache_writes"] = bool(prompt_prefix)
            try:
                with self._request(step, provider, model, waits=waits):
                    reply = self._call_adapter(adapter.complete_json, step, provider,
                        model=model,
                        system=system,
                        prompt=request_prompt,
                        schema=schema,
                        schema_name=output.__name__,
                        effort=effort,
                        max_output_tokens=with_thinking_room(max_output_tokens, effort),
                        **extra,
                    )
                    self._record(step, provider, model, reply.usage,
                                 recovery_id=reply.recovery_id)
            except AIRateLimited as exc:
                self._one_at_a_time()
                rate_waits += 1
                if not self.patient or rate_waits > MAX_RATE_LIMIT_WAITS:
                    raise
                self.notify(MSG_RATE_LIMITED)
                self._wait(exc.retry_after or min(10 * 2 ** (rate_waits - 1), 120), exc,
                           retry=rate_waits, maximum=MAX_RATE_LIMIT_WAITS)
                continue
            except AIUnavailable as exc:
                outage_retries += 1
                if (isinstance(exc, AIConnectionError) and exc.request_sent is True
                        or not self.patient or outage_retries > MAX_OUTAGE_RETRIES):
                    raise
                self._wait(min(5 * 2 ** (outage_retries - 1), 60), exc,
                           retry=outage_retries, maximum=MAX_OUTAGE_RETRIES)
                continue
            except AIReasoningUnsupported:
                if getattr(adapter, "strict_reasoning", False):
                    raise
                if effort is not None:
                    # Only a definite control refusal permits this compatibility retry.
                    effort, effort_dropped = None, True
                    continue
                raise
            except AIOutputTruncated:
                if truncation_retried:
                    raise
                truncation_retried = True
                max_output_tokens *= 2
                continue

            self.checkpoint()
            try:
                answer = output.model_validate(extract_json(reply.text))
            except (ValueError, ValidationError) as exc:
                if repair_used:
                    raise AIInvalidOutput(
                        "The AI's answer wasn't in the format Jobcu needs, even after asking "
                        "again. A different model may work better.",
                        str(exc)[:500],
                    ) from exc
                repair_used = True
                request_prompt = (
                    f"{base_prompt}\n\nIMPORTANT: your previous answer did not follow the required "
                    "JSON format. Answer again with only valid JSON in exactly that format."
                )
                continue
            if effort_dropped:
                self._effort_unsupported.add((provider, model))
            return answer

    def _web_search_cap(self) -> int:
        cap = self.settings.limits.web_search_cap
        cap = NO_LIMIT if cap is None else cap
        if self.free_web_search_limit is None:
            return cap
        return min(cap, self.free_web_search_limit)

    def free_share_reached(self) -> bool:
        """True when this search's share of the free monthly searches, not the per-search
        limit in Settings, is what stops more web look-ups."""
        cap = self.settings.limits.web_search_cap
        return self.free_web_search_limit is not None and (
            cap is None or self.free_web_search_limit < cap)

    def web_searches_left(self) -> int:
        """What is left of this search's allowance of web look-ups (Settings)."""
        return self._web_search_cap() - self.web_searches_used - self._web_searches_reserved

    def allow_more_web_searches(self, count: int | None = None) -> None:
        """The person said yes to more web look-ups: this many more for this search (by
        default another allowance as big as the one in Settings)."""
        more = self._web_search_cap() if count is None else count
        self.web_searches_used = min(self.web_searches_used, self._web_search_cap())
        self.web_searches_used -= more

    @contextmanager
    def own_web_searches(self, count: int) -> Iterator[None]:
        """Web look-ups for a step with its own allowance of `count`, outside the search's
        allowance in Settings: what the step uses is never taken from the rest of the search."""
        with self._gate:
            before = self.web_searches_used
            self.web_searches_used = min(before, self._web_search_cap()) - count
        try:
            yield
        finally:
            with self._gate:
                self.web_searches_used = before

    def research(
        self,
        *,
        step: str,
        system: str,
        prompt: str,
        max_searches: int = 4,
        max_output_tokens: int = 3000,
        effort: Effort | None = None,
        fetch_pages: bool = True,
    ) -> ResearchReply:
        """Ask the AI to look something up on the web and say which pages it used. The
        reasoning effort is the person's setting for reasoning steps unless `effort` says.

        Used for conditions Jobcu can only answer by checking current information.
        The user's own AI provider does the searching; Jobcu never contacts
        a search engine itself.
        """
        reason = self.web_research_unavailable_reason()
        if reason:
            raise AIWebSearchUnavailable(reason)
        provider, model, adapter = self.research_endpoint()
        self._note_native_reasoning(adapter)
        self._check_monthly_limit()
        with self._gate:
            allowed = min(max_searches, self.web_searches_left())
            if allowed <= 0:
                raise AILimitReached(
                    "This search has used its share of this month's free web searches. You "
                    "can retry these checks later or change the free searches in Settings."
                    if self.free_share_reached() else
                    "Jobcu has used this search's allowance of web look-ups. You can raise it "
                    "in Settings."
                )
            self._web_searches_reserved += allowed
        held = allowed

        def completed(usage: Usage) -> None:
            nonlocal held
            with self._gate:
                self.web_searches_used += max(1, usage.web_searches)
                self._web_searches_reserved -= held
                held = 0

        try:
            reply = self._research(adapter, provider, model, step, system, prompt, allowed,
                                   max_output_tokens, effort, completed, fetch_pages=fetch_pages)
        finally:
            with self._gate:
                self._web_searches_reserved -= held
        self.checkpoint()
        return reply

    def web_research_unavailable_reason(self) -> str | None:
        if not self.settings.use_web_search:
            return (
                "Looking things up on the web is switched off in Settings, so anything that "
                'needs checking is shown as "not checked".'
            )
        if self._web_unavailable:
            return self._web_unavailable
        if not self.research_endpoint()[2].can_search_the_web:
            return MSG_NO_WEB_SEARCH
        return None

    def _note_native_reasoning(self, adapter: ProviderAdapter) -> None:
        notice = getattr(adapter, "reasoning_notice", None)
        if notice:
            with self._gate:
                first = notice not in self._native_reasoning_notices
                self._native_reasoning_notices.add(notice)
            if first:
                self.notify(notice)

    def _note_custom_reasoning(self) -> None:
        ai = self.settings.ai
        if ai.compatible_protocol != "chat_completions":
            return
        message = None
        if ai.compatible_reasoning == "provider_default":
            message = "This custom API uses its own reasoning default; Jobcu cannot confirm " \
                      "the selected effort. Check its reasoning controls in Settings."
        elif ai.compatible_reasoning == "thinking":
            message = "This custom API is asked to enable thinking. It does not receive a " \
                      "medium effort level; its thinking depth is provider controlled."
        elif ai.compatible_medium != "medium":
            message = f"This custom API receives {ai.compatible_medium} for Jobcu's medium " \
                      "setting. This is a native mapping, not measured equivalent effort."
        with self._gate:
            first = message is not None and not self._reasoning_note_sent
            if first:
                self._reasoning_note_sent = True
        if first:
            self.notify(message)

    def _research(self, adapter: ProviderAdapter, provider: str, model: str, step: str, system: str,
                  prompt: str, max_searches: int, max_output_tokens: int,
                  effort: Effort | None, completed: Callable[[Usage], None], *,
                  fetch_pages: bool = True) -> ResearchReply:
        effort = effort or self.settings.ai.reasoning_effort
        if not getattr(adapter, "strict_reasoning", False) and (
                (provider, model) in self._effort_unsupported):
            effort = None
        request_key = hashlib.sha256(json.dumps([
            provider, model, system, prompt, max_searches, max_output_tokens, effort, fetch_pages,
        ], ensure_ascii=False).encode("utf-8")).hexdigest()
        with self._gate:
            failed = request_key in self._failed_research
        if failed:
            raise AIConnectionError(
                "This identical online check already exhausted its connection retries in "
                "this search. Jobcu keeps completed work and leaves missing facts unchecked; "
                "different checks can still run."
            )
        waits = outages = 0
        effort_dropped = unsourced_retried = False
        while True:
            try:
                with self._request(step, provider, model, research=True):
                    if self._web_unavailable:
                        raise AIWebSearchUnavailable(self._web_unavailable)
                    with self._gate:
                        allowed = min(max_searches, self.web_searches_left() + max_searches)
                    if allowed <= 0:
                        raise AILimitReached("Jobcu has used this search's allowance of web "
                                             "look-ups, including failed attempts.")
                    extra = {}
                    if not fetch_pages and _accepts_argument(adapter.research, "fetch_pages"):
                        extra["fetch_pages"] = False
                    reply = self._call_adapter(adapter.research, step, provider,
                        model=model,
                        system=with_search_budget(system, allowed),
                        prompt=prompt,
                        max_searches=allowed,
                        max_output_tokens=with_thinking_room(max_output_tokens, effort),
                        effort=effort,
                        **extra,
                    )
                    if reply.usage.web_searches > allowed:
                        # search_steps says whether the model counted steps instead of
                        # queries (0: the provider doesn't say).
                        log.info("Research used more web searches than allowed: step=%s "
                                 "provider=%s model=%s used=%d allowed=%d search_steps=%d",
                                 step, provider, model, reply.usage.web_searches, allowed,
                                 reply.search_steps)
                    completed(reply.usage)
                    self._record(step, provider, model, reply.usage,
                                 recovery_id=reply.recovery_id)
            except AIWebSearchUnavailable as exc:
                with self._gate:
                    first = self._web_unavailable is None
                    self._web_unavailable = exc.message
                if first:
                    self.notify(exc.message)
                raise
            except AIReasoningUnsupported:
                if effort is None or getattr(adapter, "strict_reasoning", False):
                    raise
                effort, effort_dropped = None, True
            except AIUnsourcedAnswer:
                # A search that brought back no pages usually works when asked again; a
                # second answer without sources leaves the check unchecked.
                if unsourced_retried:
                    raise
                unsourced_retried = True
            except AIRateLimited as exc:
                self._one_at_a_time()
                waits += 1
                if not self.patient or waits > MAX_RATE_LIMIT_WAITS:
                    raise
                self.notify(MSG_RATE_LIMITED)
                self._wait(exc.retry_after or min(10 * 2 ** (waits - 1), 120), exc,
                           retry=waits, maximum=MAX_RATE_LIMIT_WAITS)
            except AIUnavailable as exc:
                outages += 1
                if (isinstance(exc, AIConnectionError) and exc.request_sent is True
                        or not self.patient or outages > MAX_OUTAGE_RETRIES):
                    if (self.patient and isinstance(exc, AIConnectionError)
                            and exc.request_sent is not True):
                        with self._gate:
                            self._failed_research.add(request_key)
                        self.notify(
                            "An online check exhausted its connection retries. Jobcu won't "
                            "repeat the identical failed check in this search; independent "
                            "checks can continue. Failed requests may still have charges."
                        )
                    raise
                self._wait(min(5 * 2 ** (outages - 1), 60), exc,
                           retry=outages, maximum=MAX_OUTAGE_RETRIES)
            else:
                if effort_dropped and reply.text.strip():
                    self._effort_unsupported.add((provider, model))
                return reply

    def _wait(self, seconds: float, reason: AIError, *, retry: int, maximum: int) -> None:
        seconds = min(max(seconds, 1.0), MAX_WAIT_SECONDS) + random.uniform(0, 1)
        log.info("AI request waiting %.0fs: %s", seconds, reason.detail or reason.message)
        if isinstance(reason, AIUnavailable):
            problem = "connection problem" if isinstance(reason, AIConnectionError) \
                else "connection or service problem"
            self.notify(f"Some AI requests needed retries after a {problem}; "
                        "completed work was kept.")
        self.checkpoint()
        self.on_wait(seconds)
        self.on_progress(f"Waiting about {seconds:.0f} seconds before AI retry {retry} of "
                         f"{maximum}. Stop cancels waiting.")
        started = time.monotonic()
        if self.capture:
            self.capture.event("ai_wait_start", requested=seconds, retry=retry,
                               error=type(reason).__name__)
        try:
            if not self._cancellable:
                self.sleep(seconds)
            else:
                remaining = seconds
                while remaining > 0:
                    pause = min(remaining, 1.0)
                    self.sleep(pause)
                    remaining -= pause
                    self.checkpoint()
        finally:
            if self.capture:
                self.capture.event("ai_wait_end", started=started,
                                   elapsed=max(0, time.monotonic() - started))
            log.info("AI retry wait finished: elapsed=%.3fs requested=%.3fs kind=%s",
                     max(0, time.monotonic() - started), seconds, type(reason).__name__)
            self.on_wait(0)
            self.on_progress(f"Retrying an AI request ({retry} of {maximum})")

    def _call_adapter(self, method, step: str, provider: str, **arguments):
        adapter = getattr(method, "__self__", None)
        if isinstance(adapter, ProviderAdapter):
            def account(usage, request_id):
                if self.usage_log is not None:
                    self.usage_log.record(
                        step=step, provider=provider, model=arguments["model"], usage=usage,
                        search_id=self.search_id, recovery_id=request_id, budget_id=self.budget_id)

            def observe(usage, request_id):
                account(usage, request_id)
                self._check_monthly_limit(provider=provider, model=arguments["model"],
                                          research=method.__name__ == "research")

            adapter.configure_request_recovery(RecoveryContext(
                self.settings.ai.recover_interrupted_requests, provider, step,
                search_id=self.search_id, checkpoint=self.checkpoint, sleep=self.sleep,
                notify=self.notify, progress=self.on_progress, observe=observe,
                account=account, capture=self.capture, budget_id=self.budget_id))
        if self.capture:
            return self.capture.call(method, step=step, provider=provider, **arguments)
        return method(**arguments)

    def _record(self, step: str, provider: str, model: str, usage, *, recovery_id=None) -> None:
        if self.usage_log is not None:
            options = {"recovery_id": recovery_id} if recovery_id is not None else {}
            if self.budget_id is not None:
                options["budget_id"] = self.budget_id
            self.usage_log.record(
                step=step, provider=provider, model=model, usage=usage, search_id=self.search_id,
                **options,
            )
            if usage.unreported_requests and provider not in PLAN_PROVIDERS:
                # A plan's usage is never charged, so there is no bill to check.
                self.notify("Some AI requests did not report complete usage. Jobcu's estimate "
                            "may omit charges; check the provider's billing page.")

    def check_search_budget(self) -> None:
        """Check recorded limits before collection, even when setup answers are cached.

        This reads local usage only. It never constructs a provider adapter or sends a probe.
        Per-request checks still protect spending after a search starts.
        """
        ai = self.settings.ai
        models = {model for model in (ai.model, ai.reasoning_model) if model.strip()}
        if not models:
            self._check_monthly_limit()
        for model in models:
            self._check_monthly_limit(provider=ai.provider, model=model)

    def _current_prices(self) -> list[ModelPrice]:
        """Prices saved while a search runs apply at once (a price added after a refusal, or
        for a model first used elsewhere); this search's copy covers anything not saved."""
        table = {(p.provider, p.model): p for p in self.settings.prices}
        table.update({(p.provider, p.model): p for p in _saved_prices()})
        return list(table.values())

    def _check_monthly_limit(self, *, provider: str | None = None, model: str | None = None,
                             research: bool = False) -> None:
        if self.usage_log is None:
            return
        if (provider or self.settings.ai.provider) in PLAN_PROVIDERS:
            # A subscription plan costs no money: its own usage limits apply, at the provider
            # (AIPlanLimit), never Jobcu's spending limits.
            return
        limits = self.settings.limits
        allowance = budgets.get(self.budget_id) if self.budget_id is not None else None
        if allowance is not None and not allowance.active:
            raise AILimitReached("This separate AI allowance is closed. Its spending is kept; "
                                 "Jobcu has not charged it to your ordinary monthly budget.")
        if allowance is None and (limits.monthly_token_limit is None
                                  and limits.monthly_cost_limit is None):
            return
        month = (self.usage_log.for_budget(allowance.id,
                    after_id=allowance.accounted_through_usage_id) if allowance else
                 getattr(self.usage_log, "ordinary_this_month", self.usage_log.this_month)())
        month = [item for item in month if item.provider not in PLAN_PROVIDERS]
        if allowance is None and limits.monthly_token_limit is not None and total_tokens(month) >= (
            limits.monthly_token_limit
        ):
            self._over_limit(
                "Your monthly AI limit in Jobcu's settings is reached, so Jobcu stopped using "
                "the AI. You can raise the limit in Settings.",
                "This month's AI use has passed your monthly token limit in Settings; Jobcu "
                "goes on, as you chose (paid limits only tell).")
        if allowance is not None or limits.monthly_cost_limit is not None:
            table = self._current_prices()
            prices = {(p.provider, p.model): p for p in table}
            needed = {(u.provider, u.model) for u in month if (
                u.usage.input_tokens or u.usage.output_tokens or u.paid_search_units)}
            if provider is not None and model is not None:
                needed.add((provider, model))
            currencies = {p.currency.strip().upper() for p in table}
            missing = {key for key in needed if price_for(prices, *key) is None}
            web_unpriced = {(u.provider, u.model) for u in month
                            if u.paid_search_units
                            and (found := price_for(prices, u.provider, u.model)) is not None
                            and found.web_search_per_thousand is None}
            if research and (provider, model) in prices and (
                    prices[(provider, model)].web_search_per_thousand is None):
                web_unpriced.add((provider, model))
            wrong_currency = len(currencies) != 1 or (
                allowance is not None and currencies != {allowance.price_currency})
            if missing or web_unpriced or wrong_currency:
                # Name what is missing: "save current prices" alone left the person guessing.
                problems = [f"no price for {p} · {m}" for p, m in sorted(missing)]
                problems += [f"no search price for {p} · {m}" for p, m in sorted(web_unpriced)]
                if wrong_currency:
                    problems.append("prices in more than one currency: " + ", ".join(
                        sorted(currencies)) if len(currencies) > 1 else
                        "prices in another currency than this allowance")
                message = ("Jobcu cannot apply this estimated spending limit until every "
                           "used model has input/output and applicable search prices in one "
                           "currency. Save current prices in Settings before continuing ("
                           + "; ".join(problems) + ").")
                if allowance is not None:
                    raise AILimitReached(message)
                self._over_limit(message, "Jobcu can't estimate this month's AI cost against "
                                 "your limit (" + "; ".join(problems) + "); it goes on, as you "
                                 "chose. Save current prices in Settings to see the cost.")
                return
            cost, _ = estimate_cost(month, table)
            if allowance is not None:
                if allowance.opening_spent + cost * allowance.cost_multiplier >= allowance.ceiling:
                    raise AILimitReached("This search's separate extra AI allowance is reached. "
                                         "Previous spending is retained and your ordinary "
                                         "monthly budget is unchanged.")
            elif cost >= limits.monthly_cost_limit:
                self._over_limit(
                    "Your monthly AI spending limit in Jobcu's settings is reached, so Jobcu "
                    "stopped using the AI. You can raise the limit in Settings.",
                    f"This month's estimated AI cost ({cost:.2f}) has passed your limit of "
                    f"{limits.monthly_cost_limit:g} in Settings; Jobcu goes on, as you chose "
                    "(paid limits only tell).", once="monthly_cost")

    def _limits_stop_work(self) -> bool:
        """Whether a spending limit can stop Jobcu's AI work (Settings: paid limits, or a
        separate allowance), so a bill Jobcu can't see could carry spending past it."""
        return self.budget_id is not None or self.settings.limits.paid_limits != "tell"

    def _over_limit(self, stop: str, tell: str, *, once: str | None = None) -> None:
        """A monthly limit is reached: stop the AI work, or only tell once per search when the
        person chose so (Settings: paid limits). `once` names a note whose wording changes (an
        amount), which otherwise came again with nearly every request (2026-11-07)."""
        if self.settings.limits.paid_limits != "tell":
            raise AILimitReached(stop)
        if (once or tell) not in self._told:
            self._told.add(once or tell)
            self.notify(tell)


def _saved_prices() -> list[ModelPrice]:
    """The price table as saved now, read without the settings loader's damaged-file repair."""
    try:
        return Settings.model_validate_json(
            settings_path().read_text(encoding="utf-8")).prices
    except (OSError, ValueError):
        return []


def in_parallel[Item, Result](
        client: AIClient, work: Callable[[Item], Result], items: Sequence[Item],
        on_done: Callable[[Item, Result], None] | None = None, *,
        can_wait: bool = False) -> list[Result]:
    """Runs `work` (which asks `client`) for every item, as many at a time as the client
    allows now (`AIClient.at_once`; `can_wait` says the work only asks for structured answers,
    which may wait for a batch job together), and returns the results in the items' order.
    `on_done` is called here, in the calling thread, as each item finishes, so a step can show
    its progress. The first error stops the items not started yet and is raised here once the
    running ones have finished."""
    def allowance() -> int:
        at_once = getattr(client, "at_once", None)  # simple stand-ins in tests have none
        return at_once(can_wait=can_wait) if at_once else client.parallel_requests

    if not items:
        return []
    if len(items) == 1 or (not can_wait and allowance() <= 1):
        results = []
        for item in items:
            results.append(work(item))
            if on_done is not None:
                on_done(item, results[-1])
        return results
    done: dict[int, Result] = {}
    failure: BaseException | None = None
    started = 0
    most = max(WAITING_AT_ONCE if can_wait else client.parallel_requests, 1)
    with ThreadPoolExecutor(max_workers=min(len(items), most), thread_name_prefix="ai") as pool:
        running: dict = {}
        while True:
            # The allowance is read again while items run: when the provider starts taking
            # requests in batches mid-step, the waiting items join the same batch job.
            limit = max(1, allowance())
            while failure is None and started < len(items) and len(running) < limit:
                running[pool.submit(work, items[started])] = started
                started += 1
            if not running:
                break
            finished, _ = wait(running, timeout=1.0, return_when=FIRST_COMPLETED)
            for future in finished:
                position = running.pop(future)
                try:
                    done[position] = future.result()
                    if on_done is not None:
                        on_done(items[position], done[position])
                except BaseException as exc:
                    # Requests already running can finish with useful, billed evidence.
                    # Deliver their checkpoints before propagating the original failure.
                    if failure is None:
                        failure = exc
    if failure is not None:
        raise failure
    return [done[position] for position in range(len(items))]


# ---------------------------------------------------------------------------
# Setup check: does the key work, and does the model answer in Jobcu's format?
# ---------------------------------------------------------------------------


class _ConnectionProbe(BaseModel):
    ok: bool
    word: str


@dataclass
class CheckResult:
    ok: bool
    message: str


def check_setup(settings: Settings, keys: KeyStore | None = None, **client_args) -> CheckResult:
    # A connection test answers in seconds; Flex queueing would make it wait minutes.
    settings = settings.model_copy(deep=True)
    settings.ai.flex_processing = False
    client = AIClient(settings, keys, patient=False, **client_args)
    models = [client.model_for(False)] if settings.ai.model.strip() else []
    if settings.ai.reasoning_model.strip():
        models.append(client.model_for(True))
    if not models:
        return CheckResult(False, "Please choose an AI model first.")
    try:
        for reasoning in ([False, True] if len(models) == 2 else [False]):
            answer = client.generate(
                _ConnectionProbe,
                step="setup_check",
                system="You are a connection test for an app.",
                prompt='Reply with "ok" set to true and "word" set to "jobcu".',
                reasoning=reasoning,
                max_output_tokens=2000,
            )
            if not answer.ok or answer.word.strip().lower() != "jobcu":
                return CheckResult(
                    False,
                    "The model answered, but not correctly. A different model may work better.",
                )
    except AIRateLimited:
        return CheckResult(
            False,
            "The key works, but the AI provider says you've hit a short-term limit. "
            "Wait a minute and test again.",
        )
    except AIError as exc:
        log.warning("Setup check failed: %s", exc.detail or exc.message)
        return CheckResult(False, exc.message)
    if len(models) == 2:
        return CheckResult(True, "Connection works. Both models answer in the format Jobcu needs.")
    return CheckResult(True, "Connection works. The model answers in the format Jobcu needs.")


def _accepts_argument(method, name: str) -> bool:
    try:
        params = inspect.signature(method).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


def check_research_setup(settings: Settings, keys: KeyStore | None = None,
                         **client_args) -> CheckResult:
    """An explicit generation probe for the separate research key/model, not a web lookup."""
    ai = settings.ai
    if ai.research_provider is None or not ai.research_model.strip():
        return CheckResult(False, "Please choose an online research provider and model first.")
    probe = settings.model_copy(deep=True)
    probe.ai.provider = ai.research_provider
    probe.ai.model = ai.research_model
    probe.ai.reasoning_model = ""
    probe.ai.research_provider = None
    probe.ai.research_model = ""
    result = check_setup(probe, keys, **client_args)
    if result.ok:
        result.message = "Research model connection works. Online search permission was not tested."
    return result
