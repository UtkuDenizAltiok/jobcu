"""OpenAI through the official `openai` library (Responses API), plus shared helpers
for "Other API" providers."""

import hashlib

import openai

from jobcu.ai.base import (
    MSG_BAD_REQUEST,
    MSG_KEY_REJECTED,
    MSG_MODEL_NOT_FOUND,
    MSG_NO_PERMISSION,
    MSG_QUOTA,
    MSG_RATE_LIMITED,
    MSG_REFUSED,
    MSG_TRUNCATED,
    MSG_UNAVAILABLE,
    TRANSPORT_ERRORS,
    AIAuthError,
    AIBadRequest,
    AIError,
    AIInvalidOutput,
    AIModelNotFound,
    AIOutputTruncated,
    AIQuotaExhausted,
    AIRateLimited,
    AIReasoningUnsupported,
    AIRefused,
    AIUnavailable,
    ProviderAdapter,
    RawReply,
    ResearchReply,
    Source,
    Usage,
    connection_problem,
    parse_retry_after,
    reasoning_control_refused,
    unique_sources,
)
from jobcu.settings import Effort

# Words in model names that mean the model can't write text answers
# (image, audio, embedding models and similar). Used only to tidy the model list.
_NON_TEXT_MODEL_WORDS = (
    "embedding",
    "tts",
    "whisper",
    "dall-e",
    "image",
    "audio",
    "realtime",
    "moderation",
    "transcribe",
    "speech",
    "sora",
    "video",
)


