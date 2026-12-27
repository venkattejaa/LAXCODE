"""Settings and API keys, kept in ~/.laxcode"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from ..providers import PROVIDERS, NvidiaNIMProvider, Provider, ProviderConfig, ProviderError

KEY_VARIABLES = {
    "nvidia": "NVIDIA_API_KEY",
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
}


@dataclass
class LaxcodeConfig:
    """LAXCODE settings"""

    provider: str = "nvidia"
    model: str = NvidiaNIMProvider.default_model
    base_url: str = ""  # empty means the provider's usual address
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
        if c.provider == "nvidia" and (
            c.model in NvidiaNIMProvider.RETIRED or "llama-3.1-" in c.model
        ):
            self.notices.append(
                f"NVIDIA has retired {c.model}. Using {NvidiaNIMProvider.default_model} instead. "
                "Run 'laxcode setup' to choose another."
            )
            c.model = NvidiaNIMProvider.default_model
        return c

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
            self.config.provider = provider
            self.config.model = PROVIDERS[provider].default_model
            self.config.base_url = ""
        self.config.model = model or self.config.model
        self.config.base_url = base_url or self.config.base_url

    def get_api_key(self, provider: str) -> str:
        """The key from the environment, or else the saved one"""
        if key := os.environ.get(KEY_VARIABLES.get(provider, ""), "").strip():
            return key
        try:
            return (self.config_dir / f"{provider}_key.txt").read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def save_api_key(self, provider: str, key: str) -> None:
        """Keep a key in a file that only this user can read"""
        self._private_folder()
        path = self.config_dir / f"{provider}_key.txt"
        path.touch(mode=0o600)
        path.chmod(0o600)
        path.write_text(key.strip(), encoding="utf-8")

    def make_provider(self) -> Provider:
        """The provider these settings describe. Raises ProviderError if something is missing."""
        c = self.config
        if c.provider not in PROVIDERS:
            raise ProviderError(
                f"Unknown provider: {c.provider}. Run 'laxcode setup' to choose one."
            )
        key = self.get_api_key(c.provider)
        if not key and c.provider in KEY_VARIABLES:
            raise ProviderError(
                f"No API key for {PROVIDERS[c.provider].label}. Run 'laxcode setup', or set "
                f"{KEY_VARIABLES[c.provider]}."
            )
        if not c.model:
            raise ProviderError(
                "No model chosen. Run 'laxcode models' to see them and 'laxcode setup' to pick one."
            )
        return PROVIDERS[c.provider](
            ProviderConfig(
                model=c.model,
                api_key=key,
                base_url=c.base_url,
                temperature=c.temperature,
                top_p=c.top_p,
                max_tokens=c.max_tokens,
                timeout=c.timeout,
            )
        )
