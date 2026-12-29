"""Cross-agent compatibility tests for Codex, Claude, Agy, and Generic adapters/installer."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pilot.adapters.agy import AgyAdapter
from pilot.adapters.codex import CodexAdapter
from pilot.adapters.generic import GenericAdapter
from pilot.cli import main as cli_main
from pilot.installer import install_apps, resolve_hook_runner


class TestV25CrossAgentCompat(unittest.TestCase):
    def test_codex_config_toml_features_and_matcher_grouped_hooks(self) -> None:
        adapter = CodexAdapter()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = adapter.build_config_files("python3", root)
            toml_text = files[root / ".codex" / "config.toml"]
            self.assertIn("[features]", toml_text)
            self.assertIn("codex_hooks = true", toml_text)
            self.assertNotIn("[hooks]", toml_text)

            hooks_data = json.loads(files[root / ".codex" / "hooks.json"])
            for event_name in (
                "PreToolUse",
                "PostToolUse",
                "UserPromptSubmit",
                "SessionStart",
            ):
                entries = hooks_data["hooks"][event_name]
                self.assertEqual(len(entries), 1)
                self.assertEqual(entries[0]["matcher"], ".*")
                self.assertEqual(entries[0]["hooks"][0]["type"], "command")
                self.assertIn("hook --app codex", entries[0]["hooks"][0]["command"])

        ev = adapter.normalize_hook(
            {
                "hook_event_name": "PostToolUse",
                "tool_name": "apply_patch",
                "arguments": {"path": "pilot/cli.py"},
            }
        )
        self.assertEqual(ev.lifecycle, "PostToolUse")

    def test_agy_detect_ignores_bare_agents_skills_folder(self) -> None:
        adapter = AgyAdapter()
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            proj = Path(tmp) / "proj"
            (home / ".gemini").mkdir(parents=True)
            (proj / ".agents" / "skills" / "pilot").mkdir(parents=True)
            with patch("pilot.adapters.agy.shutil.which", return_value=None):
                self.assertFalse(adapter.detect(home, proj))
                (proj / ".agents" / "hooks.json").write_text("{}", encoding="utf-8")
                self.assertTrue(adapter.detect(home, proj))
                (proj / ".agents" / "hooks.json").unlink()
                (home / ".gemini" / "antigravity").mkdir()
                self.assertTrue(adapter.detect(home, proj))

    def test_claude_settings_json_deep_merges_preserving_user_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            claude_dir = root / ".claude"
            claude_dir.mkdir(parents=True)
            settings_path = claude_dir / "settings.json"
            settings_path.write_text(
                json.dumps(
                    {
                        "permissions": {"allow": ["Bash(git status:*)"]},
                        "env": {"MY_VAR": "1"},
                        "hooks": {"Notification": [{"matcher": ".*", "hooks": []}]},
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            install_apps(root, ["claude"], python_cmd="python3")
            merged = json.loads(settings_path.read_text(encoding="utf-8"))
            self.assertEqual(merged["permissions"], {"allow": ["Bash(git status:*)"]})
            self.assertEqual(merged["env"], {"MY_VAR": "1"})
            self.assertIn("Notification", merged["hooks"])
            self.assertIn("PreToolUse", merged["hooks"])

    def test_claude_md_and_agents_md_preserve_user_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            claude_md = root / "CLAUDE.md"
            agents_md = root / "AGENTS.md"
            claude_md.write_text("# My Repo\n\nCustom rule 1.\n", encoding="utf-8")
            agents_md.write_text(
                "# Header\n\n<!-- PILOT:START -->\nold\n<!-- PILOT:END -->\n\n# Footer\n",
                encoding="utf-8",
            )
            install_apps(root, ["claude", "codex"], python_cmd="python3")

            claude_text = claude_md.read_text(encoding="utf-8")
            self.assertIn("# My Repo", claude_text)
            self.assertIn("Custom rule 1.", claude_text)
            self.assertIn("<!-- PILOT:START -->", claude_text)
            self.assertIn("<!-- PILOT:END -->", claude_text)

            agents_text = agents_md.read_text(encoding="utf-8")
            self.assertIn("# Header", agents_text)
            self.assertIn("# Footer", agents_text)
            self.assertNotIn("\nold\n", agents_text)
            self.assertIn("# Pilot (Codex CLI)", agents_text)

    def test_pilot_init_empty_repo_falls_back_to_generic_and_cursor_copilot(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".cursor").mkdir()
            (root / ".github").mkdir()
            with patch("pilot.handlers.ops.detect_apps", return_value=[]):
                rc = cli_main(["--root", str(root), "init", "--no-global"])
            self.assertEqual(rc, 0)
            self.assertTrue((root / "AGENTS.md").is_file())
            self.assertTrue(
                (root / ".agents" / "skills" / "pilot" / "SKILL.md").is_file()
            )
            self.assertTrue((root / ".cursor" / "rules" / "pilot.mdc").is_file())
            self.assertTrue((root / ".github" / "copilot-instructions.md").is_file())

            # Without .cursor/.github, GenericAdapter should not create them
            with tempfile.TemporaryDirectory() as tmp2:
                root2 = Path(tmp2)
                files = GenericAdapter().build_config_files("python3", root2)
                self.assertNotIn(root2 / ".cursor" / "rules" / "pilot.mdc", files)
                self.assertNotIn(root2 / ".github" / "copilot-instructions.md", files)

    def test_resolve_hook_runner_prefers_pilot_when_on_path(self) -> None:
        with (
            patch("pilot.installer.shutil.which", return_value="/usr/local/bin/pilot"),
            patch("pilot.installer.subprocess.run") as mock_run,
        ):
            mock_run.return_value.returncode = 0
            self.assertEqual(resolve_hook_runner(), "pilot")
            self.assertEqual(resolve_hook_runner("python3"), "python3 -m pilot.cli")


if __name__ == "__main__":
    unittest.main()
