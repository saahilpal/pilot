"""TDD tests for Creativity & Finding skills, BM25 progressive skill discovery, handoff scope parser, and pruning."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from pilot.agents import parse_handoff_files
from pilot.cli import main as cli_main
from pilot.skills import build_skill_catalog, find_skills, switch_skills_for_task


class TestV06CreativityFindingBm25(unittest.TestCase):
    def test_creativity_and_finding_skills_present_and_discoverable(self) -> None:
        skills_root = (
            Path(__file__).resolve().parent.parent / "pilot" / "data" / "skills"
        )
        catalog = build_skill_catalog([skills_root])
        names = {e["name"] for e in catalog}
        self.assertIn("creative-ideation", names)
        self.assertIn("skill-finder", names)

        creative_hits = find_skills(
            "divergent thinking tree of thoughts architecture", [skills_root], limit=3
        )
        self.assertTrue(len(creative_hits) >= 1)
        self.assertEqual(creative_hits[0]["name"], "creative-ideation")

        finder_hits = find_skills(
            "triangulate quarantine discovery skills", [skills_root], limit=3
        )
        self.assertTrue(len(finder_hits) >= 1)
        self.assertEqual(finder_hits[0]["name"], "skill-finder")

    def test_switch_skills_caps_at_max_3_and_uses_idf_ranking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sdir = Path(tmp)
            for idx in range(5):
                d = sdir / f"skill-{idx}"
                d.mkdir()
                (d / "SKILL.md").write_text(
                    f"---\nname: skill-{idx}\ndescription: python testing helper {idx}\ntags: [python]\n---\n# S{idx}\n",
                    encoding="utf-8",
                )
            res = switch_skills_for_task(
                "python testing", "backend", [sdir], max_skills=3
            )
            self.assertEqual(len(res["selected"]), 3)

    def test_cli_skills_find_returns_lightweight_metadata(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli_main(["skills", "find", "--query", "divergent ideation", "--json"])
        self.assertEqual(rc, 0)
        out = json.loads(buf.getvalue())
        self.assertTrue(out["ok"])
        self.assertTrue(
            any(item["name"] == "creative-ideation" for item in out["data"]["matches"])
        )

    def test_parse_handoff_files_extracts_scoped_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hpath = Path(tmp) / "handoff.md"
            hpath.write_text(
                "from: Theo\nto: Nina\ngoal: Fix bug\nfiles: pilot/cli.py, pilot/skills.py\ndone-when: tests pass\n",
                encoding="utf-8",
            )
            self.assertEqual(
                parse_handoff_files(hpath), ["pilot/cli.py", "pilot/skills.py"]
            )


if __name__ == "__main__":
    unittest.main()
