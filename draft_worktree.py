"""Delegate an edit to a separate Git checkout and hand back its tested diff."""
import json
import subprocess
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path

from httpx import TransportError
from openai import APIError

import terminal_ui as ui
from agent_hooks import Hooks
from agent_tools import Workspace, tools
from context_window import RECALL, TEST_REMINDER, build_window
from execution import Verification, execute_batch

DRAFT = {"type": "function", "function": {
    "name": "DraftChange", "description": "独立试做一项代码修改。在 Git HEAD 的新工作树里编辑并验收，返回路径和差异，保留草稿供审阅。",
    "parameters": {"type": "object", "properties": {"task": {"type": "string"}},
                   "required": ["task"], "additionalProperties": False},
}}
SCHEMAS = [*(t for t in tools if t["function"]["name"] != "Bash"), RECALL]
ALLOWED = {tool["function"]["name"] for tool in SCHEMAS}
INSTRUCTIONS = """你在独立的 Git 工作树中负责一项修改。先查看相关代码，再用 EditFile 或 WriteFile 实现任务。
完成全部修改后用 run_tests 验收，失败则结合输出继续修复。测试通过后直接回答。运行时会自动提供工作树路径和 Git 差异。"""


def git(root, *args, limit=8192):
    with tempfile.TemporaryFile() as output:
        result = subprocess.run(["git", "--literal-pathspecs", "-C", str(root), *args],
                                stdout=output, stderr=subprocess.PIPE, timeout=60)
        if result.returncode:
            raise ValueError(result.stderr.decode(errors="replace").strip() or "Git 操作失败")
        output.seek(0)
        raw = output.read(limit + 1)
    text = raw[:limit].decode(errors="replace").rstrip("\n")
    return text + "\n…（完整差异见工作树）" if len(raw) > limit else text


def restrict(call):
    name = call["function"]["name"]
    if name not in ALLOWED:
        return f"草稿助手无权使用 {name}"


@dataclass
class DraftVerification(Verification):
    changed: bool = False

    def record(self, name, result):
        super().record(name, result)
        if name in ("WriteFile", "EditFile") and result["returncode"] == 0:
            self.changed = True
        if name == "run_tests" and result["returncode"]:
            self.needs_test = True


def edit_draft(task, workspace, respond, budget, hooks):
    history = [{"role": "system", "content": INSTRUCTIONS}, {"role": "user", "content": task}]
    state = DraftVerification()
    scoped = Hooks(before_tool=(restrict, *hooks.before_tool), observers=hooks.observers)
    for step in range(1, 9):
        window = build_window(history, SCHEMAS, budget, state.needs_test)
        reply = respond(window.messages, SCHEMAS)
        history.append(reply)
        calls = reply.get("tool_calls")
        if not calls:
            if not state.changed:
                return {"returncode": 1, "output": "助手没有完成编辑。"}
            history.append({"role": "user", "content": TEST_REMINDER})
            continue
        allowed = execute_batch(calls, workspace, history, state, step, hooks=scoped)
        for call, message in zip(calls, history[-len(calls):]):
            fn = call["function"]
            result = json.loads(message["content"])
            if fn["name"] == "WriteFile" and result["returncode"] == 0:
                # Include newly created files in git diff without staging their contents.
                git(workspace.root, "add", "-N", "-f", "--", json.loads(fn["arguments"])["path"])
        if not allowed:
            return {"returncode": 1, "output": "工具调用被拒绝，草稿已停止。", "denied": True}
        if state.changed and not state.needs_test:
            return {"returncode": 0, "output": "隔离工作树中的测试已通过。"}
    return {"returncode": 1, "output": "达到草稿轮数上限，尚未完成交付。"}


def draft_change(arguments, *, workspace, respond, budget, hooks):
    location = None
    try:
        args = json.loads(arguments)
        if (not isinstance(args, dict) or set(args) != {"task"} or
                not isinstance(args["task"], str) or not args["task"].strip()):
            raise ValueError("DraftChange 需要非空的 task")
        root = Path(git(workspace.root, "rev-parse", "--show-toplevel")).resolve()
        base = git(root, "rev-parse", "--verify", "HEAD^{commit}")
        folder = Path.home().resolve() / ".local/share/handwrite-agent/worktrees"
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        tree = folder / uuid.uuid4().hex
        git(root, "worktree", "add", "--detach", str(tree), base)
        location = f"工作树 {tree}\n基准 {base}"
        ui.status("隔离草稿", location + "\n基于已提交版本，主目录的未提交修改不会带入。")
        child_root = tree / workspace.root.relative_to(root)
        child = Workspace(child_root, None if workspace.default_tests else workspace.test_command, workspace.command_timeout)
        result = edit_draft(args["task"], child, respond, budget, hooks or Hooks())
        diff = git(tree, "diff", "--no-ext-diff", "--no-color", "--no-textconv", "HEAD", "--")
        if not diff and result["returncode"] == 0:
            result = {"returncode": 1, "output": "测试通过，但工作树没有可交付的差异。"}
        result["output"] += "\n" + location + "\n" + (diff or "当前没有文件差异。")
        return result
    except KeyboardInterrupt:
        return {"returncode": 1, "denied": True, "output": "草稿已中断。" + ("\n" + location if location else "")}
    except (OSError, ValueError, APIError, TransportError, subprocess.TimeoutExpired) as exc:
        return {"returncode": 1, "output": f"草稿未完成：{exc}" + ("\n" + location if location else "")}
