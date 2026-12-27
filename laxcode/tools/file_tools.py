"""Reading, changing and finding files"""

from __future__ import annotations

import difflib
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .base import (
    SECRET_WARNING,
    Tool,
    ToolParameter,
    ToolResult,
    inside,
    looks_secret,
    register_tool,
    short_path,
    workspace_path,
)

# Folders full of files that are not the user's own work.
SKIP = {
    ".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".ruff_cache",
    ".pytest_cache", ".tox",
}  # fmt: skip


def load_text(path: Path) -> str:
    """The file's exact text, line endings included. Raises ValueError if it is not text."""
    if not path.exists():
        raise ValueError(f"File not found: {path}")
    if not path.is_file():
        raise ValueError(f"Not a file: {path}")
    try:
        text = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{path.name} is not a UTF-8 text file") from None
    if "\0" in text:
        raise ValueError(f"{path.name} is not a text file")
    return text


def save_text(path: Path, text: str) -> None:
    path.write_bytes(text.encode("utf-8"))  # bytes, so line endings stay as they are


def walk(root: Path) -> Iterator[Path]:
    """Every file under a folder that is still inside the workspace, skipping SKIP."""
    workspace = Path.cwd().resolve()
    for folder, names, files in os.walk(root):
        names[:] = sorted(n for n in names if n not in SKIP)
        for name in sorted(files):
            path = Path(folder, name)
            try:
                inside(workspace, str(path))  # a link can point anywhere
            except (ValueError, OSError):
                continue
            yield path


@register_tool
class FileReadTool(Tool):
    """Read a file"""

    name = "read"
    description = "Read a text file in the workspace, with line numbers."
    parameters = [
        ToolParameter("file_path", "string", "Path of the file"),
        ToolParameter("offset", "integer", "First line to read, counted from 1", False, 1),
        ToolParameter("limit", "integer", "How many lines to read", False, 2000),
    ]

    def needs_approval(self, args: dict[str, Any]) -> bool:
        return looks_secret(args["file_path"])

    def preview(self, args: dict[str, Any]) -> str:
        return f"{short_path(args['file_path'])}\n{SECRET_WARNING}"

    async def execute(self, file_path: str, offset: int = 1, limit: int = 2000) -> ToolResult:
        try:
            path = workspace_path(file_path)
            lines = load_text(path).splitlines()
        except (ValueError, OSError) as e:
            return ToolResult.fail(str(e))
        start = max(offset, 1)
        chosen = lines[start - 1 : start - 1 + max(limit, 1)]
        text = "\n".join(f"{i}: {line}" for i, line in enumerate(chosen, start))
        end = start + len(chosen) - 1
        if end < len(lines):
            text += f"\n(lines {start} to {end} of {len(lines)})"
        return ToolResult.ok(
            text or "(the file is empty)",
            file_path=str(path),
            total_lines=len(lines),
            start_line=start,
            end_line=end,
        )


@register_tool
class FileEditTool(Tool):
    """Create a file, or replace text in one"""

    name = "edit"
    description = (
        "Replace text in a file, or create a new file. old_string must match the file exactly and "
        "appear once. To create a file, use an empty old_string."
    )
    parameters = [
        ToolParameter("file_path", "string", "Path of the file"),
        ToolParameter("old_string", "string", "The text to replace, or empty for a new file"),
        ToolParameter("new_string", "string", "The text to put there"),
    ]
    dangerous = True

    def preview(self, args: dict[str, Any]) -> str:
        old, new = args["old_string"], args["new_string"]
        title = f"{short_path(args['file_path'])}{'' if old else '  (new file)'}"
        lines = list(difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=2))
        return "\n".join([title, *(lines[2:] or ["(only the end of a line changes)"])])

    async def execute(self, file_path: str, old_string: str, new_string: str) -> ToolResult:
        try:
            path = workspace_path(file_path)
            if old_string == "":
                if path.exists() and (not path.is_file() or path.stat().st_size):
                    return ToolResult.fail(
                        f"{file_path} already exists. Read it, then replace part of it."
                    )
                path.parent.mkdir(parents=True, exist_ok=True)
                save_text(path, new_string)
                return ToolResult.ok(f"Created {file_path}", file_path=str(path), start_line=1)

            text = load_text(path)
            old, new = old_string, new_string
            if "\r\n" in text:  # the model writes \n, but the file must keep its own line endings
                old, new = (s.replace("\r\n", "\n").replace("\n", "\r\n") for s in (old, new))
                if old not in text:  # a file with both kinds
                    old, new = old_string, new_string
            found = text.count(old)
            if found == 0:
                return ToolResult.fail(
                    f"Text not found in {file_path}. Read the file and copy the text exactly."
                )
            if found > 1:
                return ToolResult.fail(
                    f"Multiple matches: the text appears {found} times. Include more lines around it."
                )
            save_text(path, text.replace(old, new, 1))
            line = text[: text.index(old)].count("\n") + 1
            return ToolResult.ok(
                f"Changed {file_path} at line {line}", file_path=str(path), start_line=line
            )
        except (ValueError, OSError) as e:
            return ToolResult.fail(str(e))


@register_tool
class GlobTool(Tool):
    """Find files by name"""

    name = "glob"
    description = "Find files and folders by pattern, such as '**/*.py' or 'src/*.js'."
    parameters = [
        ToolParameter("pattern", "string", "The pattern"),
        ToolParameter("path", "string", "Folder to look in (default: the workspace)", False, ""),
    ]
    LIMIT = 300

    async def execute(self, pattern: str, path: str = "") -> ToolResult:
        try:
            root = workspace_path(path)
            if not root.is_dir():
                return ToolResult.fail(f"Not a folder: {path}")
            workspace = Path.cwd().resolve()
            found = []
            for match in root.glob(pattern):
                try:
                    inside(workspace, str(match))
                except ValueError:
                    continue
                if not SKIP & set(match.relative_to(root).parts):
                    found.append(match)
        except (ValueError, OSError, NotImplementedError, IndexError) as e:
            return ToolResult.fail(str(e) or f"Bad pattern: {pattern}")
        names = sorted(
            os.path.relpath(m, root).replace(os.sep, "/") + ("/" if m.is_dir() else "")
            for m in found
        )
        lines = names[: self.LIMIT]
        if len(names) > self.LIMIT:
            lines.append(f"... and {len(names) - self.LIMIT} more")
        return ToolResult.ok("\n".join(lines) or "Nothing matches", matches_found=len(names))
