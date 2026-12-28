"""TDD tests for v20 Principal Architecture & Anti-Sycophancy upgrades."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from pilot.adapters.claude import ClaudeAdapter
from pilot.adapters.codex import CodexAdapter
from pilot.adapters.generic import GenericAdapter
from pilot.agents import ANTI_SLOP_RULES, load_roster
from pilot.docs_engine import check_design_rigor, neutralize_prompt_framing
from pilot.handlers import default_skill_dirs
from pilot.skills import list_skills_by_team, scan_skill_content

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestAntiSycophancyAndDeepArch(unittest.TestCase):
    def test_new_skills_exist_scan_clean_and_appear_in_catalog(self) -> None:
        skills_root = REPO_ROOT / "pilot" / "data" / "skills"
        anti_syc = skills_root / "common" / "anti-sycophancy"
        deep_arch = skills_root / "development" / "deep-architecture"

        self.assertTrue((anti_syc / "SKILL.md").is_file())
        self.assertTrue((deep_arch / "SKILL.md").is_file())
        self.assertEqual(scan_skill_content(anti_syc), [])
        self.assertEqual(scan_skill_content(deep_arch), [])

        by_team = list_skills_by_team(default_skill_dirs(REPO_ROOT))
        common_names = {item["name"] for item in by_team.get("common", [])}
        dev_names = {item["name"] for item in by_team.get("development", [])}
        self.assertIn("anti-sycophancy", common_names)
        self.assertIn("deep-architecture", dev_names)

    def test_roster_includes_new_skills(self) -> None:
        roster = load_roster()
        self.assertIn("deep-architecture", roster["architect"]["skills"])
        self.assertIn("anti-sycophancy", roster["architect"]["skills"])
        self.assertIn("anti-sycophancy", roster["security"]["skills"])
        self.assertIn("anti-sycophancy", roster["reviewer"]["skills"])

    def test_anti_slop_rules_and_adapters_include_anti_sycophancy(self) -> None:
        joined = " ".join(ANTI_SLOP_RULES)
        self.assertIn("NO —", joined)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            claude_files = ClaudeAdapter().build_config_files("python3", root)
            codex_files = CodexAdapter().build_config_files("python3", root)
            generic_files = GenericAdapter().build_config_files("python3", root)

            claude_md = claude_files[root / "CLAUDE.md"]
            codex_agents = codex_files[root / "AGENTS.md"]
            generic_agents = generic_files[root / "AGENTS.md"]

            for text in (claude_md, codex_agents, generic_agents):
                self.assertIn("NO —", text)
                self.assertLess(len(text.splitlines()), 200)

    def test_neutralize_prompt_framing(self) -> None:
        result = neutralize_prompt_framing("I think Redis is obviously best")
        low = result.lower()
        self.assertNotIn("i think", low)
        self.assertNotIn("obviously", low)
        self.assertIn("redis", low)
        self.assertIn("best", low)

        result2 = neutralize_prompt_framing("I believe we should just rewrite it")
        low2 = result2.lower()
        self.assertNotIn("i believe", low2)
        self.assertNotIn("just ", low2)
        self.assertIn("rewrite it", low2)

    def test_check_design_rigor(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            agent_dir = Path(tmp) / ".agent"
            docs_dir = agent_dir / "docs"
            docs_dir.mkdir(parents=True)

            (docs_dir / "02-design.md").write_text(
                "# Design\nUse SQLite.\n", encoding="utf-8"
            )
            (docs_dir / "04-plan-and-risks.md").write_text(
                "# Plan\nStep 1.\n", encoding="utf-8"
            )
            warnings = check_design_rigor(agent_dir)
            self.assertEqual(len(warnings), 2)

            (docs_dir / "02-design.md").write_text(
                "# Design\n## Rejected Alternatives\nPostgres rejected for complexity.\n",
                encoding="utf-8",
            )
            (docs_dir / "04-plan-and-risks.md").write_text(
                "# Plan\n## Risks\nLock contention.\n## Non-Goals\nMulti-region.\n",
                encoding="utf-8",
            )
            self.assertEqual(check_design_rigor(agent_dir), [])

    def test_pilot_init_yes_flag_succeeds_in_temp_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ)
            env["PYTHONPATH"] = str(REPO_ROOT)
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pilot.cli",
                    "init",
                    "--yes",
                    "--fallback-generic",
                    "--no-global",
                    "--json",
                ],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)
            payload = json.loads(proc.stdout)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["command"], "init")


if __name__ == "__main__":
    unittest.main()
