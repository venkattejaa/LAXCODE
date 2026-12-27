"""Connections to AI providers, against a stand-in server on this computer"""

import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from laxcode.providers import PROVIDERS, Message, ProviderConfig, ProviderError, ToolCall
from laxcode.tools import get_registry

KEY = "made-up-key-123"


@pytest.fixture
async def connect():
    """connect(name, *answers) -> provider, requests. An answer is a dict, or (status, text)."""
    open_things = []

    async def start(name, *answers, **settings):
        seen, queue = [], list(answers)

        async def handle(request):
            body = json.loads(await request.text() or "null")
            seen.append((request.method, request.path, dict(request.headers), body))
            answer = queue.pop(0)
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
    "status, words", [(401, "API key"), (410, "laxcode models"), (400, "the reason")]
)
async def test_errors_say_what_to_do_and_never_show_the_key(connect, status, words):
    provider, _ = await connect("nvidia", (status, f"the reason {KEY}"))
    with pytest.raises(ProviderError, match=words) as e:
        await provider.chat(HISTORY)
    assert KEY not in str(e.value)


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
