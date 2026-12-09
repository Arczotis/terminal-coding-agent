import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_tools import Workspace
from main import chat
from sessions import Session


class OverviewTests(unittest.TestCase):
    def test_new_cli_reads_with_sub_model_and_restored_cli_reuses_only_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = Workspace(root)
            (root / "README.md").write_text("sample-only-in-the-child")
            read = {"role": "assistant", "tool_calls": [{"id": "r", "type": "function", "function": {
                "name": "ReadFile", "arguments": '{"path":"README.md"}'}}]}
            with Session.open(ws.root, ws.test_command, directory=root / "sessions") as session, \
                 patch("main.Memory") as memory, patch("builtins.input", side_effect=["项目用途？", "/exit"]), \
                 patch("main.stream_reply", side_effect=[read, {"role": "assistant", "content": "用途见 README.md"},
                                                        {"role": "assistant", "content": "这是演示项目"}]) as send:
                memory.return_value.prompt.return_value = ""
                chat(object(), ws, session, False, sub_model="reader", model="planner")
                self.assertEqual([c.kwargs["model"] for c in send.call_args_list], ["reader", "reader", "planner"])
                self.assertIn("sample-only-in-the-child", str(send.call_args_list[1].args[1]))
                parent = send.call_args_list[-1].args[1]
                self.assertIn("用途见 README.md", str(parent))
                self.assertNotIn("sample-only-in-the-child", str(parent))
                saved = json.loads(session.path.read_text())["messages"]
                self.assertNotIn("sample-only-in-the-child", str(saved))
                self.assertIn("用途见 README.md", saved[1]["content"])
            with Session.open(ws.root, ws.test_command, session.id, root / "sessions") as resumed, \
                 patch("main.Memory") as memory, patch("builtins.input", return_value="/exit"), patch("main.stream_reply") as send:
                memory.return_value.prompt.return_value = ""
                chat(object(), ws, resumed, True)
                send.assert_not_called()

    def test_local_inputs_leave_overview_pending_until_resumed_first_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(tmp)
            directory = ws.root / "sessions"
            with patch("main.Memory") as memory, patch("main.repository_overview", return_value="导览") as overview, \
                 patch("main.stream_reply", return_value={"role": "assistant", "content": "答复"}) as send:
                memory.return_value.prompt.return_value = ""
                with Session.open(ws.root, ws.test_command, directory=directory) as session, \
                     patch("builtins.input", side_effect=["", "/help", "/exit"]):
                    chat(object(), ws, session, False)
                    overview.assert_not_called()
                    send.assert_not_called()
                with Session.open(ws.root, ws.test_command, session.id, directory) as resumed, \
                     patch("builtins.input", side_effect=["问题一", "问题二", "/exit"]):
                    chat(object(), ws, resumed, True)
                    overview.assert_called_once()
                    self.assertEqual(send.call_count, 2)
                    self.assertEqual(send.call_args_list[0].args[1][-1]["content"], "问题一")

    def test_skipping_startup_still_accepts_a_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(tmp)
            with Session.open(ws.root, ws.test_command, directory=ws.root / "sessions") as session, \
                 patch("main.Memory") as memory, patch("builtins.input", side_effect=["你好", "/exit"]), \
                 patch("main.stream_reply", side_effect=[KeyboardInterrupt(), {"role": "assistant", "content": "你好"}]):
                memory.return_value.prompt.return_value = ""
                chat(object(), ws, session, False)
                messages = json.loads(session.path.read_text())["messages"]
                self.assertEqual([m["role"] for m in messages], ["system", "user", "assistant"])
