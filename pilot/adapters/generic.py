"""Generic AGENTS.md + SKILL.md fallback adapter for hosts without native hooks."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pilot.adapters.base import AppAdapter, HookEvent, hook_runner_prefix, is_write_tool


class GenericAdapter(AppAdapter):
    name = "generic"

    def detect(self, home_dir: Path, project_root: Path) -> bool:
        return (project_root / "AGENTS.md").exists() and not (
            (project_root / ".claude").exists()
            or (project_root / ".codex").exists()
            or (project_root / ".agents" / "hooks.json").exists()
        )

    def normalize_hook(self, payload: dict[str, Any]) -> HookEvent:
        tool_name = str(payload.get("tool_name") or payload.get("tool") or "")
        params = payload.get("parameters") or payload.get("tool_input") or {}
        paths: list[str] = []
        for key in ("path", "file_path", "Path", "TargetFile"):
            if params.get(key):
                paths.append(str(params[key]))
        command = str(params.get("command") or params.get("CommandLine") or "")
        agent_name = str(payload.get("agent_name") or payload.get("agent") or "main")
        return HookEvent(
            app="generic",
            lifecycle=str(payload.get("lifecycle") or "PreToolUse"),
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
        rules_body = (
            "Every user message routes to Maya (orchestrator-only); delegate coding/research/QA to specialists.\n"
            "Phases: `Discover -> Document -> Approve -> Build -> Verify -> Ship` (if `Ship`, run `pilot cycle new <ver>` first).\n"
            "Before coding: research unknowns, complete `.agent/docs/01..04`, wait for user `'approve all 4 docs'` (never run `pilot approve`).\n"
            f"In Build: `{runner} team brief`, `{runner} writer acquire <specialist>`, edit, then `{runner} verify`.\n"
            f"No native PreToolUse hooks here; also verify with `{runner} status` and `{runner} doctor`.\n"
            "Read `.agent/constitution.md`, `.agent/state.json`, and `.agent/decisions.json` first.\n"
            "No stubs, TODOs, unused imports, silent excepts, duplicate helpers, or test gaming.\n"
            "Say `NO — [evidence]` when a proposal breaks invariants or adds bloat; never agree to please.\n"
        )
        agents_md = f"# Pilot (Generic AGENTS.md + SKILL.md)\n\n{rules_body}"
        skill_md = (
            "---\n"
            "name: pilot\n"
            "description: Pilot orchestration commands and phase-gate rules.\n"
            "---\n\n"
            "# Pilot\n\n"
            "Use `/pilot status`, `/pilot setup`, `/pilot plan`, `/pilot build`, `/pilot qa`, `/pilot red`.\n"
        )
        files: dict[Path, str] = {
            project_root / "AGENTS.md": agents_md,
            project_root / ".agents" / "skills" / "pilot" / "SKILL.md": skill_md,
        }
        if (project_root / ".cursor").exists():
            files[project_root / ".cursor" / "rules" / "pilot.mdc"] = (
                "---\n"
                "description: Pilot orchestration and phase-gate rules\n"
                "alwaysApply: true\n"
                "---\n\n"
                f"{rules_body}"
            )
        if (project_root / ".github").exists():
            files[project_root / ".github" / "copilot-instructions.md"] = (
                f"# Pilot (GitHub Copilot)\n\n{rules_body}"
            )
        return files
