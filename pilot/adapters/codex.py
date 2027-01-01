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
        raw_args = (
            payload.get("arguments")
            or payload.get("input")
            or payload.get("tool_input")
            or {}
        )
        args = raw_args if isinstance(raw_args, dict) else {}
        paths: list[str] = []
        for key in ("path", "file_path", "file", "destination", "new_path", "target"):
            val = args.get(key)
            if val and str(val) not in paths:
                paths.append(str(val))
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
        agent_name = str(
            payload.get("agent")
            or payload.get("agent_name")
            or payload.get("agent_type")
            or "main"
        )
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
        stop_cmd = f"{runner} hook --app codex --stop"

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
                "Stop": _matcher_group(stop_cmd),
            }
        }
        config_toml = (
            "# Pilot Codex CLI hook configuration\n"
            "[features]\n"
            "codex_hooks = true\n\n"
            "[agents]\n"
            "max_concurrent_threads_per_session = 4\n"
        )
        existing_toml_path = project_root / ".codex" / "config.toml"
        if existing_toml_path.is_file():
            existing_toml = existing_toml_path.read_text(
                encoding="utf-8", errors="replace"
            )
            mcp_lines: list[str] = []
            in_mcp = False
            for line in existing_toml.splitlines():
                stripped = line.strip()
                if stripped.startswith("["):
                    in_mcp = (
                        stripped.startswith("[mcp_servers.")
                        or stripped == "[mcp_servers]"
                    )
                if in_mcp:
                    mcp_lines.append(line)
            if mcp_lines:
                config_toml = (
                    config_toml.rstrip() + "\n\n" + "\n".join(mcp_lines).strip() + "\n"
                )
        agents_md = (
            "# Pilot (Codex CLI)\n\n"
            "Every user message routes to Maya (orchestrator-only); delegate to pre-built `.codex/agents/<specialist>.toml` specialists.\n"
            "Phases: `Discover -> Document -> Approve -> Build -> Verify -> Ship` (if `Ship`, run `pilot cycle new <ver>` first).\n"
            "Before coding: research unknowns, complete `.agent/docs/01..04`, wait for user `'approve all 4 docs'`; never edit `.agent/approvals.json`.\n"
            "In Build: `pilot team brief --agent <role> ...`, `pilot writer acquire <specialist>`, edit, then `pilot verify`.\n"
            "Roles: `backend(nina/theo)`, `frontend(leo/isha)`, `tester(quinn/eva)`, `researcher(ravi/dana)`, `security(mike)`, `architect(omar)`, `docs(ben)`, `devops(sara/victor)`.\n"
            "Read `.agent/constitution.md`, `.agent/state.json`, and `.agent/decisions.json` first.\n"
            "Only one agent writes source code at a time. No stubs, TODOs, unused imports, silent excepts, duplicate helpers, or test gaming.\n"
            "Say `NO — [evidence]` when a proposal breaks invariants or adds bloat; never agree to please.\n"
        )
        from pilot.agents import (
            format_specialist_description,
            load_roster,
            specialist_aliases,
            specialist_contract_lines,
        )
        from pilot.skills import PILOT_SKILL_MD

        files: dict[Path, str] = {
            project_root / ".codex" / "hooks.json": json.dumps(hooks, indent=2) + "\n",
            project_root / ".codex" / "config.toml": config_toml,
            project_root / "AGENTS.md": agents_md,
        }
        aliases = specialist_aliases()
        for name, spec in load_roster().items():
            sandbox_mode = (
                "read-only" if not spec.get("write_paths") else "workspace-write"
            )
            desc = format_specialist_description(name, spec, aliases.get(name))
            dev_instructions = "\n".join(
                specialist_contract_lines(
                    name, spec, skill_path_prefix=".agents/skills"
                )
            )
            toml_text = (
                f"name = {json.dumps(name)}\n"
                f"description = {json.dumps(desc)}\n"
                f"model_reasoning_effort = {json.dumps(spec.get('effort', 'medium'))}\n"
                f"sandbox_mode = {json.dumps(sandbox_mode)}\n"
                f"developer_instructions = {json.dumps(dev_instructions)}\n"
            )
            files[project_root / ".codex" / "agents" / f"{name}.toml"] = toml_text
        files[project_root / ".agents" / "skills" / "pilot" / "SKILL.md"] = (
            PILOT_SKILL_MD
        )
        return files
