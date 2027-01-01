"""Cross-platform atomic JSON storage, file locking, Markdown views, and JSONL logging."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

SEALED_STATE_FILES = ("state.json", "decisions.json", "features.json", "approvals.json")
_SEAL_FILENAME = ".state.seal.json"

_FORBIDDEN_LOG_KEYS = frozenset(
    {"token", "tokens", "cost", "usd", "price", "secret", "password", "api_key"}
)

_REDACT_PATTERNS = (
    (re.compile(r"\bBearer\s+\S+", re.IGNORECASE), "Bearer [REDACTED]"),
    (
        re.compile(r"\b(?:sk-[A-Za-z0-9_-]{4,}|ghp_[A-Za-z0-9]{4,}|AKIA[0-9A-Z]{4,})"),
        "[REDACTED]",
    ),
    (
        re.compile(
            r"\b([A-Za-z0-9_]*(?:AWS_SECRET_ACCESS_KEY|API_KEY|SECRET|TOKEN|PASSWORD))\s*=\s*([^\s,;]+)",
            re.IGNORECASE,
        ),
        r"\1=[REDACTED]",
    ),
)


def redact_secrets(text: str) -> str:
    """Mask common bearer tokens, API key prefixes, and secret env assignments."""
    out = text
    for pat, repl in _REDACT_PATTERNS:
        out = pat.sub(repl, out)
    return out


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS: dict[Path, threading.Lock] = {}


def _thread_lock_for(lock_path: Path) -> threading.Lock:
    key = lock_path.resolve()
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _THREAD_LOCKS[key] = lock
        return lock


class FileLock:
    """Cross-platform lockfile using atomic O_CREAT | O_EXCL with stale-lock recovery."""

    def __init__(self, lock_path: Path, timeout_s: float = 5.0, stale_s: float = 4.0) -> None:
        self.lock_path = Path(lock_path)
        self.timeout_s = timeout_s
        self.stale_s = stale_s
        self._thread_lock = _thread_lock_for(self.lock_path)
        self._held_thread_lock = False
        self._token: str | None = None

    def acquire(self) -> None:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.timeout_s
        if not self._thread_lock.acquire(timeout=max(0.0, self.timeout_s)):
            raise TimeoutError(f"Timed out waiting for lock: {self.lock_path}")
        self._held_thread_lock = True
        token = uuid.uuid4().hex
        try:
            while True:
                try:
                    fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                    try:
                        os.write(fd, f"{os.getpid()}\n{time.time()}\n{token}\n".encode())
                    finally:
                        os.close(fd)
                    self._token = token
                    return
                except FileExistsError:
                    if self._try_clear_stale():
                        continue
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out waiting for lock: {self.lock_path}")
                    time.sleep(0.02)
        except BaseException:
            self._held_thread_lock = False
            self._thread_lock.release()
            raise

    def _try_clear_stale(self) -> bool:
        try:
            raw = self.lock_path.read_text(encoding="utf-8").splitlines()
            if len(raw) < 2:
                # Newly created lockfile may still be mid-write; only clear if mtime is stale.
                st = self.lock_path.stat()
                if (time.time() - st.st_mtime) <= self.stale_s:
                    return False
                self.lock_path.unlink()
                return True
            pid = int(raw[0])
            created = float(raw[1])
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
        token = self._token
        self._token = None
        try:
            if token is not None:
                try:
                    raw = self.lock_path.read_text(encoding="utf-8").splitlines()
                    if len(raw) >= 3 and raw[2] == token:
                        self.lock_path.unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    pass
        finally:
            if self._held_thread_lock:
                self._held_thread_lock = False
                self._thread_lock.release()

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
    if "files" in seal_data:
        hashes = seal_data["files"]
    elif "hashes" in seal_data:
        hashes = seal_data["hashes"]
    else:
        hashes = seal_data
    if not isinstance(hashes, dict):
        return False, ["Invalid seal hashes mapping."]

    errors: list[str] = []
    for name in SEALED_STATE_FILES:
        if (agent_dir / name).exists() and name not in hashes:
            errors.append(f"Missing hash for sealed state file: {name}")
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
    if isinstance(value, str):
        return redact_secrets(value)
    return value


def _entry_digest(record_core: dict[str, Any]) -> str:
    canonical = json.dumps(record_core, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _read_last_nonempty_line(log_path: Path, chunk_size: int = 8192) -> str | None:
    """Read the last non-empty line from a file by seeking from EOF."""
    if not log_path.is_file():
        return None
    with log_path.open("rb") as fh:
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        if size == 0:
            return None
        window = chunk_size
        while True:
            start = max(0, size - window)
            fh.seek(start)
            buf = fh.read(size - start)
            stripped = buf.rstrip(b" \t\r\n")
            if stripped:
                if b"\n" in stripped:
                    last_bytes = stripped.rsplit(b"\n", 1)[1]
                    return last_bytes.decode("utf-8", errors="replace").strip()
                if start == 0:
                    return stripped.decode("utf-8", errors="replace").strip()
            elif start == 0:
                return None
            window *= 2


def append_event(agent_dir: Path, run_id: str, event_type: str, details: dict[str, Any]) -> Path:
    """Append a hash-chained structured JSONL event with secrets and forbidden keys stripped."""
    log_path = agent_dir / "runs" / run_id / "events.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(log_path.with_suffix(".lock")):
        prev_sha = "0" * 64
        last_line = _read_last_nonempty_line(log_path)
        if last_line:
            try:
                last = json.loads(last_line)
                prev_sha = str(last.get("entry_sha256") or prev_sha)
            except json.JSONDecodeError:
                pass
        core = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "event": event_type,
            "details": _scrub_value(details),
            "prev_sha256": prev_sha,
        }
        record = {**core, "entry_sha256": _entry_digest(core)}
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
    return log_path


def verify_event_chain(log_path: Path) -> tuple[bool, list[str]]:
    """Verify hash-chained events.jsonl integrity. Returns (ok, errors)."""
    if not log_path.is_file():
        return True, []
    errors: list[str] = []
    expected_prev = "0" * 64
    for idx, line in enumerate(log_path.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError as exc:
            errors.append(f"Line {idx}: invalid JSON ({exc})")
            continue
        if "entry_sha256" not in rec:
            continue
        if rec.get("prev_sha256") != expected_prev:
            errors.append(f"Line {idx}: prev_sha256 mismatch")
        core = {
            "ts": rec.get("ts"),
            "event": rec.get("event"),
            "details": rec.get("details"),
            "prev_sha256": rec.get("prev_sha256"),
        }
        actual_sha = _entry_digest(core)
        if rec.get("entry_sha256") != actual_sha:
            errors.append(f"Line {idx}: entry_sha256 tampered")
        expected_prev = str(rec.get("entry_sha256"))
    return len(errors) == 0, errors


def compact_jsonl(path: Path, keep: int = 50, *, rechain: bool = False) -> dict[str, Any]:
    """Keep the most recent `keep` lines of a JSONL file, optionally re-chaining hashes."""
    if not path.is_file():
        return {"path": str(path), "before": 0, "after": 0}
    lines = [ln for ln in path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    before = len(lines)
    kept = lines[-keep:] if keep > 0 else []
    if rechain:
        rebuilt: list[str] = []
        prev_sha = "0" * 64
        for ln in kept:
            rec = json.loads(ln)
            core = {
                "ts": rec.get("ts"),
                "event": rec.get("event"),
                "details": rec.get("details"),
                "prev_sha256": prev_sha,
            }
            entry_sha = _entry_digest(core)
            rebuilt.append(json.dumps({**core, "entry_sha256": entry_sha}))
            prev_sha = entry_sha
        path.write_text(("\n".join(rebuilt) + "\n") if rebuilt else "", encoding="utf-8", newline="\n")
    else:
        path.write_text(("\n".join(kept) + "\n") if kept else "", encoding="utf-8", newline="\n")
    return {"path": str(path), "before": before, "after": len(kept)}


def regenerate_views(agent_dir: Path) -> None:
    """Regenerate decisions.md and acceptance.md from JSON sources of truth."""
    decisions_data = read_json(agent_dir / "decisions.json", {"decisions": []})
    lines = ["# Decision Log", "", "> Generated from `decisions.json`. Do not edit by hand.", "", "| ID | Topic | Status | Choice | Reason |", "| :--- | :--- | :--- | :--- | :--- |"]
    for d in decisions_data.get("decisions", []):
        esc = lambda val: str(val).replace("|", r"\|").replace("\n", " ")
        lines.append(
            f"| {esc(d.get('id', ''))} | {esc(d.get('topic', ''))} | {esc(d.get('status', ''))} | {esc(d.get('choice', ''))} | {esc(d.get('reason', ''))} |"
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
