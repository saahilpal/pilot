"""TDD tests for v2.4 welcome guide in init, install, and SessionStart."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from pilot.cli import main as cli_main
from pilot.session import build_prompt_context
from pilot.storage import write_json_atomic


class TestV24WelcomeAndReadme(unittest.TestCase):
    def test_pilot_init_json_includes_welcome_guide_with_chat_examples(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli_main(
                    [
                        "--root",
                        str(root),
                        "init",
                        "--yes",
                        "--fallback-generic",
                        "--no-global",
                        "--json",
                    ]
                )
            self.assertEqual(rc, 0, buf.getvalue())
            payload = json.loads(buf.getvalue())
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["command"], "init")
            guide = payload["data"].get("welcome_guide", "")
            self.assertIn("15-role AI engineering team", guide)
            self.assertIn("Maya (PM)", guide)
            self.assertIn("Sam (EM)", guide)
            for cmd in (
                "/pilot help",
                "/pilot setup",
                "/pilot status",
                "/pilot plan",
                "/pilot build",
                "/pilot qa",
                "/pilot red",
                "approve all 4 docs",
            ):
                self.assertIn(cmd, guide)

    def test_pilot_install_human_readable_prints_clean_welcome_guide(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli_main(
                    [
                        "--root",
                        str(root),
                        "install",
                        "--app",
                        "generic",
                        "--no-global",
                    ]
                )
            self.assertEqual(rc, 0, buf.getvalue())
            out = buf.getvalue()
            self.assertNotIn("\x1b", out)
            self.assertIn("welcome_guide:", out)
            self.assertIn("15-role AI engineering team", out)
            self.assertIn("How to talk in chat:", out)
            self.assertIn("/pilot help", out)
            self.assertIn("/pilot build", out)

    def test_session_start_and_prompt_context_include_welcome_when_setup_not_done(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Discover", "setup_done": False},
            )
            ctx = build_prompt_context(root, "")
            self.assertIn("15-role AI engineering team", ctx)
            self.assertIn("/pilot help", ctx)

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli_main(
                    ["--root", str(root), "hook", "--app", "agy", "--session-start"]
                )
            self.assertEqual(rc, 0, buf.getvalue())
            payload = json.loads(buf.getvalue())
            self.assertIn("15-role AI engineering team", payload["additionalContext"])
            self.assertIn(
                "/pilot help",
                payload["hookSpecificOutput"]["additionalContext"],
            )

            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Discover", "setup_done": True},
            )
            ctx_done = build_prompt_context(root, "")
            self.assertNotIn("15-role AI engineering team", ctx_done)
