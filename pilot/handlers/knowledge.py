"""Knowledge, docs, skills, memory, kickoff, expert, and retro CLI handlers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pilot.docs_engine import check_doc_drift, generate_handover
from pilot.expert import refresh_domain_expert
from pilot.handlers import default_skill_dirs, emit
from pilot.kickoff import approve_extra_topics, load_topics, record_decision
from pilot.memory import (
    build_retro_checklist,
    read_memory_summary,
    record_episode,
    record_preference,
    replay_relevant_episodes,
    save_retro_selections,
    write_memory,
)
from pilot.skills import (
    find_skills,
    hydrate_repo_skills,
    install_skill_with_history,
    list_skills_by_team,
    rollback_skill,
    scan_skill_content,
    screen_skill_metadata,
    switch_skills_for_task,
)
from pilot.storage import read_json
from pilot.synapse import analyze_blast_impact


def _handle_skills(args: Any, root: Path, agent_dir: Path, *, as_json: bool) -> int:
    if args.skills_command == "switch":
        emit(
            "skills",
            True,
            switch_skills_for_task(args.task, args.agent, default_skill_dirs(root)),
            as_json=as_json,
        )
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
        emit("skills", True, {"hydrated": hydrated}, as_json=as_json)
        return 0
    return 0


def _handle_memory(args: Any, root: Path, agent_dir: Path, *, as_json: bool) -> int:
    gdir = Path.home() / ".agent"
    if args.memory_command == "read":
        emit(
            "memory",
            True,
            read_memory_summary(root=root, global_dir=gdir),
            as_json=as_json,
        )
        return 0
    if args.memory_command == "write":
        p = write_memory(
            args.scope, args.owner, args.key, args.value, root=root, global_dir=gdir
        )
        emit("memory", True, {"path": str(p)}, as_json=as_json)
        return 0
    if args.memory_command == "prefer":
        p = record_preference(gdir, args.topic, args.choice)
        emit("memory", True, {"path": str(p)}, as_json=as_json)
        return 0
    if args.memory_command == "episode":
        ep = record_episode(
            agent_dir,
            task=args.task,
            error_signature=args.error,
            root_cause=args.cause,
            fix_summary=args.fix,
            verified=args.verified,
        )
        emit("memory", True, ep, as_json=as_json)
        return 0
    if args.memory_command == "replay":
        emit(
            "memory",
            True,
            {"episodes": replay_relevant_episodes(agent_dir, args.task)},
            as_json=as_json,
        )
        return 0
    return 0


def dispatch_knowledge_command(
    args: Any, root: Path, agent_dir: Path, *, as_json: bool
) -> int | None:
    """Dispatch docs, skills, kickoff, memory, expert, and retro commands."""
    cmd = args.command
    if cmd == "docs":
        if args.docs_command == "handover":
            emit(
                "docs",
                True,
                {"action": "handover", "path": str(generate_handover(agent_dir))},
            )
            return 0
        if args.docs_command == "check-drift":
            warnings = check_doc_drift(root)
            emit(
                "docs",
                True,
                {
                    "action": "check-drift",
                    "warnings": warnings,
                    "has_drift": bool(warnings),
                },
            )
            return 0
    if cmd == "skills":
        return _handle_skills(args, root, agent_dir, as_json=as_json)
    if cmd == "kickoff":
        if args.kickoff_command == "topics":
            emit("kickoff", True, load_topics(), as_json=as_json)
            return 0
        if args.kickoff_command == "approve-extra":
            emit(
                "kickoff",
                True,
                approve_extra_topics(agent_dir, list(args.topics)),
                as_json=as_json,
            )
            return 0
        if args.kickoff_command == "decide":
            emit(
                "kickoff",
                True,
                record_decision(
                    agent_dir, topic=args.topic, choice=args.choice, reason=args.reason
                ),
                as_json=as_json,
            )
            return 0
    if cmd == "memory":
        return _handle_memory(args, root, agent_dir, as_json=as_json)
    if cmd == "expert" and args.expert_command == "refresh":
        p = refresh_domain_expert(
            agent_dir / "experts" / args.domain, new_sources=args.sources
        )
        emit("expert", True, {"path": str(p)}, as_json=as_json)
        return 0
    if cmd == "impact":
        emit("impact", True, analyze_blast_impact(root, args.file), as_json=as_json)
        return 0
    if cmd == "retro":
        if args.retro_command == "checklist":
            emit(
                "retro",
                True,
                {"items": build_retro_checklist(list(args.items))},
                as_json=as_json,
            )
            return 0
        if args.retro_command == "save":
            indices = list(range(len(args.items)))
            p = save_retro_selections(
                agent_dir / "memory", list(args.items), indices, args.project
            )
            emit("retro", True, {"path": str(p)}, as_json=as_json)
            return 0
    return None
