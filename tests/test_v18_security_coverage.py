"""Additional security policy coverage tests for branches surfaced by mutation testing."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from pilot.security import evaluate_hook_policy
from pilot.storage import write_json_atomic


class TestV18SecurityCoverage(unittest.TestCase):
    def test_evaluate_hook_policy_blocks_dangerous_command_and_empty_writes(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Build", "single_writer_owner": "backend"},
            )
            ok_cmd, _ = evaluate_hook_policy(
                root, {"agent_name": "backend", "command": "rm -rf /"}
            )
            self.assertFalse(ok_cmd)

            ok_empty, _ = evaluate_hook_policy(
                root, {"agent_name": "backend", "is_write": True, "target_paths": []}
            )
            self.assertFalse(ok_empty)

            ok_secret, _ = evaluate_hook_policy(
                root,
                {"agent_name": "backend", "is_write": False, "target_paths": [".env"]},
            )
            self.assertFalse(ok_secret)

            ok_locked, _ = evaluate_hook_policy(
                root,
                {
                    "agent_name": "backend",
                    "is_write": True,
                    "target_paths": [".agent/policy.json"],
                },
            )
            self.assertFalse(ok_locked)
