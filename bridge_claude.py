"""Claude service that talks to the local Claude Code bridge (no API key).

Subclasses core.claude.Claude so `core/` stays untouched. When
CLAUDE_CODE_BRIDGE_ENABLED is off it behaves exactly like the parent class.
The bridge only offers POST /generate with a JSON schema, so tool calling is
emulated and wrapped in a regular anthropic Message.
"""

import json
import os
import uuid

import httpx
from anthropic.types import Message, TextBlock, ToolUseBlock, Usage

from core.claude import Claude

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
                    "arguments_json": {
                        "type": "string",
                        "description": "JSON object string of tool arguments",
                    },
                },
                "required": ["name", "arguments_json"],
            },
        },
        "reply": {
            "type": "string",
            "description": "Final answer to the user; empty while tool_calls is non-empty.",
        },
    },
    "required": ["tool_calls", "reply"],
}


class BridgeClaude(Claude):
    def __init__(self, model: str):
        self.bridge_enabled = os.getenv(
            "CLAUDE_CODE_BRIDGE_ENABLED", "0"
        ).lower() in ("1", "true", "yes")
        self.bridge_url = os.getenv(
            "CLAUDE_CODE_BRIDGE_URL", "http://127.0.0.1:8791"
        ).rstrip("/")
        if self.bridge_enabled:
            self.client = None  # no API key needed in bridge mode
            self.model = model
        else:
            super().__init__(model)

    def chat(self, messages, system=None, tools=None, **kwargs) -> Message:
        if self.bridge_enabled:
            return self._bridge_chat(messages, system, tools)
        return super().chat(messages=messages, system=system, tools=tools, **kwargs)

    @staticmethod
    def _render_content(content) -> str:
        if isinstance(content, str):
            return content
        parts = []
        for block in content:
            b = block if isinstance(block, dict) else block.model_dump()
            kind = b.get("type")
            if kind == "text":
                parts.append(b["text"])
            elif kind == "tool_use":
                parts.append(f"Called tool {b['name']} with {json.dumps(b['input'])}")
            elif kind == "tool_result":
                label = "ERROR" if b.get("is_error") else "result"
                parts.append(f"Tool {label}: {b['content']}")
        return "\n".join(parts)

    def _bridge_chat(self, messages, system, tools) -> Message:
        system_text = system or "You are a helpful assistant."
        if tools:
            described = "\n".join(
                f"- {t['name']}: {t['description']}\n  input_schema: {json.dumps(t['input_schema'])}"
                for t in tools
            )
            system_text += (
                f"\n\nYou can call these tools:\n{described}\n\n"
                "Reply with JSON only. To use tools, put them in tool_calls "
                "(arguments_json is a JSON object string) and leave reply empty; "
                "you will then receive the results. When you have everything you "
                "need, return an empty tool_calls and put your answer in reply."
            )
        prompt = (
            "Conversation so far:\n"
            + "\n".join(
                f"[{m['role']}]: {self._render_content(m['content'])}"
                for m in messages
            )
            + "\n\nGive the next step."
        )
        resp = httpx.post(
            f"{self.bridge_url}/generate",
            json={"system": system_text, "prompt": prompt, "schema": BRIDGE_SCHEMA},
            timeout=900,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Bridge error {resp.status_code}: {resp.text[:300]}")
        data = resp.json()
        out = data["output"]

        content = []
        calls = out.get("tool_calls") or []
        for c in calls:
            try:
                args = json.loads(c.get("arguments_json") or "{}")
            except json.JSONDecodeError:
                args = {}
            content.append(
                ToolUseBlock(
                    type="tool_use",
                    id=f"toolu_{uuid.uuid4().hex[:24]}",
                    name=c["name"],
                    input=args,
                )
            )
        if not calls:
            content.append(TextBlock(type="text", text=out.get("reply", "")))

        usage = data.get("usage", {})
        return Message(
            id=f"msg_{uuid.uuid4().hex[:24]}",
            type="message",
            role="assistant",
            model=data.get("model", self.model),
            content=content,
            stop_reason="tool_use" if calls else "end_turn",
            stop_sequence=None,
            usage=Usage(
                input_tokens=usage.get("input", 0),
                output_tokens=usage.get("output", 0),
            ),
        )
