"""Explicit preferences shared across terminal sessions."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path


HELP = "/memory 查看；/memory set user|project 名称 内容；/memory forget user|project 名称"
LIMIT_BYTES = 900  # Bound the prompt space occupied by each scope.


class Memory:
    def __init__(self, workspace, database=None):
        self.project = str(Path(workspace).resolve())
        self.database = database or Path.home() / ".local/share/handwrite-agent/memory.sqlite3"
        self.database.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS preferences (
                scope TEXT, name TEXT, value TEXT NOT NULL, PRIMARY KEY (scope, name))""")

    def entries(self):
        with closing(sqlite3.connect(self.database)) as db:
            rows = db.execute(
                "SELECT scope, name, value FROM preferences WHERE scope IN (?, ?) ORDER BY name",
                ("user", self.project),
            ).fetchall()
        entries = {"user": {}, "project": {}}
        for scope, name, value in rows:
            entries["user" if scope == "user" else "project"][name] = value
        return entries

    def command(self, task):
        parts = task.split(maxsplit=4)
        if len(parts) == 1:
            for scope, values in self.entries().items():
                print(f"[{scope}]")
                for name, value in values.items():
                    print(f"  {name} = {value}")
                if not values:
                    print("  （空）")
            return
        if (len(parts) < 4 or parts[2] not in ("user", "project")
                or (parts[1], len(parts)) not in {("set", 5), ("forget", 4)}):
            raise ValueError(HELP)
        action, scope, name = parts[1:4]
        scope_id = "user" if scope == "user" else self.project
        with closing(sqlite3.connect(self.database)) as db, db:
            if action == "forget":
                result = db.execute("DELETE FROM preferences WHERE scope=? AND name=?", (scope_id, name))
                print("已删除。" if result.rowcount else "未找到该条记忆。")
                return
            db.execute("INSERT OR REPLACE INTO preferences VALUES (?, ?, ?)", (scope_id, name, parts[4]))
            stored = dict(db.execute("SELECT name, value FROM preferences WHERE scope=?", (scope_id,)))
            if len(json.dumps(stored, ensure_ascii=False).encode()) > LIMIT_BYTES:
                raise ValueError("这一组记忆超过容量，请缩短内容或先删除旧条目。")
        print(f"已保存 [{scope}] {name}。")

    def prompt(self):
        entries = self.entries()
        if not any(entries.values()):
            return ""
        return ("以下是用户保存的长期偏好。当前任务的明确要求优先，同名偏好以 project 为准。\n"
                + json.dumps(entries, ensure_ascii=False))


def request_history(messages, memory_text):
    """Attach memory to the request only, preserving transcript and Recall numbers."""
    if not memory_text:
        return messages
    system = messages[0]
    return [{**system, "content": system["content"] + "\n\n" + memory_text}, *messages[1:]]
