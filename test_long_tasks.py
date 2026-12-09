import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_tools import Workspace
from execution import Verification, execute_batch
from main import run_turn


def call(number, name, **args):
    return {"id": str(number), "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)}}


class LongTasks(unittest.TestCase):
    def test_twelve_rounds_without_another_prompt(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(tmp)
            replies = [{"role": "assistant", "tool_calls": [call(i, "Glob", pattern="*.py")]} for i in range(11)]
            replies.append({"role": "assistant", "content": "完成"})
            history = [{"role": "user", "content": "检查仓库"}]
            with patch("main.stream_reply", side_effect=replies) as reply:
                run_turn(None, history, Verification(), ws)
            self.assertEqual(reply.call_count, 12)
            self.assertEqual(history[-1]["content"], "完成")

    def test_timeout_keeps_output(self):
        with tempfile.TemporaryDirectory() as tmp, patch("agent_tools.confirm", return_value=True):
            ws = Workspace(tmp, command_timeout=1)
            result = ws.shell("echo starting; sleep 15")
            self.assertEqual(result["returncode"], 1)
            self.assertIn("超过 1 秒", result["output"])
            self.assertIn("starting", result["output"])

    def test_interrupt_stops_children_and_remaining_batch(self):
        with tempfile.TemporaryDirectory() as tmp, patch("agent_tools.confirm", return_value=True):
            ws = Workspace(tmp, command_timeout=10)
            # Signal the Python caller after the shell has spawned its child.
            command = f"sleep 10 & echo $! > child; sleep 0.1; kill -INT {os.getpid()}; wait"
            calls = [call(1, "Bash", command=command), call(2, "WriteFile", path="later", content="no")]
            history = []
            state = Verification()
            self.assertFalse(execute_batch(calls, ws, history, state, 1))
            self.assertTrue(json.loads(history[0]["content"])["cancelled"])
            self.assertTrue(state.needs_test)
            self.assertFalse((Path(tmp) / "later").exists())
            # A child killed with its parent can briefly be waiting to be reaped.
            pid = (Path(tmp) / "child").read_text().strip()
            status = subprocess.run(["ps", "-o", "state=", "-p", pid], capture_output=True, text=True)
            self.assertIn(status.stdout.strip()[:1], ("", "Z"))
