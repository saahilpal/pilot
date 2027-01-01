"""Knowledge, docs, skills, memory, kickoff, expert, and retro CLI handlers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pilot.docs_engine import check_doc_drift, generate_handover
from pilot.expert import refresh_domain_expert
from pilot.handlers import emit
from pilot.handlers.skills import _handle_skills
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
from pilot.state_machine import mark_docs_reviewed
from pilot.synapse import analyze_blast_impact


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
                as_json=as_json,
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
                as_json=as_json,
            )
            return 0
        if args.docs_command == "review":
            state = mark_docs_reviewed(agent_dir)
            emit(
                "docs",
                True,
                {
                    "action": "review",
                    "docs_reviewed": bool(state.get("docs_reviewed")),
                    "state": state,
                },
                as_json=as_json,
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
