"""Modular CLI handlers package for Pilot CLI."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from typing import Any

from pilot.checkpoint import write_checkpoint
from pilot.installer import (
    _is_pilot_hook_cmd,
    detect_apps,
    detect_node,
    detect_python_command,
)
from pilot.sandbox import detect_sandbox_backend
from pilot.storage import read_json, verify_event_chain, verify_state_integrity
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
            elif isinstance(v, str) and "\n" in v:
                sys.stdout.write(f"  {k}:\n")
                for line in v.splitlines():
                    sys.stdout.write(f"    {line}\n")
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
        Path(__file__).resolve().parent.parent / "data" / "skills",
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
        return path.is_file() and _is_pilot_hook_cmd(
            path.read_text(encoding="utf-8", errors="replace")
        )

    def _has_agents(rel_dir: str, pattern: str) -> bool:
        d = root / rel_dir
        return d.is_dir() and any(d.glob(pattern))

    report: dict[str, Any] = {
        "initialized": (agent_dir / "state.json").is_file(),
        "python_ok": py_cmd is not None,
        "python_cmd": py_cmd,
        "pilot_on_path": shutil.which("pilot") is not None,
        "git_ok": shutil.which("git") is not None,
        "node_ok": detect_node(),
        "synap_ok": detect_synapse(),
        "sandbox_backend": detect_sandbox_backend(),
        "seal_ok": seal_ok,
        "event_chain_ok": chain_ok,
        "detected_apps": apps,
        "installed_hooks": {
            "claude": _has_pilot_hook(root / ".claude" / "settings.json"),
            "codex": _has_pilot_hook(root / ".codex" / "config.toml")
            or _has_pilot_hook(root / ".codex" / "hooks.json"),
            "agy": _has_pilot_hook(root / ".agents" / "hooks.json"),
        },
        "installed_agents": {
            "claude": _has_agents(".claude/agents", "*.md"),
            "codex": _has_agents(".codex/agents", "*.toml"),
            "agy": _has_agents(".agents/agents", "*.md"),
        },
        "host_enforcement": {
            "claude": "hard hooks (UserPromptSubmit, PreToolUse, PostToolUse)",
            "codex": "hooks via config.toml [hooks] + hooks.json (requires trust_level='trusted')",
            "agy": "hooks via .agents/hooks.json (SessionStart, PreInvocation, PreToolUse, PostToolUse, Stop)",
            "generic": "prompt-only via AGENTS.md + SKILL.md (no hard tool-block hooks)",
        },
    }
    if not seal_ok and seal_errors:
        report["seal_errors"] = seal_errors
    if not chain_ok and chain_errors:
        report["event_chain_errors"] = chain_errors
    from pilot.skills import find_missing_roster_skills

    missing_skills = find_missing_roster_skills(default_skill_dirs(root))
    if missing_skills:
        report["optional_unhydrated_skills"] = missing_skills
    return report


from pilot.handlers.evals import (
    _handle_eval,
    _handle_hook,
    _handle_slop,
    dispatch_evals_command,
)
from pilot.handlers.knowledge import (
    _handle_memory,
    _handle_skills,
    dispatch_knowledge_command,
)
from pilot.handlers.ops import _run_install, dispatch_ops_command, handle_writer


def dispatch_secondary_command(
    args: Any, root: Path, agent_dir: Path, *, as_json: bool
) -> int | None:
    """Dispatch secondary CLI subcommands; return None if command is primary."""
    for handler in (
        dispatch_ops_command,
        dispatch_knowledge_command,
        dispatch_evals_command,
    ):
        rc = handler(args, root, agent_dir, as_json=as_json)
        if rc is not None:
            return rc
    return None


__all__ = [
    "_handle_eval",
    "_handle_hook",
    "_handle_memory",
    "_handle_skills",
    "_handle_slop",
    "_run_install",
    "auto_checkpoint",
    "default_skill_dirs",
    "dispatch_secondary_command",
    "emit",
    "handle_writer",
    "run_doctor",
]
