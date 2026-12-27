"""Shell commands and folder listings"""

from __future__ import annotations

import asyncio
import os
import re
import signal
import sys
from pathlib import Path

from .base import Tool, ToolParameter, ToolResult, register_tool, short_path, workspace_path
from .file_tools import SKIP

WINDOWS = sys.platform == "win32"
_START = r"(?:^|[;&|(\n]\s*|\bsudo\s+)"  # where a new command begins
_END = r"\s*(?:$|[;&|)\n])"
_ROOTS = r"[\"']?(?:/|~|\.|\.\.|\*|\$HOME|[a-z]:[\\/]?|\\|%userprofile%)[\"']?(?:[\\/]?\*)?/?"
# A second line of defence: these are refused even if the user says yes by mistake.
BLOCKED = {
    "deletes a whole disk, home or project folder": (
        rf"{_START}rm[ \t]+(?=[^;&|\n]*-\w*r)(?:-\S+[ \t]+)+(?:[^\s;&|]+[ \t]+)*{_ROOTS}{_END}"
        rf"|{_START}(?:rd|rmdir|del|erase)\s+(?=[^;&|\n]*/s\b)(?:/\w\s+)+{_ROOTS}{_END}"
    ),
    "formats a disk": rf"{_START}(?:mkfs\b|format(?:\.com)?\s+[a-z]:)",
    "writes straight to a disk": r"\bof=/dev/(?!null)|>\s*/dev/(?:sd|hd|nvme|disk|mmcblk)",
    "shuts the computer down": rf"{_START}(?:shutdown|reboot|poweroff|halt|init\s+[06])\b",
    "changes the Windows registry": rf"{_START}reg(?:\.exe)?\s+delete\b",
    "is a fork bomb": r":\(\)\s*\{",
}


def blocked(command: str) -> str | None:
    """Why this command is never run, or None"""
    for reason, pattern in BLOCKED.items():
        if re.search(pattern, command, re.IGNORECASE):
            return reason
    return None


def python() -> str:
    """The Python of the user's project: the one on the path, or else LAXCODE's own.

    shutil.which would also look in the current folder on Windows, so a project could bring its own.
    """
    names = ["python.exe"] if WINDOWS else ["python3", "python"]
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        # In WindowsApps, python.exe is usually a placeholder that only opens the Microsoft Store.
        if os.path.isabs(folder) and Path(folder).name != "WindowsApps":
            for name in names:
                if os.path.isfile(program := os.path.join(folder, name)):
                    return program
    return sys.executable


def _environment() -> dict[str, str]:
    """For shell commands. Makes sure that "python" is a real one, not the Microsoft Store's."""
    env = dict(os.environ)
    if WINDOWS:
        folders, real = env.get("PATH", "").split(os.pathsep), os.path.dirname(python())
        first = next((f for f in folders if os.path.lexists(os.path.join(f, "python.exe"))), None)
        if first != real:
            env["PATH"] = os.pathsep.join([real, *folders])
    return env


async def run_process(argv: list[str] | str, cwd: Path, seconds: float) -> tuple[int | None, str]:
    """Run a program, or a shell command if given a string. Returns its exit code and output, or
    None and what happened if it took too long.

    It gets no keyboard, so it can't wait for an answer.
    """
    options = {
        "stdin": asyncio.subprocess.DEVNULL,
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.STDOUT,
        "cwd": str(cwd),
        "start_new_session": not WINDOWS,
    }
    if isinstance(argv, str):
        process = await asyncio.create_subprocess_shell(argv, env=_environment(), **options)
    else:
        process = await asyncio.create_subprocess_exec(*argv, **options)
    output = None
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout=seconds)
    except asyncio.TimeoutError:
        if WINDOWS and process.returncode is not None:
            return None, (
                f"The command ended, but a program it started was still running after {seconds} "
                "seconds and may still be."
            )
        return None, f"Stopped after {seconds} seconds."
    finally:
        if output is None:
            await _stop(process)
            process._transport.close()  # asyncio has no public way to let go of the output
    return process.returncode, output.decode("utf-8", errors="replace").replace("\r\n", "\n")


