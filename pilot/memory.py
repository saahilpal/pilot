"""Global/project/agent memory, preference recommendations, and post-project retro."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from pilot.storage import read_json, write_json_atomic

_MAX_RETRO_ITEMS = 5


def _memory_path(scope: str, owner: str, root: Path, global_dir: Path) -> Path:
    if scope == "shared":
        return root / ".agent" / "memory" / "shared.json"
    if scope == "private":
        if not owner or "/" in owner or "\\" in owner or ".." in owner:
            raise ValueError(f"Invalid memory owner: {owner!r}")
        return global_dir / "agents" / owner / "memory" / "memory.json"
    if scope == "global":
        return global_dir / "memory" / "global" / "memory.json"
    raise ValueError(f"Unknown memory scope: {scope!r}")


def write_memory(
    scope: str,
    owner: str,
    key: str,
    value: Any,
    *,
    root: Path,
    global_dir: Path,
) -> Path:
    """Write a key-value entry to shared, private (agent), or global memory."""
    path = _memory_path(scope, owner, root, global_dir)
    data = read_json(path, {})
    data[key] = value
    write_json_atomic(path, data)
    return path


def _read_private_memories(global_dir: Path) -> dict[str, Any]:
    agents_dir = global_dir / "agents"
    if not agents_dir.is_dir():
        return {}
    private: dict[str, Any] = {}
    for agent_dir in sorted(agents_dir.iterdir()):
        if not agent_dir.is_dir():
            continue
        mem_path = agent_dir / "memory" / "memory.json"
        if mem_path.is_file():
            private[agent_dir.name] = read_json(mem_path, {})
    return private


def read_memory_summary(*, root: Path, global_dir: Path) -> dict[str, Any]:
    """Read shared, global, private agent memories, and project lessons."""
    shared = read_json(root / ".agent" / "memory" / "shared.json", {})
    global_mem = read_json(global_dir / "memory" / "global" / "memory.json", {})
    private = _read_private_memories(global_dir)
    lessons = read_json(root / ".agent" / "memory" / "lessons.json", {"lessons": []})
    return {
        "shared": shared,
        "global": global_mem,
        "private": private,
        "lessons": lessons.get("lessons", []),
    }


def record_preference(global_dir: Path, topic: str, choice: str) -> Path:
    """Record a user preference choice in global memory."""
    prefs_path = global_dir / "memory" / "global" / "preferences.json"
    data = read_json(prefs_path, {})
    data[topic] = choice
    write_json_atomic(prefs_path, data)
    return prefs_path


def recommend_preference(global_dir: Path, topic: str) -> str | None:
    """Return a recommendation string if a past user preference exists for topic."""
    prefs_path = global_dir / "memory" / "global" / "preferences.json"
    data = read_json(prefs_path, {})
    choice = data.get(topic)
    if choice is None:
        return None
    return f"Recommended because you chose '{choice}' before."


def build_retro_checklist(candidates: list[str]) -> list[str]:
    """Return at most 5 candidate items for the post-project retro checklist."""
    return list(candidates[:_MAX_RETRO_ITEMS])


def save_retro_selections(
    memory_dir: Path,
    candidates: list[str],
    ticked_indices: list[int],
    project_name: str,
) -> Path:
    """Persist only the user-ticked retro checklist items via save_lessons."""
    selected = [candidates[idx] for idx in ticked_indices if 0 <= idx < len(candidates)]
    return save_lessons(memory_dir, selected, project_name)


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
