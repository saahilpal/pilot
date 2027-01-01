"""P4 tests: 15-role company, categorized skills, vault isolation, Sara setup, and 4 adapters."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pilot.adapters import get_adapter
from pilot.agents import load_company_roster
from pilot.cli import main as cli_main
from pilot.commands import (
    PILOT_CHAT_COMMANDS,
    dispatch_slash_command,
    parse_chat_command,
)
from pilot.installer import install_apps, uninstall_apps
from pilot.security import evaluate_hook_policy
from pilot.session import record_setup_choice, session_start
from pilot.skills import build_skill_catalog, scan_skill_content
from pilot.storage import write_json_atomic


class TestP4CompanyAndAdapters(unittest.TestCase):
    def test_company_roster_and_categorized_skills(self) -> None:
        company = load_company_roster()
        self.assertEqual(len(company), 15)
        self.assertTrue(company["maya"]["human_facing"])
        self.assertTrue(company["sam"]["human_facing"])
        self.assertTrue(company["mike"]["vault_access"])

        repo_skills = (
            Path(__file__).resolve().parent.parent / "pilot" / "data" / "skills"
        )
        catalog = build_skill_catalog([repo_skills])
        names = {item["name"] for item in catalog}
        self.assertIn("ponytail", names)
        self.assertIn("pilot-company", names)

    def test_quarantine_rejects_node_modules_and_scans_mjs_not_md_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sdir = Path(tmp) / "bad-skill"
            (sdir / "node_modules" / "evil").mkdir(parents=True)
            (sdir / "SKILL.md").write_text(
                "# Safe doc\nExample: `eval(x)`\n", encoding="utf-8"
            )
            (sdir / "node_modules" / "evil" / "index.js").write_text(
                "console.log(1)\n", encoding="utf-8"
            )
            findings = scan_skill_content(sdir)
            self.assertTrue(any("node_modules" in f for f in findings))

            mjs_dir = Path(tmp) / "mjs-skill"
            mjs_dir.mkdir()
            (mjs_dir / "SKILL.md").write_text(
                "# Safe doc\nExample: `eval(x)`\n", encoding="utf-8"
            )
            (mjs_dir / "hook.mjs").write_text("eval('bad')\n", encoding="utf-8")
            mjs_findings = scan_skill_content(mjs_dir)
            self.assertTrue(any("hook.mjs" in f for f in mjs_findings))

            doc_only = Path(tmp) / "doc-only"
            doc_only.mkdir()
            (doc_only / "SKILL.md").write_text(
                "# Python\nAvoid `eval()` and `subprocess.run`.\n", encoding="utf-8"
            )
            self.assertEqual(scan_skill_content(doc_only), [])

    def test_chat_commands_and_sara_setup_flow(self) -> None:
        self.assertEqual(len(PILOT_CHAT_COMMANDS), 18)
        self.assertEqual(parse_chat_command("/pilot qa"), "qa")
        self.assertEqual(parse_chat_command("pilot status"), "status")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(root / ".agent" / "state.json", {"phase": "Discover"})
            s1 = session_start(root)
            self.assertEqual(s1["setup_prompt"], "Launch the setup agent?")

            record_setup_choice(root, accepted=False)
            s2 = session_start(root)
            self.assertIsNone(s2["setup_prompt"])

            for cmd in PILOT_CHAT_COMMANDS:
                res = dispatch_slash_command(root, cmd)
                self.assertTrue(res["ok"])

    def test_vault_isolated_to_mike_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Build", "single_writer_owner": "nina"},
            )
            ok_nina, _ = evaluate_hook_policy(
                root,
                {
                    "agent_name": "nina",
                    "is_write": False,
                    "target_paths": [".agent/vault/claude-red/SKILL.md"],
                },
            )
            self.assertFalse(ok_nina)

            ok_mike, _ = evaluate_hook_policy(
                root,
                {
                    "agent_name": "mike",
                    "is_write": False,
                    "target_paths": [".agent/vault/claude-red/SKILL.md"],
                },
            )
            self.assertTrue(ok_mike)

    def test_four_adapters_and_user_prompt_approval(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            docs_dir = root / ".agent" / "docs"
            docs_dir.mkdir(parents=True)
            for doc in (
                "01-product.md",
                "02-design.md",
                "03-quality-and-ops.md",
                "04-plan-and-risks.md",
            ):
                (docs_dir / doc).write_text(f"# {doc}\n", encoding="utf-8")
            write_json_atomic(root / ".agent" / "state.json", {"phase": "Approve"})

            install_apps(
                root, ["claude", "codex", "agy", "generic"], python_cmd=sys.executable
            )
            self.assertTrue((root / ".claude" / "settings.json").is_file())
            self.assertIn(
                "UserPromptSubmit",
                (root / ".claude" / "settings.json").read_text(encoding="utf-8"),
            )
            self.assertTrue((root / ".codex" / "config.toml").is_file())
            self.assertTrue(
                (root / ".agents" / "skills" / "pilot" / "SKILL.md").is_file()
            )
            self.assertTrue((root / "AGENTS.md").is_file())
            self.assertEqual(get_adapter("generic").name, "generic")

            payload = json.dumps(
                {"hook_event_name": "UserPromptSubmit", "prompt": "approve all 4 docs"}
            )
            with patch("sys.stdin", io.StringIO(payload)):
                rc = cli_main(
                    ["--root", str(root), "hook", "--app", "claude", "--user-prompt"]
                )
            self.assertEqual(rc, 0)

            uninstall_apps(root)
            self.assertFalse((root / ".codex" / "config.toml").exists())


if __name__ == "__main__":
    unittest.main()
