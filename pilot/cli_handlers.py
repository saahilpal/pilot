"""Secondary CLI handlers and shared output helpers for Pilot CLI."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Any

from pilot.adapters import get_adapter
from pilot.agents import build_handoff_brief, check_agent_guard
from pilot.checkpoint import write_checkpoint
from pilot.commands import dispatch_slash_command
from pilot.docs_engine import check_doc_drift, generate_handover
from pilot.evals import fuzz_security_invariants, replay_events_eval, run_golden_bench
from pilot.expert import refresh_domain_expert
from pilot.git_ops import (
    build_intent_diff_preview,
    create_worktree_sandbox,
    drop_worktree_sandbox,
    merge_worktree_sandbox,
)
from pilot.installer import (
    detect_apps,
    detect_node,
    detect_python_command,
    install_apps,
)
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
from pilot.security import evaluate_hook_policy, run_post_tool_sensors
from pilot.session import record_setup_choice, session_end, session_start, setup_auto
from pilot.skills import (
    find_skills,
    install_skill_with_history,
    rollback_skill,
    scan_skill_content,
    screen_skill_metadata,
    switch_skills_for_task,
)
from pilot.slop import remove_ai_slop_in_file, scan_ai_slop
from pilot.state_machine import (
    REQUIRED_DOCS,
    record_user_approval,
    start_new_cycle,
)
from pilot.storage import (
    append_event,
    compact_jsonl,
    project_lock,
    read_json,
    verify_event_chain,
    verify_state_integrity,
    write_json_atomic,
)
from pilot.synapse import detect_synapse


def emit(
    command: str,
    ok: bool,
    data: Any = None,
    error: str | None = None,
    *,
    as_json: bool = True,
    next_action: str | None = None,
) -> None:
    """Emit a CLI response in JSON or human-readable format."""
    if as_json:
        sys.stdout.write(
            json.dumps({"ok": ok, "command": command, "data": data, "error": error})
            + "\n"
        )
        return
    status_label = "OK" if ok else "ERROR"
    sys.stdout.write(f"[pilot {command}] {status_label}\n")
    if error:
        sys.stdout.write(f"  error: {error}\n")
        sys.stdout.write(
            "  fix_hint: Run `pilot doctor` or `pilot rules-report` to inspect blockers.\n"
        )
    if isinstance(data, dict):
        for k, v in data.items():
            if isinstance(v, (dict, list)):
                sys.stdout.write(f"  {k}: {json.dumps(v)}\n")
            else:
                sys.stdout.write(f"  {k}: {v}\n")
    elif data is not None:
        sys.stdout.write(f"  {data}\n")
    if next_action:
        sys.stdout.write(f"  next_action: {next_action}\n")


def default_skill_dirs(root: Path) -> list[Path]:
    """Return standard project, global, and bundled Pilot skill directories."""
    return [
        root / ".agents" / "skills",
        root / "skills",
        Path.home() / ".agent" / "skills",
        Path(__file__).resolve().parent / "data" / "skills",
    ]


def auto_checkpoint(
    agent_dir: Path,
    step: str,
    next_action: str,
    active_agent: str = "main",
) -> None:
    """Write a checkpoint for the active run."""
    run_id = read_json(agent_dir / "state.json", {}).get("active_run_id") or "default"
    write_checkpoint(
        agent_dir,
        run_id,
        step=step,
        next_action=next_action,
        active_agent=active_agent,
    )


def handle_writer(
    agent_dir: Path,
    writer_cmd: str,
    agent: str | None,
    *,
    force: bool = False,
    as_json: bool = True,
) -> int:
    """Acquire, release, or inspect the single-writer lock."""
    if writer_cmd == "status":
        state = read_json(agent_dir / "state.json", {})
        emit(
            "writer",
            True,
            {
                "action": "status",
                "single_writer_owner": state.get("single_writer_owner"),
            },
            as_json=as_json,
        )
        return 0

    with project_lock(agent_dir):
        state = read_json(agent_dir / "state.json", {})
        owner = state.get("single_writer_owner")
        if writer_cmd == "acquire":
            if owner is not None and owner != agent:
                emit(
                    "writer",
                    False,
                    {"single_writer_owner": owner},
                    f"Single-writer lock already held by '{owner}'",
                    as_json=as_json,
                )
                return 1
            state["single_writer_owner"] = agent
            write_json_atomic(agent_dir / "state.json", state)
        elif writer_cmd == "release":
            if owner is not None and owner != agent and not force:
                emit(
                    "writer",
                    False,
                    {"single_writer_owner": owner},
                    f"Single-writer lock held by '{owner}', not '{agent}'",
                    as_json=as_json,
                )
                return 1
            state["single_writer_owner"] = None
            write_json_atomic(agent_dir / "state.json", state)

    if writer_cmd == "acquire":
        auto_checkpoint(
            agent_dir,
            f"writer:acquire:{agent}",
            f"Implement as {agent}",
            active_agent=str(agent),
        )
        emit(
            "writer",
            True,
            {"action": "acquire", "single_writer_owner": agent},
            as_json=as_json,
        )
    else:
        auto_checkpoint(
            agent_dir, f"writer:release:{agent}", "Assign next writer or verify"
        )
        emit(
            "writer",
            True,
            {"action": "release", "single_writer_owner": None},
            as_json=as_json,
        )
    return 0


def run_doctor(root: Path) -> dict[str, Any]:
    """Run environment, integrity, and host-enforcement diagnostics."""
    agent_dir = root / ".agent"
    py_cmd = detect_python_command()
    seal_ok, seal_errors = verify_state_integrity(agent_dir)
    run_id = read_json(agent_dir / "state.json", {}).get("active_run_id", "default")
    chain_ok, chain_errors = verify_event_chain(
        agent_dir / "runs" / run_id / "events.jsonl"
    )
    apps = detect_apps(project_root=root)

    def _has_pilot_hook(path: Path) -> bool:
        return path.is_file() and "pilot.cli hook" in path.read_text(
            encoding="utf-8", errors="replace"
        )

    installed_hooks = {
        "claude": _has_pilot_hook(root / ".claude" / "settings.json"),
        "codex": _has_pilot_hook(root / ".codex" / "config.toml")
        or _has_pilot_hook(root / ".codex" / "hooks.json"),
        "agy": _has_pilot_hook(root / ".agents" / "hooks.json"),
    }
    return {
        "python_ok": py_cmd is not None,
        "python_cmd": py_cmd,
        "pilot_on_path": shutil.which("pilot") is not None,
        "git_ok": shutil.which("git") is not None,
        "node_ok": detect_node(),
        "synap_ok": detect_synapse(),
        "seal_ok": seal_ok,
        "seal_errors": seal_errors,
        "event_chain_ok": chain_ok,
        "event_chain_errors": chain_errors,
        "detected_apps": apps,
        "installed_hooks": installed_hooks,
        "host_enforcement": {
            "claude": "hard hooks (UserPromptSubmit, PreToolUse, PostToolUse)",
            "codex": "hooks via config.toml [hooks] + hooks.json (requires trust_level='trusted')",
            "agy": "hooks via .agents/hooks.json (PreToolUse, PostToolUse, SessionStart)",
            "generic": "prompt-only via AGENTS.md + SKILL.md (no hard tool-block hooks)",
        },
    }


def _run_install(
    root: Path,
    apps_arg: list[str] | None,
    *,
    no_global: bool,
    fallback_generic: bool,
) -> dict[str, Any]:
    apps = apps_arg or detect_apps(project_root=root)
    if not apps and fallback_generic:
        apps = ["generic"]
    gdir = None if no_global else (Path.home() / ".agent")
    res = install_apps(root, apps, global_dir=gdir)
    if not apps:
        res["warning"] = (
            "No supported host apps detected; use --app or --fallback-generic."
        )
    return res


def _handle_hook(args: Any, root: Path, agent_dir: Path) -> int:
    raw = sys.stdin.read().strip()
    payload = json.loads(raw) if raw else {}
    if args.user_prompt or payload.get("hook_event_name") == "UserPromptSubmit":
        prompt_text = str(payload.get("prompt") or "")
        low = prompt_text.lower()
        negated = any(
            neg in low
            for neg in (
                "do not approve",
                "don't approve",
                "dont approve",
                "not approve",
                "never approve",
            )
        )
        if not negated:
            if "approve all 4 docs" in low or "approve all docs" in low:
                targets = list(REQUIRED_DOCS)
            elif "approve" in low:
                targets = [doc for doc in REQUIRED_DOCS if doc in low]
            else:
                targets = []
            approved = [
                doc
                for doc in targets
                if (agent_dir / "docs" / doc).is_file()
                and record_user_approval(agent_dir, doc)
            ]
            if approved:
                append_event(
                    agent_dir,
                    read_json(agent_dir / "state.json", {}).get(
                        "active_run_id", "default"
                    ),
                    "user_prompt:approve",
                    {"docs": approved},
                )
        return 0
    event = get_adapter(args.app).normalize_hook(payload)
    run_id = read_json(agent_dir / "state.json", {}).get("active_run_id", "default")
    if args.post:
        warnings = run_post_tool_sensors(root, event.to_dict())
        append_event(
            agent_dir,
            run_id,
            f"hook:{args.app}:post",
            {"tool": event.tool_name, "agent": event.agent_name, "warnings": warnings},
        )
        for w in warnings:
            sys.stderr.write(f"{w}\n")
        return 0
    allowed, reason = evaluate_hook_policy(root, event.to_dict())
    append_event(
        agent_dir,
        run_id,
        f"hook:{args.app}",
        {
            "allowed": allowed,
            "reason": reason,
            "tool": event.tool_name,
            "agent": event.agent_name,
            "is_write": event.is_write,
            "target_paths": event.target_paths,
            "command": event.command,
        },
    )
    if not allowed:
        sys.stderr.write(f"{reason}\n")
        return 2
    return 0


def _handle_skills(args: Any, root: Path, agent_dir: Path, *, as_json: bool) -> int:
    if args.skills_command == "switch":
        result = switch_skills_for_task(args.task, args.agent, default_skill_dirs(root))
        emit("skills", True, result, as_json=as_json)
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
        matches = find_skills(args.query, default_skill_dirs(root), limit=args.limit)
        emit("skills", True, {"matches": matches}, as_json=as_json)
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
        eps = replay_relevant_episodes(agent_dir, args.task)
        emit("memory", True, {"episodes": eps}, as_json=as_json)
        return 0
    return 0


def _handle_eval(args: Any, root: Path, agent_dir: Path, *, as_json: bool) -> int:
    if args.eval_command == "replay":
        run_id = read_json(agent_dir / "state.json", {}).get("active_run_id", "default")
        ev_path = (
            Path(args.events)
            if args.events
            else (agent_dir / "runs" / run_id / "events.jsonl")
        )
        res = replay_events_eval(root, ev_path)
        emit(
            "eval",
            res["ok"],
            res,
            None if res["ok"] else "Replay mismatch detected",
            as_json=as_json,
        )
        return 0 if res["ok"] else 1
    if args.eval_command == "fuzz":
        res = fuzz_security_invariants(seed=args.seed, iterations=args.iterations)
        emit(
            "eval",
            res["ok"],
            res,
            None if res["ok"] else "Fuzz invariant failed",
            as_json=as_json,
        )
        return 0 if res["ok"] else 1
    if args.eval_command == "bench":
        res = run_golden_bench()
        emit(
            "eval",
            res["ok"],
            res,
            None if res["ok"] else "Benchmark failed",
            as_json=as_json,
        )
        return 0 if res["ok"] else 1
    return 0


def _handle_slop(args: Any, root: Path, *, as_json: bool) -> int:
    targets = [
        Path(p) if Path(p).is_absolute() else (root / p) for p in (args.paths or [])
    ] or None
    if args.slop_command == "scan":
        findings = scan_ai_slop(root, paths=targets)
        emit(
            "slop",
            len(findings) == 0,
            {"count": len(findings), "findings": findings},
            None if not findings else f"Found {len(findings)} AI slop item(s)",
            as_json=as_json,
            next_action="Run `pilot slop clean` or fix remaining items"
            if findings
            else "Clean",
        )
        return 0 if not findings else 1
    if args.slop_command == "clean":
        scan_targets = targets or sorted({root / f["file"] for f in scan_ai_slop(root)})
        cleaned = [remove_ai_slop_in_file(p) for p in scan_targets if p.is_file()]
        remaining = scan_ai_slop(root, paths=targets)
        emit(
            "slop",
            True,
            {
                "cleaned_files": [c for c in cleaned if c["changed"]],
                "remaining_count": len(remaining),
            },
            as_json=as_json,
        )
        return 0
    return 0


def dispatch_secondary_command(
    args: Any, root: Path, agent_dir: Path, *, as_json: bool
) -> int | None:
    """Dispatch secondary CLI subcommands; return None if command is primary."""
    cmd = args.command
    if cmd == "install":
        res = _run_install(
            root,
            args.apps,
            no_global=args.no_global,
            fallback_generic=args.fallback_generic,
        )
        emit(
            "install",
            True,
            res,
            as_json=as_json,
            next_action="Run `pilot doctor` and `pilot setup --auto`",
        )
        return 0

    if cmd == "init":
        install_res = _run_install(
            root,
            args.apps,
            no_global=args.no_global,
            fallback_generic=args.fallback_generic,
        )
        setup_state = setup_auto(root, use_case=getattr(args, "use_case", None))
        emit(
            "init",
            True,
            {"install": install_res, "setup": setup_state},
            as_json=as_json,
            next_action="Run `pilot doctor` or `pilot status`",
        )
        return 0

    if cmd == "setup":
        if args.auto:
            state = setup_auto(root, use_case=args.use_case)
            emit(
                "setup",
                True,
                state,
                as_json=as_json,
                next_action="Run `pilot status` or `pilot doctor`",
            )
            return 0
        if args.accept:
            state = record_setup_choice(
                root,
                accepted=True,
                repo_type=args.repo_type,
                context_choice=args.context,
            )
            emit("setup", True, state, as_json=as_json)
            return 0
        if args.decline:
            emit(
                "setup",
                True,
                record_setup_choice(root, accepted=False),
                as_json=as_json,
            )
            return 0
        emit(
            "setup",
            True,
            dispatch_slash_command(root, "setup").get("data"),
            as_json=as_json,
        )
        return 0

    if cmd == "hook":
        return _handle_hook(args, root, agent_dir)
    if cmd == "cycle" and args.cycle_command == "new":
        state = start_new_cycle(agent_dir, args.version)
        auto_checkpoint(agent_dir, f"cycle:new:{args.version}", "Start Discover topics")
        emit("cycle", True, state)
        return 0
    if cmd == "writer":
        return handle_writer(
            agent_dir,
            args.writer_command,
            getattr(args, "agent", None),
            force=bool(getattr(args, "force", False)),
            as_json=as_json,
        )
    if cmd == "session":
        if args.session_command == "start":
            res = session_start(root, smoke_cmd=args.smoke)
            emit(
                "session",
                bool(res.get("ok")),
                res,
                None if res.get("ok") else "Smoke check failed",
            )
            return 0 if res.get("ok") else 1
        if args.session_command == "end":
            path = session_end(root, args.summary)
            emit("session", True, {"progress_path": str(path), "summary": args.summary})
            return 0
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
    if cmd == "eval":
        return _handle_eval(args, root, agent_dir, as_json=as_json)
    if cmd == "worktree":
        wt_fn = {
            "create": create_worktree_sandbox,
            "merge": merge_worktree_sandbox,
            "drop": drop_worktree_sandbox,
        }[args.wt_command]
        emit("worktree", True, wt_fn(root, args.name), as_json=as_json)
        return 0
    if cmd == "diff-preview":
        emit("diff-preview", True, build_intent_diff_preview(root), as_json=as_json)
        return 0
    if cmd == "compact":
        run_id = read_json(agent_dir / "state.json", {}).get("active_run_id", "default")
        ev_res = compact_jsonl(
            agent_dir / "runs" / run_id / "events.jsonl", keep=args.keep, rechain=True
        )
        ep_res = compact_jsonl(
            agent_dir / "memory" / "episodes.jsonl", keep=args.keep, rechain=False
        )
        emit("compact", True, {"events": ev_res, "episodes": ep_res}, as_json=as_json)
        return 0
    if cmd == "vault" and args.vault_command == "status":
        vdir = agent_dir / "vault" / "claude-red"
        emit(
            "vault",
            True,
            {"vault_exists": vdir.is_dir(), "path": str(vdir), "allowed_agent": "mike"},
            as_json=as_json,
        )
        return 0
    if cmd == "slop":
        return _handle_slop(args, root, as_json=as_json)
    if cmd == "expert" and args.expert_command == "refresh":
        p = refresh_domain_expert(
            agent_dir / "experts" / args.domain, new_sources=args.sources
        )
        emit("expert", True, {"path": str(p)}, as_json=as_json)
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
    if cmd == "team":
        if args.team_command == "brief":
            brief = build_handoff_brief(
                args.agent,
                objective=args.objective,
                output_format=args.output_format,
                project_root=root,
                skill_dirs=default_skill_dirs(root),
            )
            emit("team", True, brief)
            return 0
        if args.team_command == "guard":
            recent = [item.strip() for item in args.recent.split(",") if item.strip()]
            guard = check_agent_guard(
                args.agent,
                step_count=args.step,
                action=args.action,
                recent_actions=recent,
            )
            emit("team", True, guard)
            return 0
    return None
