"""Slash command definitions, markdown rendering, and Core dispatcher."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from pilot.agents import load_company_roster, load_roster
from pilot.checkpoint import read_latest_checkpoint, write_checkpoint
from pilot.installer import detect_apps
from pilot.kickoff import load_topics
from pilot.memory import read_memory_summary
from pilot.skills import PERMISSIVE_LICENSES, list_skills_by_team
from pilot.slop import scan_ai_slop
from pilot.state_machine import REQUIRED_DOCS, generate_rules_report
from pilot.storage import read_json

SLASH_COMMANDS: tuple[str, ...] = (
    "newproject",
    "status",
    "resume",
    "checkpoint",
    "rollback",
    "hunt-skills",
    "skills",
    "team",
    "memory",
    "decisions",
    "refresh-expert",
    "docs",
    "slop",
)

PILOT_CHAT_COMMANDS: tuple[str, ...] = (
    "help",
    "setup",
    "status",
    "plan",
    "approve",
    "build",
    "fix",
    "qa",
    "red",
    "docs",
    "research",
    "skills",
    "expert",
    "mcp",
    "writer",
    "retro",
    "slop",
    "stop",
)

_COMMAND_DESCRIPTIONS: dict[str, str] = {
    "newproject": "Start a new Pilot project kickoff and load base/extra discovery topics.",
    "status": "Show current phase, active run checkpoint, and detected host apps.",
    "resume": "Resume work from the latest checkpoint and session progress log.",
    "checkpoint": "Persist a manual checkpoint for the active run.",
    "rollback": "Inspect or prepare rollback to the pre-run git reference.",
    "hunt-skills": "Show skill screening criteria and search hints for external skills.",
    "skills": "List pinned skills from skills.lock.",
    "team": "List Pilot's 14 permanent specialists and their capabilities.",
    "memory": "Inspect saved lessons and recent session progress.",
    "decisions": "List recorded project decisions from .agent/decisions.json.",
    "refresh-expert": "Inspect project domain expert status and path.",
    "docs": "Show the 4 design-freeze docs and their user approval status.",
    "help": "List available /pilot chat commands and company roles.",
    "setup": "Inspect or trigger Sara's onboarding setup status.",
    "plan": "Show current design/plan phase and rules compliance.",
    "approve": "Show doc approval status (only the human may approve docs).",
    "build": "Show Build readiness and active single-writer lock.",
    "fix": "Show debugger/fix guidance and failing test command.",
    "qa": "Show Quinn's QA verification commands and feature status.",
    "red": "Show Mike's red-team vault path and local-only test scope.",
    "research": "List researcher notes under .agent/notes/researcher/.",
    "expert": "Inspect project domain experts.",
    "mcp": "Inspect configured MCP servers (including Synapse).",
    "writer": "Show current single-writer lock owner.",
    "retro": "Show post-cycle retro checklist guidance and mistakes.md path.",
    "slop": "Scan the project for AI slop (unused imports, stubs, markers, filler prose).",
    "stop": "Save a stop checkpoint and summarize current blockers.",
}

_DOC_NAMES = REQUIRED_DOCS


def _validate_command(name: str) -> None:
    if name not in _COMMAND_DESCRIPTIONS:
        raise ValueError(f"Unknown slash command: {name}")


def render_slash_command_markdown(name: str) -> str:
    """Render host-app slash command / workflow markdown for a Pilot command."""
    _validate_command(name)
    desc = _COMMAND_DESCRIPTIONS[name]
    return (
        f"# /{name}\n\n"
        f"{desc}\n\n"
        "## Execution\n\n"
        f"Run `pilot cmd {name} --json` to execute this command via Pilot Core.\n"
    )


def _cmd_newproject(root: Path) -> dict[str, Any]:
    agent_dir = root / ".agent"
    return {
        "topics": load_topics(),
        "state": read_json(agent_dir / "state.json", {}),
    }


def _cmd_status(root: Path) -> dict[str, Any]:
    agent_dir = root / ".agent"
    return {
        "state": read_json(agent_dir / "state.json", {}),
        "checkpoint": read_latest_checkpoint(agent_dir),
        "detected_apps": detect_apps(project_root=root),
    }


def _cmd_resume(root: Path) -> dict[str, Any]:
    agent_dir = root / ".agent"
    progress_path = agent_dir / "progress.md"
    progress = (
        progress_path.read_text(encoding="utf-8") if progress_path.exists() else ""
    )
    return {
        "checkpoint": read_latest_checkpoint(agent_dir),
        "progress": progress,
    }


def _cmd_checkpoint(root: Path) -> dict[str, Any]:
    agent_dir = root / ".agent"
    state = read_json(agent_dir / "state.json", {})
    run_id = state.get("active_run_id") or "default"
    ckpt = write_checkpoint(
        agent_dir,
        run_id,
        step="manual:checkpoint",
        next_action="Continue active task",
    )
    return {"checkpoint": ckpt}


def _cmd_rollback(root: Path) -> dict[str, Any]:
    agent_dir = root / ".agent"
    state = read_json(agent_dir / "state.json", {})
    run_id = state.get("active_run_id") or "default"
    ckpt = read_latest_checkpoint(agent_dir)
    return {
        "run_id": run_id,
        "rollback_ref": ckpt.get("rollback_ref") if ckpt else None,
        "command_hint": f"pilot rollback --run-id {run_id}",
    }


def _cmd_hunt_skills(root: Path) -> dict[str, Any]:
    return {
        "min_stars": 500,
        "max_days_since_update": 90,
        "permissive_licenses": sorted(PERMISSIVE_LICENSES),
        "command_hint": "npx --yes skills find",
    }


def _cmd_skills(root: Path) -> dict[str, Any]:
    lock_data = read_json(root / ".agent" / "skills.lock", {"skills": {}})
    return {"skills": lock_data.get("skills", {})}


def _cmd_team(root: Path) -> dict[str, Any]:
    roster = load_roster()
    return {"count": len(roster), "specialists": roster}


def _cmd_memory(root: Path) -> dict[str, Any]:
    agent_dir = root / ".agent"
    summary = read_memory_summary(root=root, global_dir=Path.home() / ".agent")
    progress_path = agent_dir / "progress.md"
    progress = (
        progress_path.read_text(encoding="utf-8") if progress_path.exists() else ""
    )
    return {**summary, "progress": progress}


def _cmd_decisions(root: Path) -> dict[str, Any]:
    data = read_json(root / ".agent" / "decisions.json", {"decisions": []})
    return {"decisions": data.get("decisions", [])}


def _cmd_refresh_expert(root: Path) -> dict[str, Any]:
    experts = sorted((root / ".agent" / "experts").glob("*/expert.md"))
    legacy = root / ".agent" / "expert.md"
    if legacy.is_file():
        experts.append(legacy)
    return {
        "expert_exists": bool(experts),
        "path": str(experts[0]) if experts else str(root / ".agent" / "experts"),
        "paths": [str(p) for p in experts],
    }


def _cmd_docs(root: Path) -> dict[str, Any]:
    agent_dir = root / ".agent"
    docs_dir = agent_dir / "docs"
    approvals = read_json(agent_dir / "approvals.json", {"approvals": {}}).get(
        "approvals", {}
    )
    docs = {
        doc: {
            "exists": (docs_dir / doc).is_file(),
            "approved": doc in approvals,
        }
        for doc in _DOC_NAMES
    }
    return {"docs": docs, "approvals": approvals}


def _cmd_help(root: Path) -> dict[str, Any]:
    return {
        "chat_commands": list(PILOT_CHAT_COMMANDS),
        "legacy_aliases": list(SLASH_COMMANDS),
        "company_roles": sorted(load_company_roster().keys()),
        "use_cases": {
            "existing-repo": "pilot setup --auto (detects stack & baseline tests without editing source)",
            "new-repo": "pilot kickoff topics -> 4 docs -> human approval -> Build",
            "security-audit": "/pilot red (Mike red-team + quarantine + doctor checks)",
            "quick-fix": "Theo + Quinn small-scope flow (failing test first, then fix)",
        },
    }


def _cmd_setup(root: Path) -> dict[str, Any]:
    from pilot.handlers import default_skill_dirs

    state = read_json(root / ".agent" / "state.json", {})
    return {
        "setup_done": bool(state.get("setup_done", False)),
        "setup_declined": bool(state.get("setup_declined", False)),
        "prompt": None if (state.get("setup_done") or state.get("setup_declined")) else "Launch the setup agent?",
        "skills_catalog": list_skills_by_team(default_skill_dirs(root)),
    }


def _cmd_plan(root: Path) -> dict[str, Any]:
    return generate_rules_report(root / ".agent")


def _cmd_approve(root: Path) -> dict[str, Any]:
    return {
        "note": "Only the human approves. Use chat approval or `pilot approve <doc>`.",
        **_cmd_docs(root),
    }


def _cmd_build(root: Path) -> dict[str, Any]:
    state = read_json(root / ".agent" / "state.json", {})
    return {
        "phase": state.get("phase", "Discover"),
        "single_writer_owner": state.get("single_writer_owner"),
    }


def _cmd_fix(root: Path) -> dict[str, Any]:
    state = read_json(root / ".agent" / "state.json", {})
    return {"verify_commands": state.get("verify_commands", []), "hint": "Write failing test first, then fix."}


def _cmd_qa(root: Path) -> dict[str, Any]:
    features = read_json(root / ".agent" / "features.json", {"features": []}).get("features", [])
    return {"features_total": len(features), "passing": sum(1 for f in features if f.get("status") == "pass")}


def _cmd_red(root: Path) -> dict[str, Any]:
    vault_dir = root / ".agent" / "vault" / "claude-red"
    return {"vault_exists": vault_dir.is_dir(), "vault_path": str(vault_dir), "allowed_agent": "mike"}


def _cmd_research(root: Path) -> dict[str, Any]:
    notes = sorted((root / ".agent" / "notes" / "researcher").glob("*.md"))
    return {"notes": [str(p) for p in notes]}


def _cmd_mcp(root: Path) -> dict[str, Any]:
    mcp_json = read_json(root / ".mcp.json", {})
    return {"mcp_servers": sorted((mcp_json.get("mcpServers") or {}).keys())}


def _cmd_writer(root: Path) -> dict[str, Any]:
    state = read_json(root / ".agent" / "state.json", {})
    return {"single_writer_owner": state.get("single_writer_owner")}


def _cmd_retro(root: Path) -> dict[str, Any]:
    mistakes = root / ".agent" / "memory" / "mistakes.md"
    return {"mistakes_exists": mistakes.is_file(), "mistakes_path": str(mistakes)}


def _cmd_slop(root: Path) -> dict[str, Any]:
    findings = scan_ai_slop(root)
    return {"count": len(findings), "findings": findings}


def _cmd_stop(root: Path) -> dict[str, Any]:
    agent_dir = root / ".agent"
    state = read_json(agent_dir / "state.json", {})
    run_id = state.get("active_run_id") or "default"
    ckpt = write_checkpoint(agent_dir, run_id, step="user:stop", next_action="Resume when ready")
    return {"stopped": True, "checkpoint": ckpt}


_HANDLERS: dict[str, Callable[[Path], dict[str, Any]]] = {
    "newproject": _cmd_newproject,
    "status": _cmd_status,
    "resume": _cmd_resume,
    "checkpoint": _cmd_checkpoint,
    "rollback": _cmd_rollback,
    "hunt-skills": _cmd_hunt_skills,
    "skills": _cmd_skills,
    "team": _cmd_team,
    "memory": _cmd_memory,
    "decisions": _cmd_decisions,
    "refresh-expert": _cmd_refresh_expert,
    "docs": _cmd_docs,
    "help": _cmd_help,
    "setup": _cmd_setup,
    "plan": _cmd_plan,
    "approve": _cmd_approve,
    "build": _cmd_build,
    "fix": _cmd_fix,
    "qa": _cmd_qa,
    "red": _cmd_red,
    "research": _cmd_research,
    "expert": _cmd_refresh_expert,
    "mcp": _cmd_mcp,
    "writer": _cmd_writer,
    "retro": _cmd_retro,
    "slop": _cmd_slop,
    "stop": _cmd_stop,
}


def parse_chat_command_with_args(text: str) -> tuple[str | None, str]:
    """Parse '/pilot <cmd> <args>', 'pilot <cmd> <args>', or '/<cmd> <args>'."""
    raw = text.strip()
    if not raw:
        return None, ""
    low = raw.lower()
    if low.startswith("/pilot ") or low.startswith("pilot "):
        parts = raw.split(None, 2)
        cmd = parts[1].lower() if len(parts) > 1 else ""
        args = parts[2].strip() if len(parts) > 2 else ""
    elif low.startswith("/"):
        parts = raw[1:].split(None, 1)
        cmd = parts[0].lower() if parts else ""
        args = parts[1].strip() if len(parts) > 1 else ""
    else:
        return None, ""
    if cmd not in _HANDLERS:
        return None, ""
    return cmd, args


def parse_chat_command(text: str) -> str | None:
    """Parse '/pilot <cmd>', 'pilot <cmd>', or '/<cmd>' from chat text."""
    cmd, _ = parse_chat_command_with_args(text)
    return cmd


def dispatch_slash_command(
    root: Path, name: str, args: str = ""
) -> dict[str, Any]:
    """Dispatch a Pilot slash or chat command against project root."""
    parsed, inline_args = parse_chat_command_with_args(name)
    cmd_name = parsed or name.strip().lower()
    cmd_args = args.strip() or inline_args
    _validate_command(cmd_name)
    data = _HANDLERS[cmd_name](root)
    res: dict[str, Any] = {"ok": True, "command": cmd_name, "data": data}
    if cmd_args:
        res["args"] = cmd_args
    return res