class OpenAIAdapter(ProviderAdapter):
    can_search_the_web = True
    # Requests stream: a streamed answer keeps the connection busy, while a plain request can
    # wait silently past a network's idle limit (cut at 60.0 s on 2026-10-24, see Claude's).
    stream_requests = True
    supports_prompt_prefix = True
    # Pin parallel batches that share a large static prefix (scoring, quick_pass, title screening)
    # to the same OpenAI cache shard via `prompt_cache_key`, and place an explicit
    # `prompt_cache_breakpoint` after the static prefix with `system` in a `developer` input item
    # so models that use breakpoint caching (GPT-5.6+ / GPT-6.x) reuse both system and prefix
    # across single-turn batches (off on subclasses targeting third-party or plan endpoints).
    supports_prompt_cache_key = True
    _sdk_client: openai.OpenAI | None = None

    def __init__(self, api_key: str, base_url: str = "", timeout: float = 180.0) -> None:
        super().__init__(api_key, base_url=base_url, timeout=timeout)
        self._breakpoint_unsupported: set[str] = set()

    def _client(self) -> openai.OpenAI:
        with self._client_lock:
            if self._sdk_client is None:
                self._sdk_client = openai.OpenAI(
                    api_key=self.api_key, max_retries=0, timeout=self.timeout
                )
        return self._sdk_client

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
        prompt_prefix: str = "",
    ) -> RawReply:
        extra: dict = {}
        if effort:
            extra["reasoning"] = {"effort": effort}
        if self.supports_prompt_cache_key and prompt_prefix:
            extra["prompt_cache_key"] = hashlib.sha256(
                f"{model}\0{schema_name}\0{system}\0{prompt_prefix}".encode()
            ).hexdigest()[:32]
        base_request = dict(
            model=model,
            text={
                "format": {
                    "type": "json_schema",
                    "name": schema_name,
                    "schema": schema,
                    "strict": True,
                }
            },
            max_output_tokens=max_output_tokens,
            store=False,  # don't keep the user's data on OpenAI's side
            **extra,
        )
        plain_request = {**base_request, "instructions": system, "input": prompt_prefix + prompt}
        with self._client_lock:
            use_breakpoint = bool(
                self.supports_prompt_cache_key
                and prompt_prefix
                and model not in self._breakpoint_unsupported
            )
        if use_breakpoint:
            items: list[dict] = []
            if system:
                items.append({
                    "role": "developer",
                    "content": [{"type": "input_text", "text": system}],
                })
            items.append({
                "role": "user",
                "content": [
                    {
                        "type": "input_text",
                        "text": prompt_prefix,
                        "prompt_cache_breakpoint": {"mode": "explicit"},
                    },
                    {"type": "input_text", "text": prompt},
                ],
            })
            request = {**base_request, "input": items}
        else:
            request = plain_request
        try:
            response = self._create(**self._shape(request))
        except Exception as exc:
            error = self._translate(exc)
            if not (use_breakpoint and isinstance(error, AIBadRequest)
                    and _breakpoint_refused(error.detail)):
                raise error from exc
            # Older OpenAI models don't accept explicit `prompt_cache_breakpoint`: fall back to
            # plain `instructions` + string `input` (keeping `prompt_cache_key`) for this model.
            with self._client_lock:
                self._breakpoint_unsupported.add(model)
            try:
                response = self._create(**self._shape(plain_request))
            except Exception as again:
                raise self._translate(again) from again

        usage = _response_usage(response)
        self._check(response, usage)
        return RawReply(text=response.output_text, usage=usage)

    def research(
        self, *, model: str, system: str, prompt: str, max_searches: int, max_output_tokens: int,
        effort: Effort | None = None,
    ) -> ResearchReply:
        extra: dict = {}
        if effort:
            # Web search needs at least "low" reasoning where a model has reasoning at all.
            extra["reasoning"] = {"effort": "low" if effort == "minimal" else effort}
        request = dict(
            model=model,
            instructions=system,
            input=prompt,
            tools=[{"type": "web_search"}],
            max_tool_calls=max_searches,
            max_output_tokens=max_output_tokens,
            store=False,
            **extra,
        )
        try:
            response = self._create(**self._shape(self._with_search_results(request)))
        except Exception as exc:
            error = self._translate(exc)
            if not (isinstance(error, AIBadRequest) and self._lists_search_results
                    and "include" in str(error.detail).lower()):
                raise error from exc
            # A service that won't list its searches' pages still answers without them.
            self._lists_search_results = False
            try:
                response = self._create(**self._shape(request))
            except Exception as again:
                raise self._translate(again) from again
        sources, found, searches = [], [], 0
        for item in response.output:
            if getattr(item, "type", "") == "web_search_call":
                searches += 1
                found.extend(_pages_found(item))
            for part in getattr(item, "content", None) or []:
                for annotation in getattr(part, "annotations", None) or []:
                    url = getattr(annotation, "url", None)
                    if url:
                        sources.append(Source(url, getattr(annotation, "title", "") or ""))
        usage = _response_usage(response, searches=searches)
        self._check(response, usage)
        return ResearchReply(
            text=response.output_text,
            sources=unique_sources(sources),
            usage=usage,
            search_results=unique_sources(found),
        )

    # Asks the web search to list every page it returned (OpenAI's `include` option), so an
    # address the answer names without citing it can still be confirmed as a page the search
    # found (ChatGPT plan, 2026-12-04: 36 open postings named in plain text, none cited, none
    # kept). Turned off for this adapter if the service refuses the option.
    _lists_search_results = True

    def _with_search_results(self, request: dict) -> dict:
        return ({**request, "include": [SEARCH_RESULTS]} if self._lists_search_results
                else request)

    def list_models(self) -> list[str]:
        return list_openai_style_models(self._client())

    def _shape(self, request: dict) -> dict:
        """The request as this service takes it (the ChatGPT plan takes a few fields fewer)."""
        return request

    def _translate(self, exc: Exception) -> Exception:
        return translate_openai_error(exc)

    def _check(self, response, usage: Usage) -> None:
        _check_response(response, usage)

    def _stream_error(self, event) -> AIError:
        """An error event inside a stream that had begun."""
        return AIUnavailable(MSG_UNAVAILABLE, str(getattr(event, "message", "")))

    def _create(self, **request):
        """The final response. A stream that broke after it began did paid work: its usage is
        marked unknown rather than left out."""
        if not self.stream_requests:
            return self._client().responses.create(**request)
        began = False
        streamed: dict[int, object] = {}  # each finished item of the answer, by its place
        try:
            for event in self._client().responses.create(**request, stream=True):
                began = True
                kind = getattr(event, "type", "")
                if kind == "response.output_item.done":
                    streamed[getattr(event, "output_index", len(streamed))] = event.item
                if kind in ("response.completed", "response.incomplete", "response.failed"):
                    response = event.response
                    if not response.output and streamed:
                        # ChatGPT plan usage ends a web search's stream with a final answer
                        # that lists none of its items (2026-12-03: an employer look-up's 96,000
                        # input and 800 answer tokens read as no text, no search, no page): the
                        # items came one by one before it.
                        response.output = [streamed[index] for index in sorted(streamed)]
                    return response
                if kind == "error":
                    raise self._stream_error(event)
        except Exception as exc:
            error = self._translate(exc)
            if began and error.usage is None:
                error.usage = Usage(unreported_requests=1)
            raise error from exc
        error = AIInvalidOutput("The AI provider's answer stream ended without a final answer.")
        error.usage = Usage(unreported_requests=int(began))
        raise error


SEARCH_RESULTS = "web_search_call.action.sources"


def _pages_found(item) -> list[Source]:
    """The pages one web search call returned, where the service lists them."""
    action = getattr(item, "action", None)
    found = getattr(action, "sources", None)
    if found is None and isinstance(action, dict):
        found = action.get("sources")
    pages = []
    for page in found or []:
        url = page.get("url") if isinstance(page, dict) else getattr(page, "url", None)
        if isinstance(url, str) and url.startswith(("https://", "http://")):
            title = page.get("title") if isinstance(page, dict) else getattr(page, "title", "")
            pages.append(Source(url, title if isinstance(title, str) else ""))
    return pages


