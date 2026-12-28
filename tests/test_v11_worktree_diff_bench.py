"""TDD tests for v1.1: Git worktree sandbox, intent-clustered diff preview, and golden bench."""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from pilot.cli import main as cli_main
from pilot.evals import run_golden_bench
from pilot.git_ops import (
    build_intent_diff_preview,
    create_worktree_sandbox,
    drop_worktree_sandbox,
    merge_worktree_sandbox,
)


def _init_git_repo(repo: Path) -> None:
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(
        ["git", "add", "README.md"], cwd=repo, check=True, capture_output=True
    )
    subprocess.run(
        ["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True
    )


class TestV11WorktreeDiffBench(unittest.TestCase):
    def test_worktree_sandbox_create_merge_and_drop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_git_repo(repo)
            wt = create_worktree_sandbox(repo, "exp-1")
            wt_path = Path(wt["path"])
            self.assertTrue(wt_path.is_dir())

            (wt_path / "feature.py").write_text(
                "def ok() -> int:\n    return 42\n", encoding="utf-8"
            )
            subprocess.run(
                ["git", "add", "feature.py"],
                cwd=wt_path,
                check=True,
                capture_output=True,
            )
            subprocess.run(
                ["git", "commit", "-m", "add feature"],
                cwd=wt_path,
                check=True,
                capture_output=True,
            )

            # Main working tree does not have feature.py until merge
            self.assertFalse((repo / "feature.py").exists())
            merge_worktree_sandbox(repo, "exp-1")
            self.assertTrue((repo / "feature.py").exists())
            self.assertFalse(wt_path.exists())

            # Drop an unmerged worktree cleanly
            wt2 = create_worktree_sandbox(repo, "exp-2")
            drop_worktree_sandbox(repo, "exp-2")
            self.assertFalse(Path(wt2["path"]).exists())

    def test_intent_diff_preview_clusters_by_category(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_git_repo(repo)
            (repo / "pilot").mkdir()
            (repo / "tests").mkdir()
            (repo / "pilot" / "app.py").write_text("x = 1\n", encoding="utf-8")
            (repo / "tests" / "test_app.py").write_text(
                "def test_x(): assert True\n", encoding="utf-8"
            )
            (repo / "README.md").write_text("# Updated\n", encoding="utf-8")

            preview = build_intent_diff_preview(repo)
            self.assertIn("Core", preview["clusters"])
            self.assertIn("Tests", preview["clusters"])
            self.assertIn("Docs", preview["clusters"])
            self.assertEqual(preview["total_files"], 3)

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli_main(["--root", str(repo), "diff-preview", "--json"])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(buf.getvalue())["data"]["total_files"], 3)

    def test_golden_bench_runs_and_reports_pass_rate(self) -> None:
        res = run_golden_bench()
        self.assertTrue(res["ok"])
        self.assertEqual(res["passed"], res["total"])
        self.assertGreaterEqual(res["total"], 4)


if __name__ == "__main__":
    unittest.main()
