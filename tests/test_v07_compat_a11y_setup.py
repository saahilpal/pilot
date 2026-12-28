"""TDD tests for v0.7: cross-platform Windows quoting, LF line endings, a11y output, and auto setup."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pilot.cli import main as cli_main
from pilot.installer import _quote_cmd, install_apps
from pilot.session import auto_detect_repo_profile


class TestV07CompatA11ySetup(unittest.TestCase):
    def test_quote_cmd_windows_uses_double_quotes_for_spaces(self) -> None:
        with patch("pilot.installer.os.name", "nt"):
            quoted = _quote_cmd([r"C:\Program Files\Python312\python.exe"])
            self.assertEqual(quoted, r'"C:\Program Files\Python312\python.exe"')
        with patch("pilot.installer.os.name", "posix"):
            quoted_posix = _quote_cmd(["/Library/Application Support/pipx/python"])
            self.assertEqual(quoted_posix, "'/Library/Application Support/pipx/python'")

    def test_installer_writes_lf_line_endings_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            install_apps(
                root, ["claude", "codex", "agy", "generic"], python_cmd="python3"
            )
            for rel in (
                ".claude/settings.json",
                ".codex/config.toml",
                ".agents/hooks.json",
                "AGENTS.md",
                "CLAUDE.md",
            ):
                raw = (root / rel).read_bytes()
                self.assertNotIn(b"\r\n", raw, f"CRLF found in {rel}")

    def test_auto_detect_repo_profile_and_setup_auto(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pyproject.toml").write_text(
                "[project]\nname='demo'\n", encoding="utf-8"
            )
            (root / "tests").mkdir()
            (root / "tests" / "test_demo.py").write_text(
                "def test_x(): pass\n", encoding="utf-8"
            )

            profile = auto_detect_repo_profile(root)
            self.assertEqual(profile["repo_type"], "existing")
            self.assertEqual(profile["stack"], "python")
            self.assertIn("unittest", profile["suggested_verify"])

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli_main(["--root", str(root), "setup", "--auto", "--json"])
            self.assertEqual(rc, 0)
            out = json.loads(buf.getvalue())["data"]
            self.assertTrue(out["setup_done"])
            self.assertEqual(out["repo_type"], "existing")

    def test_accessible_output_no_ansi_and_actionable_next_hint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".agent").mkdir()
            buf = io.StringIO()
            with (
                patch.dict(os.environ, {"NO_COLOR": "1"}),
                contextlib.redirect_stdout(buf),
            ):
                rc = cli_main(["--root", str(root), "status"])
            self.assertEqual(rc, 0)
            text = buf.getvalue()
            self.assertIn("[pilot status] OK", text)
            self.assertNotIn("\x1b[", text)
            self.assertIn("next_action:", text)


if __name__ == "__main__":
    unittest.main()
