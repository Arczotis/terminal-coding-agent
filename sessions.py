"""Local checkpoints for the terminal agent (macOS/Linux)."""
import fcntl
import json
import os
import re
import tempfile
import uuid
from dataclasses import asdict

from task_changes import TaskChanges
from compaction import Summary
from contextlib import contextmanager
from pathlib import Path


class Session:
    def __init__(self, directory, session_id, workspace, test_command):
        self.summary = Summary()
        self.changes = TaskChanges()
        self.id = session_id
        self.path = directory / f"{session_id}.json"
        self.workspace = str(workspace)
        self.test_command = test_command

    @classmethod
    @contextmanager
    def open(cls, workspace, test_command, resume=None, directory=None):
        folder = directory or Path.home() / ".local/share/handwrite-agent/sessions"
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        session_id = uuid.uuid4().hex if resume is None else resume
        if not re.fullmatch(r"[0-9a-f]{32}", session_id):
            raise ValueError("会话 ID 应为启动时显示的 32 位编号")
        session = cls(folder, session_id, workspace, test_command)
        if resume is not None and not session.path.is_file():
            raise ValueError("找不到该会话")
        with session.path.with_suffix(".lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError("这个会话正在另一个终端运行") from exc
            yield session

    def save(self, messages, needs_test):
        data = {"version": 1, "workspace": self.workspace, "test_command": self.test_command,
                "messages": messages, "needs_test": needs_test, "summary": asdict(self.summary),
                "changes": asdict(self.changes)}
        with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as tmp:
            try:
                tmp.write(json.dumps(data, ensure_ascii=False).encode())
                tmp.flush()
                os.fsync(tmp.fileno())
                os.replace(tmp.name, self.path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)

    def restore(self):
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if data["version"] != 1 or data["workspace"] != self.workspace or data["test_command"] != self.test_command:
            raise ValueError("请用创建会话时的工作区和测试命令恢复")
        self.summary = Summary(**data.get("summary", {}))
        self.changes = TaskChanges(**data.get("changes", {}))
        messages = data["messages"]
        needs_test = data["needs_test"]
        # Only the last tool-call batch can be incomplete.
        answered = set()
        interrupted = False
        for message in reversed(messages.copy()):
            if message["role"] == "tool":
                answered.add(message["tool_call_id"])
                continue
            for call in message.get("tool_calls", []):
                if call["id"] in answered:
                    continue
                name = call["function"]["name"]
                if not interrupted and name in {"WriteFile", "EditFile", "Bash", "run_tests"}:
                    needs_test = True
                detail = ("中断时结果未保存；请先检查工作区再决定下一步。"
                          if not interrupted else "同批后续调用未执行。")
                messages.append({"role": "tool", "tool_call_id": call["id"],
                                 "content": json.dumps({"returncode": 1, "output": detail}, ensure_ascii=False)})
                interrupted = True
            break
        if interrupted:
            self.save(messages, needs_test)
        return messages, needs_test, interrupted
