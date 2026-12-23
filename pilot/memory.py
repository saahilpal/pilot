"""Global/project/agent memory, preference recommendations, and post-project retro."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from pilot.storage import read_json, write_json_atomic


def recommend_from_preferences(
    decisions: list[dict[str, Any]], topic: str
) -> str | None:
    """Return a recommendation string if a past user choice applies to topic."""
    for dec in reversed(decisions):
        if dec.get("topic") == topic and dec.get("decided_by") == "user":
            return f"Recommended because you chose '{dec.get('choice')}' before."
    return None


def save_lessons(
    memory_dir: Path, selected_items: list[str], project_name: str
) -> Path:
    """Persist user-confirmed post-project 'what may have gone wrong' lessons."""
    lessons_path = memory_dir / "lessons.json"
    existing = read_json(lessons_path, {"lessons": []})
    today = time.strftime("%Y-%m-%d", time.gmtime())
    for item in selected_items:
        existing["lessons"].append(
            {"project": project_name, "date": today, "lesson": item}
        )
    write_json_atomic(lessons_path, existing)
    return lessons_path
