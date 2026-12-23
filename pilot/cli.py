"""Pilot Core CLI (`pilot <command> --json`)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from pilot.adapters import get_adapter
from pilot.checkpoint import read_latest_checkpoint, write_checkpoint
from pilot.git_ops import create_rollback_point, rollback_run
from pilot.installer import (
    detect_apps,
    detect_node,
    detect_python_command,
    install_apps,
    uninstall_apps,
)
from pilot.security import evaluate_hook_policy
from pilot.state_machine import (
    generate_rules_report,
    record_user_approval,
    transition_phase,
)
from pilot.storage import append_event, read_json
from pilot.verifier import run_verifier


def _emit(command: str, ok: bool, data: Any = None, error: str | None = None) -> None:
    print(json.dumps({"ok": ok, "command": command, "data": data, "error": error}))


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
    p_inst.add_argument("--json", action="store_true")

    p_uninst = sub.add_parser("uninstall")
    p_uninst.add_argument("--json", action="store_true")

    p_hook = sub.add_parser("hook")
    p_hook.add_argument("--app", required=True)
    p_hook.add_argument("--post", action="store_true")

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
            _emit("phase", True, state)
            return 0

        if args.command == "approve":
            entry = record_user_approval(agent_dir, args.doc)
            _emit("approve", True, {"doc": args.doc, "approval": entry})
            return 0

        if args.command == "verify":
            res = run_verifier(root, feature_ids=args.features)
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
            _emit("install", True, install_apps(root, apps))
            return 0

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

    except Exception as exc:
        _emit(args.command, False, None, str(exc))
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
