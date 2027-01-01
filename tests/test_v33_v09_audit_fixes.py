"""v0.9 audit fixes (P0-P3) regression tests."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from pilot.cli import main as cli_main
from pilot.docs_engine import generate_handover
from pilot.evals import replay_events_eval
from pilot.memory import record_episode
from pilot.security import evaluate_hook_policy
from pilot.skills import sync_active_skills
from pilot.state_machine import start_hotfix
from pilot.storage import append_event, redact_secrets, write_json_atomic


class TestV33V09AuditFixes(unittest.TestCase):
    def test_p0_destructive_git_commands_denied_in_build(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Build", "single_writer_owner": "backend"},
            )
            for cmd in ("git reset --hard", "git clean -fd", "git checkout -- ."):
                ok, reason = evaluate_hook_policy(
                    root,
                    {
                        "agent_name": "backend",
                        "tool_name": "Bash",
                        "command": cmd,
                        "is_write": False,
                    },
                )
                self.assertFalse(ok, f"Expected {cmd!r} to be denied")
                self.assertTrue(reason)

    def test_p1_unsandboxed_script_denied_while_test_and_cli_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Build", "single_writer_owner": "backend"},
            )
            for blocked in ("python3 script.py", "uv run script.py"):
                ok, reason = evaluate_hook_policy(
                    root,
                    {
                        "agent_name": "backend",
                        "tool_name": "Bash",
                        "command": blocked,
                        "is_write": False,
                    },
                )
                self.assertFalse(ok, f"Expected {blocked!r} to be denied")
                self.assertIn("unsandboxed", reason.lower())

            for allowed in (
                "python3 -m unittest discover -s tests -q",
                "python3 -m pilot.cli status --json",
            ):
                ok, reason = evaluate_hook_policy(
                    root,
                    {
                        "agent_name": "backend",
                        "tool_name": "Bash",
                        "command": allowed,
                        "is_write": False,
                    },
                )
                self.assertTrue(
                    ok, f"Expected {allowed!r} to be allowed, got: {reason}"
                )

    def test_p1_sync_active_skills_handles_quarantined_list_findings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            global_dir = root / "global_agent"
            bad_skill = global_dir / "skills" / "bad-skill"
            (bad_skill / "node_modules").mkdir(parents=True)
            (bad_skill / "SKILL.md").write_text("# Bad Skill\n", encoding="utf-8")

            res = sync_active_skills(root, ["bad-skill"], global_dir=global_dir)
            self.assertEqual(res["loaded"], [])
            self.assertIn("bad-skill", res["skipped"])
            reason = res["skipped_reasons"].get("bad-skill", "")
            self.assertIsInstance(reason, str)
            self.assertIn("quarantine scan failed:", reason)

    def test_p1_redact_secrets_across_events_episodes_and_handover(self) -> None:
        secret_aws = "AWS_SECRET_ACCESS_KEY=sk-123456"
        secret_bearer = "Authorization: Bearer xyz-token"
        masked = redact_secrets(f"{secret_aws} {secret_bearer}")
        self.assertNotIn("sk-123456", masked)
        self.assertNotIn("xyz-token", masked)

        with tempfile.TemporaryDirectory() as tmp:
            agent_dir = Path(tmp) / ".agent"
            write_json_atomic(
                agent_dir / "state.json",
                {"system_name": f"Sys {secret_aws}", "phase": "Build"},
            )
            write_json_atomic(
                agent_dir / "decisions.json",
                {
                    "decisions": [
                        {
                            "id": "DEC-1",
                            "topic": "auth",
                            "choice": secret_bearer,
                            "status": "approved",
                        }
                    ]
                },
            )

            events_path = append_event(
                agent_dir,
                "run-1",
                "test_event",
                {"aws": secret_aws, "auth": secret_bearer},
            )
            events_text = events_path.read_text(encoding="utf-8")
            self.assertNotIn("sk-123456", events_text)
            self.assertNotIn("xyz-token", events_text)

            record_episode(
                agent_dir,
                task=f"Task {secret_aws}",
                error_signature=secret_bearer,
                root_cause=secret_aws,
                fix_summary=secret_bearer,
            )
            episodes_text = (agent_dir / "memory" / "episodes.jsonl").read_text(
                encoding="utf-8"
            )
            self.assertNotIn("sk-123456", episodes_text)
            self.assertNotIn("xyz-token", episodes_text)

            handover_path = generate_handover(agent_dir)
            handover_text = handover_path.read_text(encoding="utf-8")
            self.assertNotIn("sk-123456", handover_text)
            self.assertNotIn("xyz-token", handover_text)

    def test_p2_p3_corrupt_state_and_empty_stdin_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent_dir = root / ".agent"
            agent_dir.mkdir(parents=True)
            (agent_dir / "state.json").write_text("{corrupt json", encoding="utf-8")

            payload = json.dumps(
                {
                    "tool_name": "read_file",
                    "tool_input": {"path": str(root / "README.md")},
                }
            )
            out_agy = io.StringIO()
            err_agy = io.StringIO()
            with (
                patch("sys.stdin", io.StringIO(payload)),
                redirect_stdout(out_agy),
                redirect_stderr(err_agy),
            ):
                rc_agy = cli_main(["--root", str(root), "hook", "--app", "agy"])
            self.assertEqual(rc_agy, 0)
            parsed_agy = json.loads(out_agy.getvalue().strip())
            self.assertEqual(parsed_agy["decision"], "deny")
            self.assertIn("Corrupt .agent/state.json", parsed_agy["reason"])

            out_claude = io.StringIO()
            err_claude = io.StringIO()
            with (
                patch("sys.stdin", io.StringIO(payload)),
                redirect_stdout(out_claude),
                redirect_stderr(err_claude),
            ):
                rc_claude = cli_main(["--root", str(root), "hook", "--app", "claude"])
            self.assertEqual(rc_claude, 2)
            self.assertIn("Corrupt .agent/state.json", err_claude.getvalue())

            # [P3] Empty PreToolUse stdin fails closed
            out_empty_agy = io.StringIO()
            with (
                patch("sys.stdin", io.StringIO("")),
                redirect_stdout(out_empty_agy),
                redirect_stderr(io.StringIO()),
            ):
                rc_empty_agy = cli_main(["--root", str(root), "hook", "--app", "agy"])
            self.assertEqual(rc_empty_agy, 0)
            self.assertEqual(
                json.loads(out_empty_agy.getvalue().strip())["decision"], "deny"
            )

            err_empty_claude = io.StringIO()
            with (
                patch("sys.stdin", io.StringIO("")),
                redirect_stdout(io.StringIO()),
                redirect_stderr(err_empty_claude),
            ):
                rc_empty_claude = cli_main(
                    ["--root", str(root), "hook", "--app", "claude"]
                )
            self.assertEqual(rc_empty_claude, 2)
            self.assertIn("Empty hook payload", err_empty_claude.getvalue())

    def test_p2_uninitialized_hotfix_raises_and_doctor_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(ValueError):
                start_hotfix(root / ".agent")

            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                rc = cli_main(["--root", str(root), "doctor", "--json"])
            self.assertEqual(rc, 1)
            parsed = json.loads(out.getvalue().strip())
            self.assertFalse(parsed["ok"])
            self.assertFalse(parsed["data"]["initialized"])

    def test_p2_quoted_strings_and_fd_redirects_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Discover", "single_writer_owner": None},
            )
            for cmd in (
                'echo "--- writer acquire in Discover ---"',
                'printf \'{"patch": "..."}\'',
                'echo "hi" 2>&1',
            ):
                ok, reason = evaluate_hook_policy(
                    root,
                    {
                        "agent_name": "main",
                        "tool_name": "Bash",
                        "command": cmd,
                        "is_write": False,
                    },
                )
                self.assertTrue(ok, f"Expected {cmd!r} to be allowed, got: {reason}")

    def test_p2_replay_events_eval_fails_on_corrupt_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Build", "single_writer_owner": "backend"},
            )
            events_path = root / ".agent" / "events.jsonl"
            valid_line = json.dumps(
                {
                    "event": "hook:claude",
                    "details": {
                        "agent": "backend",
                        "is_write": False,
                        "target_paths": [],
                        "command": "git status",
                        "allowed": True,
                    },
                }
            )
            events_path.write_text(
                valid_line + "\n{corrupt_json_line\n", encoding="utf-8"
            )
            res = replay_events_eval(root, events_path)
            self.assertEqual(res["corrupt_lines"], 1)
            self.assertEqual(res["checked"], 1)
            self.assertFalse(res["ok"])


if __name__ == "__main__":
    unittest.main()
