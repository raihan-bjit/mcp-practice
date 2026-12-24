"""
CLI chat app: Claude + our Task Manager MCP server.

  - Normal message      -> Claude answers, calling MCP tools when needed
  - Mention @TASK-1     -> the app reads resource tasks://TASK-1 and adds it as context
  - /plan_day           -> runs an MCP prompt
  - /break_down TASK-1  -> runs an MCP prompt with an argument
  - /help, /quit
"""

import asyncio
import json
import os
import re
import sys

import httpx
from anthropic import AsyncAnthropic
from dotenv import load_dotenv

from mcp_client import MCPClient

load_dotenv()

MODEL = "claude-opus-5-5"
SYSTEM = (
    "You are a helpful task-management assistant. Use the provided tools to read and change "
    "the user's tasks. Never invent task IDs - look them up with list_tasks. Be concise."
)


def to_claude_tools(mcp_tools) -> list[dict]:
    """MCP tool definitions -> Claude API tool definitions (same JSON schema, renamed key)."""
    return [
        {"name": t.name, "description": t.description or "", "input_schema": t.inputSchema}
        for t in mcp_tools
    ]


async def run_tool(client: MCPClient, block) -> dict:
    """Execute one tool_use block through MCP and wrap the output as a tool_result."""
    try:
        result = await client.call_tool(block.name, block.input)
        text = "\n".join(c.text for c in result.content if c.type == "text")
        return {"type": "tool_result", "tool_use_id": block.id, "content": text, "is_error": result.isError}
    except Exception as e:  # noqa: BLE001 - report any failure back to Claude
        return {"type": "tool_result", "tool_use_id": block.id, "content": str(e), "is_error": True}


async def chat_turn(claude: AsyncAnthropic, client: MCPClient, tools: list[dict], messages: list) -> str:
    """Send messages to Claude and keep looping while it asks for tools."""
    while True:
        response = await claude.messages.create(
            model=MODEL,
            max_tokens=16000,
            system=SYSTEM,
            tools=tools,
            messages=messages,
        )
        messages.append({"role": "assistant", "content": response.content})

        if response.stop_reason == "refusal":
            return "[Claude declined this request]"
        if response.stop_reason != "tool_use":
            return "".join(b.text for b in response.content if b.type == "text")

        tool_blocks = [b for b in response.content if b.type == "tool_use"]
        for b in tool_blocks:
            print(f"  -> tool: {b.name}({json.dumps(b.input)})")
        # Run tools in parallel, then send every result back in ONE user message
        results = await asyncio.gather(*(run_tool(client, b) for b in tool_blocks))
        messages.append({"role": "user", "content": list(results)})


# ---------------------------------------------------------------------------
# Claude Code bridge mode (no API key). The bridge only offers POST /generate
# with a JSON schema, so tool calling is emulated: Claude returns either a list
# of tool calls or a final reply, and we loop exactly like the API version.
# ---------------------------------------------------------------------------
BRIDGE_ENABLED = os.getenv("CLAUDE_CODE_BRIDGE_ENABLED", "").lower() in ("1", "true", "yes")
BRIDGE_URL = os.getenv("CLAUDE_CODE_BRIDGE_URL", "http://127.0.0.1:8791").rstrip("/")

BRIDGE_SCHEMA = {
    "type": "object",
    "properties": {
        "tool_calls": {
            "type": "array",
            "description": "Tools to run now. Empty when giving the final reply.",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "arguments_json": {"type": "string", "description": "JSON object string of tool arguments"},
                },
                "required": ["name", "arguments_json"],
            },
        },
        "reply": {"type": "string", "description": "Final answer to the user; empty while tool_calls is non-empty."},
    },
    "required": ["tool_calls", "reply"],
}


def bridge_system(tools: list[dict]) -> str:
    described = "\n".join(
        f"- {t['name']}: {t['description']}\n  input_schema: {json.dumps(t['input_schema'])}" for t in tools
    )
    return (
        f"{SYSTEM}\n\nYou can call these tools:\n{described}\n\n"
        "Reply with JSON only. To use tools, put them in tool_calls (arguments_json is a JSON object string) "
        "and leave reply empty; you will then receive the results. When you have everything you need, "
        "return an empty tool_calls and put your answer in reply."
    )


