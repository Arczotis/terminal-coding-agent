import json
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path, PurePosixPath
from contextlib import nullcontext

from terminal_ui import approval, status


SPECS = {
    "Glob": ("按相对路径模式查找文件，如 **/*.py", ("pattern",)),
    "Grep": ("按字面文本搜索仓库，返回路径、行号和片段", ("text",)),
    "ReadFile": ("读取工作区内的 UTF-8 文件", ("path",)),
    "WriteFile": ("创建新文件，已有文件请用 EditFile", ("path", "content")),
    "EditFile": ("替换文件中唯一匹配的一段原文", ("path", "old", "new")),
    "Bash": ("在仓库根目录运行命令，需要用户确认", ("command",)),
    "run_tests": ("运行用户配置的验收测试，需要用户确认", ()),
}
OPTIONAL = {
    "ReadFile": {
        "start_line": {"type": "integer", "minimum": 1, "description": "首行，行号从1起"},
        "end_line": {"type": "integer", "minimum": 1, "description": "末行，含该行"},
    },
    "Grep": {"pattern": {"type": "string", "description": "仅搜匹配此工作区 glob 的文件"}},
}
tools = [
    {"type": "function", "function": {"name": name, "description": desc, "parameters": {
        "type": "object", "properties": {**{k: {"type": "string"} for k in keys}, **OPTIONAL.get(name, {})},
        "required": list(keys), "additionalProperties": False,
    }}}
    for name, (desc, keys) in SPECS.items()
]
SKIP = {"__pycache__", "node_modules", "venv"}
LIMIT = 1_000_000
DEFAULT_COMMAND_TIMEOUT = 600


def excluded(name):
    return (name.startswith(".") or name in SKIP or
            name.lower().endswith((".pem", ".key", ".p12", ".pfx")))


def confirm(command, root):
    approval(command, root)
    try:
        return input().strip().lower() == "y"
    except (EOFError, KeyboardInterrupt):
        return False


