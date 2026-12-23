"""Unit tests for state machine, doc-hash approvals, file locking, and rules report."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from pilot.state_machine import (
    REQUIRED_DOCS,
    can_transition,
    generate_rules_report,
    record_user_approval,
    transition_phase,
    verify_doc_approvals,
)
from pilot.storage import FileLock, regenerate_views, write_json_atomic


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


if __name__ == "__main__":
    unittest.main()
