"""OpenAI, and every server that speaks the same language"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import aiohttp

from .base import FULL, Message, Provider, ProviderError, Response, Show, ToolCall

SHOW_EVERY = 0.1  # seconds
# Some models put their private thinking in front of the answer.
THINKING = re.compile(r"^\s*<think>.*?(</think>|\Z)\s*", re.S)


async def _lines(r: aiohttp.ClientResponse) -> AsyncIterator[str]:
    """aiohttp's own way to get lines refuses long ones, and a whole file can be in one."""
    rest = b""
    async for data in r.content.iter_any():
        *lines, rest = (rest + data).split(b"\n")
        for line in lines:
            yield line.decode("utf-8", "replace").strip()
    yield rest.decode("utf-8", "replace").strip()


def _join(calls: list[dict], part: dict) -> None:
    """Add a piece of a call: first its name, then its arguments bit by bit. Servers differ in the
    rest. Some leave out the number, give every call the same one, or put a new id on every piece."""
    number, id, f = part.get("index"), part.get("id"), part.get("function") or {}
    name, arguments = f.get("name") or "", f.get("arguments") or ""
    old = next((c for c in reversed(calls) if number is None or c["index"] == number), None)
    if old is None or (name and old["function"]["name"] and not (id and id == old["id"])):
        new = {"name": name, "arguments": arguments}
        calls.append({"index": number, "id": id, "function": new})
    else:
        old["function"]["name"] = old["function"]["name"] or name
        old["function"]["arguments"] += arguments


def read_arguments(text: Any) -> dict[str, Any] | None:
    """The arguments of a tool call, or None if the model did not send a JSON object."""
    if text in (None, ""):
        return {}
    try:
        data = json.loads(text) if isinstance(text, str) else text
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def guess(data: Any) -> int:
    """About how many tokens this is, rather too many than too few: a third of the bytes, but a whole
    one for every digit and the mark after it. Tables and logs are that much longer than they look."""
    text = json.dumps(data, ensure_ascii=False)
    digits = sum(map(len, re.findall(r"[0-9]+[.,:/-]?", text)))
    return (len(text.encode()) + 2 * digits) // 3


