"""agy adapter (.agents/hooks.json + AGY instructions)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from pilot.adapters.base import AppAdapter, HookEvent, is_write_tool


class AgyAdapter(AppAdapter):
    name = "agy"

    def detect(self, home_dir: Path, project_root: Path) -> bool:
        return (
            shutil.which("agy") is not None
            or (home_dir / ".gemini").exists()
            or (project_root / ".agents").exists()
        )

    def normalize_hook(self, payload: dict[str, Any]) -> HookEvent:
        tool_name = str(payload.get("tool_name") or payload.get("tool") or "")
        params = payload.get("parameters") or payload.get("tool_input") or {}
        paths: list[str] = []
        for key in ("Path", "TargetFile", "file_path", "path"):
            if params.get(key):
                paths.append(str(params[key]))
        command = str(params.get("CommandLine") or params.get("command") or "")
        agent_name = str(payload.get("agent_name") or payload.get("role") or "main")
        return HookEvent(
            app="agy",
            lifecycle=str(
                payload.get("lifecycle")
                or payload.get("hook_event_name")
                or "PreToolUse"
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
        hook_cmd = f"{python_cmd} -m pilot.cli hook --app agy"
        hooks = {
            "fail_closed": True,
            "hooks": {
                "PreToolUse": [{"command": hook_cmd}],
                "PostToolUse": [
                    {"command": f"{python_cmd} -m pilot.cli hook --app agy --post"}
                ],
                "UserPromptSubmit": [
                    {
                        "command": f"{python_cmd} -m pilot.cli hook --app agy --user-prompt"
                    }
                ],
                "SessionStart": [
                    {
                        "command": f"{python_cmd} -m pilot.cli hook --app agy --session-start"
                    }
                ],
            },
        }
        from pilot.commands import (
            PILOT_CHAT_COMMANDS,
            SLASH_COMMANDS,
            render_slash_command_markdown,
        )

        files: dict[Path, str] = {
            project_root / ".agents" / "hooks.json": json.dumps(hooks, indent=2) + "\n",
            project_root / ".agents" / "skills" / "pilot" / "SKILL.md": (
                "---\nname: pilot\ndescription: Pilot orchestration and chat commands.\n---\n\n"
                "# Pilot\n\n"
                "Every user message routes to Maya (orchestrator-only); delegate coding/research/QA to specialists.\n\n"
                "Use `/pilot help|setup|status|plan|approve|build|fix|qa|red|docs|research|skills|expert|mcp|writer|retro|stop`.\n"
            ),
        }
        for cmd in dict.fromkeys([*SLASH_COMMANDS, *PILOT_CHAT_COMMANDS]):
            files[project_root / ".agents" / "workflows" / f"{cmd}.md"] = (
                render_slash_command_markdown(cmd)
            )
        return files
