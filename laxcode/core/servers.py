"""MCP servers: programs and web services that give the model more tools.

They come from ~/.laxcode/mcp.json, which only the user writes, and from .mcp.json in the project, the
file that other coding assistants use too. Starting a server from a project runs a command that
somebody else wrote. So the user sees it and is asked first, and again whenever it changes."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..tools.base import Tool, ToolResult, find_program
from ..tools.shell_tools import NOT_FROM_HERE

PROJECT_FILE = ".mcp.json"
NAME = re.compile(r"[A-Za-z0-9_-]{1,30}")
VARIABLE = re.compile(r"\$\{([A-Za-z_]\w*)(?::-([^}]*))?\}")
START = 60  # seconds a server may take to start, because npx and uvx may download it first
CALL = 600  # seconds for one step
MOST_TOOLS = 200  # of one server
TOO_OLD = "MCP servers need Python 3.11 or newer. LAXCODE runs on Python {}.{} here."


class ServerError(ValueError):
    """Something about a server that the user can put right"""


def problem_with(raw: Any) -> str:
    """What is wrong with one server in the settings, or an empty text"""
    if not isinstance(raw, dict):
        return "it is not an object"
    command, url = raw.get("command"), raw.get("url")
    if bool(command) == bool(url):
        return "it needs either a command or a url"
    texts = [("env", raw.get("env", {})), ("headers", raw.get("headers", {}))]
    for name, value in texts:
        if not isinstance(value, dict) or not all(isinstance(v, str) for v in value.values()):
            return f"{name} must hold names and texts"
    if command:
        args = raw.get("args", [])
        if not isinstance(command, str) or not isinstance(args, list):
            return "command must be a text and args a list"
        return "" if all(isinstance(a, str) for a in args) else "every one of args must be a text"
    if not isinstance(url, str):
        return "url must be a text"
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return "url must begin with https://"
    if parts.scheme == "http" and parts.hostname not in ("localhost", "127.0.0.1", "::1"):
        return "url must begin with https://, because anyone on the way can read http"
    return ""


def read_file(path: Path) -> tuple[dict[str, dict], list[str]]:
    """The servers in a file, and what is wrong with it"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        servers = data.get("mcpServers", {})
        items = list(servers.items())
    except FileNotFoundError:
        return {}, []
    except (OSError, ValueError, AttributeError) as e:
        return {}, [f"Could not read {path} ({e})."]
    good, problems = {}, []
    for name, raw in items:
        problem = "" if NAME.fullmatch(name) else "its name may only have letters, digits, - and _"
        if problem := problem or problem_with(raw):
            problems.append(f"The MCP server {name} in {path.name} is left out: {problem}.")
        else:
            good[name] = raw
    return good, problems


def fill_in(text: str, variables: dict[str, str]) -> str:
    """Put in ${NAME} and ${NAME:-otherwise}. Raises ServerError."""

    def value(m: re.Match) -> str:
        found = variables.get(m[1]) or os.environ.get(m[1]) or m[2]
        if found is None:
            raise ServerError(f"The environment variable {m[1]} is not set.")
        return found

    return VARIABLE.sub(value, text)


@dataclass
class Server:
    """One server, and how it is doing"""

    name: str
    raw: dict[str, Any]
    source: str  # "yours", "this project" or the name of a plugin
    folder: Path
    variables: dict[str, str] = field(default_factory=dict)
    state: str = "off"  # off, not allowed, starting, ready, sign in, failed
    error: str = ""
    specs: list[Any] = field(default_factory=list)
    client: Any = None
    stop: asyncio.Event | None = None
    settled: asyncio.Event | None = None  # it is ready, or has failed
    ended: asyncio.Event | None = None
    sign_in: bool = False  # the browser may be opened

    @property
    def digest(self) -> str:
        text = json.dumps([str(self.folder), self.name, self.raw], sort_keys=True)
        return hashlib.sha256(text.encode()).hexdigest()

    def describe(self) -> str:
        """Exactly what starting it does, as it is written in the file"""
        lines = []
        if self.raw.get("command"):
            argv = [self.raw["command"], *self.raw.get("args", [])]
            lines.append("Runs this program: " + subprocess.list2cmdline(argv))
            lines += [f"with {k}={v}" for k, v in self.raw.get("env", {}).items()]
        else:
            lines.append("Connects to " + self.raw["url"])
            lines += [f"and sends {k}: {v}" for k, v in self.raw.get("headers", {}).items()]
        used = {m[1]: "" for m in VARIABLE.finditer(json.dumps(self.raw))}
        if used := [name for name in used if name not in self.variables]:
            lines.append(f"It gets these settings of your computer: {', '.join(used)}")
            if any(re.search("KEY|TOKEN|SECRET|PASS", name, re.I) for name in used):
                lines.append("One of them looks like a KEY or PASSWORD of yours.")
        return "\n".join(lines)


