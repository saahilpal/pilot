"""Single-writer lock handler for Pilot CLI."""

from __future__ import annotations

from pathlib import Path

from pilot.agents import get_specialist, validate_writer_agent
from pilot.handlers import auto_checkpoint, emit
from pilot.skills import sync_active_skills
from pilot.storage import project_lock, read_json, write_json_atomic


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
        err = validate_writer_agent(str(agent or ""))
        if err:
            emit("writer", False, {"agent": agent}, err, as_json=as_json)
            return 1

    with project_lock(agent_dir):
        state = read_json(agent_dir / "state.json", {})
        owner = state.get("single_writer_owner")
        if writer_cmd == "acquire":
            phase = state.get("phase")
            if phase != "Build":
                emit(
                    "writer",
                    False,
                    {"agent": agent, "phase": phase},
                    f"Cannot acquire writer in phase '{phase}'; complete approvals or run 'pilot cycle hotfix' to enter Build.",
                    as_json=as_json,
                )
                return 1
            if owner is not None and owner != agent:
                emit(
                    "writer",
                    False,
                    {"single_writer_owner": owner},
                    f"Single-writer lock already held by '{owner}'",
                    as_json=as_json,
                )
                return 1
            state["single_writer_owner"] = agent
            write_json_atomic(agent_dir / "state.json", state)
        elif writer_cmd == "release":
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

    if writer_cmd == "acquire":
        spec = get_specialist(str(agent))
        allowlist = [str(s) for s in spec.get("skills", []) if str(s) != "pilot"][:3]
        synced_skills = sync_active_skills(agent_dir.parent, allowlist)
        auto_checkpoint(
            agent_dir,
            f"writer:acquire:{agent}",
            f"Implement as {agent}",
            active_agent=str(agent),
        )
        emit(
            "writer",
            True,
            {
                "action": "acquire",
                "single_writer_owner": agent,
                "synced_skills": synced_skills,
            },
            as_json=as_json,
        )
    else:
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
