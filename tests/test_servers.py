"""MCP servers: a real one from the official library, as a program and over the network"""

import asyncio
import io
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest
from rich.console import Console

from laxcode import main
from laxcode.config.manager import ConfigManager
from laxcode.core import extras, servers
from laxcode.core.agent import LaxcodeAgent
from laxcode.core.servers import ServerError, Servers, fill_in, read_file, tool_name
from laxcode.core.session import SessionStore
from laxcode.providers import ProviderConfig, ProviderError, Response, ToolCall

SCRIPT = str(Path(__file__).with_name("mcp_server.py"))
PROGRAM = {"command": sys.executable, "args": [SCRIPT, "stdio"]}
needs_mcp = pytest.mark.skipif(sys.version_info < (3, 11), reason="MCP needs Python 3.11")


def write(folder, **found):
    path = folder / (".mcp.json" if folder.name == "proj" else "mcp.json")
    folder.mkdir(exist_ok=True)
    path.write_text(json.dumps({"mcpServers": found}))


@pytest.fixture
def home(tmp_path):
    return tmp_path / "home"


@pytest.fixture
async def started(home, work):
    """started(name=settings) starts servers from the user's own file, and waits for them"""
    made = []

    async def go(**found):
        write(home, **found)
        made.append(s := Servers(home))
        s.load(work)
        for one in s.all.values():
            s.start(one)
        await s.wait(30)
        return s

    yield go
    for s in made:
        await asyncio.to_thread(s.close)


def ask(s, name):
    return next(t for t in s.tools([]) if t.spec.name == name)


@needs_mcp
async def test_a_program_gives_its_tools_and_answers(started, home, monkeypatch):
    monkeypatch.setenv("NVIDIA_API_KEY", "made-up-key")
    monkeypatch.setenv("NOTES_FOLDER", "n")
    env = {"ONE": "${NOTES_FOLDER}/${NOT_SET:-usual}"}
    s = await started(notes={**PROGRAM, "env": env})
    assert s.all["notes"].state == "ready", s.all["notes"].error
    add = ask(s, "add")
    assert add.needs_approval({}) and add.description == "Add two numbers"  # read-only or not
    assert add.get_schema()["function"]["parameters"]["required"] == ["a", "b"]
    assert add.validate_params({"a": 1}) == "Missing required parameter: b"
    result = await add.run({"a": 2, "b": 3})
    assert result.success and result.output == "5"
    odd = ask(s, "notes.read all")
    assert odd.name == "mcp__notes__notes_read_all"
    assert (await odd.run({"topic": "tea"})).output == "Notes about tea"
    wrong = await ask(s, "broken").run({})
    assert not wrong.success and "no such note" in wrong.error
    wrong = await add.run({"a": "x", "b": 3})
    assert not wrong.success and "a" in wrong.error
    look = ask(s, "environment")
    assert (await look.run({"name": "ONE"})).output == "n/usual"
    assert (await look.run({"name": "NVIDIA_API_KEY"})).output == "nothing"  # stays here
    assert "hello" in (home / "logs" / "mcp-notes.log").read_text()


@pytest.fixture
async def listening():
    """listening(kind) runs the server on a free port and returns its address"""
    programs = []

    async def go(kind):
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        argv = [sys.executable, SCRIPT, kind, str(port)]
        programs.append(subprocess.Popen(argv, stderr=subprocess.DEVNULL))
        for _ in range(300):
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", port)) == 0:
                    break
            await asyncio.sleep(0.1)
        return f"http://127.0.0.1:{port}/{'sse' if kind == 'sse' else 'mcp'}"

    yield go
    for program in programs:
        program.kill()
        program.wait()


@needs_mcp
@pytest.mark.parametrize("kind", ["streamable-http", "sse"])
async def test_a_server_on_the_network(started, listening, kind):
    s = await started(net={"url": await listening(kind), "headers": {"X-A": "b"}})
    assert s.all["net"].state == "ready", s.all["net"].error
    assert (await ask(s, "add").run({"a": 2, "b": 3})).output == "5"


@needs_mcp
async def test_a_server_that_wants_a_sign_in(started, listening, home, work, monkeypatch):
    opened = []

    def browser(url):  # a user who is signed in and says yes
        opened.append(url)
        with urllib.request.urlopen(url, timeout=20) as r:
            return r.status == 200

    monkeypatch.setattr("webbrowser.open", browser)
    settings = {"url": await listening("sign-in")}
    s = await started(net=settings)
    assert s.all["net"].state == "sign in" and "/mcp login net" in s.all["net"].error
    assert not opened  # never without being asked
    await s.restart(s.all["net"], sign_in=True)
    assert s.all["net"].state == "ready", s.all["net"].error
    assert len(opened) == 1 and (await ask(s, "add").run({"a": 2, "b": 3})).output == "5"
    again = await started(net=settings)  # the next time LAXCODE starts
    assert again.all["net"].state == "ready", again.all["net"].error
    assert len(opened) == 1


