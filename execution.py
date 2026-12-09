"""Execute a tool batch and record its outcomes in the owning conversation."""
import json
from dataclasses import dataclass

import terminal_ui as ui
from context_window import recall


@dataclass
class Verification:
    needs_test: bool = False


    def record(self, name, result):
        denied = result.get("denied", False)
        if ((name in ("WriteFile", "EditFile") and result["returncode"] == 0)
                or (name == "Bash" and not denied)):
            self.needs_test = True
        if name == "run_tests" and not denied and result["returncode"] == 0:
            self.needs_test = False


def execute_batch(calls, workspace, messages, verification, step, checkpoint=None, mcp=None, view=None, hooks=None, delegates=None):
    """执行同一条回复里的工具调用；有调用被拒绝时返回 False。"""
    advertised = set(view.selected) if view and view.deferred else None
    denied = False
    for call in calls:
        name = call["function"]["name"]
        args = call["function"]["arguments"]
        ui.tool_start(step, name, args)
        cancelled = denied
        if cancelled:
            result = {"returncode": 1, "output": "本批调用已取消", "denied": True}
        elif hooks and (reason := hooks.check({**call, "workspace": workspace})):
            result = {"returncode": 1, "output": reason, "denied": True}
        elif delegates and name in delegates:
            result = delegates[name](args)
        elif name == "Recall":
            try:
                result = recall(messages, **json.loads(args))
            except (TypeError, ValueError) as exc:
                result = {"returncode": 1, "output": str(exc)}
        elif view and view.deferred and name == "SearchMCP":
            result = view.search(args)
        elif mcp and name in mcp.names and advertised is not None and name not in advertised:
            result = {"returncode": 1, "output": "请先用 SearchMCP 加载这个工具，再于下一轮调用。"}
        elif mcp and name in mcp.names:
            # MCP 分支必须排在 workspace 之前：未知名字进 workspace.dispatch 会被当成
            # 未知工具返回错误。mcp 可能为 None，所以先判 mcp 再判 names。
            # 这一路不改本地文件，verification.record 不会置 needs_test。
            result = mcp.dispatch(name, args)
        else:
            result = workspace.dispatch(name, args)
        denied = bool(result.get("denied") or result.get("cancelled"))
        ui.tool_result(name, result, cancelled)
        verification.record(name, result)
        messages.append({
            "role": "tool", "tool_call_id": call["id"],
            "content": json.dumps(result, ensure_ascii=False),
        })
        if checkpoint is not None:
            checkpoint(messages, verification.needs_test)
        if hooks:
            status = "cancelled" if cancelled or result.get("cancelled") else "denied" if denied else "error" if result["returncode"] else "ok"
            hooks.emit("PostToolUse", tool=name, call_id=call["id"], status=status, returncode=result["returncode"])
    return not denied
