"""Verifier: runs project tests, guards protected tests, and updates features.json."""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path
from typing import Any

from pilot.git_ops import list_changed_source_files
from pilot.memory import promote_recent_failure_episode, record_episode
from pilot.sandbox import detect_sandbox_backend, run_sandboxed
from pilot.security import build_clean_env
from pilot.slop import scan_ai_slop, scan_test_gaming
from pilot.storage import (
    append_event,
    project_lock,
    read_json,
    regenerate_views,
    seal_state_files,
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


def _strip_verbose_ok_lines(text: str, threshold: int = 1200) -> str:
    """Strip verbose '... ok' pass lines when output exceeds threshold so failures stay in tail."""
    if len(text) <= threshold:
        return text
    kept = [
        line
        for line in text.splitlines(keepends=True)
        if not line.rstrip("\r\n").endswith("... ok")
    ]
    return "".join(kept)


def _changed_files_for_slop(repo_root: Path) -> list[Path] | None:
    """Return changed/untracked source Paths in git repos, or None outside git."""
    if not (repo_root / ".git").exists():
        return None
    probe = subprocess.run(
        ["git", "rev-parse", "--is-inside-work-tree"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    if probe.returncode != 0 or probe.stdout.strip() != "true":
        return None
    exts = {".py", ".js", ".ts", ".tsx", ".jsx", ".mjs", ".cjs"}
    rel_paths: set[str] = set()
    status_proc = subprocess.run(
        ["git", "status", "--porcelain", "-uall"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    if status_proc.returncode == 0:
        for line in status_proc.stdout.splitlines():
            if len(line) < 4:
                continue
            raw = line[3:].strip().strip('"')
            if " -> " in raw:
                raw = raw.split(" -> ", 1)[1].strip().strip('"')
            rel_paths.add(raw.replace("\\", "/"))
    diff_proc = subprocess.run(
        ["git", "diff", "--name-only", "HEAD"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    if diff_proc.returncode == 0:
        for line in diff_proc.stdout.splitlines():
            if line.strip():
                rel_paths.add(line.strip().replace("\\", "/"))
    targets: list[Path] = []
    for rel in sorted(rel_paths):
        if rel.startswith((".agent/", ".synap/")):
            continue
        p = repo_root / rel
        if p.is_file() and p.suffix.lower() in exts:
            targets.append(p)
    return targets


def _should_update_feature(
    feat: dict[str, Any],
    repo_root: Path,
    cmds: list[str],
    protected_violations: list[str],
) -> bool:
    """Return True if feat's protected_tests were run/present (or violated)."""
    pts = [
        str(t).replace("\\", "/").lstrip("./") for t in feat.get("protected_tests", [])
    ]
    if not pts:
        return not protected_violations
    if not all((repo_root / pt).is_file() for pt in pts):
        return any(pt in v for pt in pts for v in protected_violations)
    explicit = {
        tok.strip("\"'").replace("\\", "/").lstrip("./")
        for cmd in cmds
        for tok in cmd.split()
        if tok.strip("\"'").endswith(".py") or "tests/" in tok
    }
    if explicit:
        return any(pt in explicit or Path(pt).name in explicit for pt in pts)
    return True


def run_verifier(
    repo_root: Path,
    commands: list[str] | None = None,
    feature_ids: list[str] | None = None,
    protected_tests_baseline: dict[str, str] | None = None,
    use_sandbox: bool = True,
    paths: list[Path] | None = None,
) -> dict[str, Any]:
    """Run verification commands and mark matching features pass/fail in features.json."""
    agent_dir = repo_root / ".agent"
    integrity_ok, integrity_errors = verify_state_integrity(agent_dir)
    if not integrity_ok:
        raise ValueError("; ".join(integrity_errors))
    state = read_json(agent_dir / "state.json", {})
    cmds = commands if commands is not None else state.get("verify_commands", [])
    if not cmds:
        from pilot.session import auto_detect_repo_profile

        suggested = str(
            auto_detect_repo_profile(repo_root).get("suggested_verify") or ""
        )
        if suggested:
            cmds = [suggested]
        else:
            raise ValueError(
                "No verify_commands configured. Add verify_commands to .agent/state.json or run 'pilot setup --auto'."
            )

    results: list[dict[str, Any]] = []
    all_ok = True
    env = build_clean_env()
    use_os_sandbox = (
        use_sandbox and os.name != "nt" and detect_sandbox_backend() is not None
    )
    for cmd in cmds:
        if use_os_sandbox:
            sres = run_sandboxed(repo_root, ["sh", "-c", cmd], allow_network=False)
            returncode = int(sres["returncode"])
            ok = bool(sres["ok"])
            stdout = str(sres["stdout"])
            stderr = str(sres["stderr"])
        else:
            proc = subprocess.run(
                cmd,
                cwd=str(repo_root),
                shell=True,
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            returncode = proc.returncode
            ok = returncode == 0
            stdout = proc.stdout
            stderr = proc.stderr
        if not ok:
            all_ok = False
        clean_stdout = _strip_verbose_ok_lines(stdout)
        clean_stderr = _strip_verbose_ok_lines(stderr)
        results.append(
            {
                "command": cmd,
                "returncode": returncode,
                "ok": ok,
                "sandboxed": use_os_sandbox,
                "stdout": clean_stdout[-2000:],
                "stderr": clean_stderr[-2000:],
            }
        )

    slop_paths = paths if paths is not None else _changed_files_for_slop(repo_root)
    slop_findings = scan_ai_slop(repo_root, paths=slop_paths)
    gaming_findings = scan_test_gaming(repo_root)
    combined_slop = slop_findings + gaming_findings
    slop_ok = len(combined_slop) == 0
    if not slop_ok:
        all_ok = False

    fdata_check = read_json(agent_dir / "features.json", {"features": []})
    protected_violations: list[str] = []
    seen_violations: set[str] = set()
    for feat in fdata_check.get("features", []):
        for rel in feat.get("protected_tests", []):
            if not (repo_root / rel).is_file():
                msg = f"Protected test deleted: {rel}"
                if msg not in seen_violations:
                    protected_violations.append(msg)
                    seen_violations.add(msg)
    baseline = (
        protected_tests_baseline
        if protected_tests_baseline is not None
        else state.get("protected_tests_baseline")
    )
    if isinstance(baseline, dict) and baseline:
        for msg in check_protected_tests_intact(repo_root, baseline):
            if msg not in seen_violations:
                protected_violations.append(msg)
                seen_violations.add(msg)
    if protected_violations:
        all_ok = False

    new_status = "pass" if all_ok else "fail"
    with project_lock(agent_dir):
        fdata = read_json(agent_dir / "features.json", {"features": []})
        target_set = set(feature_ids) if feature_ids else None
        for feat in fdata.get("features", []):
            if target_set is not None:
                if feat.get("id") in target_set:
                    feat["status"] = new_status
            elif _should_update_feature(feat, repo_root, cmds, protected_violations):
                feat["status"] = new_status
        write_json_atomic(agent_dir / "features.json", fdata)
        regenerate_views(agent_dir)
        if (agent_dir / "state.json").is_file() and state.get("phase") == "Build":
            cur_state = read_json(agent_dir / "state.json", {})
            cur_fails = int(cur_state.get("consecutive_verify_failures") or 0)
            if all_ok:
                if cur_fails != 0:
                    cur_state["consecutive_verify_failures"] = 0
                    write_json_atomic(agent_dir / "state.json", cur_state)
                    seal_state_files(agent_dir)
            else:
                cur_state["consecutive_verify_failures"] = cur_fails + 1
                write_json_atomic(agent_dir / "state.json", cur_state)
                seal_state_files(agent_dir)

    if agent_dir.is_dir():
        changed_files = list_changed_source_files(repo_root)
        if not all_ok:
            sig_parts = [
                (r["stderr"] or r["stdout"] or r["command"]).strip()[-300:]
                for r in results
                if not r["ok"]
            ]
            if combined_slop:
                sig_parts.extend(
                    f"{f.get('file')}:{f.get('line')} {f.get('kind')}"
                    for f in combined_slop[:5]
                )
            record_episode(
                agent_dir,
                task="verify",
                error_signature=" | ".join(p for p in sig_parts if p)[:500]
                or "verification failed",
                root_cause="verification failed",
                fix_summary="pending",
                verified=False,
                files=changed_files,
            )
        else:
            promote_recent_failure_episode(agent_dir, files=changed_files)
        run_id = state.get("active_run_id") or "default"
        append_event(
            agent_dir,
            str(run_id),
            "verify",
            {"ok": all_ok, "status": new_status},
        )

    return {
        "ok": all_ok,
        "status": new_status,
        "results": results,
        "slop_ok": slop_ok,
        "slop_findings": combined_slop[:20],
        "test_gaming_findings": gaming_findings[:20],
        "protected_test_violations": protected_violations,
    }
