import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_tools import Workspace
from main import Verification, run_turn


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "repo"
        self.root.mkdir()
        self.ws = Workspace(self.root)

    def call(self, name, **args):
        return self.ws.dispatch(name, json.dumps(args))

    def test_fix_from_nested_module_and_verify(self):
        self.call("WriteFile", path="lib/price.py", content="def total(n):\n    return n + 2\n")
        self.call("WriteFile", path="test_price.py", content=(
            "import unittest\nfrom lib.price import total\n"
            "class Tests(unittest.TestCase):\n    def test_total(self):\n"
            "        self.assertEqual(total(3), 6)\n"
        ))
        with patch("builtins.input", return_value="y"):
            self.assertIn("5 != 6", self.call("run_tests")["output"])
            self.assertIn("lib/price.py", self.call("Glob", pattern="**/*.py")["output"])
            self.assertIn("lib/price.py:1:", self.call("Grep", text="def total")["output"])
            self.assertIn("return n + 2", self.call("ReadFile", path="lib/price.py")["output"])
            self.assertEqual(self.call("EditFile", path="lib/price.py", old="n + 2",
                                       new="n * 2")["returncode"], 0)
            self.assertEqual(self.call("run_tests")["returncode"], 0)
            self.assertEqual(self.call("Bash", command="pwd")["output"].strip(), str(self.root))

    def test_reject_escape_secret_link_and_overwrite(self):
        secret = self.root.parent / "private"
        secret.write_text("hidden")
        (self.root / "link").symlink_to(secret)
        (self.root / ".env").write_text("hidden")
        for path in ["../private", str(secret), ".env", "link"]:
            self.assertEqual(self.call("ReadFile", path=path)["returncode"], 1)
        self.assertEqual(self.call("Grep", text="hidden")["output"], "没有匹配项")
        self.call("WriteFile", path="keep", content="original")
        self.assertEqual(self.call("WriteFile", path="keep", content="again")["returncode"], 1)
        self.assertEqual((self.root / "keep").read_text(), "original")

    def test_deny_skips_rest_of_batch(self):
        calls = [
            {"id": "1", "function": {"name": "Bash", "arguments": '{"command":"touch x"}'}},
            {"id": "2", "function": {"name": "WriteFile", "arguments": '{"path":"y","content":"skip"}'}},
        ]
        messages = []
        with patch("main.stream_reply", return_value={"role": "assistant", "tool_calls": calls}), \
                patch("builtins.input", return_value="n"):
            run_turn(None, messages, Verification(), self.ws)
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertEqual([m["tool_call_id"] for m in messages[1:]], ["1", "2"])

    def test_empty_suite_is_not_verification(self):
        with patch("builtins.input", return_value="y"):
            self.assertNotEqual(self.call("run_tests")["returncode"], 0)
