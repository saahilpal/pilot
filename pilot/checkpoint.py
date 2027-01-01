"""Continuous per-step checkpoint persistence and resume support."""

from __future__ import annotations

import json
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


def has_verify_pass_since_write(agent_dir: Path, state: dict[str, Any]) -> bool:
    """Return True if a passing verify/checkpoint occurred with no subsequent allowed write."""
    run_id = str(state.get("active_run_id") or "default")
    ev_path = agent_dir / "runs" / run_id / "events.jsonl"
    verified_clean = False
    last_write_ts = ""
    if ev_path.is_file():
        with ev_path.open("rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - 65536))
            raw = fh.read().decode("utf-8", errors="replace")
        lines = raw.splitlines()[1:] if size > 65536 else raw.splitlines()
        for ln in lines:
            if not ln.strip():
                continue
            try:
                ev = json.loads(ln)
            except json.JSONDecodeError:
                continue
            ev_name = str(ev.get("event") or "")
            details = ev.get("details") or {}
            if (
                (ev_name in ("verify", "verify:pass") and details.get("ok") is True)
                or ev_name == "verify:pass"
                or (
                    ev_name == "checkpoint"
                    and "verify:pass" in str(details.get("step") or "")
                )
            ):
                verified_clean = True
            elif (
                ev_name.startswith("hook:")
                and not ev_name.endswith(":post")
                and details.get("allowed") is True
                and details.get("is_write") is True
            ):
                verified_clean = False
                last_write_ts = str(ev.get("ts") or "")
    if verified_clean:
        return True
    ckpt = read_json(agent_dir / "runs" / run_id / "checkpoint.json", {})
    if isinstance(ckpt, dict) and "verify:pass" in str(ckpt.get("step") or ""):
        return not last_write_ts or str(ckpt.get("updated_at") or "") > last_write_ts
    return False
