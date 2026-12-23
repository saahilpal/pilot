"""Git rollback refs, working-tree snapshots, early-edit detection, and milestone commits."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from pilot.security import build_clean_env


def _git(repo_root: Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    run_env = build_clean_env() if env is None else env
    return subprocess.run(
        ["git", "-C", str(repo_root), *args],
        capture_output=True,
        text=True,
        env=run_env,
        check=False,
    )


def create_rollback_point(repo_root: Path, run_id: str) -> dict[str, Any]:
    """Store a hidden git ref (refs/agent/pre/<run_id>) and working-tree snapshot without touching the branch."""
    agent_dir = repo_root / ".agent"
    snap_dir = agent_dir / "runs" / run_id / "snapshot"
    snap_dir.mkdir(parents=True, exist_ok=True)

    head = _git(repo_root, "rev-parse", "--verify", "HEAD")
    head_sha = head.stdout.strip() if head.returncode == 0 else None

    # Use a temporary GIT_INDEX_FILE so the user's real index and branch are untouched.
    tmp_index = agent_dir / "runs" / run_id / "pre.index"
    env = build_clean_env()
    env["GIT_INDEX_FILE"] = str(tmp_index)

    if head_sha:
        _git(repo_root, "read-tree", head_sha, env=env)
    _git(repo_root, "add", "-A", "--", ".", ":!.agent", ":!.synap", env=env)
    tree_proc = _git(repo_root, "write-tree", env=env)
    tree_sha = tree_proc.stdout.strip()
    if tmp_index.exists():
        tmp_index.unlink()

    if not tree_sha:
        raise RuntimeError(f"Failed to write snapshot tree: {tree_proc.stderr.strip()}")

    parent_args = ["-p", head_sha] if head_sha else []
    commit_proc = _git(
        repo_root,
        "commit-tree",
        tree_sha,
        *parent_args,
        "-m",
        f"pilot pre-run snapshot {run_id}",
        env=env,
    )
    snap_sha = commit_proc.stdout.strip()
    if commit_proc.returncode != 0 or not snap_sha:
        raise RuntimeError(f"Failed to create snapshot commit: {commit_proc.stderr.strip()}")

    ref_name = f"refs/agent/pre/{run_id}"
    upd = _git(repo_root, "update-ref", ref_name, snap_sha)
    if upd.returncode != 0:
        raise RuntimeError(f"Failed to update ref {ref_name}: {upd.stderr.strip()}")

    return {"ref": ref_name, "commit": snap_sha, "head": head_sha}


def rollback_run(repo_root: Path, run_id: str) -> dict[str, Any]:
    """Restore working tree to the pre-run hidden ref snapshot without moving HEAD branch."""
    ref_name = f"refs/agent/pre/{run_id}"
    verify = _git(repo_root, "rev-parse", "--verify", ref_name)
    if verify.returncode != 0:
        raise FileNotFoundError(f"Rollback ref not found: {ref_name}")
    snap_sha = verify.stdout.strip()

    # Remove tracked/untracked files outside .agent, .synap, .git, then checkout snapshot tree.
    clean = _git(repo_root, "clean", "-fd", "-e", ".agent", "-e", ".synap")
    if clean.returncode != 0:
        raise RuntimeError(f"git clean failed: {clean.stderr.strip()}")

    checkout = _git(repo_root, "checkout", snap_sha, "--", ".")
    if checkout.returncode != 0:
        raise RuntimeError(f"git checkout snapshot failed: {checkout.stderr.strip()}")

    # Reset index to HEAD if HEAD exists so staged state isn't polluted by snapshot.
    if _git(repo_root, "rev-parse", "--verify", "HEAD").returncode == 0:
        _git(repo_root, "reset", "HEAD", "--", ".")

    return {"restored_ref": ref_name, "commit": snap_sha}


def list_changed_source_files(repo_root: Path) -> list[str]:
    """Return modified or untracked files outside .agent/ and .synap/."""
    proc = _git(repo_root, "status", "--porcelain", "-uall")
    if proc.returncode != 0:
        return []
    files: list[str] = []
    for line in proc.stdout.splitlines():
        if len(line) < 4:
            continue
        path = line[3:].strip().strip('"')
        norm = path.replace("\\", "/")
        if norm.startswith(".agent/") or norm.startswith(".synap/"):
            continue
        files.append(norm)
    return files


def commit_milestone(repo_root: Path, message: str, agent_files: list[str]) -> dict[str, Any]:
    """Commit only the specified agent-changed files on the current branch."""
    if not agent_files:
        raise ValueError("No agent-changed files provided for commit.")
    add_proc = _git(repo_root, "add", "--", *agent_files)
    if add_proc.returncode != 0:
        raise RuntimeError(f"git add failed: {add_proc.stderr.strip()}")
    commit_proc = _git(repo_root, "commit", "-m", message, "--", *agent_files)
    if commit_proc.returncode != 0:
        raise RuntimeError(f"git commit failed: {commit_proc.stderr.strip()}")
    sha = _git(repo_root, "rev-parse", "HEAD").stdout.strip()
    return {"commit": sha, "files": agent_files, "message": message}