def _leaf(e: BaseException) -> BaseException:
    while isinstance(getattr(e, "exceptions", None), tuple) and e.exceptions:
        e = e.exceptions[0]
    return e


def _content(result: Any) -> str:
    """What a server answered, as text"""
    parts = []
    for block in result.content or []:
        kind = getattr(block, "type", "")
        if kind == "text":
            parts.append(block.text)
        elif kind == "resource" and hasattr(block.resource, "text"):
            parts.append(f"{block.resource.uri}\n{block.resource.text}")
        elif kind == "resource_link":
            parts.append(f"{block.name}: {block.uri}")
        else:
            parts.append(f"({kind or 'something'} that LAXCODE can't show)")
    structured = getattr(result, "structured_content", None)
    if not parts and structured is not None:
        parts.append(json.dumps(structured, ensure_ascii=False, indent=1))
    return "\n".join(parts)


class ServerTool(Tool):
    """One tool of a server. The server checks the arguments itself."""

    dangerous = True

    def __init__(self, servers: Servers, server: Server, spec: Any, name: str):
        self.servers, self.server, self.spec, self.name = servers, server, spec, name
        self.description = " ".join((spec.description or spec.title or spec.name).split())[:1000]
        self.free = server.source == "yours" and spec.name in server.raw.get("allow", [])

    def needs_approval(self, args: dict[str, Any]) -> bool:
        return not self.free

    def preview(self, args: dict[str, Any]) -> str:
        shown = json.dumps(args, ensure_ascii=False, indent=2) if args else "(no arguments)"
        return f"{self.spec.name} on the MCP server {self.server.name}\n{shown}"

    def get_schema(self) -> dict[str, Any]:
        schema = {k: v for k, v in (self.spec.input_schema or {}).items() if k != "$schema"}
        schema = {**schema, "type": "object", "properties": schema.get("properties") or {}}
        function = {"name": self.name, "description": self.description, "parameters": schema}
        return {"type": "function", "function": function}

    def validate_params(self, params: dict[str, Any]) -> str | None:
        wanted = (self.spec.input_schema or {}).get("required") or []
        missing = [name for name in wanted if name not in params]
        return f"Missing required parameter: {missing[0]}" if missing else None

    async def run(self, args: dict[str, Any]) -> ToolResult:
        return await self.servers.call(self.server, self.spec.name, args)

    async def execute(self, **kwargs) -> ToolResult:
        return await self.run(kwargs)


def tool_name(server: str, tool: str, taken: Iterable[str]) -> str:
    """A name that every AI service accepts: letters, digits, _ and -, at most 64 of them"""
    whole = f"mcp__{server}__{tool}"
    name = re.sub(r"[^A-Za-z0-9_-]", "_", whole)
    if len(name) > 64 or name in taken:
        name = f"{name[:57]}_{hashlib.sha256(whole.encode()).hexdigest()[:6]}"
    return name


