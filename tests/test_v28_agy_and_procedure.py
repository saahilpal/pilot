"""TDD tests for v2.8: Antigravity (agy) hook contracts, orchestrator_only, and procedure guides."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from pilot.adapters import get_adapter
from pilot.cli import main as cli_main
from pilot.handlers import run_doctor
from pilot.installer import install_apps, uninstall_apps
from pilot.security import evaluate_hook_policy
from pilot.session import build_prompt_context
from pilot.storage import read_json, write_json_atomic


class TestV28AgyAndProcedure(unittest.TestCase):
    def test_agy_protojson_normalization_and_schema(self) -> None:
        adapter = get_adapter("agy")
        ev = adapter.normalize_hook(
            {
                "hookEventName": "PreToolUse",
                "subagent_type": "nina",
                "toolCall": {
                    "name": "write_to_file",
                    "args": {"TargetFile": "pilot/cli.py"},
                },
            }
        )
        self.assertEqual(ev.app, "agy")
        self.assertEqual(ev.lifecycle, "PreToolUse")
        self.assertEqual(ev.agent_name, "nina")
        self.assertEqual(ev.tool_name, "write_to_file")
        self.assertEqual(ev.target_paths, ["pilot/cli.py"])
        self.assertTrue(ev.is_write)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = adapter.build_config_files("pilot", root)
            hooks_cfg = json.loads(files[root / ".agents" / "hooks.json"])
            self.assertNotIn("fail_closed", hooks_cfg)
            self.assertNotIn("hooks", hooks_cfg)
            pilot_group = hooks_cfg["pilot"]
            self.assertTrue(pilot_group["enabled"])
            for key in (
                "SessionStart",
                "PreInvocation",
                "PreToolUse",
                "PostToolUse",
                "Stop",
            ):
                self.assertIn(key, pilot_group)
            self.assertNotIn("UserPromptSubmit", pilot_group)
            self.assertEqual(pilot_group["PreToolUse"][0]["matcher"], "*")
            self.assertIn(root / ".agents" / "rules" / "pilot.md", files)
            rules_text = files[root / ".agents" / "rules" / "pilot.md"]
            self.assertIn(
                "Discover -> Document -> Approve -> Build -> Verify -> Ship", rules_text
            )
            self.assertIn("invoke_subagent", rules_text)

    def test_agy_merge_legacy_and_uninstall_preserves_custom_groups(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hooks_path = root / ".agents" / "hooks.json"
            hooks_path.parent.mkdir(parents=True)
            hooks_path.write_text(
                json.dumps(
                    {
                        "fail_closed": True,
                        "permissions": {"allow": ["Read"]},
                        "custom_team": {
                            "enabled": True,
                            "PreToolUse": [
                                {
                                    "matcher": "*",
                                    "hooks": [
                                        {"type": "command", "command": "echo custom"}
                                    ],
                                }
                            ],
                        },
                        "hooks": {"PreToolUse": [{"command": "pilot hook --app agy"}]},
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            install_apps(root, ["agy"], python_cmd="pilot")
            merged = json.loads(hooks_path.read_text(encoding="utf-8"))
            self.assertNotIn("fail_closed", merged)
            self.assertNotIn("hooks", merged)
            self.assertIn("pilot", merged)
            self.assertEqual(merged["permissions"], {"allow": ["Read"]})
            self.assertIn("custom_team", merged)

            diag = run_doctor(root)
            self.assertTrue(diag["installed_hooks"]["agy"])
            self.assertIn("PreInvocation", diag["host_enforcement"]["agy"])
            self.assertIn("Stop", diag["host_enforcement"]["agy"])

            uninstall_apps(root)
            self.assertTrue(hooks_path.exists())
            after = json.loads(hooks_path.read_text(encoding="utf-8"))
            self.assertNotIn("pilot", after)
            self.assertEqual(after["permissions"], {"allow": ["Read"]})
            self.assertIn("custom_team", after)

    def test_agy_cli_session_preinvocation_pretool_post_and_stop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            docs_dir = root / ".agent" / "docs"
            docs_dir.mkdir(parents=True)
            for d in (
                "01-product.md",
                "02-design.md",
                "03-quality-and-ops.md",
                "04-plan-and-risks.md",
            ):
                (docs_dir / d).write_text(f"# {d}\n", encoding="utf-8")
            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Approve", "setup_done": False, "single_writer_owner": None},
            )

            # SessionStart includes setup_prompt and injectSteps
            out = io.StringIO()
            with redirect_stdout(out):
                rc = cli_main(
                    ["--root", str(root), "hook", "--app", "agy", "--session-start"]
                )
            self.assertEqual(rc, 0)
            ss = json.loads(out.getvalue())
            ss_msg = ss["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("Launch the setup agent?", ss_msg)

            # PreInvocation invocationNum=0 processes lastUserInput & emits injectSteps
            out = io.StringIO()
            p0 = json.dumps({"invocationNum": 0, "lastUserInput": "approve all 4 docs"})
            with patch("sys.stdin", io.StringIO(p0)), redirect_stdout(out):
                rc = cli_main(
                    ["--root", str(root), "hook", "--app", "agy", "--user-prompt"]
                )
            self.assertEqual(rc, 0)
            pi0 = json.loads(out.getvalue())
            self.assertIn("injectSteps", pi0)
            self.assertEqual(
                len(
                    read_json(root / ".agent" / "approvals.json", {}).get(
                        "approvals", {}
                    )
                ),
                4,
            )

            # PreInvocation invocationNum=1 debounces to {}
            out = io.StringIO()
            p1 = json.dumps({"invocationNum": 1, "lastUserInput": "approve all 4 docs"})
            with patch("sys.stdin", io.StringIO(p1)), redirect_stdout(out):
                rc = cli_main(
                    ["--root", str(root), "hook", "--app", "agy", "--user-prompt"]
                )
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out.getvalue()), {})

            # PreToolUse allow -> exit 0 + {"decision": "allow"}
            out = io.StringIO()
            allow_p = json.dumps(
                {"toolCall": {"name": "read_file", "args": {"Path": "README.md"}}}
            )
            with patch("sys.stdin", io.StringIO(allow_p)), redirect_stdout(out):
                rc = cli_main(["--root", str(root), "hook", "--app", "agy"])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out.getvalue()), {"decision": "allow"})

            # PreToolUse deny -> exit 0 + {"decision": "deny", "reason": ...}
            out, err = io.StringIO(), io.StringIO()
            deny_p = json.dumps(
                {
                    "agent_name": "nina",
                    "toolCall": {
                        "name": "write_to_file",
                        "args": {"TargetFile": "src/app.py"},
                    },
                }
            )
            with (
                patch("sys.stdin", io.StringIO(deny_p)),
                redirect_stdout(out),
                redirect_stderr(err),
            ):
                rc = cli_main(["--root", str(root), "hook", "--app", "agy"])
            self.assertEqual(rc, 0)
            deny_json = json.loads(out.getvalue())
            self.assertEqual(deny_json["decision"], "deny")
            self.assertIn("Design freeze", deny_json["reason"])

            # PostToolUse -> exit 0 + {}
            out, err = io.StringIO(), io.StringIO()
            post_p = json.dumps(
                {"toolCall": {"name": "read_file", "args": {"Path": "README.md"}}}
            )
            with (
                patch("sys.stdin", io.StringIO(post_p)),
                redirect_stdout(out),
                redirect_stderr(err),
            ):
                rc = cli_main(["--root", str(root), "hook", "--app", "agy", "--post"])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out.getvalue()), {})

            # Stop in Ship / Approve -> {}
            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Ship", "single_writer_owner": None},
            )
            out = io.StringIO()
            stop_p = json.dumps(
                {"continuationActive": False, "terminationReason": "NO_TOOL_CALL"}
            )
            with patch("sys.stdin", io.StringIO(stop_p)), redirect_stdout(out):
                rc = cli_main(["--root", str(root), "hook", "--app", "agy", "--stop"])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out.getvalue()), {})

            # Stop in Build with writer held & continuationActive=False -> continue
            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Build", "single_writer_owner": "nina"},
            )
            out = io.StringIO()
            with patch("sys.stdin", io.StringIO(stop_p)), redirect_stdout(out):
                rc = cli_main(["--root", str(root), "hook", "--app", "agy", "--stop"])
            self.assertEqual(rc, 0)
            self.assertEqual(
                json.loads(out.getvalue()),
                {
                    "decision": "continue",
                    "reason": "Run pilot verify before finishing Build.",
                },
            )

            # Stop with continuationActive=True -> {} (no loop)
            out = io.StringIO()
            stop_cont = json.dumps(
                {"continuationActive": True, "terminationReason": "NO_TOOL_CALL"}
            )
            with patch("sys.stdin", io.StringIO(stop_cont)), redirect_stdout(out):
                rc = cli_main(["--root", str(root), "hook", "--app", "agy", "--stop"])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out.getvalue()), {})

    def test_orchestrator_only_and_writer_acquire_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Build", "single_writer_owner": None},
            )
            for role in ("maya", "sam"):
                ok_src, reason_src = evaluate_hook_policy(
                    root,
                    {
                        "agent_name": role,
                        "is_write": True,
                        "target_paths": ["src/app.py"],
                    },
                )
                self.assertFalse(ok_src)
                self.assertIn("orchestrator-only", reason_src)

                ok_readme, reason_readme = evaluate_hook_policy(
                    root,
                    {
                        "agent_name": role,
                        "is_write": True,
                        "target_paths": ["README.md"],
                    },
                )
                self.assertFalse(ok_readme)
                self.assertIn("orchestrator-only", reason_readme)

                ok_sh, reason_sh = evaluate_hook_policy(
                    root,
                    {"agent_name": role, "command": "echo x > src/app.py"},
                )
                self.assertFalse(ok_sh)
                self.assertIn("orchestrator-only", reason_sh)

                ok_doc, reason_doc = evaluate_hook_policy(
                    root,
                    {
                        "agent_name": role,
                        "is_write": True,
                        "target_paths": [".agent/meeting.md"],
                    },
                )
                self.assertTrue(ok_doc, reason_doc)

                ok_doc_sh, reason_doc_sh = evaluate_hook_policy(
                    root,
                    {
                        "agent_name": role,
                        "command": "echo hi >> .agent/handoffs/brief.md",
                    },
                )
                self.assertTrue(ok_doc_sh, reason_doc_sh)

            # writer acquire rejects orchestrator_only and read-only roles
            for blocked_agent in (
                "maya",
                "sam",
                "omar",
                "mike",
                "architect",
                "security",
                "performance",
                "reviewer",
            ):
                out = io.StringIO()
                with redirect_stdout(out):
                    rc = cli_main(
                        [
                            "--root",
                            str(root),
                            "writer",
                            "acquire",
                            blocked_agent,
                            "--json",
                        ]
                    )
                self.assertEqual(
                    rc, 1, f"{blocked_agent} should not acquire writer lock"
                )
                res = json.loads(out.getvalue())
                self.assertFalse(res["ok"])
                self.assertTrue(res["error"])

            # writer acquire allows specialist writer (nina)
            out = io.StringIO()
            with redirect_stdout(out):
                rc = cli_main(
                    ["--root", str(root), "writer", "acquire", "nina", "--json"]
                )
            self.assertEqual(rc, 0)
            self.assertTrue(json.loads(out.getvalue())["ok"])

    def test_phase_procedure_context_and_compact_instructions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            expected = {
                "Discover": "01..04",
                "Document": "blind vote",
                "Approve": "approve all 4 docs",
                "Build": "pilot writer acquire",
                "Verify": "Quinn",
                "Ship": "pilot cycle new",
            }
            for phase, needle in expected.items():
                write_json_atomic(
                    root / ".agent" / "state.json", {"phase": phase, "setup_done": True}
                )
                ctx = build_prompt_context(root, "")
                self.assertIn("Procedure:", ctx)
                self.assertIn(needle, ctx)
                self.assertLessEqual(len(ctx.encode("utf-8")), 2048)

            claude_md = get_adapter("claude").build_config_files("pilot", root)[
                root / "CLAUDE.md"
            ]
            codex_md = get_adapter("codex").build_config_files("pilot", root)[
                root / "AGENTS.md"
            ]
            generic_md = get_adapter("generic").build_config_files("pilot", root)[
                root / "AGENTS.md"
            ]
            for text in (claude_md, codex_md, generic_md):
                self.assertLess(len(text.splitlines()), 12)
                self.assertIn(
                    "Discover -> Document -> Approve -> Build -> Verify -> Ship", text
                )

    def test_agy_hook_resolves_root_from_agents_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agents_dir = root / ".agents"
            agents_dir.mkdir(parents=True)
            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Build", "setup_done": True, "single_writer_owner": "nina"},
            )

            # 1. --session-start with --root <repo>/.agents -> Phase: Build
            out = io.StringIO()
            with patch("sys.stdin", io.StringIO("")), redirect_stdout(out):
                rc = cli_main(
                    [
                        "--root",
                        str(agents_dir),
                        "hook",
                        "--app",
                        "agy",
                        "--session-start",
                    ]
                )
            self.assertEqual(rc, 0)
            ss_msg = json.loads(out.getvalue())["injectSteps"][0]["systemMessage"][
                "systemMessage"
            ]
            self.assertIn("Phase: Build", ss_msg)
            self.assertNotIn("Phase: unknown", ss_msg)

            # 2a. --user-prompt with workspacePaths + cwd -> Phase: Build
            out = io.StringIO()
            with_ws = json.dumps(
                {
                    "invocationNum": 0,
                    "lastUserInput": "implement feature",
                    "cwd": str(agents_dir),
                    "workspacePaths": [str(root)],
                }
            )
            with patch("sys.stdin", io.StringIO(with_ws)), redirect_stdout(out):
                rc = cli_main(
                    ["--root", str(agents_dir), "hook", "--app", "agy", "--user-prompt"]
                )
            self.assertEqual(rc, 0)
            pi_ws = json.loads(out.getvalue())["injectSteps"][0]["systemMessage"][
                "systemMessage"
            ]
            self.assertIn("Phase: Build", pi_ws)
            self.assertNotIn("Phase: unknown", pi_ws)

            # 2b. --user-prompt without workspacePaths/cwd -> Phase: Build via .agents parent walk
            out = io.StringIO()
            no_ws = json.dumps(
                {"invocationNum": 0, "lastUserInput": "implement feature"}
            )
            with patch("sys.stdin", io.StringIO(no_ws)), redirect_stdout(out):
                rc = cli_main(
                    ["--root", str(agents_dir), "hook", "--app", "agy", "--user-prompt"]
                )
            self.assertEqual(rc, 0)
            pi_no_ws = json.loads(out.getvalue())["injectSteps"][0]["systemMessage"][
                "systemMessage"
            ]
            self.assertIn("Phase: Build", pi_no_ws)
            self.assertNotIn("Phase: unknown", pi_no_ws)

            # 3. PreToolUse reading src/app.py -> allow, reading .env -> deny
            out = io.StringIO()
            allow_p = json.dumps(
                {
                    "workspacePaths": [str(root)],
                    "toolCall": {"name": "read_file", "args": {"Path": "src/app.py"}},
                }
            )
            with patch("sys.stdin", io.StringIO(allow_p)), redirect_stdout(out):
                rc = cli_main(["--root", str(agents_dir), "hook", "--app", "agy"])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out.getvalue()), {"decision": "allow"})

            out, err = io.StringIO(), io.StringIO()
            deny_p = json.dumps(
                {
                    "workspacePaths": [str(root)],
                    "toolCall": {"name": "read_file", "args": {"Path": ".env"}},
                }
            )
            with (
                patch("sys.stdin", io.StringIO(deny_p)),
                redirect_stdout(out),
                redirect_stderr(err),
            ):
                rc = cli_main(["--root", str(agents_dir), "hook", "--app", "agy"])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out.getvalue())["decision"], "deny")
            self.assertFalse((agents_dir / ".agent").exists())

    def test_orphan_agents_dot_agent_cannot_hijack_repo_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orphan_events = (
                root / ".agents" / ".agent" / "runs" / "default" / "events.jsonl"
            )
            orphan_events.parent.mkdir(parents=True)
            orphan_events.write_text('{"event":"orphan"}\n', encoding="utf-8")
            write_json_atomic(
                root / ".agent" / "state.json",
                {"phase": "Build", "setup_done": True, "single_writer_owner": "nina"},
            )

            for payload in (
                {"invocationNum": 0, "lastUserInput": "implement feature"},
                {
                    "invocationNum": 0,
                    "lastUserInput": "implement feature",
                    "cwd": str(root / ".agents"),
                },
            ):
                out = io.StringIO()
                with (
                    patch("sys.stdin", io.StringIO(json.dumps(payload))),
                    redirect_stdout(out),
                ):
                    rc = cli_main(
                        [
                            "--root",
                            str(root / ".agents"),
                            "hook",
                            "--app",
                            "agy",
                            "--user-prompt",
                        ]
                    )
                self.assertEqual(rc, 0)
                msg = json.loads(out.getvalue())["injectSteps"][0]["systemMessage"][
                    "systemMessage"
                ]
                self.assertIn("Phase: Build", msg)
                self.assertNotIn("unknown", msg)


if __name__ == "__main__":
    unittest.main()
