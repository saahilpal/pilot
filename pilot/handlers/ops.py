"""Operations, lifecycle, and host-integration CLI handlers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pilot import git_ops, session
from pilot.commands import dispatch_slash_command
from pilot.handlers import auto_checkpoint, emit
from pilot.installer import detect_apps, install_apps
from pilot.sandbox import handle_sandbox_command
from pilot.state_machine import start_new_cycle
from pilot.storage import compact_jsonl, project_lock, read_json, write_json_atomic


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


def _run_install(
    root: Path, apps_arg: list[str] | None, *, no_global: bool, fallback_generic: bool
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


def dispatch_ops_command(
    args: Any, root: Path, agent_dir: Path, *, as_json: bool
) -> int | None:
    """Dispatch operations, lifecycle, and host-integration commands."""
    cmd = args.command
    if cmd == "install":
        res = _run_install(
            root,
            args.apps,
            no_global=args.no_global,
            fallback_generic=args.fallback_generic,
        )
        res["welcome_guide"] = session.WELCOME_GUIDE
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
            fallback_generic=True,
        )
        setup_state = session.setup_auto(
            root,
            use_case=getattr(args, "use_case", None),
            profile=getattr(args, "profile", "core"),
        )
        emit(
            "init",
            True,
            {
                "install": install_res,
                "setup": setup_state,
                "welcome_guide": session.WELCOME_GUIDE,
            },
            as_json=as_json,
            next_action="Run `pilot doctor` or `pilot status`",
        )
        return 0
    if cmd == "sandbox":
        return handle_sandbox_command(
            root,
            args.cmd,
            allow_network=bool(args.allow_network),
            require_sandbox=bool(getattr(args, "require_sandbox", False)),
            as_json=as_json,
        )
    if cmd == "setup":
        if args.auto:
            emit(
                "setup",
                True,
                session.setup_auto(root, use_case=args.use_case),
                as_json=as_json,
                next_action="Run `pilot status` or `pilot doctor`",
            )
            return 0
        if args.accept:
            emit(
                "setup",
                True,
                session.record_setup_choice(
                    root,
                    accepted=True,
                    repo_type=args.repo_type,
                    context_choice=args.context,
                ),
                as_json=as_json,
            )
            return 0
        if args.decline:
            emit(
                "setup",
                True,
                session.record_setup_choice(root, accepted=False),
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
            res = session.session_start(root, smoke_cmd=args.smoke)
            emit(
                "session",
                bool(res.get("ok")),
                res,
                None if res.get("ok") else "Smoke check failed",
            )
            return 0 if res.get("ok") else 1
        if args.session_command == "end":
            path = session.session_end(root, args.summary)
            emit("session", True, {"progress_path": str(path), "summary": args.summary})
            return 0
    if cmd == "worktree":
        wt_fn = {
            "create": git_ops.create_worktree_sandbox,
            "merge": git_ops.merge_worktree_sandbox,
            "drop": git_ops.drop_worktree_sandbox,
        }[args.wt_command]
        emit("worktree", True, wt_fn(root, args.name), as_json=as_json)
        return 0
    if cmd == "diff-preview":
        prev = git_ops.build_intent_diff_preview(root)
        emit("diff-preview", True, prev, as_json=as_json)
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
    return None