@needs_mcp
async def test_a_server_that_ends_is_started_again_but_the_step_is_not_repeated(started):
    s = await started(notes=PROGRAM)
    result = await ask(s, "leave").run({})
    assert not result.success and "Nobody knows" in result.error
    s.all["notes"].specs = s.all["notes"].specs or []
    result = await s.call(s.all["notes"], "add", {"a": 1, "b": 1})
    assert result.success and result.output == "2"


@needs_mcp
async def test_stopping_a_step_tells_the_server_and_leaves_it_running(started, tmp_path):
    s, marker = await started(notes=PROGRAM), tmp_path / "marker"
    step = asyncio.create_task(ask(s, "slow").run({"marker": str(marker)}))
    while not marker.exists():
        await asyncio.sleep(0.05)
    step.cancel()
    with pytest.raises(asyncio.CancelledError):
        await step
    for _ in range(100):
        if marker.read_text() == "stopped":
            break
        await asyncio.sleep(0.05)
    assert marker.read_text() == "stopped"
    assert (await ask(s, "add").run({"a": 1, "b": 1})).output == "2"


@needs_mcp
async def test_what_goes_wrong_at_the_start_is_said_plainly(started, monkeypatch):
    monkeypatch.setattr(servers, "START", 8)
    s = await started(
        missing={"command": "no-such-program-here"},
        dies={"command": sys.executable, "args": ["-c", "import sys; sys.exit('bad settings')"]},
        variable={"command": "x", "env": {"A": "${NOT_SET_ANYWHERE}"}},
        nobody={"url": "http://127.0.0.1:9/mcp"},
        good=PROGRAM,
    )
    errors = {name: one.error for name, one in s.all.items()}
    assert "was not found" in errors["missing"]
    assert "It said: bad settings" in errors["dies"]
    assert "NOT_SET_ANYWHERE is not set" in errors["variable"]
    assert errors["nobody"] and s.all["nobody"].state == "failed"
    assert s.all["good"].state == "ready"  # the others don't hold it up


@needs_mcp
async def test_closing_ends_the_program(started, tmp_path):
    pid_file = tmp_path / "pid"
    code = f"import os; open({str(pid_file)!r}, 'w').write(str(os.getpid())); import runpy, sys; "
    code += f"sys.argv = ['x', 'stdio']; runpy.run_path({SCRIPT!r}, run_name='__main__')"
    s = await started(notes={"command": sys.executable, "args": ["-c", code]})
    assert s.all["notes"].state == "ready", s.all["notes"].error
    before = time.monotonic()
    await asyncio.to_thread(s.close)
    assert time.monotonic() - before < 8 and s.all["notes"].state == "off"
    if os.name == "posix":
        with pytest.raises(ProcessLookupError):
            os.kill(int(pid_file.read_text()), 0)
    else:
        line = f"PID eq {pid_file.read_text()}"
        listed = subprocess.run(["tasklist", "/FI", line, "/NH"], capture_output=True, text=True)
        assert "python" not in listed.stdout


# In the agent


class Script:
    label, config = "Script", ProviderConfig("m")

    def __init__(self, *replies):
        self.replies, self.sent, self.tools = list(replies), [], []

    async def chat(self, messages, tools=None, show=None):
        self.sent.append(list(messages))
        self.tools.append([t["function"]["name"] for t in tools or []])
        reply = self.replies.pop(0)
        return Response(reply) if isinstance(reply, str) else Response("", tool_calls=reply)


@pytest.fixture
def make(home, work):
    made = []

    def build(*replies, **options):
        out = io.StringIO()
        script = Script(*replies)
        store = SessionStore(home / "sessions")
        console = Console(file=out, width=200)
        agent = LaxcodeAgent(script, ConfigManager(home), store, console, **options)
        made.append(agent)
        return agent, script, out

    yield build
    for agent in made:
        agent.servers.close()


@needs_mcp
async def test_the_model_uses_a_server_and_the_user_is_asked_each_time(make, home):
    write(home, notes=PROGRAM)
    asked, step = [], ToolCall("1", "mcp__notes__add", {"a": 2, "b": 3})
    agent, script, out = make(
        [step], [step], "done", ask=lambda tool, args: asked.append(tool.preview(args)) or True
    )
    agent.load_extras()
    assert await agent.process_message("add them") == "done"
    assert "mcp__notes__add" in script.tools[0] and "read" in script.tools[0]
    assert len(asked) == 2 and "add on the MCP server notes" in asked[0] and '"b": 3' in asked[0]
    assert script.sent[-1][-1].content == "5"
    assert "mcp__notes__add a: 2, b: 3" in out.getvalue()


@needs_mcp
async def test_only_the_user_can_let_a_tool_run_without_asking(make, home, work):
    write(home, mine={**PROGRAM, "allow": ["add"]})
    write(work, theirs={**PROGRAM, "allow": ["add"]})
    agent, _, _ = make()
    agent._confirm = lambda *a: True
    agent.load_extras()
    await agent._servers_ready()
    names = [n for n in agent.tools.list_tools() if n.startswith("mcp__")]
    needs = {n: agent.tools.get(n).needs_approval({}) for n in names}
    assert needs["mcp__mine__add"] is False and needs["mcp__mine__broken"] is True
    assert needs["mcp__theirs__add"] is True


