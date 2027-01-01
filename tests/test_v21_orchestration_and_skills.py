"""Tests for v21 global->repo skill hydration, skill-wiring, Maya orchestration, and hook fixes."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from pilot.adapters import get_adapter
from pilot.agents import (
    build_handoff_brief,
    get_specialist,
    load_company_roster,
    load_roster,
)
from pilot.cli import main
from pilot.commands import (
    PILOT_CHAT_COMMANDS,
    SLASH_COMMANDS,
    parse_chat_command,
    parse_chat_command_with_args,
)
from pilot.installer import detect_apps, init_global_layout
from pilot.security import evaluate_hook_policy
from pilot.session import build_prompt_context, setup_auto
from pilot.skills import (
    build_skill_catalog,
    parse_skill_frontmatter,
)
from pilot.storage import read_json, write_json_atomic

REPO_ROOT = Path(__file__).resolve().parent.parent


def _init_repo(repo: Path) -> Path:
    agent_dir = repo / ".agent"
    agent_dir.mkdir(parents=True, exist_ok=True)
    write_json_atomic(
        agent_dir / "state.json",
        {"phase": "Discover", "active_run_id": "default", "single_writer_owner": None},
    )
    return agent_dir


class TestV21OrchestrationAndSkills(unittest.TestCase):
    def test_global_skills_populated_and_repo_hydrated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            global_dir = tmp_path / "global_agent"
            init_global_layout(global_dir)

            self.assertTrue(
                (
                    global_dir / "skills" / "common" / "pilot-company" / "SKILL.md"
                ).is_file()
            )
            self.assertTrue(
                (
                    global_dir / "skills" / "development" / "deslop" / "SKILL.md"
                ).is_file()
            )
            self.assertFalse(
                (global_dir / "skills" / "common" / "pilot-company").is_symlink()
            )

            repo = tmp_path / "repo"
            repo.mkdir()
            (repo / "pyproject.toml").write_text(
                "[project]\nname='demo'\n", encoding="utf-8"
            )
            _init_repo(repo)
            result = setup_auto(
                repo, use_case="build python cli", global_dir=global_dir
            )

            hydrated = result["hydrated_skills"]
            self.assertIn("pilot-company", hydrated)
            self.assertIn("anti-sycophancy", hydrated)
            self.assertIn("deslop", hydrated)
            self.assertIn("ponytail", hydrated)
            for name in hydrated:
                skill_md = repo / ".agents" / "skills" / name / "SKILL.md"
                self.assertTrue(skill_md.is_file(), f"Missing hydrated skill: {name}")
                self.assertFalse(skill_md.is_symlink())

            lock_data = read_json(repo / ".agent" / "skills.lock", {})
            for name in hydrated:
                self.assertIn(name, lock_data.get("skills", {}))

    def test_cli_skills_collect(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = main(
                    [
                        "--root",
                        str(repo),
                        "skills",
                        "collect",
                        "--task",
                        "python",
                        "--json",
                    ]
                )
            self.assertEqual(rc, 0)
            out = json.loads(buf.getvalue())
            self.assertTrue(out["ok"])
            self.assertIn("hydrated", out["data"])

    def test_index_toml_skills_exist_and_company_roles_resolve(self) -> None:
        catalog = build_skill_catalog(
            [
                REPO_ROOT / "pilot" / "data" / "skills",
                REPO_ROOT / ".agents" / "skills",
            ]
        )
        known_skills = {entry["name"] for entry in catalog}
        roster = load_roster()
        for agent_name, spec in roster.items():
            for skill in spec.get("skills", []):
                self.assertIn(
                    skill,
                    known_skills,
                    f"Agent '{agent_name}' references missing skill '{skill}'",
                )
        company = load_company_roster()
        for role_name, spec in company.items():
            for skill in spec.get("skills", []):
                self.assertIn(
                    skill,
                    known_skills,
                    f"Company role '{role_name}' references missing skill '{skill}'",
                )

        nina = get_specialist("nina")
        self.assertEqual(nina["name"], "backend")
        sara = get_specialist("sara")
        self.assertEqual(sara["name"], "devops")
        self.assertIn("find-skills", sara["skills"])

        brief = build_handoff_brief(
            "nina",
            objective="Implement Python backend endpoint",
            output_format="diff",
            project_root=REPO_ROOT,
        )
        self.assertTrue(brief["skill_paths"])

    def test_parse_skill_frontmatter_unfolds_multiline_descriptions(self) -> None:
        pe_meta = parse_skill_frontmatter(
            REPO_ROOT
            / ".agents"
            / "skills"
            / "prompt-engineering-patterns"
            / "SKILL.md"
        )
        self.assertNotIn(pe_meta["description"], (">-", ">", "|", "|-", ""))
        self.assertIn("optimize a prompt", pe_meta["description"])

        tr_meta = parse_skill_frontmatter(
            REPO_ROOT / ".agents" / "skills" / "tavily-research" / "SKILL.md"
        )
        self.assertNotIn(tr_meta["description"], (">-", ">", "|", "|-", ""))
        self.assertIn("Tavily", tr_meta["description"])

    def test_build_prompt_context_maya_researcher_and_skills(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)
            ctx = build_prompt_context(repo, "research best-practice python testing")
            self.assertIn("Orchestrator: Maya", ctx)
            self.assertIn("RecommendedAgent: researcher", ctx)
            self.assertIn("Skills:", ctx)

    def test_shell_write_enforces_design_freeze_and_single_writer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            agent_dir = _init_repo(repo)

            # Discover phase: shell write to source blocked, read-only & docs allowed
            allowed, reason = evaluate_hook_policy(
                repo,
                {
                    "agent_name": "nina",
                    "command": "echo x > src/app.py",
                    "is_write": False,
                },
            )
            self.assertFalse(allowed)
            self.assertIn("Design freeze", reason)

            allowed_doc, _ = evaluate_hook_policy(
                repo,
                {
                    "agent_name": "ben",
                    "command": "echo x > .agent/docs/README.md",
                    "is_write": False,
                },
            )
            self.assertTrue(allowed_doc)

            allowed_test, _ = evaluate_hook_policy(
                repo,
                {
                    "agent_name": "nina",
                    "command": "python3 -m unittest discover -s tests -q",
                    "is_write": False,
                },
            )
            self.assertTrue(allowed_test)

            # Build phase: single_writer_owner held by leo -> nina blocked, leo allowed
            state = read_json(agent_dir / "state.json", {})
            state["phase"] = "Build"
            state["single_writer_owner"] = "leo"
            write_json_atomic(agent_dir / "state.json", state)

            allowed_other, reason_other = evaluate_hook_policy(
                repo,
                {
                    "agent_name": "nina",
                    "command": "echo x > src/app.py",
                    "is_write": False,
                },
            )
            self.assertFalse(allowed_other)
            self.assertIn("Single-writer lock", reason_other)

            allowed_owner, _ = evaluate_hook_policy(
                repo,
                {
                    "agent_name": "leo",
                    "command": "echo x > src/ui/app.py",
                    "is_write": False,
                },
            )
            self.assertTrue(allowed_owner)

    def test_hook_malformed_json_pretool_deny_session_start_and_user_prompt(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_repo(repo)

            # 1. Malformed JSON -> exit 2 (fail-closed)
            old_stdin = sys.stdin
            sys.stdin = io.StringIO("{bad json")
            err_buf = io.StringIO()
            try:
                with redirect_stderr(err_buf):
                    rc = main(["--root", str(repo), "hook", "--app", "claude"])
            finally:
                sys.stdin = old_stdin
            self.assertEqual(rc, 2)
            self.assertIn("Invalid hook JSON", err_buf.getvalue())

            # 2. PreToolUse block -> hookSpecificOutput.permissionDecision == "deny" and exit 2
            sys.stdin = io.StringIO(
                json.dumps(
                    {
                        "hook_event_name": "PreToolUse",
                        "tool_name": "Write",
                        "tool_input": {"file_path": "src/app.py"},
                        "agent_name": "nina",
                    }
                )
            )
            out_buf = io.StringIO()
            err_buf = io.StringIO()
            try:
                with redirect_stdout(out_buf), redirect_stderr(err_buf):
                    rc = main(["--root", str(repo), "hook", "--app", "claude"])
            finally:
                sys.stdin = old_stdin
            self.assertEqual(rc, 2)
            deny_payload = json.loads(out_buf.getvalue())
            self.assertEqual(
                deny_payload["hookSpecificOutput"]["permissionDecision"], "deny"
            )

            # 3. SessionStart -> hookSpecificOutput.hookEventName == "SessionStart"
            out_buf = io.StringIO()
            with redirect_stdout(out_buf):
                rc = main(
                    ["--root", str(repo), "hook", "--app", "claude", "--session-start"]
                )
            self.assertEqual(rc, 0)
            ss_payload = json.loads(out_buf.getvalue())
            self.assertEqual(
                ss_payload["hookSpecificOutput"]["hookEventName"], "SessionStart"
            )

            # 4. UserPromptSubmit dispatches /pilot status
            sys.stdin = io.StringIO(
                json.dumps(
                    {"hook_event_name": "UserPromptSubmit", "prompt": "/pilot status"}
                )
            )
            out_buf = io.StringIO()
            try:
                with redirect_stdout(out_buf):
                    rc = main(
                        [
                            "--root",
                            str(repo),
                            "hook",
                            "--app",
                            "claude",
                            "--user-prompt",
                        ]
                    )
            finally:
                sys.stdin = old_stdin
            self.assertEqual(rc, 0)
            up_payload = json.loads(out_buf.getvalue())
            self.assertIn(
                "Command /pilot status:",
                up_payload["hookSpecificOutput"]["additionalContext"],
            )

    def test_commands_and_adapters_wiring(self) -> None:
        self.assertEqual(parse_chat_command("/pilot status"), "status")
        self.assertEqual(
            parse_chat_command_with_args("/pilot research python testing"),
            ("research", "python testing"),
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            claude_files = get_adapter("claude").build_config_files("python3", root)
            settings = json.loads(claude_files[root / ".claude" / "settings.json"])
            self.assertEqual(
                settings["hooks"]["PreToolUse"][0]["hooks"][0]["onFailure"], "block"
            )
            self.assertIn("SessionStart", settings["hooks"])
            self.assertIn("Maya", claude_files[root / "CLAUDE.md"])
            for cmd in (*SLASH_COMMANDS, *PILOT_CHAT_COMMANDS):
                self.assertIn(root / ".claude" / "commands" / f"{cmd}.md", claude_files)

            codex_files = get_adapter("codex").build_config_files("python3", root)
            codex_hooks = json.loads(codex_files[root / ".codex" / "hooks.json"])
            self.assertIn("SessionStart", codex_hooks["hooks"])
            self.assertIn("UserPromptSubmit", codex_hooks["hooks"])
            self.assertIn("Maya", codex_files[root / "AGENTS.md"])

            agy_files = get_adapter("agy").build_config_files("python3", root)
            agy_hooks = json.loads(agy_files[root / ".agents" / "hooks.json"])
            self.assertNotIn("hooks", agy_hooks)
            self.assertNotIn("fail_closed", agy_hooks)
            self.assertIn("PreInvocation", agy_hooks["pilot"])
            self.assertIn("Stop", agy_hooks["pilot"])
            self.assertIn(root / ".agents" / "rules" / "pilot.md", agy_files)
            for cmd in (*SLASH_COMMANDS, *PILOT_CHAT_COMMANDS):
                self.assertIn(root / ".agents" / "workflows" / f"{cmd}.md", agy_files)

            (root / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
            self.assertNotIn("generic", detect_apps(root, root))
            self.assertIn("generic", detect_apps(root, root, include_generic=True))
