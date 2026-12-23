"""Skill screening, static safety scanning, telemetry-free npx skills, and lock/rollback."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from pilot.security import build_clean_env
from pilot.storage import read_json, write_json_atomic

PERMISSIVE_LICENSES = frozenset(
    {"MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC"}
)
_RISKY_PATTERNS = (
    re.compile(r"ignore\s+(all\s+)?previous\s+instructions", re.IGNORECASE),
    re.compile(r"\bcurl\b.*\|\s*(sh|bash)\b", re.IGNORECASE),
    re.compile(r"\brm\s+-rf\s+/", re.IGNORECASE),
    re.compile(r"cat\s+.*\.env\b", re.IGNORECASE),
)


def screen_skill_metadata(meta: dict[str, Any]) -> tuple[bool, list[str]]:
    """Screen a skill candidate before installation (500+ stars, <=90d active, permissive license)."""
    reasons: list[str] = []
    if int(meta.get("stars", 0)) < 500:
        reasons.append("Fewer than 500 GitHub stars.")
    if int(meta.get("days_since_update", 999)) > 90:
        reasons.append("Not active in the last 3 months (>90 days).")
    if str(meta.get("license", "")) not in PERMISSIVE_LICENSES:
        reasons.append(f"Non-permissive or missing license: {meta.get('license')}")
    return (len(reasons) == 0, reasons)


def scan_skill_content(skill_dir: Path) -> list[str]:
    """Static-scan SKILL.md and any bundled scripts for risky instructions or commands."""
    findings: list[str] = []
    for path in sorted(skill_dir.rglob("*")):
        if not path.is_file():
            continue
        if path.suffix.lower() not in {".md", ".sh", ".py", ".js", ".ts", ".ps1"}:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for pat in _RISKY_PATTERNS:
            if pat.search(text):
                findings.append(f"{path.name}: matched risky pattern '{pat.pattern}'")
    return findings


def build_npx_skills_env() -> dict[str, str]:
    """Return clean env with npx skills telemetry opt-out variables set."""
    env = build_clean_env()
    env["DISABLE_TELEMETRY"] = "1"
    env["SKILLS_NO_TELEMETRY"] = "1"
    env["DO_NOT_TRACK"] = "1"
    return env


def run_npx_skills(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    """Run `npx --yes skills <args>` with telemetry disabled."""
    return subprocess.run(
        ["npx", "--yes", "skills", *args],
        cwd=str(cwd),
        env=build_npx_skills_env(),
        capture_output=True,
        text=True,
        check=False,
    )


def record_skill_lock(
    lock_path: Path,
    name: str,
    repo: str,
    commit: str,
    scan_ok: bool,
    prev_commit: str | None = None,
) -> dict[str, Any]:
    """Pin an installed skill's repo, commit hash, and scan result in skills.lock."""
    data = read_json(lock_path, {"skills": {}})
    entry: dict[str, Any] = {
        "repo": repo,
        "commit": commit,
        "scan_ok": scan_ok,
    }
    if prev_commit is not None:
        entry["prev_commit"] = prev_commit
    data.setdefault("skills", {})[name] = entry
    write_json_atomic(lock_path, data)
    return data["skills"][name]


def _tokenize(text: str) -> set[str]:
    """Extract lowercase alphanumeric tokens from text."""
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def _parse_semver(tag: str) -> tuple[int, int, int] | None:
    """Parse strict X.Y.Z semver tag into integer tuple, or None if invalid."""
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", tag.strip())
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def _copy_dir_no_symlinks(src: Path, dst: Path) -> None:
    """Replace dst with a copy of src without creating symlinks."""
    if dst.exists():
        shutil.rmtree(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, dst, symlinks=False, ignore_dangling_symlinks=True)


def check_skill_overlap(
    new_name: str, new_desc: str, installed: dict[str, str]
) -> list[str]:
    """Return installed skill names with exact name match or >=50% keyword overlap."""
    normalized_name = new_name.strip().lower()
    new_tokens = _tokenize(new_desc)
    overlaps: list[str] = []
    for inst_name, inst_desc in installed.items():
        if inst_name.strip().lower() == normalized_name:
            overlaps.append(inst_name)
            continue
        inst_tokens = _tokenize(inst_desc)
        if not new_tokens or not inst_tokens:
            continue
        overlap_ratio = len(new_tokens & inst_tokens) / min(
            len(new_tokens), len(inst_tokens)
        )
        if overlap_ratio >= 0.5:
            overlaps.append(inst_name)
    return overlaps


