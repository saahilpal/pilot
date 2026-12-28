"""Tests for v17 team skill folders, find-skills adoption, and skills catalog."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from pilot.agents import load_company_roster
from pilot.skills import (
    build_skill_catalog,
    list_skills_by_team,
    parse_skill_frontmatter,
    scan_skill_content,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_SKILLS_DIR = REPO_ROOT / "pilot" / "data" / "skills"
EXPECTED_TEAMS = (
    "common",
    "management",
    "research",
    "development",
    "uiux",
    "qa",
    "ops",
    "docs",
    "domain",
)


class TestV17TeamSkillsAndFindSkills(unittest.TestCase):
    def test_find_skills_exists_and_passes_scan(self) -> None:
        skill_dir = DATA_SKILLS_DIR / "common" / "find-skills"
        skill_md = skill_dir / "SKILL.md"
        self.assertTrue(skill_md.is_file())
        text = skill_md.read_text(encoding="utf-8")
        self.assertIn("MIT License", text)
        self.assertIn("cf40f6eb937e8ec9212250622e95d59b276f6802", text)
        self.assertEqual(scan_skill_content(skill_dir), [])

    def test_all_nine_team_folders_in_list_skills_by_team(self) -> None:
        grouped = list_skills_by_team([DATA_SKILLS_DIR])
        for team in EXPECTED_TEAMS:
            self.assertIn(team, grouped)
            self.assertGreaterEqual(len(grouped[team]), 1)
            for item in grouped[team]:
                self.assertIn("name", item)
                self.assertIn("one_liner", item)
                self.assertTrue(item["one_liner"])
                self.assertLessEqual(len(item["one_liner"]), 120)

    def test_parse_frontmatter_team_and_general_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "skills"
            flat_md = root / "flat-skill" / "SKILL.md"
            flat_md.parent.mkdir(parents=True)
            flat_md.write_text(
                "---\nname: flat-skill\ndescription: Flat skill. Second sentence.\n---\n",
                encoding="utf-8",
            )
            nested_md = root / "ops" / "nested-skill" / "SKILL.md"
            nested_md.parent.mkdir(parents=True)
            nested_md.write_text(
                "---\nname: nested-skill\ndescription: Nested skill.\n---\n",
                encoding="utf-8",
            )

            self.assertEqual(parse_skill_frontmatter(flat_md)["team"], "general")
            self.assertEqual(parse_skill_frontmatter(nested_md)["team"], "ops")
            catalog = {e["name"]: e for e in build_skill_catalog([root])}
            self.assertEqual(catalog["flat-skill"]["team"], "general")
            self.assertEqual(catalog["nested-skill"]["team"], "ops")

    def test_cli_skills_catalog_and_cmd_setup_json(self) -> None:
        cat_proc = subprocess.run(
            [sys.executable, "-m", "pilot.cli", "skills", "catalog", "--json"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(cat_proc.returncode, 0, cat_proc.stderr)
        cat_payload = json.loads(cat_proc.stdout)
        self.assertTrue(cat_payload["ok"])
        for team in EXPECTED_TEAMS:
            self.assertIn(team, cat_payload["data"])

        setup_proc = subprocess.run(
            [sys.executable, "-m", "pilot.cli", "cmd", "setup", "--json"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(setup_proc.returncode, 0, setup_proc.stderr)
        setup_payload = json.loads(setup_proc.stdout)
        self.assertTrue(setup_payload["ok"])
        catalog_data = setup_payload["data"]["skills_catalog"]
        for team in EXPECTED_TEAMS:
            self.assertIn(team, catalog_data)

    def test_sara_roster_includes_find_skills(self) -> None:
        roster = load_company_roster()
        self.assertIn("sara", roster)
        self.assertIn("find-skills", roster["sara"].get("skills", []))


if __name__ == "__main__":
    unittest.main()
