"""Unit tests for Claude/Codex/agy adapters, installer, uninstaller, and hook latency."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from pilot.adapters import get_adapter
from pilot.installer import detect_python_command, install_apps, uninstall_apps
from pilot.security import evaluate_hook_policy
from pilot.storage import write_json_atomic


class TestAdaptersAndInstaller(unittest.TestCase):
    def test_adapter_normalization(self) -> None:
        claude_ev = get_adapter("claude").normalize_hook(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Write",
                "tool_input": {"file_path": "src/a.py"},
                "subagent_type": "backend",
            }
        )
        self.assertEqual(claude_ev.agent_name, "backend")
        self.assertTrue(claude_ev.is_write)

        codex_ev = get_adapter("codex").normalize_hook(
            {
                "event": "PreToolUse",
                "tool": "apply_patch",
                "arguments": {"path": "src/b.py"},
                "agent": "frontend",
            }
        )
        self.assertEqual(codex_ev.agent_name, "frontend")
        self.assertTrue(codex_ev.is_write)

        agy_ev = get_adapter("agy").normalize_hook(
            {
                "lifecycle": "PreToolUse",
                "tool_name": "write_file",
                "parameters": {"TargetFile": "src/c.py"},
                "agent_name": "tester",
            }
        )
        self.assertEqual(agy_ev.agent_name, "tester")
        self.assertTrue(agy_ev.is_write)

    def test_install_copy_no_symlinks_and_uninstall_restore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            existing_claude = root / "CLAUDE.md"
            existing_claude.write_text("# Original\n", encoding="utf-8")

            py_cmd = detect_python_command()
            self.assertIsNotNone(py_cmd)

            res = install_apps(root, ["claude", "codex", "agy"], python_cmd=py_cmd)
            self.assertEqual(set(res["apps"]), {"claude", "codex", "agy"})
            self.assertGreater(res["always_loaded_bytes"]["claude"], 0)
            self.assertFalse((root / ".claude" / "settings.json").is_symlink())
            self.assertTrue((root / ".codex" / "hooks.json").exists())
            self.assertTrue((root / ".agents" / "hooks.json").exists())

            un = uninstall_apps(root)
            self.assertIn(str(existing_claude), un["restored"])
            self.assertEqual(
                existing_claude.read_text(encoding="utf-8"), "# Original\n"
            )
            self.assertFalse((root / ".codex" / "hooks.json").exists())
            self.assertFalse((root / ".agents" / "hooks.json").exists())

    def test_hook_evaluation_under_50ms(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(root / ".agent" / "state.json", {"phase": "Build"})
            write_json_atomic(root / ".agent" / "features.json", {"features": []})
            t0 = time.perf_counter()
            ok, _ = evaluate_hook_policy(
                root,
                {
                    "agent_name": "backend",
                    "is_write": True,
                    "target_paths": ["src/a.py"],
                },
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertTrue(ok)
            self.assertLess(elapsed_ms, 50.0)


if __name__ == "__main__":
    unittest.main()
