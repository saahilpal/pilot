"""Pilot Core CLI (`pilot <command> --json`)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from pilot.adapters import get_adapter
from pilot.agents import build_handoff_brief, check_agent_guard
from pilot.checkpoint import read_latest_checkpoint, write_checkpoint
from pilot.commands import dispatch_slash_command
from pilot.docs_engine import check_doc_drift, generate_handover
from pilot.git_ops import create_rollback_point, rollback_run
from pilot.installer import (
    detect_apps,
    detect_node,
    detect_python_command,
    install_apps,
    uninstall_apps,
)
from pilot.security import evaluate_hook_policy
from pilot.session import session_end, session_start
from pilot.skills import switch_skills_for_task
from pilot.state_machine import (
    generate_rules_report,
    record_user_approval,
    start_new_cycle,
    transition_phase,
)
from pilot.storage import append_event, project_lock, read_json, write_json_atomic
from pilot.verifier import run_verifier


def _emit(command: str, ok: bool, data: Any = None, error: str | None = None) -> None:
    print(json.dumps({"ok": ok, "command": command, "data": data, "error": error}))


def _default_skill_dirs(root: Path) -> list[Path]:
    """Return standard project and global skill directories."""
    return [
        root / ".agents" / "skills",
        root / "skills",
        Path.home() / ".agent" / "skills",
    ]


def _auto_checkpoint(
    agent_dir: Path,
    step: str,
    next_action: str,
    active_agent: str = "main",
) -> None:
    run_id = read_json(agent_dir / "state.json", {}).get("active_run_id") or "default"
    write_checkpoint(
        agent_dir,
        run_id,
        step=step,
        next_action=next_action,
        active_agent=active_agent,
    )


def _handle_writer(agent_dir: Path, writer_cmd: str, agent: str | None) -> int:
    if writer_cmd == "status":
        state = read_json(agent_dir / "state.json", {})
        _emit("writer", True, {"action": "status", "single_writer_owner": state.get("single_writer_owner")})
        return 0

    with project_lock(agent_dir):
        state = read_json(agent_dir / "state.json", {})
        owner = state.get("single_writer_owner")
        if writer_cmd == "acquire":
            if owner is not None and owner != agent:
                _emit(
                    "writer",
                    False,
                    {"single_writer_owner": owner},
                    f"Single-writer lock already held by '{owner}'",
                )
                return 1
            state["single_writer_owner"] = agent
            write_json_atomic(agent_dir / "state.json", state)
        elif writer_cmd == "release":
            if owner is not None and owner != agent:
                _emit(
                    "writer",
                    False,
                    {"single_writer_owner": owner},
                    f"Single-writer lock held by '{owner}', not '{agent}'",
                )
                return 1
            state["single_writer_owner"] = None
            write_json_atomic(agent_dir / "state.json", state)

    if writer_cmd == "acquire":
        _auto_checkpoint(agent_dir, f"writer:acquire:{agent}", f"Implement as {agent}", active_agent=str(agent))
        _emit("writer", True, {"action": "acquire", "single_writer_owner": agent})
    else:
        _auto_checkpoint(agent_dir, f"writer:release:{agent}", "Assign next writer or verify")
        _emit("writer", True, {"action": "release", "single_writer_owner": None})
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pilot")
    parser.add_argument("--root", default=".", help="Project root directory")
    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status")
    p_status.add_argument("--json", action="store_true")

    p_phase = sub.add_parser("phase")
    p_phase.add_argument("target")
    p_phase.add_argument("--signoff", action="store_true")
    p_phase.add_argument("--json", action="store_true")

    p_approve = sub.add_parser("approve")
    p_approve.add_argument("doc")
    p_approve.add_argument("--json", action="store_true")

    p_verify = sub.add_parser("verify")
    p_verify.add_argument("--feature", action="append", dest="features")
    p_verify.add_argument("--json", action="store_true")

    p_ckpt = sub.add_parser("checkpoint")
    p_ckpt.add_argument("--run-id", required=True)
    p_ckpt.add_argument("--step", required=True)
    p_ckpt.add_argument("--next", required=True, dest="next_action")
    p_ckpt.add_argument("--json", action="store_true")

    p_rb = sub.add_parser("rollback")
    p_rb.add_argument("--run-id", required=True)
    p_rb.add_argument("--create", action="store_true")
    p_rb.add_argument("--json", action="store_true")

    p_rules = sub.add_parser("rules-report")
    p_rules.add_argument("--json", action="store_true")

    p_inst = sub.add_parser("install")
    p_inst.add_argument("--app", action="append", dest="apps")
    p_inst.add_argument("--no-global", action="store_true")
    p_inst.add_argument("--json", action="store_true")

    p_cmd = sub.add_parser("cmd")
    p_cmd.add_argument("name")
    p_cmd.add_argument("--json", action="store_true")

    p_uninst = sub.add_parser("uninstall")
    p_uninst.add_argument("--json", action="store_true")

    p_hook = sub.add_parser("hook")
    p_hook.add_argument("--app", required=True)
    p_hook.add_argument("--post", action="store_true")

    p_cycle = sub.add_parser("cycle")
    cycle_sub = p_cycle.add_subparsers(dest="cycle_command", required=True)
    p_cycle_new = cycle_sub.add_parser("new")
    p_cycle_new.add_argument("version")
    p_cycle_new.add_argument("--json", action="store_true")

    p_writer = sub.add_parser("writer")
    writer_sub = p_writer.add_subparsers(dest="writer_command", required=True)
    p_writer_acq = writer_sub.add_parser("acquire")
    p_writer_acq.add_argument("agent")
    p_writer_acq.add_argument("--json", action="store_true")
    p_writer_rel = writer_sub.add_parser("release")
    p_writer_rel.add_argument("agent")
    p_writer_rel.add_argument("--json", action="store_true")
    p_writer_status = writer_sub.add_parser("status")
    p_writer_status.add_argument("--json", action="store_true")

    p_session = sub.add_parser("session")
    session_sub = p_session.add_subparsers(dest="session_command", required=True)
    p_sess_start = session_sub.add_parser("start")
    p_sess_start.add_argument("--smoke", default=None)
    p_sess_start.add_argument("--json", action="store_true")
    p_sess_end = session_sub.add_parser("end")
    p_sess_end.add_argument("--summary", required=True)
    p_sess_end.add_argument("--json", action="store_true")

    p_docs = sub.add_parser("docs")
    docs_sub = p_docs.add_subparsers(dest="docs_command", required=True)
    p_docs_handover = docs_sub.add_parser("handover")
    p_docs_handover.add_argument("--json", action="store_true")
    p_docs_drift = docs_sub.add_parser("check-drift")
    p_docs_drift.add_argument("--json", action="store_true")

    p_skills = sub.add_parser("skills")
    skills_sub = p_skills.add_subparsers(dest="skills_command", required=True)
    p_skills_switch = skills_sub.add_parser("switch")
    p_skills_switch.add_argument("--agent", required=True)
    p_skills_switch.add_argument("--task", required=True)
    p_skills_switch.add_argument("--json", action="store_true")

    p_team = sub.add_parser("team")
    team_sub = p_team.add_subparsers(dest="team_command", required=True)
    p_team_brief = team_sub.add_parser("brief")
    p_team_brief.add_argument("--agent", required=True)
    p_team_brief.add_argument("--objective", required=True)
    p_team_brief.add_argument("--output-format", default="Summary")
    p_team_brief.add_argument("--json", action="store_true")
    p_team_guard = team_sub.add_parser("guard")
    p_team_guard.add_argument("--agent", required=True)
    p_team_guard.add_argument("--step", required=True, type=int)
    p_team_guard.add_argument("--action", required=True)
    p_team_guard.add_argument("--recent", default="")
    p_team_guard.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    agent_dir = root / ".agent"

    try:
        if args.command == "status":
            state = read_json(agent_dir / "state.json", {})
            ckpt = read_latest_checkpoint(agent_dir)
            _emit("status", True, {"state": state, "checkpoint": ckpt, "detected_apps": detect_apps(project_root=root), "python_cmd": detect_python_command(), "node": detect_node()})
            return 0

        if args.command == "phase":
            state = transition_phase(agent_dir, args.target, user_signoff=args.signoff)
            _auto_checkpoint(agent_dir, f"phase:{args.target}", f"Continue in {args.target}")
            _emit("phase", True, state)
            return 0

        if args.command == "approve":
            entry = record_user_approval(agent_dir, args.doc)
            _auto_checkpoint(agent_dir, f"approve:{args.doc}", "Check remaining approvals or transition to Build")
            _emit("approve", True, {"doc": args.doc, "approval": entry})
            return 0

        if args.command == "verify":
            res = run_verifier(root, feature_ids=args.features)
            _auto_checkpoint(
                agent_dir,
                f"verify:{res['status']}",
                "Transition to Ship" if res["ok"] else "Fix failing checks",
            )
            _emit("verify", res["ok"], res, None if res["ok"] else "Verification failed")
            return 0 if res["ok"] else 1

        if args.command == "checkpoint":
            ckpt = write_checkpoint(agent_dir, args.run_id, step=args.step, next_action=args.next_action)
            _emit("checkpoint", True, ckpt)
            return 0

        if args.command == "rollback":
            data = create_rollback_point(root, args.run_id) if args.create else rollback_run(root, args.run_id)
            _emit("rollback", True, data)
            return 0

        if args.command == "rules-report":
            _emit("rules-report", True, generate_rules_report(agent_dir))
            return 0

        if args.command == "install":
            apps = args.apps or detect_apps(project_root=root)
            gdir = None if args.no_global else (Path.home() / ".agent")
            _emit("install", True, install_apps(root, apps, global_dir=gdir))
            return 0

        if args.command == "cmd":
            res = dispatch_slash_command(root, args.name)
            _emit("cmd", bool(res.get("ok")), res.get("data"), res.get("error"))
            return 0 if res.get("ok") else 1

        if args.command == "uninstall":
            _emit("uninstall", True, uninstall_apps(root))
            return 0

        if args.command == "hook":
            raw = sys.stdin.read().strip()
            payload = json.loads(raw) if raw else {}
            event = get_adapter(args.app).normalize_hook(payload)
            allowed, reason = evaluate_hook_policy(root, event.to_dict())
            run_id = read_json(agent_dir / "state.json", {}).get("active_run_id", "default")
            append_event(agent_dir, run_id, f"hook:{args.app}", {"allowed": allowed, "reason": reason, "tool": event.tool_name, "agent": event.agent_name})
            if not allowed:
                print(reason, file=sys.stderr)
                return 2
            return 0

        if args.command == "cycle":
            if args.cycle_command == "new":
                state = start_new_cycle(agent_dir, args.version)
                _auto_checkpoint(agent_dir, f"cycle:new:{args.version}", "Start Discover topics")
                _emit("cycle", True, state)
                return 0

        if args.command == "writer":
            return _handle_writer(
                agent_dir,
                args.writer_command,
                getattr(args, "agent", None),
            )

        if args.command == "session":
            if args.session_command == "start":
                res = session_start(root, smoke_cmd=args.smoke)
                _emit("session", bool(res.get("ok")), res, None if res.get("ok") else "Smoke check failed")
                return 0 if res.get("ok") else 1
            if args.session_command == "end":
                path = session_end(root, args.summary)
                _emit("session", True, {"progress_path": str(path), "summary": args.summary})
                return 0

        if args.command == "docs":
            if args.docs_command == "handover":
                path = generate_handover(agent_dir)
                _emit("docs", True, {"action": "handover", "path": str(path)})
                return 0
            if args.docs_command == "check-drift":
                warnings = check_doc_drift(root)
                _emit(
                    "docs",
                    True,
                    {
                        "action": "check-drift",
                        "warnings": warnings,
                        "has_drift": bool(warnings),
                    },
                )
                return 0

        if args.command == "skills":
            if args.skills_command == "switch":
                result = switch_skills_for_task(
                    args.task,
                    args.agent,
                    _default_skill_dirs(root),
                )
                _emit("skills", True, result)
                return 0

        if args.command == "team":
            if args.team_command == "brief":
                brief = build_handoff_brief(
                    args.agent,
                    objective=args.objective,
                    output_format=args.output_format,
                    project_root=root,
                    skill_dirs=_default_skill_dirs(root),
                )
                _emit("team", True, brief)
                return 0
            if args.team_command == "guard":
                recent = [item.strip() for item in args.recent.split(",") if item.strip()]
                guard = check_agent_guard(
                    args.agent,
                    step_count=args.step,
                    action=args.action,
                    recent_actions=recent,
                )
                _emit("team", True, guard)
                return 0

    except Exception as exc:
        _emit(args.command, False, None, str(exc))
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
