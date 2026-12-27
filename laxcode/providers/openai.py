"""OpenAI, and every server that speaks the same language"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from typing import Any

import aiohttp

from .base import Message, Provider, ProviderError, Response, ToolCall


def read_arguments(text: Any) -> dict[str, Any] | None:
    """The arguments of a tool call, or None if the model did not send a JSON object."""
    if text in (None, ""):
        return {}
    try:
        data = json.loads(text) if isinstance(text, str) else text
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


class OpenAIProvider(Provider):
    """OpenAI"""

    label = "OpenAI"
    default_base_url = "https://api.openai.com/v1"

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.config.api_key}"} if self.config.api_key else {}

    def _limits(self) -> dict[str, Any]:
        return {"max_completion_tokens": self.config.max_tokens}

    @staticmethod
    def _message(m: Message) -> dict[str, Any]:
        out: dict[str, Any] = {"role": m.role, "content": m.content}
        if m.tool_calls:
            out["tool_calls"] = [
                {
                    "id": c.id,
                    "type": "function",
                    "function": {"name": c.name, "arguments": json.dumps(c.arguments or {})},
                }
                for c in m.tool_calls
            ]
        if m.role == "tool":
            out["tool_call_id"] = m.tool_call_id
        return out

    def _messages(self, messages: list[Message]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for m in messages:
            if m.role == "assistant" and not m.content.strip() and not m.tool_calls:
                continue  # some servers refuse an empty answer, or two user messages in a row
            if m.role == "user" and out and out[-1]["role"] == "user":
                out[-1]["content"] += "\n\n" + m.content
            else:
                out.append(self._message(m))
        return out

    async def chat(self, messages: list[Message], tools: list[dict] | None = None) -> Response:
        body = {
            "model": self.config.model,
            "messages": self._messages(messages),
            **self._limits(),
        }
        if tools:
            body["tools"] = tools
        data = await self._request("POST", "/chat/completions", body)
        try:
            choice = data["choices"][0]
            message = choice["message"]
            calls = [
                ToolCall(
                    c.get("id") or f"call_{uuid.uuid4().hex[:12]}",
                    c["function"]["name"],
                    read_arguments(c["function"].get("arguments")),
                )
                for c in message.get("tool_calls") or []
            ]
            text = message.get("content") or ""
            # Some models put their private thinking in front of the answer.
            text = re.sub(r"^\s*<think>.*?(</think>|\Z)\s*", "", text, flags=re.S)
        except (KeyError, IndexError, TypeError, AttributeError):
            raise ProviderError(f"{self.label} sent an answer I can't read.") from None
        usage = data.get("usage") or {}
        return Response(
            content=text,
            tool_calls=calls,
            input_tokens=usage.get("prompt_tokens") or 0,
            output_tokens=usage.get("completion_tokens") or 0,
            model=self.config.model,
            finish_reason=choice.get("finish_reason") or "",
        )


class CompatibleProvider(OpenAIProvider):
    """Servers that use OpenAI's format with the older setting names"""

    def _limits(self) -> dict[str, Any]:
        return {
            "max_tokens": self.config.max_tokens,
            "temperature": self.config.temperature,
            "top_p": self.config.top_p,
        }


class LocalProvider(CompatibleProvider):
    """A model on this computer, in Ollama, LM Studio, llama.cpp or a similar app"""

    label = "The local model server"
    default_base_url = "http://127.0.0.1:11434/v1"  # Ollama
    needs = 8000  # tokens
    checked = False

    async def chat(self, messages: list[Message], tools: list[dict] | None = None) -> Response:
        response = await super().chat(messages, tools)
        if not self.checked:  # now the model is loaded, so its room is known
            room = await self._room()
            if room is not None and room < self.needs:
                raise ProviderError(
                    f"Ollama gives {self.config.model} only {room:,} tokens and forgets the start of "
                    "anything longer, which is too little to work on code. Raise the context length "
                    "in Ollama's settings to 16,000 or more, then send your message again."
                )
            self.checked = True
        return response

    async def _room(self) -> int | None:
        """How many tokens Ollama gives the model, or None if this is another app"""
        names = (self.config.model, f"{self.config.model}:latest")
        try:
            async with self.session.get(
                self.base_url.removesuffix("/v1") + "/api/ps",
                timeout=aiohttp.ClientTimeout(total=5),
            ) as r:
                running = (await r.json(content_type=None))["models"]
            return next((int(m["context_length"]) for m in running if m["name"] in names), None)
        except (aiohttp.ClientError, asyncio.TimeoutError):
            return None
        except (ValueError, LookupError, TypeError, AttributeError):  # not Ollama
            return None
