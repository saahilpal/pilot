"""Synapse (synap-git) integration, MCP config generator, and compact repo-map fallback."""

from __future__ import annotations

import ast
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


def build_ranked_repo_map(repo_root: Path, max_bytes: int = 4096) -> str:
    """Build an AST symbol + import-graph PageRank repo map within max_bytes."""
    files = build_fallback_repo_map(repo_root, max_files=200)
    py_files = [f for f in files if f.endswith(".py")]
    if not py_files:
        return "\n".join(files)[:max_bytes]

    symbols: dict[str, list[str]] = {}
    imports_map: dict[str, set[str]] = {f: set() for f in py_files}
    stem_to_file = {Path(f).stem: f for f in py_files}

    for rel in py_files:
        try:
            tree = ast.parse(
                (repo_root / rel).read_text(encoding="utf-8", errors="replace")
            )
        except SyntaxError:
            symbols[rel] = []
            continue
        sigs: list[str] = []
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                sigs.append(f"class {node.name}")
            elif isinstance(
                node, (ast.FunctionDef, ast.AsyncFunctionDef)
            ) and not node.name.startswith("_"):
                sigs.append(f"def {node.name}()")
        symbols[rel] = sigs[:12]

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    mod = alias.name.split(".")[-1]
                    if mod in stem_to_file and stem_to_file[mod] != rel:
                        imports_map[rel].add(stem_to_file[mod])
            elif isinstance(node, ast.ImportFrom) and node.module:
                mod = node.module.split(".")[-1]
                if mod in stem_to_file and stem_to_file[mod] != rel:
                    imports_map[rel].add(stem_to_file[mod])

    # Lightweight 10-iteration PageRank over import graph
    n = len(py_files)
    ranks = {f: 1.0 / n for f in py_files}
    for _ in range(10):
        next_ranks = {f: 0.15 / n for f in py_files}
        for src, targets in imports_map.items():
            if targets:
                share = 0.85 * ranks[src] / len(targets)
                for dst in targets:
                    next_ranks[dst] += share
            else:
                share = 0.85 * ranks[src] / n
                for dst in py_files:
                    next_ranks[dst] += share
        ranks = next_ranks

    ranked = sorted(py_files, key=lambda f: ranks[f], reverse=True)
    out_lines: list[str] = []
    used_bytes = 0
    for rel in ranked:
        sigs = ", ".join(symbols.get(rel, []))
        line = f"{rel}: {sigs}" if sigs else rel
        line_bytes = len(line.encode("utf-8")) + 1
        if used_bytes + line_bytes > max_bytes:
            break
        out_lines.append(line)
        used_bytes += line_bytes
    return "\n".join(out_lines)


def _module_name_for_rel(rel: str) -> str:
    if rel.endswith("/__init__.py"):
        return rel[:-12].replace("/", ".")
    if rel.endswith(".py"):
        return rel[:-3].replace("/", ".")
    return rel.replace("/", ".")


def _file_references_target(
    tree: ast.AST, rel: str, target_mod: str, target_parent: str, target_stem: str
) -> bool:
    rel_parts = Path(rel).parent.parts
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == target_mod or alias.name.startswith(target_mod + "."):
                    return True
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level > 0:
                base_parts = rel_parts[: len(rel_parts) - (node.level - 1)]
                mod = ".".join([*base_parts, mod]) if mod else ".".join(base_parts)
            if mod == target_mod or mod.startswith(target_mod + "."):
                return True
            if mod == target_parent and any(
                alias.name == target_stem for alias in node.names
            ):
                return True
    return False


def analyze_blast_impact(repo_root: Path, target_file: str) -> dict[str, Any]:
    """Find project modules and test files that import or reference target_file."""
    p = Path(target_file)
    target_rel = (
        p.resolve().relative_to(repo_root.resolve()).as_posix()
        if p.is_absolute()
        else target_file.replace("\\", "/").lstrip("./")
    )
    target_mod = _module_name_for_rel(target_rel)
    target_parent = target_mod.rpartition(".")[0]
    target_stem = Path(target_rel).stem

    dependents: list[str] = []
    targeted_tests: list[str] = []
    for rel in build_fallback_repo_map(repo_root, max_files=1000):
        if not rel.endswith(".py") or rel == target_rel:
            continue
        try:
            tree = ast.parse(
                (repo_root / rel).read_text(encoding="utf-8", errors="replace")
            )
        except SyntaxError:
            continue
        if _file_references_target(tree, rel, target_mod, target_parent, target_stem):
            if rel.startswith("tests/") or Path(rel).name.startswith("test_"):
                targeted_tests.append(rel)
            else:
                dependents.append(rel)

    return {
        "target": target_rel,
        "dependents": sorted(dependents),
        "targeted_tests": sorted(targeted_tests),
    }
