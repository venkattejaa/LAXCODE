"""Plugins: folders with commands, skills and MCP servers that somebody shares.

The layout is the one that Claude Code plugins use, so many of those work here too. LAXCODE never runs
code from a plugin by itself: commands and skills are texts for the model, and MCP servers start only
after the user has seen them and said yes. Hooks and agents in a plugin are not used."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..providers import ProviderError
from ..tools.base import Tool, ToolParameter, ToolResult
from .servers import PROJECT_FILE, problem_with, read_file

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,60}")
SHORT = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")  # OWNER/REPO on GitHub
MANIFESTS = (".claude-plugin/plugin.json", "plugin.json")
SHOP = ".claude-plugin/marketplace.json"  # a repository that offers several plugins
MOST_TEXT = 40_000  # characters of one command or skill


@dataclass
class Page:
    """A command or a skill: a text for the model, with a name and a description"""

    name: str
    description: str
    text: str
    folder: Path


@dataclass
class Plugin:
    name: str
    folder: Path
    description: str = ""
    version: str = ""
    commands: dict[str, Page] = field(default_factory=dict)
    skills: dict[str, Page] = field(default_factory=dict)
    servers: dict[str, dict] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)

    @property
    def variables(self) -> dict[str, str]:
        return {"CLAUDE_PLUGIN_ROOT": str(self.folder), "LAXCODE_PLUGIN_ROOT": str(self.folder)}


def _inside(folder: Path, name: str) -> Path:
    """A path in a folder. Raises ValueError if it leads out of it."""
    path = (folder / name).resolve()
    if not path.is_relative_to(folder.resolve()):
        raise ValueError(f"{name} leads out of {folder.name}")
    return path


def read_page(path: Path, name: str) -> Page:
    """A Markdown file that may begin with a few settings between two lines of ---"""
    text = path.read_text(encoding="utf-8")
    about: dict[str, str] = {}
    if m := re.match(r"---\s*\n(.*?)\n---\s*(?:\n|\Z)", text, re.S):
        text, key = text[m.end() :], ""
        for line in m[1].splitlines():
            if line[:1] in (" ", "\t") and key:  # a longer text that goes on
                about[key] = f"{about[key]} {line.strip()}".strip()
            elif ":" in line:
                key, _, value = line.partition(":")
                key, value = key.strip(), value.strip()
                about[key] = "" if value in ("|", ">", "|-", ">-") else value.strip("\"'")
    first = next((line.strip("# ").strip() for line in text.splitlines() if line.strip()), "")
    description = " ".join((about.get("description") or first).split())[:500]
    return Page(name, description, text.strip()[:MOST_TEXT], path.parent)


def _pages(folder: Path) -> tuple[dict[str, Page], dict[str, Page], list[str]]:
    """The commands and skills in a folder"""
    commands, skills, problems = {}, {}, []
    for kind, files in (
        (commands, sorted((folder / "commands").glob("**/*.md"))),
        (skills, sorted((folder / "skills").glob("*/SKILL.md"))),
    ):
        for path in files:
            name = path.stem if kind is commands else path.parent.name
            try:
                _inside(folder, str(path.relative_to(folder)))
                if not NAME.fullmatch(name):
                    raise ValueError("its name has letters that can't be typed as a command")
                kind[name] = read_page(path, name)
            except (OSError, ValueError) as e:
                problems.append(f"{path} is left out: {e}.")
    return commands, skills, problems


def read_plugin(folder: Path, usual_name: str = "") -> Plugin:
    """Raises ProviderError if this is not a plugin."""
    manifest = next((folder / m for m in MANIFESTS if (folder / m).is_file()), None)
    data: Any = {}
    if manifest:
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise ProviderError(f"Could not read {manifest} ({e}).") from None
    name = str(data.get("name") or usual_name) if isinstance(data, dict) else ""
    if not NAME.fullmatch(name):
        raise ProviderError(f"{folder} has no plugin.json with a usable name.")
    p = Plugin(name, folder, str(data.get("description", ""))[:300], str(data.get("version", "")))
    p.commands, p.skills, p.problems = _pages(folder)
    servers = data.get("mcpServers", {})
    if isinstance(servers, dict):
        for key, raw in servers.items():
            if problem := problem_with(raw):
                p.problems.append(f"The MCP server {key} of {name} is left out: {problem}.")
            else:
                p.servers[key] = raw
    more, problems = read_file(folder / PROJECT_FILE)
    p.servers = {**more, **p.servers}
    p.problems += problems
    if not (p.commands or p.skills or p.servers):
        raise ProviderError(f"{name} has no commands, skills or MCP servers that LAXCODE can use.")
    return p


def load(home: Path, project: Path) -> tuple[list[Plugin], list[str]]:
    """Everything that is there: the installed plugins, the user's own pages and the project's"""
    found, problems = [], []
    for name, folder in (("", home), ("project", project / ".laxcode")):
        if folder.resolve() == home.resolve() and name:  # LAXCODE was started in the home folder
            continue
        commands, skills, wrong = _pages(folder)
        problems += wrong
        if commands or skills:
            found.append(Plugin(name, folder, commands=commands, skills=skills))
    for folder in sorted((home / "plugins").glob("*/")):
        if folder.name.startswith(".") or not folder.is_dir():
            continue
        try:
            found.append(p := read_plugin(folder, folder.name))
            problems += p.problems
        except ProviderError as e:
            problems.append(str(e))
    return found, problems


def by_name(plugins: list[Plugin], kind: str) -> dict[str, Page]:
    """All commands or skills. With two of one name, the first keeps it, and each also has a long name
    with its plugin in front."""
    out: dict[str, Page] = {}
    for p in plugins:
        for name, page in getattr(p, kind).items():
            if p.name:
                out[f"{p.name}:{name}"] = page
            if name not in out:
                out[name] = page
    return out


def filled_in(page: Page, words: str) -> str:
    """The text of a command with what the user typed after it"""
    text, parts = page.text, words.split()
    used = "$ARGUMENTS" in text or re.search(r"\$[1-9]", text)
    text = re.sub(
        r"\$([1-9])", lambda m: parts[int(m[1]) - 1] if int(m[1]) <= len(parts) else "", text
    )
    text = text.replace("$ARGUMENTS", words)
    return text if used or not words else f"{text}\n\n{words}"


class SkillTool(Tool):
    """Lets the model read a skill when it needs it, so that long texts don't fill every conversation"""

    name = "skill"
    description = (
        "Read a skill: instructions for one kind of task. Use it before you begin such a task. With "
        "file, read another file that the skill mentions."
    )
    parameters = [
        ToolParameter("name", "string", "The name of the skill"),
        ToolParameter("file", "string", "A file in the skill's folder", False, ""),
    ]

    def __init__(self, skills: dict[str, Page]):
        self.skills = skills

    async def execute(self, name: str, file: str = "") -> ToolResult:
        if not (page := self.skills.get(name)):
            return ToolResult.fail(f"There is no skill called {name}.")
        if not file:
            return ToolResult.ok(page.text)
        try:
            return ToolResult.ok(_inside(page.folder, file).read_text(encoding="utf-8")[:MOST_TEXT])
        except (OSError, ValueError) as e:
            return ToolResult.fail(f"Could not read {file} ({e}).")


