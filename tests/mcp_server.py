"""A real MCP server for the tests: python mcp_server.py stdio|streamable-http|sse|sign-in [port]"""

import asyncio
import os
import secrets
import sys
import time
from pathlib import Path

from mcp.server import MCPServer
from mcp.server.auth.provider import AccessToken, AuthorizationCode, construct_redirect_uri
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions
from mcp.server.mcpserver.exceptions import ToolError
from mcp.shared.auth import OAuthToken
from mcp.types import ToolAnnotations


class Accounts:
    """Lets everybody in, with the real steps of a sign-in"""

    def __init__(self):
        self.clients, self.codes, self.tokens = {}, {}, {}

    async def get_client(self, client_id):
        return self.clients.get(client_id)

    async def register_client(self, client):
        self.clients[client.client_id] = client

    async def authorize(self, client, params):
        code = AuthorizationCode(
            code=secrets.token_hex(20),
            client_id=client.client_id,
            scopes=params.scopes or [],
            expires_at=time.time() + 60,
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=params.resource,
        )
        self.codes[code.code] = code
        return construct_redirect_uri(str(params.redirect_uri), code=code.code, state=params.state)

    async def load_authorization_code(self, client, code):
        return self.codes.get(code)

    async def exchange_authorization_code(self, client, code):
        del self.codes[code.code]
        token = AccessToken(
            token=secrets.token_hex(20),
            client_id=client.client_id,
            scopes=code.scopes,
            resource=code.resource,
        )
        self.tokens[token.token] = token
        return OAuthToken(access_token=token.token, scope=" ".join(code.scopes))

    async def load_access_token(self, token):
        return self.tokens.get(token)

    async def load_refresh_token(self, client, token):
        return None


options = {}
if sys.argv[1:2] == ["sign-in"]:
    address = f"http://127.0.0.1:{sys.argv[2]}"
    options = {
        "auth_server_provider": Accounts(),
        "auth": AuthSettings(
            issuer_url=address,
            resource_server_url=f"{address}/mcp",
            client_registration_options=ClientRegistrationOptions(enabled=True),
        ),
    }
server = MCPServer("notes", log_level="ERROR", **options)


@server.tool(annotations=ToolAnnotations(read_only_hint=True))
def add(a: int, b: int) -> int:
    """Add two numbers"""
    return a + b


@server.tool(name="notes.read all")
def read_all(topic: str) -> str:
    """Read the notes about a topic"""
    return f"Notes about {topic}"


@server.tool()
def broken() -> str:
    """Always goes wrong"""
    raise ToolError("no such note")


@server.tool()
def leave() -> str:
    """Ends the server in the middle of a step"""
    os._exit(3)


@server.tool()
async def slow(marker: str) -> str:
    """Takes 30 seconds, and says when it is stopped"""
    Path(marker).write_text("started")
    try:
        await asyncio.sleep(30)
    except asyncio.CancelledError:
        Path(marker).write_text("stopped")
        raise
    return "done"


@server.tool()
def environment(name: str) -> str:
    """One variable of this program"""
    return os.environ.get(name, "nothing")


if __name__ == "__main__":
    print("notes server says hello", file=sys.stderr, flush=True)
    if sys.argv[1] == "stdio":
        server.run()
    else:
        kind = "sse" if sys.argv[1] == "sse" else "streamable-http"
        server.run(kind, port=int(sys.argv[2]))
