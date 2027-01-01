"""Claude Code adapter (.claude/settings.json hooks + CLAUDE.md)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from pilot.adapters.base import AppAdapter, HookEvent, hook_runner_prefix, is_write_tool


class ClaudeAdapter(AppAdapter):
    name = "claude"

    def detect(self, home_dir: Path, project_root: Path) -> bool:
        return (
            shutil.which("claude") is not None
            or (home_dir / ".claude").exists()
            or (project_root / ".claude").exists()
        )

    def normalize_hook(self, payload: dict[str, Any]) -> HookEvent:
        tool_name = str(payload.get("tool_name") or "")
        tool_input = payload.get("tool_input") or {}
        paths: list[str] = []
        for key in (
            "file_path",
            "path",
            "notebook_path",
            "TargetFile",
            "Path",
            "destination",
            "new_path",
            "target",
        ):
            val = tool_input.get(key)
            if val and str(val) not in paths:
                paths.append(str(val))
        command = str(tool_input.get("command") or tool_input.get("CommandLine") or "")
        agent_name = str(
            payload.get("agent_type")
            or payload.get("subagent_type")
            or payload.get("agent_name")
            or "main"
        )
        return HookEvent(
            app="claude",
            lifecycle=str(payload.get("hook_event_name") or "PreToolUse"),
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
        hook_cmd = f"{runner} hook --app claude"
        post_cmd = f"{runner} hook --app claude --post"
        prompt_cmd = f"{runner} hook --app claude --user-prompt"
        session_cmd = f"{runner} hook --app claude --session-start"
        subagent_cmd = f"{runner} hook --app claude --subagent-start"
        stop_cmd = f"{runner} hook --app claude --stop"
        settings = {
            "hooks": {
                "SessionStart": [
                    {
                        "hooks": [{"type": "command", "command": session_cmd}],
                    }
                ],
                "SubagentStart": [
                    {
                        "hooks": [{"type": "command", "command": subagent_cmd}],
                    }
                ],
                "UserPromptSubmit": [
                    {
                        "hooks": [{"type": "command", "command": prompt_cmd}],
                    }
                ],
                "PreToolUse": [
                    {
                        "matcher": ".*",
                        "hooks": [
                            {
                                "type": "command",
                                "command": hook_cmd,
                                "onFailure": "block",
                            }
                        ],
                    }
                ],
                "PostToolUse": [
                    {
                        "matcher": ".*",
                        "hooks": [{"type": "command", "command": post_cmd}],
                    }
                ],
                "Stop": [
                    {
                        "hooks": [{"type": "command", "command": stop_cmd}],
                    }
                ],
            }
        }
        instructions = (
            "# Pilot (Claude Code)\n\n"
            "Every user message routes to Maya (orchestrator-only); delegate to pre-built `.claude/agents/<specialist>.md` agents.\n"
            "Phases: `Discover -> Document -> Approve -> Build -> Verify -> Ship` (if `Ship`, run `pilot cycle new <ver>` first).\n"
            "Before coding: research unknowns, complete `.agent/docs/01..04`, wait for user `'approve all 4 docs'` (never run `pilot approve`).\n"
            "In Build: `pilot team brief --agent <role> ...`, `pilot writer acquire <specialist>`, edit, then `pilot verify`.\n"
            "Roles: `backend(nina/theo)`, `frontend(leo/isha)`, `tester(quinn/eva)`, `researcher(ravi/dana)`, `security(mike)`, `architect(omar)`, `docs(ben)`, `devops(sara/victor)`.\n"
            "Read `.agent/constitution.md`, `.agent/state.json`, and `.agent/decisions.json` first.\n"
            "No stubs, TODOs, unused imports, silent excepts, duplicate helpers, or test gaming.\n"
            "Say `NO — [evidence]` when a proposal breaks invariants or adds bloat; never agree to please.\n"
        )
        from pilot.agents import (
            format_specialist_description,
            load_roster,
            render_host_agent_markdown,
            specialist_aliases,
        )
        from pilot.commands import (
            PILOT_CHAT_COMMANDS,
            SLASH_COMMANDS,
            render_slash_command_markdown,
        )
        from pilot.skills import PILOT_SKILL_MD

        files: dict[Path, str] = {
            project_root / ".claude" / "settings.json": json.dumps(settings, indent=2)
            + "\n",
            project_root / "CLAUDE.md": instructions,
        }
        aliases = specialist_aliases()
        for name, spec in load_roster().items():
            write_paths = list(spec.get("write_paths", []))
            if not write_paths:
                tools = ["Read", "Grep", "Glob"]
                disallowed: list[str] | None = ["Write", "Edit"]
            elif name == "researcher":
                tools = [
                    "Read",
                    "Grep",
                    "Glob",
                    "Edit",
                    "Write",
                    "WebFetch",
                    "WebSearch",
                ]
                disallowed = None
            else:
                tools = ["Read", "Grep", "Glob", "Edit", "Write", "Bash"]
                disallowed = None
            files[project_root / ".claude" / "agents" / f"{name}.md"] = (
                render_host_agent_markdown(
                    name,
                    tools=tools,
                    disallowed_tools=disallowed,
                    model="inherit",
                    skills=list(spec.get("skills", [])),
                    description=format_specialist_description(
                        name, spec, aliases.get(name)
                    ),
                    spec=spec,
                    skill_path_prefix=".claude/skills",
                )
            )
        files[project_root / ".claude" / "skills" / "pilot" / "SKILL.md"] = (
            PILOT_SKILL_MD
        )
        for cmd in dict.fromkeys([*SLASH_COMMANDS, *PILOT_CHAT_COMMANDS]):
            files[project_root / ".claude" / "commands" / f"{cmd}.md"] = (
                render_slash_command_markdown(cmd)
            )
        return files
