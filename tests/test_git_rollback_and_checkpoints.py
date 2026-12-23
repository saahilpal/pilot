"""Unit tests for git rollback refs, working-tree snapshots, checkpoints, and commits."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from pilot.checkpoint import read_latest_checkpoint, write_checkpoint
from pilot.git_ops import (
    commit_milestone,
    create_rollback_point,
    list_changed_source_files,
    rollback_run,
)
from pilot.storage import write_json_atomic


def _git(root: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, check=True
    )
    return proc.stdout.strip()


class TestGitRollbackAndCheckpoints(unittest.TestCase):
    def test_rollback_restores_uncommitted_and_untracked_without_touching_branch(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _git(root, "init")
            _git(root, "config", "user.email", "test@example.com")
            _git(root, "config", "user.name", "Test")
            (root / "app.py").write_text("v1\n", encoding="utf-8")
            _git(root, "add", "app.py")
            _git(root, "commit", "-m", "init")
            head_before = _git(root, "rev-parse", "HEAD")

            # Add uncommitted edit + untracked file before run
            (root / "app.py").write_text("v1-dirty\n", encoding="utf-8")
            (root / "notes.txt").write_text("keep me\n", encoding="utf-8")
            write_json_atomic(root / ".agent" / "state.json", {"phase": "Build"})

            snap = create_rollback_point(root, "run-42")
            self.assertEqual(snap["ref"], "refs/agent/pre/run-42")
            self.assertEqual(_git(root, "rev-parse", "HEAD"), head_before)

            # Simulate bad agent changes
            (root / "app.py").write_text("broken\n", encoding="utf-8")
            (root / "bad_new.py").write_text("junk\n", encoding="utf-8")
            (root / "notes.txt").unlink()

            rollback_run(root, "run-42")
            self.assertEqual(
                (root / "app.py").read_text(encoding="utf-8"), "v1-dirty\n"
            )
            self.assertEqual(
                (root / "notes.txt").read_text(encoding="utf-8"), "keep me\n"
            )
            self.assertFalse((root / "bad_new.py").exists())
            self.assertEqual(_git(root, "rev-parse", "HEAD"), head_before)

    def test_checkpoint_and_scoped_milestone_commit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _git(root, "init")
            _git(root, "config", "user.email", "test@example.com")
            _git(root, "config", "user.name", "Test")
            (root / "user_wip.txt").write_text("wip\n", encoding="utf-8")
            _git(root, "add", "user_wip.txt")
            _git(root, "commit", "-m", "init")

            agent = root / ".agent"
            write_json_atomic(agent / "state.json", {"phase": "Build"})
            write_checkpoint(
                agent,
                "run-1",
                step="step-1",
                next_action="write tests",
                decision_ids=["DEC-001"],
            )
            ckpt = read_latest_checkpoint(agent)
            self.assertIsNotNone(ckpt)
            self.assertEqual(ckpt["step"], "step-1")

            (root / "user_wip.txt").write_text("user uncommitted\n", encoding="utf-8")
            (root / "feature.py").write_text("print('ok')\n", encoding="utf-8")
            changed = list_changed_source_files(root)
            self.assertIn("feature.py", changed)

            res = commit_milestone(root, "feat: add feature", ["feature.py"])
            self.assertTrue(res["commit"])
            # User's unrelated uncommitted change remains untouched
            self.assertIn("user_wip.txt", _git(root, "status", "--porcelain"))


if __name__ == "__main__":
    unittest.main()
