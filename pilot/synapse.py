"""Synapse (synap-git) integration, MCP config generator, and compact repo-map fallback."""

from __future__ import annotations

import json
import shutil
import tomllib
from pathlib import Path
from typing import Any

from pilot.storage import project_lock, read_json, write_json_atomic


def detect_synapse() -> bool:
    """Return True if `synap` CLI is installed."""
    return shutil.which("synap") is not None


def build_synapse_mcp_entry() -> dict[str, Any]:
    """Return standard MCP server config for Synapse across Claude Code, Codex, and agy."""
    return {"command": "synap", "args": ["mcp"]}


def build_fallback_repo_map(repo_root: Path, max_files: int = 200) -> list[str]:
    """Build a compact file list fallback when Synapse is declined or unsupported."""
    ignore = {".git", ".agent", ".synap", "__pycache__", "node_modules", ".venv"}
    files: list[str] = []
    for path in sorted(repo_root.rglob("*")):
        if any(part in ignore for part in path.parts):
            continue
        if path.is_file():
            files.append(path.relative_to(repo_root).as_posix())
            if len(files) >= max_files:
                break
    return files


def should_offer_synapse(agent_dir: Path) -> bool:
    """Return True if Synapse has not yet been offered in this project."""
    state = read_json(agent_dir / "state.json", {})
    return not bool(state.get("synapse_offered"))


def record_synapse_choice(agent_dir: Path, *, accepted: bool) -> dict[str, Any]:
    """Persist the user's one-time Synapse choice in .agent/state.json."""
    with project_lock(agent_dir):
        state_path = agent_dir / "state.json"
        state = read_json(state_path, {})
        state["synapse_offered"] = True
        state["synapse_enabled"] = bool(accepted)
        write_json_atomic(state_path, state)
        return state


def _merge_json_mcp_config(config_path: Path) -> Path:
    """Merge the Synapse MCP server entry into a JSON MCP config file."""
    data = read_json(config_path, {}) if config_path.exists() else {}
    if not isinstance(data, dict):
        data = {}
    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        servers = {}
        data["mcpServers"] = servers
    servers["synap"] = build_synapse_mcp_entry()
    write_json_atomic(config_path, data)
    return config_path


def _merge_codex_mcp_config(config_path: Path) -> Path:
    """Merge the Synapse MCP server entry into .codex/config.toml."""
    config_path.parent.mkdir(parents=True, exist_ok=True)
    existing = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
    if existing.strip():
        parsed = tomllib.loads(existing)
        if (
            isinstance(parsed.get("mcp_servers"), dict)
            and "synap" in parsed["mcp_servers"]
        ):
            return config_path

    entry = build_synapse_mcp_entry()
    args_toml = json.dumps(entry["args"])
    block = f'[mcp_servers.synap]\ncommand = "{entry["command"]}"\nargs = {args_toml}\n'
    prefix = (
        ""
        if not existing
        else (existing if existing.endswith("\n") else existing + "\n")
    )
    if prefix and not prefix.endswith("\n\n"):
        prefix += "\n"
    config_path.write_text(prefix + block, encoding="utf-8")
    return config_path


_JSON_MCP_PATHS = {
    "claude": ".mcp.json",
    "agy": ".agents/mcp_config.json",
}


def register_synapse_mcp_for_apps(project_root: Path, apps: list[str]) -> list[Path]:
    """Write or merge Synapse MCP config for each requested host app."""
    written: list[Path] = []
    for app in apps:
        if app in _JSON_MCP_PATHS:
            written.append(_merge_json_mcp_config(project_root / _JSON_MCP_PATHS[app]))
        elif app == "codex":
            written.append(
                _merge_codex_mcp_config(project_root / ".codex" / "config.toml")
            )
        else:
            raise ValueError(f"Unsupported app for Synapse MCP registration: {app}")
    return written


def ensure_synap_git_excluded(repo_root: Path) -> Path:
    """Ensure .synap/ is listed in .git/info/exclude without duplicating entries."""
    exclude_path = repo_root / ".git" / "info" / "exclude"
    exclude_path.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude_path.read_text(encoding="utf-8") if exclude_path.exists() else ""
    lines = {line.strip() for line in existing.splitlines()}
    if ".synap/" not in lines:
        prefix = (
            ""
            if not existing
            else (existing if existing.endswith("\n") else existing + "\n")
        )
        exclude_path.write_text(prefix + ".synap/\n", encoding="utf-8")
    return exclude_path


def plan_targeted_reads(
    repo_root: Path,
    query_terms: list[str],
    max_files: int = 200,
) -> list[str]:
    """Return repo-relative paths from the fallback map matching any query term."""
    terms = [term.strip().lower() for term in query_terms if term.strip()]
    if not terms:
        return []
    candidates = build_fallback_repo_map(repo_root, max_files=max_files)
    return [
        rel_path
        for rel_path in candidates
        if any(term in rel_path.lower() for term in terms)
    ]
