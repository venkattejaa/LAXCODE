"""Settings and API keys, kept in ~/.laxcode"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from ..providers import (
    PROVIDERS,
    NvidiaNIMProvider,
    Provider,
    ProviderConfig,
    ProviderError,
    Rests,
    Router,
)

KEY_VARIABLES = {
    "nvidia": "NVIDIA_API_KEY",
    "groq": "GROQ_API_KEY",
    "google": "GEMINI_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "mistral": "MISTRAL_API_KEY",
    "cerebras": "CEREBRAS_API_KEY",
    "sarvam": "SARVAM_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
}
MOST_KEYS = 50


@dataclass
class LaxcodeConfig:
    """LAXCODE settings"""

    provider: str = "nvidia"
    model: str = NvidiaNIMProvider.default_model
    base_url: str = ""  # empty means the provider's usual address
    backups: list[dict[str, str]] = field(default_factory=list)  # provider, model, base_url
    temperature: float = 0.3
    top_p: float = 0.95
    max_tokens: int = 16384
    timeout: float = 300.0
    show_tokens: bool = True
    auto_save: bool = True


class ConfigManager:
    """Loads and saves the settings"""

    def __init__(self, config_dir: Path | None = None):
        self.config_dir = config_dir or Path.home() / ".laxcode"
        self.config_file = self.config_dir / "config.json"
        self.config = LaxcodeConfig()
        self.notices: list[str] = []  # things the user should hear about

    def load(self) -> LaxcodeConfig:
        """Read the saved settings. Settings from older versions that no longer exist are ignored."""
        self.notices.clear()
        try:
            data = json.loads(self.config_file.read_text(encoding="utf-8"))
            known = {f.name for f in fields(LaxcodeConfig)}
            self.config = LaxcodeConfig(**{k: v for k, v in data.items() if k in known})
        except FileNotFoundError:
            self.config = LaxcodeConfig()
        except (OSError, ValueError, AttributeError) as e:
            self.notices.append(f"Could not read {self.config_file} ({e}). Using the defaults.")
            self.config = LaxcodeConfig()
        c = self.config
        good = [b for b in c.backups if self._usable(b)] if isinstance(c.backups, list) else []
        if good != c.backups:
            self.notices.append(
                f"Some backups in {self.config_file} are not used: each needs a known provider and a model."
            )
            c.backups = good
        if c.provider == "nvidia" and (
            c.model in NvidiaNIMProvider.RETIRED or "llama-3.1-" in c.model
        ):
            self.notices.append(
                f"NVIDIA has retired {c.model}. Using {NvidiaNIMProvider.default_model} instead. "
                "Run 'laxcode setup' to choose another."
            )
            c.model = NvidiaNIMProvider.default_model
        return c

    @staticmethod
    def _usable(b) -> bool:
        return (
            isinstance(b, dict)
            and b.get("provider") in PROVIDERS
            and all(isinstance(b.get(k, ""), str) for k in ("model", "base_url"))
            and bool(b.get("model"))
        )

    def save(self) -> None:
        """Save the settings. Keys are never part of this file."""
        self._private_folder()
        self.config_file.write_text(json.dumps(asdict(self.config), indent=2), encoding="utf-8")

    def _private_folder(self) -> None:
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.config_dir.chmod(0o700)  # Windows uses the folder's own permissions instead

    def use(self, provider: str, model: str = "", base_url: str = "") -> None:
        """Switch provider. The model of another provider would not work, so it changes too."""
        if provider not in PROVIDERS:
            raise ProviderError(f"Unknown provider: {provider}. Choose {', '.join(PROVIDERS)}.")
        if provider != self.config.provider:
            cloud = [b for b in self.config.backups if b["provider"] != "local"]
            if provider == "local" and cloud:  # so nothing leaves the computer by surprise
                self.config.backups = [b for b in self.config.backups if b not in cloud]
                self.notices.append(
                    "Your cloud backups are off now, so everything stays on this computer. "
                    "You can add them again with: backups add SERVICE MODEL"
                )
            self.config.provider = provider
            self.config.model = PROVIDERS[provider].default_model
            self.config.base_url = ""
        self.config.model = model or self.config.model
        self.config.base_url = base_url or self.config.base_url

    def saved_keys(self, provider: str) -> list[str]:
        """The keys in this provider's file, one on each line"""
        try:
            text = (self.config_dir / f"{provider}_key.txt").read_text(encoding="utf-8")
        except OSError:
            return []
        return [line.strip() for line in text.splitlines() if line.strip()]

    def get_api_keys(self, provider: str) -> list[str]:
        """Every key: first those from the environment, such as GROQ_API_KEY and GROQ_API_KEY_2"""
        if not (name := KEY_VARIABLES.get(provider)):
            return []
        names = [name, *(f"{name}_{i}" for i in range(2, MOST_KEYS + 1))]
        found = [os.environ.get(n, "").strip() for n in names]
        return list(dict.fromkeys(k for k in [*found, *self.saved_keys(provider)] if k))

    def get_api_key(self, provider: str) -> str:
        """The key that is used first, or an empty text"""
        return next(iter(self.get_api_keys(provider)), "")

    def save_api_key(self, provider: str, *keys: str) -> None:
        """Keep these keys, instead of the saved ones, in a file that only this user can read"""
        self._private_folder()
        path = self.config_dir / f"{provider}_key.txt"
        path.touch(mode=0o600)
        path.chmod(0o600)
        path.write_text("\n".join(k.strip() for k in keys), encoding="utf-8")

    def add_api_key(self, provider: str, key: str) -> bool:
        """Keep one more key. Returns False if it is there already."""
        if key in self.get_api_keys(provider):
            return False
        saved = self.saved_keys(provider)
        if len(saved) >= MOST_KEYS:
            raise ProviderError(f"{MOST_KEYS} keys for one service is the most.")
        self.save_api_key(provider, *saved, key)
        return True

    def remove_api_key(self, provider: str, ending: str) -> None:
        """Forget the saved key that ends in these letters. Raises ProviderError."""
        saved = self.saved_keys(provider)
        found = [k for k in saved if k.endswith(ending)]
        if len(found) != 1:
            many = "Several saved keys end" if found else "No saved key ends"
            raise ProviderError(f"{many} in {ending}. The command 'keys' lists them.")
        self.save_api_key(provider, *(k for k in saved if k not in found))

    def make_provider(self, rests: Rests | None = None) -> Provider | Router:
        """The provider these settings describe, with its other keys and the backups behind it. Raises
        ProviderError if something is missing."""
        c = self.config
        main = {"provider": c.provider, "model": c.model, "base_url": c.base_url}
        routes = self._routes(**main)
        for backup in c.backups:
            try:
                routes += self._routes(**{"base_url": "", **backup})
            except ProviderError:  # no key for it now
                pass
        same = {(r.base_url, r.config.api_key, r.config.model): r for r in reversed(routes)}
        routes = [r for r in routes if r in same.values()]
        return Router(routes, rests) if len(routes) > 1 else routes[0]

    def _routes(self, provider: str, model: str, base_url: str, **_) -> list[Provider]:
        """One for each key. Raises ProviderError if something is missing."""
        c = self.config
        if provider not in PROVIDERS:
            raise ProviderError(f"Unknown provider: {provider}. Run 'laxcode setup' to choose one.")
        keys = self.get_api_keys(provider)
        if not keys and provider in KEY_VARIABLES:
            raise ProviderError(
                f"No API key for {PROVIDERS[provider].label}. Run 'laxcode setup', or set "
                f"{KEY_VARIABLES[provider]}."
            )
        if not model:
            raise ProviderError(
                "No model chosen. Run 'laxcode models' to see them and 'laxcode setup' to pick one."
            )
        return [
            PROVIDERS[provider](
                ProviderConfig(
                    model=model,
                    api_key=key,
                    base_url=base_url,
                    temperature=c.temperature,
                    top_p=c.top_p,
                    max_tokens=c.max_tokens,
                    timeout=c.timeout,
                )
            )
            for key in keys or [""]
        ]
