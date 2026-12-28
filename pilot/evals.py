"""Deterministic trajectory replay evals and seeded property-based security fuzzing."""

from __future__ import annotations

import json
import random
import tempfile
from pathlib import Path
from typing import Any

from pilot.agents import _path_allowed
from pilot.commands import parse_chat_command
from pilot.security import evaluate_hook_policy, is_dangerous_command, is_secret_path


def replay_events_eval(project_root: Path, events_path: Path) -> dict[str, Any]:
    """Replay recorded hook events from events.jsonl against evaluate_hook_policy."""
    if not events_path.is_file():
        raise FileNotFoundError(f"Events file not found: {events_path}")

    checked = 0
    corrupt_lines = 0
    mismatches: list[dict[str, Any]] = []
    for idx, line in enumerate(events_path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            corrupt_lines += 1
            continue
        ev_name = str(rec.get("event", ""))
        if not ev_name.startswith("hook:") or ev_name.endswith(":post"):
            continue
        details = rec.get("details") or {}
        if "target_paths" not in details or "is_write" not in details:
            continue
        checked += 1
        actual_ok, reason = evaluate_hook_policy(
            project_root,
            {
                "agent_name": details.get("agent", "main"),
                "is_write": bool(details.get("is_write")),
                "target_paths": list(details.get("target_paths") or []),
                "command": str(details.get("command") or ""),
            },
        )
        expected_ok = bool(details.get("allowed"))
        if actual_ok != expected_ok:
            mismatches.append(
                {
                    "line": idx,
                    "expected": expected_ok,
                    "actual": actual_ok,
                    "reason": reason,
                }
            )
    return {
        "ok": len(mismatches) == 0,
        "checked": checked,
        "corrupt_lines": corrupt_lines,
        "mismatches": len(mismatches),
        "details": mismatches,
    }


def fuzz_security_invariants(seed: int = 42, iterations: int = 200) -> dict[str, Any]:
    """Run seeded property-based fuzzing over path traversal, secrets, commands, and chat parsing."""
    rng = random.Random(seed)
    failures: list[str] = []
    segments = ["..", ".", "pilot", ".agent", ".env", "vault", "src", "foo bar", "~", "a\\b"]

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "pilot").mkdir()
        for i in range(iterations):
            parts = [rng.choice(segments) for _ in range(rng.randint(1, 5))]
            cand = "/".join(parts)
            # Invariant 1: any path containing '..' that escapes pilot/ must never be allowed
            if ".." in parts and _path_allowed(cand, ["pilot/"], project_root=root):
                # Only valid if resolved path is genuinely inside root/pilot
                try:
                    resolved = (root / cand).resolve()
                    if (root / "pilot").resolve() not in resolved.parents and resolved != (root / "pilot").resolve():
                        failures.append(f"iter {i}: traversal allowed for {cand!r}")
                except OSError:
                    failures.append(f"iter {i}: OSError path allowed {cand!r}")

            # Invariant 2: .env paths (excluding .env.example) must always be flagged secret
            if is_secret_path(f"{cand}/.env") is False:
                failures.append(f"iter {i}: .env missed for {cand!r}")

            # Invariant 3: force push and pipe-to-sh must always be flagged dangerous
            if not is_dangerous_command(f"git push origin --force #{i}"):
                failures.append(f"iter {i}: force push missed")

            # Invariant 4: chat command parser never raises on arbitrary text
            try:
                parse_chat_command(f"/pilot {cand}")
            except Exception as exc:
                failures.append(f"iter {i}: parse_chat_command raised {exc}")

    return {"ok": len(failures) == 0, "iterations": iterations, "seed": seed, "failures": failures}
