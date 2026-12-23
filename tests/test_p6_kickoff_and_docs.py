"""Unit tests for P6 kickoff UX (topic card, idk, extra topics) and docs engine."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from pilot.docs_engine import (
    check_doc_drift,
    detect_doc_hand_edits,
    generate_decision_records,
    generate_handover,
    render_doc_template,
)
from pilot.kickoff import approve_extra_topics, explain_idk, format_topic_card
from pilot.state_machine import record_user_approval
from pilot.storage import read_json, write_json_atomic


class TestP6KickoffAndDocs(unittest.TestCase):
    def test_kickoff_topic_card_idk_and_extra_topics(self) -> None:
        candidates = [
            {
                "name": "Python stdlib",
                "score": 9,
                "pros": ["Zero deps"],
                "cons": ["Manual"],
            },
            {"name": "FastAPI", "score": 7, "pros": ["Fast"], "cons": ["Third-party"]},
            {
                "name": "Click",
                "score": 5,
                "pros": ["Nice CLI"],
                "cons": ["Third-party"],
            },
            {"name": "Bash", "score": 2, "eliminated_reason": "Hard on Windows"},
        ]
        card = format_topic_card(
            topic_index=5,
            total=13,
            title="Tech stack",
            why="Choose core runtime",
            which_part="Core",
            how_it_works="Runs CLI and hooks",
            candidates=candidates,
        )
        self.assertIn("topic 5 of 13", card["progress"])
        self.assertEqual(len(card["top_3"]), 3)
        self.assertEqual(len(card["eliminated"]), 1)
        self.assertEqual(card["eliminated"][0]["name"], "Bash")

        explanation = explain_idk(
            [{"name": "SQLite", "pros": ["Single file"], "cons": ["No remote sync"]}]
        )
        self.assertIsInstance(explanation, str)
        self.assertIn("SQLite", explanation)
        self.assertIn("Single file", explanation)
        self.assertIn("No remote sync", explanation)

        with tempfile.TemporaryDirectory() as tmp:
            agent_dir = Path(tmp) / ".agent"
            write_json_atomic(agent_dir / "state.json", {"phase": "Discover"})
            approve_extra_topics(agent_dir, ["threat_model"])
            state = read_json(agent_dir / "state.json", {})
            self.assertTrue(state["extra_topics_approved"])
            self.assertEqual(state["extra_topics"], ["threat_model"])

    def test_docs_templates_records_handover_conflict_and_drift(self) -> None:
        md = render_doc_template(
            "01-product.md",
            title="Pilot",
            summary="Local multi-agent orchestrator",
            decisions=["DEC-001"],
        )
        self.assertIn("Status", md)
        self.assertIn("Last updated", md)
        self.assertIn("DEC-001", md)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent_dir = root / ".agent"
            write_json_atomic(
                agent_dir / "state.json", {"system_name": "Pilot", "phase": "Build"}
            )
            write_json_atomic(
                agent_dir / "decisions.json",
                {
                    "decisions": [
                        {
                            "id": "DEC-001",
                            "topic": "system_name",
                            "status": "decided",
                            "choice": "Pilot",
                            "reason": "Clear name",
                            "decided_by": "user",
                        }
                    ]
                },
            )
            write_json_atomic(
                agent_dir / "features.json",
                {"features": [{"id": "FEAT-001", "title": "Core", "status": "pass"}]},
            )

            generate_decision_records(agent_dir)
            rec_path = agent_dir / "kickoff" / "records" / "DEC-001.md"
            self.assertTrue(rec_path.is_file())
            self.assertIn("Pilot", rec_path.read_text(encoding="utf-8"))

            generate_handover(agent_dir)
            handover_path = agent_dir / "handover.md"
            self.assertTrue(handover_path.is_file())
            self.assertIn("Pilot", handover_path.read_text(encoding="utf-8"))

            docs_dir = agent_dir / "docs"
            docs_dir.mkdir(parents=True, exist_ok=True)
            doc_path = docs_dir / "01-product.md"
            doc_path.write_text("# 01 - Product\nCovers FEAT-001\n", encoding="utf-8")
            record_user_approval(agent_dir, "01-product.md")

            clean = detect_doc_hand_edits(agent_dir)
            self.assertFalse(clean["requires_new_decision"])

            doc_path.write_text(
                "# 01 - Product\nCovers FEAT-001\nHand edited!\n", encoding="utf-8"
            )
            edited = detect_doc_hand_edits(agent_dir)
            self.assertTrue(edited["requires_new_decision"])

            self.assertEqual(check_doc_drift(root), [])

            write_json_atomic(
                agent_dir / "features.json",
                {
                    "features": [
                        {"id": "FEAT-001", "title": "Core", "status": "pass"},
                        {"id": "FEAT-002", "title": "Extra", "status": "pending"},
                    ]
                },
            )
            warnings = check_doc_drift(root)
            self.assertIsInstance(warnings, list)
            self.assertGreater(len(warnings), 0)
            self.assertTrue(any("FEAT-002" in w for w in warnings))


if __name__ == "__main__":
    unittest.main()
