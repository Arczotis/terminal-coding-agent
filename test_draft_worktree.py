import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from agent_hooks import Hooks
from agent_tools import Workspace
from draft_worktree import draft_change
from main import MODEL_TOOLS, Verification, available_schemas, run_turn
from write_policy import WritePolicy


def calls(**actions):
    return {"role": "assistant", "tool_calls": [
        {"id": name, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
        for name, args in actions.items()
    ]}


class DraftTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.dict(os.environ, HOME=temp.name))
        self.root = Path(temp.name, "repo").resolve()
        self.root.mkdir()
        self.ws = Workspace(self.root)
        self.git("init", "-q")
        (self.root / "calc.py").write_text("value = 3\n")
        (self.root / "test_calc.py").write_text(
            "import unittest\nfrom calc import value\nclass Calc(unittest.TestCase):\n"
            "    def test_value(self): self.assertEqual(value, 5)\n")
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@localhost", "commit", "-qm", "base")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.root), *args], text=True)

    def test_main_handoff_preserves_dirty_work_and_includes_new_file(self):
        (self.root / "calc.py").write_text("my unsaved change\n")
        before = self.git("status", "--porcelain")
        replies = [calls(DraftChange={"task": "试做修改"}), calls(ReadFile={"path": "calc.py"}),
                   calls(EditFile={"path": "calc.py", "old": "value = 3", "new": "value = 5"},
                         WriteFile={"path": "result.txt", "content": "done\n"}, run_tests={}),
                   {"role": "assistant", "content": "草稿就绪"}]
        history = [{"role": "user", "content": "试做修改，保留我的目录"}]
        with patch("main.stream_reply", side_effect=replies) as send, patch("agent_tools.confirm", return_value=True) as confirm:
            run_turn(None, history, Verification(), self.ws)
        self.assertIn("value = 3", str(send.call_args_list[2].args[1]))
        child_root = confirm.call_args.args[1]
        self.assertNotEqual(child_root, self.root)
        self.assertEqual((child_root / "calc.py").read_text(), "value = 5\n")
        self.assertEqual((self.root / "calc.py").read_text(), "my unsaved change\n")
        self.assertEqual(self.git("status", "--porcelain"), before)
        result = json.loads(history[-2]["content"])
        self.assertEqual(result["returncode"], 0)
        for text in (str(child_root), "diff --git a/calc.py", "diff --git a/result.txt", "测试已通过"):
            self.assertIn(text, result["output"])

    def test_denied_test_keeps_draft_and_asks_in_child_directory(self):
        policy_file = self.root / "rules.json"
        policy_file.write_text('{"default":"ask"}')
        policy = WritePolicy.load(policy_file, self.ws)
        send = Mock(side_effect=[calls(EditFile={"path":"calc.py", "old":"3", "new":"5"}, run_tests={})])
        with patch("write_policy.confirm", return_value=True) as write, patch("agent_tools.confirm", return_value=False) as test:
            result = draft_change('{"task":"试改"}', workspace=self.ws, respond=send, budget=5000, hooks=Hooks(before_tool=[policy.check]))
        self.assertTrue(result["denied"])
        child = write.call_args.args[1]
        self.assertNotEqual(child, self.root)
        self.assertEqual(child, test.call_args.args[1])
        self.assertIn(str(child), result["output"])
        self.assertIn("+value = 5", result["output"])

    def test_draft_unavailable_readonly_and_bad_request_creates_nothing(self):
        self.assertNotIn("DraftChange", [s["function"]["name"] for s in available_schemas(MODEL_TOOLS, True)])
        before = self.git("worktree", "list", "--porcelain")
        result = draft_change('{}', workspace=self.ws, respond=None, budget=5000, hooks=None)
        self.assertEqual(result["returncode"], 1)
        self.assertEqual(self.git("worktree", "list", "--porcelain"), before)
