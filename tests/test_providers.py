"""Connections to AI providers, against a stand-in server on this computer"""

import asyncio
import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from laxcode.providers import PROVIDERS, Message, ProviderConfig, ProviderError, ToolCall
from laxcode.providers import openai as openai_module
from laxcode.providers.base import FULL
from laxcode.providers.openai import LocalProvider
from laxcode.tools import get_registry

KEY = "made-up-key-123"


class Ollama(dict):
    """What Ollama says about the models it is running"""

    def __init__(self, **rooms):
        super().__init__(
            models=[{"name": n + ":latest", "context_length": r} for n, r in rooms.items()]
        )


class Stream:
    """An answer that is sent while it is written, cut at any byte. ends=False breaks the connection."""

    def __init__(self, *chunks, ends=True, size=7, pause=0.0):
        self.chunks, self.ends, self.size, self.pause = chunks, ends, size, pause

    async def send(self, request):
        r = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await r.prepare(request)
        text = "".join(f"data: {json.dumps(c, ensure_ascii=False)}\n\n" for c in self.chunks)
        data = (": hello\n\n" + text + ("data: [DONE]\n\n" if self.ends else "")).encode()
        for i in range(0, len(data), self.size):
            await r.write(data[i : i + self.size])
            await asyncio.sleep(self.pause)
        if not self.ends:
            request.transport.abort()
        return r


def said(text, size=3):
    return [
        {"choices": [{"delta": {"content": text[i : i + size]}}]} for i in range(0, len(text), size)
    ]


def piece(**part):
    return {"choices": [{"delta": {"tool_calls": [part]}}]}


def end(reason="stop"):
    return {"choices": [{"delta": {}, "finish_reason": reason}]}


@pytest.fixture(autouse=True)
def show_everything(monkeypatch):
    monkeypatch.setattr(openai_module, "SHOW_EVERY", 0)


@pytest.fixture
async def connect():
    """connect(name, *answers) -> provider, requests. An answer is a dict, or (status, text)."""
    open_things = []

    async def start(name, *answers, **settings):
        seen, queue = [], list(answers)

        async def handle(request):
            body = json.loads(await request.text() or "null")
            if request.path == "/api/ps" and not isinstance(queue[0] if queue else None, Ollama):
                return web.Response(status=404)  # not Ollama
            seen.append((request.method, request.path, dict(request.headers), body))
            answer = queue.pop(0)
            if isinstance(answer, Stream):
                return await answer.send(request)
            if isinstance(answer, tuple):
                return web.Response(status=answer[0], text=answer[1])
            return web.json_response(answer)

        app = web.Application()
        app.router.add_route("*", "/{path:.*}", handle)
        server = TestServer(app)
        await server.start_server()
        usual = {"model": "some/model", "api_key": KEY, "base_url": str(server.make_url("/v1"))}
        provider = PROVIDERS[name](ProviderConfig(**{**usual, **settings}))
        provider.retry_wait = 0
        open_things.append((provider, server))
        return provider, seen

    yield start
    for provider, server in open_things:
        await provider.close()
        await server.close()


def answer(**message):
    return {"choices": [{"message": message, "finish_reason": "stop"}], "usage": None}


def call(arguments):
    return {"id": "c1", "type": "function", "function": {"name": "read", "arguments": arguments}}


HISTORY = [
    Message("system", "be good"),
    Message("user", "one"),
    Message(
        "assistant",
        "",
        tool_calls=[ToolCall("a", "read", {"file_path": "x"}), ToolCall("b", "glob", None)],
    ),
    Message("tool", "text of x", tool_call_id="a"),
    Message("tool", "Error: bad", tool_call_id="b"),
    Message("user", "two"),
]


@pytest.mark.parametrize("name", ["nvidia", "openai", "local"])
async def test_the_conversation_is_sent_in_the_official_form(connect, name):
    provider, seen = await connect(name, answer(content="hi"))
    messages = [*HISTORY, Message("assistant", ""), Message("user", "three")]
    assert (await provider.chat(messages)).content == "hi"
    method, path, headers, body = seen[0]
    assert (method, path) == ("POST", "/v1/chat/completions")
    assert headers["Authorization"] == f"Bearer {KEY}"
    roles = [m["role"] for m in body["messages"]]
    assert roles == ["system", "user", "assistant", "tool", "tool", "user"]
    assert body["messages"][-1]["content"] == "two\n\nthree"
    sent = body["messages"][2]["tool_calls"]
    assert [json.loads(c["function"]["arguments"]) for c in sent] == [{"file_path": "x"}, {}]
    assert [m["tool_call_id"] for m in body["messages"][3:5]] == ["a", "b"]
    assert ("temperature" in body) == (name != "openai")


