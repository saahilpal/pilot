"""Hook lifecycle dispatcher for Claude Code, Codex CLI, and Antigravity (agy)."""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

from pilot.adapters import get_adapter
from pilot.security import evaluate_hook_policy, run_post_tool_sensors
from pilot.session import build_prompt_context, process_user_prompt_hook, session_start
from pilot.storage import append_event, read_json


def _parse_int(val: Any) -> int:
    try:
        return int(val or 0)
    except (TypeError, ValueError):
        return 0


def _agy_system_msg(ctx: str) -> dict[str, Any]:
    return {"injectSteps": [{"systemMessage": {"systemMessage": ctx}}]}


def _build_session_start_context(root: Path) -> str:
    meta = session_start(root)
    parts = [build_prompt_context(root, "")]
    if meta.get("setup_prompt"):
        parts.append(f"Setup: {meta['setup_prompt']}")
    git_log = meta.get("git_log") or []
    if git_log:
        parts.append(f"Recent git: {git_log[0]}")
    return "\n".join(p for p in parts if p)


def _resolve_hook_root(root: Path, payload: dict[str, Any]) -> Path:
    """Resolve the repository root containing `.agent/` from root or hook payload."""

    def _has_pilot_state(d: Path) -> bool:
        return (d / ".agent" / "state.json").is_file()

    if _has_pilot_state(root):
        return root
    candidates: list[str] = []
    cwd_val = payload.get("cwd")
    if isinstance(cwd_val, str) and cwd_val.strip():
        candidates.append(cwd_val)
    ws_paths = payload.get("workspacePaths")
    if isinstance(ws_paths, list):
        candidates.extend(p for p in ws_paths if isinstance(p, str) and p.strip())
    for cand in candidates:
        cand_path = Path(cand)
        if cand_path.is_dir() and _has_pilot_state(cand_path):
            return cand_path.resolve()
    app_dirs = (".agents", ".claude", ".codex")
    if root.name in app_dirs and _has_pilot_state(root.parent):
        return root.parent.resolve()
    for anc in root.resolve().parents:
        if _has_pilot_state(anc):
            return anc.resolve()
    if root.name not in app_dirs and (root / ".agent").is_dir():
        return root
    if root.name in app_dirs and (root.parent / ".agent").is_dir():
        return root.parent.resolve()
    return root


def _handle_hook(args: Any, root: Path, agent_dir: Path) -> int:
    """Handle SessionStart, PreInvocation/UserPromptSubmit, PreToolUse, PostToolUse, and Stop."""
    is_agy = getattr(args, "app", "") == "agy"
    is_session_start = bool(getattr(args, "session_start", False))
    try:
        is_tty = bool(sys.stdin.isatty())
    except (OSError, ValueError):
        is_tty = False
    raw = "" if (is_session_start and is_tty) else sys.stdin.read().strip()
    try:
        payload = json.loads(raw) if raw else {}
    except json.JSONDecodeError as exc:
        if is_session_start:
            payload = {}
        else:
            msg = f"Invalid hook JSON payload (fail-closed): {exc}"
            sys.stderr.write(f"{msg}\n")
            if is_agy:
                is_non_pre = (
                    getattr(args, "user_prompt", False)
                    or getattr(args, "post", False)
                    or getattr(args, "stop", False)
                )
                out = {} if is_non_pre else {"decision": "deny", "reason": msg}
                sys.stdout.write(json.dumps(out) + "\n")
                return 0
            return 2
    if not isinstance(payload, dict):
        payload = {}

    eff_root = _resolve_hook_root(root, payload)
    eff_agent_dir = agent_dir if eff_root == root else (eff_root / ".agent")

    if is_session_start:
        ctx = _build_session_start_context(eff_root)
        out = (
            _agy_system_msg(ctx)
            if is_agy
            else {
                "additionalContext": ctx,
                "hookSpecificOutput": {
                    "hookEventName": "SessionStart",
                    "additionalContext": ctx,
                },
            }
        )
        sys.stdout.write(json.dumps(out) + "\n")
        return 0

    if getattr(args, "user_prompt", False):
        if is_agy:
            if (
                "invocationNum" in payload
                and _parse_int(payload.get("invocationNum")) > 0
            ):
                sys.stdout.write("{}\n")
                return 0
            prompt_text = str(
                payload.get("lastUserInput") or payload.get("prompt") or ""
            )
            ctx = process_user_prompt_hook(eff_root, eff_agent_dir, prompt_text)
            sys.stdout.write(json.dumps(_agy_system_msg(ctx) if ctx else {}) + "\n")
            return 0
        ctx = process_user_prompt_hook(
            eff_root, eff_agent_dir, str(payload.get("prompt") or "")
        )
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

    if getattr(args, "stop", False):
        state = read_json(eff_agent_dir / "state.json", {})
        if is_agy:
            should_continue = (
                not payload.get("continuationActive")
                and payload.get("terminationReason") == "NO_TOOL_CALL"
                and state.get("phase") == "Build"
                and bool(state.get("single_writer_owner"))
            )
            out = (
                {
                    "decision": "continue",
                    "reason": "Run pilot verify before finishing Build.",
                }
                if should_continue
                else {}
            )
            sys.stdout.write(json.dumps(out) + "\n")
        return 0

    event = get_adapter(args.app).normalize_hook(payload)
    if str(event.agent_name or "").strip().lower() == "user":
        event = replace(event, agent_name="main")
    run_id = read_json(eff_agent_dir / "state.json", {}).get("active_run_id", "default")

    if getattr(args, "post", False):
        warnings = run_post_tool_sensors(eff_root, event.to_dict())
        append_event(
            eff_agent_dir,
            run_id,
            f"hook:{args.app}:post",
            {"tool": event.tool_name, "agent": event.agent_name, "warnings": warnings},
        )
        for w in warnings:
            sys.stderr.write(f"{w}\n")
        if is_agy:
            sys.stdout.write("{}\n")
        return 0

    allowed, reason = evaluate_hook_policy(eff_root, event.to_dict())
    append_event(
        eff_agent_dir,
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
    if is_agy:
        out = (
            {"decision": "allow"} if allowed else {"decision": "deny", "reason": reason}
        )
        sys.stdout.write(json.dumps(out) + "\n")
        if not allowed:
            sys.stderr.write(f"{reason}\n")
        return 0

    if not allowed:
        sys.stdout.write(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "deny",
                        "permissionDecisionReason": reason,
                    }
                }
            )
            + "\n"
        )
        sys.stderr.write(f"{reason}\n")
        return 2
    return 0
