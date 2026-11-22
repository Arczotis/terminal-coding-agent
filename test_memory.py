import tempfile
import unittest
from pathlib import Path

from compaction import Summary
from context_window import build_window
from main import MODEL_TOOLS, SYSTEM
from memory import Memory, request_history


class MemoryTests(unittest.TestCase):
    def test_reopen_and_switch_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "memory.db"
            first = Memory(root / "a", db)
            first.command("/memory set user language 中文")
            first.command("/memory set project codeword silver maple")
            reopened = Memory(root / "a", db)
            self.assertEqual(reopened.entries()["project"], {"codeword": "silver maple"})
            other = Memory(root / "b", db)
            self.assertEqual(other.entries(), {"user": {"language": "中文"}, "project": {}})
            reopened.command("/memory set project codeword updated")
            with self.assertRaises(ValueError):
                reopened.command("/memory set project codeword " + "大" * 500)
            self.assertEqual(first.entries()["project"], {"codeword": "updated"})
            first.command("/memory forget project codeword")
            self.assertNotIn("codeword", reopened.prompt())

    def test_compaction_keeps_memory_out_of_transcript(self):
        history = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": "任务"}]
        active = request_history(history, "project: silver maple")
        window = build_window(active, MODEL_TOOLS, 2000, False, Summary(2, "摘要"))
        self.assertIn("silver maple", window.messages[0]["content"])
        self.assertEqual(history[0]["content"], SYSTEM)
        self.assertEqual(history[1], active[1])
