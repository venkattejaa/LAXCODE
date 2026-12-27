"""Settings, keys and the command line, in a pretend home folder"""

import json
import os
from pathlib import Path

import pytest

from laxcode import __version__, main
from laxcode.config.manager import ConfigManager
from laxcode.providers import NvidiaNIMProvider, ProviderError

KEY = "made-up-key-123"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    return tmp_path / ".laxcode"


def test_keys_are_saved_apart_and_never_shown(home, capsys):
    assert main.main(["--set-nvidia-key", KEY]) == 0
    assert KEY not in (home / "config.json").read_text()
    assert ConfigManager().get_api_key("nvidia") == KEY
    assert main.main(["config"]) == 0
    out = capsys.readouterr().out
    assert KEY not in out and NvidiaNIMProvider.default_model in out
    if os.name == "posix":
        assert (home / "nvidia_key.txt").stat().st_mode & 0o077 == 0


def test_a_key_can_be_typed_hidden(home, monkeypatch):
    monkeypatch.setattr(main.getpass, "getpass", lambda *a: KEY)
    assert main.main(["--set-anthropic-key"]) == 0
    manager = ConfigManager()
    assert manager.load().provider == "anthropic" and manager.get_api_key("anthropic") == KEY
    assert manager.config.model.startswith("claude-")  # not the model of the provider before it


def test_the_environment_comes_before_the_saved_key(home, monkeypatch):
    manager = ConfigManager()
    manager.save_api_key("nvidia", "saved")
    monkeypatch.setenv("NVIDIA_API_KEY", "from-env")
    assert manager.get_api_key("nvidia") == "from-env"


def test_old_settings_still_load_and_retired_models_are_replaced(home):
    home.mkdir()
    old = {"provider": "nvidia", "model": "llama-3.1-8b", "theme": "dark", "max_tokens": 100}
    (home / "config.json").write_text(json.dumps(old))
    manager = ConfigManager()
    c = manager.load()
    assert c.model == NvidiaNIMProvider.default_model and c.max_tokens == 100
    assert "retired" in manager.notices[0]


@pytest.mark.parametrize("text", ["{broken", "[1]"])
def test_a_broken_settings_file_is_reported(home, text):
    home.mkdir()
    (home / "config.json").write_text(text)
    manager = ConfigManager()
    assert manager.load().provider == "nvidia" and "Could not read" in manager.notices[0]


def test_what_is_missing_is_said_plainly(home, capsys):
    assert main.main(["hello"]) == 1
    assert "laxcode setup" in capsys.readouterr().out
    manager = ConfigManager()
    manager.save_api_key("openai", KEY)
    manager.use("openai")
    with pytest.raises(ProviderError, match="No model chosen"):
        manager.make_provider()


def test_options_for_one_run_are_used_but_not_saved(home):
    manager = ConfigManager()
    manager.use("local", "qwen3:8b", "http://127.0.0.1:1234/v1")
    provider = manager.make_provider()
    assert (provider.config.model, provider.base_url) == ("qwen3:8b", "http://127.0.0.1:1234/v1")
    assert not home.exists()


def test_help_and_version(home, capsys):
    assert main.main(["tools"]) == 0 and "asks first" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main.main(["--version"])
    assert __version__ in capsys.readouterr().out
