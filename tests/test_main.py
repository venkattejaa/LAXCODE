"""The chat loop, Ctrl+C and the guided setup"""

import asyncio
import io
import signal
from pathlib import Path

import pytest
from rich.console import Console

from laxcode import main
from laxcode.config.manager import ConfigManager
from laxcode.providers import NvidiaNIMProvider, Response


@pytest.fixture
def run():
    runner = main.Runner()
    yield runner
    runner.close()


def test_ctrl_c_stops_the_work_and_lets_it_clean_up(run):
    cleaned = []

    async def work():
        try:
            await asyncio.sleep(30)
        finally:
            cleaned.append(True)

    run.loop.call_later(0.1, signal.raise_signal, signal.SIGINT)
    with pytest.raises(KeyboardInterrupt):
        run(work())
    assert cleaned

    async def next_work():
        return "still works"

    assert run(next_work()) == "still works"


def test_the_chat_goes_on_after_ctrl_c_and_ends_at_the_end_of_input(run):
    lines = iter(["", "/help", "first", "second"])
    out = io.StringIO()
    console = Console(file=out, width=100)

    def typed(*a):
        for line in lines:
            return line
        raise EOFError

    console.input = typed

    class Agent:
        provider = NvidiaNIMProvider(main.ProviderConfig("m"))
        asked = []

        def expand(self, line):
            return ""

        def run_command(self, line, run):
            self.asked.append(line)

        async def process_message(self, text):
            self.asked.append(text)
            if text == "first":
                raise KeyboardInterrupt
            return "an answer"

        def render_response(self, text):
            console.print(text)

        def show_tokens(self):
            pass

        def show_rules(self):
            pass

    main.chat(console, Agent(), run)
    assert Agent.asked == ["/help", "first", "second"]
    assert "Stopped." in out.getvalue() and "an answer" in out.getvalue()


def test_setup_saves_what_was_chosen_and_checks_it(run, tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    answers = iter(["nvidia", "b/model"])
    monkeypatch.setattr(main.Prompt, "ask", lambda *a, **k: next(answers))
    monkeypatch.setattr(main.getpass, "getpass", lambda *a: "made-up-key")
    checked = []

    async def models(self):
        return ["a/model", "b/model"]

    async def chat(self, messages, tools=None):
        checked.append((self.config.model, self.config.api_key))
        return Response("ok")

    monkeypatch.setattr(NvidiaNIMProvider, "list_models", models)
    monkeypatch.setattr(NvidiaNIMProvider, "chat", chat)
    out = io.StringIO()
    assert main.setup(Console(file=out), ConfigManager(), run) == 0
    assert checked == [("b/model", "made-up-key")] and "It works." in out.getvalue()
    assert "made-up-key" not in out.getvalue()
    assert ConfigManager().load().model == "b/model"