class Workspace:
    def __init__(self, root, test_command=None, command_timeout=DEFAULT_COMMAND_TIMEOUT):
        if command_timeout <= 0:
            raise ValueError("命令时限必须大于零")
        self.command_timeout = command_timeout
        self.track_edit = None
        self.root = Path(root).resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError("工作区必须是目录")
        self.default_tests = test_command is None
        self.test_command = test_command or shlex.join([sys.executable, "-m", "unittest", "discover", "-v"])

        self.handlers = {
            "Glob": self.glob, "Grep": self.grep,
            "ReadFile": self.read_file, "WriteFile": self.write_file,
            "EditFile": self.edit_file, "Bash": self.shell, "run_tests": self.run_tests,
        }

    def path(self, raw):
        rel = Path(raw)
        if not rel.parts or rel.is_absolute() or ".." in rel.parts or any(excluded(p) for p in rel.parts):
            raise ValueError("请选择工作区内可访问的相对路径")
        dest = self.root / rel
        if dest.resolve() != dest:
            raise ValueError("不支持通过符号链接访问文件")
        return dest

    def files(self):
        for folder, dirs, names in os.walk(self.root):
            dirs[:] = sorted(d for d in dirs if not excluded(d) and not (Path(folder) / d).is_symlink())
            for name in sorted(names):
                path = Path(folder) / name
                if not excluded(name) and not path.is_symlink() and path.is_file():
                    yield path

    def glob(self, pattern):
        if not pattern:
            raise ValueError("搜索条件不能为空")
        matches = (p.relative_to(self.root).as_posix() for p in self.files()
                   if PurePosixPath(p.relative_to(self.root)).full_match(pattern))
        return search_results(matches)

    def grep(self, text, pattern=None):
        if not text:
            raise ValueError("搜索条件不能为空")
        return search_results(self.matching_lines(text, pattern))

    def matching_lines(self, text, pattern=None):
        for path in self.files():
            if pattern is not None and not PurePosixPath(path.relative_to(self.root)).full_match(pattern):
                continue
            if path.stat().st_size > LIMIT:
                continue
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except UnicodeDecodeError:
                continue
            for number, line in enumerate(lines, 1):
                if text in line:
                    yield f"{path.relative_to(self.root)}:{number}: {line[:300]}"

    def read_file(self, path, start_line=None, end_line=None):
        target = self.path(path)
        if not target.is_file() or target.stat().st_size > LIMIT:
            raise ValueError("只支持读取和编辑 1 MB 以内的普通文件")
        text = target.read_bytes().decode("utf-8")
        if start_line is None and end_line is None:
            return text
        first = start_line if start_line is not None else 1
        if first < 1 or (end_line is not None and end_line < first):
            raise ValueError("行号须从 1 开始，末行不能小于首行")
        lines = text.splitlines(keepends=True)
        if first > len(lines):
            raise ValueError(f"文件共 {len(lines)} 行，首行超出范围")
        return "".join(lines[first - 1:end_line])

    def write_file(self, path, content):
        target = self.path(path)
        if target.exists():
            raise FileExistsError(f"文件已存在：{path}")
        target.parent.mkdir(parents=True, exist_ok=True)
        journal = self.track_edit(target, None, content) if self.track_edit else nullcontext()
        with journal, target.open("x", encoding="utf-8") as file:
            file.write(content)
        return "已创建文件"

    def edit_file(self, path, old, new):
        source = self.read_file(path)
        if not old or old == new or source.count(old) != 1:
            raise ValueError("旧文本必须唯一且更改前后应不同")
        target = self.path(path)
        edited = source.replace(old, new, 1)
        journal = self.track_edit(target, source, edited) if self.track_edit else nullcontext()
        with journal:
            target.write_bytes(edited.encode("utf-8"))
        return "已修改文件"

    def run_tests(self):
        result = self.shell(self.test_command, fresh_python_cache=self.default_tests)
        if (self.default_tests and result["returncode"] == 0
                and not re.search(r"^Ran [1-9]\d* tests? in ", result["output"], re.M)):
            return {"returncode": 1, "output": "没有检测到已运行的 unittest 用例。请检查测试入口。"}
        return result

    def shell(self, command, *, fresh_python_cache=False):
        if not confirm(command, self.root):
            return {"returncode": 1, "output": "用户未允许执行，请停止该操作", "denied": True}
        env = {k: os.environ[k] for k in ("HOME", "PATH", "LANG", "TMPDIR") if k in os.environ}
        with tempfile.TemporaryDirectory() as cache, tempfile.TemporaryFile() as log:
            if fresh_python_cache:
                env["PYTHONPYCACHEPREFIX"] = cache
            proc = subprocess.Popen(["/bin/bash", "-c", command], cwd=self.root, env=env,
                                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                    start_new_session=True)
            started = time.monotonic()
            deadline = started + self.command_timeout
            last_update = started
            shown = 0
            stopped = ""
            cancelled = False
            try:
                while proc.poll() is None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        stopped = f"命令超过 {self.command_timeout} 秒，已终止"
                        break
                    try:
                        proc.wait(timeout=min(1, remaining))
                    except subprocess.TimeoutExpired:
                        size = os.fstat(log.fileno()).st_size
                        now = time.monotonic()
                        if size > shown:
                            start = max(shown, size - 2000)
                            chunk = os.pread(log.fileno(), size - start, start)
                            status("命令输出", chunk.decode(errors="replace").rstrip())
                            shown = size
                            last_update = now
                        elif now - last_update >= 15:
                            status("命令运行中", f"已用 {int(now - started)} 秒 · Ctrl+C 取消")
                            last_update = now
            except KeyboardInterrupt:
                cancelled = True
                stopped = "用户已取消命令"
            finally:
                if stopped or proc.poll() is None:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    proc.wait()
            size = os.fstat(log.fileno()).st_size
            output = os.pread(log.fileno(), 16000, max(0, size - 16000)).decode(errors="replace")
        if size > 16000:
            output = "[仅保留末尾输出]\n" + output
        if stopped:
            return {"returncode": 1, "output": stopped + "\n" + output, "cancelled": cancelled}
        return {"returncode": proc.returncode, "output": output}

    def dispatch(self, name, arguments):
        try:
            args = json.loads(arguments)
            keys = SPECS[name][1]
            options = OPTIONAL.get(name, {})
            if not isinstance(args, dict) or set(keys) - args.keys() or args.keys() - keys - options.keys():
                raise ValueError(f"{name} 必需参数 {keys}，可选参数 {tuple(options)}")
            for key in args.keys() & options.keys():
                expected = int if options[key]["type"] == "integer" else str
                if type(args[key]) is not expected:
                    raise ValueError(f"{key} 需要 {options[key]['type']}")
            if not all(isinstance(args[key], str) for key in keys):
                raise ValueError(f"{name} 需要字符串参数 {keys}")
            result = self.handlers[name](**args)
            if isinstance(result, str):
                output = result[:16000] + ("\n[输出已截断]" if len(result) > 16000 else "")
                return {"returncode": 0, "output": output}
            return result
        except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
            return {"returncode": 1, "output": str(exc)}



def search_results(matches):
    hits = []
    for match in matches:
        hits.append(match)
        if len(hits) == 100:
            hits.append("已达 100 条上限，请缩小范围")
            break
    return "\n".join(hits) or "没有匹配项"
