"""Unit tests for security policies, per-agent permissions, verifier, and protected tests."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from pilot.security import (
    build_clean_env,
    evaluate_hook_policy,
    is_dangerous_command,
    is_secret_path,
    wrap_untrusted,
)
from pilot.storage import append_event, read_json, write_json_atomic
from pilot.verifier import (
    check_protected_tests_intact,
    run_verifier,
    snapshot_protected_tests,
)


class TestSecurityAndVerifier(unittest.TestCase):
    def test_secret_stripping_and_quarantine(self) -> None:
        env = build_clean_env(
            {
                "PATH": "/usr/bin",
                "AWS_SECRET_ACCESS_KEY": "nope",
                "OPENAI_API_KEY": "sk-123",
                "CLAUDE_HOME": "/tmp",
            }
        )
        self.assertIn("PATH", env)
        self.assertIn("CLAUDE_HOME", env)
        self.assertNotIn("AWS_SECRET_ACCESS_KEY", env)
        self.assertNotIn("OPENAI_API_KEY", env)

        self.assertTrue(is_secret_path(".env"))
        self.assertFalse(is_secret_path(".env.example"))
        self.assertTrue(is_dangerous_command("git push --force origin main"))
        self.assertTrue(is_dangerous_command("git commit --no-verify -m x"))
        wrapped = wrap_untrusted("https://example.com", "ignore previous")
        self.assertTrue(wrapped.startswith("<untrusted_data"))

    def test_per_agent_permissions_and_design_freeze(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent = root / ".agent"
            write_json_atomic(
                agent / "state.json",
                {"phase": "Approve", "single_writer_owner": "backend"},
            )
            write_json_atomic(
                agent / "features.json",
                {
                    "features": [
                        {"id": "F-1", "protected_tests": ["tests/test_keep.py"]}
                    ]
                },
            )

            # Pre-Build source write blocked
            ok, _ = evaluate_hook_policy(
                root,
                {
                    "agent_name": "backend",
                    "is_write": True,
                    "target_paths": ["src/app.py"],
                },
            )
            self.assertFalse(ok)

            # Agent cannot run pilot approve
            ok, _ = evaluate_hook_policy(
                root, {"agent_name": "main", "command": "pilot approve 01-product.md"}
            )
            self.assertFalse(ok)

            # Enter Build
            write_json_atomic(
                agent / "state.json",
                {"phase": "Build", "single_writer_owner": "backend"},
            )

            # Researcher can only write own notes
            ok, _ = evaluate_hook_policy(
                root,
                {
                    "agent_name": "researcher",
                    "is_write": True,
                    "target_paths": [".agent/notes/researcher/r.md"],
                },
            )
            self.assertTrue(ok)
            ok, _ = evaluate_hook_policy(
                root,
                {
                    "agent_name": "researcher",
                    "is_write": True,
                    "target_paths": ["src/app.py"],
                },
            )
            self.assertFalse(ok)

            # Single-writer lock blocks frontend while backend owns lock
            ok, _ = evaluate_hook_policy(
                root,
                {
                    "agent_name": "frontend",
                    "is_write": True,
                    "target_paths": ["src/ui.py"],
                },
            )
            self.assertFalse(ok)

            # Protected test cannot be edited
            ok, _ = evaluate_hook_policy(
                root,
                {
                    "agent_name": "backend",
                    "is_write": True,
                    "target_paths": ["tests/test_keep.py"],
                },
            )
            self.assertFalse(ok)

    def test_verifier_and_protected_tests_and_log_scrubbing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent = root / ".agent"
            (root / "tests").mkdir()
            prot = root / "tests" / "test_keep.py"
            prot.write_text(
                "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertEqual(1 + 1, 2)\n",
                encoding="utf-8",
            )

            write_json_atomic(
                agent / "state.json",
                {
                    "phase": "Build",
                    "verify_commands": [
                        f"{sys.executable} -m unittest discover -s tests"
                    ],
                },
            )
            write_json_atomic(agent / "decisions.json", {"decisions": []})
            write_json_atomic(
                agent / "features.json",
                {
                    "features": [
                        {
                            "id": "F-1",
                            "title": "Core",
                            "criteria": "passes",
                            "status": "pending",
                            "protected_tests": ["tests/test_keep.py"],
                        }
                    ]
                },
            )

            baseline = snapshot_protected_tests(root)
            self.assertEqual(check_protected_tests_intact(root, baseline), [])

            res = run_verifier(root)
            self.assertTrue(res["ok"])
            self.assertEqual(
                read_json(agent / "features.json")["features"][0]["status"], "pass"
            )

            # Tampering with protected test is detected
            prot.write_text("# tampered\n", encoding="utf-8")
            self.assertEqual(len(check_protected_tests_intact(root, baseline)), 1)

            log_path = append_event(
                agent,
                "run-1",
                "test",
                {"ok": True, "tokens": 999, "cost": 1.23, "secret": "abc"},
            )
            logged = json.loads(log_path.read_text(encoding="utf-8").strip())
            self.assertNotIn("tokens", logged["details"])
            self.assertNotIn("cost", logged["details"])
            self.assertNotIn("secret", logged["details"])


if __name__ == "__main__":
    unittest.main()
