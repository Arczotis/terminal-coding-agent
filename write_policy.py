"""Path rules for the built-in file writing tools, applied by PreToolUse."""
import json
from pathlib import Path, PurePosixPath

from agent_tools import confirm
import terminal_ui as ui


ACTIONS = ("deny", "ask", "allow")


class WritePolicy:
    def __init__(self, workspace, default, patterns):
        self.workspace = workspace
        self.default = default
        self.patterns = patterns

    @classmethod
    def load(cls, filename, workspace):
        config = json.loads(Path(filename).read_text(encoding="utf-8"))
        if not isinstance(config, dict) or set(config) - {"default", *ACTIONS}:
            raise ValueError("写入规则仅支持 default、deny、ask、allow")
        default = config.get("default", "ask")
        if default not in ACTIONS:
            raise ValueError("default 应为 deny、ask 或 allow")
        patterns = {}
        for action in ACTIONS:
            group = config.get(action, [])
            if not isinstance(group, list):
                raise ValueError(f"{action} 需要路径模式列表")
            for item in group:
                if (not isinstance(item, str) or not item.strip() or
                        PurePosixPath(item).is_absolute() or ".." in PurePosixPath(item).parts):
                    raise ValueError(f"{action} 需要工作区相对路径模式")
            patterns[action] = group
        return cls(workspace, default, patterns)

    def decide(self, relative_path):
        for action in ACTIONS:
            for pattern in self.patterns[action]:
                if relative_path.full_match(pattern, case_sensitive=False):
                    return action, pattern
        return self.default, "default"

    def check(self, call):
        fn = call["function"]
        if fn["name"] not in {"EditFile", "WriteFile"}:
            return None
        workspace = call.get("workspace", self.workspace)
        try:
            args = json.loads(fn["arguments"])
            target = workspace.path(args["path"])
        except (KeyError, TypeError, ValueError, OSError) as exc:
            return f"无法核对写入路径：{exc}"
        path = target.relative_to(workspace.root)
        action, matched = self.decide(path)
        detail = f"{fn['name']} {str(path)!r} 命中 {matched!r}"
        tone = "success" if action == "allow" else "warning" if action == "ask" else "danger"
        ui.status("写入权限", f"{action} {detail}", tone=tone)
        if action == "deny":
            return f"写入规则拒绝：{detail}"
        if action == "ask" and not confirm(f"{fn['name']} {fn['arguments']}", workspace.root):
            return f"用户拒绝本次写入：{detail}"
        return None
