"""Tests for v3.1/v0.7 UX, security, verifier, Synapse, and dynamic skill fixes."""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from pilot.adapters.codex import CodexAdapter
from pilot.cli import main as cli_main
from pilot.commands import PILOT_CHAT_COMMANDS, SLASH_COMMANDS, dispatch_slash_command
from pilot.handlers.writer import handle_writer
from pilot.installer import install_apps
from pilot.security import evaluate_hook_policy
from pilot.session import (
    auto_detect_repo_profile,
    build_prompt_context,
    process_user_prompt_hook,
)
from pilot.skills import sync_active_skills
from pilot.slop import scan_test_gaming
from pilot.state_machine import start_hotfix
from pilot.storage import (
    read_json,
    seal_state_files,
    write_json_atomic,
)
from pilot.verifier import run_verifier


def _init_project(root: Path) -> Path:
    agent_dir = root / ".agent"
    agent_dir.mkdir(parents=True, exist_ok=True)
    write_json_atomic(
        agent_dir / "state.json",
        {"phase": "Discover", "active_run_id": "default", "single_writer_owner": None},
    )
    return agent_dir


def _init_git_repo(root: Path) -> None:
    subprocess.run(["git", "init"], cwd=str(root), capture_output=True, check=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=str(root),
        capture_output=True,
        check=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test User"],
        cwd=str(root),
        capture_output=True,
        check=True,
    )


def _run_cli(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "pilot.cli", "--root", str(root), *args],
        capture_output=True,
        text=True,
        check=False,
    )


