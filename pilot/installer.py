"""Cross-platform installer, uninstaller, runtime checks, and size reporting."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from pilot.adapters import get_adapter
from pilot.agents import load_roster, render_agent_md
from pilot.storage import read_json, write_json_atomic
from pilot.synapse import detect_synapse, register_synapse_mcp_for_apps

SUPPORTED_APPS = ("claude", "codex", "agy")
_INDEX_SRC = Path(__file__).resolve().parent / "data" / "index.toml"
_SKILLS_SRC = Path(__file__).resolve().parent / "data" / "skills"


def init_global_layout(global_dir: Path | None = None) -> Path:
    """Initialize ~/.agent/ (or global_dir) with index, 14 specialists, policy, and dirs."""
    target = (Path.home() / ".agent") if global_dir is None else global_dir
    target.mkdir(parents=True, exist_ok=True)
    shutil.copy2(_INDEX_SRC, target / "index.toml")

    for subdir in (
        "skills",
        "history",
        "experts",
        "principles",
        "memory/global",
        "policy",
        "logs",
        *(f"adapters/{app}" for app in SUPPORTED_APPS),
    ):
        (target / subdir).mkdir(parents=True, exist_ok=True)

    if _SKILLS_SRC.is_dir():
        shutil.copytree(
            _SKILLS_SRC, target / "skills", dirs_exist_ok=True, symlinks=False
        )

    lock_path = target / "skills.lock"
    if not lock_path.exists():
        write_json_atomic(lock_path, {"skills": {}})

    policy_path = target / "policy" / "policy.json"
    if not policy_path.exists():
        write_json_atomic(
            policy_path,
            {
                "fail_closed": True,
                "deny_secret_paths": True,
                "allow_internet_agents": ["researcher"],
            },
        )

    for name in load_roster(_INDEX_SRC):
        agent_dir = target / "agents" / name
        (agent_dir / "memory").mkdir(parents=True, exist_ok=True)
        (agent_dir / "AGENT.md").write_text(
            render_agent_md(name), encoding="utf-8"
        )

    return target


def _quote_cmd(parts: list[str]) -> str:
    """Format a Python command list safely for POSIX or Windows shell execution."""
    if os.name == "nt":
        return " ".join(f'"{p}"' if (" " in p or "\t" in p) else p for p in parts)
    return " ".join(shlex.quote(p) if " " in p else p for p in parts)


def _probe_python(cmd: list[str]) -> bool:
    """Return True if cmd runs Python 3.11+ and can import pilot outside repo CWD."""
    proc = subprocess.run(
        [*cmd, "-c", "import sys, pilot; assert sys.version_info >= (3, 11)"],
        cwd=tempfile.gettempdir(),
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode == 0


def detect_python_command() -> str | None:
    """Find a Python 3.11+ executable that can import pilot (pipx, uv, venv, spaces)."""
    candidates = ([sys.executable], ["python3"], ["python"], ["py", "-3"])
    for cmd in candidates:
        if not cmd[0]:
            continue
        if Path(cmd[0]).is_absolute() or shutil.which(cmd[0]):
            if _probe_python(cmd):
                return _quote_cmd(cmd)
    if sys.version_info >= (3, 11):
        return _quote_cmd([sys.executable])
    return None


def detect_node() -> bool:
    """Return True if Node.js is available on PATH."""
    return shutil.which("node") is not None


def resolve_hook_runner(python_cmd: str | None = None) -> str:
    """Prefer bare 'pilot' CLI on PATH when runnable outside repo, else '<python> -m pilot.cli'."""
    if python_cmd is not None:
        return "pilot" if python_cmd.strip() == "pilot" else f"{python_cmd} -m pilot.cli"
    if shutil.which("pilot") is not None:
        proc = subprocess.run(
            ["pilot", "--help"],
            cwd=tempfile.gettempdir(),
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            return "pilot"
    py_cmd = detect_python_command()
    if not py_cmd:
        raise RuntimeError("Python 3.11+ is required but was not found.")
    return f"{py_cmd} -m pilot.cli"


_PILOT_BLOCK_RE = re.compile(
    r"<!-- PILOT:START -->.*?<!-- PILOT:END -->\n?", re.DOTALL
)
_LEGACY_PILOT_BLOCK_RE = re.compile(
    r"(?:^|(?<=\n))# Pilot \([^)\n]+\)\n+(?:(?!<!-- PILOT:START -->)[^\n]+(?:\n|$))*\n*"
)
_MERGE_HOOK_JSON_PATHS = frozenset(
    {".claude/settings.json", ".codex/hooks.json", ".agents/hooks.json"}
)
_MERGE_PILOT_MD_PATHS = frozenset({"CLAUDE.md", "AGENTS.md"})
_ALWAYS_LOADED_EXACT = frozenset(
    {
        "CLAUDE.md",
        "AGENTS.md",
        ".claude/settings.json",
        ".codex/hooks.json",
        ".codex/config.toml",
        ".agents/hooks.json",
    }
)


def _is_always_loaded(rel_posix: str) -> bool:
    return rel_posix in _ALWAYS_LOADED_EXACT or rel_posix.startswith(".agents/rules/")


def _merge_hook_json(target_path: Path, new_content: str) -> str:
    """Deep-merge 'hooks' or agy hook-group entries into existing JSON dict if valid."""
    if not target_path.exists():
        return new_content
    try:
        existing = json.loads(target_path.read_text(encoding="utf-8"))
        incoming = json.loads(new_content)
    except (OSError, json.JSONDecodeError):
        return new_content
    if not isinstance(existing, dict) or not isinstance(incoming, dict):
        return new_content
    if "hooks" not in incoming:
        existing = _strip_pilot_hooks(existing, existed=True)
        if "hooks" not in existing:
            existing.pop("fail_closed", None)
    elif isinstance(existing.get("hooks"), dict) and isinstance(incoming.get("hooks"), dict):
        merged_hooks = dict(existing["hooks"])
        merged_hooks.update(incoming["hooks"])
        existing["hooks"] = merged_hooks
    else:
        existing["hooks"] = incoming["hooks"]
    for key, val in incoming.items():
        if key != "hooks":
            existing[key] = val
    return json.dumps(existing, indent=2) + "\n"


_PILOT_MARKER_LINE_RE = re.compile(
    r"(?m)^[ \t]*<!-- PILOT:(?:START|END) -->[ \t]*\r?\n?"
)


def _merge_pilot_markdown(target_path: Path, new_content: str) -> str:
    """Wrap Pilot block in markers and preserve any user-written lines outside it."""
    clean_new = _PILOT_MARKER_LINE_RE.sub("", new_content).strip()
    block = f"<!-- PILOT:START -->\n{clean_new}\n<!-- PILOT:END -->\n"
    if not target_path.exists():
        return block
    existing = target_path.read_text(encoding="utf-8")
    existing = _PILOT_BLOCK_RE.sub("", existing)
    existing = _PILOT_MARKER_LINE_RE.sub("", existing)
    existing = _LEGACY_PILOT_BLOCK_RE.sub(
        lambda m: "" if ("Maya" in m.group(0) or ".agent/" in m.group(0)) else m.group(0),
        existing,
    )
    if existing.strip():
        return f"{existing.rstrip()}\n\n{block}"
    return block


def detect_apps(
    home_dir: Path | None = None,
    project_root: Path | None = None,
    *,
    include_generic: bool = False,
) -> list[str]:
    """Return list of detected supported host apps."""
    home = Path.home() if home_dir is None else home_dir
    proj = Path.cwd() if project_root is None else project_root
    apps = [app for app in SUPPORTED_APPS if get_adapter(app).detect(home, proj)]
    if include_generic and get_adapter("generic").detect(home, proj):
        apps.append("generic")
    return apps


def install_apps(
    project_root: Path,
    apps: list[str],
    manifest_dir: Path | None = None,
    python_cmd: str | None = None,
    global_dir: Path | None = None,
) -> dict[str, Any]:
    """Copy native config files for selected apps, backing up any overwritten files."""
    py_cmd = python_cmd or detect_python_command()
    if not py_cmd:
        raise RuntimeError("Python 3.11+ is required but was not found.")
    adapter_cmd = (
        python_cmd
        if python_cmd is not None
        else ("pilot" if resolve_hook_runner() == "pilot" else py_cmd)
    )

    if global_dir is not None:
        init_global_layout(global_dir)

    mdir = (project_root / ".agent") if manifest_dir is None else manifest_dir
    manifest_path = mdir / "install-manifest.json"
    backup_root = mdir / "install-backups"
    backup_root.mkdir(parents=True, exist_ok=True)

    manifest = read_json(manifest_path, {"files": [], "python_cmd": py_cmd})
    recorded: dict[str, dict[str, Any]] = {e["path"]: e for e in manifest.get("files", [])}
    size_report: dict[str, int] = {}
    total_report: dict[str, int] = {}

    for app in apps:
        adapter = get_adapter(app)
        files = adapter.build_config_files(adapter_cmd, project_root)
        app_always_bytes = 0
        app_total_bytes = 0
        for target_path, content in files.items():
            target_str = str(target_path)
            if target_str not in recorded:
                if target_path.exists():
                    digest = hashlib.sha256(target_str.encode("utf-8")).hexdigest()[:12]
                    rel_safe = f"{target_path.name}.{digest}.bak"
                    bak_path = backup_root / rel_safe
                    shutil.copy2(target_path, bak_path)
                    recorded[target_str] = {"path": target_str, "existed": True, "backup": str(bak_path)}
                else:
                    recorded[target_str] = {"path": target_str, "existed": False, "backup": None}

            rel_posix = target_path.relative_to(project_root).as_posix()
            final_content = content
            if rel_posix in _MERGE_HOOK_JSON_PATHS:
                final_content = _merge_hook_json(target_path, content)
            elif rel_posix in _MERGE_PILOT_MD_PATHS:
                final_content = _merge_pilot_markdown(target_path, content)

            target_path.parent.mkdir(parents=True, exist_ok=True)
            with target_path.open("w", encoding="utf-8", newline="\n") as fh:
                fh.write(final_content)
            written_bytes = len(final_content.encode("utf-8"))
            app_total_bytes += written_bytes
            if _is_always_loaded(rel_posix):
                app_always_bytes += written_bytes
        size_report[app] = app_always_bytes
        total_report[app] = app_total_bytes

    manifest["python_cmd"] = py_cmd
    manifest["apps"] = sorted(set(manifest.get("apps", [])) | set(apps))
    manifest["files"] = list(recorded.values())
    write_json_atomic(manifest_path, manifest)

    state = read_json(project_root / ".agent" / "state.json", {})
    synapse_apps = [a for a in apps if a in ("claude", "codex", "agy")]
    synapse_paths: list[str] = []
    if synapse_apps and (detect_synapse() or state.get("synapse_enabled")):
        synapse_paths = [
            str(p) for p in register_synapse_mcp_for_apps(project_root, synapse_apps)
        ]

    result: dict[str, Any] = {
        "apps": apps,
        "python_cmd": py_cmd,
        "node_available": detect_node(),
        "always_loaded_bytes": size_report,
        "total_installed_bytes": total_report,
        "manifest": str(manifest_path),
    }
    if synapse_paths:
        result["synapse_mcp_paths"] = synapse_paths
    if global_dir is not None:
        result["global_dir"] = str(global_dir)
    return result


def _is_pilot_hook_cmd(command: str) -> bool:
    return "pilot.cli hook" in command or "pilot hook" in command


def _strip_pilot_entries(events_map: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """Strip Pilot hook commands from an event-name -> hook-list mapping."""
    cleaned: dict[str, Any] = {}
    removed = 0
    for event_name, entries in events_map.items():
        if not isinstance(entries, list):
            cleaned[event_name] = entries
            continue
        kept_entries: list[Any] = []
        for item in entries:
            if isinstance(item, dict):
                cmd = item.get("command")
                if isinstance(cmd, str) and _is_pilot_hook_cmd(cmd):
                    removed += 1
                    continue
                sub_hooks = item.get("hooks")
                if isinstance(sub_hooks, list):
                    kept_sub = [
                        h
                        for h in sub_hooks
                        if not (
                            isinstance(h, dict)
                            and isinstance(h.get("command"), str)
                            and _is_pilot_hook_cmd(h["command"])
                        )
                    ]
                    removed += len(sub_hooks) - len(kept_sub)
                    if kept_sub:
                        new_item = dict(item)
                        new_item["hooks"] = kept_sub
                        kept_entries.append(new_item)
                    continue
            kept_entries.append(item)
        if kept_entries:
            cleaned[event_name] = kept_entries
    return cleaned, removed


def _strip_pilot_hooks(data: dict[str, Any], *, existed: bool) -> dict[str, Any]:
    """Remove only Pilot hook commands from legacy 'hooks' or named hook groups."""
    out = dict(data)
    hooks = out.get("hooks")
    if isinstance(hooks, dict):
        new_hooks, _ = _strip_pilot_entries(hooks)
        if new_hooks:
            out["hooks"] = new_hooks
        else:
            out.pop("hooks", None)
            if not existed and set(out.keys()) == {"fail_closed"}:
                out.pop("fail_closed", None)

    for group_name, group_val in list(out.items()):
        if group_name == "hooks" or not isinstance(group_val, dict):
            continue
        cleaned_group, removed = _strip_pilot_entries(group_val)
        if removed > 0:
            if any(isinstance(v, list) for v in cleaned_group.values()):
                out[group_name] = cleaned_group
            else:
                out.pop(group_name, None)
    return out


def uninstall_apps(project_root: Path, manifest_dir: Path | None = None) -> dict[str, Any]:
    """Restore backed-up files and remove newly created files recorded in install-manifest.json."""
    mdir = (project_root / ".agent") if manifest_dir is None else manifest_dir
    manifest_path = mdir / "install-manifest.json"
    manifest = read_json(manifest_path, None)
    if not manifest:
        return {"restored": [], "removed": []}

    restored: list[str] = []
    removed: list[str] = []
    root_res = project_root.resolve()
    for entry in manifest.get("files", []):
        target = Path(entry["path"])
        try:
            rel_posix = target.resolve().relative_to(root_res).as_posix()
        except ValueError:
            rel_posix = target.name
        bak = Path(entry["backup"]) if entry.get("backup") else None
        existed = bool(entry.get("existed"))

        if rel_posix in _MERGE_PILOT_MD_PATHS and target.exists():
            stripped = _PILOT_BLOCK_RE.sub("", target.read_text(encoding="utf-8"))
            stripped = _PILOT_MARKER_LINE_RE.sub("", stripped).strip()
            if bak is not None:
                bak.unlink(missing_ok=True)
            if not existed and not stripped:
                target.unlink()
                removed.append(str(target))
            else:
                with target.open("w", encoding="utf-8", newline="\n") as fh:
                    fh.write((stripped + "\n") if stripped else "")
                if existed:
                    restored.append(str(target))
            continue

        if rel_posix in _MERGE_HOOK_JSON_PATHS and target.exists():
            try:
                parsed = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                parsed = None
            if isinstance(parsed, dict):
                cleaned = _strip_pilot_hooks(parsed, existed=existed)
                if bak is not None:
                    bak.unlink(missing_ok=True)
                if not existed and not cleaned:
                    target.unlink()
                    removed.append(str(target))
                else:
                    with target.open("w", encoding="utf-8", newline="\n") as fh:
                        fh.write(json.dumps(cleaned, indent=2) + "\n")
                    if existed:
                        restored.append(str(target))
                continue

        if existed and bak is not None and bak.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(bak, target)
            bak.unlink(missing_ok=True)
            restored.append(str(target))
        elif not existed and target.exists():
            target.unlink()
            removed.append(str(target))

    from pilot.skills import sync_active_skills

    sync_active_skills(project_root, [])
    (mdir / ".loaded_skills.json").unlink(missing_ok=True)
    manifest_path.unlink(missing_ok=True)
    for rel_dir in (
        ".claude/commands",
        ".claude/agents",
        ".claude/skills",
        ".claude",
        ".codex/agents",
        ".codex",
        ".agents/workflows",
        ".agents/rules",
        ".agents/agents",
        ".agents/skills",
        ".agents",
        ".agent/install-backups",
    ):
        d = project_root / rel_dir
        if d.is_dir():
            for sub in sorted(d.rglob("*"), key=lambda p: len(p.parts), reverse=True):
                if sub.is_dir():
                    try:
                        sub.rmdir()
                    except OSError:
                        pass
            try:
                d.rmdir()
            except OSError:
                pass
    return {"restored": restored, "removed": removed}


def update_apps(
    project_root: Path,
    global_dir: Path | None = None,
    manifest_dir: Path | None = None,
) -> dict[str, Any]:
    """Normalize install-manifest.json to project_root and re-run install_apps."""
    root_res = project_root.resolve()
    mdir = (root_res / ".agent") if manifest_dir is None else manifest_dir
    manifest_path = mdir / "install-manifest.json"
    manifest = read_json(manifest_path, None)
    pruned = 0
    apps: list[str] = []
    if isinstance(manifest, dict):
        kept: list[dict[str, Any]] = []
        for entry in manifest.get("files", []):
            raw_path = entry.get("path") if isinstance(entry, dict) else None
            if not raw_path:
                pruned += 1
                continue
            try:
                Path(raw_path).resolve().relative_to(root_res)
                kept.append(entry)
            except ValueError:
                pruned += 1
        if pruned:
            manifest["files"] = kept
            write_json_atomic(manifest_path, manifest)
        apps = [
            str(a)
            for a in manifest.get("apps", [])
            if str(a) in SUPPORTED_APPS or str(a) == "generic"
        ]
    if not apps:
        apps = detect_apps(project_root=project_root) or ["generic"]
    res = install_apps(
        project_root, apps, manifest_dir=manifest_dir, global_dir=global_dir
    )
    res["pruned_manifest_entries"] = pruned
    return res


_WINDOWS_INCOMPATIBLE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"(?:^|\s)bash\s"),
        "Uses Unix 'bash ' command which may not be available on native Windows.",
    ),
    (
        re.compile(r"(?:^|\s)sh\s"),
        "Uses Unix 'sh ' command which may not be available on native Windows.",
    ),
    (
        re.compile(r"/tmp/"),
        "References '/tmp/' path which does not exist on native Windows.",
    ),
    (
        re.compile(r"#!/bin/bash"),
        "Uses '#!/bin/bash' shebang which is not portable to native Windows.",
    ),
)


def check_windows_hook_compatibility(command: str) -> tuple[bool, list[str]]:
    """Check a hook command for shell-only constructs incompatible with Windows."""
    warnings = [
        message
        for pattern, message in _WINDOWS_INCOMPATIBLE_PATTERNS
        if pattern.search(command)
    ]
    return len(warnings) == 0, warnings
