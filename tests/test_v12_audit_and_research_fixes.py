"""TDD tests for v1.2: 9 audit fixes + hash-chained logs, AST PageRank repo map, and compact/vault."""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from pilot.agents import load_company_roster
from pilot.cli import main as cli_main
from pilot.git_ops import create_worktree_sandbox, merge_worktree_sandbox
from pilot.researcher import load_capability_matrix
from pilot.security import evaluate_hook_policy
from pilot.session import setup_auto
from pilot.storage import (
    append_event,
    regenerate_views,
    verify_event_chain,
    write_json_atomic,
)
from pilot.synapse import build_ranked_repo_map


def _init_git_repo(repo: Path) -> None:
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "t@e.com"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "T"], cwd=repo, check=True, capture_output=True
    )
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    subprocess.run(
        ["git", "add", "README.md"], cwd=repo, check=True, capture_output=True
    )
    subprocess.run(
        ["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True
    )


class TestV12AuditAndResearchFixes(unittest.TestCase):
    def test_shell_wrappers_node_bash_ruby_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Build", "single_writer_owner": "backend"},
            )
            for cmd in (
                "node -e \"require('fs').writeFileSync('.agent/state.json','{}')\"",
                "bash -c 'echo x > tests/test_a.py'",
                "ruby -e \"File.write('.agent/approvals.json','{}')\"",
            ):
                ok, _ = evaluate_hook_policy(
                    root, {"agent_name": "backend", "command": cmd}
                )
                self.assertFalse(ok, f"Expected blocked: {cmd}")

    def test_human_error_output_respects_no_json_and_setup_enables_seal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(root / ".agent" / "state.json", {"phase": "Discover"})
            setup_auto(root)
            self.assertTrue((root / ".agent" / ".state.seal.json").is_file())

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli_main(["--root", str(root), "phase", "Build"])
            self.assertEqual(rc, 1)
            self.assertFalse(buf.getvalue().lstrip().startswith("{"))
            self.assertIn("[pilot phase] ERROR", buf.getvalue())

    def test_worktree_dirty_merge_blocked_and_stale_recreate_works(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_git_repo(repo)
            wt = create_worktree_sandbox(repo, "exp-dirty")
            (Path(wt["path"]) / "uncommitted.py").write_text(
                "x = 1\n", encoding="utf-8"
            )
            with self.assertRaises(RuntimeError):
                merge_worktree_sandbox(repo, "exp-dirty")

            # Stale worktree with same name can be recreated cleanly
            wt2 = create_worktree_sandbox(repo, "exp-dirty")
            self.assertTrue(Path(wt2["path"]).is_dir())

    def test_markdown_pipe_escaping_and_generic_capabilities(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            agent_dir = Path(tmp) / ".agent"
            write_json_atomic(
                agent_dir / "decisions.json",
                {
                    "decisions": [
                        {
                            "id": "DEC-1",
                            "topic": "t",
                            "status": "decided",
                            "choice": "A | B",
                            "reason": "X | Y",
                        }
                    ]
                },
            )
            regenerate_views(agent_dir)
            md = (agent_dir / "kickoff" / "decisions.md").read_text(encoding="utf-8")
            self.assertIn(r"A \| B", md)

        caps = load_capability_matrix()
        self.assertIn("generic", caps)

    def test_hash_chained_events_and_ast_ranked_repo_map_and_compact_and_vault(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent_dir = root / ".agent"
            write_json_atomic(
                agent_dir / "state.json", {"phase": "Build", "active_run_id": "r1"}
            )
            for i in range(6):
                append_event(agent_dir, "r1", "test:ev", {"i": i})

            ev_path = agent_dir / "runs" / "r1" / "events.jsonl"
            ok, errs = verify_event_chain(ev_path)
            self.assertTrue(ok, f"Unexpected chain errors: {errs}")

            # Tamper line 2
            lines = ev_path.read_text(encoding="utf-8").splitlines()
            lines[1] = lines[1].replace('"i": 1', '"i": 999')
            ev_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            ok_bad, _ = verify_event_chain(ev_path)
            self.assertFalse(ok_bad)

            # Ranked repo map
            (root / "core.py").write_text(
                "class Engine:\n    def run(self) -> None:\n        pass\n",
                encoding="utf-8",
            )
            (root / "app.py").write_text(
                "from core import Engine\n\ndef main() -> None:\n    Engine().run()\n",
                encoding="utf-8",
            )
            rmap = build_ranked_repo_map(root)
            self.assertIn("core.py", rmap)
            self.assertIn("class Engine", rmap)

            # Vault status & compact CLI
            buf_v = io.StringIO()
            with contextlib.redirect_stdout(buf_v):
                rc_v = cli_main(["--root", str(root), "vault", "status", "--json"])
            self.assertEqual(rc_v, 0)
            self.assertEqual(
                json.loads(buf_v.getvalue())["data"]["allowed_agent"], "mike"
            )

            buf_c = io.StringIO()
            with contextlib.redirect_stdout(buf_c):
                rc_c = cli_main(
                    ["--root", str(root), "compact", "--keep", "2", "--json"]
                )
            self.assertEqual(rc_c, 0)

    def test_maya_and_sam_are_orchestrator_only(self) -> None:
        roster = load_company_roster()
        self.assertIs(roster["maya"]["orchestrator_only"], True)
        self.assertIs(roster["sam"]["orchestrator_only"], True)


if __name__ == "__main__":
    unittest.main()
