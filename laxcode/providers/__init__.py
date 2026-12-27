"""LLM providers for LAXCODE"""

from .anthropic import AnthropicProvider
from .base import Message, Provider, ProviderConfig, ProviderError, Response, ToolCall
from .nvidia_nim import NvidiaNIMProvider
from .openai import LocalProvider, OpenAIProvider
from .router import Rests, Router
from .services import (
    CerebrasProvider,
    DeepSeekProvider,
    GoogleProvider,
    GroqProvider,
    MistralProvider,
    OpenRouterProvider,
    SarvamProvider,
)

PROVIDERS: dict[str, type[Provider]] = {
    "nvidia": NvidiaNIMProvider,
    "groq": GroqProvider,
    "google": GoogleProvider,
    "openrouter": OpenRouterProvider,
    "mistral": MistralProvider,
    "cerebras": CerebrasProvider,
    "sarvam": SarvamProvider,
    "deepseek": DeepSeekProvider,
    "openai": OpenAIProvider,
    "anthropic": AnthropicProvider,
    "local": LocalProvider,
}

__all__ = [
    "PROVIDERS",
    "AnthropicProvider",
    "LocalProvider",
    "Message",
    "NvidiaNIMProvider",
    "OpenAIProvider",
    "Provider",
    "ProviderConfig",
    "ProviderError",
    "Response",
    "Rests",
    "Router",
    "ToolCall",
]
