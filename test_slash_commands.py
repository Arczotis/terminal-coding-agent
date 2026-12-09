import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_tools import Workspace
from main import chat
from sessions import Session
from slash_commands import Commands, EXIT


class SlashCommandTests(unittest.TestCase):
    def test_templates_and_local_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "commands"
            folder.mkdir()
            (folder / "explain.md").write_text("解释 $ARGUMENTS")
            (folder / "summary.md").write_text("总结")
            (folder / "exit.md").write_text("不应覆盖内置命令")
            commands = Commands(Workspace(root), {})
            self.assertIs(commands.resolve("/exit"), EXIT)
            self.assertEqual(commands.resolve("/explain lib/my file.py"), "解释 lib/my file.py")
            self.assertEqual(commands.resolve("/summary 细节"), "总结\n\n细节")
            self.assertEqual(commands.resolve("/tmp/a.py 如何运行"), "/tmp/a.py 如何运行")
            for line in ("/explain", "/missing", "/exit extra"):
                with self.assertRaises(ValueError):
                    commands.resolve(line)

    def test_plain_task_offers_delegation_without_command_templates(self):
        task = "长期记忆和会话恢复分别怎么实现？"
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(tmp)
            with Session.open(ws.root, ws.test_command, directory=ws.root / "sessions") as session, \
                 patch("main.Memory") as memory, \
                 patch("builtins.input", side_effect=[task, "/exit"]), \
                 patch("main.stream_reply", return_value={"role": "assistant", "content": "完成"}) as reply:
                memory.return_value.prompt.return_value = ""
                chat(None, ws, session, resume=False, read_only=True)
                _, messages, schemas = reply.call_args.args
                self.assertEqual(messages[-1]["content"], task)
                names = {schema["function"]["name"] for schema in schemas}
                self.assertIn("Explore", names)
                self.assertIn("ReadFile", names)
                self.assertNotIn("Bash", names)

    def test_only_expanded_task_enters_session_and_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "commands"
            folder.mkdir()
            (folder / "review.md").write_text("检查 $ARGUMENTS")
            ws = Workspace(root)
            with Session.open(ws.root, ws.test_command, directory=root / "sessions") as session, \
                 patch("main.Memory") as memory, \
                 patch("builtins.input", side_effect=["/help", "/context", "/unknown", "/review a.py", "/exit"]), \
                 patch("main.stream_reply", return_value={"role": "assistant", "content": "完成"}) as reply:
                memory.return_value.prompt.return_value = ""
                chat(None, ws, session, resume=False)
                reply.assert_called_once()
                self.assertEqual(reply.call_args.args[1][-1]["content"], "检查 a.py")
                history = json.loads(session.path.read_text())["messages"]
                self.assertEqual([m["content"] for m in history if m["role"] == "user"], ["检查 a.py"])
