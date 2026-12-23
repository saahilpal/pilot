"""Continuous per-step checkpoint persistence and resume support."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from pilot.storage import project_lock, read_json, write_json_atomic


def write_checkpoint(
    agent_dir: Path,
    run_id: str,
    *,
    step: str,
    next_action: str,
    decision_ids: list[str] | None = None,
    files_changed: list[str] | None = None,
    rollback_ref: str | None = None,
    synapse_ref: str | None = None,
    active_agent: str = "main",
    effort: str = "medium",
    blockers: list[str] | None = None,
    resume_prompt: str = "",
) -> dict[str, Any]:
    """Persist a crash-safe checkpoint for the active run."""
    payload = {
        "run_id": run_id,
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "step": step,
        "next_action": next_action,
        "decision_ids": decision_ids or [],
        "files_changed": files_changed or [],
        "rollback_ref": rollback_ref,
        "synapse_ref": synapse_ref,
        "active_agent": active_agent,
        "effort": effort,
        "blockers": blockers or [],
        "resume_prompt": resume_prompt or f"Resume at '{step}'. Next: {next_action}",
    }
    ckpt_path = agent_dir / "runs" / run_id / "checkpoint.json"
    with project_lock(agent_dir):
        write_json_atomic(ckpt_path, payload)
        state = read_json(agent_dir / "state.json", {})
        state["active_run_id"] = run_id
        write_json_atomic(agent_dir / "state.json", state)
    return payload


def read_latest_checkpoint(agent_dir: Path) -> dict[str, Any] | None:
    """Return the latest checkpoint for active_run_id, or None."""
    state = read_json(agent_dir / "state.json", {})
    run_id = state.get("active_run_id")
    if not run_id:
        return None
    return read_json(agent_dir / "runs" / run_id / "checkpoint.json", None)
