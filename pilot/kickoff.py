"""Editable kickoff topic loader, Top-3 options formatter, and decision logger."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pilot.storage import project_lock, read_json, regenerate_views, write_json_atomic

_DATA_DIR = Path(__file__).resolve().parent / "data"


def load_topics(topics_path: Path | None = None) -> dict[str, Any]:
    """Load base and extra kickoff topic modules from JSON."""
    path = (_DATA_DIR / "topics.json") if topics_path is None else topics_path
    return read_json(path, {"base_topics": [], "extra_topics_catalog": []})


def format_options_step(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    """Score candidate approaches, keep Top 3, and list eliminated options with reasons."""
    ranked = sorted(candidates, key=lambda c: float(c.get("score", 0)), reverse=True)
    return {
        "top_3": ranked[:3],
        "eliminated": [
            {
                "name": c.get("name", ""),
                "reason": c.get(
                    "eliminated_reason", "Scored lower against project goals."
                ),
            }
            for c in ranked[3:]
        ],
    }


def record_decision(
    agent_dir: Path,
    *,
    topic: str,
    choice: str,
    reason: str,
    status: str = "decided",
    decided_by: str = "user",
) -> dict[str, Any]:
    """Append or update a decision in decisions.json and regenerate decisions.md."""
    with project_lock(agent_dir):
        data = read_json(agent_dir / "decisions.json", {"decisions": []})
        decisions = data.setdefault("decisions", [])
        dec_id = f"DEC-{len(decisions) + 1:03d}"
        entry = {
            "id": dec_id,
            "topic": topic,
            "status": status,
            "choice": choice,
            "reason": reason,
            "decided_by": decided_by,
        }
        decisions.append(entry)
        write_json_atomic(agent_dir / "decisions.json", data)
        regenerate_views(agent_dir)
    return entry
