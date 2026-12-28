"""TDD tests for v0.8: project-wide AI slop detector, safe cleaner, PostToolUse sensor, CLI, and skill."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from pilot.cli import main as cli_main
from pilot.commands import dispatch_slash_command
from pilot.security import run_post_tool_sensors
from pilot.skills import build_skill_catalog
from pilot.slop import remove_ai_slop_in_file, scan_ai_slop
from pilot.storage import write_json_atomic


class TestV08AiSlop(unittest.TestCase):
    def test_scan_and_clean_unused_import_and_detect_slop_markers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad = root / "app.py"
            bad.write_text(
                "import os\nimport sys\n\n# TODO: finish this later\ndef greet() -> str:\n    print('debug')\n    return sys.platform\n",
                encoding="utf-8",
            )
            findings = scan_ai_slop(root)
            kinds = {f["kind"] for f in findings}
            self.assertIn("unused_import", kinds)
            self.assertIn("todo_marker", kinds)
            self.assertIn("debug_print", kinds)

            cleaned = remove_ai_slop_in_file(bad)
            self.assertTrue(cleaned["changed"])
            new_src = bad.read_text(encoding="utf-8")
            self.assertNotIn("import os", new_src)
            self.assertIn("import sys", new_src)

    def test_post_tool_sensor_warns_on_ai_slop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(root / ".agent" / "state.json", {"phase": "Build"})
            (root / "mod.py").write_text(
                "import json\n\ndef stub():\n    pass\n",
                encoding="utf-8",
            )
            warnings = run_post_tool_sensors(
                root,
                {"agent_name": "backend", "is_write": True, "target_paths": ["mod.py"]},
            )
            self.assertTrue(any("slop" in w.lower() for w in warnings))

    def test_cli_slop_and_chat_cmd_and_deslop_skill(self) -> None:
        skills_root = (
            Path(__file__).resolve().parent.parent / "pilot" / "data" / "skills"
        )
        names = {e["name"] for e in build_skill_catalog([skills_root])}
        self.assertIn("deslop", names)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "README.md").write_text(
                "Let us delve into seamless synergy.\n", encoding="utf-8"
            )
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli_main(["--root", str(root), "slop", "scan", "--json"])
            self.assertEqual(rc, 1)
            out = json.loads(buf.getvalue())
            self.assertTrue(
                any(f["kind"] == "ai_filler_prose" for f in out["data"]["findings"])
            )

            cmd_res = dispatch_slash_command(root, "slop")
            self.assertTrue(cmd_res["ok"])
            self.assertGreaterEqual(cmd_res["data"]["count"], 1)


if __name__ == "__main__":
    unittest.main()
