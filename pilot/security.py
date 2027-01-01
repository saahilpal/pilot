"""Security, secret stripping, command deny-lists, quarantine, and hook policy."""

from __future__ import annotations

import os
import posixpath
import py_compile
import re
import shlex
from pathlib import Path
from typing import Any

from pilot.agents import (
    _normalize_rel_path,
    _path_allowed,
    load_company_roster,
    load_roster,
    resolve_specialist_name,
    validate_writer_agent,
)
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
    "id_rsa",
    "id_ed25519",
    ".pem",
    ".key",
    ".aws/credentials",
    ".ssh/",
)
_ENV_FILE_RE = re.compile(r"(?:^|/)\.env(?:\.[^/]+)?$")
_SHELL_SECRET_RE = re.compile(
    r"(?:^|[\s/\"'])\.env(?:\.(?!example\b)[a-zA-Z0-9_.-]+)?(?=$|[\s\"'])"
)
_SHELL_WRITE_RE = re.compile(
    r"(?:>|>>|<<|\btee\b|\bsed\s+-i|\brm\b|\bmv\b|\bcp\b|\btouch\b|\bln\b|\bchmod\b|\bdd\b|\btruncate\b|\bpatch\b|\bgit\s+(?:apply|checkout|reset|restore)\b|\bcurl\b[^\n;&|]*\s-o\b|\bwget\b[^\n;&|]*\s-O\b|\bpython\d*(?:\.\d+)?\s+-c\b|\bnode\s+-e\b|\bperl\s+-e\b|\bruby\s+-e\b)"
)
_SHELL_MUTATE_CMD_RE = re.compile(
    r"\b(?:mv|cp|rm|ln|rsync|tar|dd|truncate|chmod|chown"
    r"|sed\s+-i|perl\s+-[pi]|ruby\s+-[pi]|awk\s+-i"
    r"|(?:npm|pnpm|yarn|pip3?|uv\s+pip|brew|cargo|apt(?:-get)?)\s+install)\b"
)
_READONLY_CMD_RE = re.compile(
    r"^\s*(?:synap|rg|grep|git\s+(?:status|diff|log|show))\b"
)
_SHELL_CHAIN_OR_REDIR_RE = re.compile(r"(?:>|>>|<<|;|&&|\|\||`|\$\(|\btee\b)")
_PIPE_TO_INTERPRETER_RE = re.compile(
    r"\|\s*(?:python\d*(?:\.\d+)?|node|perl|ruby|sh|bash|zsh)\b"
)
_SHELL_EXEC_C_RE = re.compile(r"\b(?:sh|bash|zsh)\s+-[a-zA-Z]*c\b")
_PYTHON_STDIN_RE = re.compile(r"\bpython\d*(?:\.\d+)?\s+-(?:\s|$)")
_UNSANDBOXED_SCRIPT_RE = re.compile(
    r"\b(?:python\d*(?:\.\d+)?|uv\s+run)\s+"
    r"(?!-m\s+(?:unittest|pytest|py_compile|pilot\.cli)\b|-c\b|-\b|--help\b|-V\b|--version\b|pytest\b|unittest\b|ruff\b)"
    r"[^\s;|&]+\.py\b"
)
_QUOTED_OR_FD_RE = re.compile(r'"(?:\\.|[^"\\])*"|\'[^\']*\'|(?:2>&1|1>&2|>&2)')
_TESTS_PATH_RE = re.compile(r"\btests(?:/|\b)")
_DANGEROUS_CMD_PATTERNS = (
    re.compile(r"\bgit\s+push\b.*--force(?:-with-lease)?\b"),
    re.compile(r"\bgit\s+push\b.*\s-f\b"),
    re.compile(r"\bgit\s+push\b.*\s\+\S+"),
    re.compile(r"\bgit\s+reset\b[^\n]*--hard\b"),
    re.compile(r"\bgit\s+clean\b[^\n]*-[a-zA-Z]*f"),
    re.compile(r"--no-verify\b"),
    re.compile(r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f?\s+(/|\.)(\s|$)"),
    re.compile(r"\b(curl|wget)\b.*\|\s*(sh|bash)\b"),
    re.compile(r"\bterraform\s+destroy\b"),
    re.compile(r"\bkubectl\s+delete\b"),
    re.compile(r"\baws\s+s3\s+rm\b[^\n]*--recursive\b"),
    re.compile(r"\bdropdb\b"),
    re.compile(r"\bdocker\s+system\s+prune\b[^\n]*(?:-af|-fa|--all[^\n]*--force|--force[^\n]*--all)"),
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
_PROTECTED_STATE_NAMES = frozenset(
    {Path(sf).name for sf in _PROTECTED_STATE_FILES}
    | {"events.jsonl", ".state.seal.json"}
)


def build_clean_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Return a copy of environment variables with secret credentials stripped."""
    src = os.environ if base_env is None else base_env
    clean: dict[str, str] = {}
    for key, val in src.items():
        if _SECRET_ENV_RE.search(key):
            continue
        if key.startswith(_KEEP_ENV_PREFIXES):
            clean[key] = val
            continue
        clean[key] = val
    return clean


def is_secret_path(path_str: str) -> bool:
    norm = path_str.replace("\\", "/").lower()
    if norm.endswith(".env.example"):
        return False
    if _ENV_FILE_RE.search(norm):
        return True
    return any(part in norm for part in _SECRET_PATH_PARTS)


def is_dangerous_command(command: str) -> bool:
    return any(pat.search(command) for pat in _DANGEROUS_CMD_PATTERNS)


def _strip_quoted_and_fds(cmd: str) -> str:
    """Remove fd redirections (2>&1, 1>&2, >&2) and single/double-quoted literals."""
    return _QUOTED_OR_FD_RE.sub(" ", cmd)


def wrap_untrusted(source: str, content: str) -> str:
    """Quarantine external web or skill text as untrusted data."""
    safe_src = re.sub(r"[^a-zA-Z0-9._:/-]", "_", source)
    return f'<untrusted_data source="{safe_src}">\n{content}\n</untrusted_data>'


def _has_project_symlink_escape(path_str: str, project_root: Path) -> bool:
    """Return True if path_str is inside project_root and is or traverses a symlink."""
    raw = path_str.strip()
    if not raw:
        return False
    root_resolved = project_root.resolve()
    cand = Path(raw)
    abs_cand = Path(
        os.path.abspath(cand if cand.is_absolute() else root_resolved / cand)
    )
    anchor: Path | None = None
    for anc in (abs_cand, *abs_cand.parents):
        try:
            if anc.resolve() == root_resolved:
                anchor = anc
                break
        except OSError:
            continue
    if anchor is None:
        return False
    cur = abs_cand
    while cur != anchor and cur.parent != cur:
        if cur.is_symlink():
            return True
        cur = cur.parent
    try:
        resolved = abs_cand.resolve()
    except OSError:
        return True
    return resolved != root_resolved and root_resolved not in resolved.parents


def _extract_shell_target_paths(command: str, project_root: Path) -> list[str]:
    """Extract likely file/dir target paths from a mutating shell command."""
    try:
        tokens = shlex.split(command)
    except ValueError:
        tokens = command.split()
    targets: list[str] = []
    seps = {"|", "&&", "||", ";"}
    redirs = {">", ">>"}
    at_cmd_pos = True
    expect_redir = False
    for tok in tokens:
        if tok in seps:
            at_cmd_pos = True
            expect_redir = False
            continue
        if tok in redirs:
            expect_redir = True
            continue
        if tok in {"<", "<<"}:
            expect_redir = False
            continue
        if expect_redir:
            targets.append(tok)
            expect_redir = False
            continue
        if at_cmd_pos:
            at_cmd_pos = False
            if tok == "tee":
                expect_redir = True
            continue
        if tok.startswith("-") or tok.startswith(("http://", "https://")):
            continue
        if re.match(r"^[sy]/", tok) or (tok.startswith("/") and tok.endswith("/")):
            continue
        if tok.startswith(("./", "../", "/")) or "/" in tok or (project_root / tok).exists():
            targets.append(tok)
    return targets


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
    raw_agent = str(event.get("agent_name") or "main").strip().lower() or "main"
    agent_name = resolve_specialist_name(raw_agent)
    is_write = bool(event.get("is_write", False))
    company = load_company_roster()
    roster = load_roster()
    state = read_json(project_root / ".agent" / "state.json", {})
    phase = state.get("phase", "Discover")
    owner = state.get("single_writer_owner")
    owner_str = str(owner).strip().lower() if owner else ""
    inherited_owner = ""
    if (
        raw_agent == "main"
        and phase == "Build"
        and owner_str
        and validate_writer_agent(owner_str) is None
    ):
        inherited_owner = owner_str
        agent_name = resolve_specialist_name(inherited_owner)

    is_orchestrator_only = bool(company.get(raw_agent, {}).get("orchestrator_only", False))
    is_unknown_or_default = (
        raw_agent != "user"
        and not inherited_owner
        and (raw_agent == "main" or (raw_agent not in company and agent_name not in roster))
    )
    agent_write_paths: list[str] | None = None
    lookup_raw = inherited_owner or raw_agent
    if lookup_raw in company and "write_paths" in company[lookup_raw]:
        agent_write_paths = list(company[lookup_raw].get("write_paths", []))
    elif is_orchestrator_only:
        agent_write_paths = [
            ".agent/docs/",
            ".agent/notes/",
            ".agent/handoffs/",
            ".agent/meeting.md",
        ]
    elif agent_name in roster:
        agent_write_paths = list(roster[agent_name].get("write_paths", []))

    if command:
        stripped_cmd = _strip_quoted_and_fds(command)
        norm_stripped = stripped_cmd.replace("\\", "/")
        if is_dangerous_command(command):
            return False, "Blocked dangerous command by policy deny-list."
        if raw_agent != "user" and (
            ("pilot" in command and "approve" in command)
            or ("pilot" in command and "--signoff" in command)
            or "--user-prompt" in command
            or "UserPromptSubmit" in command
            or "record_user_approval" in command
        ):
            return (
                False,
                "Agents cannot run pilot approve, --signoff, --user-prompt, or record_user_approval; only the user can approve.",
            )
        if raw_agent != "user":
            if raw_agent not in ("user", "maya", "sam"):
                if re.search(r"\bwriter\s+release\b.*--force\b", command):
                    return (
                        False,
                        f"Only 'maya', 'sam', or 'user' may run 'pilot writer release --force' (got '{raw_agent}').",
                    )
                m_acq = re.search(r"\bwriter\s+acquire\s+([^\s;&|]+)", stripped_cmd)
                if m_acq:
                    target_raw = m_acq.group(1).strip("\"'").lower()
                    target_resolved = resolve_specialist_name(target_raw)
                    if raw_agent == "main":
                        if validate_writer_agent(target_raw) is not None:
                            return (
                                False,
                                f"Agent '{raw_agent}' cannot acquire single-writer lock for '{m_acq.group(1)}'.",
                            )
                    elif target_raw != raw_agent and target_resolved != agent_name:
                        return (
                            False,
                            f"Agent '{raw_agent}' cannot acquire single-writer lock for '{m_acq.group(1)}'.",
                        )
            if raw_agent != "mike" and ".agent/vault" in command.replace("\\", "/"):
                return False, "Only 'mike' may access .agent/vault via shell command."
            if _SHELL_SECRET_RE.search(command) or any(
                part in command.lower() for part in _SECRET_PATH_PARTS
            ):
                return False, "Blocked shell access to secret path."
            if _PIPE_TO_INTERPRETER_RE.search(command):
                return False, "Blocked pipe-to-interpreter shell command."
            if _SHELL_EXEC_C_RE.search(command):
                return False, "Blocked inline shell -c execution."
            if _PYTHON_STDIN_RE.search(command):
                return False, "Blocked python stdin execution."
            if _UNSANDBOXED_SCRIPT_RE.search(stripped_cmd) and not re.search(
                r"\bpilot\s+sandbox\b", stripped_cmd
            ):
                return (
                    False,
                    "Blocked unsandboxed script execution; use 'pilot sandbox' or unittest/pytest/pilot.cli.",
                )

            norm_cmd = command.replace("\\", "/")
            is_readonly_cmd = bool(
                _READONLY_CMD_RE.match(stripped_cmd)
                and not _SHELL_CHAIN_OR_REDIR_RE.search(stripped_cmd)
            )
            is_shell_mutating = (
                False
                if is_readonly_cmd
                else bool(
                    _SHELL_WRITE_RE.search(stripped_cmd)
                    or _SHELL_MUTATE_CMD_RE.search(stripped_cmd)
                )
            )
            if is_shell_mutating:
                if any(name in norm_cmd for name in _PROTECTED_STATE_NAMES):
                    return (
                        False,
                        "Blocked shell modification of protected .agent state file.",
                    )
                if any(
                    tok in norm_cmd
                    for tok in (
                        *_HOOK_CONFIG_PATHS,
                        *_PROTECTED_HOST_PREFIXES,
                        *_PROTECTED_HOST_FILES,
                    )
                ):
                    return False, "Blocked shell modification of protected host config."
                if agent_name != "tester" and _TESTS_PATH_RE.search(norm_stripped):
                    return False, f"Agent '{raw_agent}' cannot modify tests/ via shell."
                if re.search(
                    r"\b(?:npm|pnpm|yarn|pip3?|uv\s+pip|brew|cargo|apt(?:-get)?)\s+install\b",
                    command,
                ):
                    return (
                        False,
                        "Blocked package install command; ask user before installing packages.",
                    )
                allowed_agent_pattern = (
                    r"(?:>|>>|\btee\b)\s*['\"]?(?:\./)?\.agent/(?:(?:docs|notes|handoffs)/|meeting\.md\b)"
                    if is_orchestrator_only
                    else r"(?:>|>>|\btee\b)\s*['\"]?(?:\./)?\.agent/(?:docs|notes|handoffs)/"
                )
                is_agent_doc_or_note = bool(
                    not re.search(r"(&&|\|\||;|\||`|\$\()", norm_cmd)
                    and not any(p in norm_cmd for p in ("src/", "pilot/", "tests/"))
                    and re.search(allowed_agent_pattern, norm_cmd)
                )
                if is_orchestrator_only and not is_agent_doc_or_note:
                    return (
                        False,
                        f"Agent '{raw_agent}' is orchestrator-only; delegate source edits to a specialist.",
                    )
                if raw_agent == "main" and phase == "Build" and not owner_str and not is_agent_doc_or_note:
                    return (
                        False,
                        "Single-writer lock required in Build; run 'pilot writer acquire <agent>' first.",
                    )
                if is_unknown_or_default and not is_agent_doc_or_note:
                    return (
                        False,
                        f"Default/unknown agent '{raw_agent}' cannot write source; delegate to a named writable specialist.",
                    )
                if not is_agent_doc_or_note:
                    if agent_write_paths == []:
                        return (
                            False,
                            f"Agent '{agent_name}' is read-only on project files.",
                        )
                    if phase != "Build":
                        return (
                            False,
                            f"Design freeze: shell writes are blocked in phase '{phase}' (must be Build).",
                        )
                    if "single_writer_owner" in state:
                        owner = state.get("single_writer_owner")
                        if not owner:
                            return (
                                False,
                                "Single-writer lock required in Build; run 'pilot writer acquire <agent>' first.",
                            )
                        owner_resolved = resolve_specialist_name(str(owner))
                        if raw_agent != owner and agent_name != owner_resolved:
                            return (
                                False,
                                f"Single-writer lock held by '{owner}'; '{raw_agent}' cannot write via shell.",
                            )
                    shell_targets = _extract_shell_target_paths(command, project_root)
                    if (
                        not shell_targets
                        and agent_write_paths is not None
                        and "." not in agent_write_paths
                        and re.search(
                            r"\bgit\s+(?:reset|checkout|restore)\b", stripped_cmd
                        )
                    ):
                        return (
                            False,
                            f"Agent '{agent_name}' cannot run repo-wide git reset/checkout/restore without scoped paths.",
                        )
                    if shell_targets and agent_write_paths is not None:
                        if not all(
                            _path_allowed(p, agent_write_paths, project_root=project_root)
                            for p in shell_targets
                        ):
                            return (
                                False,
                                f"Agent '{agent_name}' cannot write outside {agent_write_paths} via shell.",
                            )
                    blast_files = state.get("blast_radius_files")
                    if (
                        isinstance(blast_files, list)
                        and blast_files
                        and shell_targets
                        and not all(
                            _path_allowed(
                                p, [str(x) for x in blast_files], project_root=project_root
                            )
                            for p in shell_targets
                        )
                    ):
                        return (
                            False,
                            f"Blast-radius guard: shell write outside scoped handoff files {blast_files}.",
                        )

    for p in target_paths:
        if is_secret_path(p):
            return False, f"Blocked access to secret path: {p}"
        if is_write and any(
            lock in p.replace("\\", "/") for lock in _LOCKED_PATH_PARTS
        ):
            return False, f"Policy/prompt files are locked: {p}"

    if not is_write:
        for p in target_paths:
            if _has_project_symlink_escape(p, project_root):
                return False, f"Blocked symlink target inside project_root: {p}"
            if raw_agent != "user" and p not in ("/dev/null", os.devnull):
                if _normalize_rel_path(p, project_root=project_root) is None:
                    return False, f"Read target path escapes project_root: {p}"
        if raw_agent not in ("mike", "user"):
            for p in target_paths:
                norm = p.replace("\\", "/")
                if "/.agent/vault/" in f"/{norm}" or norm.startswith(".agent/vault/"):
                    return False, f"Only 'mike' may read vault path: {p}"
        return True, "ok"

    if not target_paths:
        return False, "Write tool event has empty target_paths (fail-closed)."

    for p in target_paths:
        if _normalize_rel_path(p, project_root=project_root) is None:
            return False, f"Write target path escapes project_root: {p}"

    if raw_agent == "main" and phase == "Build" and not owner_str and _is_source_write(target_paths):
        return (
            False,
            "Single-writer lock required in Build; run 'pilot writer acquire <agent>' first.",
        )

    if raw_agent != "user":
        for p in target_paths:
            norm = p.replace("\\", "/")
            if any(norm == s or norm.endswith(f"/{s}") for s in _PROTECTED_STATE_FILES):
                return False, f"Agents cannot directly write protected state file: {p}"
            if raw_agent != "mike" and (
                "/.agent/vault/" in f"/{norm}" or norm.startswith(".agent/vault/")
            ):
                return False, f"Only 'mike' may access vault path: {p}"
            if _is_protected_host_path(norm):
                return False, f"Agents cannot modify host hook config: {p}"
            if agent_name == "main" and (
                norm == "tests" or norm.startswith("tests/") or "/tests/" in norm
            ):
                return (
                    False,
                    "Default agent 'main' cannot modify tests/; use 'tester' (Quinn/Eva).",
                )

    if is_orchestrator_only and _is_source_write(target_paths):
        return (
            False,
            f"Agent '{raw_agent}' is orchestrator-only; delegate source edits to a specialist.",
        )

    if is_unknown_or_default and _is_source_write(target_paths):
        return (
            False,
            f"Default/unknown agent '{raw_agent}' cannot write source; delegate to a named writable specialist.",
        )

    write_paths = agent_write_paths

    if write_paths is not None:
        if not write_paths:
            return False, f"Agent '{agent_name}' is read-only on project files."
        if not all(
            _path_allowed(p, write_paths, project_root=project_root)
            for p in target_paths
        ):
            for p in target_paths:
                norm = _normalize_rel_path(p, project_root=project_root) or p.replace(
                    "\\", "/"
                )
                if agent_name != "tester" and (
                    norm == "tests" or norm.startswith("tests/") or "/tests/" in norm
                ):
                    return (
                        False,
                        f"Agent '{agent_name}' cannot write tests/ ({p}); delegate to 'tester' (Quinn/Eva).",
                    )
            return False, f"Agent '{agent_name}' cannot write outside {write_paths}."

    if phase != "Build" and _is_source_write(target_paths):
        return (
            False,
            f"Design freeze: source writes are blocked in phase '{phase}' (must be Build).",
        )

    agent_dir = project_root / ".agent"
    # Protected tests check
    features = read_json(agent_dir / "features.json", {"features": []}).get(
        "features", []
    )
    protected = {
        posixpath.normpath(str(t).replace("\\", "/")).lstrip("./")
        for f in features
        for t in f.get("protected_tests", [])
    }
    for p in target_paths:
        norm = _normalize_rel_path(p, project_root=project_root) or p.replace("\\", "/")
        if norm in protected or any(norm.endswith(f"/{pt}") for pt in protected):
            return False, f"Blocked modification to protected test: {p}"

    # Single-writer check
    if (
        phase == "Build"
        and _is_source_write(target_paths)
        and "single_writer_owner" in state
    ):
        owner = state.get("single_writer_owner")
        if not owner:
            return (
                False,
                "Single-writer lock required in Build; run 'pilot writer acquire <agent>' first.",
            )
        owner_resolved = resolve_specialist_name(str(owner))
        if raw_agent != owner and agent_name != owner_resolved:
            return (
                False,
                f"Single-writer lock held by '{owner}'; '{raw_agent}' cannot write source.",
            )

    if (
        phase == "Build"
        and _is_source_write(target_paths)
        and int(state.get("consecutive_verify_failures") or 0) >= 3
        and agent_name not in ("debugger", "tester", "user")
    ):
        return (
            False,
            "Stop-loss: 3 consecutive verify failures; escalate to 'debugger' or run 'pilot verify' / 'pilot cycle hotfix' to reset.",
        )

    # Blast-radius check when active handoff scopes target files
    blast_files = state.get("blast_radius_files")
    if (
        isinstance(blast_files, list)
        and blast_files
        and phase == "Build"
        and _is_source_write(target_paths)
        and not all(
            _path_allowed(p, [str(x) for x in blast_files], project_root=project_root)
            for p in target_paths
        )
    ):
        return (
            False,
            f"Blast-radius guard: write outside scoped handoff files {blast_files}.",
        )

    return True, "ok"


_HOOK_CONFIG_PATHS = (
    ".claude/settings.json",
    ".codex/config.toml",
    ".codex/hooks.json",
    ".agents/hooks.json",
)
_PROTECTED_HOST_PREFIXES = (
    ".claude/",
    ".codex/",
    ".agents/hooks",
    ".agents/agents/",
    ".agents/rules/",
    ".agents/workflows/",
)
_PROTECTED_HOST_FILES = ("CLAUDE.md", "AGENTS.md")


def _is_protected_host_path(norm_path: str) -> bool:
    return (
        any(norm_path == h or norm_path.endswith(f"/{h}") for h in _HOOK_CONFIG_PATHS)
        or any(f"/{prefix}" in f"/{norm_path}" for prefix in _PROTECTED_HOST_PREFIXES)
        or any(
            norm_path == hf or norm_path.endswith(f"/{hf}")
            for hf in _PROTECTED_HOST_FILES
        )
    )


def run_post_tool_sensors(project_root: Path, event: dict[str, Any]) -> list[str]:
    """Run fast deterministic PostToolUse sensors (Python syntax, hook integrity, AI slop)."""
    if not bool(event.get("is_write", False)):
        return []
    warnings: list[str] = []
    agent_name = str(event.get("agent_name") or "").lower()
    root_resolved = project_root.resolve()
    from pilot.slop import scan_ai_slop

    for p in event.get("target_paths") or []:
        norm = str(p).replace("\\", "/")
        if agent_name != "user" and any(
            norm == h or norm.endswith(f"/{h}") for h in _HOOK_CONFIG_PATHS
        ):
            warnings.append(f"Protected hook config modified by '{agent_name}': {p}")
        rel_inside = _normalize_rel_path(str(p), project_root=project_root)
        if rel_inside is None:
            continue
        candidate = root_resolved / rel_inside
        if candidate.suffix == ".py" and candidate.is_file():
            try:
                py_compile.compile(str(candidate), doraise=True)
            except py_compile.PyCompileError as exc:
                warnings.append(f"Python syntax error in {p}: {exc.msg}")
        if candidate.is_file():
            for item in scan_ai_slop(root_resolved, paths=[candidate]):
                warnings.append(
                    f"AI slop ({item['kind']}) in {item['file']}:{item['line']}: {item['detail']}"
                )
    return warnings
