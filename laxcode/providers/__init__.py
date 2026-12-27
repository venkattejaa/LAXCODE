"""LLM providers for LAXCODE"""

from .anthropic import AnthropicProvider
from .base import Message, Provider, ProviderConfig, ProviderError, Response, ToolCall
from .nvidia_nim import NvidiaNIMProvider
from .openai import LocalProvider, OpenAIProvider

PROVIDERS: dict[str, type[Provider]] = {
    "nvidia": NvidiaNIMProvider,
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
    "ToolCall",
]
