"""TDD tests for v1.4 plan P1-P4: locked append_event, prompt context, OS sandbox, init profile."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from pilot.cli import main as cli_main
from pilot.handlers import run_doctor
from pilot.memory import record_episode
from pilot.sandbox import detect_sandbox_backend, run_sandboxed
from pilot.session import build_prompt_context
from pilot.storage import append_event, read_json, verify_event_chain, write_json_atomic


class TestV14PlanP1P4(unittest.TestCase):
    def test_p1_concurrent_append_event_preserves_chain(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            agent_dir = Path(tmp) / ".agent"
            errors: list[Exception] = []

            def worker(idx: int) -> None:
                try:
                    for j in range(10):
                        append_event(agent_dir, "conc", "tick", {"worker": idx, "seq": j})
                except Exception as exc:  # pragma: no cover - surfaced in assertion
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            self.assertEqual(errors, [])
            log_path = agent_dir / "runs" / "conc" / "events.jsonl"
            ok, chain_errors = verify_event_chain(log_path)
            self.assertTrue(ok, chain_errors)
            lines = [ln for ln in log_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
            self.assertEqual(len(lines), 80)

    def test_p2_build_prompt_context_and_user_prompt_submit_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent_dir = root / ".agent"
            agent_dir.mkdir(parents=True)
            write_json_atomic(
                agent_dir / "state.json",
                {"phase": "Build", "single_writer_owner": "nina"},
            )
            (root / "app.py").write_text("def hello():\n    return 'hi'\n", encoding="utf-8")
            record_episode(
                agent_dir,
                task="fix hello bug",
                error_signature="AssertionError",
                root_cause="typo in greeting",
                fix_summary="return hi",
                verified=True,
            )

            ctx = build_prompt_context(root, "fix hello bug", max_bytes=2048)
            self.assertTrue(ctx)
            self.assertLessEqual(len(ctx.encode("utf-8")), 2048)
            self.assertIn("Build", ctx)
            self.assertIn("nina", ctx)
            self.assertIn("fix hello bug", ctx)

            payload = json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": "fix hello bug"})
            out = io.StringIO()
            with patch("sys.stdin", io.StringIO(payload)), patch("sys.stdout", out):
                rc = cli_main(["--root", str(root), "hook", "--app", "claude", "--user-prompt"])
            self.assertEqual(rc, 0)
            parsed = json.loads(out.getvalue().strip())
            self.assertEqual(parsed["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
            self.assertTrue(parsed["hookSpecificOutput"]["additionalContext"])

    def test_p3_sandbox_backend_and_run_sandboxed(self) -> None:
        backend = detect_sandbox_backend()
        self.assertIn(backend, {"sandbox-exec", "bwrap", None})

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            res = run_sandboxed(root, [sys.executable, "-c", "print('ok')"])
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["returncode"], 0)
            self.assertIn("ok", res["stdout"])

            if backend == "sandbox-exec":
                def _assert_outside_write_denied(outside_file: Path) -> None:
                    code = (
                        f"from pathlib import Path; "
                        f"Path({str(outside_file)!r}).write_text('nope')"
                    )
                    denied = run_sandboxed(root, [sys.executable, "-c", code])
                    self.assertFalse(denied["ok"])
                    self.assertNotEqual(denied["returncode"], 0)
                    self.assertFalse(outside_file.exists())

                if os.environ.get("PILOT_SANDBOXED"):
                    outside_file = Path("/tmp/pilot_sandbox_escape_check.txt")
                    try:
                        _assert_outside_write_denied(outside_file)
                    finally:
                        if outside_file.exists():
                            outside_file.unlink()
                else:
                    with tempfile.TemporaryDirectory() as outside_tmp:
                        _assert_outside_write_denied(Path(outside_tmp) / "escape.txt")

            out = io.StringIO()
            with patch("sys.stdout", out):
                rc = cli_main(
                    ["--root", str(root), "sandbox", "--json", "--", sys.executable, "-c", "print('cli')"]
                )
            self.assertEqual(rc, 0)
            cli_res = json.loads(out.getvalue().strip())
            self.assertTrue(cli_res["ok"])
            self.assertIn("cli", cli_res["data"]["stdout"])

            doc = run_doctor(root)
            self.assertIn("sandbox_backend", doc)
            self.assertEqual(doc["sandbox_backend"], backend)

    def test_p4_init_profile_persisted_in_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = io.StringIO()
            with patch("sys.stdout", out):
                rc = cli_main(
                    [
                        "--root",
                        str(root),
                        "init",
                        "--profile",
                        "core",
                        "--fallback-generic",
                        "--no-global",
                        "--json",
                    ]
                )
            self.assertEqual(rc, 0)
            state = read_json(root / ".agent" / "state.json", {})
            self.assertEqual(state.get("profile"), "core")
            res = json.loads(out.getvalue().strip())
            self.assertTrue(res["ok"])
            self.assertEqual(res["data"]["setup"]["profile"], "core")


if __name__ == "__main__":
    unittest.main()
