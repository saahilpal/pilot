"""Pilot Core CLI (`pilot <command> --json`)."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any

from pilot.adapters import get_adapter
from pilot.agents import build_handoff_brief, check_agent_guard
from pilot.checkpoint import read_latest_checkpoint, write_checkpoint
from pilot.commands import dispatch_slash_command
from pilot.docs_engine import check_doc_drift, generate_handover
from pilot.evals import fuzz_security_invariants, replay_events_eval, run_golden_bench
from pilot.expert import refresh_domain_expert
from pilot.git_ops import (
    build_intent_diff_preview,
    create_rollback_point,
    create_worktree_sandbox,
    drop_worktree_sandbox,
    merge_worktree_sandbox,
    rollback_run,
)
from pilot.installer import (
    detect_apps,
    detect_node,
    detect_python_command,
    install_apps,
    uninstall_apps,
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
    generate_rules_report,
    record_user_approval,
    start_new_cycle,
    transition_phase,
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
from pilot.verifier import run_verifier


def _emit(
    command: str,
    ok: bool,
    data: Any = None,
    error: str | None = None,
    *,
    as_json: bool = True,
    next_action: str | None = None,
) -> None:
    if as_json:
        print(json.dumps({"ok": ok, "command": command, "data": data, "error": error}))
        return
    status_label = "OK" if ok else "ERROR"
    print(f"[pilot {command}] {status_label}")
    if error:
        print(f"  error: {error}")
        print("  fix_hint: Run `pilot doctor` or `pilot rules-report` to inspect blockers.")
    if isinstance(data, dict):
        for k, v in data.items():
            if isinstance(v, (dict, list)):
                print(f"  {k}: {json.dumps(v)}")
            else:
                print(f"  {k}: {v}")
    elif data is not None:
        print(f"  {data}")
    if next_action:
        print(f"  next_action: {next_action}")


def _default_skill_dirs(root: Path) -> list[Path]:
    """Return standard project, global, and bundled Pilot skill directories."""
    return [
        root / ".agents" / "skills",
        root / "skills",
        Path.home() / ".agent" / "skills",
        Path(__file__).resolve().parent / "data" / "skills",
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


def _handle_writer(
    agent_dir: Path,
    writer_cmd: str,
    agent: str | None,
    *,
    force: bool = False,
    as_json: bool = True,
) -> int:
    if writer_cmd == "status":
        state = read_json(agent_dir / "state.json", {})
        _emit(
            "writer",
            True,
            {"action": "status", "single_writer_owner": state.get("single_writer_owner")},
            as_json=as_json,
        )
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
                    as_json=as_json,
                )
                return 1
            state["single_writer_owner"] = agent
            write_json_atomic(agent_dir / "state.json", state)
        elif writer_cmd == "release":
            if owner is not None and owner != agent and not force:
                _emit(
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
        _auto_checkpoint(agent_dir, f"writer:acquire:{agent}", f"Implement as {agent}", active_agent=str(agent))
        _emit("writer", True, {"action": "acquire", "single_writer_owner": agent}, as_json=as_json)
    else:
        _auto_checkpoint(agent_dir, f"writer:release:{agent}", "Assign next writer or verify")
        _emit("writer", True, {"action": "release", "single_writer_owner": None}, as_json=as_json)
    return 0


def _run_doctor(root: Path) -> dict[str, Any]:
    """Run environment, integrity, and host-enforcement diagnostics."""
    agent_dir = root / ".agent"
    py_cmd = detect_python_command()
    seal_ok, seal_errors = verify_state_integrity(agent_dir)
    run_id = read_json(agent_dir / "state.json", {}).get("active_run_id", "default")
    chain_ok, chain_errors = verify_event_chain(agent_dir / "runs" / run_id / "events.jsonl")
    apps = detect_apps(project_root=root)

    def _has_pilot_hook(path: Path) -> bool:
        return path.is_file() and "pilot.cli hook" in path.read_text(encoding="utf-8", errors="replace")

    installed_hooks = {
        "claude": _has_pilot_hook(root / ".claude" / "settings.json"),
        "codex": _has_pilot_hook(root / ".codex" / "config.toml") or _has_pilot_hook(root / ".codex" / "hooks.json"),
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pilot")
    parser.add_argument("--root", default=".", help="Project root directory")
    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="Show current phase, checkpoint, and detected apps")
    p_status.add_argument("--json", action="store_true")

    p_doctor = sub.add_parser("doctor", help="Diagnose Python, PATH, git, node, seal, and host enforcement")
    p_doctor.add_argument("--json", action="store_true")

    p_phase = sub.add_parser("phase", help="Advance phase if gate checks pass")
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

    p_inst = sub.add_parser("install", help="Install native hooks and configs for host apps")
    p_inst.add_argument("--app", action="append", dest="apps")
    p_inst.add_argument("--no-global", action="store_true")
    p_inst.add_argument("--fallback-generic", action="store_true")
    p_inst.add_argument("--json", action="store_true")

    p_cmd = sub.add_parser("cmd")
    p_cmd.add_argument("name")
    p_cmd.add_argument("--json", action="store_true")

    p_uninst = sub.add_parser("uninstall")
    p_uninst.add_argument("--json", action="store_true")

    p_hook = sub.add_parser("hook")
    p_hook.add_argument("--app", required=True)
    p_hook.add_argument("--post", action="store_true")
    p_hook.add_argument("--user-prompt", action="store_true")

    p_setup = sub.add_parser("setup", help="Sara onboarding setup")
    p_setup.add_argument("--accept", action="store_true")
    p_setup.add_argument("--decline", action="store_true")
    p_setup.add_argument("--auto", action="store_true")
    p_setup.add_argument("--use-case", choices=["existing-repo", "new-repo", "security-audit", "quick-fix"], default=None)
    p_setup.add_argument("--repo-type", choices=["existing", "new"], default=None)
    p_setup.add_argument("--context", choices=["a", "b", "c"], default=None)
    p_setup.add_argument("--json", action="store_true")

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
    p_writer_rel.add_argument("--force", action="store_true")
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

    p_skills = sub.add_parser("skills", help="Manage and switch skills")
    skills_sub = p_skills.add_subparsers(dest="skills_command", required=True)
    p_skills_switch = skills_sub.add_parser("switch")
    p_skills_switch.add_argument("--agent", required=True)
    p_skills_switch.add_argument("--task", required=True)
    p_skills_switch.add_argument("--json", action="store_true")
    p_skills_list = skills_sub.add_parser("list")
    p_skills_list.add_argument("--json", action="store_true")
    p_skills_scan = skills_sub.add_parser("scan")
    p_skills_scan.add_argument("path")
    p_skills_scan.add_argument("--json", action="store_true")
    p_skills_screen = skills_sub.add_parser("screen")
    p_skills_screen.add_argument("--stars", type=int, required=True)
    p_skills_screen.add_argument("--days", type=int, required=True)
    p_skills_screen.add_argument("--license", required=True)
    p_skills_screen.add_argument("--json", action="store_true")
    p_skills_install = skills_sub.add_parser("install")
    p_skills_install.add_argument("name")
    p_skills_install.add_argument("--source", required=True)
    p_skills_install.add_argument("--repo", required=True)
    p_skills_install.add_argument("--commit", required=True)
    p_skills_install.add_argument("--json", action="store_true")
    p_skills_rb = skills_sub.add_parser("rollback")
    p_skills_rb.add_argument("name")
    p_skills_rb.add_argument("--json", action="store_true")
    p_skills_find = skills_sub.add_parser("find")
    p_skills_find.add_argument("--query", required=True)
    p_skills_find.add_argument("--limit", type=int, default=3)
    p_skills_find.add_argument("--json", action="store_true")

    p_kickoff = sub.add_parser("kickoff", help="Kickoff topics and decisions")
    kickoff_sub = p_kickoff.add_subparsers(dest="kickoff_command", required=True)
    p_ko_topics = kickoff_sub.add_parser("topics")
    p_ko_topics.add_argument("--json", action="store_true")
    p_ko_extra = kickoff_sub.add_parser("approve-extra")
    p_ko_extra.add_argument("topics", nargs="*")
    p_ko_extra.add_argument("--json", action="store_true")
    p_ko_dec = kickoff_sub.add_parser("decide")
    p_ko_dec.add_argument("--topic", required=True)
    p_ko_dec.add_argument("--choice", required=True)
    p_ko_dec.add_argument("--reason", required=True)
    p_ko_dec.add_argument("--json", action="store_true")

    p_memory = sub.add_parser("memory", help="Read/write project, shared, and agent memory")
    mem_sub = p_memory.add_subparsers(dest="memory_command", required=True)
    p_mem_read = mem_sub.add_parser("read")
    p_mem_read.add_argument("--json", action="store_true")
    p_mem_write = mem_sub.add_parser("write")
    p_mem_write.add_argument("--scope", required=True, choices=["shared", "private", "global"])
    p_mem_write.add_argument("--owner", default="main")
    p_mem_write.add_argument("--key", required=True)
    p_mem_write.add_argument("--value", required=True)
    p_mem_write.add_argument("--json", action="store_true")
    p_mem_pref = mem_sub.add_parser("prefer")
    p_mem_pref.add_argument("--topic", required=True)
    p_mem_pref.add_argument("--choice", required=True)
    p_mem_pref.add_argument("--json", action="store_true")
    p_mem_ep = mem_sub.add_parser("episode")
    p_mem_ep.add_argument("--task", required=True)
    p_mem_ep.add_argument("--error", required=True)
    p_mem_ep.add_argument("--cause", required=True)
    p_mem_ep.add_argument("--fix", required=True)
    p_mem_ep.add_argument("--verified", action="store_true")
    p_mem_ep.add_argument("--json", action="store_true")
    p_mem_rep = mem_sub.add_parser("replay")
    p_mem_rep.add_argument("--task", required=True)
    p_mem_rep.add_argument("--json", action="store_true")

    p_eval = sub.add_parser("eval", help="Deterministic trajectory replay and security fuzzing")
    eval_sub = p_eval.add_subparsers(dest="eval_command", required=True)
    p_eval_replay = eval_sub.add_parser("replay")
    p_eval_replay.add_argument("--events", default=None)
    p_eval_replay.add_argument("--json", action="store_true")
    p_eval_fuzz = eval_sub.add_parser("fuzz")
    p_eval_fuzz.add_argument("--seed", type=int, default=42)
    p_eval_fuzz.add_argument("--iterations", type=int, default=200)
    p_eval_fuzz.add_argument("--json", action="store_true")
    p_eval_bench = eval_sub.add_parser("bench")
    p_eval_bench.add_argument("--json", action="store_true")

    p_wt = sub.add_parser("worktree", help="Manage isolated git worktree sandboxes")
    wt_sub = p_wt.add_subparsers(dest="wt_command", required=True)
    for act in ("create", "merge", "drop"):
        p_w = wt_sub.add_parser(act)
        p_w.add_argument("name")
        p_w.add_argument("--json", action="store_true")

    p_diff = sub.add_parser("diff-preview", help="Show intent-clustered diff summary")
    p_diff.add_argument("--json", action="store_true")

    p_compact = sub.add_parser("compact", help="Compact events.jsonl and episodes.jsonl logs")
    p_compact.add_argument("--keep", type=int, default=50)
    p_compact.add_argument("--json", action="store_true")

    p_vault = sub.add_parser("vault", help="Inspect Mike's isolated red-team vault")
    vault_sub = p_vault.add_subparsers(dest="vault_command", required=True)
    p_vault_status = vault_sub.add_parser("status")
    p_vault_status.add_argument("--json", action="store_true")

    p_slop = sub.add_parser("slop", help="Scan and clean AI slop across the project")
    slop_sub = p_slop.add_subparsers(dest="slop_command", required=True)
    p_slop_scan = slop_sub.add_parser("scan")
    p_slop_scan.add_argument("--path", action="append", dest="paths")
    p_slop_scan.add_argument("--json", action="store_true")
    p_slop_clean = slop_sub.add_parser("clean")
    p_slop_clean.add_argument("--path", action="append", dest="paths")
    p_slop_clean.add_argument("--json", action="store_true")

    p_expert = sub.add_parser("expert", help="Write or refresh domain expert")
    exp_sub = p_expert.add_subparsers(dest="expert_command", required=True)
    p_exp_ref = exp_sub.add_parser("refresh")
    p_exp_ref.add_argument("--domain", required=True)
    p_exp_ref.add_argument("--source", action="append", dest="sources")
    p_exp_ref.add_argument("--json", action="store_true")

    p_retro = sub.add_parser("retro", help="Post-cycle retro checklist and lessons")
    retro_sub = p_retro.add_subparsers(dest="retro_command", required=True)
    p_retro_list = retro_sub.add_parser("checklist")
    p_retro_list.add_argument("items", nargs="+")
    p_retro_list.add_argument("--json", action="store_true")
    p_retro_save = retro_sub.add_parser("save")
    p_retro_save.add_argument("--project", required=True)
    p_retro_save.add_argument("--items", nargs="+", required=True)
    p_retro_save.add_argument("--json", action="store_true")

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
    as_json = bool(getattr(args, "json", False))
    root = Path(args.root).resolve()
    agent_dir = root / ".agent"

    try:
        if args.command == "status":
            state = read_json(agent_dir / "state.json", {})
            ckpt = read_latest_checkpoint(agent_dir)
            phase_hint = ckpt.get("next_action") if isinstance(ckpt, dict) else "Run `pilot doctor` or `pilot setup --auto`"
            _emit(
                "status",
                True,
                {"state": state, "checkpoint": ckpt, "detected_apps": detect_apps(project_root=root), "python_cmd": detect_python_command(), "node": detect_node()},
                as_json=as_json,
                next_action=str(phase_hint or "Run `pilot doctor`"),
            )
            return 0

        if args.command == "doctor":
            data = _run_doctor(root)
            _emit("doctor", bool(data["python_ok"] and data["seal_ok"]), data, as_json=as_json)
            return 0 if (data["python_ok"] and data["seal_ok"]) else 1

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
            if not apps and args.fallback_generic:
                apps = ["generic"]
            gdir = None if args.no_global else (Path.home() / ".agent")
            res = install_apps(root, apps, global_dir=gdir)
            if not apps:
                res["warning"] = "No supported host apps detected; use --app or --fallback-generic."
            _emit(
                "install",
                True,
                res,
                as_json=as_json,
                next_action="Run `pilot doctor` and `pilot setup --auto`",
            )
            return 0

        if args.command == "cmd":
            res = dispatch_slash_command(root, args.name)
            _emit("cmd", bool(res.get("ok")), res.get("data"), res.get("error"), as_json=as_json)
            return 0 if res.get("ok") else 1

        if args.command == "uninstall":
            _emit("uninstall", True, uninstall_apps(root), as_json=as_json)
            return 0

        if args.command == "setup":
            if args.auto:
                state = setup_auto(root, use_case=args.use_case)
                _emit("setup", True, state, as_json=as_json, next_action="Run `pilot status` or `pilot doctor`")
                return 0
            if args.accept:
                state = record_setup_choice(
                    root,
                    accepted=True,
                    repo_type=args.repo_type,
                    context_choice=args.context,
                )
                _emit("setup", True, state, as_json=as_json)
                return 0
            if args.decline:
                state = record_setup_choice(root, accepted=False)
                _emit("setup", True, state, as_json=as_json)
                return 0
            res = dispatch_slash_command(root, "setup")
            _emit("setup", True, res.get("data"), as_json=as_json)
            return 0

        if args.command == "hook":
            raw = sys.stdin.read().strip()
            payload = json.loads(raw) if raw else {}
            if args.user_prompt or payload.get("hook_event_name") == "UserPromptSubmit":
                prompt_text = str(payload.get("prompt") or "")
                low = prompt_text.lower()
                negated = any(
                    neg in low
                    for neg in ("do not approve", "don't approve", "dont approve", "not approve", "never approve")
                )
                if not negated:
                    from pilot.state_machine import REQUIRED_DOCS

                    if "approve all 4 docs" in low or "approve all docs" in low:
                        targets = list(REQUIRED_DOCS)
                    elif "approve" in low:
                        targets = [doc for doc in REQUIRED_DOCS if doc in low]
                    else:
                        targets = []
                    approved = [
                        doc
                        for doc in targets
                        if (agent_dir / "docs" / doc).is_file() and record_user_approval(agent_dir, doc)
                    ]
                    if approved:
                        append_event(
                            agent_dir,
                            read_json(agent_dir / "state.json", {}).get("active_run_id", "default"),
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
                    print(w, file=sys.stderr)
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
                force=bool(getattr(args, "force", False)),
                as_json=as_json,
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
                _emit("skills", True, result, as_json=as_json)
                return 0
            if args.skills_command == "list":
                lock_data = read_json(agent_dir / "skills.lock", {"skills": {}})
                _emit("skills", True, lock_data.get("skills", {}), as_json=as_json)
                return 0
            if args.skills_command == "scan":
                findings = scan_skill_content(Path(args.path))
                _emit("skills", len(findings) == 0, {"findings": findings}, None if not findings else "Risky patterns found", as_json=as_json)
                return 0 if not findings else 1
            if args.skills_command == "screen":
                ok, reasons = screen_skill_metadata({"stars": args.stars, "days_since_update": args.days, "license": args.license})
                _emit("skills", ok, {"passed": ok, "reasons": reasons}, None if ok else "; ".join(reasons), as_json=as_json)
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
                _emit("skills", True, entry, as_json=as_json)
                return 0
            if args.skills_command == "rollback":
                entry = rollback_skill(
                    args.name,
                    root / "skills",
                    agent_dir / "history",
                    agent_dir / "skills.lock",
                )
                _emit("skills", True, entry, as_json=as_json)
                return 0
            if args.skills_command == "find":
                matches = find_skills(args.query, _default_skill_dirs(root), limit=args.limit)
                _emit("skills", True, {"matches": matches}, as_json=as_json)
                return 0

        if args.command == "kickoff":
            if args.kickoff_command == "topics":
                _emit("kickoff", True, load_topics(), as_json=as_json)
                return 0
            if args.kickoff_command == "approve-extra":
                _emit("kickoff", True, approve_extra_topics(agent_dir, list(args.topics)), as_json=as_json)
                return 0
            if args.kickoff_command == "decide":
                _emit("kickoff", True, record_decision(agent_dir, topic=args.topic, choice=args.choice, reason=args.reason), as_json=as_json)
                return 0

        if args.command == "memory":
            gdir = Path.home() / ".agent"
            if args.memory_command == "read":
                _emit("memory", True, read_memory_summary(root=root, global_dir=gdir), as_json=as_json)
                return 0
            if args.memory_command == "write":
                p = write_memory(args.scope, args.owner, args.key, args.value, root=root, global_dir=gdir)
                _emit("memory", True, {"path": str(p)}, as_json=as_json)
                return 0
            if args.memory_command == "prefer":
                p = record_preference(gdir, args.topic, args.choice)
                _emit("memory", True, {"path": str(p)}, as_json=as_json)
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
                _emit("memory", True, ep, as_json=as_json)
                return 0
            if args.memory_command == "replay":
                eps = replay_relevant_episodes(agent_dir, args.task)
                _emit("memory", True, {"episodes": eps}, as_json=as_json)
                return 0

        if args.command == "eval":
            if args.eval_command == "replay":
                run_id = read_json(agent_dir / "state.json", {}).get("active_run_id", "default")
                ev_path = Path(args.events) if args.events else (agent_dir / "runs" / run_id / "events.jsonl")
                res = replay_events_eval(root, ev_path)
                _emit("eval", res["ok"], res, None if res["ok"] else "Replay mismatch detected", as_json=as_json)
                return 0 if res["ok"] else 1
            if args.eval_command == "fuzz":
                res = fuzz_security_invariants(seed=args.seed, iterations=args.iterations)
                _emit("eval", res["ok"], res, None if res["ok"] else "Fuzz invariant failed", as_json=as_json)
                return 0 if res["ok"] else 1
            if args.eval_command == "bench":
                res = run_golden_bench()
                _emit("eval", res["ok"], res, None if res["ok"] else "Benchmark failed", as_json=as_json)
                return 0 if res["ok"] else 1

        if args.command == "worktree":
            if args.wt_command == "create":
                _emit("worktree", True, create_worktree_sandbox(root, args.name), as_json=as_json)
                return 0
            if args.wt_command == "merge":
                _emit("worktree", True, merge_worktree_sandbox(root, args.name), as_json=as_json)
                return 0
            if args.wt_command == "drop":
                _emit("worktree", True, drop_worktree_sandbox(root, args.name), as_json=as_json)
                return 0

        if args.command == "diff-preview":
            _emit("diff-preview", True, build_intent_diff_preview(root), as_json=as_json)
            return 0

        if args.command == "compact":
            run_id = read_json(agent_dir / "state.json", {}).get("active_run_id", "default")
            ev_res = compact_jsonl(agent_dir / "runs" / run_id / "events.jsonl", keep=args.keep, rechain=True)
            ep_res = compact_jsonl(agent_dir / "memory" / "episodes.jsonl", keep=args.keep, rechain=False)
            _emit("compact", True, {"events": ev_res, "episodes": ep_res}, as_json=as_json)
            return 0

        if args.command == "vault":
            if args.vault_command == "status":
                vdir = agent_dir / "vault" / "claude-red"
                _emit(
                    "vault",
                    True,
                    {"vault_exists": vdir.is_dir(), "path": str(vdir), "allowed_agent": "mike"},
                    as_json=as_json,
                )
                return 0

        if args.command == "slop":
            targets = [Path(p) if Path(p).is_absolute() else (root / p) for p in (args.paths or [])] or None
            if args.slop_command == "scan":
                findings = scan_ai_slop(root, paths=targets)
                _emit(
                    "slop",
                    len(findings) == 0,
                    {"count": len(findings), "findings": findings},
                    None if not findings else f"Found {len(findings)} AI slop item(s)",
                    as_json=as_json,
                    next_action="Run `pilot slop clean` or fix remaining items" if findings else "Clean",
                )
                return 0 if not findings else 1
            if args.slop_command == "clean":
                scan_targets = targets or sorted({root / f["file"] for f in scan_ai_slop(root)})
                cleaned = [remove_ai_slop_in_file(p) for p in scan_targets if p.is_file()]
                remaining = scan_ai_slop(root, paths=targets)
                _emit(
                    "slop",
                    True,
                    {"cleaned_files": [c for c in cleaned if c["changed"]], "remaining_count": len(remaining)},
                    as_json=as_json,
                )
                return 0

        if args.command == "expert":
            if args.expert_command == "refresh":
                p = refresh_domain_expert(agent_dir / "experts" / args.domain, new_sources=args.sources)
                _emit("expert", True, {"path": str(p)}, as_json=as_json)
                return 0

        if args.command == "retro":
            if args.retro_command == "checklist":
                _emit("retro", True, {"items": build_retro_checklist(list(args.items))}, as_json=as_json)
                return 0
            if args.retro_command == "save":
                indices = list(range(len(args.items)))
                p = save_retro_selections(agent_dir / "memory", list(args.items), indices, args.project)
                _emit("retro", True, {"path": str(p)}, as_json=as_json)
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
        _emit(args.command, False, None, str(exc), as_json=as_json)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
