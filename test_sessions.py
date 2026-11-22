import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_tools import Workspace
from main import Verification, run_turn
from sessions import Session


class SessionTests(unittest.TestCase):
    def test_interrupt_after_edit_before_result_checkpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "sessions"
            ws = Workspace(root)
            source = root / "demo.py"
            source.write_text("old")
            calls = [
                {"id": "read", "function": {"name": "ReadFile", "arguments": '{"path":"demo.py"}'}},
                {"id": "edit", "function": {"name": "EditFile", "arguments": '{"path":"demo.py","old":"old","new":"new"}'}},
                {"id": "later", "function": {"name": "WriteFile", "arguments": '{"path":"later","content":"skipped"}'}},
            ]
            with Session.open(root, ws.test_command, directory=folder) as session:
                def interrupted_save(messages, needs_test):
                    if messages[-1].get("tool_call_id") == "edit":
                        raise KeyboardInterrupt
                    session.save(messages, needs_test)

                with patch("main.stream_reply", return_value={"role": "assistant", "tool_calls": calls}):
                    with self.assertRaises(KeyboardInterrupt):
                        run_turn(None, [], Verification(), ws, interrupted_save)
            with Session.open(root, ws.test_command, session.id, folder) as resumed:
                messages, needs_test, interrupted = resumed.restore()
                self.assertTrue(needs_test and interrupted)
                self.assertEqual([m["tool_call_id"] for m in messages[1:]], ["read", "edit", "later"])
                self.assertEqual(json.loads(messages[1]["content"])["output"], "old")
                self.assertIn("结果未保存", messages[2]["content"])
                self.assertIn("未执行", messages[3]["content"])
                self.assertEqual(source.read_text(), "new")
                self.assertFalse((root / "later").exists())
                self.assertEqual(resumed.restore(), (messages, True, False))

    def test_lock_and_workspace_binding(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with Session.open(root, "tests", directory=root) as session:
                session.save([{"role": "user", "content": "task"}], False)
                with self.assertRaisesRegex(ValueError, "另一个终端"):
                    with Session.open(root, "tests", session.id, root):
                        self.fail("session lock missed")
            with Session.open(root / "other", "tests", session.id, root) as resumed:
                with self.assertRaisesRegex(ValueError, "工作区"):
                    resumed.restore()