class OpenAIProvider(Provider):
    """OpenAI"""

    label = "OpenAI"
    default_base_url = "https://api.openai.com/v1"
    streams = True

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

    async def _read(self, r: aiohttp.ClientResponse, show: Show) -> dict[str, Any]:
        """Put a streamed answer together, so the rest works as if it had come in one piece."""
        text, calls, reason, usage, done, last = "", [], "", None, False, 0.0
        async for line in _lines(r):
            kind, _, data = line.partition(":")
            if kind not in ("data", "error") or not data.strip():
                continue
            if data.strip() == "[DONE]":
                done = True
                break
            try:
                chunk = json.loads(data)
                problem = chunk if kind == "error" else chunk.get("error")
                for choice in (chunk.get("choices") or [])[:1]:
                    delta = choice.get("delta") or {}
                    text += delta.get("content") or ""
                    for part in delta.get("tool_calls") or []:
                        _join(calls, part)
                    reason = choice.get("finish_reason") or reason
                usage = chunk.get("usage") or usage
            except (ValueError, KeyError, TypeError, AttributeError):
                raise ProviderError(f"{self.label} sent an answer I can't read.") from None
            if problem:
                code = problem.get("code") if isinstance(problem, dict) else None
                status = code if isinstance(code, int) and 400 <= code < 600 else 500
                raise self._error(status, json.dumps(problem, ensure_ascii=False))
            if time.monotonic() - last >= SHOW_EVERY:
                seen = THINKING.sub("", text)
                if not "<think>".startswith(seen.strip()):  # that could still become private
                    show(seen)
                    last = time.monotonic()
        if not (done or reason):  # it broke off, so a call in it may be only half there
            raise aiohttp.ClientPayloadError("the answer has no end")
        message = {"content": text, "tool_calls": calls}
        return {"choices": [{"message": message, "finish_reason": reason}], "usage": usage}

    async def _send(self, body: dict, show: Show | None) -> dict[str, Any]:
        path = "/chat/completions"
        if not (show and self.streams):
            return await self._request("POST", path, body)

        async def read(r: aiohttp.ClientResponse) -> dict[str, Any]:
            try:
                return await self._read(r, show)
            except aiohttp.ClientError:
                show("")
                raise

        live = {**body, "stream": True, "stream_options": {"include_usage": True}}
        try:
            return await self._request("POST", path, live, read)
        except ProviderError as e:
            if not e.no_stream:
                raise
        self.streams = False
        return await self._request("POST", path, body)

    async def chat(
        self, messages: list[Message], tools: list[dict] | None = None, show: Show | None = None
    ) -> Response:
        body = {
            "model": self.config.model,
            "messages": self._messages(messages),
            **self._limits(),
        }
        if tools:
            body["tools"] = tools
        data = await self._send(body, show)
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
            text = THINKING.sub("", message.get("content") or "")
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
    room: int | None = None  # tokens, or None if the app doesn't say
    left: int | None = None  # tokens for the next answer
    counted: tuple[list[Message], int] = ([], 0)  # the last request and its real size
    more: dict[str, Any] = {}  # settings for one request

    async def chat(
        self, messages: list[Message], tools: list[dict] | None = None, show: Show | None = None
    ) -> Response:
        if self._too_long(messages, tools):
            self.room = await self._room()  # the user may have raised it
            self.checked = self.room is not None
            if error := self._too_long(messages, tools):
                raise error
        response = await self._answer(messages, tools, show)
        if not self.checked:  # now the model is loaded, so its room is known
            room = await self._room()
            if room is not None and room < self.needs:
                raise ProviderError(
                    f"Ollama gives {self.config.model} only {room:,} tokens and forgets the start of "
                    "anything longer, which is too little to work on code. Raise the context length "
                    "in Ollama's settings to 16,000 or more, then send your message again."
                )
            self.room, self.checked = room, True
            if error := self._too_long(messages, tools):  # an old conversation, without its start
                raise error
        self.counted = (list(messages), response.input_tokens)
        return response

    def _limits(self) -> dict[str, Any]:
        limits = {**super()._limits(), **self.more}
        if self.left is not None:  # a longer answer would push out the start of the conversation
            limits["max_tokens"] = min(self.config.max_tokens, self.left)
        return limits

    async def _answer(
        self, messages: list[Message], tools: list[dict] | None, show: Show | None
    ) -> Response:
        """Some models think first, and can use up their whole room before they say a word. Then ask
        once more without that."""
        r = await super().chat(messages, tools, show)
        if r.finish_reason == "length" and not r.content.strip() and not r.tool_calls:
            self.more = {"reasoning_effort": "none"}  # Ollama knows this. Most others ignore it
            try:
                r = await super().chat(messages, tools, show)
            except ProviderError:  # this server doesn't take it
                pass
            finally:
                self.more = {}
        if r.finish_reason == "length" and self.left and self.left < self.config.max_tokens:
            r.finish_reason = FULL
        return r

    def _too_long(self, messages: list[Message], tools: list[dict] | None) -> ProviderError | None:
        """Ollama doesn't say when a conversation is too long. It leaves out the oldest messages, such
        as what the user asked for, and answers as if nothing had happened."""
        self.left = None
        if self.room is None:
            return None
        old, size = self.counted
        if size and messages[: len(old)] == old:
            size += guess(self._messages(messages[len(old) :]))
        else:  # another conversation
            size = guess([self._messages(messages), tools or []])
        self.left = self.room - size
        if self.left >= min(self.config.max_tokens, self.room // 4):
            return None
        error = ProviderError(
            f"This conversation is too long for {self.config.model}. It takes about {size:,} tokens, and "
            f"Ollama gives it {self.room:,}, also for the answer. Type /compact to go on with a summary "
            "of it, or /new to start over. If that happens often, raise the context length in Ollama's "
            "settings."
        )
        error.too_long = True
        return error

    async def record_sizes(self) -> tuple[int, ...]:
        # The second one is for numbers and for other languages than English, which take more tokens.
        room = await self._room()
        size = max(4000, min(40_000, (room - 2500) * 3 // 2)) if room else 12_000
        return size, size // 3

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
