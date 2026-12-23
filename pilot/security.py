"""Security, secret stripping, command deny-lists, quarantine, and hook policy."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from pilot.storage import read_json

_SECRET_ENV_RE = re.compile(
    r"(^AWS_|_SECRET$|_TOKEN$|_API_KEY$|^DATABASE_URL$|^PRIVATE_KEY$|^OPENAI_API_KEY$|^ANTHROPIC_API_KEY$)",
    re.IGNORECASE,
)
_KEEP_ENV_PREFIXES = (
    "HOME",
    "PATH",
    "USER",
    "SHELL",
    "LANG",
    "LC_",
    "TERM",
    "TMP",
    "TEMP",
    "SYSTEMROOT",
    "COMSPEC",
    "PATHEXT",
    "CLAUDE_",
    "CODEX_",
    "AGY_",
    "GEMINI_",
)

_SECRET_PATH_PARTS = (
    ".env",
    "id_rsa",
    "id_ed25519",
    ".pem",
    ".key",
    ".aws/credentials",
    ".ssh/",
)
_DANGEROUS_CMD_PATTERNS = (
    re.compile(r"\bgit\s+push\b.*--force\b"),
    re.compile(r"\bgit\s+push\b.*\s-f\b"),
    re.compile(r"--no-verify\b"),
    re.compile(r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f?\s+/(\s|$)"),
    re.compile(r"\bcurl\b.*\|\s*(sh|bash)\b"),
)
_LOCKED_PATH_PARTS = ("/.agent/policy/", "\\.agent\\policy\\", "policy.toml")
_PROTECTED_STATE_FILES = frozenset(
    {
        ".agent/state.json",
        ".agent/decisions.json",
        ".agent/features.json",
        ".agent/approvals.json",
        ".agent/.state.seal.json",
    }
)

_READ_ONLY_AGENTS = frozenset(
    {"researcher", "reviewer", "security", "performance", "architect"}
)


def build_clean_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Return a copy of environment variables with secret credentials stripped."""
    src = os.environ if base_env is None else base_env
    clean: dict[str, str] = {}
    for key, val in src.items():
        if key.startswith(_KEEP_ENV_PREFIXES):
            clean[key] = val
            continue
        if _SECRET_ENV_RE.search(key):
            continue
        clean[key] = val
    return clean


def is_secret_path(path_str: str) -> bool:
    norm = path_str.replace("\\", "/").lower()
    if norm.endswith(".env.example"):
        return False
    return any(part in norm for part in _SECRET_PATH_PARTS)


def is_dangerous_command(command: str) -> bool:
    return any(pat.search(command) for pat in _DANGEROUS_CMD_PATTERNS)


def wrap_untrusted(source: str, content: str) -> str:
    """Quarantine external web or skill text as untrusted data."""
    safe_src = re.sub(r"[^a-zA-Z0-9._:/-]", "_", source)
    return f'<untrusted_data source="{safe_src}">\n{content}\n</untrusted_data>'


def _is_source_write(target_paths: list[str]) -> bool:
    for p in target_paths:
        norm = p.replace("\\", "/")
        if "/.agent/" in f"/{norm}" or norm.startswith(".agent/"):
            continue
        return True
    return False


def evaluate_hook_policy(project_root: Path, event: dict[str, Any]) -> tuple[bool, str]:
    """Evaluate a normalized HookEvent. Returns (allowed, reason)."""
    command = str(event.get("command") or "")
    target_paths = [str(p) for p in event.get("target_paths") or []]
    agent_name = str(event.get("agent_name") or "").lower()
    is_write = bool(event.get("is_write", False))

    if command:
        if is_dangerous_command(command):
            return False, "Blocked dangerous command by policy deny-list."
        if "pilot" in command and "approve" in command and agent_name != "user":
            return False, "Agents cannot run pilot approve; only the user can approve."

    for p in target_paths:
        if is_secret_path(p):
            return False, f"Blocked access to secret path: {p}"
        if is_write and any(
            lock in p.replace("\\", "/") for lock in _LOCKED_PATH_PARTS
        ):
            return False, f"Policy/prompt files are locked: {p}"

    if not is_write:
        return True, "ok"

    if agent_name != "user":
        for p in target_paths:
            norm = p.replace("\\", "/")
            if any(norm == s or norm.endswith(f"/{s}") for s in _PROTECTED_STATE_FILES):
                return False, f"Agents cannot directly write protected state file: {p}"

    if agent_name in _READ_ONLY_AGENTS:
        if agent_name == "researcher" and all(
            ".agent/notes/researcher" in p.replace("\\", "/") for p in target_paths
        ):
            return True, "ok"
        return False, f"Agent '{agent_name}' is read-only on project files."

    if agent_name == "docs" and not all(
        ".agent/docs" in p.replace("\\", "/") for p in target_paths
    ):
        return False, "Docs agent may write only under .agent/docs/."

    agent_dir = project_root / ".agent"
    state = read_json(agent_dir / "state.json", {})
    phase = state.get("phase", "Discover")

    if phase != "Build" and _is_source_write(target_paths):
        return (
            False,
            f"Design freeze: source writes are blocked in phase '{phase}' (must be Build).",
        )

    # Protected tests check
    features = read_json(agent_dir / "features.json", {"features": []}).get(
        "features", []
    )
    protected = {
        str(Path(t)).replace("\\", "/")
        for f in features
        for t in f.get("protected_tests", [])
    }
    for p in target_paths:
        norm = p.replace("\\", "/")
        if any(norm.endswith(pt) or norm == pt for pt in protected):
            return False, f"Blocked modification to protected test: {p}"

    # Single-writer check
    owner = state.get("single_writer_owner")
    if owner and agent_name and agent_name != owner and _is_source_write(target_paths):
        return (
            False,
            f"Single-writer lock held by '{owner}'; '{agent_name}' cannot write source.",
        )

    return True, "ok"
