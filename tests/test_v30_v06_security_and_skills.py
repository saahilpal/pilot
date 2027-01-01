"""v0.6 Pass 1 & Pass 2 tests: security invariants, dynamic skills, prompt cache, and pilot update."""

from __future__ import annotations

import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from pilot.agents import validate_writer_agent
from pilot.cli import main as cli_main
from pilot.installer import install_apps
from pilot.memory import record_episode
from pilot.security import evaluate_hook_policy
from pilot.session import _recommend_agent_for_prompt
from pilot.skills import sync_active_skills
from pilot.slop import scan_test_gaming
from pilot.state_machine import record_user_approval, transition_phase
from pilot.storage import write_json_atomic


class TestV30V06SecurityAndSkills(unittest.TestCase):
    def test_main_rejected_by_hook_policy_and_writer_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent_dir = root / ".agent"
            write_json_atomic(
                agent_dir / "state.json",
                {"phase": "Build", "single_writer_owner": "main"},
            )
            allowed, reason = evaluate_hook_policy(
                root,
                {
                    "agent_name": "main",
                    "tool_name": "Write",
                    "target_paths": [str(root / "src" / "app.py")],
                    "is_write": True,
                },
            )
            self.assertFalse(allowed)
            self.assertIn("main", reason.lower())
            self.assertIsNotNone(validate_writer_agent("main"))

    def test_shell_bypasses_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent_dir = root / ".agent"
            write_json_atomic(
                agent_dir / "state.json",
                {"phase": "Build", "single_writer_owner": "nina"},
            )
            for cmd in (
                "cat foo.py | python3 -",
                "mv tests tests_bak",
                "rm -rf tests",
                "echo '{}' >> .agent/events.jsonl",
            ):
                allowed, _ = evaluate_hook_policy(
                    root,
                    {
                        "agent_name": "nina",
                        "tool_name": "Bash",
                        "command": cmd,
                        "target_paths": [],
                        "is_write": True,
                    },
                )
                self.assertFalse(allowed, f"Expected shell bypass to be blocked: {cmd}")

    def test_protected_tests_baseline_snapshot_on_build_transition(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent_dir = root / ".agent"
            (root / "tests").mkdir()
            (root / "tests" / "test_core.py").write_text(
                "def test_ok():\n    assert 1 == 1\n", encoding="utf-8"
            )
            docs_dir = agent_dir / "docs"
            docs_dir.mkdir(parents=True)
            for doc in (
                "01-product.md",
                "02-design.md",
                "03-quality-and-ops.md",
                "04-plan-and-risks.md",
            ):
                (docs_dir / doc).write_text(f"# {doc}\n", encoding="utf-8")
                record_user_approval(agent_dir, doc)
            write_json_atomic(
                agent_dir / "features.json",
                {"features": [{"id": "F1", "protected_tests": ["tests/test_core.py"]}]},
            )
            write_json_atomic(
                agent_dir / "decisions.json",
                {"decisions": [{"id": "D1", "status": "decided", "choice": "x"}]},
            )
            write_json_atomic(
                agent_dir / "state.json",
                {"phase": "Approve", "docs_reviewed": True},
            )
            new_state = transition_phase(agent_dir, "Build")
            baseline = new_state.get("protected_tests_baseline")
            self.assertIsInstance(baseline, dict)
            self.assertIn("tests/test_core.py", baseline)

    def test_scan_test_gaming_catches_tautologies_empty_and_skip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tests_dir = root / "tests"
            tests_dir.mkdir()
            (tests_dir / "test_gaming.py").write_text(
                "import unittest\n\n"
                "class T(unittest.TestCase):\n"
                "    @unittest.skip\n"
                "    def test_skipped(self):\n"
                "        pass\n\n"
                "    def test_tautology(self):\n"
                "        assert True\n",
                encoding="utf-8",
            )
            findings = scan_test_gaming(root)
            kinds = {f.get("kind") for f in findings}
            self.assertGreaterEqual(len(findings), 2)
            self.assertTrue(
                bool(kinds & {"tautological_assert", "empty_test", "bare_skip"}),
                findings,
            )

    def test_strict_standalone_approve_regex(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent_dir = root / ".agent"
            docs_dir = agent_dir / "docs"
            docs_dir.mkdir(parents=True)
            for doc in (
                "01-product.md",
                "02-design.md",
                "03-quality-and-ops.md",
                "04-plan-and-risks.md",
            ):
                (docs_dir / doc).write_text(f"# {doc}\n", encoding="utf-8")
            write_json_atomic(
                agent_dir / "state.json", {"phase": "Approve", "setup_done": True}
            )
            payload = json.dumps(
                {
                    "hook_event_name": "UserPromptSubmit",
                    "prompt": "Done drafting. Approve all 4 docs when ready.",
                }
            )
            out = io.StringIO()
            with patch("sys.stdin", io.StringIO(payload)), redirect_stdout(out):
                rc = cli_main(
                    ["--root", str(root), "hook", "--app", "claude", "--user-prompt"]
                )
            self.assertEqual(rc, 0)
            self.assertFalse((agent_dir / "approvals.json").exists())

    def test_sync_active_skills_loads_unloads_and_preserves_protected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            install_apps(root, ["claude", "codex"], python_cmd="pilot")
            user_skill = root / ".agents" / "skills" / "my-custom-skill"
            user_skill.mkdir(parents=True)
            (user_skill / "SKILL.md").write_text(
                "---\nname: my-custom-skill\ndescription: Custom\n---\n",
                encoding="utf-8",
            )

            res1 = sync_active_skills(root, ["deslop", "ponytail"])
            self.assertEqual(res1["loaded"], ["deslop", "ponytail"])
            self.assertTrue(
                (root / ".agents" / "skills" / "deslop" / "SKILL.md").is_file()
            )
            self.assertTrue(
                (root / ".claude" / "skills" / "ponytail" / "SKILL.md").is_file()
            )

            res2 = sync_active_skills(root, ["concise-specs"])
            self.assertEqual(res2["loaded"], ["concise-specs"])
            self.assertEqual(set(res2["unloaded"]), {"deslop", "ponytail"})
            self.assertFalse((root / ".agents" / "skills" / "deslop").exists())
            self.assertTrue(
                (root / ".agents" / "skills" / "concise-specs" / "SKILL.md").is_file()
            )
            self.assertTrue(
                (root / ".agents" / "skills" / "pilot" / "SKILL.md").is_file()
            )
            self.assertTrue(
                (root / ".claude" / "skills" / "pilot" / "SKILL.md").is_file()
            )
            self.assertTrue((user_skill / "SKILL.md").is_file())

    def test_prompt_cache_session_head_turn1_and_phase_aware_recommend(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(
                ["git", "init"], cwd=str(root), capture_output=True, check=True
            )
            subprocess.run(
                ["git", "config", "user.email", "t@example.com"],
                cwd=str(root),
                capture_output=True,
                check=True,
            )
            subprocess.run(
                ["git", "config", "user.name", "Test"],
                cwd=str(root),
                capture_output=True,
                check=True,
            )
            (root / "app.py").write_text(
                "def hello():\n    return 1\n", encoding="utf-8"
            )
            subprocess.run(
                ["git", "add", "app.py"], cwd=str(root), capture_output=True, check=True
            )
            subprocess.run(
                ["git", "commit", "-m", "init"],
                cwd=str(root),
                capture_output=True,
                check=True,
            )

            agent_dir = root / ".agent"
            (agent_dir / "experts").mkdir(parents=True)
            (agent_dir / "experts" / "repo.md").write_text("# Repo\n", encoding="utf-8")
            write_json_atomic(
                agent_dir / "state.json",
                {"phase": "Build", "setup_done": True, "single_writer_owner": "nina"},
            )
            record_episode(
                agent_dir,
                task="fix python deslop logging",
                error_signature="KeyError",
                root_cause="missing key",
                fix_summary="use dict.get",
                verified=True,
            )

            out = io.StringIO()
            with (
                patch("sys.stdin", io.StringIO(json.dumps({"session_id": "sess-1"}))),
                redirect_stdout(out),
            ):
                cli_main(
                    ["--root", str(root), "hook", "--app", "claude", "--session-start"]
                )
            cache = json.loads(
                (agent_dir / ".prompt_cache.json").read_text(encoding="utf-8")
            )
            self.assertEqual(cache["session_id"], "sess-1")
            self.assertNotIn(cache["git_head"], ("", "none"))

            # Turn 1 after SessionStart with new prompt keeps Skills + Relevant episodes
            out = io.StringIO()
            p1 = json.dumps(
                {"session_id": "sess-1", "prompt": "fix python deslop logging"}
            )
            with patch("sys.stdin", io.StringIO(p1)), redirect_stdout(out):
                cli_main(
                    ["--root", str(root), "hook", "--app", "claude", "--user-prompt"]
                )
            t1_ctx = json.loads(out.getvalue())["hookSpecificOutput"][
                "additionalContext"
            ]
            self.assertIn("Skills:", t1_ctx)
            self.assertIn("Relevant episodes:", t1_ctx)
            self.assertNotIn("Repo map:", t1_ctx)

            # Turn 2 with same prompt emits tiny <250B delta
            out = io.StringIO()
            with patch("sys.stdin", io.StringIO(p1)), redirect_stdout(out):
                cli_main(
                    ["--root", str(root), "hook", "--app", "claude", "--user-prompt"]
                )
            t2_ctx = json.loads(out.getvalue())["hookSpecificOutput"][
                "additionalContext"
            ]
            self.assertLess(len(t2_ctx.encode("utf-8")), 250)

            # Phase-aware _recommend_agent_for_prompt
            write_json_atomic(agent_dir / "state.json", {"phase": "Discover"})
            self.assertEqual(
                _recommend_agent_for_prompt(agent_dir, "check api"), "researcher"
            )
            self.assertEqual(
                _recommend_agent_for_prompt(agent_dir, "draft 02-design spec"), "docs"
            )
            write_json_atomic(agent_dir / "state.json", {"phase": "Verify"})
            self.assertEqual(
                _recommend_agent_for_prompt(agent_dir, "run suite"), "tester"
            )
            self.assertEqual(
                _recommend_agent_for_prompt(agent_dir, "security audit xss"), "security"
            )
            write_json_atomic(agent_dir / "state.json", {"phase": "Build"})
            self.assertEqual(
                _recommend_agent_for_prompt(agent_dir, "build react ui page"),
                "frontend",
            )
            self.assertEqual(
                _recommend_agent_for_prompt(agent_dir, "add json endpoint"), "backend"
            )

    def test_pilot_update_prunes_stale_manifest_and_orphan_markers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent_dir = root / ".agent"
            install_apps(root, ["claude", "codex"], python_cmd="pilot")
            manifest_path = agent_dir / "install-manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["files"].append(
                {
                    "path": "/Users/nitrousoxide/workrig/.claude/settings.json",
                    "existed": False,
                    "backup": None,
                }
            )
            write_json_atomic(manifest_path, manifest)

            for md_name in ("CLAUDE.md", "AGENTS.md"):
                (root / md_name).write_text(
                    "<!-- PILOT:START -->\n\n<!-- PILOT:START -->\n# Old\n<!-- PILOT:END -->\n",
                    encoding="utf-8",
                )

            out = io.StringIO()
            with redirect_stdout(out):
                rc = cli_main(["--root", str(root), "update", "--no-global", "--json"])
            self.assertEqual(rc, 0, out.getvalue())
            data = json.loads(out.getvalue())["data"]
            self.assertEqual(data["pruned_manifest_entries"], 1)

            updated_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            for entry in updated_manifest["files"]:
                self.assertNotIn("workrig", entry["path"])

            for md_name in ("CLAUDE.md", "AGENTS.md"):
                content = (root / md_name).read_text(encoding="utf-8")
                self.assertEqual(content.count("<!-- PILOT:START -->"), 1)
                self.assertEqual(content.count("<!-- PILOT:END -->"), 1)


if __name__ == "__main__":
    unittest.main()
