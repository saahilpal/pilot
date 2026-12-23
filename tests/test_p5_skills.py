"""Unit tests for P5 skills engine and Pilot's 6 core SKILL.md files."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from pilot.skills import (
    check_always_loaded_budget,
    check_skill_overlap,
    install_skill_with_history,
    rollback_skill,
    scan_skill_content,
    should_auto_update,
)
from pilot.storage import read_json

REPO_ROOT = Path(__file__).resolve().parent.parent
PILOT_SKILLS = (
    "kickoff-questions",
    "options-step",
    "docs-writing",
    "verify-before-done",
    "error-review",
    "stuck-card",
)


class TestP5Skills(unittest.TestCase):
    def test_overlap_and_size_budget_and_patch_auto_update(self) -> None:
        overlaps = check_skill_overlap(
            "tdd-blueprint",
            "test driven development",
            {"tdd-blueprint": "test driven development"},
        )
        self.assertIsInstance(overlaps, list)
        self.assertGreater(len(overlaps), 0)

        ok, reason = check_always_loaded_budget(
            current_bytes=15000, new_bytes=2000, max_bytes=16384
        )
        self.assertFalse(ok)
        self.assertIn("Exceeds always-loaded size budget", reason)

        self.assertTrue(should_auto_update("1.2.3", "1.2.4"))
        self.assertFalse(should_auto_update("1.2.3", "1.3.0"))
        self.assertFalse(should_auto_update("", "1.0.0"))

    def test_install_with_history_and_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            v1_dir = root / "src_v1"
            v2_dir = root / "src_v2"
            skills_dir = root / "skills"
            history_dir = root / "history"
            lock_path = root / "skills.lock"

            v1_dir.mkdir()
            v2_dir.mkdir()
            (v1_dir / "SKILL.md").write_text("# My Skill v1\n", encoding="utf-8")
            (v2_dir / "SKILL.md").write_text("# My Skill v2\n", encoding="utf-8")

            install_skill_with_history(
                name="my-skill",
                source_dir=v1_dir,
                skills_dir=skills_dir,
                history_dir=history_dir,
                lock_path=lock_path,
                repo="org/my-skill",
                commit="aaa111",
            )
            install_skill_with_history(
                name="my-skill",
                source_dir=v2_dir,
                skills_dir=skills_dir,
                history_dir=history_dir,
                lock_path=lock_path,
                repo="org/my-skill",
                commit="bbb222",
            )

            self.assertEqual(
                (skills_dir / "my-skill" / "SKILL.md").read_text(encoding="utf-8"),
                "# My Skill v2\n",
            )
            self.assertTrue(any(history_dir.rglob("SKILL.md")))
            lock_v2 = read_json(lock_path, {})
            self.assertEqual(lock_v2["skills"]["my-skill"]["commit"], "bbb222")

            rollback_skill("my-skill", skills_dir, history_dir, lock_path)
            self.assertEqual(
                (skills_dir / "my-skill" / "SKILL.md").read_text(encoding="utf-8"),
                "# My Skill v1\n",
            )
            lock_v1 = read_json(lock_path, {})
            self.assertEqual(lock_v1["skills"]["my-skill"]["commit"], "aaa111")

    def test_pilot_6_skill_files_exist_and_pass_scan(self) -> None:
        for name in PILOT_SKILLS:
            skill_dir = REPO_ROOT / "skills" / name
            skill_file = skill_dir / "SKILL.md"
            self.assertTrue(skill_file.is_file(), f"Missing {skill_file}")
            findings = scan_skill_content(skill_dir)
            self.assertEqual(findings, [], f"Scan findings for {name}: {findings}")


if __name__ == "__main__":
    unittest.main()
