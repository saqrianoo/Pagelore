"""A minimal MCP client for tests: JSON-RPC over the app's /mcp endpoint,
on one event loop with the MCP server (started with ``run_mcp``)."""
import json
from contextlib import asynccontextmanager

import httpx

from routes.mcp_server import run_mcp

PROTOCOL_VERSION = "2025-06-18"
HEADERS = {"Accept": "application/json, text/event-stream",
           "Content-Type": "application/json", "MCP-Protocol-Version": PROTOCOL_VERSION}


class McpClient:
    def __init__(self, client: httpx.AsyncClient):
        self.client = client
        self.ids = 0

    async def post(self, method, params=None, headers=None) -> httpx.Response:
        self.ids += 1
        message = {"jsonrpc": "2.0", "id": self.ids, "method": method}
        if params is not None:
            message["params"] = params
        return await self.client.post("/mcp", json=message, headers={**HEADERS, **(headers or {})})

    async def rpc(self, method, params=None, headers=None) -> dict:
        response = await self.post(method, params, headers)
        assert response.status_code == 200, response.text
        return response.json()["result"]

    async def initialize(self, headers=None) -> dict:
        return await self.rpc("initialize", {"protocolVersion": PROTOCOL_VERSION,
                                             "capabilities": {},
                                             "clientInfo": {"name": "tests", "version": "1"}},
                              headers)

    async def tools(self, headers=None) -> list:
        return (await self.rpc("tools/list", headers=headers))["tools"]

    async def call_raw(self, name, arguments=None, headers=None) -> dict:
        return await self.rpc("tools/call", {"name": name, "arguments": arguments or {}},
                              headers)

    async def call(self, name, arguments=None, headers=None):
        """A tool's result (parsed JSON); AssertionError when it failed."""
        result = await self.call_raw(name, arguments, headers)
        text = result["content"][0]["text"]
        assert not result.get("isError"), text
        return json.loads(text)

    async def error(self, name, arguments=None, headers=None) -> str:
        """A tool's error message; AssertionError when it succeeded."""
        result = await self.call_raw(name, arguments, headers)
        assert result.get("isError"), result
        return result["content"][0]["text"]


@asynccontextmanager
async def mcp_client(app, base_url="http://localhost:8000"):
    """Start the MCP server of ``app`` and yield a client for it."""
    async with run_mcp(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=base_url) as client:
            yield McpClient(client)
