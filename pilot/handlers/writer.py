"""Single-writer lock handler for Pilot CLI."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pilot.agents import get_specialist, validate_writer_agent
from pilot.handlers import auto_checkpoint, emit
from pilot.skills import sync_active_skills
from pilot.storage import project_lock, read_json, write_json_atomic


def acquire_writer_lock(
    agent_dir: Path, agent: str
) -> tuple[dict[str, Any], str | None]:
    """Validate writable specialist, acquire single-writer lock in Build, and sync active skills."""
    err = validate_writer_agent(agent)
    if err:
        return {"agent": agent}, err
    with project_lock(agent_dir):
        state = read_json(agent_dir / "state.json", {})
        phase = state.get("phase")
        if phase != "Build":
            return (
                {"agent": agent, "phase": phase},
                f"Cannot acquire writer in phase '{phase}'; complete approvals or run 'pilot cycle hotfix' to enter Build.",
            )
        owner = state.get("single_writer_owner")
        if owner is not None and owner != agent:
            return (
                {"single_writer_owner": owner},
                f"Single-writer lock already held by '{owner}'",
            )
        state["single_writer_owner"] = agent
        write_json_atomic(agent_dir / "state.json", state)
    spec = get_specialist(agent)
    allowlist = [str(s) for s in spec.get("skills", []) if str(s) != "pilot"][:3]
    synced_skills = sync_active_skills(agent_dir.parent, allowlist)
    auto_checkpoint(
        agent_dir,
        f"writer:acquire:{agent}",
        f"Implement as {agent}",
        active_agent=agent,
    )
    return (
        {
            "action": "acquire",
            "single_writer_owner": agent,
            "synced_skills": synced_skills,
        },
        None,
    )


def handle_writer(
    agent_dir: Path,
    writer_cmd: str,
    agent: str | None,
    *,
    force: bool = False,
    as_json: bool = True,
) -> int:
    """Acquire, release, or inspect the single-writer lock."""
    if writer_cmd == "status":
        state = read_json(agent_dir / "state.json", {})
        emit(
            "writer",
            True,
            {
                "action": "status",
                "single_writer_owner": state.get("single_writer_owner"),
            },
            as_json=as_json,
        )
        return 0

    if writer_cmd == "acquire":
        data, err = acquire_writer_lock(agent_dir, str(agent or ""))
        emit("writer", err is None, data, err, as_json=as_json)
        return 0 if err is None else 1

    with project_lock(agent_dir):
        state = read_json(agent_dir / "state.json", {})
        owner = state.get("single_writer_owner")
        if owner is not None and owner != agent and not force:
            emit(
                "writer",
                False,
                {"single_writer_owner": owner},
                f"Single-writer lock held by '{owner}', not '{agent}'",
                as_json=as_json,
            )
            return 1
        state["single_writer_owner"] = None
        write_json_atomic(agent_dir / "state.json", state)

    auto_checkpoint(
        agent_dir, f"writer:release:{agent}", "Assign next writer or verify"
    )
    emit(
        "writer",
        True,
        {"action": "release", "single_writer_owner": None},
        as_json=as_json,
    )
    return 0
