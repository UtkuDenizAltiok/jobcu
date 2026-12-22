"""OpenAI's models on the person's own ChatGPT plan, through Sign in with ChatGPT
(chatgpt_account.py) instead of a paid API key.

The same Responses API as OpenAIAdapter, as plan usage asks for it ("Models and inference",
"Preview limitations" and "Errors and recovery", read 2026-12-02):
- every request streams and is stored nowhere (`store: false`), with its input as a list of
  messages. Fields the plan doesn't take are left out: `max_output_tokens` (the answer's room is
  the model's own) and `max_tool_calls` (the web search budget is said in the request, as
  AIClient does for every provider);
- the access token goes with each request to OpenAI's public Responses API only, never to an
  address or headers from the environment, and never with an API organisation or project. A
  token OpenAI refuses before its end is renewed once;
- plan errors keep their meaning: a usage limit stops the search, which then waits for the plan
  to allow requests again (AIPlanLimit, as for a provider's spending cap); a plan Jobcu can't use
  is explained and never asked again; a refused feature is never sent again the same way.
"""

import openai

from jobcu.ai.base import (
    MSG_BAD_REQUEST,
    MSG_UNAVAILABLE,
    AIAuthError,
    AIBadRequest,
    AIError,
    AIModelNotFound,
    AIPlanLimit,
    AIReasoningUnsupported,
    AIUnavailable,
    AIWebSearchUnavailable,
    Usage,
)
from jobcu.ai.chatgpt_account import RESOURCE, USAGE_PAGE, ChatGPTAccount
from jobcu.ai.openai_adapter import OpenAIAdapter, translate_openai_error

# Request fields ChatGPT plan usage doesn't take (Preview limitations, read 2026-12-02).
UNSUPPORTED = frozenset({
    "background", "conversation", "max_output_tokens", "max_tool_calls", "metadata",
    "moderation", "multi_agent", "prompt", "prompt_cache_retention", "safety_identifier",
    "temperature", "top_logprobs", "top_p", "truncation", "user", "previous_response_id",
})

MSG_PLAN_LIMIT = (
    "Your ChatGPT plan's usage limit is reached for now: your plan's own limit, or the one set "
    "for Jobcu. You can see and manage it in ChatGPT's settings, under Usage."
)
MSG_NOT_ELIGIBLE = (
    "Your ChatGPT account can't use its plan in Jobcu. Plan use needs ChatGPT Plus or Pro, and "
    "a work or school workspace may not allow it. You can use an API key instead."
)
MSG_PLAN_BUSY = "ChatGPT couldn't check your plan's usage just now. Jobcu tries again shortly."
MSG_PERMISSION = (
    "OpenAI didn't accept Jobcu's permission to use your ChatGPT plan. Please choose \"Continue "
    "with ChatGPT\" in Settings to sign in again."
)
MSG_MODEL = "This model can't be used with your ChatGPT plan. Please pick one from the model list."
MSG_NO_PLAN_SEARCH = (
    "Your ChatGPT plan doesn't allow web search for this model or account, so anything that "
    "needs checking on the web is shown as \"not checked\"."
)
MSG_ROUTE = "ChatGPT plan usage refused this kind of request from Jobcu."


class _Unauthorized(AIAuthError):
    """OpenAI refused the access token itself; renewing it once may help."""


