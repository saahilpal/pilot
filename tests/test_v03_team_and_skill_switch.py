"""Unit tests for v0.3 team coordination, security index.toml, and skill switching."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import pilot.cli
from pilot.agents import STUCK_OPTIONS, build_handoff_brief, check_agent_guard
from pilot.security import evaluate_hook_policy
from pilot.skills import (
    build_skill_catalog,
    parse_skill_frontmatter,
    scan_skill_content,
    switch_skills_for_task,
)
from pilot.storage import write_json_atomic

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = REPO_ROOT / "skills"
PILOT_SKILLS = {
    "kickoff-questions",
    "options-step",
    "docs-writing",
    "verify-before-done",
    "error-review",
    "stuck-card",
}


class TestV03TeamAndSkillSwitch(unittest.TestCase):
    def test_skill_catalog_progressive_disclosure_and_switch(self) -> None:
        meta = parse_skill_frontmatter(SKILLS_DIR / "options-step" / "SKILL.md")
        self.assertEqual(meta.get("name"), "options-step")
        self.assertTrue(meta.get("description"))

        catalog = build_skill_catalog([SKILLS_DIR])
        self.assertEqual({entry["name"] for entry in catalog}, PILOT_SKILLS)
        for entry in catalog:
            self.assertNotIn("body", entry)
            self.assertTrue(entry.get("description"))

        switched = switch_skills_for_task(
            "write options card with pros and cons",
            "main",
            [SKILLS_DIR],
            max_bytes=16384,
        )
        if isinstance(switched, dict):
            selected = switched.get("selected", switched.get("skills", []))
            if "total_bytes" in switched:
                self.assertLessEqual(switched["total_bytes"], 16384)
        else:
            selected = switched

        names = [item.get("name") for item in selected]
        self.assertIn("options-step", names)
        total_bytes = 0
        for item in selected:
            skill_path = Path(item["path"])
            self.assertEqual(skill_path.name, "SKILL.md")
            self.assertTrue(skill_path.is_file())
            total_bytes += len(skill_path.read_bytes())
        self.assertLessEqual(total_bytes, 16384)

    def test_deeper_script_scan_catches_subprocess_and_eval(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            sub_dir = root / "skill_sub"
            sub_dir.mkdir()
            (sub_dir / "SKILL.md").write_text(
                "---\nname: sub\ndescription: d\n---\n", encoding="utf-8"
            )
            (sub_dir / "helper.py").write_text(
                "import subprocess\nsubprocess.run(['echo', 'hi'])\n",
                encoding="utf-8",
            )
            sub_findings = scan_skill_content(sub_dir)
            self.assertTrue(sub_findings)
            self.assertTrue(any("helper.py" in f for f in sub_findings))

            eval_dir = root / "skill_eval"
            eval_dir.mkdir()
            (eval_dir / "SKILL.md").write_text(
                "---\nname: ev\ndescription: d\n---\n", encoding="utf-8"
            )
            (eval_dir / "danger.py").write_text(
                "x = eval('1 + 1')\n",
                encoding="utf-8",
            )
            eval_findings = scan_skill_content(eval_dir)
            self.assertTrue(eval_findings)
            self.assertTrue(any("danger.py" in f for f in eval_findings))

    def test_security_reads_index_toml_as_single_source_of_truth(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent_dir = root / ".agent"
            agent_dir.mkdir()
            write_json_atomic(agent_dir / "state.json", {"phase": "Build"})

            ok_readme, _ = evaluate_hook_policy(
                root,
                {"agent_name": "docs", "is_write": True, "target_paths": ["README.md"]},
            )
            self.assertTrue(ok_readme)

            ok_doc, _ = evaluate_hook_policy(
                root,
                {
                    "agent_name": "docs",
                    "is_write": True,
                    "target_paths": [".agent/docs/01-product.md"],
                },
            )
            self.assertTrue(ok_doc)

            ok_docs_cli, _ = evaluate_hook_policy(
                root,
                {
                    "agent_name": "docs",
                    "is_write": True,
                    "target_paths": ["pilot/cli.py"],
                },
            )
            self.assertFalse(ok_docs_cli)

            ok_arch_cli, _ = evaluate_hook_policy(
                root,
                {
                    "agent_name": "architect",
                    "is_write": True,
                    "target_paths": ["pilot/cli.py"],
                },
            )
            self.assertFalse(ok_arch_cli)

    def test_enriched_handoff_brief_and_ab_loop_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            gdir = Path(tmp) / "global"
            agent_dir = root / ".agent"
            agent_dir.mkdir(parents=True)
            gdir.mkdir(parents=True)
            write_json_atomic(
                agent_dir / "state.json",
                {
                    "phase": "Build",
                    "active_run_id": "run-123",
                    "single_writer_owner": "backend",
                    "review_stats": {
                        "total": 12,
                        "caught": 0,
                        "recommend_dial_down": True,
                    },
                },
            )

            brief = build_handoff_brief(
                "backend",
                objective="Add route",
                output_format="Patch",
                project_root=root,
                global_dir=gdir,
                skill_dirs=[SKILLS_DIR],
            )
            self.assertIn("skill_paths", brief)
            self.assertIn("private_memory_path", brief)
            self.assertIn("backend", str(brief["private_memory_path"]))
            self.assertEqual(brief["single_writer_owner"], "backend")
            self.assertEqual(brief["active_run_id"], "run-123")
            self.assertTrue(brief["skip_review_recommended"])

            guard = check_agent_guard(
                "backend",
                step_count=4,
                action="edit:a.py",
                recent_actions=["edit:a.py", "test:a.py", "edit:a.py", "test:a.py"],
            )
            self.assertTrue(guard["stuck"])
            self.assertEqual(guard["options"], STUCK_OPTIONS)

    def test_cli_team_brief_and_skills_switch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent_dir = root / ".agent"
            agent_dir.mkdir()
            write_json_atomic(
                agent_dir / "state.json",
                {"phase": "Build", "active_run_id": "run-cli"},
            )

            buf1 = io.StringIO()
            with contextlib.redirect_stdout(buf1):
                rc1 = pilot.cli.main(
                    [
                        "--root",
                        str(root),
                        "skills",
                        "switch",
                        "--agent",
                        "backend",
                        "--task",
                        "tdd",
                        "--json",
                    ]
                )
            self.assertEqual(rc1, 0)
            payload1 = json.loads(buf1.getvalue())
            self.assertTrue(payload1["ok"])

            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                rc2 = pilot.cli.main(
                    [
                        "--root",
                        str(root),
                        "team",
                        "brief",
                        "--agent",
                        "backend",
                        "--objective",
                        "Build",
                        "--json",
                    ]
                )
            self.assertEqual(rc2, 0)
            payload2 = json.loads(buf2.getvalue())
            self.assertTrue(payload2["ok"])


if __name__ == "__main__":
    unittest.main()
