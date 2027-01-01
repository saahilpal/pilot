"""Codex CLI adapter (.codex/hooks.json, .codex/agents/, AGENTS.md)."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

from pilot.adapters.base import AppAdapter, HookEvent, hook_runner_prefix, is_write_tool


class CodexAdapter(AppAdapter):
    name = "codex"

    def detect(self, home_dir: Path, project_root: Path) -> bool:
        return (
            shutil.which("codex") is not None
            or (home_dir / ".codex").exists()
            or (project_root / ".codex").exists()
        )

    def normalize_hook(self, payload: dict[str, Any]) -> HookEvent:
        tool_name = str(payload.get("tool") or payload.get("tool_name") or "")
        raw_args = payload.get("arguments") or payload.get("input") or {}
        args = raw_args if isinstance(raw_args, dict) else {}
        paths: list[str] = []
        for key in ("path", "file_path", "file"):
            if args.get(key):
                paths.append(str(args[key]))
        if tool_name == "apply_patch" and not paths:
            patch_text = str(
                args.get("patch")
                or args.get("input")
                or args.get("content")
                or payload.get("patch")
                or (raw_args if isinstance(raw_args, str) else "")
                or ""
            )
            for match in re.findall(
                r"^\*\*\*\s+(?:Update|Add|Delete)\s+File:\s+(.+?)\s*$",
                patch_text,
                re.MULTILINE,
            ):
                if match not in paths:
                    paths.append(match)
        command = str(args.get("command") or payload.get("command") or "")
        agent_name = str(payload.get("agent") or payload.get("agent_name") or "main")
        return HookEvent(
            app="codex",
            lifecycle=str(
                payload.get("hook_event_name") or payload.get("event") or "PreToolUse"
            ),
            agent_name=agent_name,
            tool_name=tool_name,
            target_paths=paths,
            command=command,
            is_write=is_write_tool(tool_name),
            raw=payload,
        )

    def build_config_files(
        self, python_cmd: str, project_root: Path
    ) -> dict[Path, str]:
        runner = hook_runner_prefix(python_cmd)
        hook_cmd = f"{runner} hook --app codex"
        post_cmd = f"{runner} hook --app codex --post"
        prompt_cmd = f"{runner} hook --app codex --user-prompt"
        session_cmd = f"{runner} hook --app codex --session-start"

        def _matcher_group(command: str) -> list[dict[str, Any]]:
            return [
                {"matcher": ".*", "hooks": [{"type": "command", "command": command}]}
            ]

        hooks = {
            "hooks": {
                "SessionStart": _matcher_group(session_cmd),
                "UserPromptSubmit": _matcher_group(prompt_cmd),
                "PreToolUse": _matcher_group(hook_cmd),
                "PostToolUse": _matcher_group(post_cmd),
            }
        }
        config_toml = (
            "# Pilot Codex CLI hook configuration\n[features]\ncodex_hooks = true\n"
        )
        agents_md = (
            "# Pilot (Codex CLI)\n\n"
            "Every user message routes to Maya (orchestrator-only); delegate coding/research/QA to specialists.\n"
            "Phases: `Discover -> Document -> Approve -> Build -> Verify -> Ship` (if `Ship`, run `pilot cycle new <ver>` first).\n"
            "Before coding: research unknowns, complete `.agent/docs/01..04`, wait for user `'approve all 4 docs'`; never edit `.agent/approvals.json`.\n"
            "In Build: `pilot team brief --agent <role> ...`, `pilot writer acquire <specialist>`, edit, then `pilot verify`.\n"
            "Read `.agent/constitution.md`, `.agent/state.json`, and `.agent/decisions.json` first.\n"
            "Only one agent writes source code at a time. No stubs, TODOs, unused imports, silent excepts, duplicate helpers, or test gaming.\n"
            "Say `NO — [evidence]` when a proposal breaks invariants or adds bloat; never agree to please.\n"
        )
        from pilot.agents import load_roster

        files: dict[Path, str] = {
            project_root / ".codex" / "hooks.json": json.dumps(hooks, indent=2) + "\n",
            project_root / ".codex" / "config.toml": config_toml,
            project_root / "AGENTS.md": agents_md,
        }
        for name, spec in load_roster().items():
            write_paths = ", ".join(json.dumps(p) for p in spec.get("write_paths", []))
            skills = ", ".join(json.dumps(s) for s in spec.get("skills", []))
            internet = "true" if spec.get("internet", False) else "false"
            toml_text = (
                f"name = {json.dumps(name)}\n"
                f"role = {json.dumps(spec.get('role', ''))}\n"
                f"when = {json.dumps(spec.get('when', ''))}\n"
                f"effort = {json.dumps(spec.get('effort', 'medium'))}\n"
                f"internet = {internet}\n"
                f"write_paths = [{write_paths}]\n"
                f"skills = [{skills}]\n"
            )
            files[project_root / ".codex" / "agents" / f"{name}.toml"] = toml_text
        return files
