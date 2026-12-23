"""Slash command definitions, markdown rendering, and Core dispatcher."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from pilot.agents import load_roster
from pilot.checkpoint import read_latest_checkpoint, write_checkpoint
from pilot.installer import detect_apps
from pilot.kickoff import load_topics
from pilot.memory import read_memory_summary
from pilot.skills import PERMISSIVE_LICENSES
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
}

_DOC_NAMES = ("01-product.md", "02-design.md", "03-quality.md", "04-plan.md")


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
    expert_path = root / ".agent" / "expert.md"
    return {"expert_exists": expert_path.is_file(), "path": str(expert_path)}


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
}


def dispatch_slash_command(root: Path, name: str) -> dict[str, Any]:
    """Dispatch a Pilot slash command against project root and return structured result."""
    _validate_command(name)
    data = _HANDLERS[name](root)
    return {"ok": True, "command": name, "data": data}
