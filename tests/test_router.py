"""Many keys and backups, against stand-in services that really listen on this computer"""

import io
import json
import time

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from rich.console import Console

from laxcode import main
from laxcode.config import models
from laxcode.config.manager import ConfigManager
from laxcode.core.agent import LaxcodeAgent
from laxcode.core.session import SessionStore
from laxcode.providers import PROVIDERS, Message, Provider, ProviderError, Router
from laxcode.providers.base import seconds_to_wait

KEYS = {x: "made-up-" + x * 24 for x in "abcdefg"}
HELLO = [Message("system", "be good"), Message("user", "hello")]


@pytest.fixture
async def cloud(tmp_path, monkeypatch):
    """NVIDIA and Groq on this computer. says[key] is an answer, or (status, headers, text)."""
    says, asked = {}, []

    async def handle(request):
        key = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if request.method == "GET":
            return web.json_response({"data": [{"id": "big"}]}, status=200 if key in says else 401)
        body = json.loads(await request.text())
        asked.append((request.path.split("/")[1], key, body))
        answer = says.get(key, (401, {}, "no"))
        if isinstance(answer, str):
            return web.json_response({"choices": [{"message": {"content": answer}}]})
        return web.Response(status=answer[0], headers=answer[1], text=answer[2])

    app = web.Application()
    app.router.add_route("*", "/{path:.*}", handle)
    server = TestServer(app)
    await server.start_server()
    for name in ("nvidia", "groq"):
        monkeypatch.setattr(PROVIDERS[name], "default_base_url", str(server.make_url("/" + name)))
    monkeypatch.setattr(Provider, "retry_wait", 0)
    manager = ConfigManager(tmp_path / "home")
    made = []

    def make(**keys):
        for name, letters in keys.items():
            for letter in letters:
                says.setdefault(KEYS[letter], f"from {letter}")
                assert manager.add_api_key(name, KEYS[letter])
        made.append(manager.make_provider())
        return made[-1]

    yield make, manager, says, asked
    for provider in made:
        await provider.close()
    await server.close()


async def test_the_next_key_answers_at_once_when_one_reaches_its_limit(cloud):
    make, _, says, asked = cloud
    router = make(nvidia="abc")
    says[KEYS["a"]] = 429, {"Retry-After": "300"}, "slow down"
    started = time.monotonic()
    assert (await router.chat(HELLO)).content == "from b"
    assert (await router.chat(HELLO)).content == "from b" and time.monotonic() - started < 2
    assert [key[-1] for _, key, _ in asked] == ["a", "b", "b"]
    router.rests.until = {k: (time.monotonic() - 1, s) for k, (_, s) in router.rests.until.items()}
    says[KEYS["a"]] = "a is back"
    assert (await router.chat(HELLO)).content == "a is back"


@pytest.mark.parametrize(
    "answer, why",
    [
        ((429, {}, "limit"), "reached its limit"),
        ((402, {}, "no credits"), "reached its limit"),
        ((413, {}, "too large: tokens per minute (TPM)"), "reached its limit"),
        ((401, {}, "who?"), "did not accept the key"),
        ((404, {}, "gone"), "can't run this model"),
        ((503, {}, "busy"), "is not answering"),
    ],
)
async def test_a_backup_takes_over_and_the_user_hears_why(cloud, answer, why):
    make, manager, says, asked = cloud
    manager.config.backups = [{"provider": "groq", "model": "small"}]
    router, told = make(nvidia="a", groq="d"), []
    router.tell = told.append
    says[KEYS["a"]] = answer
    assert (await router.chat(HELLO)).content == "from d"
    first = f"NVIDIA, {manager.config.model}"
    assert told == [f"{first} {why}. Now answering: Groq, small."]
    assert router.label == "Groq" and router.config.model == "small"
    assert asked[-1][2]["model"] == "small" and asked[-1][2]["max_tokens"] == 8192


async def test_a_conversation_that_is_too_long_is_not_sent_around(cloud):
    make, _, says, asked = cloud
    router = make(nvidia="ab")
    says[KEYS["a"]] = 400, {}, "over the maximum context length"
    with pytest.raises(ProviderError, match="/compact") as e:
        await router.chat(HELLO)
    assert e.value.too_long and len(asked) == 1


async def test_a_service_that_is_down_is_not_asked_with_every_key(cloud):
    make, manager, says, asked = cloud
    manager.config.backups = [{"provider": "groq", "model": "small"}]
    router = make(nvidia="abc", groq="d")
    for x in "abc":
        says[KEYS[x]] = 500, {}, "broken"
    assert (await router.chat(HELLO)).content == "from d"
    assert [key[-1] for _, key, _ in asked] == ["a", "d"]


async def test_when_everyone_rests_the_error_says_until_when(cloud):
    make, _, says, asked = cloud
    router = make(nvidia="ab")
    says[KEYS["a"]] = 429, {"Retry-After": "7200"}, f"no for {KEYS['a']}"
    says[KEYS["b"]] = 429, {"Retry-After": "600"}, f"no for {KEYS['b']}"
    with pytest.raises(ProviderError) as e:
        await router.chat(HELLO)
    assert "[key]" in str(e.value) and KEYS["a"] not in str(e.value) + KEYS["b"]
    asked.clear()
    with pytest.raises(ProviderError, match="free again in 10 minutes"):
        await router.chat(HELLO)
    assert not asked


