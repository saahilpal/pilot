"""Synapse (synap-git) integration, MCP config generator, and compact repo-map fallback."""

from __future__ import annotations

import ast
import collections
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


def _module_name_for_rel(rel: str) -> str:
    if rel.endswith("/__init__.py"):
        return rel[:-12].replace("/", ".")
    if rel.endswith(".py"):
        return rel[:-3].replace("/", ".")
    return rel.replace("/", ".")


_AST_IMPORT_CACHE: dict[
    tuple[str, int], tuple[list[str], list[tuple[bool, str, list[str], int]]]
] = {}


def _extract_file_ast_info(
    full_path: Path,
) -> tuple[list[str], list[tuple[bool, str, list[str], int]]]:
    """Parse a Python file with an mtime-keyed cache, returning (sigs, import_specs)."""
    try:
        mtime_ns = full_path.stat().st_mtime_ns
    except OSError:
        return ([], [])
    cache_key = (str(full_path), mtime_ns)
    cached = _AST_IMPORT_CACHE.get(cache_key)
    if cached is not None:
        return cached
    try:
        tree = ast.parse(full_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError):
        return ([], [])

    sigs: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            sigs.append(f"class {node.name}")
        elif isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef)
        ) and not node.name.startswith("_"):
            sigs.append(f"def {node.name}()")

    specs: list[tuple[bool, str, list[str], int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            specs.append((False, "", [a.name for a in node.names], 0))
        elif isinstance(node, ast.ImportFrom):
            specs.append(
                (True, node.module or "", [a.name for a in node.names], node.level)
            )

    result = (sigs[:12], specs)
    _AST_IMPORT_CACHE[cache_key] = result
    return result


def _resolve_import_targets(
    rel: str,
    specs: list[tuple[bool, str, list[str], int]],
    mod_to_file: dict[str, str],
) -> set[str]:
    """Resolve AST import specs for rel into repo-relative Python file paths."""
    targets: set[str] = set()
    rel_parts = Path(rel).parent.parts
    for is_from, mod_str, names, level in specs:
        if not is_from:
            for name in names:
                cur = name
                while cur:
                    target = mod_to_file.get(cur)
                    if target and target != rel:
                        targets.add(target)
                        break
                    cur = cur.rpartition(".")[0]
        else:
            mod = mod_str
            if level > 0:
                base_parts = rel_parts[: max(0, len(rel_parts) - (level - 1))]
                mod = ".".join([*base_parts, mod]) if mod else ".".join(base_parts)
            if mod in mod_to_file and mod_to_file[mod] != rel:
                targets.add(mod_to_file[mod])
            for name in names:
                cand = f"{mod}.{name}" if mod else name
                if cand in mod_to_file and mod_to_file[cand] != rel:
                    targets.add(mod_to_file[cand])
    return targets


def _load_repo_map_cache(
    agent_dir: Path, fingerprint: list[list[Any]]
) -> dict[str, Any] | None:
    if not agent_dir.is_dir():
        return None
    cache_path = agent_dir / ".repo_map_cache.json"
    if not cache_path.is_file():
        return None
    try:
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(cached, dict) or cached.get("fingerprint") != fingerprint:
        return None
    return cached


def build_ranked_repo_map(repo_root: Path, max_bytes: int = 4096) -> str:
    """Build an AST symbol + import-graph PageRank repo map within max_bytes."""
    files = build_fallback_repo_map(repo_root, max_files=10000)
    py_files = [f for f in files if f.endswith(".py")]
    if not py_files:
        return "\n".join(files)[:max_bytes]

    fingerprint: list[list[Any]] = []
    for rel in py_files:
        try:
            mtime_ns = (repo_root / rel).stat().st_mtime_ns
        except OSError:
            mtime_ns = 0
        fingerprint.append([rel, mtime_ns])

    agent_dir = repo_root / ".agent"
    cached = _load_repo_map_cache(agent_dir, fingerprint)
    if cached is not None:
        rendered_map = cached.get("rendered")
        if isinstance(rendered_map, dict) and str(max_bytes) in rendered_map:
            return str(rendered_map[str(max_bytes)])

    symbols: dict[str, list[str]] = {}
    imports_map: dict[str, set[str]] = {f: set() for f in py_files}
    mod_to_file = {_module_name_for_rel(f): f for f in py_files}
    ast_payload: dict[str, list[Any]] = {}
    cached_ast = cached.get("ast") if isinstance(cached, dict) else None

    for rel in py_files:
        if (
            isinstance(cached_ast, dict)
            and isinstance(cached_ast.get(rel), list)
            and len(cached_ast[rel]) == 2
        ):
            sigs, specs = cached_ast[rel]
        else:
            sigs, specs = _extract_file_ast_info(repo_root / rel)
        symbols[rel] = list(sigs)
        imports_map[rel] = _resolve_import_targets(rel, specs, mod_to_file)
        ast_payload[rel] = [list(sigs), [list(s) for s in specs]]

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
    result = "\n".join(out_lines)

    if agent_dir.is_dir():
        prev_rendered = (
            dict(cached.get("rendered", {}))
            if isinstance(cached, dict) and isinstance(cached.get("rendered"), dict)
            else {}
        )
        prev_rendered[str(max_bytes)] = result
        try:
            write_json_atomic(
                agent_dir / ".repo_map_cache.json",
                {
                    "fingerprint": fingerprint,
                    "ast": ast_payload,
                    "rendered": prev_rendered,
                },
            )
        except OSError:
            pass
    return result


def analyze_blast_impact(repo_root: Path, target_file: str) -> dict[str, Any]:
    """Find project modules and test files transitively importing target_file."""
    p = Path(target_file)
    target_rel = (
        p.resolve().relative_to(repo_root.resolve()).as_posix()
        if p.is_absolute()
        else target_file.replace("\\", "/").lstrip("./")
    )
    py_files = [
        rel
        for rel in build_fallback_repo_map(repo_root, max_files=10000)
        if rel.endswith(".py")
    ]
    mod_to_file = {_module_name_for_rel(f): f for f in py_files}
    rev_deps: dict[str, set[str]] = {f: set() for f in py_files}

    for rel in py_files:
        _, specs = _extract_file_ast_info(repo_root / rel)
        for dep in _resolve_import_targets(rel, specs, mod_to_file):
            rev_deps.setdefault(dep, set()).add(rel)

    visited: set[str] = set()
    queue: collections.deque[str] = collections.deque([target_rel])
    while queue:
        cur = queue.popleft()
        for importer in rev_deps.get(cur, ()):
            if importer != target_rel and importer not in visited:
                visited.add(importer)
                queue.append(importer)

    dependents: list[str] = []
    targeted_tests: list[str] = []
    for rel in visited:
        if rel.startswith("tests/") or Path(rel).name.startswith("test_"):
            targeted_tests.append(rel)
        else:
            dependents.append(rel)

    return {
        "target": target_rel,
        "dependents": sorted(dependents),
        "targeted_tests": sorted(targeted_tests),
    }
