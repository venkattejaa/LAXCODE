"""What every provider shares: messages, tool calls, answers and clear errors."""

from __future__ import annotations

import abc
import asyncio
import json
import math
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from email.utils import mktime_tz, parsedate_tz
from typing import Any
from urllib.parse import urlsplit

import aiohttp

FULL = "model_context_window_exceeded"  # Claude's word for a conversation that has no room left
TOO_LONG = re.compile(r"prompt is too long|context[ _](length|size|window)|maximum context", re.I)
# Groq says "too large" when a request is over its limit per minute.
LIMIT = re.compile(r"rate.?limit|tokens per (minute|day)|\bTPM\b", re.I)
KINDS = {429: "limit", 402: "limit", 401: "key", 403: "key", 404: "model", 410: "model"}
PATIENCE = 20  # seconds the user waits for a limit to end
# Models in a provider's list that cannot hold a conversation.
NOT_CHAT = re.compile(
    r"embed|rerank|retriev|guard|safety|reward|parse|whisper|tts|translate|clip|gliner|detector"
    r"|calibration|deci[ds]|moderation|dall-e|image|audio|realtime|transcribe|sora|starcoder",
    re.I,
)


class ProviderError(RuntimeError):
    """A problem described in words the user can act on."""

    no_stream = False  # the server only gives this model's answers whole
    too_long = False  # the model has no room for this conversation
    kind = ""  # why another key or model may still work: limit, key, model or down
    wait: float | None = None  # seconds until that is over, if the provider says


def _down(text: str) -> ProviderError:
    error = ProviderError(text)
    error.kind = "down"
    return error


def seconds_to_wait(header: str | None) -> float | None:
    """What a Retry-After header asks for: a number of seconds, or a date"""
    try:
        seconds = float(header or "")
    except ValueError:
        date = parsedate_tz(header or "")
        if date is None:
            return None
        seconds = mktime_tz(date) - time.time()
    return min(max(seconds, 0.0), 86_400.0) if math.isfinite(seconds) else None


@dataclass
class ToolCall:
    """A tool call from the model. The arguments are None if they could not be read."""

    id: str
    name: str
    arguments: dict[str, Any] | None


@dataclass
class Message:
    """One message. The role is system, user, assistant or tool."""

    role: str
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_call_id: str = ""
    raw: Any = None  # the provider's own form of an answer, to send back unchanged


@dataclass
class Response:
    """An answer from the model"""

    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    model: str = ""
    finish_reason: str = ""
    raw: Any = None


@dataclass
class ProviderConfig:
    """Settings for a provider"""

    model: str
    api_key: str = ""
    base_url: str = ""
    temperature: float = 0.3
    top_p: float = 0.95
    max_tokens: int = 16384
    timeout: float = 300.0


Show = Callable[[str], None]


