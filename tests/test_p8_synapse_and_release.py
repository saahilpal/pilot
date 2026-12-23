"""Unit tests for P8 Synapse integration, MCP registration, git exclude, and Windows checks."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from pilot.installer import check_windows_hook_compatibility
from pilot.storage import read_json
from pilot.synapse import (
    build_fallback_repo_map,
    ensure_synap_git_excluded,
    plan_targeted_reads,
    record_synapse_choice,
    register_synapse_mcp_for_apps,
    should_offer_synapse,
)


class TestP8SynapseAndRelease(unittest.TestCase):
    def test_synapse_offer_once_and_choice_recorded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            agent_dir = Path(tmp) / ".agent"
            agent_dir.mkdir()

            self.assertTrue(should_offer_synapse(agent_dir))

            record_synapse_choice(agent_dir, accepted=True)
            state = read_json(agent_dir / "state.json", {})
            self.assertIs(state.get("synapse_offered"), True)
            self.assertIs(state.get("synapse_enabled"), True)
            self.assertFalse(should_offer_synapse(agent_dir))

    def test_register_synapse_mcp_and_exclude_and_windows_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            root.mkdir()

            register_synapse_mcp_for_apps(root, ["claude", "codex", "agy"])
            for rel_path in (
                ".mcp.json",
                ".codex/config.toml",
                ".agents/mcp_config.json",
            ):
                target = root / rel_path
                self.assertTrue(target.is_file(), f"Missing {rel_path}")
                self.assertIn("synap", target.read_text(encoding="utf-8"))

            (root / ".git" / "info").mkdir(parents=True)
            ensure_synap_git_excluded(root)
            ensure_synap_git_excluded(root)
            exclude_text = (root / ".git" / "info" / "exclude").read_text(
                encoding="utf-8"
            )
            self.assertEqual(exclude_text.count(".synap/"), 1)

            ok, warnings = check_windows_hook_compatibility(
                "python3 -m pilot.cli hook --app codex"
            )
            self.assertEqual((ok, warnings), (True, []))

            ok_bad, warnings_bad = check_windows_hook_compatibility("bash /tmp/hook.sh")
            self.assertFalse(ok_bad)
            self.assertTrue(warnings_bad)

            (root / "pilot").mkdir()
            (root / "pilot" / "cli.py").write_text("# cli\n", encoding="utf-8")
            (root / "pilot" / "other.py").write_text("# other\n", encoding="utf-8")
            repo_map = build_fallback_repo_map(root)
            self.assertIn("pilot/cli.py", repo_map)

            targeted = plan_targeted_reads(root, ["cli"])
            self.assertIn("pilot/cli.py", targeted)
            self.assertNotIn("pilot/other.py", targeted)


if __name__ == "__main__":
    unittest.main()