async def test_empty_and_broken_answers_do_not_crash(connect):
    provider, _ = await connect(
        "nvidia",
        answer(content=None, tool_calls=None),
        answer(content=None, tool_calls=[call(a) for a in ('{"a": 1}', "{broken", "[1]", "")]),
        answer(content="<think>private</think> done"),
        {"unexpected": True},
        (200, "<html>"),
    )
    assert (await provider.chat(HISTORY)).content == ""
    calls = (await provider.chat(HISTORY)).tool_calls
    assert [c.arguments for c in calls] == [{"a": 1}, None, None, {}]
    assert (await provider.chat(HISTORY)).content == "done"
    for _ in range(2):
        with pytest.raises(ProviderError):
            await provider.chat(HISTORY)


async def test_a_busy_server_is_tried_again(connect):
    provider, seen = await connect("nvidia", (503, "busy"), (429, "slow"), answer(content="ok"))
    assert (await provider.chat(HISTORY)).content == "ok" and len(seen) == 3


@pytest.mark.parametrize(
    "status, words", [(401, "API key"), (410, "laxcode setup"), (400, "the reason")]
)
async def test_errors_say_what_to_do_and_never_show_the_key(connect, status, words):
    provider, _ = await connect("nvidia", (status, f"the reason {KEY}"))
    with pytest.raises(ProviderError, match=words) as e:
        await provider.chat(HISTORY)
    assert KEY not in str(e.value)


@pytest.mark.parametrize(
    "name, status, text",
    [
        ("anthropic", 400, "prompt is too long: 1000001 tokens > 1000000 maximum"),
        ("anthropic", 413, "Request exceeds the maximum size"),
        ("openai", 400, '{"error": {"code": "context_length_exceeded"}}'),
        ("nvidia", 400, "This model's maximum context length is 8192 tokens."),
        ("local", 400, '{"error": {"type": "exceed_context_size_error", "n_ctx": 4096}}'),
        ("local", 500, "the request exceeds the available context size"),
    ],
)
async def test_a_conversation_that_is_too_long_is_explained(connect, name, status, text):
    provider, seen = await connect(name, (status, text))
    with pytest.raises(ProviderError, match="too long for some/model.*/compact.*/new") as e:
        await provider.chat(HISTORY)
    assert len(seen) == 1 and e.value.too_long


async def test_errors_leave_out_the_account_number(connect):
    text = "Function 'f1': Not found for account 'made-up-account'" + " " * 400
    provider, _ = await connect("nvidia", (404, text))
    with pytest.raises(ProviderError, match="Not found") as e:
        await provider.chat(HISTORY)
    assert "made-up-account" not in str(e.value)


async def test_a_model_that_ollama_gives_too_little_room_is_refused(connect):
    hi = answer(content="hi")
    provider, seen = await connect(
        "local", hi, Ollama(m=4096), hi, Ollama(other=4096, m=16384), hi, model="m"
    )
    with pytest.raises(ProviderError, match="only 4,096 tokens"):
        await provider.chat(HISTORY)
    for _ in range(2):  # the user has raised it. Once it is fine, it is not asked again
        assert (await provider.chat(HISTORY)).content == "hi"
    chat = "/v1/chat/completions"
    assert [path for _, path, _, _ in seen] == [chat, "/api/ps", chat, "/api/ps", chat]


def counted(content, tokens):
    return {**answer(content=content), "usage": {"prompt_tokens": tokens, "completion_tokens": 9}}


async def test_ollama_never_gets_more_than_it_can_remember(connect):
    provider, seen = await connect(
        "local",
        counted("one", 9000),
        Ollama(m=16384),
        counted("two", 11_900),
        Ollama(m=16384),
        model="m",
    )
    chat = [*HISTORY]
    assert (await provider.chat(chat)).content == "one"  # its real size counts, not a guess
    chat += [Message("assistant", "one"), Message("user", "code " * 1700)]
    assert (await provider.chat(chat)).content == "two"
    chat += [Message("assistant", "two"), Message("user", "code " * 400)]
    with pytest.raises(ProviderError, match="16,384.*/compact.*/new") as e:
        await provider.chat(chat)
    assert e.value.too_long
    assert [path for _, path, _, _ in seen][-2:] == ["/v1/chat/completions", "/api/ps"]  # not sent


