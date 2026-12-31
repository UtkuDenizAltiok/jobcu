"""Shared building blocks for Jobcu's AI layer.

Each provider adapter turns its provider's answers and errors into these common
types, so the rest of Jobcu never needs to know which provider is in use.
"""

import re
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import httpx
import httpx2

from jobcu.settings import Effort

if TYPE_CHECKING:
    from jobcu.ai.request_recovery import RecoveryContext


def unique_answers[T](rows: list[T], identify: Callable[[T], str]) -> tuple[dict[str, T], set[str]]:
    """Fold identical repeats. Disagreeing rows are ambiguous even if a later row repeats."""
    answers = {}
    conflicts = set()
    for row in rows:
        key = identify(row)
        if key in conflicts:
            continue
        if key in answers and answers[key] != row:
            conflicts.add(key)
            del answers[key]
        else:
            answers[key] = row
    return answers, conflicts


@dataclass
class Usage:
    """Tokens used by one request. `output_tokens` includes any reasoning tokens."""

    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    reasoning_tokens: int = 0
    web_searches: int = 0  # search queries: the same allowance unit for every provider
    # Requests whose complete usage was not received; available counts are lower bounds.
    unreported_requests: int = 0
    # Result pages a provider bills on top of its queries (MiMo); priced like a query.
    web_results: int = 0
    # "flex" when the provider served the request at its half-price Flex tier; usage is then
    # recorded under "<model> (flex)" so its price differs from the normal tier's.
    service_tier: str = ""

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
            self.cached_input_tokens + other.cached_input_tokens,
            self.reasoning_tokens + other.reasoning_tokens,
            self.web_searches + other.web_searches,
            self.unreported_requests + other.unreported_requests,
            self.web_results + other.web_results,
            self.service_tier or other.service_tier,
        )


@dataclass
class RawReply:
    text: str
    usage: Usage
    recovery_id: str | None = None


@dataclass
class Source:
    """A page the AI used, so the person can check it."""

    url: str
    title: str = ""


@dataclass
class Citation:
    """A provider-linked passage in the generated notes, not independently verified facts."""

    text: str
    url: str


@dataclass
class ResearchReply:
    """An answer the AI looked up on the web, with the pages it used."""

    text: str
    sources: list[Source]
    usage: Usage
    # None: adapter has no passage mapping. Empty: mapping was available but no usable links.
    citations: list[Citation] | None = None
    recovery_id: str | None = None
    # Search steps the provider ran, where it says: one step can send several billed queries.
    search_steps: int = 0
    # Every page the provider's web searches returned, where it lists them, cited or not (an
    # answer may name an address without citing it). Not shown as evidence: only proof that a
    # named address is a page the search found, not one the model wrote from memory.
    search_results: list[Source] = field(default_factory=list)


class AIError(Exception):
    """An AI problem, with a message that a non-technical user can understand.

    `detail` keeps the provider's own wording for the log file.
    """

    retryable = False

    def __init__(self, message: str, detail: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.detail = detail
        self.usage: Usage | None = None
        self.recovery_id: str | None = None


class AIAuthError(AIError):
    pass


class AIModelNotFound(AIError):
    pass


class AIRateLimited(AIError):
    retryable = True

    def __init__(self, message: str, detail: str = "", retry_after: float | None = None):
        super().__init__(message, detail)
        self.retry_after = retry_after


class AIQuotaExhausted(AIError):
    """A daily limit or the account's credit is used up. Waiting a minute won't help."""


class AIPlanLimit(AIQuotaExhausted):
    """A subscription plan's usage limit, not money: the search waits for the plan to allow
    requests again, and the person can see and manage the limit at `manage_url`."""

    def __init__(self, message: str, detail: str = "", *, manage_url: str = "") -> None:
        super().__init__(message, detail)
        self.manage_url = manage_url


class AIUnavailable(AIError):
    retryable = True


class AIUsageUncertain(AIError):
    """Observed paid research failed without enough usage to safely repeat it."""


class AIConnectionError(AIUnavailable):
    """The connection failed, without a provider billing or service-status response."""

    def __init__(self, message: str, detail: str = "", *, request_sent: bool | None = None):
        super().__init__(message, detail)
        self.request_sent = request_sent


# The Anthropic and OpenAI libraries send through httpx2, Google's through httpx.
TRANSPORT_ERRORS = (httpx.TransportError, httpx2.TransportError)
_UNSENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout,
           httpx2.ConnectError, httpx2.ConnectTimeout, httpx2.PoolTimeout)


def connection_problem(exc: Exception) -> AIConnectionError:
    """A connect/pool failure precedes sending; read/write failures may have incurred charges."""
    current, seen = exc, set()
    while current.__cause__ is not None and id(current) not in seen:
        if isinstance(current, TRANSPORT_ERRORS):
            break  # keep HTTPX's dispatch classification above its lower-level socket cause
        seen.add(id(current))
        current = current.__cause__
    unsent = isinstance(current, _UNSENT)
    return AIConnectionError(MSG_CONNECTION, str(exc), request_sent=not unsent)


class AIBadRequest(AIError):
    pass


class AIReasoningUnsupported(AIBadRequest):
    """The provider explicitly rejects the reasoning control, rather than its value."""


