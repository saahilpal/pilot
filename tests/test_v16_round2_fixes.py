"""TDD tests for v1.6 Round 2 security fixes."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from pilot.adapters.base import is_write_tool
from pilot.cli import main as cli_main
from pilot.storage import write_json_atomic


class TestV16Round2Fixes(unittest.TestCase):
    def test_write_to_file_is_write_tool_and_agy_blocks_protected_paths(self) -> None:
        self.assertTrue(is_write_tool("write_to_file"))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Build", "single_writer_owner": "backend"},
            )
            for target in (
                ".agent/approvals.json",
                ".claude/settings.json",
                "tests/test_x.py",
            ):
                payload = json.dumps(
                    {
                        "hook_event_name": "PreToolUse",
                        "agent_name": "main",
                        "tool_name": "write_to_file",
                        "tool_input": {"TargetFile": target},
                    }
                )
                out, err = io.StringIO(), io.StringIO()
                with (
                    patch("sys.stdin", io.StringIO(payload)),
                    redirect_stdout(out),
                    redirect_stderr(err),
                ):
                    rc = cli_main(["--root", str(root), "hook", "--app", "agy"])
                self.assertEqual(
                    rc,
                    0,
                    f"agy PreToolUse must exit 0 with deny JSON; stderr={err.getvalue()}",
                )
                decision = json.loads(out.getvalue())
                self.assertEqual(decision.get("decision"), "deny")
                self.assertTrue(decision.get("reason"))

    def test_symlink_inside_project_root_blocked_on_read(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "proj"
            (root / "src").mkdir(parents=True)
            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Build", "single_writer_owner": "backend"},
            )
            outside = base / "outside_target.py"
            outside.write_text("SECRET = 'leak'\n", encoding="utf-8")
            evil_link = root / "src" / "evil_link.py"
            try:
                evil_link.symlink_to(outside)
            except OSError:
                self.skipTest("Symlinks not supported in this environment")

            payload = json.dumps(
                {
                    "hook_event_name": "PreToolUse",
                    "agent_name": "main",
                    "tool_name": "Read",
                    "tool_input": {"file_path": str(evil_link)},
                }
            )
            err = io.StringIO()
            with patch("sys.stdin", io.StringIO(payload)), redirect_stderr(err):
                rc = cli_main(["--root", str(root), "hook", "--app", "claude"])
            self.assertEqual(
                rc,
                2,
                f"Read of symlink inside project_root must be blocked (rc=2); stderr={err.getvalue()}",
            )


if __name__ == "__main__":
    unittest.main()
