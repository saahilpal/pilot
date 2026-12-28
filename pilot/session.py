"""Session startup and handoff progress tracking."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path
from typing import Any

from pilot.security import build_clean_env
from pilot.storage import project_lock, read_json, write_json_atomic


def _read_git_log(repo_root: Path, max_count: int = 5) -> list[str]:
    """Return recent git log lines, or an empty list if unavailable."""
    proc = subprocess.run(
        ["git", "log", f"--max-count={max_count}", "--oneline"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return []
    return [line for line in proc.stdout.splitlines() if line.strip()]


def _run_smoke(repo_root: Path, cmd: str) -> dict[str, Any]:
    """Run a smoke command in a secret-stripped environment."""
    proc = subprocess.run(
        cmd,
        cwd=str(repo_root),
        shell=True,
        capture_output=True,
        text=True,
        env=build_clean_env(),
        check=False,
    )
    return {
        "command": cmd,
        "returncode": proc.returncode,
        "ok": proc.returncode == 0,
        "stdout": proc.stdout[-2000:],
        "stderr": proc.stderr[-2000:],
    }


def session_start(repo_root: Path, smoke_cmd: str | None = None) -> dict[str, Any]:
    """Load session context (state, features, progress, git log) and run optional smoke check."""
    agent_dir = repo_root / ".agent"
    state = read_json(agent_dir / "state.json", {})
    features = read_json(agent_dir / "features.json", {"features": []})
    progress_path = agent_dir / "progress.md"
    progress = (
        progress_path.read_text(encoding="utf-8") if progress_path.exists() else ""
    )
    git_log = _read_git_log(repo_root)

    cmd = smoke_cmd or state.get("smoke_command")
    smoke = _run_smoke(repo_root, cmd) if cmd else None
    ok = True if smoke is None else bool(smoke["ok"])

    setup_prompt = None
    if not state.get("setup_done") and not state.get("setup_declined"):
        setup_prompt = "Launch the setup agent?"

    return {
        "ok": ok,
        "state": state,
        "features": features,
        "progress": progress,
        "git_log": git_log,
        "smoke": smoke,
        "setup_prompt": setup_prompt,
    }


def record_setup_choice(
    repo_root: Path,
    *,
    accepted: bool,
    repo_type: str | None = None,
    context_choice: str | None = None,
) -> dict[str, Any]:
    """Persist Sara setup acceptance/decline and repo baseline metadata."""
    agent_dir = repo_root / ".agent"
    with project_lock(agent_dir):
        state = read_json(agent_dir / "state.json", {})
        if accepted:
            state["setup_done"] = True
            state["setup_declined"] = False
            if repo_type:
                state["repo_type"] = repo_type
            if context_choice:
                state["context_choice"] = context_choice
        else:
            state["setup_declined"] = True
        write_json_atomic(agent_dir / "state.json", state)
    return state


def session_end(repo_root: Path, summary: str) -> Path:
    """Append a timestamped summary entry to .agent/progress.md and return its path."""
    progress_path = repo_root / ".agent" / "progress.md"
    progress_path.parent.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    entry = f"- [{ts}] {summary.strip()}\n"
    with progress_path.open("a", encoding="utf-8") as handle:
        handle.write(entry)
    return progress_path
