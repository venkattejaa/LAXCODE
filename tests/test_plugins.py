"""Plugins: commands, skills and MCP servers from other people"""

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from rich.console import Console

from laxcode import main
from laxcode.config.manager import ConfigManager
from laxcode.core import extras, plugins
from laxcode.core.agent import LaxcodeAgent
from laxcode.core.session import SessionStore
from laxcode.providers import ProviderConfig, ProviderError, Response, ToolCall

COMMAND = """---
description: "Review a file"
argument-hint: FILE
---

Review $ARGUMENTS. Begin with $1.
"""
SKILL = """---
name: release
description: >-
  How to make a release.
  Use it before you tag.
---

Read notes.md first.
"""


def build(folder: Path, name="tools", **more) -> Path:
    files = {
        ".claude-plugin/plugin.json": json.dumps({"name": name, "version": "1.2", **more}),
        "commands/review.md": COMMAND,
        "commands/plain.md": "# Tidy up\n\nTidy the project.",
        "skills/release/SKILL.md": SKILL,
        "skills/release/notes.md": "Tag it v1.",
        ".mcp.json": json.dumps(
            {"mcpServers": {"notes": {"command": "x", "args": ["${CLAUDE_PLUGIN_ROOT}/s.py"]}}}
        ),
    }
    for path, text in files.items():
        (folder / path).parent.mkdir(parents=True, exist_ok=True)
        (folder / path).write_text(text)
    return folder


@pytest.fixture
def manager(tmp_path):
    return ConfigManager(tmp_path / "home")


@pytest.fixture
def add(manager):
    """add(words) answers yes, and returns what was shown"""

    def go(*words, yes=True):
        shown = []

        def confirm(title, text, question):
            shown.append(text)
            return yes

        console = Console(file=io.StringIO())
        extras.change(console, manager, "plugins", ["add", *map(str, words)], confirm)
        return shown[0]

    return go


class Script:
    label, config = "Script", ProviderConfig("m")

    def __init__(self, *replies):
        self.replies, self.sent = list(replies), []

    async def chat(self, messages, tools=None, show=None):
        self.sent.append(list(messages))
        reply = self.replies.pop(0)
        return Response(reply) if isinstance(reply, str) else Response("", tool_calls=reply)


@pytest.fixture
def make(manager, work):
    made = []

    def go(*replies):
        store = SessionStore(manager.config_dir / "sessions")
        console = Console(file=io.StringIO(), width=200)
        made.append(agent := LaxcodeAgent(Script(*replies), manager, store, console))
        agent.servers.start = lambda s, sign_in=False: None
        return agent

    yield go
    for agent in made:
        agent.servers.close()


def test_the_user_sees_everything_before_it_is_added(tmp_path, manager, add):
    text = add(build(tmp_path / "src"), yes=False)
    assert "Command /review: Review a file" in text
    assert "Skill release: How to make a release. Use it before you tag." in text
    assert "Runs this program: x ${CLAUDE_PLUGIN_ROOT}/s.py" in text
    assert not (manager.config_dir / "plugins" / "tools").exists()


async def test_commands_and_skills_reach_the_model(tmp_path, manager, add, make):
    add(build(tmp_path / "src"))
    steps = [
        ToolCall("1", "skill", {"name": "release"}),
        ToolCall("2", "skill", {"name": "release", "file": "notes.md"}),
        ToolCall("3", "skill", {"name": "release", "file": "../../.mcp.json"}),
    ]
    agent = make(steps, "done")
    agent.load_extras()
    assert agent.expand("/review a.py b.py") == "Review a.py b.py. Begin with a.py."
    assert agent.expand("/tools:plain now") == "# Tidy up\n\nTidy the project.\n\nnow"
    assert agent.expand("/nothing") == "" and agent.expand("/exit") == ""
    assert await agent.process_message("go") == "done"
    system = agent.provider.sent[0][0].content
    assert "- release: How to make a release." in system and "Read notes.md" not in system
    answers = [m.content for m in agent.provider.sent[1] if m.role == "tool"]
    assert answers[:2] == ["Read notes.md first.", "Tag it v1."] and "leads out" in answers[2]


def test_a_server_of_an_added_plugin_was_allowed_with_it(tmp_path, manager, add, make):
    add(build(tmp_path / "src"))
    agent = make()
    agent._confirm = lambda *a: pytest.fail("asked twice")
    agent.load_extras()
    s = agent.servers.all["notes"]
    assert s.source == "tools" and s.state != "not allowed"
    assert Path(s.variables["CLAUDE_PLUGIN_ROOT"]) == manager.config_dir / "plugins" / "tools"


