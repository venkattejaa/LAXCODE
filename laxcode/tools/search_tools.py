"""Searching inside files"""

from __future__ import annotations

import re
from fnmatch import fnmatch

from .base import Tool, ToolParameter, ToolResult, looks_secret, register_tool, workspace_path
from .file_tools import load_text, walk


@register_tool
class GrepTool(Tool):
    """Search inside files"""

    name = "grep"
    description = "Search the text files in the workspace for a regular expression, ignoring case."
    parameters = [
        ToolParameter("pattern", "string", "The regular expression"),
        ToolParameter("path", "string", "File or folder to search (default: all)", False, ""),
        ToolParameter("include", "string", "Only files like this, such as '*.py'", False, ""),
    ]
    LIMIT = 100
    MAX_BYTES = 1_000_000

    async def execute(self, pattern: str, path: str = "", include: str = "") -> ToolResult:
        try:
            regex = re.compile(pattern, re.IGNORECASE)
            root = workspace_path(path)
        except re.error as e:
            return ToolResult.fail(f"Invalid pattern: {e}")
        except (ValueError, OSError) as e:
            return ToolResult.fail(str(e))
        if not root.exists():
            return ToolResult.fail(f"Not found: {path}")

        lines, matches, searched = [], 0, 0
        for file in [root] if root.is_file() else walk(root):
            name = file.name if file == root else file.relative_to(root).as_posix()
            if include and not fnmatch(name, include) and not fnmatch(file.name, include):
                continue
            try:
                if looks_secret(file) or file.stat().st_size > self.MAX_BYTES:
                    continue
                text = load_text(file)
            except (ValueError, OSError):
                continue
            searched += 1
            for number, line in enumerate(text.splitlines(), 1):
                if regex.search(line):
                    matches += 1
                    if matches <= self.LIMIT:
                        lines.append(f"{name}:{number}: {line.strip()[:200]}")
        if matches > self.LIMIT:
            lines.append(f"... and {matches - self.LIMIT} more")
        return ToolResult.ok(
            "\n".join(lines) or f"No matches in {searched} files",
            files_searched=searched,
            matches_found=matches,
        )
