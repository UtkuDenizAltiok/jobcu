"""Supported AI providers, listed alphabetically. Users choose their provider and model."""

from dataclasses import dataclass

from jobcu.ai.anthropic_adapter import AnthropicAdapter
from jobcu.ai.antigravity_cli import AntigravityCLI
from jobcu.ai.antigravity_cli import plan_model_problem as gemini_plan_model_problem
from jobcu.ai.base import ProviderAdapter
from jobcu.ai.chatgpt_account import ChatGPTAccount
from jobcu.ai.chatgpt_adapter import ChatGPTPlanAdapter
from jobcu.ai.claude_code import ClaudeCode, plan_model_problem
from jobcu.ai.claude_plan_adapter import ClaudePlanAdapter
from jobcu.ai.compatible_adapter import (
    CompatibleAdapter,
    CompatibleMessagesAdapter,
    CompatibleResponsesAdapter,
    OpenRouterAdapter,
)
from jobcu.ai.gemini_adapter import GeminiAdapter
from jobcu.ai.gemini_plan_adapter import GeminiPlanAdapter
from jobcu.ai.mimo_adapter import MiMoAdapter
from jobcu.ai.openai_adapter import OpenAIAdapter
from jobcu.settings import PLAN_PROVIDERS, AISettings


@dataclass(frozen=True)
class ProviderInfo:
    id: str
    name: str
    adapter: type[ProviderAdapter]
    key_page: str  # where users create a key
    needs_base_url: bool = False
    key_optional: bool = False
    model_hint: str = ""  # shown under the model box

    @property
    def key_name(self) -> str:
        return f"ai_{self.id}"

    @property
    def plan(self) -> bool:
        """Runs on the person's own subscription plan after signing in, with no key."""
        return self.id in PLAN_PROVIDERS


PROVIDERS: dict[str, ProviderInfo] = {
    info.id: info
    for info in (
        ProviderInfo(
            "anthropic", "Anthropic (Claude)", AnthropicAdapter,
            key_page="https://platform.claude.com/settings/keys",
        ),
        ProviderInfo("chatgpt", "ChatGPT plan (your subscription)", ChatGPTPlanAdapter,
                     key_page=""),
        ProviderInfo("claude", "Claude plan (your subscription)", ClaudePlanAdapter,
                     key_page=""),
        ProviderInfo("gemini_plan", "Gemini plan (your subscription)", GeminiPlanAdapter,
                     key_page=""),
        ProviderInfo(
            "gemini", "Google (Gemini)", GeminiAdapter,
            key_page="https://aistudio.google.com/apikey",
        ),
        ProviderInfo(
            "openai", "OpenAI", OpenAIAdapter,
            key_page="https://platform.openai.com/api-keys",
        ),
        ProviderInfo(
            "openrouter", "OpenRouter", OpenRouterAdapter,
            key_page="https://openrouter.ai/settings/keys",
            model_hint="Add @ and a host to always use that host, for example "
                       "deepseek/deepseek-v4.1-flash-1017@fireworks. Without one, OpenRouter "
                       "can pick a different, possibly compressed, copy for each request.",
        ),
        ProviderInfo(
            "mimo", "Xiaomi (MiMo)", MiMoAdapter,
            key_page="https://platform.xiaomimimo.com/",
        ),
        ProviderInfo(
            "openai_compatible", "Other API", CompatibleAdapter,
            key_page="", needs_base_url=True, key_optional=True,
        ),
    )
}


def setup_problem(provider: str, key: str, ai: AISettings) -> str | None:
    """What the person still has to do before this provider can answer, or None."""
    info = PROVIDERS[provider]
    if provider == "claude":
        models = [model for model in (ai.model, ai.reasoning_model) if model.strip()]
        return ClaudeCode().problem() or next(
            (problem for model in models if (problem := plan_model_problem(model))), None)
    if provider == "gemini_plan":
        models = [model for model in (ai.model, ai.reasoning_model) if model.strip()]
        return AntigravityCLI().problem() or next(
            (problem for model in models if (problem := gemini_plan_model_problem(model))), None)
    if info.plan:
        return ChatGPTAccount().problem()
    if not key and not info.key_optional:
        return "Please enter your AI key in Settings first."
    if info.needs_base_url and not ai.base_url.strip():
        return "Please enter the provider's address in Settings first."
    return None


def configured_adapter(provider: str, key: str, ai: AISettings, *, timeout=180.0, session_id=""
                       ) -> ProviderAdapter:
    """Keep native keys on their native hosts; only Other uses the supplied address."""
    if provider != "openai_compatible":
        adapter = PROVIDERS[provider].adapter(key, timeout=timeout)
        if getattr(adapter, "can_flex", False):
            adapter.flex = ai.flex_processing
        if getattr(adapter, "can_batch", False):
            # Batch work is stored at the provider until deleted, as a recoverable request is.
            adapter.batch = ai.flex_processing and ai.recover_interrupted_requests
        return adapter
    options = {"base_url": ai.base_url.strip(), "timeout": timeout, "session_id": session_id}
    if ai.compatible_protocol == "responses":
        return CompatibleResponsesAdapter(key, **options)
    if ai.compatible_protocol == "messages":
        return CompatibleMessagesAdapter(key, **options)
    return CompatibleAdapter(key, reasoning=ai.compatible_reasoning,
                             medium=ai.compatible_medium, **options)
