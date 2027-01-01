"""Evaluation, security hook/vault, slop-detection, and team guard CLI handlers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pilot.agents import build_handoff_brief, check_agent_guard
from pilot.evals import (
    fuzz_security_invariants,
    replay_events_eval,
    run_golden_bench,
    run_mutation_eval,
)
from pilot.handlers import default_skill_dirs, emit
from pilot.handlers.hooks import _handle_hook
from pilot.handlers.writer import acquire_writer_lock
from pilot.slop import remove_ai_slop_in_file, scan_ai_slop
from pilot.storage import read_json
from pilot.verifier import _changed_files_for_slop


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
    if targets is None and not getattr(args, "all", False):
        changed = _changed_files_for_slop(root)
        if changed is not None:
            targets = changed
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
        scan_targets = (
            targets
            if targets is not None
            else sorted({root / f["file"] for f in scan_ai_slop(root)})
        )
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
            synced_skills: dict[str, Any] | None = None
            if getattr(args, "acquire", False):
                acq_data, err = acquire_writer_lock(agent_dir, str(args.agent or ""))
                if err:
                    emit("team", False, acq_data, err, as_json=as_json)
                    return 1
                synced_skills = acq_data.get("synced_skills")
            shared_files = [
                *(getattr(args, "files", None) or []),
                *(getattr(args, "file_list", None) or []),
            ] or None
            brief = build_handoff_brief(
                args.agent,
                objective=args.objective,
                output_format=args.output_format,
                shared_files=shared_files,
                project_root=root,
                skill_dirs=default_skill_dirs(root),
            )
            if synced_skills is not None:
                brief["single_writer_owner"] = args.agent
                brief["synced_skills"] = synced_skills
            emit("team", True, brief, as_json=as_json)
            return 0
        if args.team_command == "guard":
            recent = [item.strip() for item in args.recent.split(",") if item.strip()]
            guard = check_agent_guard(
                args.agent,
                step_count=args.step,
                action=args.action,
                recent_actions=recent,
            )
            emit("team", True, guard, as_json=as_json)
            return 0
    return None
