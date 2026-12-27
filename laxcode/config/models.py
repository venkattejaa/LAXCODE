"""Keys, models and backups: the same commands in the terminal and in the chat"""

from __future__ import annotations

import getpass
from collections.abc import Callable

from rich.console import Console
from rich.text import Text

from ..providers import PROVIDERS, ProviderConfig, ProviderError
from .manager import KEY_VARIABLES, ConfigManager

HELP = {
    "keys": "keys, keys add SERVICE, or keys remove SERVICE LAST-LETTERS",
    "backups": "backups, backups add SERVICE MODEL, or backups remove NUMBER",
    "model": "model, model MODEL, or model SERVICE MODEL",
}


def is_command(words: list[str]) -> bool:
    """Whether these words are one of the commands here, and not something to do for the model"""
    if len(words) == 1:
        return words[0] in ("keys", "backups")
    return words[0] in ("keys", "backups") and words[1] in ("add", "remove") and len(words) <= 4


def _service(name: str, choices=KEY_VARIABLES) -> str:
    if name not in choices:
        raise ProviderError(f"Unknown service: {name}. Choose {', '.join(choices)}.")
    return name


def _wrong(name: str) -> ProviderError:
    return ProviderError(f"Use it like this: {HELP[name]}")


async def list_models(manager: ConfigManager, provider: str, key: str, url: str = "") -> list[str]:
    client = PROVIDERS[provider](ProviderConfig("", api_key=key, base_url=url))
    try:
        return await client.list_models()
    finally:
        await client.close()


def _keys(console: Console, manager: ConfigManager, words: list[str], run: Callable) -> bool:
    if not words:
        for name in KEY_VARIABLES:
            for key in manager.get_api_keys(name):
                line = Text(f"{name:<11}key ending in {key[-4:]}")
                if key not in manager.saved_keys(name):
                    line.append("  (from the environment)", style="dim")
                console.print(line)
        console.print(Text(f"Change them with: {HELP['keys']}", style="dim"))
        return False
    if words[0] == "add" and len(words) == 2:
        name = _service(words[1])
        key = getpass.getpass(f"Your {name} key (it stays hidden): ").strip()
        if not key:
            raise ProviderError("No key given, so nothing was saved.")
        try:
            run(list_models(manager, name, key))
        except ProviderError as e:
            if e.kind == "key":
                raise ProviderError(f"{PROVIDERS[name].label} did not accept this key.") from None
        if not manager.add_api_key(name, key):
            raise ProviderError("You have this key already.")
        count = len(manager.get_api_keys(name))
        console.print(f"Saved. You have {count} {'key' if count == 1 else 'keys'} for {name}.")
        if name != manager.config.provider and all(
            b.get("provider") != name for b in manager.config.backups
        ):
            tip = f"Use it with: backups add {name} MODEL"
            console.print(Text(tip, style="dim"))
        return True
    if words[0] == "remove" and len(words) == 3:
        manager.remove_api_key(_service(words[1]), words[2])
        console.print("Removed.")
        return True
    raise _wrong("keys")


def _backups(console: Console, manager: ConfigManager, words: list[str], run: Callable) -> bool:
    c = manager.config
    if words[:1] == ["add"] and len(words) in (3, 4):
        name = _service(words[1], PROVIDERS)
        if name in KEY_VARIABLES and not manager.get_api_keys(name):
            raise ProviderError(f"There is no key for {name} yet. Add one with: keys add {name}")
        backup = {"provider": name, "model": words[2]}
        if words[3:]:
            backup["base_url"] = words[3]
        if backup not in c.backups:
            c.backups.append(backup)
    elif words[:1] == ["remove"] and len(words) == 2:
        if not words[1].isdigit() or not 2 <= int(words[1]) <= len(c.backups) + 1:
            raise ProviderError("There is no backup with this number.")
        del c.backups[int(words[1]) - 2]
    elif words:
        raise _wrong("backups")
    if words:
        manager.save()
    for i, b in enumerate([{"provider": c.provider, "model": c.model}, *c.backups], 1):
        keys = len(manager.get_api_keys(b["provider"]))
        line = Text(f"{i}. {b['provider']}, {b['model'] or 'no model yet'}")
        if keys > 1:
            line.append(f"  ({keys} keys)", style="dim")
        console.print(line)
    text = "When one reaches its limit or is down, the next one answers."
    if not c.backups:
        text = "Add a backup, and it answers when this one reaches its limit or is down."
    console.print(Text(f"{text} Change them with: {HELP['backups']}", style="dim"))
    return bool(words)


def _model(console: Console, manager: ConfigManager, words: list[str], run: Callable) -> bool:
    c = manager.config
    if not words:
        console.print(Text(f"{c.provider}, {c.model}"))
        key = manager.get_api_key(c.provider)
        for name in run(list_models(manager, c.provider, key, c.base_url)):
            console.print(Text(f"  {name}" + ("  (in use)" if name == c.model else ""), "dim"))
        console.print(Text(f"Change it with: {HELP['model']}", style="dim"))
        return False
    if len(words) > 2:
        raise _wrong("model")
    provider = _service(words[0], PROVIDERS) if len(words) == 2 else c.provider
    if words[-1] in PROVIDERS:
        raise ProviderError(f"Which model? Use: model {words[-1]} MODEL")
    if provider in KEY_VARIABLES and not manager.get_api_keys(provider):
        raise ProviderError(
            f"There is no key for {provider} yet. Add one with: keys add {provider}"
        )
    manager.use(provider, words[-1])
    manager.save()
    console.print(Text(f"Now using {c.provider}, {c.model}."))
    return True


def change(
    console: Console, manager: ConfigManager, name: str, words: list[str], run: Callable
) -> bool:
    """Run one of the commands. Returns True if the provider has to be made again."""
    changed = {"keys": _keys, "backups": _backups, "model": _model}[name](
        console, manager, words, run
    )
    while manager.notices:
        console.print(Text(manager.notices.pop(0), style="yellow"))
    return changed