class ChatGPTPlanAdapter(OpenAIAdapter):
    can_search_the_web = True
    stream_requests = True  # plan usage takes streamed requests only
    supports_prompt_cache_key = False
    _http = None  # tests give the library a fictional OpenAI

    def __init__(self, api_key: str = "", base_url: str = "", timeout: float = 180.0, *,
                 account: ChatGPTAccount | None = None) -> None:
        # No key: the sign-in supplies the access token for each request.
        super().__init__("", base_url=RESOURCE, timeout=timeout)
        self.account = account or ChatGPTAccount()
        self.model_labels: dict[str, str] = {}  # display names for the model list

    def _client(self) -> openai.OpenAI:
        with self._client_lock:
            if self._sdk_client is None:
                # The token is sent per request (_headers), above anything the library takes
                # from the environment; the placeholder is never a credential. Naming the
                # Authorization header here also keeps one set in OPENAI_CUSTOM_HEADERS, in any
                # letter case, from going along beside the token: never a paid key with the plan.
                self._sdk_client = openai.OpenAI(
                    api_key="chatgpt-plan", base_url=RESOURCE, max_retries=0,
                    timeout=self.timeout, http_client=self._http,
                    default_headers={"Authorization": "Bearer chatgpt-plan"})
        return self._sdk_client

    @staticmethod
    def _headers(token: str) -> dict:
        return {"Authorization": f"Bearer {token}", "OpenAI-Organization": openai.Omit(),
                "OpenAI-Project": openai.Omit()}

    def _authorized(self, call):
        token = self.account.access_token()
        try:
            return call(self._headers(token))
        except _Unauthorized:
            return call(self._headers(self.account.renew_refused(token)))

    def _shape(self, request: dict) -> dict:
        shaped = {name: value for name, value in request.items() if name not in UNSUPPORTED}
        shaped["input"] = [{"role": "user", "content": request["input"]}]
        shaped["store"] = False
        # The pages a web search finds count toward the plan's usage like the request itself,
        # and a plan that runs out stops the search. Asked the same city-facts question on
        # 2026-12-03, the default context took 33,255 input tokens and five searches, "low"
        # 16,722 and two, with the same figure from the same source: a plan's look-ups bring
        # back the smaller context.
        if "tools" in shaped:
            shaped["tools"] = [{**tool, "search_context_size": "low"}
                               if tool.get("type") == "web_search" else tool
                               for tool in shaped["tools"]]
        return shaped

    def _create(self, **request):
        create = super()._create
        return self._authorized(lambda headers: create(**request, extra_headers=headers))

    def _translate(self, exc: Exception) -> Exception:
        return translate_plan_error(exc)

    def _check(self, response, usage: Usage) -> None:
        if getattr(response, "status", "") == "failed":
            error = getattr(response, "error", None)
            code = str(getattr(error, "code", "") or "")
            found = plan_error(code, None, f"response failed: {code} "
                                           f"{getattr(error, 'message', '') or ''}"[:400])
            if found is not None:
                found.usage = usage
                raise found
        super()._check(response, usage)

    def _stream_error(self, event) -> AIError:
        code = str(getattr(event, "code", "") or "")
        found = plan_error(code, getattr(event, "param", None),
                           f"stream error: {code} {getattr(event, 'message', '') or ''}"[:400])
        return found or super()._stream_error(event)

    def list_models(self) -> list[str]:
        """The signed-in account's models for a model picker, in OpenAI's order."""
        client = self._client()

        def fetch(headers: dict):
            try:
                return client.get("/models", cast_to=object, options={"headers": headers})
            except Exception as exc:
                raise self._translate(exc) from exc

        answer = self._authorized(fetch)
        models = answer.get("models") if isinstance(answer, dict) else None
        listed = [item for item in models if isinstance(item, dict)
                  and item.get("visibility") == "list"
                  and isinstance(item.get("slug"), str) and item["slug"]
                  ] if isinstance(models, list) else []
        self.model_labels = {item["slug"]: str(item.get("display_name") or item["slug"])
                             for item in listed}
        return [item["slug"] for item in listed]


def plan_error(code: str, param, detail: str) -> AIError | None:
    """The meaning of a ChatGPT plan error code (Errors and recovery), or None for others."""
    if code == "subscription_sharing_usage_limit_exceeded":
        # Don't guess when it resets: an app limit the person set can apply too.
        return AIPlanLimit(MSG_PLAN_LIMIT, detail, manage_url=USAGE_PAGE)
    if code == "subscription_sharing_user_not_eligible":
        return AIAuthError(MSG_NOT_ELIGIBLE, detail)
    if code in ("subscription_sharing_usage_unavailable", "subscription_sharing_user_unavailable"):
        return AIUnavailable(MSG_PLAN_BUSY, detail)  # the client's bounded retries
    if code == "subscription_sharing_unsupported_capability":
        name = str(param or "").lower()
        if name.startswith("reasoning"):
            return AIReasoningUnsupported(MSG_BAD_REQUEST, detail)  # asked again without it
        if name.startswith("tools") or "web_search" in name:
            return AIWebSearchUnavailable(MSG_NO_PLAN_SEARCH, detail)
        if name == "model":
            return AIModelNotFound(MSG_MODEL, detail)
        return AIBadRequest(MSG_BAD_REQUEST, detail)
    if code == "subscription_sharing_route_not_supported":
        return AIBadRequest(MSG_ROUTE, detail)
    if code == "subscription_sharing_invalid_user":
        return _Unauthorized(MSG_PERMISSION, detail)
    if code.startswith("chatpass_v2_"):
        return AIAuthError(MSG_PERMISSION, detail)
    return None


def translate_plan_error(exc: Exception) -> Exception:
    if isinstance(exc, AIError):
        return exc
    if isinstance(exc, openai.APIError):
        # Also an error the library read inside a stream that had begun (no HTTP status): a
        # usage limit there still waits for the plan rather than being asked again at once.
        status = getattr(exc, "status_code", None)
        body = exc.body if isinstance(exc.body, dict) else {}
        inner = body.get("error") if isinstance(body.get("error"), dict) else body
        code = str(inner.get("code") or getattr(exc, "code", None) or inner.get("type") or "")
        param = inner.get("param") or getattr(exc, "param", None)
        detail = (f"{status or 'stream'} {code or '-'} param={param or '-'} "
                  f"request={getattr(exc, 'request_id', None) or '-'}: {str(exc)[:300]}")
        found = plan_error(code, param, detail)
        if found is not None:
            return found
        # Admission refusals can come before a request starts, as {"detail": "..."}.
        if status == 401:
            return _Unauthorized(MSG_PERMISSION, detail)
        if status == 403 and isinstance(body.get("detail"), str):
            return AIAuthError("OpenAI didn't admit this ChatGPT plan request: "
                               f"{body['detail'][:200]}", detail)
        if status == 503:
            return AIUnavailable(MSG_UNAVAILABLE, detail)
    return translate_openai_error(exc)
