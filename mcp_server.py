"""
Task Manager MCP Server

Shows the three MCP server primitives from the course:
  - Tools     -> actions the MODEL decides to call (create, update, delete tasks)
  - Resources -> read-only data the APP pulls into context (task list, one task)
  - Prompts   -> ready-made instructions the USER picks (e.g. /plan_day)
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Literal

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.prompts import base
from pydantic import Field

mcp = FastMCP("TaskManager", log_level="ERROR")

# ---------------------------------------------------------------------------
# Storage: a simple JSON file next to this script
# ---------------------------------------------------------------------------
DB_FILE = Path(__file__).parent / "tasks.json"

Status = Literal["todo", "in_progress", "done"]
Priority = Literal["low", "medium", "high"]


def _load() -> dict[str, dict]:
    if not DB_FILE.exists():
        return {}
    return json.loads(DB_FILE.read_text())


def _save(tasks: dict[str, dict]) -> None:
    DB_FILE.write_text(json.dumps(tasks, indent=2))


def _next_id(tasks: dict[str, dict]) -> str:
    nums = [int(k.split("-")[1]) for k in tasks] or [0]
    return f"TASK-{max(nums) + 1}"


def _get_or_raise(tasks: dict[str, dict], task_id: str) -> dict:
    if task_id not in tasks:
        raise ValueError(f"Task {task_id} not found")
    return tasks[task_id]


# ---------------------------------------------------------------------------
# TOOLS  (model-controlled)
# ---------------------------------------------------------------------------
@mcp.tool(name="create_task", description="Create a new task and return it.")
def create_task(
    title: str = Field(description="Short title of the task"),
    description: str = Field(default="", description="Longer details about the task"),
    priority: Priority = Field(default="medium", description="Task priority"),
    due_date: str | None = Field(default=None, description="Due date in YYYY-MM-DD format"),
) -> dict:
    tasks = _load()
    task_id = _next_id(tasks)
    task = {
        "id": task_id,
        "title": title,
        "description": description,
        "priority": priority,
        "status": "todo",
        "due_date": due_date,
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }
    tasks[task_id] = task
    _save(tasks)
    return task


@mcp.tool(name="list_tasks", description="List tasks, optionally filtered by status and/or priority.")
def list_tasks(
    status: Status | None = Field(default=None, description="Only tasks with this status"),
    priority: Priority | None = Field(default=None, description="Only tasks with this priority"),
) -> list[dict]:
    result = list(_load().values())
    if status:
        result = [t for t in result if t["status"] == status]
    if priority:
        result = [t for t in result if t["priority"] == priority]
    return result


@mcp.tool(name="update_task_status", description="Change the status of a task.")
def update_task_status(
    task_id: str = Field(description="ID of the task, e.g. TASK-1"),
    status: Status = Field(description="New status"),
) -> dict:
    tasks = _load()
    task = _get_or_raise(tasks, task_id)
    task["status"] = status
    _save(tasks)
    return task


@mcp.tool(name="edit_task", description="Edit the title, description, priority or due date of a task.")
def edit_task(
    task_id: str = Field(description="ID of the task, e.g. TASK-1"),
    title: str | None = Field(default=None, description="New title"),
    description: str | None = Field(default=None, description="New description"),
    priority: Priority | None = Field(default=None, description="New priority"),
    due_date: str | None = Field(default=None, description="New due date, YYYY-MM-DD"),
) -> dict:
    tasks = _load()
    task = _get_or_raise(tasks, task_id)
    for key, value in {
        "title": title,
        "description": description,
        "priority": priority,
        "due_date": due_date,
    }.items():
        if value is not None:
            task[key] = value
    _save(tasks)
    return task


@mcp.tool(name="delete_task", description="Delete a task permanently.")
def delete_task(task_id: str = Field(description="ID of the task, e.g. TASK-1")) -> str:
    tasks = _load()
    _get_or_raise(tasks, task_id)
    del tasks[task_id]
    _save(tasks)
    return f"Deleted {task_id}"


# ---------------------------------------------------------------------------
# RESOURCES  (app-controlled)
# ---------------------------------------------------------------------------
@mcp.resource("tasks://all", mime_type="application/json")
def all_task_ids() -> list[str]:
    """Direct resource: the IDs of every task (used for @-mention autocomplete)."""
    return list(_load().keys())


@mcp.resource("tasks://{task_id}", mime_type="application/json")
def get_task(task_id: str) -> dict:
    """Templated resource: full details of a single task."""
    return _get_or_raise(_load(), task_id)


# ---------------------------------------------------------------------------
# PROMPTS  (user-controlled)
# ---------------------------------------------------------------------------
@mcp.prompt(name="plan_day", description="Build a prioritized plan for today from open tasks.")
def plan_day() -> list[base.Message]:
    return [
        base.UserMessage(
            "Use the list_tasks tool to fetch every task that is not done. "
            "Then build a realistic plan for today: order tasks by priority and due date, "
            "flag anything overdue, and suggest which task to start first. "
            "Keep it short and use a numbered list."
        )
    ]


@mcp.prompt(name="break_down", description="Split one big task into smaller subtasks.")
def break_down(task_id: str = Field(description="ID of the task to break down")) -> list[base.Message]:
    return [
        base.UserMessage(
            f"Read task {task_id} with the list_tasks tool. Break it into 3-6 concrete subtasks "
            f"and create each one with the create_task tool, keeping the same priority. "
            f"Mention '{task_id}' in each subtask's description."
        )
    ]


if __name__ == "__main__":
    mcp.run(transport="stdio")
