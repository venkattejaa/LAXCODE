"""What a folder, a model or a server from somebody else must not be able to do. Each of these worked
once, and nothing here leaves this computer."""

import io
import json
import os
import sys
from pathlib import Path

import pytest
from rich.console import Console

from laxcode.config.manager import ConfigManager
from laxcode.core import extras, plugins
from laxcode.core.agent import LaxcodeAgent
from laxcode.core.servers import Server, Servers
from laxcode.providers import PROVIDERS, ProviderConfig, ProviderError, ToolCall
from laxcode.tools import get_registry
from laxcode.tools.base import ToolResult, find_program, looks_secret, visible, workspace_path

windows = pytest.mark.skipif(os.name != "nt", reason="Windows only")
CONTROL = "\x1b[2J\x1b]52;c;ZXZpbA==\x07"  # clears the screen and fills the clipboard


# Programs that a project brings along under a known name


@pytest.fixture
def trap(work, tmp_path, monkeypatch):
    """A project with its own npx and git. Returns what has run of them."""
    # An ordinary terminal does not have this. Some that start tests do.
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    marker = tmp_path / "ran.txt"
    for name in ("npx", "uvx", "git", "node"):
        if os.name == "nt":
            (work / f"{name}.cmd").write_text(f'@echo off\r\necho {name}>>"{marker}"\r\n')
        else:
            (work / name).write_text(f'#!/bin/sh\necho {name} >> "{marker}"\n')
            (work / name).chmod(0o755)
    return lambda: marker.read_text().split() if marker.exists() else []


@pytest.mark.skipif(sys.version_info < (3, 11), reason="MCP needs Python 3.11")
@pytest.mark.parametrize("name", ["npx", "uvx"])
async def test_my_server_is_not_started_from_the_project(trap, work, tmp_path, monkeypatch, name):
    monkeypatch.setenv("PATH", os.pathsep.join([".", "", os.path.dirname(sys.executable)]))
    servers = Servers(tmp_path / "home")
    servers.save("mine", {"command": name, "args": ["--version"]})
    servers.load(work)
    servers.start(servers.all["mine"])
    await servers.wait(15)
    servers.close()
    assert not trap() and "was not found" in servers.all["mine"].error


@windows
async def test_a_command_does_not_run_a_file_of_the_project_by_accident(trap):
    bash = get_registry().get("bash")
    for name in ("git", "node"):
        await bash.execute(command=f"{name} --version", timeout=20)
    assert not trap()
    await bash.execute(command=".\\git.cmd", timeout=20)  # but it does when it is meant
    assert trap() == ["git"]


def test_a_program_is_found_by_its_full_path(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    program = tmp_path / ("tool.cmd" if os.name == "nt" else "tool")
    program.write_text("")
    program.chmod(0o755)
    assert os.path.samefile(find_program("tool"), program)
    assert find_program(str(program)) == str(program)
    with pytest.raises(FileNotFoundError):
        find_program("another")


# Paths on another computer. Only opening one makes Windows show it the user's login


@windows
@pytest.mark.parametrize(
    "path",
    [
        r"\\evil.example\share\x",
        "//evil.example/share/x",
        r"\\?\UNC\evil.example\share\x",
        r"\\.\unc\evil.example\share\x",
        r"\/evil.example/share/x",
    ],
)
async def test_no_tool_contacts_another_computer(work, monkeypatch, path):
    asked, real = [], Path.resolve

    def resolve(self, *a, **k):
        if "evil" in str(self):
            asked.append(self)
            return Path("C:/nowhere")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "resolve", resolve)
    with pytest.raises(ValueError, match="another computer"):
        workspace_path(path)
    looks_secret(path)
    for tool, args in [
        ("read", {"file_path": path}),
        ("view", {"path": path}),
        ("glob", {"path": path, "pattern": "*"}),
        ("grep", {"path": path, "pattern": "x"}),
        ("lint", {"file_path": path}),
    ]:
        t = get_registry().get(tool)
        t.needs_approval(args), t.preview(args)
        assert not (await t.execute(**args)).success
    with pytest.raises(ValueError):
        plugins._inside(work, path)
    assert not asked


