"""Tests for v22 first-time global skill setup and repo->global domain skill publishing."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from pilot.cli import main
from pilot.session import setup_auto
from pilot.skills import (
    CURATED_BEST_SKILLS,
    list_skills_by_team,
    publish_skill_to_global,
    sync_repo_domain_skills_to_global,
)
from pilot.storage import read_json, write_json_atomic


def _init_repo(repo: Path) -> Path:
    agent_dir = repo / ".agent"
    agent_dir.mkdir(parents=True, exist_ok=True)
    write_json_atomic(
        agent_dir / "state.json",
        {"phase": "Discover", "active_run_id": "default", "single_writer_owner": None},
    )
    (repo / "pyproject.toml").write_text("[project]\nname = 'demo'\n", encoding="utf-8")
    return agent_dir


def _make_skill(parent: Path, name: str, description: str = "Domain helper") -> Path:
    skill_dir = parent / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n\n# {name}\n",
        encoding="utf-8",
    )
    return skill_dir


class TestV22GlobalSkillSync(unittest.TestCase):
    def test_setup_auto_initializes_fresh_global_dir_and_hydrates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            _init_repo(repo)
            global_dir = root / "global_agent"

            result = setup_auto(repo, use_case="python cli", global_dir=global_dir)

            self.assertTrue((global_dir / "skills").is_dir())
            self.assertTrue(any((global_dir / "skills").iterdir()))
            self.assertTrue(
                (repo / ".agents" / "skills" / "pilot-company" / "SKILL.md").is_file()
            )
            self.assertIn("pilot-company", result["hydrated_skills"])
            self.assertEqual(result["curated_best_skills"], list(CURATED_BEST_SKILLS))
            self.assertGreater(len(CURATED_BEST_SKILLS), 0)

    def test_setup_auto_initializes_empty_global_skills_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            _init_repo(repo)
            global_dir = root / "global_agent"
            (global_dir / "skills").mkdir(parents=True, exist_ok=True)

            result = setup_auto(repo, global_dir=global_dir)

            self.assertTrue(
                (
                    global_dir / "skills" / "development" / "deslop" / "SKILL.md"
                ).is_file()
            )
            self.assertIn("deslop", result["hydrated_skills"])

    def test_publish_skill_to_global_copies_pins_and_lists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            global_dir = root / "global_agent"
            skill_dir = _make_skill(
                root / "src",
                "postgres-rls",
                "Row-level security patterns for Postgres.",
            )

            entry = publish_skill_to_global(
                skill_dir, global_dir=global_dir, category="domain"
            )

            dst_skill = global_dir / "skills" / "domain" / "postgres-rls"
            self.assertTrue((dst_skill / "SKILL.md").is_file())
            self.assertEqual(entry["name"], "postgres-rls")
            self.assertEqual(entry["category"], "domain")
            self.assertTrue(entry["scan_ok"])

            lock_data = read_json(global_dir / "skills.lock", {})
            self.assertIn("postgres-rls", lock_data.get("skills", {}))
            self.assertTrue(lock_data["skills"]["postgres-rls"]["scan_ok"])

            by_team = list_skills_by_team([global_dir / "skills"])
            domain_names = [item["name"] for item in by_team.get("domain", [])]
            self.assertIn("postgres-rls", domain_names)

    def test_publish_skill_to_global_rejects_node_modules_and_risky_script(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            global_dir = root / "global_agent"

            nm_skill = _make_skill(root / "src", "bad-nm")
            (nm_skill / "node_modules" / "pkg").mkdir(parents=True, exist_ok=True)
            with self.assertRaises(ValueError):
                publish_skill_to_global(nm_skill, global_dir=global_dir)

            risky_skill = _make_skill(root / "src", "bad-script")
            (risky_skill / "helper.py").write_text(
                "import subprocess\nsubprocess.run(['ls'])\n", encoding="utf-8"
            )
            with self.assertRaises(ValueError):
                publish_skill_to_global(risky_skill, global_dir=global_dir)

            missing_md = root / "src" / "no-md"
            missing_md.mkdir(parents=True, exist_ok=True)
            with self.assertRaises(ValueError):
                publish_skill_to_global(missing_md, global_dir=global_dir)

    def test_sync_repo_domain_skills_to_global(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            global_dir = root / "global_agent"
            _init_repo(repo)

            # Pre-existing global skill should not be re-published
            _make_skill(global_dir / "skills" / "domain", "existing-skill")
            _make_skill(repo / "skills" / "domain", "existing-skill")

            # New domain skills in both repo locations + excluded 'pilot'
            _make_skill(repo / "skills" / "domain", "stripe-billing")
            _make_skill(repo / ".agents" / "skills", "supabase-rls")
            _make_skill(repo / ".agents" / "skills", "pilot")

            published = sync_repo_domain_skills_to_global(repo, global_dir=global_dir)
            pub_names = {item["name"] for item in published}

            self.assertEqual(pub_names, {"stripe-billing", "supabase-rls"})
            self.assertTrue(
                (
                    global_dir / "skills" / "domain" / "stripe-billing" / "SKILL.md"
                ).is_file()
            )
            self.assertTrue(
                (
                    global_dir / "skills" / "domain" / "supabase-rls" / "SKILL.md"
                ).is_file()
            )
            self.assertFalse((global_dir / "skills" / "domain" / "pilot").exists())

    def test_cli_skills_publish_and_sync_global(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_home = root / "home"
            fake_home.mkdir(parents=True, exist_ok=True)
            repo = root / "repo"
            _init_repo(repo)

            custom_skill = _make_skill(
                root / "external", "fast-api-auth", "FastAPI auth"
            )
            _make_skill(
                repo / ".agents" / "skills", "celery-workers", "Celery patterns"
            )

            with patch.object(Path, "home", return_value=fake_home):
                out_pub = io.StringIO()
                with redirect_stdout(out_pub):
                    rc_pub = main(
                        [
                            "--root",
                            str(repo),
                            "skills",
                            "publish",
                            str(custom_skill),
                            "--category",
                            "domain",
                            "--json",
                        ]
                    )
                self.assertEqual(rc_pub, 0)
                pub_payload = json.loads(out_pub.getvalue())
                self.assertTrue(pub_payload["ok"])
                self.assertEqual(pub_payload["data"]["name"], "fast-api-auth")
                self.assertTrue(
                    (
                        fake_home
                        / ".agent"
                        / "skills"
                        / "domain"
                        / "fast-api-auth"
                        / "SKILL.md"
                    ).is_file()
                )

                out_sync = io.StringIO()
                with redirect_stdout(out_sync):
                    rc_sync = main(
                        ["--root", str(repo), "skills", "sync-global", "--json"]
                    )
                self.assertEqual(rc_sync, 0)
                sync_payload = json.loads(out_sync.getvalue())
                self.assertTrue(sync_payload["ok"])
                synced_names = [
                    item["name"] for item in sync_payload["data"]["published"]
                ]
                self.assertEqual(synced_names, ["celery-workers"])
                self.assertTrue(
                    (
                        fake_home
                        / ".agent"
                        / "skills"
                        / "domain"
                        / "celery-workers"
                        / "SKILL.md"
                    ).is_file()
                )


if __name__ == "__main__":
    unittest.main()