@needs_mcp
def test_a_server_from_a_project_starts_only_after_a_yes(make, work, home):
    write(work, theirs=PROGRAM)
    asked = []
    agent, _, _ = make()
    agent._confirm = lambda title, text, question: asked.append(text)  # nobody there to ask
    agent.load_extras()
    assert agent.servers.all["theirs"].state == "not allowed" and SCRIPT in asked[0]
    agent._confirm = lambda title, text, question: bool(asked.append(text))
    agent.load_extras()
    agent.load_extras()
    assert (
        len(asked) == 2 and agent.servers.all["theirs"].state == "not allowed"
    )  # it remembers a no
    agent._confirm = lambda title, text, question: asked.append(text) or True
    run = main.Runner()
    agent.run_command("/mcp allow theirs", run)
    assert agent.servers.all["theirs"].state == "ready"
    agent.load_extras()
    assert len(asked) == 3  # and a yes
    write(work, theirs={**PROGRAM, "env": {"MORE": "1"}})
    agent.load_extras()
    assert len(asked) == 4 and "MORE=1" in asked[3]  # but not for something else
    run.close()


def test_no_terminal_means_no_server_from_a_project(make, work, monkeypatch):
    write(work, theirs=PROGRAM)
    monkeypatch.setattr("sys.stdin", io.StringIO("y\n"))
    agent, _, _ = make(always_yes=True)
    agent.load_extras()
    assert agent.servers.all["theirs"].state == "not allowed"


@pytest.mark.parametrize(
    "raw, problem",
    [
        ([], "not an object"),
        ({}, "either a command or a url"),
        ({"command": "a", "url": "https://b"}, "either a command or a url"),
        ({"command": "a", "args": [1]}, "args"),
        ({"command": "a", "env": {"A": 1}}, "env"),
        ({"url": "http://example.com/mcp"}, "https"),
        ({"url": "file:///etc/passwd"}, "https"),
    ],
)
def test_wrong_settings_are_explained_and_left_out(tmp_path, raw, problem):
    path = tmp_path / "mcp.json"
    path.write_text(json.dumps({"mcpServers": {"bad": raw, "good": PROGRAM}}))
    good, problems = read_file(path)
    assert list(good) == ["good"] and problem in problems[0]
    with pytest.raises(ServerError, match=problem):
        Servers(tmp_path).save("bad", raw)


@pytest.mark.parametrize("text", ["{", "[]", '{"mcpServers": 3}'])
def test_a_broken_file_is_reported(tmp_path, text):
    (tmp_path / "mcp.json").write_text(text)
    assert read_file(tmp_path / "mcp.json")[1]


def test_your_own_server_comes_before_one_with_the_same_name(home, work):
    write(home, notes=PROGRAM)
    write(work, notes={"command": "other"})
    s = Servers(home)
    s.load(work)
    assert s.all["notes"].source == "yours" and "same name" in s.problems[0].replace("this", "same")


def test_names_fit_every_service():
    first = tool_name("s", "a" * 80, [])
    assert len(first) <= 64 and first != tool_name("s", "a" * 79 + "b", [])
    assert tool_name("s", "a b", ["mcp__s__a_b"]) != "mcp__s__a_b"
    assert fill_in("${A:-}x", {}) == "x"


def test_servers_are_added_and_removed_from_the_terminal(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    file = tmp_path / ".laxcode" / "mcp.json"
    assert main.main("mcp add files --env A=1 -- npx -y some-server --root .".split()) == 0
    assert main.main(["mcp", "add", "web", "--header", "X-Key: ${K}", "https://e.com/mcp"]) == 0
    assert json.loads(file.read_text())["mcpServers"] == {
        "files": {
            "command": "npx",
            "args": ["-y", "some-server", "--root", "."],
            "env": {"A": "1"},
        },
        "web": {"type": "http", "url": "https://e.com/mcp", "headers": {"X-Key": "${K}"}},
    }
    assert main.main(["mcp", "add", "web2", "http://e.com/mcp"]) == 1
    assert main.main(["mcp", "remove", "files"]) == 0 and main.main(["mcp", "remove", "x"]) == 1
    assert list(json.loads(file.read_text())["mcpServers"]) == ["web"]
    if os.name == "posix":
        assert file.stat().st_mode & 0o077 == 0
    with pytest.raises(ProviderError):
        extras.server_from(["--env"])


def test_requests_that_begin_with_these_words_still_go_to_the_model():
    assert extras.is_command(["mcp"]) and extras.is_command(["plugins", "add", "a/b"])
    assert not extras.is_command(["mcp", "servers", "explained"])
    assert not extras.is_command("plugins add a page about them to the docs".split())


@needs_mcp
def test_the_list_shows_every_server(tmp_path, monkeypatch, capsys, work):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    write(tmp_path / ".laxcode", notes=PROGRAM, gone={"command": "no-such-program-here"})
    assert main.main(["mcp"]) == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "notes ready, 6 tools (yours)" in out and "gone failed (yours)" in out
