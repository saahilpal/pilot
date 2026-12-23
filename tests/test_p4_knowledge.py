"""P4 tests: capability matrix, research notes, principles library, and expert refresh."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from pilot.expert import refresh_domain_expert, write_domain_expert
from pilot.researcher import (
    load_capability_matrix,
    write_principles_library,
    write_research_note,
)

REQUIRED_MATRIX_KEYS = (
    "pre_tool_use_file_edits",
    "agent_identity_in_hooks",
    "option_card_tool",
    "hooks_format",
    "synapse_mcp",
    "low_confidence",
)


class TestP4Knowledge(unittest.TestCase):
    def test_capability_matrix_covers_all_three_apps_with_confidence(self) -> None:
        matrix = load_capability_matrix()
        for app in ("claude", "codex", "agy"):
            self.assertIn(app, matrix)
            entry = matrix[app]
            self.assertIsInstance(entry, dict)
            for key in REQUIRED_MATRIX_KEYS:
                self.assertIn(key, entry)

    def test_research_note_and_principles_library(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            notes_dir = root / "notes"
            principles_dir = root / "principles"

            note_path = write_research_note(
                notes_dir,
                topic="hooks",
                findings=["Codex uses hooks.json"],
                sources=["https://openai.com"],
                low_confidence=["Codex subagent field"],
            )
            self.assertIsInstance(note_path, Path)
            self.assertTrue(note_path.exists())
            self.assertEqual(note_path.suffix, ".md")
            note_text = note_path.read_text(encoding="utf-8")
            self.assertIn("hooks", note_text.lower())
            self.assertIn("Codex uses hooks.json", note_text)
            self.assertIn("https://openai.com", note_text)
            self.assertIn("[low confidence]", note_text)
            self.assertIn("Codex subagent field", note_text)

            principles_path = write_principles_library(
                principles_dir,
                entries=[
                    {
                        "title": "Own your control flow",
                        "summary": "Keep orchestration deterministic.",
                        "source": "12-Factor Agents",
                    }
                ],
            )
            self.assertEqual(principles_path, principles_dir / "principles.md")
            self.assertTrue(principles_path.exists())
            principles_text = principles_path.read_text(encoding="utf-8")
            self.assertIn("Own your control flow", principles_text)
            self.assertIn("Keep orchestration deterministic.", principles_text)
            self.assertIn("12-Factor Agents", principles_text)

    def test_refresh_domain_expert_updates_date(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            expert_dir = Path(tmp) / "expert"
            expert_path = write_domain_expert(
                expert_dir,
                domain="Agent Orchestration",
                glossary=["HookEvent: normalized hook payload"],
                standards=["Python 3.11+ stdlib only"],
                competitors=["LangGraph"],
                pitfalls=["Silent fallbacks"],
                sources=["https://example.com/agents"],
            )
            today = time.strftime("%Y-%m-%d", time.gmtime())
            stale_text = expert_path.read_text(encoding="utf-8").replace(
                f"- **Last refreshed**: {today}",
                "- **Last refreshed**: 2020-01-01",
            )
            expert_path.write_text(stale_text, encoding="utf-8")

            refreshed_path = refresh_domain_expert(
                expert_dir,
                new_sources=["https://github.com/saahilpal/synapse"],
            )
            self.assertEqual(refreshed_path, expert_path)
            updated_text = expert_path.read_text(encoding="utf-8")
            self.assertNotIn("2020-01-01", updated_text)
            self.assertIn(f"- **Last refreshed**: {today}", updated_text)
            self.assertIn("https://example.com/agents", updated_text)
            self.assertIn("https://github.com/saahilpal/synapse", updated_text)


if __name__ == "__main__":
    unittest.main()
