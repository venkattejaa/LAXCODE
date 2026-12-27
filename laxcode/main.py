"""The laxcode command"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import getpass
import sys

from rich.console import Console
from rich.prompt import Prompt
from rich.text import Text

from . import __version__
from .config import models
from .config.manager import KEY_VARIABLES, ConfigManager
from .core import extras
from .core.agent import LaxcodeAgent, show_config, show_tools
from .providers import PROVIDERS, Message, ProviderConfig, ProviderError, Router
from .tools.base import visible

COMMANDS = ("setup", "models", "tools", "config", "help", "version")
KEY_PAGES = {
    "nvidia": "https://build.nvidia.com (free)",
    "groq": "https://console.groq.com/keys",
    "google": "https://aistudio.google.com/apikey",
    "openrouter": "https://openrouter.ai/keys",
    "mistral": "https://console.mistral.ai/api-keys",
    "cerebras": "https://cloud.cerebras.ai",
    "sarvam": "https://dashboard.sarvam.ai",
    "deepseek": "https://platform.deepseek.com/api_keys",
    "openai": "https://platform.openai.com (paid)",
    "anthropic": "https://platform.claude.com (paid)",
}


class Runner:
    """Runs async work so that Ctrl+C stops it cleanly and the program goes on"""

    def __init__(self):
        self.loop = asyncio.new_event_loop()

    def __call__(self, work):
        task = self.loop.create_task(work)
        try:
            return self.loop.run_until_complete(task)
        except KeyboardInterrupt:
            # If Ctrl+C came while a question was on screen, the task has already ended. Waiting for
            # it again would never return.
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, KeyboardInterrupt):
                    self.loop.run_until_complete(task)
            raise

    def close(self) -> None:
        self.loop.run_until_complete(self.loop.shutdown_asyncgens())
        self.loop.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="laxcode",
        description="An AI coding assistant for your terminal. It asks before it changes anything.",
        epilog="commands: laxcode setup | models | keys | backups | mcp | plugins | tools | config",
    )
    parser.add_argument("message", nargs="*", help="what to do; leave it out to chat")
    parser.add_argument("--provider", choices=PROVIDERS, help="use this provider for this run")
    parser.add_argument("--model", default="", help="use this model for this run")
    parser.add_argument("--base-url", default="", help="address of an OpenAI-compatible server")
    parser.add_argument(
        "--yes",
        action="store_true",
        help="allow every command and file change without asking (only where nothing can break)",
    )
    for name in KEY_VARIABLES:
        parser.add_argument(
            f"--set-{name}-key",
            nargs="?",
            const="",
            metavar="KEY",
            help=f"save your {name} key and use it; leave out KEY to type it hidden",
        )
    parser.add_argument("-v", "--version", action="version", version=f"laxcode {__version__}")
    return parser


def setup(console: Console, manager: ConfigManager, run: Runner) -> int:
    """Ask for a provider, a key and a model, and check that they work"""
    c = manager.config
    console.print("Where should the AI model run?")
    for name, page in {
        **KEY_PAGES,
        "local": "Ollama, LM Studio or similar on this computer",
    }.items():
        console.print(Text(f"  {name:<10} {page}"))
    provider = Prompt.ask("Provider", choices=list(PROVIDERS), default=c.provider, console=console)
    manager.use(provider)
    if provider == "local":
        address = PROVIDERS["local"].default_base_url
        c.base_url = Prompt.ask("Address", default=c.base_url or address, console=console)
    else:
        count = len(manager.get_api_keys(provider))
        answer = count and Prompt.ask(
            f"You have {count} {'key' if count == 1 else 'keys'}. Keep, add another, or replace?",
            choices=["keep", "add", "replace"],
            default="keep",
            console=console,
        )
        if answer != "keep":
            key = getpass.getpass("Key (it stays hidden while you type or paste): ").strip()
            if key and answer == "add":
                manager.add_api_key(provider, key)
            elif key:
                manager.save_api_key(provider, key)
    names = run(list_models(manager))
    if names:
        console.print(Text(visible("Models: " + ", ".join(names))))
    default = c.model or (names[0] if names else None)
    c.model = Prompt.ask("Model", default=default, console=console) or ""
    manager.save()

    async def check():
        client = manager.make_provider()
        first = client.routes[0] if isinstance(client, Router) else client
        try:
            await first.chat([Message("user", "Reply with the word ok.")])
        finally:
            await client.close()

    with console.status("Checking that it works..."):
        run(check())
    while manager.notices:
        console.print(Text(manager.notices.pop(0), style="yellow"))
    console.print("[green]It works.[/green] Start with: laxcode")
    return 0


async def list_models(manager: ConfigManager) -> list[str]:
    c = manager.config
    key = manager.get_api_key(c.provider)
    client = PROVIDERS[c.provider](ProviderConfig(c.model, api_key=key, base_url=c.base_url))
    try:
        return await client.list_models()
    finally:
        await client.close()


def chat(console: Console, agent: LaxcodeAgent, run: Runner) -> None:
    console.print(f"[bold cyan]LAXCODE[/bold cyan] {__version__}")
    line = f"{agent.provider.label}, {agent.provider.config.model}"
    if isinstance(agent.provider, Router):
        line += f"  (+{len(agent.provider.routes) - 1} ready to take over)"
    console.print(Text(line, style="dim"))
    agent.show_rules()
    console.print("Say what you want done, or /help for commands.\n")
    while True:
        try:
            line = console.input("[bold green]>[/bold green] ").strip()
        except (EOFError, KeyboardInterrupt):
            console.print()
            return
        if not line:
            continue
        try:
            if line.startswith("/") and not (text := agent.expand(line)):
                if agent.run_command(line, run):
                    return
                continue
            answer = run(agent.process_message(text if line.startswith("/") else line))
            console.print()
            agent.render_response(answer)
            agent.show_tokens()
        except KeyboardInterrupt:
            console.print("\n[yellow]Stopped.[/yellow]")
        except ProviderError as e:
            console.print(Text(visible(str(e)), style="red"))
        console.print()


def change_extras(console: Console, manager: ConfigManager, words: list[str]) -> int:
    """laxcode mcp and laxcode plugins"""
    agent, run = LaxcodeAgent(None, manager, console=console), Runner()
    try:
        if words == ["mcp"]:
            agent.load_extras()
            agent.run_command("/mcp", run)
        else:
            extras.change(console, manager, words[0], words[1:], agent._confirm)
        return 0
    except ProviderError as e:
        console.print(Text(visible(str(e)), style="red"))
        return 1
    except (KeyboardInterrupt, EOFError):
        console.print("\nStopped.")
        return 130
    finally:
        agent.servers.close()
        run.close()


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # an old Windows console can't show every letter
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    parser = build_parser()
    console = Console(highlight=False)
    manager = ConfigManager()
    manager.load()
    words = sys.argv[1:] if argv is None else argv
    if extras.is_command(words):  # before the options are read, because a server has its own
        return change_extras(console, manager, words)
    args = parser.parse_args(argv)
    for notice in manager.notices:
        console.print(Text(notice, style="yellow"))
    run = Runner()
    agent = None
    try:
        for name in KEY_VARIABLES:
            key = getattr(args, f"set_{name}_key")
            if key is not None:
                key = key.strip() or getpass.getpass(f"Your {name} key: ").strip()
                if not key:
                    raise ProviderError("No key given, so nothing was saved.")
                manager.use(name, args.model)
                manager.save_api_key(name, key)
                manager.save()
                console.print(
                    Text(f"Saved. Using {name}, {manager.config.model or 'no model yet'}.")
                )
                return 0
        if args.provider or args.model or args.base_url:
            manager.use(args.provider or manager.config.provider, args.model, args.base_url)
        command = args.message[0] if len(args.message) == 1 else ""
        if args.message and models.is_command(args.message):
            models.change(console, manager, args.message[0], args.message[1:], run)
            return 0
        if (args.provider or args.model or args.base_url) and command not in COMMANDS:
            manager.config.backups = []  # exactly this one, for this run
        if command in COMMANDS:
            if command == "setup":
                return setup(console, manager, run)
            if command == "models":
                for name in run(list_models(manager)):
                    mark = "  (in use)" if name == manager.config.model else ""
                    console.print(Text(visible(name + mark)))
            elif command == "tools":
                show_tools(console)
            elif command == "config":
                show_config(console, manager)
            elif command == "version":
                console.print(f"laxcode {__version__}")
            else:
                parser.print_help()
            return 0
        agent = LaxcodeAgent(manager.make_provider(), manager, always_yes=args.yes)
        agent.load_extras()
        if args.message:
            agent.show_rules()
            text = " ".join(args.message)
            text = (text.startswith("/") and agent.expand(text)) or text
            agent.render_response(run(agent.process_message(text)))
        else:
            chat(console, agent, run)
        return 0
    except ProviderError as e:
        console.print(Text(visible(str(e)), style="red"))
        return 1
    except (KeyboardInterrupt, EOFError):
        console.print("\nStopped.")
        return 130
    finally:
        if agent:
            run(agent.provider.close())
            agent.servers.close()
        run.close()


if __name__ == "__main__":
    sys.exit(main())
