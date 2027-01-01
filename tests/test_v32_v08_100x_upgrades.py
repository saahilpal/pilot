"""v0.8 100X upgrades tests: main single-writer inheritance, team brief --acquire, skill diagnostics, agy deny, verify-gated worktree merge."""

from __future__ import annotations

import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from pilot.cli import main as cli_main
from pilot.git_ops import create_worktree_sandbox, merge_worktree_sandbox
from pilot.handlers import run_doctor
from pilot.installer import install_apps
from pilot.security import evaluate_hook_policy
from pilot.skills import find_missing_roster_skills, sync_active_skills
from pilot.storage import read_json, write_json_atomic


class TestV32V08100xUpgrades(unittest.TestCase):
    def test_main_inherits_single_writer_owner_in_build(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent_dir = root / ".agent"

            # 1. single_writer_owner = None -> main blocked on both src/ and tests/
            write_json_atomic(
                agent_dir / "state.json",
                {"phase": "Build", "single_writer_owner": None},
            )
            for rel in ("src/app.py", "tests/test_app.py"):
                ok, reason = evaluate_hook_policy(
                    root,
                    {
                        "agent_name": "main",
                        "tool_name": "Write",
                        "target_paths": [str(root / rel)],
                        "is_write": True,
                    },
                )
                self.assertFalse(ok)
                self.assertIn("Single-writer lock required in Build", reason)

            # 2. single_writer_owner = "backend" -> main allows src/, blocks tests/
            write_json_atomic(
                agent_dir / "state.json",
                {"phase": "Build", "single_writer_owner": "backend"},
            )
            ok_src, _ = evaluate_hook_policy(
                root,
                {
                    "agent_name": "main",
                    "tool_name": "Write",
                    "target_paths": [str(root / "src" / "app.py")],
                    "is_write": True,
                },
            )
            self.assertTrue(ok_src)
            ok_tests, reason_tests = evaluate_hook_policy(
                root,
                {
                    "agent_name": "main",
                    "tool_name": "Write",
                    "target_paths": [str(root / "tests" / "test_app.py")],
                    "is_write": True,
                },
            )
            self.assertFalse(ok_tests)
            self.assertIn("Quinn/Eva", reason_tests)

            # 3. single_writer_owner = "tester" -> main allows tests/, blocks src/
            write_json_atomic(
                agent_dir / "state.json",
                {"phase": "Build", "single_writer_owner": "tester"},
            )
            ok_t, _ = evaluate_hook_policy(
                root,
                {
                    "agent_name": "main",
                    "tool_name": "Write",
                    "target_paths": [str(root / "tests" / "test_app.py")],
                    "is_write": True,
                },
            )
            self.assertTrue(ok_t)
            ok_s, _ = evaluate_hook_policy(
                root,
                {
                    "agent_name": "main",
                    "tool_name": "Write",
                    "target_paths": [str(root / "src" / "app.py")],
                    "is_write": True,
                },
            )
            self.assertFalse(ok_s)

            # 4. Explicit "maya" and "rogue" always blocked even when tester holds lock
            for bad_agent in ("maya", "rogue"):
                ok_bad, _ = evaluate_hook_policy(
                    root,
                    {
                        "agent_name": bad_agent,
                        "tool_name": "Write",
                        "target_paths": [str(root / "tests" / "test_app.py")],
                        "is_write": True,
                    },
                )
                self.assertFalse(ok_bad)

    def test_main_shell_writer_acquire_and_release_bounds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Build", "single_writer_owner": None},
            )
            ok_acq, _ = evaluate_hook_policy(
                root,
                {
                    "agent_name": "main",
                    "tool_name": "Bash",
                    "command": "pilot writer acquire backend",
                    "target_paths": [],
                    "is_write": False,
                },
            )
            self.assertTrue(ok_acq)

            ok_bad_acq, _ = evaluate_hook_policy(
                root,
                {
                    "agent_name": "main",
                    "tool_name": "Bash",
                    "command": "pilot writer acquire maya",
                    "target_paths": [],
                    "is_write": False,
                },
            )
            self.assertFalse(ok_bad_acq)

            ok_force, _ = evaluate_hook_policy(
                root,
                {
                    "agent_name": "main",
                    "tool_name": "Bash",
                    "command": "pilot writer release backend --force",
                    "target_paths": [],
                    "is_write": False,
                },
            )
            self.assertFalse(ok_force)

            ok_spoof, _ = evaluate_hook_policy(
                root,
                {
                    "agent_name": "nina",
                    "tool_name": "Bash",
                    "command": "pilot writer acquire leo",
                    "target_paths": [],
                    "is_write": False,
                },
            )
            self.assertFalse(ok_spoof)

    def test_team_brief_acquire_in_discover_vs_build(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent_dir = root / ".agent"
            install_apps(root, ["agy"], python_cmd="pilot")
            write_json_atomic(
                agent_dir / "state.json",
                {"phase": "Discover", "single_writer_owner": None},
            )

            out_disc = io.StringIO()
            with redirect_stdout(out_disc):
                rc_disc = cli_main(
                    [
                        "--root",
                        str(root),
                        "team",
                        "brief",
                        "--agent",
                        "backend",
                        "--objective",
                        "Build API",
                        "--acquire",
                        "--json",
                    ]
                )
            self.assertEqual(rc_disc, 1)
            self.assertFalse(json.loads(out_disc.getvalue())["ok"])

            write_json_atomic(
                agent_dir / "state.json",
                {"phase": "Build", "single_writer_owner": None},
            )
            out_build = io.StringIO()
            with redirect_stdout(out_build):
                rc_build = cli_main(
                    [
                        "--root",
                        str(root),
                        "team",
                        "brief",
                        "--agent",
                        "backend",
                        "--objective",
                        "Build API",
                        "--acquire",
                        "--json",
                    ]
                )
            self.assertEqual(rc_build, 0)
            payload = json.loads(out_build.getvalue())
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["data"]["single_writer_owner"], "backend")
            self.assertIn("synced_skills", payload["data"])
            self.assertEqual(
                read_json(agent_dir / "state.json", {}).get("single_writer_owner"),
                "backend",
            )

    def test_skill_diagnostics_skipped_reasons_and_doctor_missing_skills(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            install_apps(root, ["claude"], python_cmd="pilot")
            res = sync_active_skills(
                root, ["deslop", "nonexistent-skill-xyz"], global_dir=root / "g"
            )
            self.assertIn("nonexistent-skill-xyz", res["skipped"])
            self.assertIn("nonexistent-skill-xyz", res["skipped_reasons"])
            self.assertIn(
                "find-skills", res["skipped_reasons"]["nonexistent-skill-xyz"]
            )

            # Empty skill_dirs -> roster skills missing
            missing = find_missing_roster_skills([root / "empty_skills"])
            self.assertTrue(missing)

            with patch(
                "pilot.skills.find_missing_roster_skills",
                return_value={"backend": ["some-missing-skill"]},
            ):
                doc = run_doctor(root)
            self.assertEqual(
                doc.get("optional_unhydrated_skills"),
                {"backend": ["some-missing-skill"]},
            )

    def test_agy_pretooluse_deny_clean_json_no_stderr(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Discover", "single_writer_owner": None},
            )
            payload = json.dumps(
                {
                    "tool_name": "write_to_file",
                    "tool_input": {"TargetFile": str(root / "src" / "app.py")},
                }
            )
            out = io.StringIO()
            err = io.StringIO()
            with (
                patch("sys.stdin", io.StringIO(payload)),
                redirect_stdout(out),
                redirect_stderr(err),
            ):
                rc = cli_main(["--root", str(root), "hook", "--app", "agy"])
            self.assertEqual(rc, 0)
            self.assertEqual(err.getvalue(), "")
            parsed = json.loads(out.getvalue().strip())
            self.assertEqual(parsed["decision"], "deny")
            self.assertTrue(parsed["reason"])

    def test_merge_worktree_sandbox_gated_by_verifier(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            subprocess.run(
                ["git", "init"], cwd=str(repo), capture_output=True, check=True
            )
            subprocess.run(
                ["git", "config", "user.email", "t@example.com"],
                cwd=str(repo),
                capture_output=True,
                check=True,
            )
            subprocess.run(
                ["git", "config", "user.name", "Test"],
                cwd=str(repo),
                capture_output=True,
                check=True,
            )
            (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
            subprocess.run(
                ["git", "add", "app.py"], cwd=str(repo), capture_output=True, check=True
            )
            subprocess.run(
                ["git", "commit", "-m", "init"],
                cwd=str(repo),
                capture_output=True,
                check=True,
            )

            wt_info = create_worktree_sandbox(repo, "wt-verify")
            wt_dir = Path(wt_info["path"])
            write_json_atomic(
                wt_dir / ".agent" / "state.json",
                {
                    "phase": "Build",
                    "verify_commands": ["python3 -c 'import sys; sys.exit(1)'"],
                },
            )
            (wt_dir / "app.py").write_text("x = 2\n", encoding="utf-8")
            subprocess.run(
                ["git", "add", "app.py"],
                cwd=str(wt_dir),
                capture_output=True,
                check=True,
            )
            subprocess.run(
                ["git", "commit", "-m", "wt change"],
                cwd=str(wt_dir),
                capture_output=True,
                check=True,
            )

            with (
                patch(
                    "pilot.verifier.run_verifier",
                    return_value={"ok": False, "status": "failed"},
                ),
                self.assertRaises(RuntimeError),
            ):
                merge_worktree_sandbox(repo, "wt-verify")