async def test_a_tool_result_full_of_numbers_can_be_too_long(connect):
    hi = counted("hi", 2000)
    provider, seen = await connect("local", hi, Ollama(m=16384), Ollama(m=16384), hi, model="m")
    await provider.chat(HISTORY)
    result = [Message("assistant", "hi"), Message("user", "12.5,37.25\n" * 1500)]
    with pytest.raises(ProviderError, match="too long"):
        await provider.chat([*HISTORY, *result])
    assert (await provider.chat(HISTORY[:2])).content == "hi"  # a new conversation has its own size


async def test_more_room_in_ollama_counts_at_once(connect):
    hi = counted("hi", 11_000)
    provider, seen = await connect(
        "local", hi, Ollama(m=16384), Ollama(), hi, Ollama(m=32768), hi, model="m"
    )
    chat = [*HISTORY]
    for _ in range(3):  # Ollama has started again with more room, and has not loaded the model yet
        assert (await provider.chat(chat)).content == "hi"
        chat += [Message("assistant", "hi"), Message("user", "code " * 2500)]
    assert provider.room == 32768


async def test_an_old_conversation_that_lost_its_start_is_not_answered(connect):
    provider, _ = await connect("local", counted("hi", 9000), Ollama(m=16384), model="m")
    with pytest.raises(ProviderError, match="too long"):
        await provider.chat([*HISTORY, Message("assistant", "ok"), Message("user", "code " * 9000)])


async def test_a_local_model_that_only_thinks_is_asked_once_more_without_it(connect):
    only_thought = {
        "choices": [{"message": {"content": "<think>Let me"}, "finish_reason": "length"}]
    }
    hi = answer(content="hi")
    provider, seen = await connect("local", only_thought, hi, hi, only_thought, (400, "what?"))
    assert (await provider.chat(HISTORY)).content == "hi"
    assert (await provider.chat(HISTORY)).content == "hi"  # the next question may think again
    assert [body.get("reasoning_effort") for *_, body in seen] == [None, "none", None]
    assert (await provider.chat(HISTORY)).finish_reason == "length"  # this server doesn't take it


@pytest.mark.parametrize("said", ["half an answ", "<think>Let me"])
async def test_an_answer_never_pushes_out_the_start(connect, said):
    cut = {"choices": [{"message": {"content": said}, "finish_reason": "length"}]}
    provider, seen = await connect(
        "local", counted("one", 9000), Ollama(m=16384), cut, cut, model="m", max_tokens=16384
    )
    await provider.chat(HISTORY)
    new = [Message("assistant", "one"), Message("user", "code " * 1700)]
    assert (
        await provider.chat([*HISTORY, *new])
    ).finish_reason == FULL  # so /compact is the advice
    size = 9000 + openai_module.guess(provider._messages(new))
    assert 4096 <= seen[-1][3]["max_tokens"] == 16384 - size


async def test_other_apps_that_do_not_say_their_room_are_asked_as_before(connect):
    provider, seen = await connect("local", counted("hi", 90_000), counted("ho", 90_000))
    assert (await provider.chat(HISTORY)).content == "hi"
    assert (await provider.chat(HISTORY)).content == "ho" and len(seen) == 2


async def test_a_server_that_is_off_is_explained():
    provider = PROVIDERS["local"](ProviderConfig("m", base_url="http://127.0.0.1:9/v1"))
    with pytest.raises(ProviderError, match="Could not connect"):
        await provider.chat(HISTORY)
    await provider.close()


async def test_a_local_model_needs_no_key(connect):
    provider, seen = await connect("local", answer(content="hi"), api_key="")
    await provider.chat(HISTORY)
    assert "Authorization" not in seen[0][2]


async def test_the_model_list_leaves_out_models_that_cannot_chat(connect):
    names = ["b/chat", "a/chat", "a/embed-1", "x/guard", "b/starcoder2-15b"]
    provider, _ = await connect("nvidia", {"data": [{"id": n} for n in names]})
    assert await provider.list_models() == ["a/chat", "b/chat"]


