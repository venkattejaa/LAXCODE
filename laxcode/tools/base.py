"""What every tool shares"""

from __future__ import annotations

import abc
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

TYPES = {"string": str, "integer": int, "boolean": bool}
# Files that usually hold passwords or keys. Reading one would send it to the AI provider.
SECRET = re.compile(
    r"\.env(\..+)?|id_(rsa|dsa|ecdsa|ed25519)|.+\.(pem|key|p12|pfx|keystore|jks)"
    r"|\.envrc|.+_key\.txt|\.git-credentials|credentials(\.json)?|secrets?\.(json|ya?ml|toml)|\.netrc|\.npmrc|\.pypirc",
    re.I,
)
SECRET_WARNING = "This file may hold passwords or keys. Its text would be sent to your AI provider."
SAFE_SAMPLE = re.compile(r"\.env\.(example|sample|template)", re.I)


def workspace_path(text: str) -> Path:
    """The full path, if it is inside the folder LAXCODE was started in. Raises ValueError."""
    root = Path.cwd().resolve()
    if os.name == "nt" and ":" in os.path.splitdrive(text)[1]:  # file.txt:hidden is another file
        raise ValueError(f"Not a file path: {text}")
    path = (root / text).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f"Security error: {text} is outside the workspace {root}")
    return path


def short_path(text: str) -> str:
    """The real path from the workspace, or the text as it is if it leads outside."""
    try:
        return workspace_path(text).relative_to(Path.cwd().resolve()).as_posix()
    except (ValueError, OSError):
        return text


def looks_secret(path: str | Path) -> bool:
    """Whether a file usually holds keys, by its name and by the name of the file a link leads to"""
    names = {Path(path).name}
    try:
        names.add(workspace_path(str(path)).name)
    except (ValueError, OSError):
        pass
    return any(SECRET.fullmatch(n) and not SAFE_SAMPLE.fullmatch(n) for n in names)


@dataclass
class ToolResult:
    """Result of a tool"""

    success: bool
    output: str = ""
    error: str = ""
    data: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def ok(cls, output: str = "", **data) -> ToolResult:
        return cls(success=True, output=output, data=data)

    @classmethod
    def fail(cls, message: str, **data) -> ToolResult:
        return cls(success=False, error=message, data=data)


@dataclass
class ToolParameter:
    """A parameter of a tool"""

    name: str
    type: str
    description: str
    required: bool = True
    default: Any = None

    def to_dict(self) -> dict[str, Any]:
        result = {"type": self.type, "description": self.description}
        if self.default is not None:
            result["default"] = self.default
        return result


class Tool(abc.ABC):
    """Base class for tools"""

    name: str = ""
    description: str = ""
    parameters: list[ToolParameter] = []
    dangerous: bool = False  # True means it always asks the user first

    @abc.abstractmethod
    async def execute(self, **kwargs) -> ToolResult:
        """Do the work"""

    async def run(self, args: dict[str, Any]) -> ToolResult:
        return await self.execute(**args)

    def needs_approval(self, args: dict[str, Any]) -> bool:
        """Whether the user has to say yes first"""
        return self.dangerous

    def preview(self, args: dict[str, Any]) -> str:
        """What the user sees when asked. It must show everything that matters."""
        return "\n".join(f"{name}: {value}" for name, value in args.items())

    def get_schema(self) -> dict[str, Any]:
        """The description sent to the model, in OpenAI's format"""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {
                    "type": "object",
                    "properties": {p.name: p.to_dict() for p in self.parameters},
                    "required": [p.name for p in self.parameters if p.required],
                },
            },
        }

    def validate_params(self, params: dict[str, Any]) -> str | None:
        """What is wrong with the arguments, or None"""
        known = {p.name: p for p in self.parameters}
        for name, value in params.items():
            if name not in known:
                return f"Unknown parameter: {name}"
            wanted = known[name].type
            if not isinstance(value, TYPES[wanted]) or (
                wanted == "integer" and isinstance(value, bool)
            ):
                return f"{name} must be of type {wanted}"
        missing = [p.name for p in self.parameters if p.required and p.name not in params]
        return f"Missing required parameter: {missing[0]}" if missing else None


class ToolRegistry:
    """All tools, by name"""

    def __init__(self):
        self._tools: dict[str, Tool] = {}

    def register(self, tool_class: type[Tool]) -> None:
        tool = tool_class()
        self._tools[tool.name] = tool

    def copy(self) -> ToolRegistry:
        """One for a single conversation, which can get tools of its own"""
        new = ToolRegistry()
        new._tools = dict(self._tools)
        return new

    def add(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def get_all_schemas(self) -> list[dict[str, Any]]:
        return [tool.get_schema() for tool in self._tools.values()]

    def get_all_tools(self) -> list[Tool]:
        return list(self._tools.values())

    def list_tools(self) -> list[str]:
        return list(self._tools)


_registry = ToolRegistry()


def register_tool(tool_class: type[Tool]) -> type[Tool]:
    """Decorator that adds a tool"""
    _registry.register(tool_class)
    return tool_class


def get_registry() -> ToolRegistry:
    """All registered tools"""
    return _registry