class Provider(abc.ABC):
    """Base class for providers"""

    label = ""
    default_base_url = ""
    default_model = ""
    retry_wait = 2.0
    tries = 3

    def __init__(self, config: ProviderConfig):
        self.config = config
        self.base_url = (config.base_url or self.default_base_url).rstrip("/")
        parts = urlsplit(self.base_url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ProviderError(f"{self.base_url} is not an address. It must begin with https://")
        here = parts.hostname in ("localhost", "127.0.0.1", "::1")
        if config.api_key and parts.scheme == "http" and not here:
            raise ProviderError(
                f"Your key is not sent to {self.base_url}, because anyone on the way can read http. "
                "Use an address that begins with https://"
            )
        self.session: aiohttp.ClientSession | None = None

    @property
    def name(self) -> str:
        return f"{self.label}, {self.config.model}"

    @abc.abstractmethod
    async def chat(
        self, messages: list[Message], tools: list[dict] | None = None, show: Show | None = None
    ) -> Response:
        """Send the conversation and get one complete answer. A provider that can, also calls show(text)
        with the answer so far, again and again. An empty text means that it starts again."""

    @abc.abstractmethod
    def _headers(self) -> dict[str, str]:
        """The headers that sign a request"""

    async def record_sizes(self) -> tuple[int, ...]:
        """How long the record of a conversation may be when the model sums it up, in characters. The
        next one is for when the model has no room for the one before."""
        return 40_000, 12_000

    async def list_models(self) -> list[str]:
        """The chat models this provider offers right now"""
        data = await self._request("GET", "/models")
        try:
            names = {m["id"] for m in data["data"]}
        except (KeyError, TypeError):
            raise ProviderError(f"{self.label} sent a model list I can't read.") from None
        return sorted((n for n in names if not NOT_CHAT.search(n)), key=str.lower)

    async def _request(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        read: Callable[[aiohttp.ClientResponse], Awaitable[dict]] | None = None,
    ) -> dict[str, Any]:
        """read puts an answer together that the server sends bit by bit, if it does."""
        if self.session is None:
            timeout = aiohttp.ClientTimeout(total=self.config.timeout, connect=20)
            self.session = aiohttp.ClientSession(timeout=timeout)
        options: dict[str, Any] = {}
        if read:  # the limit is for each wait, because a long answer may take longer than that
            limit = aiohttp.ClientTimeout(total=None, connect=20, sock_read=self.config.timeout)
            options["timeout"] = limit
        status, text, wait = 0, "", None
        for attempt in range(self.tries):
            try:
                async with self.session.request(
                    method, self.base_url + path, headers=self._headers(), json=body, **options
                ) as r:
                    if read and r.status == 200 and r.content_type == "text/event-stream":
                        return await read(r)
                    status, text = r.status, await r.text(errors="replace")
                    wait = seconds_to_wait(r.headers.get("Retry-After"))
            except asyncio.TimeoutError:
                raise _down(
                    f"{self.label} did not answer within {self.config.timeout:.0f} seconds."
                ) from None
            except aiohttp.ClientConnectorError:
                raise _down(f"Could not connect to {self.label} at {self.base_url}.") from None
            except aiohttp.ClientError as e:  # the connection dropped part-way
                status, text, wait = 0, str(e) or "the connection dropped", None
            if status not in (0, 429, 502, 503, 529) or attempt == self.tries - 1:
                break
            if (wait or 0) > PATIENCE:
                break
            await asyncio.sleep(max(wait or 0, self.retry_wait * 2**attempt))
        if status != 200:
            raise self._error(status, text, wait)
        try:
            return json.loads(text)
        except ValueError:
            raise ProviderError(f"{self.label} sent an answer that is not JSON.") from None

    def _error(self, status: int, text: str, wait: float | None = None) -> ProviderError:
        too_long = status == 413 or (status != 429 and bool(TOO_LONG.search(text)))
        error = ProviderError(self._explain(status, text, too_long))
        error.no_stream = status == 400 and bool(re.search(r"\bstream", text))
        error.too_long, error.wait = too_long, wait
        if status == 413 and LIMIT.search(text):
            error.kind = "limit"
        elif not too_long:
            error.kind = "down" if status == 0 or status >= 500 else KINDS.get(status, "")
        return error

    def _explain(self, status: int, text: str, too_long: bool) -> str:
        if self.config.api_key:
            text = text.replace(self.config.api_key, "[key]")
        # People paste errors into public bug reports, so the account number stays out.
        text = re.sub(r" for account '[^']*'", "", text)
        detail = " ".join(text.split())[:300]
        if status in (401, 403):
            return (
                f"{self.label} did not accept the API key. Run 'laxcode setup' to enter it again."
            )
        if status in (404, 410):
            return (
                f"{self.label} can't run {self.config.model} for you. Its list can also show models "
                "that are not ready to use, so choose another one with 'laxcode setup', which tries "
                f"it out. ({status}: {detail})"
            )
        if too_long:
            return (
                f"This conversation is too long for {self.config.model}. Type /compact to go on with "
                "a summary of it, or /new to start over. "
                "If a new one is too long as well, choose a model with more room, or lower "
                f"max_tokens in the settings file, which /config shows. ({status}: {detail})"
            )
        if status in (402, 429):
            return (
                f"{self.label} says that a limit is reached ({status}: {detail}). Wait a little, or add "
                "another key or a backup model: see /keys and /backups."
            )
        if status == 0:
            return f"The connection to {self.label} kept dropping ({detail})."
        return f"{self.label} answered {status}: {detail}"

    async def close(self) -> None:
        if self.session:
            await self.session.close()
            self.session = None
