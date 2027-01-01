"""Editable kickoff topic loader, Top-3 options formatter, and decision logger."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pilot.state_machine import BASE_TOPICS_COUNT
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


def format_topic_card(
    *,
    topic_index: int,
    total: int = 13,
    title: str,
    why: str,
    which_part: str,
    how_it_works: str,
    candidates: list[dict[str, Any]],
    principle: str = "",
) -> dict[str, Any]:
    """Build a structured kickoff topic card with progress, context, and Top-3 options."""
    options = format_options_step(candidates)
    return {
        "progress": f"topic {topic_index} of {total}",
        "title": title,
        "why": why,
        "which_part": which_part,
        "how_it_works": how_it_works,
        "principle": principle,
        "options": options,
        "top_3": options["top_3"],
        "eliminated": options["eliminated"],
    }


def _format_points(value: Any, fallback: str) -> str:
    if isinstance(value, list):
        items = [str(item) for item in value if str(item).strip()]
        return ", ".join(items) if items else fallback
    text = str(value).strip()
    return text or fallback


def explain_idk(options: list[dict[str, Any]]) -> str:
    """Format each option's name, pros, and cons in plain words for re-asking."""
    if not options:
        return "No options were provided yet. Share what matters most and we can pick together."
    lines = ["Here is a plain-language breakdown of the options:"]
    for opt in options:
        name = opt.get("name", "Unnamed option")
        pros = _format_points(opt.get("pros", []), "it fits the goal")
        cons = _format_points(opt.get("cons", []), "some trade-offs")
        lines.append(f"- {name}: Pros — {pros}. Cons — {cons}.")
    lines.append("Which of these fits best?")
    return "\n".join(lines)


def approve_extra_topics(agent_dir: Path, selected_topics: list[str]) -> dict[str, Any]:
    """Record user approval for selected extra kickoff topics in state.json."""
    with project_lock(agent_dir):
        state = read_json(agent_dir / "state.json", {})
        state["extra_topics_approved"] = True
        state["extra_topics"] = list(selected_topics)
        write_json_atomic(agent_dir / "state.json", state)
    return state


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
        if status == "decided":
            state = read_json(agent_dir / "state.json", {})
            if isinstance(state, dict) and state.get("phase") == "Discover":
                decided_count = len(
                    {d.get("topic") for d in decisions if d.get("status") == "decided"}
                )
                target_idx = min(BASE_TOPICS_COUNT, decided_count)
                if int(state.get("discover_topic_index", 0) or 0) < target_idx:
                    state["discover_topic_index"] = target_idx
                    write_json_atomic(agent_dir / "state.json", state)
        regenerate_views(agent_dir)
    return entry
