import json
import signal
import tempfile
from pathlib import Path
import time
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, patch

from httpx import ReadTimeout
from agent_tools import Workspace
from sessions import Session
from main import chat, stream_reply
from model_wait import model_wait


class ModelWaitTests(unittest.TestCase):
    def test_silent_request_expires_and_restores_handler(self):
        previous = signal.getsignal(signal.SIGALRM)
        with self.assertRaisesRegex(ValueError, "停止等待"):
            with model_wait(seconds=0.05):
                time.sleep(1)
        self.assertEqual(signal.getsignal(signal.SIGALRM), previous)
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL)[0], 0)

    def test_terminal_chunk_does_not_wait_for_socket_close(self):
        part = SimpleNamespace(index=0, id="read", function=SimpleNamespace(name="ReadFile", arguments='{"path":"a"}'))
        choice = SimpleNamespace(delta=SimpleNamespace(content=None, tool_calls=[part]), finish_reason="tool_calls")

        def chunks():
            partial = SimpleNamespace(delta=SimpleNamespace(content=None, tool_calls=[], reasoning="pending"),
                                      finish_reason="")
            yield SimpleNamespace(choices=[partial])
            yield SimpleNamespace(choices=[choice])
            self.fail("read beyond terminal chunk")

        @contextmanager
        def stream(**kwargs):
            yield chunks()

        client = Mock()
        client.chat.completions.create.side_effect = stream
        reply = stream_reply(client, [])
        self.assertEqual(reply["tool_calls"][0]["function"], {"name": "ReadFile", "arguments": '{"path":"a"}'})

    def test_eof_without_finish_discards_incomplete_reply(self):
        client = Mock()
        @contextmanager
        def stream(**kwargs):
            yield iter([])
        client.chat.completions.create.side_effect = stream
        with self.assertRaisesRegex(ValueError, "未完整"):
            stream_reply(client, [])

    def test_midstream_timeout_preserves_completed_read_and_accepts_next_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "demo.py").write_text("value = 37")
            ws = Workspace(root)
            read = {"role": "assistant", "tool_calls": [{"id": "r", "type": "function",
                    "function": {"name": "ReadFile", "arguments": '{"path":"demo.py"}'}}]}
            responses = [read, ReadTimeout("silent upstream"), {"role": "assistant", "content": "37"}]
            with Session.open(ws.root, ws.test_command, directory=root / "sessions") as session, \
                 patch("main.Memory") as memory, \
                 patch("builtins.input", side_effect=["读文件", "继续审查", "/exit"]), \
                 patch("main.stream_reply", side_effect=responses):
                memory.return_value.prompt.return_value = ""
                chat(None, ws, session, resume=False)
                history = json.loads(session.path.read_text())["messages"]
                self.assertEqual([m["tool_call_id"] for m in history if m["role"] == "tool"], ["r"])
                self.assertIn("value = 37", history[3]["content"])
                self.assertEqual(history[-1]["content"], "37")
