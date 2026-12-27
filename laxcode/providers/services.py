"""Cloud services that speak OpenAI's language"""

from __future__ import annotations

from typing import Any

from .openai import CompatibleProvider


class Service(CompatibleProvider):
    """Many of their models refuse a longer answer, and some count it against a limit in advance."""

    longest = 8192

    def _limits(self) -> dict[str, Any]:
        limits = super()._limits()
        return {**limits, "max_tokens": min(limits["max_tokens"], self.longest)}


class GroqProvider(Service):
    label = "Groq"
    default_base_url = "https://api.groq.com/openai/v1"


class GoogleProvider(Service):
    label = "Google Gemini"
    default_base_url = "https://generativelanguage.googleapis.com/v1beta/openai"


class OpenRouterProvider(Service):
    label = "OpenRouter"
    default_base_url = "https://openrouter.ai/api/v1"


class MistralProvider(Service):
    label = "Mistral"
    default_base_url = "https://api.mistral.ai/v1"


class CerebrasProvider(Service):
    label = "Cerebras"
    default_base_url = "https://api.cerebras.ai/v1"


class SarvamProvider(Service):
    label = "Sarvam"
    default_base_url = "https://api.sarvam.ai/v1"
    default_model = "sarvam-105b"


class DeepSeekProvider(Service):
    label = "DeepSeek"
    default_base_url = "https://api.deepseek.com/v1"
