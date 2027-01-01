"""Pilot Core CLI (`pilot <command> --json`)."""

from __future__ import annotations

import argparse
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as pkg_version
from pathlib import Path

from pilot.checkpoint import read_latest_checkpoint, write_checkpoint
from pilot.cli_handlers import (
    auto_checkpoint,
    dispatch_secondary_command,
    emit,
    run_doctor,
)
from pilot.commands import dispatch_slash_command
from pilot.git_ops import create_rollback_point, rollback_run
from pilot.installer import (
    detect_apps,
    detect_node,
    detect_python_command,
    uninstall_apps,
)
from pilot.state_machine import (
    generate_rules_report,
    record_user_approval,
    transition_phase,
)
from pilot.storage import read_json
from pilot.verifier import run_verifier


def _pilot_version() -> str:
    """Return installed pilot-harness version string."""
    try:
        return f"pilot-harness {pkg_version('pilot-harness')}"
    except PackageNotFoundError:
        return "pilot-harness 0.1.0"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pilot")
    parser.add_argument("--version", action="version", version=_pilot_version())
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

    for name, help_text in (
        ("install", "Install native hooks and configs for host apps"),
        ("init", "Install native hooks and run auto setup in one command"),
    ):
        p_inst = sub.add_parser(name, help=help_text)
        p_inst.add_argument(
            "--app",
            action="append",
            dest="apps",
            help="Target host app(s) (claude, codex, agy); repeatable",
        )
        p_inst.add_argument(
            "--no-global",
            action="store_true",
            help="Skip installing global ~/.agent commands and skills",
        )
        p_inst.add_argument(
            "--fallback-generic",
            action="store_true",
            help="Write generic AGENTS.md/SKILL.md when no host app is detected",
        )
        if name == "init":
            p_inst.add_argument(
                "--use-case",
                choices=["existing-repo", "new-repo", "security-audit", "quick-fix"],
                default=None,
                help="Preset workflow use case for auto setup",
            )
            p_inst.add_argument(
                "--profile",
                choices=["core", "company"],
                default="core",
                help="Agent team profile (core or company)",
            )
            p_inst.add_argument(
                "-y",
                "--yes",
                action="store_true",
                help="Accept defaults for non-interactive setup",
            )
        p_inst.add_argument("--json", action="store_true", help="Output result as JSON")

    p_cmd = sub.add_parser("cmd")
    p_cmd.add_argument("name")
    p_cmd.add_argument("args", nargs="*")
    p_cmd.add_argument("--json", action="store_true")

    p_uninst = sub.add_parser("uninstall")
    p_uninst.add_argument("--json", action="store_true")

    p_update = sub.add_parser(
        "update", help="Normalize install manifest and re-install host configs"
    )
    p_update.add_argument("--no-global", action="store_true")
    p_update.add_argument("--json", action="store_true")

    p_hook = sub.add_parser("hook")
    p_hook.add_argument("--app", required=True)
    p_hook.add_argument("--post", action="store_true")
    p_hook.add_argument("--user-prompt", action="store_true")
    p_hook.add_argument("--session-start", action="store_true")
    p_hook.add_argument("--subagent-start", action="store_true")
    p_hook.add_argument("--stop", action="store_true")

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
    p_cycle_new.add_argument("--patch", action="store_true")
    p_cycle_new.add_argument("--json", action="store_true")
    p_cycle_hotfix = cycle_sub.add_parser("hotfix")
    p_cycle_hotfix.add_argument("--note", default="hotfix")
    p_cycle_hotfix.add_argument("--json", action="store_true")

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
    docs_sub.add_parser("handover").add_argument("--json", action="store_true")
    docs_sub.add_parser("check-drift").add_argument("--json", action="store_true")
    docs_sub.add_parser("review").add_argument("--json", action="store_true")

    p_skills = sub.add_parser("skills", help="Manage and switch skills")
    skills_sub = p_skills.add_subparsers(dest="skills_command", required=True)
    p_skills_switch = skills_sub.add_parser("switch")
    p_skills_switch.add_argument("--agent", required=True)
    p_skills_switch.add_argument("--task", required=True)
    p_skills_switch.add_argument("--json", action="store_true")
    skills_sub.add_parser("list").add_argument("--json", action="store_true")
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
    skills_sub.add_parser("catalog").add_argument("--json", action="store_true")
    p_skills_collect = skills_sub.add_parser("collect")
    p_skills_collect.add_argument("--task", default="")
    p_skills_collect.add_argument("--stack", default="")
    p_skills_collect.add_argument("--max-skills", type=int, default=6)
    p_skills_collect.add_argument("--json", action="store_true")
    p_skills_publish = skills_sub.add_parser("publish")
    p_skills_publish.add_argument("path")
    p_skills_publish.add_argument("--category", default="domain")
    p_skills_publish.add_argument("--json", action="store_true")
    skills_sub.add_parser("sync-global").add_argument("--json", action="store_true")

    p_kickoff = sub.add_parser("kickoff", help="Kickoff topics and decisions")
    kickoff_sub = p_kickoff.add_subparsers(dest="kickoff_command", required=True)
    kickoff_sub.add_parser("topics").add_argument("--json", action="store_true")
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
    mem_sub.add_parser("read").add_argument("--json", action="store_true")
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
    eval_sub.add_parser("bench").add_argument("--json", action="store_true")
    p_eval_mut = eval_sub.add_parser("mutate")
    p_eval_mut.add_argument("--target", default="pilot/security.py")
    p_eval_mut.add_argument("--max-mutants", type=int, default=8)
    p_eval_mut.add_argument("--json", action="store_true")

    p_wt = sub.add_parser("worktree", help="Manage isolated git worktree sandboxes")
    wt_sub = p_wt.add_subparsers(dest="wt_command", required=True)
    for act in ("create", "merge", "drop"):
        p_w = wt_sub.add_parser(act)
        p_w.add_argument("name")
        p_w.add_argument("--json", action="store_true")

    sub.add_parser("diff-preview", help="Show intent-clustered diff summary").add_argument("--json", action="store_true")

    p_impact = sub.add_parser("impact", help="Analyze AST reverse-impact blast radius for a file")
    p_impact.add_argument("file")
    p_impact.add_argument("--json", action="store_true")

    p_compact = sub.add_parser("compact", help="Compact events.jsonl and episodes.jsonl logs")
    p_compact.add_argument("--keep", type=int, default=50)
    p_compact.add_argument("--json", action="store_true")

    p_vault = sub.add_parser("vault", help="Inspect Mike's isolated red-team vault")
    p_vault.add_subparsers(dest="vault_command", required=True).add_parser("status").add_argument("--json", action="store_true")

    p_slop = sub.add_parser("slop", help="Scan and clean AI slop across the project")
    slop_sub = p_slop.add_subparsers(dest="slop_command", required=True)
    for act in ("scan", "clean"):
        p_s = slop_sub.add_parser(act)
        p_s.add_argument("--path", action="append", dest="paths")
        p_s.add_argument("--all", action="store_true")
        p_s.add_argument("--json", action="store_true")

    p_expert = sub.add_parser("expert", help="Write or refresh domain expert")
    p_exp_ref = p_expert.add_subparsers(dest="expert_command", required=True).add_parser("refresh")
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
    p_team_brief.add_argument("--files", nargs="*", default=None)
    p_team_brief.add_argument("--file", action="append", dest="file_list", default=None)
    p_team_brief.add_argument("--acquire", action="store_true")
    p_team_brief.add_argument("--json", action="store_true")
    p_team_guard = team_sub.add_parser("guard")
    p_team_guard.add_argument("--agent", required=True)
    p_team_guard.add_argument("--step", required=True, type=int)
    p_team_guard.add_argument("--action", required=True)
    p_team_guard.add_argument("--recent", default="")
    p_team_guard.add_argument("--json", action="store_true")

    p_sandbox = sub.add_parser("sandbox", help="Run a command inside an OS sandbox")
    p_sandbox.add_argument("--allow-network", action="store_true")
    p_sandbox.add_argument("--require-sandbox", action="store_true")
    p_sandbox.add_argument("--json", action="store_true")
    p_sandbox.add_argument("cmd", nargs=argparse.REMAINDER)

    sub.add_parser("demo", help="Run 5-second sandboxed Pilot playground").add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments and dispatch to primary or secondary handlers."""
    args = _build_parser().parse_args(argv)
    as_json = bool(getattr(args, "json", False))
    root = Path(args.root).resolve()
    agent_dir = root / ".agent"

    try:
        if args.command == "status":
            initialized = (agent_dir / "state.json").is_file()
            state = read_json(agent_dir / "state.json", {})
            ckpt = read_latest_checkpoint(agent_dir)
            default_hint = (
                "Run `pilot init` to initialize Pilot"
                if not initialized
                else "Run `pilot doctor` or `pilot setup --auto`"
            )
            phase_hint = ckpt.get("next_action") if isinstance(ckpt, dict) else default_hint
            status_data: dict[str, Any] = {
                "initialized": initialized,
                "summary": f"phase={state.get('phase', 'uninitialized')} writer={state.get('single_writer_owner') or 'none'}",
                "state": state,
                "detected_apps": detect_apps(project_root=root),
                "python_cmd": detect_python_command(),
                "node": detect_node(),
            }
            if ckpt is not None:
                status_data["checkpoint"] = ckpt
            emit(
                "status",
                True,
                status_data,
                as_json=as_json,
                next_action=str(phase_hint or default_hint),
            )
            return 0
        if args.command == "doctor":
            data = run_doctor(root)
            hint = None if data.get("initialized", True) else "Run `pilot init` to initialize Pilot"
            ok = bool(data["initialized"] and data["python_ok"] and data["seal_ok"])
            emit("doctor", ok, data, as_json=as_json, next_action=hint)
            return 0 if ok else 1
        if args.command == "phase":
            state = transition_phase(agent_dir, args.target, user_signoff=args.signoff)
            auto_checkpoint(agent_dir, f"phase:{args.target}", f"Continue in {args.target}")
            emit("phase", True, state, as_json=as_json)
            return 0
        if args.command == "approve":
            entry = record_user_approval(agent_dir, args.doc)
            auto_checkpoint(agent_dir, f"approve:{args.doc}", "Check remaining approvals or transition to Build")
            emit("approve", True, {"doc": args.doc, "approval": entry}, as_json=as_json)
            return 0
        if args.command == "verify":
            res = run_verifier(root, feature_ids=args.features)
            auto_checkpoint(agent_dir, f"verify:{res['status']}", "Transition to Ship" if res["ok"] else "Fix failing checks")
            emit("verify", res["ok"], res, None if res["ok"] else "Verification failed", as_json=as_json)
            return 0 if res["ok"] else 1
        if args.command == "checkpoint":
            emit("checkpoint", True, write_checkpoint(agent_dir, args.run_id, step=args.step, next_action=args.next_action), as_json=as_json)
            return 0
        if args.command == "rollback":
            data = create_rollback_point(root, args.run_id) if args.create else rollback_run(root, args.run_id)
            emit("rollback", True, data, as_json=as_json)
            return 0
        if args.command == "rules-report":
            emit("rules-report", True, generate_rules_report(agent_dir), as_json=as_json)
            return 0
        if args.command == "cmd":
            res = dispatch_slash_command(root, args.name, " ".join(getattr(args, "args", []) or []))
            emit("cmd", bool(res.get("ok")), res.get("data"), res.get("error"), as_json=as_json)
            return 0 if res.get("ok") else 1
        if args.command == "uninstall":
            emit("uninstall", True, uninstall_apps(root), as_json=as_json)
            return 0

        rc = dispatch_secondary_command(args, root, agent_dir, as_json=as_json)
        if rc is not None:
            return rc
    except Exception as exc:
        emit(args.command, False, None, str(exc), as_json=as_json)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
