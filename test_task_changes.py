import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_tools import Workspace
from main import chat
from sessions import Session
from task_changes import TaskChanges


def reply(name, number, **args):
    return {"role": "assistant", "tool_calls": [{"id": str(number), "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)}}]}


class TaskChangeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Workspace(tmp.name, "true")
        self.root = self.ws.root
        self.folder = self.root / "sessions"

    def interact(self, inputs, replies=(), session_id=None, **options):
        with Session.open(self.root, self.ws.test_command, session_id, self.folder) as session, \
             patch("main.Memory") as memory, patch("main.ui.prompt", side_effect=inputs), \
             patch("main.stream_reply", side_effect=replies), patch("agent_tools.confirm", return_value=True):
            memory.return_value.prompt.return_value = ""
            chat(None, self.ws, session, session_id is not None, **options)
            return session

    def test_resume_diff_and_undo_scoped_to_original_task(self):
        def git(*args):
            return subprocess.check_output(["git", "-C", self.root, *args])

        git("init", "-q")
        source = self.root / "x"
        source.write_bytes(b"staged\r\n")
        git("add", "x")
        staged = git("show", ":x")
        original = b"staged\r\nmy unfinished work\r\n"
        source.write_bytes(original)
        first = self.interact(["修正 x", "/exit"], [reply("EditFile", 1, path="x", old="staged", new="first")],
                              max_rounds=1)
        self.assertTrue(first.changes.active)
        again = self.interact(["继续", "/exit"], [reply("EditFile", 2, path="./x", old="first", new="last"),
                                                reply("WriteFile", 3, path="y", content=""),
                                                reply("run_tests", 4), {"role": "assistant", "content": "完成"}],
                              first.id)
        self.assertFalse(again.changes.active)
        self.assertFalse(json.loads(again.path.read_text())["needs_test"])
        with patch("main.ui.console.print") as output:
            self.interact(["/diff", "/undo", "/exit"], session_id=first.id, read_only=True)
            self.assertTrue(any("-staged" in str(c) and "+last" in str(c) and "新建空文件 y" in str(c)
                                for c in output.call_args_list))
        self.assertTrue((self.root / "y").exists())
        final = self.interact(["/undo", "/exit"], session_id=first.id)
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(git("show", ":x"), staged)
        self.assertFalse((self.root / "y").exists())
        self.assertTrue(json.loads(final.path.read_text())["needs_test"])

    def test_conflict_never_removes_other_files(self):
        session = self.interact(["创建文件", "/exit"], [reply("WriteFile", 1, path="one", content="1"),
                                reply("WriteFile", 2, path="two", content="2")], max_rounds=2)
        (self.root / "two").write_text("my change")
        self.interact(["/undo", "/exit"], session_id=session.id)
        self.assertEqual((self.root / "one").read_text(), "1")
        self.assertEqual((self.root / "two").read_text(), "my change")

    def test_new_task_supersedes_previous_and_older_sessions_still_open(self):
        session = self.interact(["创建", "新问题", "/undo", "/exit"],
                                [reply("WriteFile", 1, path="x", content="hi"), reply("run_tests", 2),
                                 {"role": "assistant", "content": "好"}, {"role": "assistant", "content": "答复"}])
        self.assertFalse(session.changes.files)
        self.assertTrue((self.root / "x").exists())
        old = json.loads(session.path.read_text())
        del old["changes"]
        session.path.write_text(json.dumps(old))
        self.assertFalse(self.interact(["/diff", "/exit"], session_id=session.id).changes.files)

    def test_external_edit_between_agent_edits_is_not_reverted(self):
        changes = TaskChanges()
        changes.record("x", "old", "new")
        changes.record("x", "new and mine", "new and mine!")
        (self.root / "x").write_text("new and mine!")
        with self.assertRaisesRegex(ValueError, "冲突.*x"):
            changes.undo(self.ws, lambda: None)
        self.assertEqual((self.root / "x").read_text(), "new and mine!")

    def test_interrupted_create_with_unknown_owner_requires_review(self):
        changes = TaskChanges(pending={"name": "x", "before": None, "after": "content"})
        (self.root / "x").write_text("content")
        changes.recover_edit(self.ws)
        with self.assertRaisesRegex(ValueError, "冲突.*x"):
            changes.undo(self.ws, lambda: None)
        self.assertEqual((self.root / "x").read_text(), "content")

    def test_cancel_then_resume_same_task(self):
        import os
        command = f"echo ready; sleep 0.1; kill -INT {os.getpid()}; sleep 10"
        session = self.interact(["创建并测试", "/exit"], [reply("WriteFile", 1, path="x", content="one"),
                                reply("Bash", 2, command=command)])
        restored = self.interact(["继续", "/exit"], [reply("run_tests", 3), {"role": "assistant", "content": "完成"}],
                                 session_id=session.id)
        self.assertEqual(restored.changes.files, {"x": [[None, "one"]]})
        self.assertFalse(json.loads(restored.path.read_text())["needs_test"])

    def test_crash_after_edit_and_during_undo_can_be_recovered(self):
        changes = TaskChanges(pending={"name": "x", "before": "old", "after": "new"})
        (self.root / "x").write_text("new")
        changes.recover_edit(self.ws)
        changes.record("y", None, "created")
        (self.root / "y").write_text("created")
        with patch.object(Path, "unlink", autospec=True, side_effect=Path.unlink) as unlink:
            original_unlink = unlink.side_effect
            def interrupt(path, **kw):
                if path.name == "y":
                    raise KeyboardInterrupt
                return original_unlink(path, **kw)
            unlink.side_effect = interrupt
            with self.assertRaises(KeyboardInterrupt):
                changes.undo(self.ws, lambda: None)
        self.assertTrue(changes.undoing)
        self.assertEqual((self.root / "x").read_text(), "old")
        changes.undo(self.ws, lambda: None)
        self.assertFalse((self.root / "y").exists())
