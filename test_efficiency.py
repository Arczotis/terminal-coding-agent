import json
import tempfile
import unittest
from pathlib import Path

from agent_tools import Workspace


class EfficiencyTests(unittest.TestCase):
    def test_read_lines_and_scoped_search(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "prod").mkdir()
            raw = b"first\r\nsecond\r\nthird"
            (root / "prod/a.txt").write_bytes(raw)
            (root / "example.txt").write_text("second")
            ws = Workspace(root)
            self.assertEqual(ws.read_file("prod/a.txt"), raw.decode())
            self.assertEqual(ws.read_file("prod/a.txt", 2, 2), "second\r\n")
            self.assertEqual(ws.grep("second", "prod/*.txt"), "prod/a.txt:2: second")
            for extra in ({"start_line": True}, {"start_line": 4}, {"end_line": 0},
                          {"start_line": 3, "end_line": 2}):
                result = ws.dispatch("ReadFile", json.dumps({"path": "prod/a.txt", **extra}))
                self.assertNotEqual(result["returncode"], 0)
