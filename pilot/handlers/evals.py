"""Evaluation, security hook/vault, slop-detection, and team guard CLI handlers."""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

from pilot.adapters import get_adapter
from pilot.agents import build_handoff_brief, check_agent_guard
from pilot.evals import (
    fuzz_security_invariants,
    replay_events_eval,
    run_golden_bench,
    run_mutation_eval,
)
from pilot.handlers import default_skill_dirs, emit
from pilot.security import evaluate_hook_policy, run_post_tool_sensors
from pilot.session import build_prompt_context
from pilot.slop import remove_ai_slop_in_file, scan_ai_slop
from pilot.state_machine import REQUIRED_DOCS, record_user_approval
from pilot.storage import append_event, read_json


def _handle_hook(args: Any, root: Path, agent_dir: Path) -> int:
    if getattr(args, "session_start", False):
        sys.stdout.write(
            json.dumps({"additionalContext": build_prompt_context(root, "")}) + "\n"
        )
        return 0
    raw = sys.stdin.read().strip()
    payload = json.loads(raw) if raw else {}
    if args.user_prompt or payload.get("hook_event_name") == "UserPromptSubmit":
        low = str(payload.get("prompt") or "").lower()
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
                run_id = read_json(agent_dir / "state.json", {}).get(
                    "active_run_id", "default"
                )
                append_event(
                    agent_dir, run_id, "user_prompt:approve", {"docs": approved}
                )
        ctx = build_prompt_context(root, str(payload.get("prompt") or ""))
        if ctx:
            sys.stdout.write(
                json.dumps(
                    {
                        "hookSpecificOutput": {
                            "hookEventName": "UserPromptSubmit",
                            "additionalContext": ctx,
                        }
                    }
                )
                + "\n"
            )
        return 0
    event = get_adapter(args.app).normalize_hook(payload)
    if str(event.agent_name or "").strip().lower() == "user":
        event = replace(event, agent_name="main")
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
    if args.eval_command == "mutate":
        res = run_mutation_eval(
            root, target_rel=args.target, max_mutants=args.max_mutants
        )
        emit(
            "eval",
            res["ok"],
            res,
            None if res["ok"] else f"{res['survived']} mutant(s) survived",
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


def dispatch_evals_command(
    args: Any, root: Path, agent_dir: Path, *, as_json: bool
) -> int | None:
    """Dispatch evaluation, hook, vault, slop, and team commands."""
    cmd = args.command
    if cmd == "hook":
        return _handle_hook(args, root, agent_dir)
    if cmd == "eval":
        return _handle_eval(args, root, agent_dir, as_json=as_json)
    if cmd == "slop":
        return _handle_slop(args, root, as_json=as_json)
    if cmd == "vault" and args.vault_command == "status":
        vdir = agent_dir / "vault" / "claude-red"
        emit(
            "vault",
            True,
            {"vault_exists": vdir.is_dir(), "path": str(vdir), "allowed_agent": "mike"},
            as_json=as_json,
        )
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
