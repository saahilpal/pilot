"""Unit tests for P7 memory scopes, preferences, and post-project retro."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from pilot.memory import (
    build_retro_checklist,
    read_memory_summary,
    recommend_preference,
    record_preference,
    save_retro_selections,
    write_memory,
)
from pilot.storage import read_json


class TestP7MemoryAndRetro(unittest.TestCase):
    def test_private_shared_global_memory_and_preferences(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "project"
            gdir = Path(tmp) / "global"
            root.mkdir()
            gdir.mkdir()

            write_memory(
                "shared",
                "project",
                "stack",
                "Python 3.11+",
                root=root,
                global_dir=gdir,
            )
            write_memory(
                "private",
                "backend",
                "note",
                "Use pathlib",
                root=root,
                global_dir=gdir,
            )
            write_memory(
                "global",
                "global",
                "editor",
                "neovim",
                root=root,
                global_dir=gdir,
            )

            self.assertTrue((root / ".agent" / "memory" / "shared.json").is_file())
            self.assertTrue(
                (gdir / "agents" / "backend" / "memory" / "memory.json").is_file()
            )
            self.assertTrue((gdir / "memory" / "global" / "memory.json").is_file())

            summary = read_memory_summary(root=root, global_dir=gdir)
            self.assertIn("shared", summary)
            self.assertIn("private", summary)
            self.assertIn("global", summary)
            self.assertTrue(summary["shared"])
            self.assertTrue(summary["private"])
            self.assertTrue(summary["global"])

            record_preference(gdir, "database", "PostgreSQL")
            recommendation = recommend_preference(gdir, "database")
            self.assertEqual(
                recommendation,
                "Recommended because you chose 'PostgreSQL' before.",
            )

    def test_retro_checklist_caps_at_5_and_saves_ticked(self) -> None:
        checklist = build_retro_checklist(["a", "b", "c", "d", "e", "f"])
        self.assertLessEqual(len(checklist), 5)
        self.assertTrue(checklist)

        with tempfile.TemporaryDirectory() as tmp:
            agent_dir = Path(tmp) / ".agent"
            lessons_path = save_retro_selections(
                agent_dir / "memory",
                ["a", "b", "c"],
                [0, 2],
                "Pilot",
            )
            self.assertEqual(lessons_path, agent_dir / "memory" / "lessons.json")
            data = read_json(lessons_path, {})
            lessons = [entry["lesson"] for entry in data.get("lessons", [])]
            self.assertEqual(lessons, ["a", "c"])


if __name__ == "__main__":
    unittest.main()
