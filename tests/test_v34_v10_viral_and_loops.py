"""v1.0 viral & loop-closure tests: Stop hooks, infra/DB deny-list, handover nudge, and demo."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from pilot.adapters.claude import ClaudeAdapter
from pilot.adapters.codex import CodexAdapter
from pilot.cli import main as cli_main
from pilot.security import evaluate_hook_policy
from pilot.session import process_user_prompt_hook
from pilot.storage import append_event, read_json, write_json_atomic


class TestV34V10ViralAndLoops(unittest.TestCase):
    def test_claude_and_codex_adapters_include_stop_hook(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            claude_files = ClaudeAdapter().build_config_files("python3", root)
            codex_files = CodexAdapter().build_config_files("python3", root)

            claude_settings = json.loads(
                claude_files[root / ".claude" / "settings.json"]
            )
            codex_hooks = json.loads(codex_files[root / ".codex" / "hooks.json"])

            self.assertIn("Stop", claude_settings["hooks"])
            self.assertIn("Stop", codex_hooks["hooks"])
            self.assertIn(
                "--stop",
                claude_settings["hooks"]["Stop"][0]["hooks"][0]["command"],
            )
            self.assertIn(
                "--stop",
                codex_hooks["hooks"]["Stop"][0]["hooks"][0]["command"],
            )

    def test_stop_hook_blocks_unverified_build_and_allows_after_verify_or_active(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent_dir = root / ".agent"
            write_json_atomic(
                agent_dir / "state.json",
                {
                    "phase": "Build",
                    "single_writer_owner": "backend",
                    "active_run_id": "run1",
                },
            )
            append_event(
                agent_dir,
                "run1",
                "hook:claude",
                {"allowed": True, "is_write": True},
            )

            prev_cwd = os.getcwd()
            os.chdir(root)
            try:
                for app in ("claude", "codex"):
                    buf = io.StringIO()
                    with (
                        patch("sys.stdin", io.StringIO(json.dumps({"cwd": str(root)}))),
                        redirect_stdout(buf),
                    ):
                        rc = cli_main(["hook", "--app", app, "--stop"])
                    self.assertEqual(rc, 0)
                    out = json.loads(buf.getvalue())
                    self.assertEqual(out["decision"], "block")
                    self.assertEqual(
                        out["reason"], "Run pilot verify before finishing Build."
                    )

                    buf_active = io.StringIO()
                    with (
                        patch(
                            "sys.stdin",
                            io.StringIO(
                                json.dumps({"cwd": str(root), "stop_hook_active": True})
                            ),
                        ),
                        redirect_stdout(buf_active),
                    ):
                        rc_active = cli_main(["hook", "--app", app, "--stop"])
                    self.assertEqual(rc_active, 0)
                    raw_active = buf_active.getvalue().strip()
                    self.assertEqual(json.loads(raw_active) if raw_active else {}, {})

                append_event(agent_dir, "run1", "verify", {"ok": True})

                for app in ("claude", "codex"):
                    buf_done = io.StringIO()
                    with (
                        patch("sys.stdin", io.StringIO(json.dumps({"cwd": str(root)}))),
                        redirect_stdout(buf_done),
                    ):
                        rc_done = cli_main(["hook", "--app", app, "--stop"])
                    self.assertEqual(rc_done, 0)
                    raw_done = buf_done.getvalue().strip()
                    self.assertEqual(json.loads(raw_done) if raw_done else {}, {})
            finally:
                os.chdir(prev_cwd)

    def test_infra_and_db_destructive_cli_denied(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Build", "single_writer_owner": "backend"},
            )
            cmds = (
                "terraform destroy",
                "kubectl delete pod foo",
                "aws s3 rm s3://b --recursive",
                "dropdb prod",
                "docker system prune -af",
            )
            for cmd in cmds:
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

    def test_auto_handover_context_rot_nudge_fires_once_per_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent_dir = root / ".agent"
            write_json_atomic(
                agent_dir / "state.json",
                {
                    "phase": "Build",
                    "single_writer_owner": "backend",
                    "active_run_id": "run1",
                    "setup_done": True,
                },
            )
            events_path = agent_dir / "runs" / "run1" / "events.jsonl"
            events_path.parent.mkdir(parents=True, exist_ok=True)
            events_path.write_text("x" * 33000 + "\n", encoding="utf-8")

            cue = "Context high — run 'pilot docs handover' and open a fresh session."
            ctx1 = process_user_prompt_hook(
                root, agent_dir, "continue work", session_id="sess-1"
            )
            self.assertIn(cue, ctx1)

            cache = read_json(agent_dir / ".prompt_cache.json", {})
            self.assertTrue(cache.get("handover_nudged"))

            ctx2 = process_user_prompt_hook(
                root, agent_dir, "next turn", session_id="sess-1"
            )
            self.assertNotIn(cue, ctx2)

    def test_pilot_demo_json_succeeds_and_leaves_repo_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            caller_root = Path(tmp)
            prev_cwd = os.getcwd()
            os.chdir(caller_root)
            try:
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = cli_main(["demo", "--json"])
            finally:
                os.chdir(prev_cwd)

            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertTrue(payload["ok"])
            data = payload["data"]
            self.assertTrue(data["ok"])
            self.assertTrue(data["blocked_test_gaming"]["blocked"])
            self.assertTrue(data["blocked_git_reset"]["blocked"])
            self.assertTrue(data["sandboxed_verify"]["ok"])
            self.assertEqual(list(caller_root.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
