"""Chooses who answers. When a key has reached its limit or a provider is down, the next key or backup
in the user's list takes over.

A conversation only ever goes to models in that list, so one with a model on this computer never
leaves it unless the user added a cloud model as a backup."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

from .base import PATIENCE, Message, Provider, ProviderConfig, ProviderError, Response, Show

# How long to leave a key or model alone when its provider doesn't say, in seconds
REST = {"limit": 60, "key": 3600, "model": 3600, "down": 30}
WHY = {
    "limit": "reached its limit",
    "key": "did not accept the key",
    "model": "can't run this model",
    "down": "is not answering",
}


def in_words(seconds: float) -> str:
    if seconds < 90:
        return f"{max(1, round(seconds))} seconds"
    return f"{round(seconds / 60)} minutes" if seconds < 5400 else f"{round(seconds / 3600)} hours"


def _places(p: Provider) -> tuple[tuple, tuple, tuple]:
    """What can rest: the whole provider, one key, or one model with that key"""
    key = p.config.api_key
    return (p.base_url,), (p.base_url, key), (p.base_url, key, p.config.model)


class Rests:
    """Who is resting, and until when. It outlives a change of model."""

    def __init__(self):
        self.until: dict[tuple, tuple[float, bool]] = {}  # and whether the provider named the time

    def add(self, p: Provider, e: ProviderError) -> None:
        everything, key, model = _places(p)
        place = {"down": everything, "key": key}.get(e.kind, model)
        seconds = REST[e.kind] if e.wait is None else e.wait
        self.until[place] = time.monotonic() + seconds, e.wait is not None

    def left(self, p: Provider) -> tuple[float, bool]:
        """Seconds until it is free again, and whether that is certain"""
        now = time.monotonic()
        ends = [self.until.get(place, (now, False)) for place in _places(p)]
        end, sure = max(ends, key=lambda x: x[0])
        return max(0.0, end - now), sure


class Router:
    """Looks like one provider to the agent"""

    def __init__(self, routes: list[Provider], rests: Rests | None = None):
        self.routes, self.rests = routes, rests or Rests()
        self.current = routes[0]  # the one that answered last
        self.tell: Callable[[str], None] = lambda text: None

    @property
    def label(self) -> str:
        return self.current.label

    @property
    def config(self) -> ProviderConfig:
        return self.current.config

    async def _ready(self) -> list[Provider]:
        """The routes to try now, in the user's order. If all rest, those that only may be busy still."""
        left = [(p, *self.rests.left(p)) for p in self.routes]
        if free := [p for p, seconds, _ in left if not seconds]:
            return free
        if unsure := [p for p, _, sure in left if not sure]:
            return unsure
        first, seconds, _ = min(left, key=lambda x: x[1])
        if seconds > PATIENCE:
            raise ProviderError(
                "Every key and model in your list has reached its limit. "
                f"{first.name} is free again in {in_words(seconds)}. "
                "You can add another key with /keys or another model with /backups."
            )
        await asyncio.sleep(seconds)
        return [first]

    async def chat(
        self, messages: list[Message], tools: list[dict] | None = None, show: Show | None = None
    ) -> Response:
        ready = await self._ready()
        problems: list[tuple[Provider, ProviderError]] = []
        down = set()
        for i, p in enumerate(ready):
            if p.base_url in down:  # so another key would not help
                continue
            others = [x for x in ready[i + 1 :] if _places(x)[1] != _places(p)[1]]
            p.tries = 1 if others else 3  # no waiting here when someone else can answer at once
            try:
                answer = await p.chat(messages, tools, show)
            except ProviderError as e:
                if show:
                    show("")
                if not e.kind and p is self.routes[0]:  # such as a conversation that is too long
                    raise
                problems.append((p, e))
                if e.kind:
                    self.rests.add(p, e)
                if e.kind == "down":
                    down.add(p.base_url)
                continue
            if p.name != self.current.name:
                why = next((f"{q.name} {WHY[e.kind]}. " for q, e in problems if e.kind), "")
                self.tell(f"{why}Now answering: {p.name}.")
            self.current = p
            return answer
        if len(problems) == 1:
            raise problems[0][1]
        raise ProviderError("\n".join(dict.fromkeys(f"{p.name}: {e}" for p, e in problems)))

    async def record_sizes(self) -> tuple[int, ...]:
        return min([await p.record_sizes() for p in self.routes])

    async def close(self) -> None:
        for p in self.routes:
            await p.close()
