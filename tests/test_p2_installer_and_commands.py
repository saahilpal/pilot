"""Unit tests for P2: 12 slash commands, ~/.agent/ global layout, adapters, and live hooks."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from pilot.adapters import get_adapter
from pilot.cli import main as cli_main
from pilot.installer import detect_python_command, install_apps, uninstall_apps
from pilot.storage import write_json_atomic

EXPECTED_COMMANDS = (
    "newproject",
    "status",
    "resume",
    "checkpoint",
    "rollback",
    "hunt-skills",
    "skills",
    "team",
    "memory",
    "decisions",
    "refresh-expert",
    "docs",
    "slop",
)


def _load_specialist_names() -> list[str]:
    index_path = (
        Path(__file__).resolve().parent.parent / "pilot" / "data" / "index.toml"
    )
    data = tomllib.loads(index_path.read_text(encoding="utf-8"))
    return sorted(data["agents"].keys())


class TestP2InstallerAndCommands(unittest.TestCase):
    def test_all_12_slash_commands_exist_and_dispatch(self) -> None:
        from pilot.commands import (
            SLASH_COMMANDS,
            dispatch_slash_command,
            render_slash_command_markdown,
        )

        self.assertEqual(tuple(SLASH_COMMANDS), EXPECTED_COMMANDS)
        self.assertEqual(len(SLASH_COMMANDS), 13)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Discover", "active_run_id": "run-1"},
            )
            res = dispatch_slash_command(root, "status")
            self.assertIsInstance(res, dict)
            self.assertTrue(res.get("ok"))

        for name in EXPECTED_COMMANDS:
            md = render_slash_command_markdown(name)
            self.assertIsInstance(md, str)
            self.assertTrue(md.strip(), f"Empty markdown for slash command {name}")

    def test_global_agent_layout_and_policy_created(self) -> None:
        from pilot.installer import init_global_layout

        specialists = _load_specialist_names()
        self.assertEqual(len(specialists), 14)

        with tempfile.TemporaryDirectory() as tmp:
            global_dir = Path(tmp) / ".agent"
            init_global_layout(global_dir)

            self.assertTrue((global_dir / "index.toml").is_file())
            self.assertTrue((global_dir / "skills").is_dir())
            self.assertTrue((global_dir / "skills.lock").is_file())
            self.assertTrue((global_dir / "history").is_dir())
            self.assertTrue((global_dir / "experts").is_dir())
            self.assertTrue((global_dir / "principles").is_dir())
            self.assertTrue((global_dir / "memory" / "global").is_dir())
            self.assertTrue((global_dir / "policy" / "policy.json").is_file())
            self.assertTrue((global_dir / "logs").is_dir())
            for app in ("claude", "codex", "agy"):
                self.assertTrue((global_dir / "adapters" / app).is_dir())

            policy = json.loads(
                (global_dir / "policy" / "policy.json").read_text(encoding="utf-8")
            )
            self.assertIsInstance(policy, dict)

            for name in specialists:
                self.assertTrue(
                    (global_dir / "agents" / name / "AGENT.md").is_file(),
                    f"Missing AGENT.md for {name}",
                )
                self.assertTrue(
                    (global_dir / "agents" / name / "memory").is_dir(),
                    f"Missing memory/ for {name}",
                )

    def test_adapters_generate_native_commands_agents_and_hooks(self) -> None:
        specialists = _load_specialist_names()
        py_cmd = detect_python_command() or "python3"

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            existing_claude = root / "CLAUDE.md"
            existing_claude.write_text("# Existing CLAUDE\n", encoding="utf-8")

            claude_files = get_adapter("claude").build_config_files(py_cmd, root)
            self.assertIn(root / ".claude" / "settings.json", claude_files)
            self.assertIn(root / "CLAUDE.md", claude_files)
            for cmd in EXPECTED_COMMANDS:
                self.assertIn(root / ".claude" / "commands" / f"{cmd}.md", claude_files)

            codex_files = get_adapter("codex").build_config_files(py_cmd, root)
            self.assertIn(root / ".codex" / "hooks.json", codex_files)
            self.assertIn(root / "AGENTS.md", codex_files)
            for name in specialists:
                self.assertIn(root / ".codex" / "agents" / f"{name}.toml", codex_files)

            agy_files = get_adapter("agy").build_config_files(py_cmd, root)
            self.assertIn(root / ".agents" / "hooks.json", agy_files)
            for cmd in EXPECTED_COMMANDS:
                self.assertIn(root / ".agents" / "workflows" / f"{cmd}.md", agy_files)

            res = install_apps(root, ["claude", "codex", "agy"], python_cmd=py_cmd)
            for app in ("claude", "codex", "agy"):
                self.assertGreater(res["always_loaded_bytes"][app], 0)

            all_targets = [*claude_files.keys(), *codex_files.keys(), *agy_files.keys()]
            for path in all_targets:
                self.assertTrue(path.exists(), f"Missing installed file: {path}")
                self.assertFalse(path.is_symlink(), f"Unexpected symlink: {path}")

            un = uninstall_apps(root)
            self.assertIn(str(existing_claude), un["restored"])
            self.assertEqual(
                existing_claude.read_text(encoding="utf-8"), "# Existing CLAUDE\n"
            )
            self.assertFalse((root / ".claude" / "settings.json").exists())
            self.assertFalse((root / ".codex" / "hooks.json").exists())
            self.assertFalse((root / ".agents" / "hooks.json").exists())

    def test_live_hook_cli_allow_and_block_for_all_three_apps(self) -> None:
        cases = {
            "claude": (
                {
                    "hook_event_name": "PreToolUse",
                    "tool_name": "Read",
                    "tool_input": {"file_path": "README.md"},
                },
                {
                    "hook_event_name": "PreToolUse",
                    "tool_name": "Write",
                    "tool_input": {"file_path": "src/x.py"},
                    "subagent_type": "backend",
                },
            ),
            "codex": (
                {
                    "event": "PreToolUse",
                    "tool": "read_file",
                    "arguments": {"path": "README.md"},
                },
                {
                    "event": "PreToolUse",
                    "tool": "apply_patch",
                    "arguments": {"path": "src/x.py"},
                    "agent": "backend",
                },
            ),
            "agy": (
                {
                    "lifecycle": "PreToolUse",
                    "tool_name": "read_file",
                    "parameters": {"Path": "README.md"},
                },
                {
                    "lifecycle": "PreToolUse",
                    "tool_name": "write_file",
                    "parameters": {"TargetFile": "src/x.py"},
                    "agent_name": "backend",
                },
            ),
        }

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Discover", "active_run_id": "test-run"},
            )
            write_json_atomic(root / ".agent" / "features.json", {"features": []})

            for app, (safe_payload, write_payload) in cases.items():
                with self.subTest(app=app):
                    out, err = io.StringIO(), io.StringIO()
                    with (
                        patch("sys.stdin", io.StringIO(json.dumps(safe_payload))),
                        contextlib.redirect_stdout(out),
                        contextlib.redirect_stderr(err),
                    ):
                        rc_allow = cli_main(["--root", str(root), "hook", "--app", app])
                    self.assertEqual(rc_allow, 0)
                    if app == "agy":
                        self.assertEqual(
                            json.loads(out.getvalue()).get("decision"), "allow"
                        )

                    out, err = io.StringIO(), io.StringIO()
                    with (
                        patch("sys.stdin", io.StringIO(json.dumps(write_payload))),
                        contextlib.redirect_stdout(out),
                        contextlib.redirect_stderr(err),
                    ):
                        rc_block = cli_main(["--root", str(root), "hook", "--app", app])
                    if app == "agy":
                        self.assertEqual(rc_block, 0)
                        self.assertEqual(
                            json.loads(out.getvalue()).get("decision"), "deny"
                        )
                    else:
                        self.assertEqual(rc_block, 2)


if __name__ == "__main__":
    unittest.main()
