"""14-specialist roster loader, handoff brief builder, and review catch-rate tracker."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

from pilot.storage import project_lock, read_json, write_json_atomic

_INDEX_PATH = Path(__file__).resolve().parent / "data" / "index.toml"
DEFAULT_STEP_LIMIT = 20


def load_roster(index_path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Load compact specialist index (<4 KB)."""
    path = _INDEX_PATH if index_path is None else index_path
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    return data.get("agents", {})


def get_specialist(name: str, index_path: Path | None = None) -> dict[str, Any]:
    """Lazy-load a single specialist definition by name."""
    roster = load_roster(index_path)
    if name not in roster:
        raise ValueError(f"Unknown specialist: {name}")
    spec = dict(roster[name])
    spec["name"] = name
    spec["step_limit"] = DEFAULT_STEP_LIMIT
    return spec


def build_handoff_brief(
    specialist_name: str,
    *,
    objective: str,
    output_format: str,
    shared_files: list[str] | None = None,
) -> dict[str, Any]:
    """Build a structured handoff brief passing file names, never summaries."""
    spec = get_specialist(specialist_name)
    files = list(
        shared_files
        or [".agent/constitution.md", ".agent/decisions.json", ".agent/docs/README.md"]
    )
    return {
        "agent": specialist_name,
        "role": spec["role"],
        "effort": spec["effort"],
        "step_limit": spec["step_limit"],
        "objective": objective,
        "output_format": output_format,
        "write_paths": spec["write_paths"],
        "internet_allowed": spec["internet"],
        "skills": spec["skills"],
        "read_files": files,
    }


def record_review_outcome(agent_dir: Path, caught_real_issue: bool) -> dict[str, Any]:
    """Track how often reviewer handoffs catch a real problem to auto-tune review frequency."""
    with project_lock(agent_dir):
        state = read_json(agent_dir / "state.json", {})
        stats = state.setdefault("review_stats", {"total": 0, "caught": 0})
        stats["total"] = int(stats.get("total", 0)) + 1
        if caught_real_issue:
            stats["caught"] = int(stats.get("caught", 0)) + 1
        total = stats["total"]
        caught = stats["caught"]
        stats["catch_rate"] = round(caught / total, 3) if total else 0.0
        stats["recommend_dial_down"] = total >= 10 and stats["catch_rate"] < 0.1
        write_json_atomic(agent_dir / "state.json", state)
    return stats
