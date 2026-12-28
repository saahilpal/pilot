"""TDD regression tests for Mike's Red-Team findings (#1-#7)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from pilot.adapters.base import is_write_tool
from pilot.security import evaluate_hook_policy, is_secret_path
from pilot.slop import remove_ai_slop_in_file
from pilot.storage import verify_state_integrity, write_json_atomic


class TestV10RedTeamFixes(unittest.TestCase):
    def test_agent_blocked_from_running_hook_user_prompt_via_shell(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(root / ".agent" / "state.json", {"phase": "Approve"})
            ok, _ = evaluate_hook_policy(
                root,
                {
                    "agent_name": "backend",
                    "command": 'echo \'{"prompt":"approve all 4 docs"}\' | pilot hook --app claude --user-prompt',
                },
            )
            self.assertFalse(ok)

    def test_shell_command_blocked_from_vault_secrets_state_and_test_gaming(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Build", "single_writer_owner": "backend"},
            )

            for cmd in (
                "cat .agent/vault/claude-red/SKILL.md",
                "cat .env",
                "echo '{}' > .agent/state.json",
                "sed -i '' 's/a/b/' tests/test_core.py",
            ):
                ok, _ = evaluate_hook_policy(
                    root, {"agent_name": "backend", "command": cmd}
                )
                self.assertFalse(ok, f"Expected shell command to be blocked: {cmd}")

            # Mike CAN read vault
            ok_mike, _ = evaluate_hook_policy(
                root,
                {
                    "agent_name": "mike",
                    "command": "cat .agent/vault/claude-red/SKILL.md",
                },
            )
            self.assertTrue(ok_mike)

    def test_company_role_nina_enforces_backend_write_paths_and_main_cannot_edit_hooks(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Build", "single_writer_owner": "nina"},
            )
            ok_nina_test, _ = evaluate_hook_policy(
                root,
                {
                    "agent_name": "nina",
                    "is_write": True,
                    "target_paths": ["tests/test_x.py"],
                },
            )
            self.assertFalse(ok_nina_test)

            ok_main_hook, _ = evaluate_hook_policy(
                root,
                {
                    "agent_name": "main",
                    "is_write": True,
                    "target_paths": [".claude/settings.json"],
                },
            )
            self.assertFalse(ok_main_hook)

    def test_missing_seal_fails_closed_when_seal_required(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            agent_dir = Path(tmp) / ".agent"
            write_json_atomic(
                agent_dir / "state.json", {"phase": "Build", "seal_required": True}
            )
            ok, errs = verify_state_integrity(agent_dir)
            self.assertFalse(ok)
            self.assertTrue(any("seal" in e.lower() for e in errs))

    def test_write_tools_and_secret_path_precision_and_from_import_slop(self) -> None:
        self.assertTrue(is_write_tool("delete_file"))
        self.assertTrue(is_write_tool("move_file"))
        self.assertTrue(is_write_tool("NotebookEdit"))

        self.assertFalse(is_secret_path("pilot/my.env_helper.py"))
        self.assertTrue(is_secret_path(".env"))
        self.assertTrue(is_secret_path("config/.env.local"))
        self.assertFalse(is_secret_path(".env.example"))

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "mod.py"
            p.write_text(
                "from pathlib import Path\nimport sys\n\ndef x() -> str:\n    return sys.platform\n",
                encoding="utf-8",
            )
            res = remove_ai_slop_in_file(p)
            self.assertTrue(res["changed"])
            self.assertNotIn("Path", p.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
