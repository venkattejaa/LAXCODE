"""Anthropic Claude"""

from __future__ import annotations

import re
from typing import Any

from .base import Message, Provider, ProviderError, Response, Show, ToolCall


def _id(text: str) -> str:
    """Claude accepts only these characters. Other providers also use dots and colons."""
    return re.sub(r"[^a-zA-Z0-9_-]", "_", text)


class AnthropicProvider(Provider):
    """Anthropic Claude"""

    label = "Anthropic"
    default_base_url = "https://api.anthropic.com/v1"
    default_model = "claude-opus-5-6"

    def _headers(self) -> dict[str, str]:
        return {"x-api-key": self.config.api_key, "anthropic-version": "2026-10-21"}

    @staticmethod
    def _blocks(m: Message) -> tuple[str, list[dict[str, Any]]]:
        if m.role == "tool":
            return "user", [
                {"type": "tool_result", "tool_use_id": _id(m.tool_call_id), "content": m.content}
            ]
        if m.role == "assistant" and m.raw:
            return "assistant", m.raw  # exactly as it came, including the thinking
        blocks: list[dict[str, Any]] = []
        if m.content.strip():
            blocks.append({"type": "text", "text": m.content})
        for c in m.tool_calls:  # from a conversation that began with another provider
            use = {"type": "tool_use", "id": _id(c.id), "name": c.name, "input": c.arguments or {}}
            blocks.append(use)
        return m.role, blocks

    def _body(self, messages: list[Message], tools: list[dict] | None) -> dict[str, Any]:
        turns: list[dict[str, Any]] = []
        for m in messages:
            if m.role == "system":
                continue
            role, blocks = self._blocks(m)
            if turns and turns[-1]["role"] == role:
                turns[-1]["content"] += blocks
            elif blocks:
                turns.append({"role": role, "content": list(blocks)})
        body = {
            "model": self.config.model,
            "max_tokens": self.config.max_tokens,
            "system": "\n\n".join(m.content for m in messages if m.role == "system"),
            "messages": turns,
        }
        if tools:
            functions = [t["function"] for t in tools]
            body["tools"] = [
                {
                    "name": f["name"],
                    "description": f["description"],
                    "input_schema": f["parameters"],
                }
                for f in functions
            ]
        return body

    async def chat(
        self, messages: list[Message], tools: list[dict] | None = None, show: Show | None = None
    ) -> Response:
        data = await self._request("POST", "/messages", self._body(messages, tools))
        try:
            blocks = data["content"]
            text = "".join(b["text"] for b in blocks if b["type"] == "text")
            calls = [
                ToolCall(b["id"], b["name"], b["input"] if isinstance(b["input"], dict) else None)
                for b in blocks
                if b["type"] == "tool_use"
            ]
        except (KeyError, TypeError):
            raise ProviderError("Anthropic sent an answer I can't read.") from None
        usage = data.get("usage") or {}
        return Response(
            content=text,
            tool_calls=calls,
            input_tokens=usage.get("input_tokens") or 0,
            output_tokens=usage.get("output_tokens") or 0,
            model=self.config.model,
            finish_reason=data.get("stop_reason") or "",
            raw=blocks,
        )
