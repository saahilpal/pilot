"""Verifier: runs project tests, guards protected tests, and updates features.json."""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path
from typing import Any

from pilot.security import build_clean_env
from pilot.slop import scan_ai_slop
from pilot.storage import (
    project_lock,
    read_json,
    regenerate_views,
    verify_state_integrity,
    write_json_atomic,
)


def snapshot_protected_tests(repo_root: Path) -> dict[str, str]:
    """Return {relative_path: sha256} for all protected test files."""
    features = read_json(repo_root / ".agent" / "features.json", {"features": []}).get(
        "features", []
    )
    hashes: dict[str, str] = {}
    for feat in features:
        for rel in feat.get("protected_tests", []):
            p = repo_root / rel
            if p.exists():
                hashes[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return hashes


def check_protected_tests_intact(
    repo_root: Path, baseline: dict[str, str]
) -> list[str]:
    """Return list of protected test violations (missing or modified)."""
    violations: list[str] = []
    for rel, expected_sha in baseline.items():
        p = repo_root / rel
        if not p.exists():
            violations.append(f"Protected test deleted: {rel}")
            continue
        actual = hashlib.sha256(p.read_bytes()).hexdigest()
        if actual != expected_sha:
            violations.append(f"Protected test modified: {rel}")
    return violations


def run_verifier(
    repo_root: Path,
    commands: list[str] | None = None,
    feature_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Run verification commands and mark matching features pass/fail in features.json."""
    agent_dir = repo_root / ".agent"
    integrity_ok, integrity_errors = verify_state_integrity(agent_dir)
    if not integrity_ok:
        raise ValueError("; ".join(integrity_errors))
    state = read_json(agent_dir / "state.json", {})
    cmds = commands if commands is not None else state.get("verify_commands", [])
    if not cmds:
        raise ValueError("No verify_commands configured.")

    results: list[dict[str, Any]] = []
    all_ok = True
    env = build_clean_env()
    for cmd in cmds:
        proc = subprocess.run(
            cmd,
            cwd=str(repo_root),
            shell=True,
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        ok = proc.returncode == 0
        if not ok:
            all_ok = False
        results.append(
            {
                "command": cmd,
                "returncode": proc.returncode,
                "ok": ok,
                "stdout": proc.stdout[-2000:],
                "stderr": proc.stderr[-2000:],
            }
        )

    slop_findings = scan_ai_slop(repo_root)
    slop_ok = len(slop_findings) == 0
    if not slop_ok:
        all_ok = False

    new_status = "pass" if all_ok else "fail"
    with project_lock(agent_dir):
        fdata = read_json(agent_dir / "features.json", {"features": []})
        target_set = set(feature_ids) if feature_ids else None
        for feat in fdata.get("features", []):
            if target_set is None or feat.get("id") in target_set:
                feat["status"] = new_status
        write_json_atomic(agent_dir / "features.json", fdata)
        regenerate_views(agent_dir)

    return {
        "ok": all_ok,
        "status": new_status,
        "results": results,
        "slop_ok": slop_ok,
        "slop_findings": slop_findings[:20],
    }
