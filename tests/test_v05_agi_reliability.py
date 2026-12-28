"""TDD tests for Priorities 1-4: Episodic Replay, PostToolUse Sensors, Blast Radius, Deterministic Evals & Fuzzing."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pilot.agents import build_handoff_brief
from pilot.cli import main as cli_main
from pilot.evals import fuzz_security_invariants, replay_events_eval
from pilot.memory import record_episode, replay_relevant_episodes
from pilot.security import evaluate_hook_policy, run_post_tool_sensors
from pilot.storage import write_json_atomic


class TestV05AgiReliability(unittest.TestCase):
    def test_episodic_memory_and_experience_replay_in_handoff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent_dir = root / ".agent"
            write_json_atomic(agent_dir / "state.json", {"phase": "Build"})

            # Unverified episode should rank below verified episode
            record_episode(
                agent_dir,
                task="Fix auth token refresh",
                error_signature="401 on expired token",
                root_cause="clock skew",
                fix_summary="wrong guess",
                verified=False,
                files=["pilot/security.py"],
            )
            record_episode(
                agent_dir,
                task="Fix path traversal in security",
                error_signature=".. escaped write_paths",
                root_cause="missing normpath",
                fix_summary="Use Path.resolve() inside project_root",
                verified=True,
                files=["pilot/security.py", "pilot/agents.py"],
            )

            hits = replay_relevant_episodes(
                agent_dir, "Fix security path bug", files=["pilot/security.py"], limit=2
            )
            self.assertEqual(len(hits), 2)
            self.assertTrue(hits[0]["verified"])
            self.assertIn("Path.resolve()", hits[0]["fix_summary"])

            brief = build_handoff_brief(
                "backend",
                objective="Fix security path bug",
                output_format="Summary",
                project_root=root,
                skill_dirs=[],
            )
            self.assertIn("relevant_episodes", brief)
            self.assertTrue(len(brief["relevant_episodes"]) >= 1)

    def test_post_tool_sensors_catches_python_syntax_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(root / ".agent" / "state.json", {"phase": "Build"})
            bad_py = root / "broken.py"
            bad_py.write_text("def oops(:\n    pass\n", encoding="utf-8")

            warnings = run_post_tool_sensors(
                root,
                {
                    "agent_name": "backend",
                    "is_write": True,
                    "target_paths": ["broken.py"],
                },
            )
            self.assertTrue(any("syntax" in w.lower() for w in warnings))

            # CLI hook --post prints warning to stderr and returns 0
            payload = json.dumps(
                {"tool_name": "Write", "tool_input": {"file_path": "broken.py"}}
            )
            err = io.StringIO()
            with (
                patch("sys.stdin", io.StringIO(payload)),
                contextlib.redirect_stderr(err),
            ):
                rc = cli_main(
                    ["--root", str(root), "hook", "--app", "claude", "--post"]
                )
            self.assertEqual(rc, 0)
            self.assertIn("syntax", err.getvalue().lower())

    def test_blast_radius_blocks_writes_outside_handoff_scope(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(
                root / ".agent" / "state.json",
                {
                    "phase": "Build",
                    "single_writer_owner": "backend",
                    "blast_radius_files": ["pilot/cli.py"],
                },
            )
            ok_in, _ = evaluate_hook_policy(
                root,
                {
                    "agent_name": "backend",
                    "is_write": True,
                    "target_paths": ["pilot/cli.py"],
                },
            )
            self.assertTrue(ok_in)

            ok_out, reason = evaluate_hook_policy(
                root,
                {
                    "agent_name": "backend",
                    "is_write": True,
                    "target_paths": ["pilot/storage.py"],
                },
            )
            self.assertFalse(ok_out)
            self.assertIn("blast", reason.lower())

    def test_deterministic_replay_and_seeded_fuzzing(self) -> None:
        fuzz_res = fuzz_security_invariants(seed=42, iterations=200)
        self.assertTrue(fuzz_res["ok"])
        self.assertEqual(fuzz_res["failures"], [])
        self.assertEqual(fuzz_res["iterations"], 200)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(root / ".agent" / "state.json", {"phase": "Approve"})
            events_path = root / ".agent" / "runs" / "default" / "events.jsonl"
            events_path.parent.mkdir(parents=True, exist_ok=True)
            events_path.write_text(
                json.dumps(
                    {
                        "event": "hook:claude",
                        "details": {
                            "allowed": False,
                            "tool": "Write",
                            "agent": "backend",
                            "target_paths": ["src/a.py"],
                            "is_write": True,
                        },
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            rep = replay_events_eval(root, events_path)
            self.assertTrue(rep["ok"])
            self.assertEqual(rep["checked"], 1)
            self.assertEqual(rep["mismatches"], 0)

    def test_multi_doc_comma_approval_and_corrupt_jsonl_and_outside_sensor(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            docs_dir = root / ".agent" / "docs"
            docs_dir.mkdir(parents=True)
            for d in (
                "01-product.md",
                "02-design.md",
                "03-quality-and-ops.md",
                "04-plan-and-risks.md",
            ):
                (docs_dir / d).write_text(f"# {d}\n", encoding="utf-8")
            write_json_atomic(root / ".agent" / "state.json", {"phase": "Approve"})

            multi = json.dumps(
                {
                    "hook_event_name": "UserPromptSubmit",
                    "prompt": "approve 01-product.md, 02-design.md",
                }
            )
            with patch("sys.stdin", io.StringIO(multi)):
                cli_main(
                    ["--root", str(root), "hook", "--app", "claude", "--user-prompt"]
                )
            from pilot.storage import read_json

            approvals = read_json(
                root / ".agent" / "approvals.json", {"approvals": {}}
            ).get("approvals", {})
            self.assertIn("01-product.md", approvals)
            self.assertIn("02-design.md", approvals)
            self.assertNotIn("03-quality-and-ops.md", approvals)

            # Corrupt JSONL line should not crash replay_events_eval
            ev_path = root / ".agent" / "runs" / "default" / "events.jsonl"
            ev_path.parent.mkdir(parents=True, exist_ok=True)
            ev_path.write_text("{corrupt\n", encoding="utf-8")
            rep = replay_events_eval(root, ev_path)
            self.assertEqual(rep["corrupt_lines"], 1)

            # Outside-root .py should not be compiled by run_post_tool_sensors
            outside = Path(tmp).parent / "outside_bad_syntax_check.py"
            self.assertEqual(
                run_post_tool_sensors(
                    root,
                    {
                        "agent_name": "backend",
                        "is_write": True,
                        "target_paths": [str(outside)],
                    },
                ),
                [],
            )


if __name__ == "__main__":
    unittest.main()