def _response_usage(response, *, searches: int = 0) -> Usage:
    receipt = response.usage
    complete = all(type(getattr(receipt, name, None)) is int
                   and getattr(receipt, name) >= 0 for name in ("input_tokens", "output_tokens"))
    return Usage(
        input_tokens=_attr(receipt, "input_tokens"),
        output_tokens=_attr(receipt, "output_tokens"),  # already includes reasoning
        cached_input_tokens=_attr(getattr(receipt, "input_tokens_details", None), "cached_tokens"),
        reasoning_tokens=_attr(getattr(receipt, "output_tokens_details", None), "reasoning_tokens"),
        web_searches=searches,
        unreported_requests=int(not complete),
    )


def _check_response(response, usage: Usage) -> None:
    """Partial text is not a completed answer; a failure can still have a bill."""
    failure = None
    if response.status == "incomplete":
        reason = getattr(response.incomplete_details, "reason", "")
        failure = AIRefused(MSG_REFUSED) if reason == "content_filter" \
            else AIOutputTruncated(MSG_TRUNCATED)
    elif response.status == "failed":
        failure = AIUnavailable("The AI provider reported that its request failed. "
                                "Completed work was kept. Try again later.",
                                getattr(response.error, "code", "") or "")
    elif response.status != "completed":
        failure = AIInvalidOutput("The AI provider did not confirm a completed answer.")
    for item in response.output:
        for part in getattr(item, "content", None) or []:
            if getattr(part, "type", "") == "refusal":
                failure = AIRefused(MSG_REFUSED, getattr(part, "refusal", ""))
    if failure is not None:
        failure.usage = usage
        raise failure


def list_openai_style_models(client: openai.OpenAI) -> list[str]:
    try:
        names = [model.id for model in client.models.list()]
    except Exception as exc:
        raise translate_openai_error(exc) from exc
    return sorted(
        name for name in names if not any(word in name.lower() for word in _NON_TEXT_MODEL_WORDS)
    )


def translate_openai_error(exc: Exception) -> Exception:
    detail = str(exc)
    if isinstance(exc, openai.AuthenticationError):
        return AIAuthError(MSG_KEY_REJECTED, detail)
    if isinstance(exc, openai.PermissionDeniedError):
        return AIAuthError(MSG_NO_PERMISSION, detail)
    if isinstance(exc, openai.NotFoundError):
        return AIModelNotFound(MSG_MODEL_NOT_FOUND, detail)
    if isinstance(exc, openai.RateLimitError):
        if "insufficient_quota" in detail or getattr(exc, "code", None) == "insufficient_quota":
            return AIQuotaExhausted(MSG_QUOTA, detail)
        retry_after = parse_retry_after(exc.response.headers.get("retry-after"))
        return AIRateLimited(MSG_RATE_LIMITED, detail, retry_after)
    if isinstance(exc, openai.APIStatusError):
        if exc.status_code == 402:
            return AIQuotaExhausted(MSG_QUOTA, detail)
        if exc.status_code >= 500:
            return AIUnavailable(MSG_UNAVAILABLE, detail)
        body = exc.body if isinstance(exc.body, dict) else {}
        error = body.get("error", body)
        if exc.status_code == 400 and isinstance(error, dict):
            controls = ("reasoning", "reasoning.effort", "reasoning_effort")
            code, param = error.get("code"), error.get("param")
            if (code == "unsupported_parameter" and param in controls) or (
                    code in (None, "unsupported_parameter", "invalid_request_error")
                    and param in (None, *controls)
                    and reasoning_control_refused(error.get("message"), controls)):
                return AIReasoningUnsupported(MSG_BAD_REQUEST, detail)
        return AIBadRequest(MSG_BAD_REQUEST, detail)
    if isinstance(exc, (openai.APIConnectionError, openai.APITimeoutError, *TRANSPORT_ERRORS)):
        return connection_problem(exc)
    if isinstance(exc, openai.APIError):
        # An error event inside a stream that had already started: the service failed after
        # accepting the request, so it carries no HTTP status of its own.
        body = exc.body if isinstance(exc.body, dict) else {}
        code = str(body.get("code") or body.get("type") or "").lower()
        if code == "429" or "rate" in code:
            return AIRateLimited(MSG_RATE_LIMITED, detail)
        if code == "402" or "quota" in code:
            return AIQuotaExhausted(MSG_QUOTA, detail)
        return AIUnavailable(MSG_UNAVAILABLE, detail)
    if isinstance(exc, AIError):
        return exc
    return AIBadRequest(MSG_BAD_REQUEST, detail)


def _breakpoint_refused(detail: str) -> bool:
    low = detail.lower()
    return ("prompt_cache_breakpoint" in low or "cache_breakpoint" in low
            or "explicit prompt cach" in low)


def _attr(obj, name: str) -> int:
    value = getattr(obj, name, None)
    return value if type(value) is int and value >= 0 else 0