async def test_claude_can_go_on_with_a_conversation_from_another_provider(connect):
    provider, seen = await connect("anthropic", {"content": [], "stop_reason": "end_turn"})
    calls = [ToolCall("functions.read:0", "read", {"file_path": "x"}), ToolCall("b", "glob", None)]
    await provider.chat(
        [
            Message("system", "be good"),
            Message("user", "one"),
            Message("assistant", "Looking.", tool_calls=calls),
            Message("tool", "text of x", tool_call_id="functions.read:0"),
            Message("tool", "Error: bad", tool_call_id="b"),
            Message("user", "two"),
        ]
    )
    _, answer, results = seen[0][3]["messages"]
    assert [b["type"] for b in answer["content"]] == ["text", "tool_use", "tool_use"]
    assert [b["input"] for b in answer["content"][1:]] == [{"file_path": "x"}, {}]
    ids = [b["id"] for b in answer["content"][1:]]
    assert ids == [b["tool_use_id"] for b in results["content"][:2]] == ["functions_read_0", "b"]


async def test_claude_gets_its_own_form_and_its_answers_back_unchanged(connect):
    blocks = [
        {"type": "thinking", "thinking": "", "signature": "s"},
        {"type": "text", "text": "Looking."},
        {"type": "tool_use", "id": "t1", "name": "read", "input": {"file_path": "x"}},
        {"type": "tool_use", "id": "t2", "name": "glob", "input": {"pattern": "*"}},
    ]
    usage = {"input_tokens": 5, "output_tokens": 7}
    provider, seen = await connect(
        "anthropic",
        {"content": blocks, "stop_reason": "tool_use", "usage": usage},
        {"content": [{"type": "text", "text": "Done."}], "stop_reason": "end_turn"},
    )
    history = [Message("system", "be good"), Message("user", "go")]
    tools = get_registry().get_all_schemas()
    first = await provider.chat(history, tools)
    assert (first.content, first.input_tokens, first.output_tokens) == ("Looking.", 5, 7)
    assert [c.arguments for c in first.tool_calls] == [{"file_path": "x"}, {"pattern": "*"}]
    history += [
        Message("assistant", first.content, tool_calls=first.tool_calls, raw=first.raw),
        Message("tool", "one", tool_call_id="t1"),
        Message("tool", "two", tool_call_id="t2"),
        Message("user", "and?"),
    ]
    assert (await provider.chat(history, tools)).content == "Done."
    _, path, headers, body = seen[1]
    assert path == "/v1/messages" and headers["x-api-key"] == KEY and headers["anthropic-version"]
    assert body["system"] == "be good"
    assert body["messages"][:1] == seen[0][3]["messages"]
    assert body["messages"][1] == {"role": "assistant", "content": blocks}
    kinds = [b["type"] for b in body["messages"][2]["content"]]
    assert kinds == ["tool_result", "tool_result", "text"] and len(body["messages"]) == 3
    assert not {"temperature", "top_p", "top_k"} & set(body)
    assert set(body["tools"][0]) == {"name", "description", "input_schema"}


# Answers that are shown while they are written


async def test_the_answer_grows_and_ends_the_same(connect):
    text = "రైలు శుక్రవారం.\u2028Next line\x85 and `code` 🚆"
    usage = {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 5}}
    provider, seen = await connect("nvidia", Stream(*said(text), end(), usage))
    shown = []
    response = await provider.chat(HISTORY, None, shown.append)
    assert response.content == text and response.finish_reason == "stop"
    assert (response.input_tokens, response.output_tokens) == (7, 5)
    assert len(shown) > 5 and all(text.startswith(s) for s in shown)
    assert seen[0][3]["stream"] is True and seen[0][3]["stream_options"] == {"include_usage": True}


async def test_nothing_is_streamed_when_nobody_watches(connect):
    provider, seen = await connect("nvidia", answer(content="whole"))
    assert (await provider.chat(HISTORY)).content == "whole" and "stream" not in seen[0][3]


async def test_a_server_that_does_not_stream_still_works(connect):
    provider, _ = await connect("local", answer(content="whole"))
    assert (await provider.chat(HISTORY, None, lambda text: None)).content == "whole"


async def test_private_thinking_is_never_shown(connect):
    text = "<think>the user is rude</think> Hello, 1 < 2"
    provider, _ = await connect("nvidia", Stream(*said(text, 1), end()))
    shown = []
    assert (await provider.chat(HISTORY, None, shown.append)).content == "Hello, 1 < 2"
    assert shown[-1] == "Hello, 1 < 2"
    assert not any("think" in s or "rude" in s or s.startswith("<") for s in shown)


ONE, TWO = {"name": "one", "arguments": '{"x": 1}'}, {"name": "two", "arguments": '{"x": 2}'}


