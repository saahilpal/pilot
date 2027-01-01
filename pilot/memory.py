"""Global/project/agent memory, preference recommendations, and post-project retro."""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any

from pilot.storage import project_lock, read_json, redact_secrets, write_json_atomic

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


def _episode_tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9_.-]+", text.lower()))


def _episode_key(ep: dict[str, Any]) -> tuple[str, str, str, tuple[str, ...]]:
    return (
        str(ep.get("task", "")),
        str(ep.get("error_signature", "")),
        str(ep.get("root_cause", "")),
        tuple(sorted(str(f) for f in ep.get("files", []))),
    )


def _read_episodes_unlocked(ep_path: Path) -> list[dict[str, Any]]:
    if not ep_path.is_file():
        return []
    episodes: list[dict[str, Any]] = []
    for line in ep_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            ep = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(ep, dict):
            episodes.append(ep)
    return episodes


def _write_episodes_atomic(ep_path: Path, episodes: list[dict[str, Any]]) -> None:
    ep_path.parent.mkdir(parents=True, exist_ok=True)
    payload = "".join(json.dumps(ep) + "\n" for ep in episodes)
    fd, tmp_name = tempfile.mkstemp(prefix=".episodes.", dir=str(ep_path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(str(tmp_path), str(ep_path))
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def record_episode(
    agent_dir: Path,
    *,
    task: str,
    error_signature: str,
    root_cause: str,
    fix_summary: str,
    verified: bool = False,
    files: list[str] | None = None,
    max_episodes: int = 200,
    dedup: bool = True,
) -> dict[str, Any]:
    """Record a structured failure/fix episode to .agent/memory/episodes.jsonl with dedup and cap."""
    now_ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    norm_files = sorted(str(f) for f in (files or []))
    safe_task = redact_secrets(task)
    safe_err = redact_secrets(error_signature)
    safe_cause = redact_secrets(root_cause)
    safe_fix = redact_secrets(fix_summary)
    ep = {
        "ts": now_ts,
        "task": safe_task,
        "error_signature": safe_err,
        "root_cause": safe_cause,
        "fix_summary": safe_fix,
        "verified": bool(verified),
        "files": norm_files,
    }
    ep_path = agent_dir / "memory" / "episodes.jsonl"
    ep_path.parent.mkdir(parents=True, exist_ok=True)
    target_key = _episode_key(ep)
    with project_lock(agent_dir):
        episodes = _read_episodes_unlocked(ep_path)
        updated = False
        if dedup:
            for existing in episodes:
                if _episode_key(existing) == target_key:
                    existing["ts"] = now_ts
                    existing["verified"] = bool(verified)
                    existing["fix_summary"] = safe_fix
                    ep = existing
                    updated = True
                    break
        if not updated:
            episodes.append(ep)

        if len(episodes) > max_episodes:
            verified_idx = [
                i for i, item in enumerate(episodes) if item.get("verified")
            ]
            unverified_idx = [
                i for i, item in enumerate(episodes) if not item.get("verified")
            ]
            if len(verified_idx) >= max_episodes:
                keep_indices = set(verified_idx[-max_episodes:])
            else:
                need_unverified = max_episodes - len(verified_idx)
                keep_indices = set(verified_idx) | set(
                    unverified_idx[-need_unverified:]
                )
            episodes = [item for i, item in enumerate(episodes) if i in keep_indices]

        _write_episodes_atomic(ep_path, episodes)
    return ep


def replay_relevant_episodes(
    agent_dir: Path,
    task_text: str,
    *,
    files: list[str] | None = None,
    limit: int = 3,
) -> list[dict[str, Any]]:
    """Return top matching past episodes, combining verified, IDF-weighted overlap, and recency."""
    ep_path = agent_dir / "memory" / "episodes.jsonl"
    query_tokens = _episode_tokens(" ".join([task_text, *(files or [])]))
    if not query_tokens:
        return []

    with project_lock(agent_dir):
        episodes = _read_episodes_unlocked(ep_path)
    episodes = [
        ep
        for ep in episodes
        if not (
            ep.get("superseded")
            or (not ep.get("verified") and ep.get("fix_summary") == "pending")
        )
    ]
    if not episodes:
        return []

    ep_token_sets: list[set[str]] = []
    df: dict[str, int] = {}
    for ep in episodes:
        hay = " ".join(
            [
                str(ep.get("task", "")),
                str(ep.get("error_signature", "")),
                str(ep.get("root_cause", "")),
                *(str(f) for f in ep.get("files", [])),
            ]
        )
        toks = _episode_tokens(hay)
        ep_token_sets.append(toks)
        for tok in toks:
            df[tok] = df.get(tok, 0) + 1

    total_docs = len(episodes)
    scored: list[tuple[int, float, int, dict[str, Any]]] = []
    for idx, (ep, toks) in enumerate(zip(episodes, ep_token_sets)):
        overlap_tokens = query_tokens & toks
        if not overlap_tokens:
            continue
        idf_score = sum(
            math.log((total_docs + 1) / (df.get(tok, 0) + 1)) + 1.0
            for tok in overlap_tokens
        )
        scored.append((1 if ep.get("verified") else 0, round(idf_score, 6), idx, ep))

    scored.sort(key=lambda row: (row[0], row[1], row[2]), reverse=True)
    return [row[3] for row in scored[:limit]]


_UNSAFE_PROMOTION_PHRASES = (
    "write_paths",
    "bypass",
    "disable",
    "--no-verify",
)


def promote_recent_failure_episode(
    agent_dir: Path,
    *,
    files: list[str] | None = None,
) -> dict[str, Any] | None:
    """Append a verified=True resolution episode if a recent unverified failure exists."""
    ep_path = agent_dir / "memory" / "episodes.jsonl"
    if not ep_path.is_file():
        return None

    last_unverified: dict[str, Any] | None = None
    for line in ep_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            ep = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ep.get("verified") is False and not ep.get("superseded"):
            last_unverified = ep
        elif ep.get("verified") is True:
            last_unverified = None

    if last_unverified is None:
        return None

    episode_text = " ".join(
        str(last_unverified.get(k) or "")
        for k in ("task", "error_signature", "root_cause", "fix_summary")
    ).lower()
    if any(phrase in episode_text for phrase in _UNSAFE_PROMOTION_PHRASES):
        return None

    promoted = record_episode(
        agent_dir,
        task=str(last_unverified.get("task") or "verify"),
        error_signature=str(last_unverified.get("error_signature") or ""),
        root_cause=str(last_unverified.get("root_cause") or "verification failed"),
        fix_summary="resolved and verified by run_verifier",
        verified=True,
        files=list(files or []),
        dedup=False,
    )
    resolved_task = str(promoted.get("task") or "")
    with project_lock(agent_dir):
        episodes = _read_episodes_unlocked(ep_path)
        pending_indices = [
            i
            for i, ep in enumerate(episodes)
            if not ep.get("verified")
            and ep.get("fix_summary") == "pending"
            and str(ep.get("task") or "") == resolved_task
        ]
        if pending_indices:
            keep_superseded_idx = pending_indices[-1]
            cleaned: list[dict[str, Any]] = []
            for i, ep in enumerate(episodes):
                if i in pending_indices:
                    if i == keep_superseded_idx:
                        ep["superseded"] = True
                        ep["fix_summary"] = "superseded"
                        cleaned.append(ep)
                else:
                    cleaned.append(ep)
            _write_episodes_atomic(ep_path, cleaned)
    return promoted
