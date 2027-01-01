"""Hook lifecycle dispatcher for Claude Code, Codex CLI, and Antigravity (agy)."""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

from pilot.adapters import get_adapter
from pilot.checkpoint import has_verify_pass_since_write
from pilot.security import evaluate_hook_policy, run_post_tool_sensors
from pilot.session import (
    build_session_start_context,
    build_subagent_start_context,
    process_user_prompt_hook,
)
from pilot.storage import append_event, read_json


def _parse_int(val: Any) -> int:
    try:
        return int(val or 0)
    except (TypeError, ValueError):
        return 0


def _agy_system_msg(ctx: str) -> dict[str, Any]:
    return {"injectSteps": [{"systemMessage": {"systemMessage": ctx}}]}


def _hook_ctx_out(is_agy: bool, event_name: str, ctx: str) -> dict[str, Any]:
    if is_agy:
        return _agy_system_msg(ctx)
    return {
        "hookSpecificOutput": {"hookEventName": event_name, "additionalContext": ctx}
    }


def _deny_pre_tool(is_agy: bool, msg: str) -> int:
    sys.stderr.write(f"{msg}\n")
    if is_agy:
        sys.stdout.write(json.dumps({"decision": "deny", "reason": msg}) + "\n")
        return 0
    return 2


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
    is_pre_tool = not any(
        getattr(args, k, False)
        for k in ("session_start", "subagent_start", "user_prompt", "stop", "post")
    )
    if not raw and is_pre_tool:
        return _deny_pre_tool(is_agy, "Empty hook payload (fail-closed)")
    try:
        payload = json.loads(raw) if raw else {}
    except json.JSONDecodeError as exc:
        if is_session_start:
            payload = {}
        else:
            msg = f"Invalid hook JSON payload (fail-closed): {exc}"
            if is_pre_tool:
                return _deny_pre_tool(is_agy, msg)
            sys.stderr.write(f"{msg}\n")
            if is_agy:
                sys.stdout.write("{}\n")
                return 0
            return 2
    if not isinstance(payload, dict):
        payload = {}

    eff_root = _resolve_hook_root(root, payload)
    eff_agent_dir = agent_dir if eff_root == root else (eff_root / ".agent")

    session_id = str(
        payload.get("session_id") or payload.get("conversationId") or "default"
    )

    if is_session_start:
        ctx = build_session_start_context(eff_root, session_id=session_id)
        sys.stdout.write(json.dumps(_hook_ctx_out(is_agy, "SessionStart", ctx)) + "\n")
        return 0

    if getattr(args, "subagent_start", False):
        ctx = build_subagent_start_context(eff_root, payload)
        sys.stdout.write(json.dumps(_hook_ctx_out(is_agy, "SubagentStart", ctx)) + "\n")
        return 0

    if getattr(args, "user_prompt", False):
        if (
            is_agy
            and "invocationNum" in payload
            and _parse_int(payload.get("invocationNum")) > 0
        ):
            sys.stdout.write("{}\n")
            return 0
        prompt_text = str(
            (payload.get("lastUserInput") if is_agy else "")
            or payload.get("prompt")
            or ""
        )
        ctx = process_user_prompt_hook(
            eff_root, eff_agent_dir, prompt_text, session_id=session_id
        )
        if is_agy:
            sys.stdout.write(json.dumps(_agy_system_msg(ctx) if ctx else {}) + "\n")
        elif ctx:
            sys.stdout.write(
                json.dumps(_hook_ctx_out(False, "UserPromptSubmit", ctx)) + "\n"
            )
        return 0

    if getattr(args, "stop", False):
        try:
            state = read_json(eff_agent_dir / "state.json", {})
        except (json.JSONDecodeError, OSError):
            state = {}
        needs_verify = (
            not payload.get("stop_hook_active")
            and not payload.get("continuationActive")
            and state.get("phase") == "Build"
            and bool(state.get("single_writer_owner"))
            and not has_verify_pass_since_write(eff_agent_dir, state)
        )
        msg = "Run pilot verify before finishing Build."
        if is_agy:
            out = (
                {"decision": "continue", "reason": msg}
                if (needs_verify and payload.get("terminationReason") == "NO_TOOL_CALL")
                else {}
            )
            sys.stdout.write(json.dumps(out) + "\n")
        elif getattr(args, "app", "") in ("claude", "codex") and needs_verify:
            sys.stdout.write(json.dumps({"decision": "block", "reason": msg}) + "\n")
        return 0

    event = get_adapter(args.app).normalize_hook(payload)
    if str(event.agent_name or "").strip().lower() == "user":
        event = replace(event, agent_name="main")
    try:
        state_data = read_json(eff_agent_dir / "state.json", {})
    except (json.JSONDecodeError, OSError):
        if getattr(args, "post", False):
            state_data = {}
        else:
            return _deny_pre_tool(is_agy, "Corrupt .agent/state.json (fail-closed)")
    run_id = state_data.get("active_run_id", "default")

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
        elif warnings and getattr(args, "app", "") in ("claude", "codex"):
            sys.stdout.write(
                json.dumps(_hook_ctx_out(False, "PostToolUse", "\n".join(warnings)))
                + "\n"
            )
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
