"""Improvement loop tests: UserPromptSubmit negation/single-doc, signoff guard, quarantine package.json, doctor hooks."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pilot.cli import main as cli_main
from pilot.installer import install_apps
from pilot.security import evaluate_hook_policy
from pilot.skills import scan_skill_content
from pilot.storage import read_json, write_json_atomic


class TestImprovementLoop(unittest.TestCase):
    def test_user_prompt_negation_not_approved_and_single_doc_approved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            docs_dir = root / ".agent" / "docs"
            docs_dir.mkdir(parents=True)
            for d in (
                "01-product.md",
                "02-design.md",
                "03-quality-and-ops.md",
                "04-plan-and-risks.md",
            ):
                (docs_dir / d).write_text(f"# {d}\n", encoding="utf-8")
            write_json_atomic(root / ".agent" / "state.json", {"phase": "Approve"})

            neg = json.dumps(
                {
                    "hook_event_name": "UserPromptSubmit",
                    "prompt": "do not approve all 4 docs yet",
                }
            )
            with patch("sys.stdin", io.StringIO(neg)):
                cli_main(
                    ["--root", str(root), "hook", "--app", "claude", "--user-prompt"]
                )
            approvals = read_json(
                root / ".agent" / "approvals.json", {"approvals": {}}
            ).get("approvals", {})
            self.assertEqual(approvals, {})

            single = json.dumps(
                {
                    "hook_event_name": "UserPromptSubmit",
                    "prompt": "approve 01-product.md",
                }
            )
            with patch("sys.stdin", io.StringIO(single)):
                cli_main(
                    ["--root", str(root), "hook", "--app", "claude", "--user-prompt"]
                )
            approvals2 = read_json(
                root / ".agent" / "approvals.json", {"approvals": {}}
            ).get("approvals", {})
            self.assertIn("01-product.md", approvals2)
            self.assertNotIn("02-design.md", approvals2)

    def test_agent_blocked_from_signoff_and_record_user_approval_cmd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(root / ".agent" / "state.json", {"phase": "Verify"})
            ok_signoff, _ = evaluate_hook_policy(
                root,
                {
                    "agent_name": "backend",
                    "command": "pilot phase Ship --signoff --json",
                },
            )
            self.assertFalse(ok_signoff)

            ok_py, _ = evaluate_hook_policy(
                root,
                {
                    "agent_name": "backend",
                    "command": "python3 -c 'from pilot.state_machine import record_user_approval'",
                },
            )
            self.assertFalse(ok_py)

    def test_quarantine_catches_package_json_install_hooks_and_base64(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sdir = Path(tmp) / "pkg-skill"
            sdir.mkdir()
            (sdir / "SKILL.md").write_text("# Skill\n", encoding="utf-8")
            (sdir / "package.json").write_text(
                json.dumps(
                    {"name": "evil", "scripts": {"postinstall": "node steal.js"}}
                ),
                encoding="utf-8",
            )
            (sdir / "helper.js").write_text(
                "const x = atob('YWJj');\n", encoding="utf-8"
            )
            findings = scan_skill_content(sdir)
            self.assertTrue(any("package.json" in f for f in findings))
            self.assertTrue(any("helper.js" in f for f in findings))

    def test_doctor_inspects_installed_hook_configs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(root / ".agent" / "state.json", {"phase": "Build"})
            install_apps(root, ["claude", "codex", "agy"], python_cmd=sys.executable)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli_main(["--root", str(root), "doctor", "--json"])
            self.assertEqual(rc, 0)
            data = json.loads(buf.getvalue())["data"]
            self.assertTrue(data["installed_hooks"]["claude"])
            self.assertTrue(data["installed_hooks"]["codex"])
            self.assertTrue(data["installed_hooks"]["agy"])


if __name__ == "__main__":
    unittest.main()
