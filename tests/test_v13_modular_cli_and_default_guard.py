"""TDD tests for v1.3: modular CLI, pilot init alias, and default 'main' hook guard."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from pilot.cli import main as cli_main
from pilot.security import evaluate_hook_policy
from pilot.storage import write_json_atomic


class TestV13ModularCliAndDefaultGuard(unittest.TestCase):
    def test_omitted_agent_name_defaults_to_main_and_blocks_tests_and_hooks(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Build", "single_writer_owner": "backend"},
            )

            ok_test_write, reason_write = evaluate_hook_policy(
                root,
                {"is_write": True, "target_paths": ["tests/test_foo.py"]},
            )
            self.assertFalse(
                ok_test_write, f"Expected tests/ write blocked, got: {reason_write}"
            )

            ok_test_shell, reason_shell = evaluate_hook_policy(
                root,
                {"command": "sed -i '' 's/a/b/' tests/test_foo.py"},
            )
            self.assertFalse(
                ok_test_shell,
                f"Expected tests/ shell edit blocked, got: {reason_shell}",
            )

            for hook_cfg in (
                ".claude/settings.json",
                ".codex/hooks.json",
                ".agents/hooks.json",
            ):
                ok_hook, _ = evaluate_hook_policy(
                    root,
                    {"is_write": True, "target_paths": [hook_cfg]},
                )
                self.assertFalse(
                    ok_hook, f"Expected {hook_cfg} write blocked for default main"
                )

            ok_src_inherited, reason_src_inherited = evaluate_hook_policy(
                root,
                {"is_write": True, "target_paths": ["src/app.py"]},
            )
            self.assertTrue(
                ok_src_inherited,
                f"Expected src/app.py allowed when main inherits single_writer_owner='backend': {reason_src_inherited}",
            )

            ok_src_backend, reason_src_backend = evaluate_hook_policy(
                root,
                {
                    "agent_name": "backend",
                    "is_write": True,
                    "target_paths": ["src/app.py"],
                },
            )
            self.assertTrue(
                ok_src_backend,
                f"Expected src/app.py allowed for backend in Build: {reason_src_backend}",
            )

            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Build", "single_writer_owner": None},
            )
            ok_src_unlocked, reason_src_unlocked = evaluate_hook_policy(
                root,
                {"is_write": True, "target_paths": ["src/app.py"]},
            )
            self.assertFalse(
                ok_src_unlocked,
                f"Expected src/app.py blocked for default main when unlocked: {reason_src_unlocked}",
            )

    def test_pilot_init_installs_and_runs_setup_auto(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli_main(
                    [
                        "--root",
                        str(root),
                        "init",
                        "--fallback-generic",
                        "--no-global",
                        "--json",
                    ]
                )
            self.assertEqual(rc, 0, buf.getvalue())
            payload = json.loads(buf.getvalue())
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["command"], "init")
            self.assertIn("install", payload["data"])
            self.assertIn("setup", payload["data"])
            self.assertTrue(payload["data"]["setup"]["setup_done"])
            self.assertTrue((root / ".agent" / "state.json").is_file())
            self.assertTrue((root / "AGENTS.md").is_file())

    def test_cli_py_under_450_lines(self) -> None:
        cli_path = Path(__file__).resolve().parent.parent / "pilot" / "cli.py"
        line_count = len(cli_path.read_text(encoding="utf-8").splitlines())
        self.assertLess(
            line_count, 450, f"pilot/cli.py has {line_count} lines (must be < 450)"
        )

    def test_handlers_and_cli_handlers_under_250_lines(self) -> None:
        pilot_dir = Path(__file__).resolve().parent.parent / "pilot"
        handlers_dir = pilot_dir / "handlers"
        targets = sorted(handlers_dir.glob("*.py")) + [pilot_dir / "cli_handlers.py"]
        self.assertTrue(handlers_dir.is_dir(), "pilot/handlers/ directory missing")
        for path in targets:
            line_count = len(path.read_text(encoding="utf-8").splitlines())
            self.assertLess(
                line_count,
                250,
                f"{path.name} has {line_count} lines (must be < 250)",
            )


if __name__ == "__main__":
    unittest.main()