class TestV31V07UxAndArchitecture(unittest.TestCase):
    """Covers hotfix mode, shell security, diff-scoped verifier, Synapse, and skills."""

    def test_hotfix_from_discover_and_ship_keeps_build_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_project(root)
            agent_dir = root / ".agent"

            # Hotfix from Discover via CLI
            proc = _run_cli(root, "cycle", "hotfix", "--note", "fix-cli", "--json")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["data"]["phase"], "Build")
            self.assertTrue(payload["data"]["hotfix"])
            self.assertEqual(payload["data"]["hotfix_note"], "fix-cli")
            self.assertTrue(payload["data"]["seal_required"])

            # Single-writer lock is still required in Build
            allowed, reason = evaluate_hook_policy(
                root,
                {
                    "agent_name": "nina",
                    "is_write": True,
                    "target_paths": ["pilot/cli.py"],
                },
            )
            self.assertFalse(allowed)
            self.assertIn("Single-writer lock required", reason)

            # Acquire writer and verify tests/ block still applies to non-tester
            handle_writer(agent_dir, "acquire", "nina", as_json=True)
            allowed_src, _ = evaluate_hook_policy(
                root,
                {
                    "agent_name": "nina",
                    "is_write": True,
                    "target_paths": ["pilot/cli.py"],
                },
            )
            self.assertTrue(allowed_src)
            allowed_test, test_reason = evaluate_hook_policy(
                root,
                {
                    "agent_name": "nina",
                    "is_write": True,
                    "target_paths": ["tests/test_a.py"],
                },
            )
            self.assertFalse(allowed_test)
            self.assertIn("Quinn/Eva", test_reason)

            # Hotfix also works from Ship
            state = read_json(agent_dir / "state.json", {})
            state["phase"] = "Ship"
            write_json_atomic(agent_dir / "state.json", state)
            seal_state_files(agent_dir)
            ship_state = start_hotfix(agent_dir, note="ship-hotfix")
            self.assertEqual(ship_state["phase"], "Build")
            self.assertEqual(ship_state["hotfix_note"], "ship-hotfix")

            # Procedure hints mention pilot cycle hotfix in Discover/Ship
            ctx = build_prompt_context(root, "quick bugfix", include_repo_map=False)
            self.assertIn("Build", ctx)
            state["phase"] = "Discover"
            write_json_atomic(agent_dir / "state.json", state)
            seal_state_files(agent_dir)
            disc_ctx = build_prompt_context(
                root, "quick bugfix", include_repo_map=False
            )
            self.assertIn("pilot cycle hotfix", disc_ctx)

    def test_shell_security_allows_readonly_install_queries_and_blocks_mutations(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_project(root)
            agent_dir = root / ".agent"
            start_hotfix(agent_dir, note="sec-test")
            handle_writer(agent_dir, "acquire", "nina", as_json=True)

            # Read-only commands mentioning "install" must be allowed
            for cmd in (
                'synap search "install-manifest"',
                'rg "install" pilot/',
                "git status",
            ):
                ok, reason = evaluate_hook_policy(
                    root, {"agent_name": "nina", "is_write": False, "command": cmd}
                )
                self.assertTrue(ok, f"Expected {cmd!r} allowed, got: {reason}")

            # Package install, mv tests, and sed -i outside write_paths must be blocked
            ok_pip, _ = evaluate_hook_policy(
                root,
                {"agent_name": "main", "is_write": False, "command": "pip install foo"},
            )
            self.assertFalse(ok_pip)

            ok_mv, _ = evaluate_hook_policy(
                root,
                {
                    "agent_name": "nina",
                    "is_write": False,
                    "command": "mv tests tests_bak",
                },
            )
            self.assertFalse(ok_mv)

            # Frontend agent has write_paths=["src/"], so sed -i on pilot/cli.py is blocked
            handle_writer(agent_dir, "release", "nina", force=True, as_json=True)
            handle_writer(agent_dir, "acquire", "frontend", as_json=True)
            ok_sed, sed_reason = evaluate_hook_policy(
                root,
                {
                    "agent_name": "frontend",
                    "is_write": False,
                    "command": "sed -i '' 's/a/b/' pilot/cli.py",
                },
            )
            self.assertFalse(ok_sed)
            self.assertIn("outside", sed_reason)

    def test_diff_scoped_verifier_and_test_gaming_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_git_repo(root)
            _init_project(root)
            (root / "legacy.py").write_text(
                "# TODO: untouched legacy\n", encoding="utf-8"
            )
            (root / "clean.py").write_text(
                "def ok() -> int:\n    return 1\n", encoding="utf-8"
            )
            (root / "tests").mkdir()
            (root / "tests" / "test_ok.py").write_text(
                "import unittest\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertEqual(1, 1)\n",
                encoding="utf-8",
            )
            subprocess.run(
                ["git", "add", "."], cwd=str(root), capture_output=True, check=True
            )
            subprocess.run(
                ["git", "commit", "-m", "init"],
                cwd=str(root),
                capture_output=True,
                check=True,
            )

            # Modify only clean.py with valid code -> legacy.py TODO is ignored
            (root / "clean.py").write_text(
                "def ok() -> int:\n    return 2\n", encoding="utf-8"
            )
            res = run_verifier(
                root,
                commands=["python3 -m unittest discover -s tests -q"],
                use_sandbox=False,
            )
            self.assertTrue(res["ok"], res)

            # Add TODO in changed file -> run_verifier fails on slop
            (root / "clean.py").write_text(
                "# TODO: new slop\ndef ok() -> int:\n    return 2\n", encoding="utf-8"
            )
            res_slop = run_verifier(
                root,
                commands=["python3 -m unittest discover -s tests -q"],
                use_sandbox=False,
            )
            self.assertFalse(res_slop["ok"])

            # Test gaming catches assert 1 == 1, sole assert x is not None, and xfail without reason
            (root / "tests" / "test_gaming.py").write_text(
                "import pytest\n\n"
                "@pytest.mark.xfail\n"
                "def test_const_cmp():\n"
                "    assert 1 == 1\n\n"
                "def test_only_not_none():\n"
                "    x = 1\n"
                "    assert x is not None\n",
                encoding="utf-8",
            )
            gaming = scan_test_gaming(root)
            details = "\n".join(f["detail"] for f in gaming)
            self.assertIn("xfail", details)
            self.assertIn("Constant-literal", details)
            self.assertIn("is not None", details)

    def test_installer_clean_markers_codex_mcp_preserved_and_commands(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_project(root)
            agent_dir = root / ".agent"
            state = read_json(agent_dir / "state.json", {})
            state["synapse_enabled"] = True
            write_json_atomic(agent_dir / "state.json", state)

            # Dirty CLAUDE.md and AGENTS.md with duplicate/orphan PILOT:START markers
            (root / "CLAUDE.md").write_text(
                "<!-- PILOT:START -->\n\n<!-- PILOT:START -->\nold\n<!-- PILOT:END -->\n\nUser note\n",
                encoding="utf-8",
            )
            (root / "AGENTS.md").write_text(
                "<!-- PILOT:START -->\n<!-- PILOT:START -->\nold\n<!-- PILOT:END -->\n",
                encoding="utf-8",
            )
            (root / ".codex").mkdir(parents=True, exist_ok=True)
            (root / ".codex" / "config.toml").write_text(
                '[mcp_servers.synap]\ncommand = "synap"\nargs = ["mcp"]\n',
                encoding="utf-8",
            )

            install_apps(root, ["claude", "codex"], python_cmd=sys.executable)

            for fname in ("CLAUDE.md", "AGENTS.md"):
                text = (root / fname).read_text(encoding="utf-8")
                self.assertEqual(text.count("<!-- PILOT:START -->"), 1, fname)
                self.assertEqual(text.count("<!-- PILOT:END -->"), 1, fname)
            self.assertIn("User note", (root / "CLAUDE.md").read_text(encoding="utf-8"))

            codex_toml = (root / ".codex" / "config.toml").read_text(encoding="utf-8")
            self.assertIn("[mcp_servers.synap]", codex_toml)
            # Re-running CodexAdapter preserves [mcp_servers.synap]
            files = CodexAdapter().build_config_files(sys.executable, root)
            self.assertIn("[mcp_servers.synap]", files[root / ".codex" / "config.toml"])

            self.assertIn("slop", PILOT_CHAT_COMMANDS)
            self.assertIn("slop", SLASH_COMMANDS)
            slop_res = dispatch_slash_command(root, "slop", "extra-arg")
            self.assertTrue(slop_res["ok"])
            self.assertEqual(slop_res.get("args"), "extra-arg")

            # UserPromptSubmit syncs active skills when matched skills exist
            hook_out = process_user_prompt_hook(
                root, agent_dir, "audit security and deslop code"
            )
            self.assertIn("Phase:", hook_out)

    def test_verifier_non_git_subdir_inside_git_repo_gets_full_slop_scan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(
                ["git", "init"], cwd=str(root), capture_output=True, check=True
            )
            sub = root / "sub"
            sub.mkdir()
            (sub / "app.py").write_text("# TODO: sub slop\n", encoding="utf-8")
            res = run_verifier(
                sub,
                commands=["python3 -c 'pass'"],
                use_sandbox=False,
            )
            self.assertFalse(res["ok"], res)
            self.assertTrue(
                any(f["file"].endswith("app.py") for f in res.get("slop_findings", [])),
                res,
            )

    def test_init_then_doctor_and_writer_phase_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            init_buf = io.StringIO()
            with contextlib.redirect_stdout(init_buf):
                rc_init = cli_main(
                    ["--root", str(root), "init", "--no-global", "--json"]
                )
            self.assertEqual(rc_init, 0, init_buf.getvalue())
            init_payload = json.loads(init_buf.getvalue())
            self.assertTrue(init_payload["ok"])
            self.assertEqual(
                read_json(root / ".agent" / "state.json", {}).get("phase"),
                "Discover",
            )

            doc_buf = io.StringIO()
            with contextlib.redirect_stdout(doc_buf):
                rc_doc = cli_main(["--root", str(root), "doctor", "--json"])
            self.assertEqual(rc_doc, 0, doc_buf.getvalue())
            doc_data = json.loads(doc_buf.getvalue())["data"]
            self.assertTrue(doc_data["initialized"])
            self.assertTrue(doc_data["seal_ok"])
            for app in doc_data["detected_apps"]:
                if app in doc_data["installed_hooks"]:
                    self.assertTrue(doc_data["installed_hooks"][app], app)
                if app in doc_data["installed_agents"]:
                    self.assertTrue(doc_data["installed_agents"][app], app)

            # writer acquire blocked in Discover, allowed after hotfix
            acq_buf = io.StringIO()
            with contextlib.redirect_stdout(acq_buf):
                rc_acq = cli_main(
                    ["--root", str(root), "writer", "acquire", "nina", "--json"]
                )
            self.assertEqual(rc_acq, 1)
            acq_payload = json.loads(acq_buf.getvalue())
            self.assertFalse(acq_payload["ok"])
            self.assertIn(
                "Cannot acquire writer in phase 'Discover'", acq_payload["error"]
            )
            self.assertIn("pilot cycle hotfix", acq_payload["error"])

            hotfix_buf = io.StringIO()
            with contextlib.redirect_stdout(hotfix_buf):
                rc_hf = cli_main(["--root", str(root), "cycle", "hotfix", "--json"])
            self.assertEqual(rc_hf, 0)

            acq2_buf = io.StringIO()
            with contextlib.redirect_stdout(acq2_buf):
                rc_acq2 = cli_main(
                    ["--root", str(root), "writer", "acquire", "nina", "--json"]
                )
            self.assertEqual(rc_acq2, 0, acq2_buf.getvalue())
            self.assertTrue(json.loads(acq2_buf.getvalue())["ok"])

    def test_python_detection_without_pyproject_and_verifier_hint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            (root / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
            prof_no_tests = auto_detect_repo_profile(root)
            self.assertEqual(prof_no_tests["stack"], "python")
            self.assertEqual(prof_no_tests["suggested_verify"], "pytest")

            (root / "tests").mkdir()
            (root / "tests" / "test_app.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertEqual(1 + 1, 2)\n",
                encoding="utf-8",
            )
            prof_with_tests = auto_detect_repo_profile(root)
            self.assertEqual(prof_with_tests["stack"], "python")
            self.assertEqual(
                prof_with_tests["suggested_verify"],
                "python3 -m unittest discover -s tests -q",
            )

            # run_verifier auto-detects Python test command when verify_commands is empty
            agent_dir = _init_project(root)
            seal_state_files(agent_dir)
            res = run_verifier(root, use_sandbox=False)
            self.assertTrue(res["ok"], res)

        with tempfile.TemporaryDirectory() as empty_tmp:
            empty_root = Path(empty_tmp)
            agent_dir = _init_project(empty_root)
            seal_state_files(agent_dir)
            with self.assertRaises(ValueError) as ctx:
                run_verifier(empty_root, use_sandbox=False)
            self.assertIn("pilot setup --auto", str(ctx.exception))

    def test_diff_scoped_slop_scan_sync_skills_and_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(
                ["git", "init"], cwd=str(root), capture_output=True, check=True
            )
            subprocess.run(
                ["git", "config", "user.email", "test@example.com"],
                cwd=str(root),
                capture_output=True,
                check=True,
            )
            subprocess.run(
                ["git", "config", "user.name", "Test"],
                cwd=str(root),
                capture_output=True,
                check=True,
            )
            legacy = root / "legacy.py"
            legacy.write_text("# TODO: legacy\n", encoding="utf-8")
            subprocess.run(
                ["git", "add", "legacy.py"],
                cwd=str(root),
                capture_output=True,
                check=True,
            )
            subprocess.run(
                ["git", "commit", "-m", "init"],
                cwd=str(root),
                capture_output=True,
                check=True,
            )

            # Default diff-scoped scan skips untouched legacy file
            scan_buf = io.StringIO()
            with contextlib.redirect_stdout(scan_buf):
                rc_scan = cli_main(["--root", str(root), "slop", "scan", "--json"])
            self.assertEqual(rc_scan, 0, scan_buf.getvalue())
            self.assertEqual(json.loads(scan_buf.getvalue())["data"]["count"], 0)

            # --all scans full repo including legacy file
            all_buf = io.StringIO()
            with contextlib.redirect_stdout(all_buf):
                rc_all = cli_main(
                    ["--root", str(root), "slop", "scan", "--all", "--json"]
                )
            self.assertEqual(rc_all, 1, all_buf.getvalue())
            self.assertGreaterEqual(json.loads(all_buf.getvalue())["data"]["count"], 1)

            # sync_active_skills does not overlap loaded and unloaded
            _init_project(root)
            res1 = sync_active_skills(root, ["deslop", "ponytail"])
            self.assertEqual(res1["loaded"], ["deslop", "ponytail"])
            res2 = sync_active_skills(root, ["deslop", "impeccable"])
            self.assertIn("deslop", res2["loaded"])
            self.assertNotIn("deslop", res2["unloaded"])
            self.assertEqual(res2["unloaded"], ["ponytail"])

        # pilot --version exits 0 and prints pilot-harness
        ver_buf = io.StringIO()
        with contextlib.redirect_stdout(ver_buf), self.assertRaises(SystemExit) as cm:
            cli_main(["--version"])
        self.assertEqual(cm.exception.code, 0)
        self.assertIn("pilot-harness", ver_buf.getvalue())


if __name__ == "__main__":
    unittest.main()
