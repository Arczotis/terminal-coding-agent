import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from agent_hooks import Hooks, read_only
from agent_tools import Workspace
from main import Verification, execute_batch
from write_policy import WritePolicy


class WritePolicyTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.workspace = Workspace(self.root)
        policy = WritePolicy.load(Path(__file__).with_name("write-rules.json"), self.workspace)
        self.hooks = Hooks(before_tool=[policy.check])

    def write(self, path, name="WriteFile"):
        args = {"path": path, "content": "new"} if name == "WriteFile" else {"path": path, "old": "old", "new": "new"}
        call = {"id": "demo", "function": {"name": name, "arguments": json.dumps(args)}}
        history = []
        state = Verification()
        execute_batch([call], self.workspace, history, state, 1, Mock(), hooks=self.hooks)
        return json.loads(history[0]["content"]), state.needs_test

    def test_allow_ask_deny_and_default_in_execution(self):
        with patch("builtins.input", side_effect=["n", "y", "n"]) as ask:
            self.assertTrue(self.write("src/main.py")[1])
            self.assertTrue(self.write("src/test_main.py")[0]["denied"])
            self.assertFalse((self.root / "src/test_main.py").exists())
            self.assertTrue(self.write("src/test_main.py")[1])
            self.assertTrue(self.write("other.txt")[0]["denied"])
            path = self.root / "Release" / "test_main.py"
            path.parent.mkdir()
            path.write_text("old")
            self.assertEqual(self.write("Release/test_main.py", "EditFile")[1], False)
            self.assertEqual(path.read_text(), "old")
            self.assertEqual(ask.call_count, 3)

    def test_read_only_and_invalid_paths_win(self):
        with patch("builtins.input", side_effect=AssertionError("unexpected confirmation")):
            self.assertTrue(self.write("../outside")[0]["denied"])
            self.hooks.before_tool.insert(0, read_only)
            self.assertTrue(self.write("src/a.py")[0]["denied"])
            self.assertFalse((self.root / "src/a.py").exists())

    def test_reject_invalid_config(self):
        config = self.root / "rules.json"
        for data in ({"default": "maybe"}, {"unknown": []}, {"deny": "release/**"}, {"ask": ["../a"]}):
            config.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                WritePolicy.load(config, self.workspace)