def reasoning_control_refused(message: object, controls: tuple[str, ...]) -> bool:
    """Recognize whole control refusals, never quoted schema fields or unsupported levels.

    Only inspect the provider's error message, not the diagnostic envelope or request text.
    Unrecognized wording remains a normal bad request; guessing would change reasoning.
    """
    if not isinstance(message, str):
        return False
    control = r"[`'\"]?(?:" + "|".join(re.escape(name) for name in controls) + r")[`'\"]?"
    subject = rf"{control}(?: (?:parameter|setting))?"
    return bool(re.fullmatch(
        rf"(?:(?:unsupported (?:parameter|setting):\s*)?{subject} (?:is )?not supported"
        rf"(?: (?:for|by|with|on) (?:this|the) model)?"
        rf"|(?:this|the) model does not support (?:the )?{subject})[.!]?",
        message.strip(), re.IGNORECASE,
    ))


class AIWebSearchUnavailable(AIError):
    """Web research is unsupported or unavailable for this model/account, not a brief outage."""


class AIRefused(AIError):
    pass


class AIOutputTruncated(AIError):
    pass


class AIInvalidOutput(AIError):
    pass


class AIUnsourcedAnswer(AIInvalidOutput):
    """A research answer the provider's web search gave no usable source for. Its searches
    sometimes bring back no pages at all (MiMo: 1 to 2 of every 5 to 26 look-ups, Oct-Nov 2026),
    so the client asks once more before the check stays unchecked."""


# Problems with one answer, not with the connection or account: asking about less (one job
# instead of a batch), or asking again later, can still work.
ONE_ANSWER_PROBLEMS = (AIInvalidOutput, AIOutputTruncated, AIRefused)


class AILimitReached(AIError):
    """The user's own monthly limit in Jobcu's settings is reached."""


# Plain messages shared by all adapters.
MSG_KEY_REJECTED = (
    "The AI provider didn't accept the key. Please check that you copied the whole key, "
    "and that it belongs to the provider you picked."
)
MSG_NO_PERMISSION = (
    "The AI provider says this key isn't allowed to do this. Check the key's permissions "
    "on the provider's website."
)
MSG_MODEL_NOT_FOUND = (
    "The AI provider doesn't know this model name, or your key can't use it. "
    "Please pick a model from the list."
)
MSG_RATE_LIMITED = "The AI provider asked Jobcu to slow down temporarily."
MSG_QUOTA = (
    "Your AI allowance is used up for now (a daily limit, or no credit left). "
    "Check your account on the provider's website, or try again later."
)
MSG_UNAVAILABLE = (
    "Jobcu couldn't reach the AI provider. Check your internet connection. If it keeps "
    "happening, the provider may be having problems."
)
MSG_CONNECTION = (
    "Jobcu's connection to the AI provider was interrupted before it received a complete "
    "answer. Check your connection or try again later."
)
MSG_BAD_REQUEST = "The AI provider couldn't handle Jobcu's request."
MSG_NO_WEB_SEARCH = (
    "This AI provider can't look things up on the web from Jobcu, so anything that needs "
    "checking on the web is shown as \"not checked\"."
)
MSG_REFUSED = "The AI declined to answer this request."
MSG_TRUNCATED = "The AI's answer was cut off because it was too long."


class ProviderAdapter(ABC):
    """Talks to one AI provider. Created with the user's key for each use."""

    # True when the provider can search the web itself during an answer.
    can_search_the_web = False
    # Custom protocols must not silently remove a chosen reasoning control on a generic 400.
    strict_reasoning = False
    can_recover_requests = False
    # True when the provider offers a slower half-price tier (`flex` asks for it).
    can_flex = False
    flex = False
    # True when the provider has a batch service for work that can wait (`batch` allows it).
    can_batch = False
    batch = False
    # True when `complete_json` accepts `prompt_prefix` for prompt caching (Anthropic Messages
    # cache blocks, OpenAI Responses `prompt_cache_key`). Others receive `prompt_prefix + prompt`.
    supports_prompt_prefix = False
    # Optional ceiling on concurrent requests through this adapter (e.g. 1 for a local CLI plan
    # that should run one task at a time). None uses AIClient's default concurrency.
    max_parallel_requests: int | None = None

    def __init__(self, api_key: str, base_url: str = "", timeout: float = 180.0) -> None:
        self.api_key = api_key
        self.base_url = base_url
        self.timeout = timeout
        # The provider's library client is made on first use; several requests can start
        # together (AIClient.in_parallel), and a second client made alongside would be dropped
        # while its request is still loading.
        self._client_lock = threading.Lock()

    def configure_request_recovery(self, context: "RecoveryContext") -> None:
        """Optional provider capability; the default never enables remote storage."""
        return None

    def batching(self, model: str) -> bool:
        """Whether structured requests for `model` go to the provider's batch service now, so
        many may wait together; such requests are sent with `batch=True`."""
        return False

    @abstractmethod
    def complete_json(
        self,
        *,
        model: str,
        system: str,
        prompt: str,
        schema: dict,
        schema_name: str,
        effort: Effort | None,
        max_output_tokens: int,
    ) -> RawReply:
        """Ask for an answer that follows `schema` and return its raw text."""

    def research(
        self,
        *,
        model: str,
        system: str,
        prompt: str,
        max_searches: int,
        max_output_tokens: int,
        effort: Effort | None = None,
        fetch_pages: bool = True,
    ) -> ResearchReply:
        """Answer using live web search, naming the pages used. Providers that can't, say so."""
        raise AIError(MSG_NO_WEB_SEARCH)

    @abstractmethod
    def list_models(self) -> list[str]:
        """Model names this key can use, for the settings screen."""


def unique_sources(sources: list[Source]) -> list[Source]:
    """The same page is often cited several times; keep the first mention of each."""
    seen: dict[str, Source] = {}
    for source in sources:
        seen.setdefault(source.url, source)
    return list(seen.values())


def parse_retry_after(value: str | None) -> float | None:
    """Read a Retry-After value given in seconds."""
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        return None
