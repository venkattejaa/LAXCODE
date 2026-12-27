"""Conversations, saved in ~/.laxcode/sessions"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from ..providers.base import Message, ToolCall


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


@dataclass
class Session:
    """One conversation. Messages are only ever added at the end: some providers refuse a
    conversation whose earlier messages have changed."""

    session_id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    messages: list[Message] = field(default_factory=list)
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)
    workspace: str = ""
    input_tokens: int = 0
    output_tokens: int = 0

    def add(self, message: Message) -> None:
        self.messages.append(message)
        self.updated_at = _now()

    def unanswered(self) -> list[ToolCall]:
        """Tool calls at the end of the conversation that have no result yet"""
        done = set()
        for m in reversed(self.messages):
            if m.role == "tool":
                done.add(m.tool_call_id)
            else:
                return [c for c in m.tool_calls if c.id not in done]
        return []

    @classmethod
    def from_dict(cls, data: dict) -> Session:
        messages = [
            Message(
                **{
                    **m,
                    "tool_calls": [ToolCall(**c) for c in m.get("tool_calls", [])],
                }
            )
            for m in data["messages"]
        ]
        return cls(**{**data, "messages": messages})


class SessionStore:
    """Saves and lists conversations"""

    def __init__(self, folder: Path | None = None):
        self.folder = folder or Path.home() / ".laxcode" / "sessions"

    def save(self, session: Session) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        self.folder.chmod(0o700)  # Windows uses the folder's own permissions instead
        text = json.dumps(asdict(session), indent=2, ensure_ascii=False)
        (self.folder / f"{session.session_id}.json").write_text(text, encoding="utf-8")

    def load(self, session_id: str) -> Session | None:
        """A saved conversation, or None if there is none or an older version wrote it"""
        if not re.fullmatch(r"[0-9a-f]{8}", session_id):
            return None
        try:
            text = (self.folder / f"{session_id}.json").read_text(encoding="utf-8")
            return Session.from_dict(json.loads(text))
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def list_sessions(self) -> list[Session]:
        """All saved conversations that can be opened, newest first"""
        found = [self.load(path.stem) for path in self.folder.glob("*.json")]
        return sorted((s for s in found if s), key=lambda s: s.updated_at, reverse=True)
