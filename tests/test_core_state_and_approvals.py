"""Unit tests for state machine, doc-hash approvals, file locking, and rules report."""

from __future__ import annotations

import contextlib
import io
import tempfile
import time
import unittest
from pathlib import Path

from pilot.cli import main as cli_main
from pilot.state_machine import (
    REQUIRED_DOCS,
    can_transition,
    generate_rules_report,
    record_user_approval,
    start_new_cycle,
    transition_phase,
    verify_doc_approvals,
)
from pilot.storage import FileLock, read_json, regenerate_views, write_json_atomic


def _seed_project(root: Path) -> Path:
    agent = root / ".agent"
    (agent / "docs").mkdir(parents=True)
    write_json_atomic(
        agent / "state.json",
        {
            "phase": "Discover",
            "discover_topic_index": 13,
            "extra_topics_approved": True,
            "docs_reviewed": True,
        },
    )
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
                    "title": "Core",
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


class TestStateMachineAndApprovals(unittest.TestCase):
    def test_phase_gates_and_doc_hash_invalidation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            agent = _seed_project(Path(tmp))

            ok, _ = can_transition(agent, "Build")
            self.assertFalse(ok)

            transition_phase(agent, "Document")
            transition_phase(agent, "Approve")

            ok, errs = can_transition(agent, "Build")
            self.assertFalse(ok)
            self.assertTrue(any("not approved" in e for e in errs))

            for doc in REQUIRED_DOCS:
                record_user_approval(agent, doc)

            ok, _ = verify_doc_approvals(agent)
            self.assertTrue(ok)

            # Editing a doc invalidates its approval hash
            (agent / "docs" / "01-product.md").write_text(
                "# Edited\n", encoding="utf-8"
            )
            ok, errs = verify_doc_approvals(agent)
            self.assertFalse(ok)
            self.assertTrue(any("hash mismatch" in e for e in errs))

            # Re-approve and advance to Ship
            record_user_approval(agent, "01-product.md")
            transition_phase(agent, "Build")
            transition_phase(agent, "Verify")
            ok, _ = can_transition(agent, "Ship", user_signoff=True)
            self.assertFalse(ok)  # feature not passing yet

    def test_file_lock_stale_recovery_and_views(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            agent = _seed_project(Path(tmp))
            lock_path = agent / ".state.lock"
            lock_path.write_text(f"999999\n{time.time() - 120}\n", encoding="utf-8")
            with FileLock(lock_path, timeout_s=1.0, stale_s=10.0):
                self.assertTrue(lock_path.exists())
            self.assertFalse(lock_path.exists())

            regenerate_views(agent)
            self.assertIn(
                "Pilot",
                (agent / "kickoff" / "decisions.md").read_text(encoding="utf-8"),
            )
            self.assertIn(
                "F-01", (agent / "plan" / "acceptance.md").read_text(encoding="utf-8")
            )

            report = generate_rules_report(agent)
            self.assertTrue(report["all_base_topics_asked"])
            self.assertEqual(report["open_decisions"], 0)

    def test_cycle_new_reopens_discover(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent = _seed_project(root)

            # Cannot start a new cycle when phase is not Ship
            with self.assertRaises(ValueError):
                start_new_cycle(agent, "v0.2")

            # Seed Ship phase and existing approvals
            for doc in REQUIRED_DOCS:
                record_user_approval(agent, doc)
            write_json_atomic(
                agent / "state.json",
                {
                    "phase": "Ship",
                    "discover_topic_index": 13,
                    "extra_topics_approved": True,
                    "docs_reviewed": True,
                },
            )

            state = start_new_cycle(agent, "v0.2")
            self.assertEqual(state["phase"], "Discover")
            self.assertEqual(state["cycle"], "v0.2")
            self.assertEqual(state["discover_topic_index"], 0)
            self.assertFalse(state["extra_topics_approved"])
            self.assertFalse(state["docs_reviewed"])
            self.assertEqual(read_json(agent / "approvals.json", {}), {"approvals": {}})

            persisted = read_json(agent / "state.json", {})
            self.assertEqual(persisted["phase"], "Discover")
            self.assertEqual(persisted["cycle"], "v0.2")

            # CLI `pilot cycle new v0.2 --json` from Ship
            write_json_atomic(
                agent / "state.json",
                {
                    "phase": "Ship",
                    "discover_topic_index": 13,
                    "extra_topics_approved": True,
                    "docs_reviewed": True,
                },
            )
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli_main(["--root", str(root), "cycle", "new", "v0.2", "--json"])
            self.assertEqual(rc, 0)

            cli_state = read_json(agent / "state.json", {})
            self.assertEqual(cli_state["phase"], "Discover")
            self.assertEqual(cli_state["cycle"], "v0.2")
            self.assertEqual(cli_state["discover_topic_index"], 0)
            self.assertFalse(cli_state["extra_topics_approved"])
            self.assertFalse(cli_state["docs_reviewed"])


if __name__ == "__main__":
    unittest.main()
