"""The commands for MCP servers and plugins, in the terminal and in the chat"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from rich.console import Console
from rich.text import Text

from ..config.manager import ConfigManager
from ..providers import ProviderError
from ..tools.base import visible
from . import plugins
from .servers import Server, ServerError, Servers

HELP = {
    "mcp": "mcp add NAME COMMAND... or mcp add NAME https://..., and mcp remove NAME. "
    "In a chat also /mcp login, /mcp restart and /mcp allow, each with a NAME",
    "plugins": "plugins add OWNER/REPO [NAME], plugins add FOLDER, or plugins remove NAME",
}
Confirm = Callable[[str, str, str], bool]  # a title, a text and a question


def is_command(words: list[str]) -> bool:
    """Whether these words are one of the commands here, and not something to do for the model"""
    if words[:1] == ["mcp"]:
        return len(words) == 1 or (words[1] in ("add", "remove") and len(words) > 2)
    if words[:1] != ["plugins"]:
        return False
    return len(words) == 1 or (words[1] in ("add", "remove") and len(words) in (3, 4))


def server_from(words: list[str]) -> dict:
    """What the user typed after the name: options, then a program or an address"""
    raw, words = {}, list(words)
    while words and words[0].startswith("--"):
        option = words.pop(0)
        if option == "--":
            break
        if option == "--env" and words and "=" in words[0]:
            name, _, value = words.pop(0).partition("=")
            raw.setdefault("env", {})[name] = value
        elif option == "--header" and words and ":" in words[0]:
            name, _, value = words.pop(0).partition(":")
            raw.setdefault("headers", {})[name.strip()] = value.strip()
        else:
            raise ProviderError(
                "Before the program, only --env NAME=VALUE and --header NAME:VALUE."
            )
    if not words:
        raise ProviderError(f"Use it like this: {HELP['mcp']}")
    if words[0].startswith(("http://", "https://")):
        return {"type": "http", "url": words[0], **raw}
    return {"command": words[0], "args": words[1:], **raw}


def show_servers(console: Console, servers: Servers) -> None:
    colors = {"ready": "green", "failed": "red", "sign in": "yellow", "not allowed": "yellow"}
    for s in servers.all.values():
        line = Text(f"{s.name:<14}")
        line.append(s.state, style=colors.get(s.state, "dim"))
        if s.state == "ready":
            line.append(f", {len(s.specs)} tools")
        line.append(f"  ({s.source})", style="dim")
        if s.error:
            line.append(f"  {visible(s.error)}")
        console.print(line)
    if not servers.all:
        console.print("There are no MCP servers yet. They give LAXCODE more tools.")
    console.print(Text(f"Change them with: {HELP['mcp']}", style="dim"))


def _change_servers(console: Console, manager: ConfigManager, words: list[str]) -> None:
    servers = Servers(manager.config_dir)
    try:
        if words[0] == "add" and len(words) > 2:
            servers.save(words[1], server_from(words[2:]))
            console.print(f"Added {words[1]}. It starts together with LAXCODE.")
        elif words[0] == "remove" and len(words) == 2:
            servers.save(words[1], None)
            console.print(f"Removed {words[1]}.")
        else:
            raise ProviderError(f"Use it like this: {HELP['mcp']}")
    except ServerError as e:
        raise ProviderError(str(e)) from None


def _show_plugins(console: Console, manager: ConfigManager) -> None:
    found, problems = plugins.load(manager.config_dir, Path.cwd())
    for p in found:
        line = Text(visible(f"{p.name or '(yours)'} {p.version}".strip()), style="bold")
        line.append(f"  {visible(p.description)}" if p.description else "", style="not bold")
        console.print(line)
        parts = [("commands", [f"/{c}" for c in p.commands]), ("skills", p.skills)]
        for kind, names in [*parts, ("MCP servers", p.servers)]:
            if names:
                console.print(Text(f"  {kind}: {', '.join(names)}", style="dim"))
    for problem in problems:
        console.print(Text(visible(problem), style="yellow"))
    if not found:
        console.print("There are no plugins yet. They bring commands, skills and MCP servers.")
    console.print(Text(f"Change them with: {HELP['plugins']}", style="dim"))


def _change_plugins(
    console: Console, manager: ConfigManager, words: list[str], confirm: Confirm
) -> None:
    home = manager.config_dir
    if words[0] == "remove" and len(words) == 2:
        plugins.remove(words[1], home)
        console.print(f"Removed {words[1]}.")
        return
    if words[0] != "add" or len(words) not in (2, 3):
        raise ProviderError(f"Use it like this: {HELP['plugins']}")
    with plugins.fetched(words[1], home) as folder:
        p = plugins.choose(folder, words[2] if words[2:] else "")
        lines = [p.description] if p.description else []
        lines += [f"Command /{c.name}: {c.description}" for c in p.commands.values()]
        lines += [f"Skill {s.name}: {s.description}" for s in p.skills.values()]
        for name, raw in p.servers.items():
            lines.append(f"MCP server {name}. {Server(name, raw, p.name, p.folder).describe()}")
        lines.append(
            "\nIts texts tell the model what to do. Only add plugins from people you trust."
        )
        if not confirm(f"Add the plugin {p.name}?", "\n".join(lines), "Add it? (y/N) "):
            console.print("Nothing was added.")
            return
        target = plugins.install(p, home)
    servers = Servers(home)
    for name, raw in p.servers.items():  # the user has just seen them
        servers.remember(Server(name, raw, p.name, target), True)
    console.print(f"Added {p.name}.")
    for problem in p.problems:
        console.print(Text(visible(problem), style="yellow"))


def change(
    console: Console, manager: ConfigManager, name: str, words: list[str], confirm: Confirm
) -> None:
    if name == "mcp":
        _change_servers(console, manager, words)
    elif words:
        _change_plugins(console, manager, words, confirm)
    else:
        _show_plugins(console, manager)