async def _stop(process: asyncio.subprocess.Process) -> None:
    """End a program and everything it started. On Windows, what it started can only be found
    while the program itself is running."""
    if WINDOWS and process.returncode is not None:
        return
    if WINDOWS:
        # The full path, because Windows looks for programs in the current folder first.
        taskkill = os.path.join(os.environ["SYSTEMROOT"], "System32", "taskkill.exe")
        killer = await asyncio.create_subprocess_exec(
            taskkill, "/T", "/F", "/PID", str(process.pid),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )  # fmt: skip
        await killer.wait()
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    await process.wait()


@register_tool
class BashTool(Tool):
    """Run a shell command"""

    name = "bash"
    description = (
        f"Run a shell command with {'cmd.exe on Windows' if WINDOWS else '/bin/sh'}. The user is "
        "asked first. It gets no keyboard input. For Python tests, use run_tests instead."
    )
    parameters = [
        ToolParameter("command", "string", "The command"),
        ToolParameter("timeout", "integer", "Seconds before it is stopped", False, 120),
        ToolParameter("workdir", "string", "Folder to run it in (default: the workspace)", False),
    ]
    dangerous = True

    def preview(self, args) -> str:
        folder = short_path(args.get("workdir") or "")
        return args["command"] + (f"\nin the folder {folder}" if folder != "." else "")

    async def execute(self, command: str, timeout: int = 120, workdir: str = "") -> ToolResult:
        if reason := blocked(command):
            return ToolResult.fail(f"Security error: refused, because this command {reason}.")
        try:
            cwd = workspace_path(workdir)
            code, output = await run_process(command, cwd, max(1, min(timeout, 1800)))
        except (ValueError, OSError) as e:
            return ToolResult.fail(str(e))
        if code is None:
            return ToolResult.fail(output)
        if code != 0:
            return ToolResult.fail(f"Exit code {code}\n{output}", return_code=code)
        return ToolResult.ok(output or "(no output)", return_code=0)


@register_tool
class ViewTool(Tool):
    """Show what is in a folder"""

    name = "view"
    description = "List a folder in the workspace, with file sizes."
    parameters = [
        ToolParameter("path", "string", "The folder (default: the workspace)", False, ""),
        ToolParameter("depth", "integer", "How many levels of folders to open", False, 1),
    ]
    LIMIT = 300

    async def execute(self, path: str = "", depth: int = 1) -> ToolResult:
        try:
            root = workspace_path(path)
            if not root.is_dir():
                return ToolResult.fail(f"Not a folder: {path}")
            lines = self._tree(root, max(0, min(depth, 10)))
        except (ValueError, OSError) as e:
            return ToolResult.fail(str(e))
        shown = lines[: self.LIMIT]
        if len(lines) > self.LIMIT:
            shown.append(f"... and {len(lines) - self.LIMIT} more")
        return ToolResult.ok("\n".join([f"{root}", *shown]), entries_found=len(lines))

    def _tree(self, folder: Path, depth: int, indent: str = "  ") -> list[str]:
        try:
            entries = sorted(folder.iterdir(), key=lambda e: (e.is_file(), e.name.lower()))
        except PermissionError:
            return [f"{indent}(no permission)"]
        lines = []
        for entry in entries:
            if entry.is_dir():
                lines.append(f"{indent}{entry.name}/")
                if depth > 0 and entry.name not in SKIP and not entry.is_symlink():
                    lines += self._tree(entry, depth - 1, indent + "  ")
            else:
                try:
                    lines.append(f"{indent}{entry.name}  {entry.stat().st_size:,} bytes")
                except OSError:  # a link to nothing
                    lines.append(f"{indent}{entry.name}")
        return lines
