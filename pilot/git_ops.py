"""Git rollback refs, working-tree snapshots, early-edit detection, and milestone commits."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from pilot.security import build_clean_env
from pilot.storage import read_json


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

    # Capture the user's pre-run staged index tree before touching a temp index.
    pre_idx_proc = _git(repo_root, "write-tree")
    index_sha = (
        pre_idx_proc.stdout.strip()
        if pre_idx_proc.returncode == 0 and pre_idx_proc.stdout.strip()
        else None
    )
    if index_sha:
        (agent_dir / "runs" / run_id / "pre_index.json").write_text(
            json.dumps({"index_tree": index_sha}) + "\n",
            encoding="utf-8",
        )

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

    return {
        "ref": ref_name,
        "commit": snap_sha,
        "head": head_sha,
        "index_tree": index_sha,
    }


def _restore_pre_index(repo_root: Path, index_sha: str | None) -> None:
    """Restore the pre-run staged index tree, or reset to HEAD if unavailable."""
    if index_sha:
        res = _git(repo_root, "read-tree", index_sha)
        if res.returncode == 0:
            return
    if _git(repo_root, "rev-parse", "--verify", "HEAD").returncode == 0:
        _git(repo_root, "reset", "HEAD", "--", ".")


def rollback_run(repo_root: Path, run_id: str) -> dict[str, Any]:
    """Restore working tree to the pre-run hidden ref snapshot without moving HEAD branch."""
    ref_name = f"refs/agent/pre/{run_id}"
    verify = _git(repo_root, "rev-parse", "--verify", ref_name)
    if verify.returncode != 0:
        raise FileNotFoundError(f"Rollback ref not found: {ref_name}")
    snap_sha = verify.stdout.strip()

    index_sha: str | None = None
    pre_index_path = repo_root / ".agent" / "runs" / run_id / "pre_index.json"
    if pre_index_path.is_file():
        try:
            data = json.loads(pre_index_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("index_tree"), str):
                index_sha = data["index_tree"]
        except (OSError, ValueError):
            index_sha = None

    # Restore pre-run index before cleaning so agent-staged files are removed, while preserving .env*/.venv.
    _restore_pre_index(repo_root, index_sha)

    clean = _git(
        repo_root,
        "clean",
        "-fd",
        "-e",
        ".agent",
        "-e",
        ".synap",
        "-e",
        ".env",
        "-e",
        ".env.*",
        "-e",
        ".venv",
        "-e",
        "venv",
    )
    if clean.returncode != 0:
        raise RuntimeError(f"git clean failed: {clean.stderr.strip()}")

    checkout = _git(repo_root, "checkout", snap_sha, "--", ".")
    if checkout.returncode != 0:
        raise RuntimeError(f"git checkout snapshot failed: {checkout.stderr.strip()}")

    # Re-apply pre-run index so git checkout <snap_sha> doesn't leave snapshot files staged.
    _restore_pre_index(repo_root, index_sha)

    return {"restored_ref": ref_name, "commit": snap_sha, "index_tree": index_sha}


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


def _safe_worktree_name(name: str) -> str:
    raw = name.strip()
    if ".." in raw or raw.startswith("."):
        raise ValueError("Invalid worktree name.")
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", raw).strip("-")
    if not cleaned or ".." in cleaned or cleaned.startswith("."):
        raise ValueError("Invalid worktree name.")
    return cleaned


def create_worktree_sandbox(repo_root: Path, name: str) -> dict[str, Any]:
    """Create an isolated git worktree under .agent/worktrees/<name> with hooks disabled."""
    safe_name = _safe_worktree_name(name)
    wt_dir = repo_root / ".agent" / "worktrees" / safe_name
    branch = f"pilot-wt/{safe_name}"
    if wt_dir.exists() or _git(repo_root, "rev-parse", "--verify", branch).returncode == 0:
        drop_worktree_sandbox(repo_root, safe_name)
    wt_dir.parent.mkdir(parents=True, exist_ok=True)
    proc = _git(repo_root, "worktree", "add", "-b", branch, str(wt_dir))
    if proc.returncode != 0:
        raise RuntimeError(f"git worktree add failed: {proc.stderr.strip()}")
    # Disable git hooks inside the worktree context to prevent host-hook escape
    _git(wt_dir, "config", "--local", "core.hooksPath", os.devnull)
    return {"name": safe_name, "branch": branch, "path": str(wt_dir)}


def drop_worktree_sandbox(repo_root: Path, name: str) -> dict[str, Any]:
    """Remove an isolated worktree and its temporary branch."""
    safe_name = _safe_worktree_name(name)
    wt_dir = repo_root / ".agent" / "worktrees" / safe_name
    branch = f"pilot-wt/{safe_name}"
    if wt_dir.exists():
        rem = _git(repo_root, "worktree", "remove", "--force", str(wt_dir))
        if rem.returncode != 0:
            raise RuntimeError(f"git worktree remove failed: {rem.stderr.strip()}")
    _git(repo_root, "branch", "-D", branch)
    return {"dropped": safe_name, "branch": branch}


def merge_worktree_sandbox(
    repo_root: Path, name: str, verify: bool = True
) -> dict[str, Any]:
    """Fast-forward or merge verified worktree branch into current branch, then clean up."""
    if list_changed_source_files(repo_root):
        raise RuntimeError("Repository has dirty changes; commit or stash before merging.")
    safe_name = _safe_worktree_name(name)
    wt_dir = repo_root / ".agent" / "worktrees" / safe_name
    if not wt_dir.is_dir():
        raise FileNotFoundError(f"Worktree not found: {wt_dir}")
    dirty = _git(wt_dir, "status", "--porcelain")
    if dirty.stdout.strip():
        raise RuntimeError("Worktree has uncommitted changes; commit or drop before merging.")
    if verify:
        wt_state_path = wt_dir / ".agent" / "state.json"
        if wt_state_path.is_file() and read_json(wt_state_path, {}).get("verify_commands"):
            from pilot.verifier import run_verifier

            vres = run_verifier(wt_dir)
            if not vres.get("ok"):
                raise RuntimeError(
                    f"Worktree verification failed before merge: status={vres.get('status')}"
                )
    branch = f"pilot-wt/{safe_name}"
    merge = _git(repo_root, "merge", "--no-ff", branch, "-m", f"merge pilot worktree {safe_name}")
    if merge.returncode != 0:
        _git(repo_root, "merge", "--abort")
        raise RuntimeError(f"git merge failed: {merge.stderr.strip()}")
    drop_worktree_sandbox(repo_root, safe_name)
    return {"merged": safe_name, "branch": branch}


def _classify_intent(rel_path: str) -> str:
    low = rel_path.lower()
    if low.startswith("tests/") or "/tests/" in low or Path(low).name.startswith("test_"):
        return "Tests"
    if low.endswith(".md") or low.startswith("docs/"):
        return "Docs"
    if low.endswith((".toml", ".json", ".yml", ".yaml")) or low.startswith((".", ".github/")):
        return "Config"
    if low.endswith((".py", ".js", ".ts", ".go", ".rs")):
        return "Core"
    return "Other"


def build_intent_diff_preview(repo_root: Path) -> dict[str, Any]:
    """Group changed/untracked files by intent (Core, Tests, Docs, Config, Other)."""
    changed = list_changed_source_files(repo_root)
    clusters: dict[str, list[str]] = {}
    for rel in changed:
        cat = _classify_intent(rel)
        clusters.setdefault(cat, []).append(rel)
    summary = ", ".join(f"{k}: {len(v)}" for k, v in sorted(clusters.items()))
    return {
        "total_files": len(changed),
        "clusters": clusters,
        "summary": summary or "No pending source changes.",
    }
