"""Local callbacks around the chat session and tool execution."""
import json
from contextlib import contextmanager
from datetime import datetime, timezone

import terminal_ui as ui


READ_ONLY_TOOLS = {"Glob", "Grep", "ReadFile", "Recall", "SearchMCP", "Explore"}


def read_only(call):
    name = call["function"]["name"]
    if name not in READ_ONLY_TOOLS:
        return f"只读模式已拦截 {name}"


class Hooks:
    def __init__(self, *, before_tool=(), observers=()):
        self.before_tool = before_tool
        self.observers = observers

    def emit(self, event, **fields):
        for observe in self.observers:
            observe(event, fields)

    @contextmanager
    def session(self, session_id):
        self.emit("SessionStart", session=session_id)
        try:
            yield
        finally:
            self.emit("SessionEnd", session=session_id)

    def check(self, call):
        self.emit("PreToolUse", tool=call["function"]["name"], call_id=call["id"])
        for check in self.before_tool:
            reason = check(call)
            if reason:
                return reason


def audit_writer(stream):
    def write(event, fields):
        record = {"time": datetime.now(timezone.utc).isoformat(), "event": event, **fields}
        stream.write(json.dumps(record, ensure_ascii=False) + "\n")
        stream.flush()
        summary = " ".join(p for p in (event, fields.get("tool", ""), fields.get("status", "")) if p)
        tone = "danger" if fields.get("status") == "error" else "warning" if fields.get("status") in ("denied", "cancelled") else "muted"
        ui.status("Hook", summary, tone=tone)
    return write
