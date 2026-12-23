"""Synapse (synap-git) integration, MCP config generator, and compact repo-map fallback."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any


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