@pytest.mark.parametrize(
    "pieces",
    [
        [{"id": "a", "function": ONE}, {"id": "b", "function": TWO}],
        [{"function": ONE}, {"function": TWO}],
        [{"index": 0, "id": "a", "function": ONE}, {"index": 0, "id": "b", "function": TWO}],
        [
            {"index": 0, "id": "a", "function": {"name": "one"}},
            {"index": 0, "id": "new", "function": {"arguments": '{"x":'}},
            {"index": 1, "id": "b", "function": {"name": "two", "arguments": '{"x"'}},
            {"index": 0, "function": {"arguments": " 1}"}},
            {"index": 1, "id": "b", "function": {"name": "two", "arguments": ": 2}"}},
        ],
    ],
    ids=["no number", "no number or id", "same number", "mixed pieces"],
)
async def test_calls_in_pieces_are_put_together(connect, pieces):
    provider, _ = await connect("nvidia", Stream(*(piece(**p) for p in pieces), end("tool_calls")))
    response = await provider.chat(HISTORY, None, lambda text: None)
    assert [(c.name, c.arguments) for c in response.tool_calls] == [
        ("one", {"x": 1}),
        ("two", {"x": 2}),
    ]


async def test_a_very_long_call_in_one_piece(connect):
    text = "x" * 400_000
    whole = piece(index=0, id="a", function={"name": "edit", "arguments": json.dumps({"t": text})})
    provider, _ = await connect("nvidia", Stream(whole, end("tool_calls"), size=60_000))
    response = await provider.chat(HISTORY, None, lambda text: None)
    assert response.tool_calls[0].arguments == {"t": text}


async def test_an_answer_that_breaks_off_is_asked_for_again(connect):
    # The call is complete, but without an end more could have been on its way.
    half = Stream(*said("First try"), piece(index=0, id="a", function=ONE), ends=False)
    provider, _ = await connect("nvidia", half, Stream(*said("Second"), end()))
    shown = []
    response = await provider.chat(HISTORY, None, shown.append)
    assert response.content == "Second" and not response.tool_calls
    assert not any("First" in s for s in shown[shown.index("") :])
    provider, seen = await connect("nvidia", half, half, half)
    with pytest.raises(ProviderError, match="kept dropping"):
        await provider.chat(HISTORY, None, shown.append)
    assert len(seen) == 3


async def test_an_error_in_the_middle_is_explained_without_the_key(connect):
    broken = {"error": {"message": f"maximum context length reached for {KEY}", "code": 400}}
    provider, _ = await connect("nvidia", Stream(*said("Hel"), broken), Stream([1]))
    with pytest.raises(ProviderError, match="/new") as e:
        await provider.chat(HISTORY, None, lambda text: None)
    assert KEY not in str(e.value)
    with pytest.raises(ProviderError, match="can't read"):
        await provider.chat(HISTORY, None, lambda text: None)


async def test_who_may_not_stream_gets_whole_answers(connect):
    refusal = "Your organization must be verified to stream this model."
    provider, seen = await connect(
        "openai", (400, refusal), answer(content="one"), answer(content="two")
    )
    for text in ("one", "two"):
        assert (await provider.chat(HISTORY, None, lambda text: None)).content == text
    assert ["stream" in body for *_, body in seen] == [True, False, False]


async def test_a_long_answer_may_take_longer_than_the_limit(connect):
    slow = Stream(*said("a b c d e f g h", 1), end(), size=60, pause=0.1)
    provider, _ = await connect("local", slow, Ollama(), timeout=0.6)
    began = asyncio.get_running_loop().time()
    assert (await provider.chat(HISTORY, None, lambda text: None)).content == "a b c d e f g h"
    assert asyncio.get_running_loop().time() - began > 0.6
    provider, _ = await connect("nvidia", Stream(*said("abc"), end(), pause=2), timeout=0.3)
    with pytest.raises(ProviderError, match="did not answer within"):
        await provider.chat(HISTORY, None, lambda text: None)


@pytest.mark.parametrize(
    "room, size", [(None, 12_000), (4096, 4000), (16_000, 20_250), (131_072, 40_000)]
)
async def test_a_local_model_gets_a_record_that_fits(monkeypatch, room, size):
    async def known(self):
        return room

    monkeypatch.setattr(LocalProvider, "_room", known)
    assert await LocalProvider(ProviderConfig("m")).record_sizes() == (size, size // 3)
    monkeypatch.undo()
    assert await LocalProvider(ProviderConfig("m")).record_sizes() == (
        12_000,
        4000,
    )  # nothing asked yet
