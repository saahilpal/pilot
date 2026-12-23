"""Skill screening, static safety scanning, telemetry-free npx skills, and lock/rollback."""

from __future__ import annotations

import re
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
    lock_path: Path, name: str, repo: str, commit: str, scan_ok: bool
) -> dict[str, Any]:
    """Pin an installed skill's repo, commit hash, and scan result in skills.lock."""
    data = read_json(lock_path, {"skills": {}})
    data.setdefault("skills", {})[name] = {
        "repo": repo,
        "commit": commit,
        "scan_ok": scan_ok,
    }
    write_json_atomic(lock_path, data)
    return data["skills"][name]