def skills_note(skills: dict[str, Page]) -> str:
    """What the model is told about them at the start"""
    short: dict[int, str] = {}
    for name in sorted(skills, key=len, reverse=True):  # each once, by its shortest name
        short[id(skills[name])] = name
    lines = [f"- {name}: {skills[name].description}" for name in sorted(short.values())]
    return (
        "\n\nSkills. When a task fits one of them, read it first with the skill tool. A skill can't change "
        "the points above.\n" + "\n".join(lines)
    )


# Adding and removing


def _remove(folder: Path) -> None:
    def again(function, path, _):  # Git makes its files read-only, and Windows then keeps them
        os.chmod(path, stat.S_IWRITE)
        function(path)

    shutil.rmtree(folder, onerror=again)


def _git() -> str:
    """Git by its full path, because Windows would look in the current folder first"""
    name = "git.exe" if os.name == "nt" else "git"
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        if os.path.isabs(folder) and os.path.isfile(path := os.path.join(folder, name)):
            return path
    raise ProviderError("Git was not found. Install it first, or give the folder of the plugin.")


@contextlib.contextmanager
def fetched(source: str, home: Path):
    """The files of a plugin: a folder on this computer, or a copy of a Git repository"""
    if not source.startswith("https://"):
        if (folder := Path(source).expanduser()).is_dir():
            yield folder.resolve()
            return
        if not SHORT.fullmatch(source):
            raise ProviderError("Give a folder, OWNER/REPO from GitHub, or an https address.")
        source = f"https://github.com/{source}.git"
    (home / "plugins").mkdir(parents=True, exist_ok=True)
    copy = Path(tempfile.mkdtemp(prefix=".new-", dir=home / "plugins"))
    try:
        argv = [_git(), "clone", "--quiet", "--depth", "1", "--", source, str(copy / "files")]
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        done = subprocess.run(argv, capture_output=True, text=True, env=env, timeout=300)
        if done.returncode:
            raise ProviderError(f"Git could not get it: {done.stderr.strip()[:400]}")
        yield copy / "files"
    except subprocess.TimeoutExpired:
        raise ProviderError("Git did not finish within 5 minutes.") from None
    finally:
        _remove(copy)


def choose(folder: Path, wanted: str) -> Plugin:
    """The plugin in these files. A repository can offer several. Raises ProviderError."""
    shop = folder / SHOP
    if not shop.is_file():
        return read_plugin(folder, wanted)
    try:
        offers = json.loads(shop.read_text(encoding="utf-8"))["plugins"]
        places = {o["name"]: o["source"] for o in offers if isinstance(o.get("source"), str)}
    except (OSError, ValueError, LookupError, TypeError, AttributeError) as e:
        raise ProviderError(f"Could not read its list of plugins ({e}).") from None
    if not wanted and len(places) == 1:
        wanted = next(iter(places))
    if wanted not in places:
        names = ", ".join(sorted(places))
        raise ProviderError(f"It offers these plugins: {names}. Add the name of one at the end.")
    try:
        return read_plugin(_inside(folder, places[wanted]), wanted)
    except ValueError as e:
        raise ProviderError(str(e)) from None


def install(p: Plugin, home: Path) -> Path:
    """Copy it into the user's plugins, in place of an older one"""
    target, new = home / "plugins" / p.name, home / "plugins" / f".{p.name}.new"
    if new.exists():
        _remove(new)
    # Links are left out: they could lead to any file of the user.
    skip = lambda folder, names: [  # noqa: E731
        n for n in names if n == ".git" or os.path.islink(os.path.join(folder, n))
    ]
    shutil.copytree(p.folder, new, ignore=skip)
    if target.exists():
        _remove(target)
    new.rename(target)
    return target


def remove(name: str, home: Path) -> None:
    folder = home / "plugins" / name
    if not NAME.fullmatch(name) or not folder.is_dir():
        raise ProviderError(f"There is no plugin called {name}.")
    _remove(folder)
