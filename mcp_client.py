"""
MCP Client: a thin wrapper around the SDK's ClientSession.

It starts the server as a subprocess (stdio transport) and exposes the
operations our app needs: list/call tools, list/get prompts, read resources.
"""

import json
import sys
from contextlib import AsyncExitStack
from typing import Any

from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from pydantic import AnyUrl


class MCPClient:
    def __init__(self, command: str, args: list[str], env: dict | None = None):
        self._command = command
        self._args = args
        self._env = env
        self._session: ClientSession | None = None
        self._exit_stack = AsyncExitStack()

    async def connect(self) -> None:
        params = StdioServerParameters(command=self._command, args=self._args, env=self._env)
        read, write = await self._exit_stack.enter_async_context(stdio_client(params))
        self._session = await self._exit_stack.enter_async_context(ClientSession(read, write))
        await self._session.initialize()

    def session(self) -> ClientSession:
        if self._session is None:
            raise ConnectionError("Call connect() first")
        return self._session

    # --- Tools ---------------------------------------------------------------
    async def list_tools(self) -> list[types.Tool]:
        return (await self.session().list_tools()).tools

    async def call_tool(self, name: str, tool_input: dict) -> types.CallToolResult:
        return await self.session().call_tool(name, tool_input)

    # --- Prompts -------------------------------------------------------------
    async def list_prompts(self) -> list[types.Prompt]:
        return (await self.session().list_prompts()).prompts

    async def get_prompt(self, name: str, args: dict[str, str]) -> list[types.PromptMessage]:
        return (await self.session().get_prompt(name, args)).messages

    # --- Resources -----------------------------------------------------------
    async def read_resource(self, uri: str) -> Any:
        result = await self.session().read_resource(AnyUrl(uri))
        content = result.contents[0]
        if isinstance(content, types.TextResourceContents):
            if content.mimeType == "application/json":
                return json.loads(content.text)
            return content.text
        return content

    async def cleanup(self) -> None:
        await self._exit_stack.aclose()
        self._session = None

    async def __aenter__(self):
        await self.connect()
        return self

    async def __aexit__(self, *exc):
        await self.cleanup()


# Quick manual test: `uv run mcp_client.py`
async def _demo():
    async with MCPClient(sys.executable, ["mcp_server.py"]) as client:
        print("Tools:  ", [t.name for t in await client.list_tools()])
        print("Prompts:", [p.name for p in await client.list_prompts()])
        created = await client.call_tool("create_task", {"title": "Try the MCP client", "priority": "high"})
        print("Created:", created.content[0].text)
        print("All IDs:", await client.read_resource("tasks://all"))


if __name__ == "__main__":
    import asyncio

    asyncio.run(_demo())