def test_a_local_chat_stays_here_unless_the_user_adds_a_cloud_backup(tmp_path):
    manager = ConfigManager(tmp_path / "home")
    manager.save_api_key("nvidia", KEYS["a"])
    manager.config.backups = [{"provider": "nvidia", "model": "big"}]
    manager.use("local", "tiny")
    assert manager.config.backups == [] and "stays on this computer" in manager.notices[0]
    assert not isinstance(manager.make_provider(), Router)
    models.change(Console(file=io.StringIO()), manager, "backups", ["add", "nvidia", "big"], None)
    assert [r.label for r in manager.make_provider().routes] == ["The local model server", "NVIDIA"]


def test_one_run_with_another_model_has_no_backups(tmp_path, monkeypatch):
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    manager = ConfigManager()
    manager.save_api_key("nvidia", KEYS["a"])
    manager.config.backups = [{"provider": "nvidia", "model": "other"}]
    manager.save()
    made = []
    monkeypatch.setattr(main, "LaxcodeAgent", lambda provider, *a, **k: made.append(provider))
    with pytest.raises(AttributeError):
        main.main(["--provider", "local", "--model", "tiny", "hello"])
    with pytest.raises(AttributeError):
        main.main(["hello"])
    assert [isinstance(p, Router) for p in made] == [False, True]


def test_keys_from_the_environment_and_the_file_come_together(tmp_path, monkeypatch):
    manager = ConfigManager(tmp_path / "home")
    manager.save_api_key("groq", KEYS["c"], KEYS["a"])
    monkeypatch.setenv("GROQ_API_KEY", KEYS["a"])
    monkeypatch.setenv("GROQ_API_KEY_7", KEYS["b"])
    assert manager.get_api_keys("groq") == [KEYS["a"], KEYS["b"], KEYS["c"]]


@pytest.mark.parametrize("bad", ["x", [1], [{"provider": "nope", "model": "m"}], [{"model": 3}]])
def test_broken_backups_in_the_settings_file_are_left_out(tmp_path, bad):
    manager = ConfigManager(tmp_path)
    manager.save()
    data = json.loads(manager.config_file.read_text())
    manager.config_file.write_text(json.dumps({**data, "backups": bad}))
    assert manager.load().backups == [] and "backups" in manager.notices[0]


@pytest.fixture
def chatting(tmp_path, monkeypatch):
    """A chat with one saved key, and what is typed into the hidden field"""
    manager, out, typed = ConfigManager(tmp_path / "home"), io.StringIO(), []
    manager.save_api_key("nvidia", KEYS["a"])
    monkeypatch.setattr(models.getpass, "getpass", lambda *a: typed.pop(0))

    async def names(self):
        if self.config.api_key == KEYS["g"]:
            e = ProviderError("no")
            e.kind = "key"
            raise e
        return ["big", "small"]

    monkeypatch.setattr(Provider, "list_models", names)
    run = main.Runner()
    console = Console(file=out, width=200)
    store = SessionStore(tmp_path / "home" / "sessions")
    agent = LaxcodeAgent(manager.make_provider(), manager, store, console)
    yield lambda line: agent.run_command(line, run), agent, manager, typed, out
    run.close()


def test_keys_and_backups_can_be_changed_in_the_chat(chatting):
    say, agent, manager, typed, out = chatting
    session = agent.session
    typed += [KEYS["b"], KEYS["d"], KEYS["g"], KEYS["b"]]
    say("/keys add nvidia")
    say("/keys add groq")
    with pytest.raises(ProviderError, match="did not accept"):
        say("/keys add groq")
    with pytest.raises(ProviderError, match="already"):
        say("/keys add nvidia")
    say("/backups add groq small")
    say("/backups add local tiny http://127.0.0.1:1234/v1")
    names = [(p.label, p.config.api_key[-1:]) for p in agent.provider.routes]
    assert names == [
        ("NVIDIA", "a"),
        ("NVIDIA", "b"),
        ("Groq", "d"),
        ("The local model server", ""),
    ]
    say("/backups remove 3")
    say("/keys remove nvidia aaaa")
    assert [p.config.api_key[-1:] for p in agent.provider.routes] == ["b", "d"]
    with pytest.raises(ProviderError, match="using this key"):
        say("/keys remove nvidia bbbb")
    say("/model groq small")
    assert ConfigManager(manager.config_dir).load().provider == "groq"
    assert agent.session is session  # the conversation goes on
    say("/keys")
    say("/model")
    shown = out.getvalue()
    assert "key ending in bbbb" in shown and "small  (in use)" in shown
    assert not any(key in shown for key in KEYS.values())


@pytest.mark.parametrize(
    "line",
    ["/keys add nope", "/keys add", "/backups remove 9", "/backups add groq x", "/model a b c"],
)
def test_a_wrong_command_explains_itself_and_changes_nothing(chatting, line):
    say, agent, manager, _, _ = chatting
    before, provider = json.dumps(manager.config.__dict__), agent.provider
    with pytest.raises(ProviderError):
        say(line)
    assert json.dumps(manager.config.__dict__) == before and agent.provider is provider


def test_requests_that_begin_like_a_command_still_go_to_the_model():
    assert models.is_command(["keys"]) and models.is_command(["backups", "add", "groq", "x"])
    assert not models.is_command(["keys", "are", "missing"])
    assert not models.is_command("keys add a test for the login page".split())


@pytest.mark.parametrize(
    "header, seconds",
    [("12", 12), ("-3", 0), ("999999", 86_400), ("soon", None), (None, None), ("nan", None)]
    + [("Wed, 21 Oct 2015 07:28:00 GMT", 0)],
)
def test_how_long_a_provider_asks_to_wait(header, seconds):
    assert seconds_to_wait(header) == seconds
