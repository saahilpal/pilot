"""Cross-platform atomic JSON storage, file locking, Markdown views, and JSONL logging."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

SEALED_STATE_FILES = ("state.json", "decisions.json", "features.json", "approvals.json")
_SEAL_FILENAME = ".state.seal.json"

_FORBIDDEN_LOG_KEYS = frozenset(
    {"token", "tokens", "cost", "usd", "price", "secret", "password", "api_key"}
)


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


class FileLock:
    """Cross-platform lockfile using atomic O_CREAT | O_EXCL with stale-lock recovery."""

    def __init__(self, lock_path: Path, timeout_s: float = 5.0, stale_s: float = 4.0) -> None:
        self.lock_path = Path(lock_path)
        self.timeout_s = timeout_s
        self.stale_s = stale_s

    def acquire(self) -> None:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.timeout_s
        while True:
            try:
                fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                try:
                    os.write(fd, f"{os.getpid()}\n{time.time()}\n".encode())
                finally:
                    os.close(fd)
                return
            except FileExistsError:
                if self._try_clear_stale():
                    continue
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Timed out waiting for lock: {self.lock_path}")
                time.sleep(0.02)

    def _try_clear_stale(self) -> bool:
        try:
            raw = self.lock_path.read_text(encoding="utf-8").splitlines()
            pid = int(raw[0]) if raw else -1
            created = float(raw[1]) if len(raw) > 1 else 0.0
        except (OSError, ValueError):
            return False
        if (time.time() - created) > self.stale_s and not _pid_alive(pid):
            try:
                self.lock_path.unlink()
                return True
            except OSError:
                return False
        return False

    def release(self) -> None:
        try:
            self.lock_path.unlink()
        except FileNotFoundError:
            pass

    def __enter__(self) -> FileLock:
        self.acquire()
        return self

    def __exit__(self, *_: object) -> None:
        self.release()


@contextmanager
def project_lock(agent_dir: Path) -> Iterator[None]:
    """Acquire the per-project state lock."""
    with FileLock(agent_dir / ".state.lock"):
        yield


def read_json(path: Path, default: Any = None) -> Any:
    """Read JSON from path, returning default if missing."""
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def _sha256_bytes(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def seal_state_files(agent_dir: Path) -> dict[str, str]:
    """Compute SHA-256 of each existing sealed state file and write .state.seal.json."""
    hashes: dict[str, str] = {}
    for name in SEALED_STATE_FILES:
        file_path = agent_dir / name
        if file_path.exists():
            hashes[name] = _sha256_bytes(file_path)
    seal_payload = {
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "files": hashes,
    }
    write_json_atomic(agent_dir / _SEAL_FILENAME, seal_payload)
    return hashes


def verify_state_integrity(agent_dir: Path) -> tuple[bool, list[str]]:
    """Verify sealed state files against .state.seal.json. Returns (ok, errors)."""
    seal_path = agent_dir / _SEAL_FILENAME
    if not seal_path.exists():
        state = read_json(agent_dir / "state.json", {})
        if isinstance(state, dict) and state.get("seal_required"):
            return False, ["Missing .state.seal.json (fail-closed)."]
        return True, []
    try:
        seal_data = read_json(seal_path, {})
    except Exception as exc:
        return False, [f"Invalid seal file: {exc}"]
    if not isinstance(seal_data, dict):
        return False, ["Invalid seal file format."]
    hashes = seal_data.get("files") or seal_data.get("hashes") or seal_data
    if not isinstance(hashes, dict):
        return False, ["Invalid seal hashes mapping."]

    errors: list[str] = []
    for name, expected_sha in hashes.items():
        if name not in SEALED_STATE_FILES:
            continue
        file_path = agent_dir / name
        if not file_path.exists():
            errors.append(f"Missing sealed state file: {name}")
            continue
        if _sha256_bytes(file_path) != expected_sha:
            errors.append(f"State file tampered (SHA-256 mismatch): {name}")
    return len(errors) == 0, errors


def write_json_atomic(path: Path, data: Any) -> None:
    """Atomically write JSON via a same-directory temp file and os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(str(tmp_path), str(path))
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise

    if (
        path.name in SEALED_STATE_FILES
        and path.parent.name == ".agent"
        and (path.parent / _SEAL_FILENAME).exists()
    ):
        seal_state_files(path.parent)


def _scrub_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: _scrub_value(v)
            for k, v in value.items()
            if k.lower() not in _FORBIDDEN_LOG_KEYS
        }
    if isinstance(value, list):
        return [_scrub_value(item) for item in value]
    return value


def append_event(agent_dir: Path, run_id: str, event_type: str, details: dict[str, Any]) -> Path:
    """Append a structured JSONL event with secrets and forbidden keys stripped."""
    log_path = agent_dir / "runs" / run_id / "events.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "event": event_type,
        "details": _scrub_value(details),
    }
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record) + "\n")
    return log_path


def regenerate_views(agent_dir: Path) -> None:
    """Regenerate decisions.md and acceptance.md from JSON sources of truth."""
    decisions_data = read_json(agent_dir / "decisions.json", {"decisions": []})
    lines = ["# Decision Log", "", "> Generated from `decisions.json`. Do not edit by hand.", "", "| ID | Topic | Status | Choice | Reason |", "| :--- | :--- | :--- | :--- | :--- |"]
    for d in decisions_data.get("decisions", []):
        lines.append(
            f"| {d.get('id', '')} | {d.get('topic', '')} | {d.get('status', '')} | {d.get('choice', '')} | {d.get('reason', '')} |"
        )
    dec_md = agent_dir / "kickoff" / "decisions.md"
    dec_md.parent.mkdir(parents=True, exist_ok=True)
    dec_md.write_text("\n".join(lines) + "\n", encoding="utf-8")

    features_data = read_json(agent_dir / "features.json", {"features": []})
    flines = ["# Acceptance Criteria", "", "> Generated from `features.json`. Only the verifier may mark criteria as `pass`.", ""]
    for f in features_data.get("features", []):
        mark = "x" if f.get("status") == "pass" else " "
        flines.append(f"- [{mark}] **{f.get('id', '')}**: {f.get('title', '')} — {f.get('criteria', '')}")
    acc_md = agent_dir / "plan" / "acceptance.md"
    acc_md.parent.mkdir(parents=True, exist_ok=True)
    acc_md.write_text("\n".join(flines) + "\n", encoding="utf-8")