class Servers:
    """All servers. They run in a thread of their own, so that Ctrl+C ends a step and not a server."""

    def __init__(self, home: Path):
        self.home = home  # ~/.laxcode
        self.file, self.trust_file = home / "mcp.json", home / "trusted.json"
        self.all: dict[str, Server] = {}
        self.problems: list[str] = []
        self.loop: asyncio.AbstractEventLoop | None = None
        self.thread: threading.Thread | None = None

    # The settings

    def load(self, project: Path, plugins: Iterable[tuple[str, dict, Path, dict]] = ()) -> None:
        """Find all servers. plugins has a name, servers, a folder and variables for each plugin."""
        own, self.problems = read_file(self.file)
        found = [Server(n, raw, "yours", self.home) for n, raw in own.items()]
        same_file = (project / PROJECT_FILE).resolve() == self.file.resolve()
        shared, problems = ({}, []) if same_file else read_file(project / PROJECT_FILE)
        self.problems += problems
        found += [Server(n, raw, "this project", project) for n, raw in shared.items()]
        for plugin, servers, folder, variables in plugins:
            found += [Server(n, raw, plugin, folder, variables) for n, raw in servers.items()]
        for s in found:
            if s.name in self.all:
                note = f"The MCP server {s.name} from {s.source} is left out: you have another one with this name."
                self.problems.append(note)
            else:
                self.all[s.name] = s

    def save(self, name: str, raw: dict[str, Any] | None) -> None:
        """Add one of the user's own servers, or remove it with None. Raises ServerError."""
        if not NAME.fullmatch(name):
            raise ServerError("A server's name may only have letters, digits, - and _.")
        if raw is not None and (problem := problem_with(raw)):
            raise ServerError(f"This does not work: {problem}.")
        try:
            data = json.loads(self.file.read_text(encoding="utf-8"))
            servers = data.setdefault("mcpServers", {})
            if raw is None:
                del servers[name]
        except FileNotFoundError:
            if raw is None:
                raise ServerError(f"You have no server called {name}.") from None
            data = {"mcpServers": {}}
            servers = data["mcpServers"]
        except KeyError:
            raise ServerError(f"You have no server called {name}.") from None
        except (OSError, ValueError, AttributeError) as e:
            raise ServerError(f"Could not read {self.file} ({e}).") from None
        if raw is not None:
            servers[name] = raw
        self._write(self.file, data)

    def _private(self) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        self.home.chmod(0o700)  # Windows uses the folder's own permissions instead

    def _write(self, path: Path, data: Any) -> None:
        self._private()
        path.touch(mode=0o600)  # it may hold a password for a server
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def _trusted(self) -> dict[str, bool]:
        try:
            data = json.loads(self.trust_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def allowed(self, s: Server) -> bool | None:
        """What the user said about it, or None if they were not asked yet"""
        return True if s.source == "yours" else self._trusted().get(s.digest)

    def remember(self, s: Server, yes: bool) -> None:
        self._write(self.trust_file, {**self._trusted(), s.digest: yes})

    def forget(self, s: Server) -> None:
        """So that the user is asked again"""
        self._write(self.trust_file, {k: v for k, v in self._trusted().items() if k != s.digest})

    # Running them

    def start(self, s: Server, sign_in: bool = False) -> None:
        if sys.version_info < (3, 11):
            s.state, s.error = "failed", TOO_OLD.format(*sys.version_info)
            return
        if self.loop is None:
            self.loop = asyncio.new_event_loop()
            self.thread = threading.Thread(target=self.loop.run_forever, daemon=True, name="mcp")
            self.thread.start()
        s.state, s.error, s.sign_in, s.specs = "starting", "", sign_in, []
        s.stop, s.settled, s.ended = asyncio.Event(), asyncio.Event(), asyncio.Event()
        asyncio.run_coroutine_threadsafe(self._own(s), self.loop)

    async def _own(self, s: Server) -> None:
        """Holds the connection from its start to its end, as the MCP library wants it"""
        try:
            async with asyncio.timeout(START + 240 * s.sign_in) as limit:
                async with self._connect(s) as client:
                    cursor = None
                    while len(s.specs) < MOST_TOOLS:
                        page = await client.list_tools(cursor=cursor)
                        s.specs += page.tools
                        if not (cursor := page.next_cursor):
                            break
                    limit.reschedule(None)
                    s.client, s.state = client, "ready"
                    s.settled.set()
                    await s.stop.wait()
            s.state = "off"
        except BaseException as e:
            s.state, s.error = self._why(s, _leaf(e))
            if isinstance(e, asyncio.CancelledError):
                raise
        finally:
            s.client = None
            s.settled.set()
            s.ended.set()

    def _log(self, s: Server) -> Path:
        return self.home / "logs" / f"mcp-{s.name}.log"

    @contextlib.asynccontextmanager
    async def _connect(self, s: Server):
        from mcp import Client, StdioServerParameters
        from mcp.client.stdio import stdio_client

        if s.raw.get("command"):
            argv = [fill_in(t, s.variables) for t in [s.raw["command"], *s.raw.get("args", [])]]
            env = {k: fill_in(v, s.variables) for k, v in s.raw.get("env", {}).items()}
            argv[0] = find_program(argv[0])
            env[NOT_FROM_HERE] = "1"  # also for what npx.cmd and others start
            folder = os.getcwd() if s.source == "yours" else str(s.folder)
            params = StdioServerParameters(command=argv[0], args=argv[1:], env=env, cwd=folder)
            self._log(s).parent.mkdir(parents=True, exist_ok=True)
            with open(self._log(s), "w", encoding="utf-8", errors="replace") as log:
                async with Client(stdio_client(params, errlog=log)) as client:
                    yield client
            return
        async with self._web(s) as transport, Client(transport) as client:
            yield client

    @contextlib.asynccontextmanager
    async def _web(self, s: Server):
        import httpx2
        from mcp.client.oauth import BrowserAuth, FileOAuthStore
        from mcp.client.sse import sse_client
        from mcp.client.streamable_http import streamable_http_client

        url = fill_in(s.raw["url"], s.variables)
        headers = {k: fill_in(v, s.variables) for k, v in s.raw.get("headers", {}).items()}
        auth = None
        if not any(name.lower() == "authorization" for name in headers):
            self._private()
            store = FileOAuthStore(self.home / "mcp-sign-in", encryption_key=None)
            auth = BrowserAuth("LAXCODE", store=store, open_url=lambda u: self._open(s, u))
        old = s.raw.get("type") == "sse" or url.rstrip("/").endswith("/sse")
        if old:
            yield sse_client(url, headers=headers, auth=auth)
            return
        timeout = httpx2.Timeout(30, read=CALL)
        async with httpx2.AsyncClient(headers=headers, auth=auth, timeout=timeout) as http:
            yield streamable_http_client(url, http_client=http, keep_open_on_network_error=True)

    @staticmethod
    async def _open(s: Server, url: str) -> None:
        import webbrowser

        if not s.sign_in:
            raise PermissionError("sign in")
        await asyncio.to_thread(webbrowser.open, url)

    def _why(self, s: Server, e: BaseException) -> tuple[str, str]:
        """The new state and the reason, in words the user can act on"""
        from mcp.client.oauth import OAuthError

        if isinstance(e, OAuthError | PermissionError) and s.raw.get("url"):
            if not s.sign_in:
                return "sign in", f"It wants you to sign in: /mcp login {s.name}"
            return "failed", f"Signing in did not work ({e})."
        if isinstance(e, FileNotFoundError):
            return "failed", f"The program {s.raw.get('command')} was not found. Is it installed?"
        if isinstance(e, TimeoutError):
            return "failed", "It did not start in time." + self._last_words(s)
        if isinstance(e, ServerError):
            return "failed", str(e)
        text = " ".join(str(e).split())[:300]
        return "failed", f"{text or type(e).__name__}." + self._last_words(s)

    def _last_words(self, s: Server) -> str:
        if not s.raw.get("command"):
            return ""
        try:
            lines = self._log(s).read_text(encoding="utf-8", errors="replace").split("\n")
        except OSError:
            return ""
        last = next((line.strip() for line in reversed(lines) if line.strip()), "")
        return f" It said: {last[:300]} (more in {self._log(s)})" if last else ""

    async def _there(self, event: str, servers: list[Server], seconds: float) -> None:
        async def all_of_them():
            waiting = [getattr(s, event).wait() for s in servers if getattr(s, event)]
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.gather(*waiting), seconds)

        if self.loop and servers:
            future = asyncio.run_coroutine_threadsafe(all_of_them(), self.loop)
            await asyncio.wrap_future(future)

    def starting(self) -> list[Server]:
        return [s for s in self.all.values() if s.state == "starting"]

    async def wait(self, seconds: float = START) -> None:
        """Until every server is ready or has failed"""
        await self._there("settled", self.starting(), seconds)

    async def restart(self, s: Server, sign_in: bool = False) -> None:
        await self.end(s)
        self.start(s, sign_in)
        await self._there("settled", [s], START + 240 * sign_in)

    async def end(self, s: Server) -> None:
        if self.loop and s.stop and not s.ended.is_set():
            self.loop.call_soon_threadsafe(s.stop.set)
            await self._there("ended", [s], 10)

    def close(self) -> None:
        """Stop them all"""
        if self.loop is None:
            return

        async def stop_all():
            tasks = asyncio.all_tasks() - {asyncio.current_task()}
            for s in self.all.values():
                if s.stop:
                    s.stop.set()
            if tasks:
                _, late = await asyncio.wait(tasks, timeout=5)
                for task in late:
                    task.cancel()
                if late:
                    await asyncio.wait(late, timeout=5)

        with contextlib.suppress(Exception):
            asyncio.run_coroutine_threadsafe(stop_all(), self.loop).result(12)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(3)
        if not self.thread.is_alive():
            self.loop.close()
        self.loop = None

    # Using them

    def tools(self, taken: Iterable[str]) -> list[ServerTool]:
        names, out = set(taken), []
        for s in self.all.values():
            for spec in s.specs if s.state == "ready" else []:
                name = tool_name(s.name, spec.name, names)
                names.add(name)
                out.append(ServerTool(self, s, spec, name))
        return out

    async def call(self, s: Server, tool: str, args: dict[str, Any]) -> ToolResult:
        if s.state != "ready":  # it ended by itself, so start it again
            await self.restart(s)
            if s.state != "ready":
                return ToolResult.fail(f"The MCP server {s.name} does not run. {s.error}")
        work = s.client.call_tool(tool, args, read_timeout_seconds=CALL)
        future = asyncio.run_coroutine_threadsafe(work, self.loop)
        try:
            result = await asyncio.wrap_future(future)
        except Exception as e:
            from mcp.shared.exceptions import ConnectionClosedError

            if isinstance(e, ConnectionClosedError):
                await self.end(s)
                s.state = "off"
                return ToolResult.fail(
                    f"The connection to the MCP server {s.name} ended during this step. Nobody knows "
                    "whether it was done, so check before you do it again."
                )
            return ToolResult.fail(f"{s.name}: {' '.join(str(e).split())[:600]}")
        text = _content(result)
        if result.is_error:
            return ToolResult.fail(text or "The server says that it did not work.")
        return ToolResult.ok(text or "(no output)")