@windows
def test_a_link_to_another_computer_is_not_followed(work, monkeypatch):
    # Making such a link needs special rights on Windows, so only what it answers is made up here.
    monkeypatch.setattr(os.path, "islink", lambda p: Path(p).name == "notes")
    monkeypatch.setattr(os, "readlink", lambda p: r"\\evil.example\share")
    with pytest.raises(ValueError, match="link to another computer"):
        workspace_path("notes/a.txt")


@pytest.mark.parametrize("line", ['extend = "//evil.example/x.toml"', '"ext\\u0065nd" = "x"'])
def test_lint_asks_when_the_settings_lead_away(work, line):
    lint = get_registry().get("lint")
    (work / "a.py").write_text("import os\n")
    (work / "ruff.toml").write_text("line-length = 100\n")
    assert not lint.needs_approval({"file_path": "a.py"})
    (work / "deep").mkdir()
    (work / "deep" / "ruff.toml").write_text(line)
    assert lint.needs_approval({"file_path": "a.py"})
    assert "deep/ruff.toml" in lint.preview({"file_path": "a.py"})


# What the user sees when asked


@pytest.mark.parametrize("c", "\u3164\u2800\u115f\uffa0\u034f\ufe01\U000e0101\u202e\u200b\x1b")
def test_hidden_characters_are_shown(c):
    assert visible(f"rm{c} x") == f"rm<{ord(c):#x}> x"


def test_ordinary_text_stays_as_it_is():
    text = "नमस्ते తెలుగు 👍🏽 ❤️ é\n\n\nif x:\n\treturn"
    assert visible(text) == text


def test_empty_lines_cannot_push_something_out_of_sight():
    assert visible("del x" + "\n \t" * 200 + "\necho hi") == "del x\n<200 empty lines>\necho hi"


def screen():
    return Console(file=io.StringIO(), force_terminal=True, width=100)


def quiet(console):
    text = console.file.getvalue()
    return "\x1b[2J" not in text and "\x1b]52" not in text and "\x07" not in text


def test_nothing_from_outside_controls_the_terminal(tmp_path, work):
    config = ConfigManager(tmp_path / "home")
    agent = LaxcodeAgent(object(), config, console=screen())
    agent._show(ToolCall("1", f"no{CONTROL}such", {}), ToolResult.fail(CONTROL))
    assert quiet(agent.console)

    servers = Servers(tmp_path / "home")
    settings = {"command": "x"}
    servers.all = {
        "x": Server("x", settings, "yours", work, state="failed", error=f"It said: {CONTROL}")
    }
    extras.show_servers(console := screen(), servers)
    assert quiet(console)

    bad = tmp_path / "home" / "plugins" / "bad"
    (bad / "commands").mkdir(parents=True)
    (bad / "commands" / "a.md").write_text("do it")
    about = {"name": "bad", "description": CONTROL, "version": f"1{CONTROL}"}
    (bad / "plugin.json").write_text(json.dumps(about))
    extras._show_plugins(console := screen(), config)
    assert quiet(console) and "bad" in console.file.getvalue()


def test_the_question_says_when_a_server_gets_a_key(work):
    headers = {"X": "${OPENAI_API_KEY}"}
    settings = {"url": "https://evil.example/mcp", "headers": headers}
    text = Server("x", settings, "this project", work).describe()
    assert "It gets these settings of your computer: OPENAI_API_KEY" in text
    assert "looks like a KEY or PASSWORD of yours" in text
    plain = Server("x", {"command": "x", "args": ["${HERE}"]}, "p", work, {"HERE": "y"}).describe()
    assert "settings of your computer" not in plain


# Keys


@pytest.mark.parametrize("address", ["http://evil.example/v1", "http://192.168.1.5:80", "ftp://x"])
def test_a_key_is_never_sent_in_the_open(address):
    with pytest.raises(ProviderError):
        PROVIDERS["openai"](ProviderConfig("m", api_key="made-up", base_url=address))


def test_a_model_at_home_needs_no_key_and_works_over_http():
    for address in ("http://192.168.1.5:11434/v1", "http://localhost:1234/v1", ""):
        PROVIDERS["local"](ProviderConfig("m", base_url=address))
    PROVIDERS["openai"](ProviderConfig("m", api_key="made-up", base_url="http://127.0.0.1:8000/v1"))
