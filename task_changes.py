"""Keep the latest task's edits alongside the session, independent of Git."""
import difflib
import os
import stat
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path


def current_text(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"{path.name} 已不再是普通文件")
    return path.read_bytes().decode("utf-8")


@dataclass
class TaskChanges:
    task: str = ""
    active: bool = False
    # Contiguous edits share a before/after pair. Intervening external edits
    # create a separate pair so /diff never attributes them to the agent.
    files: dict = field(default_factory=dict)
    pending: dict | None = None
    uncertain: list = field(default_factory=list)
    undoing: bool = False
    start_index: int = 0

    @contextmanager
    def edit(self, name, before, after, save):
        self.pending = {"name": name, "before": before, "after": after}
        save()
        try:
            yield
        except FileExistsError:
            self.pending = None
            raise
        else:
            self.record(name, before, after)
            self.pending = None

    def record(self, name, before, after):
        edits = self.files.setdefault(name, [])
        if edits and edits[-1][1] == before:
            edits[-1][1] = after
        else:
            edits.append([before, after])
        if edits[-1][0] == edits[-1][1]:
            edits.pop()
        if not edits:
            del self.files[name]

    def recover_edit(self, workspace):
        if self.pending is None:
            return
        name, before, after = (self.pending[k] for k in ("name", "before", "after"))
        try:
            actual = current_text(workspace.path(name))
            if before is not None and actual == after:
                self.record(name, before, after)
            elif actual != before:
                # After an interrupted exclusive create, another writer could own this file.
                self.uncertain.append(name)
        except (ValueError, OSError):
            self.uncertain.append(name)
        self.pending = None

    def diff(self):
        lines = []
        for name, edits in self.files.items():
            for before, after in edits:
                old = "/dev/null" if before is None else "a/" + name
                patch = difflib.unified_diff((before or "").splitlines(True), after.splitlines(True),
                                             fromfile=old, tofile="b/" + name)
                if before is None and not after:
                    lines.append(f"新建空文件 {name}")
                for line in patch:
                    lines.append(line.rstrip("\n"))
                    if not line.endswith("\n"):
                        lines.append(r"\ No newline at end of file")
        if not lines:
            lines.append("本次任务没有可展示的编辑。")
        if self.uncertain:
            lines.append("中断时内容未能确认，请核对：" + "、".join(self.uncertain))
        lines.append("此记录仅含 EditFile 和 WriteFile。命令、测试及外部工具的改动请另行核对。")
        return "\n".join(lines)

    def undo(self, workspace, save):
        conflicts = list(self.uncertain)
        targets = []
        for name, edits in self.files.items():
            before, after = edits[0]
            try:
                path = workspace.path(name)
                actual = current_text(path)
            except (ValueError, OSError):
                conflicts.append(name)
                continue
            if len(edits) > 1:
                conflicts.append(name)
            elif self.undoing and actual == before:
                continue
            elif actual != after:
                conflicts.append(name)
            else:
                targets.append((path, before, after))
        if conflicts:
            raise ValueError("撤回遇到冲突，请核对：" + "、".join(conflicts))
        if not self.files:
            raise ValueError("本次任务没有可撤回的编辑。命令、测试及外部工具的改动请另行核对。")
        self.undoing = True
        save()
        for path, before, after in targets:
            if current_text(workspace.path(path.relative_to(workspace.root))) != after:
                raise ValueError(f"文件在撤回期间有变动，请核对 {path.name}")
            if before is None:
                path.unlink()
            else:
                with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
                    try:
                        temp.write(before.encode())
                        temp.flush()
                        os.fchmod(temp.fileno(), stat.S_IMODE(path.stat().st_mode))
                        os.fsync(temp.fileno())
                        os.replace(temp.name, path)
                    finally:
                        Path(temp.name).unlink(missing_ok=True)
        names = list(self.files)
        self.files.clear()
        self.undoing = False
        self.active = False
        return names
