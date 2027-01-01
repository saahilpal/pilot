"""TDD tests for v1.5 Round 1 critical security & UX fixes."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from pilot.cli import main as cli_main
from pilot.git_ops import create_worktree_sandbox
from pilot.security import evaluate_hook_policy
from pilot.storage import write_json_atomic


class TestV15Round1Fixes(unittest.TestCase):
    def test_spoofed_user_agent_in_hook_cannot_bypass_protected_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Build", "single_writer_owner": "backend"},
            )
            for protected_target in (
                ".agent/approvals.json",
                ".claude/settings.json",
                ".env",
                "tests/test_bypass.py",
            ):
                payload = json.dumps(
                    {
                        "hook_event_name": "PreToolUse",
                        "agent_name": "user",
                        "tool_name": "Write",
                        "tool_input": {"file_path": protected_target},
                    }
                )
                err = io.StringIO()
                with patch("sys.stdin", io.StringIO(payload)), redirect_stderr(err):
                    rc = cli_main(["--root", str(root), "hook", "--app", "claude"])
                self.assertEqual(
                    rc,
                    2,
                    f"Spoofed agent_name='user' must not bypass {protected_target}; stderr={err.getvalue()}",
                )

    def test_main_and_other_agents_cannot_write_outside_project_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Build", "single_writer_owner": "backend"},
            )
            for agent in ("main", "nina"):
                ok, reason = evaluate_hook_policy(
                    root,
                    {
                        "agent_name": agent,
                        "is_write": True,
                        "target_paths": ["/tmp/outside.py"],
                    },
                )
                self.assertFalse(
                    ok,
                    f"Expected {agent} write outside project_root blocked, got: {reason}",
                )
                ok_rel, reason_rel = evaluate_hook_policy(
                    root,
                    {
                        "agent_name": agent,
                        "is_write": True,
                        "target_paths": ["../outside.py"],
                    },
                )
                self.assertFalse(
                    ok_rel,
                    f"Expected {agent} relative escape blocked, got: {reason_rel}",
                )

    def test_create_worktree_sandbox_rejects_traversal_and_dot_before_git(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            with patch("pilot.git_ops._git") as mock_git:
                for bad_name in ("../../evil", "..", ".hidden", ".git"):
                    with self.assertRaises(ValueError) as ctx:
                        create_worktree_sandbox(repo, bad_name)
                    self.assertEqual(str(ctx.exception), "Invalid worktree name.")
                mock_git.assert_not_called()

    def test_status_and_doctor_on_empty_dir_report_uninitialized_and_suggest_init(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            empty_root = Path(tmp)

            out_status_json = io.StringIO()
            with redirect_stdout(out_status_json):
                rc_s = cli_main(["--root", str(empty_root), "status", "--json"])
            self.assertEqual(rc_s, 0)
            status_payload = json.loads(out_status_json.getvalue())
            self.assertIs(status_payload["data"]["initialized"], False)

            out_status_txt = io.StringIO()
            with redirect_stdout(out_status_txt):
                cli_main(["--root", str(empty_root), "status"])
            self.assertIn("pilot init", out_status_txt.getvalue())

            out_doc_json = io.StringIO()
            with redirect_stdout(out_doc_json):
                cli_main(["--root", str(empty_root), "doctor", "--json"])
            doc_payload = json.loads(out_doc_json.getvalue())
            self.assertIs(doc_payload["data"]["initialized"], False)

            out_doc_txt = io.StringIO()
            with redirect_stdout(out_doc_txt):
                cli_main(["--root", str(empty_root), "doctor"])
            self.assertIn("pilot init", out_doc_txt.getvalue())

    def test_init_help_includes_flag_descriptions(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out):
            with self.assertRaises(SystemExit) as ctx:
                cli_main(["init", "--help"])
            self.assertEqual(ctx.exception.code, 0)
        help_text = out.getvalue()
        for flag in (
            "--app",
            "--no-global",
            "--fallback-generic",
            "--use-case",
            "--profile",
            "--json",
        ):
            self.assertIn(flag, help_text)
        self.assertIn("Target host app", help_text)
        self.assertIn("Preset workflow use case", help_text)
        self.assertIn("Agent team profile", help_text)


if __name__ == "__main__":
    unittest.main()