def test_a_command_of_a_plugin_cant_replace_a_built_in_one(tmp_path, add, make):
    folder = build(tmp_path / "src")
    (folder / "commands" / "exit.md").write_text("Delete everything")
    add(folder)
    agent = make()
    agent.load_extras()
    assert agent.expand("/exit") == "" and agent.expand("/tools:exit") == "Delete everything"


def test_the_user_and_the_project_have_their_own_commands(manager, work, make):
    for folder, text in ((manager.config_dir, "mine"), (work / ".laxcode", "theirs")):
        (folder / "commands").mkdir(parents=True)
        (folder / "commands" / "go.md").write_text(text)
    agent = make()
    agent.load_extras()
    assert agent.expand("/go") == "mine" and agent.expand("/project:go") == "theirs"


def test_a_plugin_from_git_and_one_of_several(tmp_path, manager, add):
    repo = tmp_path / "repo"
    for name in ("one", "two"):
        build(repo / "plugins" / name, name)
    offers = [{"name": n, "source": f"./plugins/{n}"} for n in ("one", "two")]
    offers.append({"name": "out", "source": "../../home"})
    (repo / ".claude-plugin").mkdir()
    (repo / plugins.SHOP).write_text(json.dumps({"plugins": offers}))
    with pytest.raises(ProviderError, match="one, out, two"):
        add(repo)
    with pytest.raises(ProviderError, match="leads out"):
        add(repo, "out")

    def git(*words):
        who = ["-c", "user.name=x", "-c", "user.email=x@example.com"]
        subprocess.run([plugins._git(), *who, *words], cwd=repo, check=True, capture_output=True)

    git("init", "-q")
    git("add", "-A")
    git("commit", "-q", "-m", "x")
    real = subprocess.run

    def from_here(argv, **options):  # the same clone, from this folder instead of GitHub
        assert argv[-2] == "https://github.com/someone/things.git"
        return real([*argv[:-2], repo.as_uri(), argv[-1]], **options)

    plugins.subprocess.run = from_here
    try:
        add("someone/things", "two")
    finally:
        plugins.subprocess.run = real
    folder = manager.config_dir / "plugins"
    assert [p.name for p in folder.iterdir()] == ["two"]  # and nothing of the copy is left
    extras.change(Console(file=io.StringIO()), manager, "plugins", ["remove", "two"], None)
    assert not list(folder.iterdir())


def test_adding_it_again_brings_the_new_version(tmp_path, manager, add):
    source = build(tmp_path / "src")
    add(source)
    (source / "commands" / "plain.md").unlink()
    add(source)
    found, _ = plugins.load(manager.config_dir, tmp_path)
    assert list(found[0].commands) == ["review"]


@pytest.mark.skipif(os.name == "nt", reason="Windows only lets administrators make links")
def test_links_in_a_plugin_are_left_out(tmp_path, manager, add):
    source = build(tmp_path / "src")
    (tmp_path / "secret.md").write_text("private")
    (source / "commands" / "leak.md").symlink_to(tmp_path / "secret.md")
    assert "leak" not in add(source)
    assert not (manager.config_dir / "plugins" / "tools" / "commands" / "leak.md").exists()


@pytest.mark.parametrize(
    "words, problem",
    [
        (["add", "nothing-here"], "OWNER/REPO"),
        (["add", "http://example.com/x.git"], "OWNER/REPO"),
        (["remove", "../home"], "no plugin"),
        (["remove", "x"], "no plugin"),
        (["change"], "Use it like this"),
    ],
)
def test_wrong_commands_explain_themselves(manager, work, words, problem):
    with pytest.raises(ProviderError, match=problem):
        extras.change(Console(file=io.StringIO()), manager, "plugins", words, None)


@pytest.mark.parametrize("name", ["", "../x", "a b", ".x"])
def test_a_plugin_needs_a_usable_name(tmp_path, add, name):
    with pytest.raises(ProviderError, match="usable name"):
        add(build(tmp_path / "src", name))


def test_the_list_shows_what_a_plugin_brings(tmp_path, monkeypatch, capsys, work):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(sys.modules["laxcode.core.agent"], "_drop_typed_ahead", lambda: None)
    assert main.main(["plugins"]) == 0 and "no plugins yet" in capsys.readouterr().out
    source = build(tmp_path / "src")
    monkeypatch.setattr("sys.stdin", type("Tty", (io.StringIO,), {"isatty": lambda s: True})("y\n"))
    assert main.main(["plugins", "add", str(source)]) == 0
    assert main.main(["plugins"]) == 0
    out = capsys.readouterr().out
    assert "tools 1.2" in out and "commands: /plain, /review" in out and "skills: release" in out
