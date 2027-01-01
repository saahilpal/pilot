"""agy adapter (.agents/hooks.json + AGY instructions)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from pilot.adapters.base import AppAdapter, HookEvent, hook_runner_prefix, is_write_tool


class AgyAdapter(AppAdapter):
    name = "agy"

    def detect(self, home_dir: Path, project_root: Path) -> bool:
        return (
            shutil.which("agy") is not None
            or (home_dir / ".gemini" / "antigravity").exists()
            or (project_root / ".agents" / "hooks.json").exists()
        )

    def normalize_hook(self, payload: dict[str, Any]) -> HookEvent:
        tool_call = (
            payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
        )
        tool_name = str(
            tool_call.get("name")
            or payload.get("tool_name")
            or payload.get("tool")
            or ""
        )
        raw_params = (
            tool_call.get("args")
            if isinstance(tool_call.get("args"), dict)
            else (payload.get("parameters") or payload.get("tool_input") or {})
        )
        params = raw_params if isinstance(raw_params, dict) else {}
        paths: list[str] = []
        for key in (
            "Path",
            "TargetFile",
            "file_path",
            "path",
            "destination",
            "new_path",
            "target",
        ):
            val = params.get(key)
            if val and str(val) not in paths:
                paths.append(str(val))
        command = str(params.get("CommandLine") or params.get("command") or "")
        agent_name = str(
            payload.get("agent_name")
            or payload.get("subagent_type")
            or payload.get("role")
            or "main"
        )
        return HookEvent(
            app="agy",
            lifecycle=str(
                payload.get("hookEventName")
                or payload.get("lifecycle")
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
        runner = hook_runner_prefix(python_cmd)
        hooks = {
            "pilot": {
                "enabled": True,
                "SessionStart": [
                    {
                        "type": "command",
                        "command": f"{runner} hook --app agy --session-start",
                        "timeout": 10,
                    }
                ],
                "PreInvocation": [
                    {
                        "type": "command",
                        "command": f"{runner} hook --app agy --user-prompt",
                        "timeout": 10,
                    }
                ],
                "PreToolUse": [
                    {
                        "matcher": "*",
                        "hooks": [
                            {
                                "type": "command",
                                "command": f"{runner} hook --app agy",
                                "timeout": 10,
                            }
                        ],
                    }
                ],
                "PostToolUse": [
                    {
                        "matcher": "*",
                        "hooks": [
                            {
                                "type": "command",
                                "command": f"{runner} hook --app agy --post",
                                "timeout": 10,
                            }
                        ],
                    }
                ],
                "Stop": [
                    {
                        "type": "command",
                        "command": f"{runner} hook --app agy --stop",
                        "timeout": 10,
                    }
                ],
            }
        }
        rules_md = (
            "# Pilot Rules\n\n"
            "Every user message routes to Maya (`.agents/agents/maya.md`, orchestrator-only); delegate directly to pre-built `.agents/agents/<specialist>.md` agents via `invoke_subagent` without repeating boilerplate.\n"
            "Phases: `Discover -> Document -> Approve -> Build -> Verify -> Ship`.\n"
            f"If phase is `Ship`, run `{runner} cycle new <version>` before starting new work.\n"
            "Before coding: research unknowns -> plan `.agent/docs/01..04` -> ask human for `'approve all 4 docs'`.\n"
            f"In `Build`: run `{runner} team brief`, `{runner} writer acquire <specialist>`, edit, then `{runner} verify`.\n"
            "Roles: `backend(nina/theo)`, `frontend(leo/isha)`, `tester(quinn/eva)`, `researcher(ravi/dana)`, `security(mike)`, `architect(omar)`, `docs(ben)`, `devops(sara/victor)`.\n"
            "Never run `pilot approve` or edit `.agent/approvals.json`. No stubs, TODOs, or duplicate helpers.\n"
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
            project_root / ".agents" / "hooks.json": json.dumps(hooks, indent=2) + "\n",
            project_root / ".agents" / "rules" / "pilot.md": rules_md,
            project_root / ".agents" / "agents" / "maya.md": render_host_agent_markdown(
                "maya",
                tools=[
                    "read_file",
                    "grep_search",
                    "find_by_name",
                    "list_dir",
                    "invoke_subagent",
                ],
                skills=["pilot"],
                description=(
                    "Product Manager & Orchestrator. Routes user messages and delegates work "
                    "to pre-built .agents/agents/<specialist>.md agents via invoke_subagent."
                ),
                subagent=False,
                main_agent=True,
            ),
        }
        aliases = specialist_aliases()
        for name, spec in load_roster().items():
            write_paths = list(spec.get("write_paths", []))
            if not write_paths:
                tools = ["read_file", "grep_search", "find_by_name", "list_dir"]
            elif name == "researcher":
                tools = [
                    "read_file",
                    "grep_search",
                    "find_by_name",
                    "list_dir",
                    "write_to_file",
                    "replace_file_content",
                    "read_url_content",
                    "search_web",
                ]
            else:
                tools = [
                    "read_file",
                    "grep_search",
                    "find_by_name",
                    "list_dir",
                    "write_to_file",
                    "replace_file_content",
                    "multi_replace_file_content",
                    "run_command",
                ]
            files[project_root / ".agents" / "agents" / f"{name}.md"] = (
                render_host_agent_markdown(
                    name,
                    tools=tools,
                    skills=list(spec.get("skills", [])),
                    description=format_specialist_description(
                        name, spec, aliases.get(name)
                    ),
                    subagent=True,
                    main_agent=False,
                    spec=spec,
                    skill_path_prefix=".agents/skills",
                )
            )
        files[project_root / ".agents" / "skills" / "pilot" / "SKILL.md"] = (
            PILOT_SKILL_MD
        )
        for cmd in dict.fromkeys([*SLASH_COMMANDS, *PILOT_CHAT_COMMANDS]):
            files[project_root / ".agents" / "workflows" / f"{cmd}.md"] = (
                render_slash_command_markdown(cmd)
            )
        return files
