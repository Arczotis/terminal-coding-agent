"""Resolve terminal input before it enters the agent loop."""
import re
from dataclasses import dataclass
from typing import Callable

from terminal_ui import help_menu, status


EXIT = object()
COMMAND = re.compile(r"/[\w-]+")


@dataclass
class Builtin:
    usage: str
    handler: Callable
    takes_args: bool = False


class Commands:
    def __init__(self, workspace, builtins):
        self.workspace = workspace
        self.builtins = dict(builtins)
        self.builtins["help"] = Builtin("/help 查看可用命令", self.help)
        self.builtins["exit"] = Builtin("/exit 结束会话", lambda _: EXIT)
        self.templates = {}
        for path in sorted(workspace.root.glob("commands/*.md")):
            name = path.stem
            if name in self.builtins or not COMMAND.fullmatch("/" + name):
                continue
            relative = path.relative_to(workspace.root)
            try:
                if workspace.path(relative).is_file():
                    self.templates[name] = relative
            except ValueError as exc:
                status("命令", f"跳过 {relative}：{exc}", tone="warning")

    def help(self, _):
        help_menu(self.builtins, self.templates)

    def resolve(self, line):
        parts = line.split(maxsplit=1)
        if not parts or not COMMAND.fullmatch(parts[0]):
            return line
        name = parts[0][1:]
        args = parts[1] if len(parts) == 2 else ""
        if name in self.builtins:
            entry = self.builtins[name]
            if args and not entry.takes_args:
                raise ValueError(f"用法：{entry.usage}")
            return entry.handler(args)
        if name not in self.templates:
            raise ValueError(f"未知命令 /{name}，可用 /help 查看")
        template = self.workspace.read_file(self.templates[name]).strip()
        if not template:
            raise ValueError(f"命令 /{name} 的模板为空")
        if "$ARGUMENTS" in template:
            if not args:
                raise ValueError(f"用法：/{name} <参数>")
            return template.replace("$ARGUMENTS", args)
        return (template + "\n\n" + args).rstrip()
