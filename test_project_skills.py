import tempfile
import unittest
from pathlib import Path

from agent_tools import Workspace
from project_skills import discover_skills, skill_prompt


class ProjectSkillTests(unittest.TestCase):
    def test_catalog_and_body_are_loaded_separately(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(tmp)
            self.assertEqual(skill_prompt(discover_skills(ws)), "")
            rel = "skills/example/SKILL.md"
            path = Path(tmp) / rel
            path.parent.mkdir(parents=True)
            path.write_text("---\nname: example\ndescription: 查票\n---\n先验证席别。")
            prompt = skill_prompt(discover_skills(ws))
            self.assertIn(rel, prompt)
            self.assertIn("查票", prompt)
            self.assertNotIn("先验证席别", prompt)
            self.assertIn("先验证席别", ws.read_file(rel))
            path.write_text("---\nname: different\ndescription: 查票\n---\n")
            self.assertEqual(discover_skills(ws), "")
