"""Patches, tests and linting"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .base import (
    SECRET_WARNING,
    Tool,
    ToolParameter,
    ToolResult,
    looks_secret,
    register_tool,
    short_path,
    workspace_path,
)
from .file_tools import load_text, save_text, walk
from .shell_tools import python, run_process

RUFF_FILES = ("ruff.toml", ".ruff.toml", "pyproject.toml")
HEADER = re.compile(r"@@(?: -(\d+)(?:,(\d+))? \+\d+(?:,(\d+))?)? @@")


def parse_hunks(diff: str) -> list[tuple[int | None, list[str]]]:
    """The parts of a unified diff, as (first line number, lines). Raises ValueError."""
    lines = diff.replace("\r\n", "\n").removesuffix("\n").split("\n")
    hunks: list[tuple[int | None, list[str]]] = []
    files = 0
    skip = False
    old = new = 0  # lines the current part still has, according to its @@ line
    for i, line in enumerate(lines):
        if skip:  # the +++ line of a file header
            skip = False
        elif (
            (old <= 0 or new <= 0)  # or else it removes a line that starts with "-- "
            and line.startswith("--- ")
            and i + 1 < len(lines)
            and lines[i + 1].startswith("+++ ")
        ):
            files += 1
            skip = True
        elif match := HEADER.match(line):
            hunks.append((int(match[1]) if match[1] else None, []))
            old, new = (int(n or 1) if match[1] else 0 for n in match.group(2, 3))
        elif hunks and not line.startswith("\\"):  # "\\ No newline at end of file"
            if line and line[0] not in " +-":
                raise ValueError(
                    f"Every line of a diff must start with a space, + or -, but this does not: {line[:80]}"
                )
            hunks[-1][1].append(line or " ")
            old -= line[:1] != "+"
            new -= line[:1] != "-"
    if files > 1:
        raise ValueError("This diff changes several files. Send one diff for each file.")
    if not hunks:
        raise ValueError("Not a unified diff: it has no @@ line")
    return hunks


def apply_hunks(text: str, hunks: list[tuple[int | None, list[str]]]) -> str:
    """The changed text. Raises ValueError if any part does not fit exactly."""
    windows = text.count("\r\n")
    if windows and windows == text.count("\n"):
        return apply_hunks(text.replace("\r\n", "\n"), hunks).replace("\n", "\r\n")
    ending = "\r" if windows else ""  # some lines end one way and some the other
    lines = text.split("\n")
    moved = 0  # how far earlier hunks and wrong line numbers have shifted things
    after = 0  # hunks may not go back before the previous one
    for number, (start, hunk) in enumerate(hunks, 1):
        old = [line[1:] for line in hunk if line[0] in " -"]
        plain = [line.removesuffix("\r") for line in lines]

        def fits(at: int, old=old, plain=plain, after=after) -> bool:
            return at >= after and plain[at : at + len(old)] == old

        if not old:  # only new lines: they go after the line the header names
            if start is None:
                raise ValueError(f"Part {number} needs a line number or some lines around it")
            at = min(start + moved, len(lines))
        else:
            at = (start or 1) - 1 + moved
            if start is None or not fits(at):  # models often get the line number wrong
                places = [i for i in range(len(lines) - len(old) + 1) if fits(i)]
                if len(places) != 1:
                    why = "fits in several places" if places else "does not match the file"
                    raise ValueError(f"Part {number} {why}. Read the file and make a new diff.")
                at = places[0]
        result, position = [], at
        for line in hunk:
            if line[0] == "+":
                result.append(line[1:] + ending)
            else:
                if line[0] == " ":
                    result.append(lines[position])
                position += 1
        lines[at:position] = result
        after = at + len(result)
        if start is not None:
            moved = at - (start - (1 if old else 0)) + len(result) - len(old)
    return "\n".join(lines)


@register_tool
class FileDiffTool(Tool):
    """Change a file with a unified diff"""

    name = "apply_diff"
    description = (
        "Change one file with a unified diff. Good for several changes at once. Lines that stay "
        "start with a space, removed lines with -, new lines with +."
    )
    parameters = [
        ToolParameter("file_path", "string", "Path of the file"),
        ToolParameter("diff", "string", "The diff, with @@ lines"),
    ]
    dangerous = True

    def preview(self, args: dict[str, Any]) -> str:
        return f"{short_path(args['file_path'])}\n{args['diff']}"

    async def execute(self, file_path: str, diff: str) -> ToolResult:
        try:
            path = workspace_path(file_path)
            hunks = parse_hunks(diff)
            save_text(path, apply_hunks(load_text(path), hunks))
        except (ValueError, OSError) as e:
            return ToolResult.fail(str(e))
        return ToolResult.ok(f"Changed {file_path} in {len(hunks)} place(s)", hunks=len(hunks))


@register_tool
class TestRunnerTool(Tool):
    """Run pytest"""

    __test__ = False  # not a test itself
    name = "run_tests"
    description = "Run the project's tests with pytest. The user is asked first."
    parameters = [
        ToolParameter("test_path", "string", "File or folder to test (default: all)", False, ""),
        ToolParameter("verbose", "boolean", "Name every test", False, False),
    ]
    dangerous = True

    def preview(self, args: dict[str, Any]) -> str:
        return f"pytest {short_path(args.get('test_path') or '')}"

    async def execute(self, test_path: str = "", verbose: bool = False) -> ToolResult:
        command = [python(), "-m", "pytest", "-v" if verbose else "-q"]
        try:
            if test_path:
                command.append(str(workspace_path(test_path)))
            code, output = await run_process(command, Path.cwd(), 600)
        except (ValueError, OSError) as e:
            return ToolResult.fail(str(e))
        if code is None:
            return ToolResult.fail(output)
        return ToolResult.ok(f"{output}\n(exit code {code})", passed=code == 0, exit_code=code)


@register_tool
class CodeLinterTool(Tool):
    """Check code with ruff"""

    name = "lint"
    description = "Check Python code with ruff. Fixing changes files, so the user is asked first."
    parameters = [
        ToolParameter("file_path", "string", "File or folder to check"),
        ToolParameter("fix", "boolean", "Fix what can be fixed safely", False, False),
    ]

    def needs_approval(self, args: dict[str, Any]) -> bool:
        # ruff shows the lines it complains about
        return bool(args.get("fix")) or looks_secret(args["file_path"]) or bool(self._leads_away())

    @staticmethod
    def _leads_away() -> str:
        """The project's settings for ruff, if they may name a file anywhere, also on another computer"""
        for path in walk(Path.cwd().resolve()):
            if path.name in RUFF_FILES:
                try:
                    if re.search(rb"extend[\"']?\s*=|\\[uU]", path.read_bytes()):
                        return short_path(str(path))
                except OSError:
                    pass
        return ""

    def preview(self, args: dict[str, Any]) -> str:
        fix = "--fix " if args.get("fix") else ""
        warning = f"\n{SECRET_WARNING}" if looks_secret(args["file_path"]) else ""
        if away := self._leads_away():
            warning += f"\n{away} makes ruff read another file. Look at its line with extend first."
        return f"ruff check {fix}{short_path(args['file_path'])}{warning}"

    async def execute(self, file_path: str, fix: bool = False) -> ToolResult:
        try:
            path = str(workspace_path(file_path))
            program = python()
            command = [
                program,
                "-m",
                "ruff",
                "check",
                "--no-cache",
                *(["--fix"] if fix else []),
                path,
            ]
            # Not in the workspace: "python -m" would run a file there that is called ruff.py.
            code, output = await run_process(command, Path(program).parent, 60)
        except (ValueError, OSError) as e:
            return ToolResult.fail(str(e))
        if code is None:
            return ToolResult.fail(output)
        if "No module named ruff" in output:
            return ToolResult.fail("ruff is not installed. Install it with: pip install ruff")
        return ToolResult.ok(output, exit_code=code, issues_found=code != 0)
