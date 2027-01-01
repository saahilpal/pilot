"""v1.1 Ponytail gap tests: 3-strike stop-loss, human emit, golden bench latency, sandbox warning, token economy."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from pilot.agents import get_specialist, render_host_agent_markdown
from pilot.evals import run_golden_bench
from pilot.handlers import emit
from pilot.sandbox import run_sandboxed
from pilot.security import evaluate_hook_policy
from pilot.state_machine import start_hotfix
from pilot.storage import read_json, seal_state_files, write_json_atomic
from pilot.verifier import run_verifier


class TestV35V11PonytailGaps(unittest.TestCase):
    def test_three_strike_stop_loss_increments_blocks_allows_and_resets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent_dir = root / ".agent"
            write_json_atomic(
                agent_dir / "state.json",
                {
                    "phase": "Build",
                    "single_writer_owner": "backend",
                    "active_run_id": "r1",
                },
            )
            write_json_atomic(agent_dir / "features.json", {"features": []})

            # Strike 1 and 2: increments counter, backend still allowed
            for expected in (1, 2):
                res = run_verifier(
                    root, commands=["false"], use_sandbox=False, paths=[]
                )
                self.assertFalse(res["ok"])
                state = read_json(agent_dir / "state.json", {})
                self.assertEqual(state["consecutive_verify_failures"], expected)
                allowed, _ = evaluate_hook_policy(
                    root,
                    {
                        "agent_name": "backend",
                        "is_write": True,
                        "target_paths": ["pilot/cli.py"],
                    },
                )
                self.assertTrue(allowed)

            # Strike 3: counter reaches 3, backend blocked
            res3 = run_verifier(root, commands=["false"], use_sandbox=False, paths=[])
            self.assertFalse(res3["ok"])
            state = read_json(agent_dir / "state.json", {})
            self.assertEqual(state["consecutive_verify_failures"], 3)

            allowed_backend, reason_backend = evaluate_hook_policy(
                root,
                {
                    "agent_name": "backend",
                    "is_write": True,
                    "target_paths": ["pilot/cli.py"],
                },
            )
            self.assertFalse(allowed_backend)
            self.assertIn("Stop-loss", reason_backend)

            # Passing run_verifier resets consecutive_verify_failures to 0 and unblocks backend
            res_pass = run_verifier(
                root, commands=["true"], use_sandbox=False, paths=[]
            )
            self.assertTrue(res_pass["ok"])
            state = read_json(agent_dir / "state.json", {})
            self.assertEqual(state["consecutive_verify_failures"], 0)
            allowed_after_pass, _ = evaluate_hook_policy(
                root,
                {
                    "agent_name": "backend",
                    "is_write": True,
                    "target_paths": ["pilot/cli.py"],
                },
            )
            self.assertTrue(allowed_after_pass)

            # Re-trigger 3 failures, check debugger & tester are allowed, then reset via start_hotfix
            for _ in range(3):
                run_verifier(root, commands=["false"], use_sandbox=False, paths=[])

            for role, target in (
                ("debugger", "pilot/cli.py"),
                ("tester", "tests/t.py"),
            ):
                cur = read_json(agent_dir / "state.json", {})
                cur["single_writer_owner"] = role
                write_json_atomic(agent_dir / "state.json", cur)
                seal_state_files(agent_dir)
                role_allowed, _ = evaluate_hook_policy(
                    root,
                    {
                        "agent_name": role,
                        "is_write": True,
                        "target_paths": [target],
                    },
                )
                self.assertTrue(role_allowed)

            hotfix_state = start_hotfix(agent_dir, note="reset stop-loss")
            self.assertEqual(hotfix_state["consecutive_verify_failures"], 0)

    def test_emit_human_readable_formats_lists_and_dicts_cleanly(self) -> None:
        buf = io.StringIO()
        payload = {
            "phase": "Build",
            "items": ["a", "b"],
            "nested": {"k": "v", "empty": []},
            "long_list": ["x", "y", "z", "w", "u", "v"],
        }
        with redirect_stdout(buf):
            emit("status", True, payload, as_json=False, next_action="pilot verify")
        out = buf.getvalue()
        with self.assertRaises(json.JSONDecodeError):
            json.loads(out)
        self.assertIn("[pilot status] OK", out)
        self.assertIn("phase: Build", out)
        self.assertIn("items: a, b", out)
        self.assertIn("nested:\n", out)
        self.assertIn("    k: v\n", out)
        self.assertIn("    empty: none\n", out)
        self.assertIn("long_list:\n", out)
        self.assertIn("    - x\n", out)
        self.assertIn("next_action: pilot verify", out)

    def test_run_golden_bench_includes_hook_latency_under_50ms(self) -> None:
        res = run_golden_bench()
        self.assertTrue(res["ok"])
        self.assertEqual(res["total"], 5)
        self.assertEqual(res["pass_rate"], 1.0)
        tasks = {t["task"]: t for t in res["tasks"]}
        self.assertIn("hook_latency_under_50ms", tasks)
        self.assertTrue(tasks["hook_latency_under_50ms"]["passed"])
        self.assertLess(tasks["hook_latency_under_50ms"]["latency_ms"], 50.0)

    def test_run_sandboxed_warns_when_no_backend_and_require_sandbox_false(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch("pilot.sandbox.detect_sandbox_backend", return_value=None):
                res = run_sandboxed(
                    root,
                    [sys.executable, "-c", "print('ok')"],
                    require_sandbox=False,
                )
            self.assertTrue(res["ok"])
            self.assertFalse(res["sandboxed"])
            self.assertIsNone(res["backend"])
            self.assertIn("warning", res)
            self.assertTrue(res["warning"])

    def test_render_host_agent_markdown_backend_includes_token_economy(self) -> None:
        spec = get_specialist("backend")
        md = render_host_agent_markdown(
            "backend",
            tools=["Read", "Edit"],
            skills=list(spec.get("skills", [])),
            description=str(spec.get("role", "backend")),
            spec=spec,
        )
        self.assertIn("Token economy:", md)
