"""Tests for v19 researcher/domain-expert write_paths and safe episode promotion."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from pilot.agents import load_roster
from pilot.memory import promote_recent_failure_episode, record_episode
from pilot.security import evaluate_hook_policy
from pilot.storage import write_json_atomic


class TestV19ResearcherAndRcap(unittest.TestCase):
    def test_researcher_has_find_skills(self) -> None:
        roster = load_roster()
        self.assertIn("find-skills", roster["researcher"].get("skills", []))

    def test_dana_can_write_domain_skill_while_ravi_stays_confined(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Build", "single_writer_owner": "dana"},
            )

            skill_target = "pilot/data/skills/domain/payments/SKILL.md"
            ok_dana, reason_dana = evaluate_hook_policy(
                root,
                {
                    "agent_name": "dana",
                    "is_write": True,
                    "target_paths": [skill_target],
                },
            )
            self.assertTrue(
                ok_dana, f"Expected dana to write {skill_target}, got: {reason_dana}"
            )

            ok_ravi, reason_ravi = evaluate_hook_policy(
                root,
                {
                    "agent_name": "ravi",
                    "is_write": True,
                    "target_paths": [skill_target],
                },
            )
            self.assertFalse(
                ok_ravi, f"Expected ravi blocked on {skill_target}, got: {reason_ravi}"
            )

            ok_ravi_notes, reason_notes = evaluate_hook_policy(
                root,
                {
                    "agent_name": "ravi",
                    "is_write": True,
                    "target_paths": [".agent/notes/researcher/payments.md"],
                },
            )
            self.assertTrue(
                ok_ravi_notes,
                f"Expected ravi allowed in .agent/notes/researcher/, got: {reason_notes}",
            )

    def test_promote_recent_failure_episode_refuses_permission_widening(self) -> None:
        unsafe_summaries = (
            "widen write_paths to allow src/",
            "bypass hook check for faster writes",
            "disable seal verification",
            "commit with --no-verify",
        )
        for summary in unsafe_summaries:
            with self.subTest(summary=summary):
                with tempfile.TemporaryDirectory() as tmp:
                    agent_dir = Path(tmp) / ".agent"
                    record_episode(
                        agent_dir,
                        task="fix failing check",
                        error_signature="PolicyBlocked",
                        root_cause="write denied",
                        fix_summary=summary,
                        verified=False,
                        files=["pilot/security.py"],
                    )
                    promoted = promote_recent_failure_episode(
                        agent_dir, files=["pilot/security.py"]
                    )
                    self.assertIsNone(promoted)
                    lines = (
                        (agent_dir / "memory" / "episodes.jsonl")
                        .read_text(encoding="utf-8")
                        .splitlines()
                    )
                    self.assertEqual(len(lines), 1)
                    self.assertFalse(json.loads(lines[0])["verified"])

    def test_promote_recent_failure_episode_allows_normal_fix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            agent_dir = Path(tmp) / ".agent"
            record_episode(
                agent_dir,
                task="fix failing unit test",
                error_signature="AssertionError",
                root_cause="off-by-one",
                fix_summary="adjusted boundary condition",
                verified=False,
                files=["pilot/memory.py"],
            )
            promoted = promote_recent_failure_episode(
                agent_dir, files=["pilot/memory.py"]
            )
            self.assertIsNotNone(promoted)
            assert promoted is not None
            self.assertTrue(promoted["verified"])
