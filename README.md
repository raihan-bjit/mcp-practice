# Task Manager MCP: step-by-step guide

A demo project that follows Anthropic Academy's *Introduction to Model Context Protocol* course. The course builds a document server; this project uses the same pieces to manage tasks instead.

```
┌──────────── main.py (your app) ────────────┐        stdio         ┌── mcp_server.py ──┐
│ CLI chat  ──►  Claude API (claude-opus-5-5)│                      │ Tools             │
│     ▲              │ tool_use              │ ◄──── JSON-RPC ────► │ Resources         │
│     └── MCPClient (mcp_client.py) ◄────────┘                      │ Prompts           │
└────────────────────────────────────────────┘                      └── tasks.json ─────┘
```

## Step 0: The core idea

MCP is a standard way for an AI app (the **client**) to use capabilities from a **server**. A server can expose three kinds of thing. The difference is **who decides to use each one**:

| Primitive | Who controls it | In this project |
|---|---|---|
| **Tools** | The **model** decides to call them | `create_task`, `list_tasks`, `update_task_status`, `edit_task`, `delete_task` |
| **Resources** | The **app** reads them and adds them as context | `tasks://all`, `tasks://{task_id}` (used for `@TASK-1` mentions) |
| **Prompts** | The **user** picks them | `/plan_day`, `/break_down TASK-1` |

## Step 1: Set up the project

Install [uv](https://docs.astral.sh/uv/), then run:

```bash
uv init task-manager-mcp && cd task-manager-mcp
```

```bash
uv add "mcp[cli]<2" anthropic python-dotenv
```

> **Why `mcp<2`?** The course uses SDK v1 (`from mcp.server.fastmcp import FastMCP`). In MCP SDK v2, `FastMCP` was renamed `MCPServer`. Pinning v1 lets the course code run unchanged.

## Step 2: Create the server and your first tool (`mcp_server.py`)

```python
from mcp.server.fastmcp import FastMCP
from pydantic import Field

mcp = FastMCP("TaskManager", log_level="ERROR")

@mcp.tool(name="create_task", description="Create a new task and return it.")
def create_task(
    title: str = Field(description="Short title of the task"),
    priority: Literal["low", "medium", "high"] = Field(default="medium"),
) -> dict:
    ...

if __name__ == "__main__":
    mcp.run(transport="stdio")
```

Key points:
- The SDK builds the tool's **JSON schema** from the type hints and `Field(description=...)`. Good descriptions are how Claude knows when and how to use the tool.
- If the tool raises an exception (for example `ValueError("Task X not found")`), the result goes back to the client with `isError=True`. Claude reads the error and can recover.
- Add the other tools the same way: `list_tasks`, `update_task_status`, `edit_task` and `delete_task`.

## Step 3: Test the server with MCP Inspector

```bash
uv run mcp dev mcp_server.py
```

This opens a web UI (it needs Node.js). Click **Connect**, open the **Tools** tab, run `create_task`, then run `list_tasks`. Test your server here first, before you connect it to an LLM.

## Step 4: Add resources

```python
@mcp.resource("tasks://all", mime_type="application/json")        # direct resource
def all_task_ids() -> list[str]: ...

@mcp.resource("tasks://{task_id}", mime_type="application/json")  # templated resource
def get_task(task_id: str) -> dict: ...
```

- A **direct** resource has a fixed URI. A **templated** resource has `{params}` in its URI, and the SDK passes them to your function as arguments.
- Resources are read-only. The app reads them **before** it calls Claude, so the model doesn't spend a tool call fetching the data.

## Step 5: Add prompts

```python
@mcp.prompt(name="break_down", description="Split one big task into smaller subtasks.")
def break_down(task_id: str = Field(description="ID of the task")) -> list[base.Message]:
    return [base.UserMessage(f"Read task {task_id} ... create each subtask with create_task ...")]
```

A prompt is a tested, reusable instruction written by the server author. Users get a good result without having to write the prompt themselves.

Run `uv run mcp dev mcp_server.py` again and check the **Resources** and **Prompts** tabs.

## Step 6: Build the MCP client (`mcp_client.py`)

The client starts the server as a **subprocess** and talks to it over stdin/stdout:

```python
params = StdioServerParameters(command=sys.executable, args=["mcp_server.py"])
read, write = await exit_stack.enter_async_context(stdio_client(params))
session = await exit_stack.enter_async_context(ClientSession(read, write))
await session.initialize()                       # handshake

await session.list_tools()                       # tools/list
await session.call_tool("create_task", {...})    # tools/call
await session.read_resource(AnyUrl("tasks://TASK-1"))  # resources/read
await session.get_prompt("plan_day", {})         # prompts/get
```

Test it without an LLM:

```bash
uv run mcp_client.py
```

## Step 7: Connect Claude (`main.py`)

This is the main loop from the course:

1. Get the MCP tool list and convert it to Claude's format. The schema is the same; only the key name changes:
   `{"name": t.name, "description": t.description, "input_schema": t.inputSchema}`
2. Call `claude.messages.create(..., tools=tools, messages=messages)`.
3. If `stop_reason == "tool_use"`, run each `tool_use` block through `MCPClient.call_tool`. Return **all** results as `tool_result` blocks in **one** user message, then loop.
4. Any other stop reason means Claude has finished: print the text.

The app also adds two features:
- **`@TASK-1`**: the app reads the resource `tasks://TASK-1` and puts it into the user message (a resource the app controls).
- **`/plan_day`, `/break_down TASK-1`**: the app fetches the MCP prompt and sends its messages to Claude (a prompt the user controls).

## Step 8: Run it

Sign in to the Claude API, or put a key in `.env`:

```bash
ant auth login   # or: echo "ANTHROPIC_API_KEY=sk-ant-..." > .env
```

> If Claude Code warns that its own `/login` is expiring, run `/login` there first. Otherwise Claude Code may switch to this Console sign-in, which bills the Console organization.

```bash
uv run main.py
```

Try these:
```
you > add a high priority task "Write project docs" due 2026-12-24
you > add two low priority tasks: buy coffee, clean desk
you > what's the status of @TASK-1 ?
you > /break_down TASK-1
you > mark TASK-2 done
you > /plan_day
```

## Step 9 (bonus): Use the server from Claude Desktop or Claude Code

Your server works with any MCP client, not only the app you wrote.

**Claude Code:**
```bash
claude mcp add task-manager -- uv --directory /absolute/path/to/task-manager-mcp run mcp_server.py
```

**Claude Desktop**: add this to `claude_desktop_config.json`:
```json
{
  "mcpServers": {
    "task-manager": {
      "command": "uv",
      "args": ["--directory", "/absolute/path/to/task-manager-mcp", "run", "mcp_server.py"]
    }
  }
}
```

## Ideas to extend it

- Tags, or a `search_tasks(query)` tool
- A `tasks://overdue` resource
- SQLite instead of `tasks.json`
- The Streamable HTTP transport (`mcp.run(transport="streamable-http")`), so remote clients can connect
- Moving to MCP SDK v2 (`MCPServer`)