def bridge_prompt(messages: list) -> str:
    return "Conversation so far:\n" + "\n".join(f"[{m['role']}]: {m['content']}" for m in messages) + "\n\nGive the next step."


async def bridge_chat_turn(client: MCPClient, tools: list[dict], messages: list) -> str:
    system = bridge_system(tools)
    async with httpx.AsyncClient(timeout=900) as http:
        while True:
            resp = await http.post(
                f"{BRIDGE_URL}/generate",
                json={"system": system, "prompt": bridge_prompt(messages), "schema": BRIDGE_SCHEMA},
            )
            if resp.status_code != 200:
                return f"[bridge error {resp.status_code}: {resp.text[:300]}]"
            out = resp.json()["output"]
            calls = out.get("tool_calls") or []
            if not calls:
                reply = out.get("reply", "")
                messages.append({"role": "assistant", "content": reply})
                return reply

            messages.append({"role": "assistant", "content": "Calling tools: " + json.dumps(calls)})
            lines = []
            for c in calls:
                try:
                    args = json.loads(c["arguments_json"] or "{}")
                except json.JSONDecodeError:
                    args = {}
                print(f"  -> tool: {c['name']}({json.dumps(args)})")
                block = type("Block", (), {"name": c["name"], "input": args, "id": c["name"]})()
                r = await run_tool(client, block)
                lines.append(f"{c['name']} -> {'ERROR: ' if r['is_error'] else ''}{r['content']}")
            messages.append({"role": "user", "content": "Tool results:\n" + "\n".join(lines)})


async def build_user_message(client: MCPClient, text: str) -> str:
    """Resolve @TASK-N mentions by reading MCP resources and attaching them as context."""
    mentioned = set(re.findall(r"@(TASK-\d+)", text))
    if not mentioned:
        return text
    blocks = []
    for task_id in sorted(mentioned):
        try:
            task = await client.read_resource(f"tasks://{task_id}")
            blocks.append(f'<task id="{task_id}">\n{json.dumps(task, indent=2)}\n</task>')
        except Exception:  # noqa: BLE001
            blocks.append(f'<task id="{task_id}">not found</task>')
    return "Referenced tasks:\n" + "\n".join(blocks) + f"\n\nUser request: {text}"


async def main():
    if BRIDGE_ENABLED:
        claude = None
    elif os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN"):
        claude = AsyncAnthropic()
    else:
        sys.exit("Set CLAUDE_CODE_BRIDGE_ENABLED=true (bridge) or ANTHROPIC_API_KEY in .env.")
    async with MCPClient(sys.executable, ["mcp_server.py"]) as client:
        tools = to_claude_tools(await client.list_tools())
        prompts = {p.name: p for p in await client.list_prompts()}
        messages: list = []

        print("Task Manager chat. Try: 'add a high priority task to write docs', @TASK-1, /plan_day, /help\n")
        while True:
            try:
                text = input("you > ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if not text:
                continue
            if text in ("/quit", "/exit"):
                break
            if text == "/help":
                for p in prompts.values():
                    args = " ".join(f"<{a.name}>" for a in (p.arguments or []))
                    print(f"  /{p.name} {args} - {p.description}")
                print("  @TASK-N - attach a task as context\n  /quit")
                continue

            if text.startswith("/"):
                name, *values = text[1:].split()
                prompt = prompts.get(name)
                if not prompt:
                    print(f"Unknown command /{name}. Type /help.")
                    continue
                arg_names = [a.name for a in (prompt.arguments or [])]
                prompt_msgs = await client.get_prompt(name, dict(zip(arg_names, values)))
                for m in prompt_msgs:
                    messages.append({"role": m.role, "content": m.content.text})
            else:
                messages.append({"role": "user", "content": await build_user_message(client, text)})

            if BRIDGE_ENABLED:
                reply = await bridge_chat_turn(client, tools, messages)
            else:
                reply = await chat_turn(claude, client, tools, messages)
            print(f"\nclaude > {reply}\n")


if __name__ == "__main__":
    asyncio.run(main())
