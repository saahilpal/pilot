"""TDD tests for v18 systems-level upgrades: impact, reflexion, mutation eval, SessionStart."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from pilot.adapters.agy import AgyAdapter
from pilot.cli import main
from pilot.evals import run_mutation_eval
from pilot.storage import write_json_atomic
from pilot.synapse import analyze_blast_impact
from pilot.verifier import run_verifier

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestV18SystemsLevel(unittest.TestCase):
    def test_analyze_blast_impact_finds_dependents_and_tests(self) -> None:
        impact = analyze_blast_impact(REPO_ROOT, "pilot/storage.py")
        self.assertEqual(impact["target"], "pilot/storage.py")
        self.assertIn("pilot/verifier.py", impact["dependents"])
        self.assertTrue(
            any(t.startswith("tests/test_") for t in impact["targeted_tests"]),
            f"Expected test files in targeted_tests, got {impact['targeted_tests']}",
        )

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(
                ["--root", str(REPO_ROOT), "impact", "pilot/storage.py", "--json"]
            )
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["data"]["target"], "pilot/storage.py")

    def test_closed_loop_reflexion_records_and_promotes_episode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent = root / ".agent"
            (root / "tests").mkdir()
            test_file = root / "tests" / "test_sample.py"
            test_file.write_text(
                "import unittest\nclass T(unittest.TestCase):\n    def test_fail(self):\n        self.assertEqual(1, 2)\n",
                encoding="utf-8",
            )
            write_json_atomic(
                agent / "state.json",
                {
                    "phase": "Build",
                    "verify_commands": [
                        f"{sys.executable} -m unittest discover -s tests"
                    ],
                },
            )
            write_json_atomic(agent / "decisions.json", {"decisions": []})
            write_json_atomic(agent / "features.json", {"features": []})

            fail_res = run_verifier(root)
            self.assertFalse(fail_res["ok"])

            ep_path = agent / "memory" / "episodes.jsonl"
            self.assertTrue(ep_path.is_file())
            episodes = [
                json.loads(line)
                for line in ep_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            self.assertEqual(len(episodes), 1)
            self.assertFalse(episodes[0]["verified"])

            test_file.write_text(
                "import unittest\nclass T(unittest.TestCase):\n    def test_passes_now(self):\n        self.assertEqual(1, 1)\n",
                encoding="utf-8",
            )
            pass_res = run_verifier(root)
            self.assertTrue(pass_res["ok"])

            episodes = [
                json.loads(line)
                for line in ep_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            self.assertGreaterEqual(len(episodes), 2)
            self.assertTrue(episodes[-1]["verified"])

    def test_security_mutation_eval_kills_all_mutants(self) -> None:
        res = run_mutation_eval(REPO_ROOT, max_mutants=4)
        self.assertTrue(res["ok"])
        self.assertEqual(res["survived"], 0)
        self.assertEqual(res["mutation_score"], 1.0)
        self.assertEqual(res["killed"], 4)

    def test_session_start_hook_and_agy_config(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(
                ["--root", str(REPO_ROOT), "hook", "--app", "agy", "--session-start"]
            )
        self.assertEqual(rc, 0)
        out = json.loads(buf.getvalue())
        self.assertIn("injectSteps", out)
        msg = out["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertTrue(msg)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = AgyAdapter().build_config_files("python3", root)
            hooks_cfg = json.loads(files[root / ".agents" / "hooks.json"])
            ss_cmd = hooks_cfg["pilot"]["SessionStart"][0]["command"]
            self.assertIn("--app agy --session-start", ss_cmd)