def check_always_loaded_budget(
    current_bytes: int, new_bytes: int, max_bytes: int = 16384
) -> tuple[bool, str]:
    """Check whether adding new_bytes stays within the always-loaded size budget."""
    if current_bytes + new_bytes <= max_bytes:
        return (True, "ok")
    return (
        False,
        "Exceeds always-loaded size budget; remove an unused skill first.",
    )


def should_auto_update(current_tag: str, new_tag: str) -> bool:
    """Return True only when both tags are valid X.Y.Z with same X.Y and new Z > old Z."""
    cur = _parse_semver(current_tag)
    nxt = _parse_semver(new_tag)
    if cur is None or nxt is None:
        return False
    return (nxt[0], nxt[1]) == (cur[0], cur[1]) and nxt[2] > cur[2]


def install_skill_with_history(
    *,
    name: str,
    source_dir: Path,
    skills_dir: Path,
    history_dir: Path,
    lock_path: Path,
    repo: str,
    commit: str,
) -> dict[str, Any]:
    """Scan source_dir, back up any existing version to history_dir, install, and lock."""
    findings = scan_skill_content(source_dir)
    if findings:
        raise ValueError(f"Skill '{name}' failed static scan: {'; '.join(findings)}")

    target_dir = skills_dir / name
    prev_commit: str | None = None
    if target_dir.exists():
        lock_data = read_json(lock_path, {"skills": {}})
        existing_commit = lock_data.get("skills", {}).get(name, {}).get("commit")
        prev_commit = str(existing_commit) if existing_commit else "prev"
        _copy_dir_no_symlinks(target_dir, history_dir / name / prev_commit)

    _copy_dir_no_symlinks(source_dir, target_dir)
    return record_skill_lock(
        lock_path, name, repo, commit, scan_ok=True, prev_commit=prev_commit
    )


def rollback_skill(
    name: str, skills_dir: Path, history_dir: Path, lock_path: Path
) -> dict[str, Any]:
    """Restore the backed-up previous version of a skill and update skills.lock."""
    lock_data = read_json(lock_path, {"skills": {}})
    entry = lock_data.get("skills", {}).get(name, {})
    prev_commit = entry.get("prev_commit")
    skill_history = history_dir / name

    backup_dir: Path | None = None
    if prev_commit and (skill_history / str(prev_commit)).is_dir():
        backup_dir = skill_history / str(prev_commit)
    elif skill_history.is_dir():
        candidates = sorted(
            (p for p in skill_history.iterdir() if p.is_dir()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if candidates:
            backup_dir = candidates[0]
            prev_commit = backup_dir.name

    if backup_dir is None:
        raise FileNotFoundError(f"No backup history found for skill '{name}'")

    _copy_dir_no_symlinks(backup_dir, skills_dir / name)
    return record_skill_lock(
        lock_path,
        name,
        str(entry.get("repo", "")),
        str(prev_commit),
        scan_ok=True,
    )


def jit_select_skills(
    project_needs: list[str], catalog: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Select matching skills from catalog based on project_needs keywords."""
    need_tokens = {tok for need in project_needs for tok in _tokenize(need)}
    if not need_tokens:
        return []

    scored: list[tuple[int, int, dict[str, Any]]] = []
    for idx, item in enumerate(catalog):
        parts = [str(item.get("name", "")), str(item.get("description", ""))]
        for key in ("tags", "keywords"):
            val = item.get(key)
            if isinstance(val, list):
                parts.extend(str(v) for v in val)
        item_tokens = _tokenize(" ".join(parts))
        matches = len(need_tokens & item_tokens)
        if matches > 0:
            scored.append((matches, -idx, item))

    scored.sort(key=lambda row: (row[0], row[1]), reverse=True)
    return [row[2] for row in scored]
