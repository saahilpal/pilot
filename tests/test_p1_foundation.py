"""Unit tests for P1 Foundation: tamper protection, single-writer CLI, session routine, auto-checkpoint."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from pilot.cli import main as cli_main
from pilot.security import evaluate_hook_policy
from pilot.session import session_end, session_start
from pilot.state_machine import REQUIRED_DOCS, can_transition, transition_phase
from pilot.storage import (
    read_json,
    seal_state_files,
    verify_state_integrity,
    write_json_atomic,
)


def _seed_project(
    root: Path, *, phase: str = "Discover", active_run_id: str | None = None
) -> Path:
    agent = root / ".agent"
    (agent / "docs").mkdir(parents=True, exist_ok=True)
    state: dict[str, object] = {
        "phase": phase,
        "discover_topic_index": 13,
        "extra_topics_approved": True,
        "docs_reviewed": True,
        "single_writer_owner": None,
        "verify_commands": [f'"{sys.executable}" -c "print(\'smoke\')"'],
    }
    if active_run_id is not None:
        state["active_run_id"] = active_run_id
    write_json_atomic(agent / "state.json", state)
    write_json_atomic(
        agent / "decisions.json",
        {
            "decisions": [
                {
                    "id": "DEC-001",
                    "topic": "name",
                    "status": "decided",
                    "choice": "Pilot",
                    "reason": "ok",
                }
            ]
        },
    )
    write_json_atomic(
        agent / "features.json",
        {
            "features": [
                {
                    "id": "F-01",
                    "title": "Foundation",
                    "criteria": "Works",
                    "status": "pending",
                    "implemented": True,
                    "protected_tests": [],
                }
            ]
        },
    )
    write_json_atomic(agent / "approvals.json", {"approvals": {}})
    for doc in REQUIRED_DOCS:
        (agent / "docs" / doc).write_text(f"# {doc}\n", encoding="utf-8")
    return agent


def _init_git_repo(root: Path) -> None:
    subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=root,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test User"],
        cwd=root,
        check=True,
        capture_output=True,
    )
    (root / "README.md").write_text("# Test\n", encoding="utf-8")
    subprocess.run(
        ["git", "add", "README.md"], cwd=root, check=True, capture_output=True
    )
    subprocess.run(
        ["git", "commit", "-m", "initial commit"],
        cwd=root,
        check=True,
        capture_output=True,
    )


class TestP1Foundation(unittest.TestCase):
    def test_tamper_protection_detects_hand_edit_and_hook_blocks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent = _seed_project(root, phase="Discover")

            seal_state_files(agent)
            seal_path = agent / ".state.seal.json"
            self.assertTrue(seal_path.exists())

            seal_data = read_json(seal_path, {})
            hashes = seal_data.get("files") or seal_data.get("hashes") or seal_data
            for name in (
                "state.json",
                "decisions.json",
                "features.json",
                "approvals.json",
            ):
                expected_sha = hashlib.sha256((agent / name).read_bytes()).hexdigest()
                self.assertEqual(hashes.get(name), expected_sha)

            ok, errs = verify_state_integrity(agent)
            self.assertTrue(ok)
            self.assertEqual(errs, [])

            # Simulate manual hand-edit bypassing Pilot Core
            tampered = read_json(agent / "state.json", {})
            tampered["phase"] = "Build"
            (agent / "state.json").write_text(
                json.dumps(tampered, indent=2) + "\n", encoding="utf-8"
            )

            ok, errs = verify_state_integrity(agent)
            self.assertFalse(ok)
            self.assertTrue(len(errs) > 0)

            can_move, move_errs = can_transition(agent, "Verify")
            self.assertFalse(can_move)
            self.assertTrue(len(move_errs) > 0)
            with self.assertRaises(ValueError):
                transition_phase(agent, "Verify")

            # Hook policy must block any agent write to protected state & seal files
            for rel_path in (
                ".agent/state.json",
                ".agent/decisions.json",
                ".agent/features.json",
                ".agent/approvals.json",
                ".agent/.state.seal.json",
            ):
                allowed, _ = evaluate_hook_policy(
                    root,
                    {
                        "agent_name": "backend",
                        "is_write": True,
                        "target_paths": [rel_path],
                    },
                )
                self.assertFalse(allowed, f"Expected hook to block write to {rel_path}")

    def test_single_writer_cli_acquire_release_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent = _seed_project(root, phase="Build")

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc_acq = cli_main(
                    ["--root", str(root), "writer", "acquire", "backend", "--json"]
                )
            self.assertEqual(rc_acq, 0)
            self.assertEqual(
                read_json(agent / "state.json", {}).get("single_writer_owner"),
                "backend",
            )

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc_conflict = cli_main(
                    ["--root", str(root), "writer", "acquire", "frontend", "--json"]
                )
            self.assertEqual(rc_conflict, 1)
            self.assertEqual(
                read_json(agent / "state.json", {}).get("single_writer_owner"),
                "backend",
            )

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc_rel = cli_main(
                    ["--root", str(root), "writer", "release", "backend", "--json"]
                )
            self.assertEqual(rc_rel, 0)
            self.assertIsNone(
                read_json(agent / "state.json", {}).get("single_writer_owner")
            )

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc_status = cli_main(
                    ["--root", str(root), "writer", "status", "--json"]
                )
            self.assertEqual(rc_status, 0)

    def test_session_start_and_end_routine(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_git_repo(root)
            agent = _seed_project(root, phase="Build")

            res = session_start(root)
            self.assertIsInstance(res, dict)
            self.assertTrue(res.get("ok"))

            session_end(root, "finished step")
            progress_path = agent / "progress.md"
            self.assertTrue(progress_path.exists())
            content = progress_path.read_text(encoding="utf-8")
            self.assertIn("finished step", content)

    def test_auto_checkpoint_on_cli_step(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent = _seed_project(root, phase="Build", active_run_id="run-001")

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli_main(
                    ["--root", str(root), "writer", "acquire", "backend", "--json"]
                )
            self.assertEqual(rc, 0)

            ckpt_path = agent / "runs" / "run-001" / "checkpoint.json"
            self.assertTrue(ckpt_path.exists())
            ckpt = read_json(ckpt_path, {})
            self.assertEqual(ckpt.get("run_id"), "run-001")
            self.assertTrue(bool(ckpt.get("step")))


if __name__ == "__main__":
    unittest.main()
