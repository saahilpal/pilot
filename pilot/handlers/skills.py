"""Skills CLI subcommand handler."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pilot.handlers import default_skill_dirs, emit
from pilot.skills import (
    find_skills,
    hydrate_repo_skills,
    install_skill_with_history,
    list_skills_by_team,
    publish_skill_to_global,
    rollback_skill,
    scan_skill_content,
    screen_skill_metadata,
    switch_skills_for_task,
    sync_active_skills,
    sync_repo_domain_skills_to_global,
)
from pilot.storage import read_json


def _handle_skills(args: Any, root: Path, agent_dir: Path, *, as_json: bool) -> int:
    if args.skills_command == "switch":
        switched = switch_skills_for_task(
            args.task, args.agent, default_skill_dirs(root)
        )
        selected_names = [
            str(s["name"]) for s in switched.get("selected", []) if s.get("name")
        ]
        switched["synced"] = sync_active_skills(root, selected_names)
        emit("skills", True, switched, as_json=as_json)
        return 0
    if args.skills_command == "list":
        lock_data = read_json(agent_dir / "skills.lock", {"skills": {}})
        emit("skills", True, lock_data.get("skills", {}), as_json=as_json)
        return 0
    if args.skills_command == "scan":
        findings = scan_skill_content(Path(args.path))
        emit(
            "skills",
            len(findings) == 0,
            {"findings": findings},
            None if not findings else "Risky patterns found",
            as_json=as_json,
        )
        return 0 if not findings else 1
    if args.skills_command == "screen":
        ok, reasons = screen_skill_metadata(
            {
                "stars": args.stars,
                "days_since_update": args.days,
                "license": args.license,
            }
        )
        emit(
            "skills",
            ok,
            {"passed": ok, "reasons": reasons},
            None if ok else "; ".join(reasons),
            as_json=as_json,
        )
        return 0 if ok else 1
    if args.skills_command == "install":
        entry = install_skill_with_history(
            name=args.name,
            source_dir=Path(args.source),
            skills_dir=root / "skills",
            history_dir=agent_dir / "history",
            lock_path=agent_dir / "skills.lock",
            repo=args.repo,
            commit=args.commit,
        )
        emit("skills", True, entry, as_json=as_json)
        return 0
    if args.skills_command == "rollback":
        entry = rollback_skill(
            args.name, root / "skills", agent_dir / "history", agent_dir / "skills.lock"
        )
        emit("skills", True, entry, as_json=as_json)
        return 0
    if args.skills_command == "find":
        emit(
            "skills",
            True,
            {
                "matches": find_skills(
                    args.query, default_skill_dirs(root), limit=args.limit
                )
            },
            as_json=as_json,
        )
        return 0
    if args.skills_command == "catalog":
        emit(
            "skills",
            True,
            list_skills_by_team(default_skill_dirs(root)),
            as_json=as_json,
        )
        return 0
    if args.skills_command == "collect":
        state = read_json(agent_dir / "state.json", {})
        stack = getattr(args, "stack", "") or str(state.get("detected_stack") or "")
        hydrated = hydrate_repo_skills(
            root,
            task_text=getattr(args, "task", ""),
            stack=stack,
            max_skills=getattr(args, "max_skills", 6),
        )
        emit(
            "skills",
            True,
            {"hydrated": hydrated, "skipped": getattr(hydrated, "skipped", [])},
            as_json=as_json,
        )
        return 0
    if args.skills_command in ("publish", "sync-global"):
        gdir = Path.home() / ".agent"
        try:
            payload = (
                publish_skill_to_global(
                    Path(args.path),
                    global_dir=gdir,
                    category=getattr(args, "category", "domain"),
                )
                if args.skills_command == "publish"
                else {
                    "published": sync_repo_domain_skills_to_global(
                        root, global_dir=gdir
                    )
                }
            )
        except ValueError as exc:
            emit("skills", False, None, str(exc), as_json=as_json)
            return 1
        emit("skills", True, payload, as_json=as_json)
        return 0
    return 0
