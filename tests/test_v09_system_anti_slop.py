"""TDD tests for v0.9: system-wide AI slop prevention (test-gaming guard, verifier gate, AST dedup, guides)."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from pilot.adapters import get_adapter
from pilot.agents import build_handoff_brief
from pilot.security import evaluate_hook_policy
from pilot.slop import scan_ai_slop
from pilot.storage import write_json_atomic
from pilot.verifier import run_verifier


class TestV09SystemAntiSlop(unittest.TestCase):
    def test_implementation_agent_blocked_from_test_gaming(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Build", "single_writer_owner": "backend"},
            )
            ok_backend, reason = evaluate_hook_policy(
                root,
                {"agent_name": "backend", "is_write": True, "target_paths": ["tests/test_app.py"]},
            )
            self.assertFalse(ok_backend)

            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Build", "single_writer_owner": "tester"},
            )
            ok_tester, _ = evaluate_hook_policy(
                root,
                {"agent_name": "tester", "is_write": True, "target_paths": ["tests/test_app.py"]},
            )
            self.assertTrue(ok_tester)

    def test_verifier_fails_when_ai_slop_present(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Build", "verify_commands": [f"{sys.executable} -c \"print('ok')\""]},
            )
            write_json_atomic(
                root / ".agent" / "features.json",
                {"features": [{"id": "F-1", "title": "T", "criteria": "C", "status": "pending"}]},
            )
            (root / "app.py").write_text("import os\n\ndef f():\n    pass\n", encoding="utf-8")
            res = run_verifier(root)
            self.assertFalse(res["ok"])
            self.assertFalse(res["slop_ok"])
            self.assertTrue(len(res["slop_findings"]) >= 1)

            (root / "app.py").write_text("def f() -> int:\n    return 1\n", encoding="utf-8")
            res_clean = run_verifier(root)
            self.assertTrue(res_clean["ok"])
            self.assertTrue(res_clean["slop_ok"])

    def test_ast_duplicate_function_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.py").write_text(
                "def calc_a(x: int) -> int:\n    y = x + 1\n    return y * 2\n",
                encoding="utf-8",
            )
            (root / "b.py").write_text(
                "def calc_b(x: int) -> int:\n    y = x + 1\n    return y * 2\n",
                encoding="utf-8",
            )
            findings = scan_ai_slop(root)
            self.assertTrue(any(f["kind"] == "duplicate_function" for f in findings))

    def test_handoff_brief_and_adapter_guides_include_anti_slop_rules(self) -> None:
        brief = build_handoff_brief("backend", objective="Add endpoint", output_format="Diff")
        self.assertIn("anti_slop_rules", brief)
        self.assertTrue(len(brief["anti_slop_rules"]) >= 3)

        files = get_adapter("claude").build_config_files("python3", Path("/tmp/demo"))
        claude_md = files[Path("/tmp/demo/CLAUDE.md")]
        self.assertIn("No stubs", claude_md)


if __name__ == "__main__":
    unittest.main()
