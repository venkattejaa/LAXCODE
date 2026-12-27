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
# Letters or symbols for Unicode, but nobody can see them. Two that ordinary emoji have are left out.
UNSEEN = {
    0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x2800, 0x3164, 0xFFA0,
    *range(0x180B, 0x1810), *range(0xFE00, 0xFE0E), *range(0xE0100, 0xE01F0),
}  # fmt: skip


def visible(text: str) -> str:
    """Show hidden characters, so text can't disguise what it does or control the terminal. A long
    gap of empty lines becomes a note, because it could push something out of sight."""
    text = "".join(
        c if c in "\n\t" or (c.isprintable() and ord(c) not in UNSEEN) else f"<{ord(c):#x}>"
        for c in text
    )
    return re.sub(
        r"\n(?:[^\S\n]*\n){5,}", lambda m: f"\n<{m.group().count(chr(10)) - 1} empty lines>\n", text
    )


def find_program(name: str) -> str:
    """The full path of a program. Raises FileNotFoundError.

    Windows would look in the current folder first, so a project could bring its own npx or git."""
    if os.path.dirname(name):
        return name
    endings = [""]
    if os.name == "nt":
        known = os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").lower().split(";")
        endings = [""] if os.path.splitext(name)[1].lower() in known else known
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        for ending in endings if os.path.isabs(folder) else []:
            path = os.path.join(folder, name + ending)
            if os.path.isfile(path) and (os.name == "nt" or os.access(path, os.X_OK)):
                return path
    raise FileNotFoundError(name)


def on_network(text: str) -> bool:
    """Whether Windows would contact another computer for this path, and show it who the user is"""
    text = text.replace("/", "\\")
    if text.startswith(("\\\\?\\", "\\\\.\\")) and text[4:8].upper() != "UNC\\":
        return False
    return os.name == "nt" and text.startswith("\\\\")


def _link_to_network(path: Path, root: Path, more: int = 8) -> bool:
    for part in [path, *path.parents]:
        if part == root or not part.is_relative_to(root):
            return False
        if os.path.islink(part):
            target = os.readlink(part)
            return on_network(target) or (
                more > 0 and _link_to_network(part.parent / target, root, more - 1)
            )
    return False


def inside(root: Path, text: str) -> Path:
    """The full path, if it is in this folder. Raises ValueError, before anything is opened."""
    if on_network(text) and not text.lower().startswith(str(root).lower() + os.sep):
        raise ValueError(f"Security error: {text} is on another computer")
    if os.name == "nt" and _link_to_network(root / text, root):
        raise ValueError(f"Security error: {text} is a link to another computer")
    path = (root / text).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f"Security error: {text} is outside the workspace {root}")
    return path


def workspace_path(text: str) -> Path:
    """The full path, if it is inside the folder LAXCODE was started in. Raises ValueError."""
    root = Path.cwd().resolve()
    if os.name == "nt" and ":" in os.path.splitdrive(text)[1]:  # file.txt:hidden is another file
        raise ValueError(f"Not a file path: {text}")
    return inside(root, text)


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
