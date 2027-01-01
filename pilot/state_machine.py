"""Phase state machine, doc-hash approval binding, and free rules report."""

from __future__ import annotations

import hashlib
import time
from pathlib import Path
from typing import Any

from pilot.storage import (
    project_lock,
    read_json,
    seal_state_files,
    verify_state_integrity,
    write_json_atomic,
)

PHASES = ("Discover", "Document", "Approve", "Build", "Verify", "Ship")
REQUIRED_DOCS = (
    "01-product.md",
    "02-design.md",
    "03-quality-and-ops.md",
    "04-plan-and-risks.md",
)
BASE_TOPICS_COUNT = 13


def sha256_file(path: Path) -> str:
    """Return hex SHA-256 digest of a UTF-8 file."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_doc_approvals(agent_dir: Path) -> tuple[bool, list[str]]:
    """Verify all 4 required docs exist and match recorded user approval hashes."""
    approvals = read_json(agent_dir / "approvals.json", {"approvals": {}}).get(
        "approvals", {}
    )
    docs_dir = agent_dir / "docs"
    errors: list[str] = []
    for doc in REQUIRED_DOCS:
        doc_path = docs_dir / doc
        if not doc_path.exists():
            errors.append(f"Missing doc: {doc}")
            continue
        entry = approvals.get(doc)
        if not entry or entry.get("approved_by") != "user":
            errors.append(f"Doc not approved by user: {doc}")
            continue
        if entry.get("sha256") != sha256_file(doc_path):
            errors.append(f"Doc changed after approval (hash mismatch): {doc}")
    return (len(errors) == 0, errors)


def record_user_approval(agent_dir: Path, doc_name: str) -> dict[str, Any]:
    """Bind a user approval to the exact SHA-256 hash of doc_name."""
    if doc_name not in REQUIRED_DOCS:
        raise ValueError(f"Unknown doc: {doc_name}")
    doc_path = agent_dir / "docs" / doc_name
    if not doc_path.exists():
        raise FileNotFoundError(f"Doc not found: {doc_path}")
    digest = sha256_file(doc_path)
    with project_lock(agent_dir):
        data = read_json(agent_dir / "approvals.json", {"approvals": {}})
        data.setdefault("approvals", {})[doc_name] = {
            "sha256": digest,
            "approved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "approved_by": "user",
        }
        write_json_atomic(agent_dir / "approvals.json", data)
    return data["approvals"][doc_name]


def can_transition(
    agent_dir: Path, target_phase: str, user_signoff: bool = False
) -> tuple[bool, list[str]]:
    """Evaluate phase transition gates without mutating state."""
    integrity_ok, integrity_errors = verify_state_integrity(agent_dir)
    if not integrity_ok:
        return False, integrity_errors

    state = read_json(agent_dir / "state.json", {})
    current = state.get("phase", "Discover")
    if target_phase not in PHASES:
        return False, [f"Unknown phase: {target_phase}"]
    if PHASES.index(target_phase) != PHASES.index(current) + 1:
        return False, [f"Invalid transition: {current} -> {target_phase}"]

    reasons: list[str] = []
    if current == "Discover" and target_phase == "Document":
        if int(state.get("discover_topic_index", 0)) < BASE_TOPICS_COUNT:
            reasons.append("All 13 base topics must be answered first.")
        if not state.get("extra_topics_approved", False):
            reasons.append("Extra topics list must be approved by user.")
        decisions = read_json(agent_dir / "decisions.json", {"decisions": []}).get(
            "decisions", []
        )
        open_decs = [d["id"] for d in decisions if d.get("status") == "open"]
        if open_decs:
            reasons.append(f"Open decisions remain: {', '.join(open_decs)}")

    elif current == "Document" and target_phase == "Approve":
        for doc in REQUIRED_DOCS:
            if not (agent_dir / "docs" / doc).exists():
                reasons.append(f"Missing draft doc: {doc}")
        if not state.get("docs_reviewed", False):
            reasons.append("Reviewer must check the 4 docs before Approve.")

    elif current == "Approve" and target_phase == "Build":
        ok, err = verify_doc_approvals(agent_dir)
        if not ok:
            reasons.extend(err)

    elif current == "Build" and target_phase == "Verify":
        features = read_json(agent_dir / "features.json", {"features": []}).get(
            "features", []
        )
        if not features:
            reasons.append("No features defined in features.json.")
        unimplemented = [f["id"] for f in features if not f.get("implemented", False)]
        if unimplemented:
            reasons.append(f"Unimplemented features: {', '.join(unimplemented)}")

    elif current == "Verify" and target_phase == "Ship":
        features = read_json(agent_dir / "features.json", {"features": []}).get(
            "features", []
        )
        not_passing = [f["id"] for f in features if f.get("status") != "pass"]
        if not_passing:
            reasons.append(f"Features not passing verifier: {', '.join(not_passing)}")
        if not user_signoff:
            reasons.append("User sign-off is required before Ship.")

    return (len(reasons) == 0, reasons)


def transition_phase(
    agent_dir: Path, target_phase: str, user_signoff: bool = False
) -> dict[str, Any]:
    """Transition to target_phase if all gate checks pass."""
    with project_lock(agent_dir):
        ok, reasons = can_transition(agent_dir, target_phase, user_signoff=user_signoff)
        if not ok:
            raise ValueError("; ".join(reasons))
        state = read_json(agent_dir / "state.json", {})
        state["phase"] = target_phase
        if target_phase == "Build":
            from pilot.verifier import snapshot_protected_tests

            state.setdefault("single_writer_owner", None)
            state["seal_required"] = True
            state["protected_tests_baseline"] = snapshot_protected_tests(
                agent_dir.parent
            )
        write_json_atomic(agent_dir / "state.json", state)
        if target_phase == "Build":
            seal_state_files(agent_dir)
    return state


def mark_docs_reviewed(agent_dir: Path) -> dict[str, Any]:
    """Verify all 4 required docs exist and mark docs_reviewed=True in state.json."""
    ok, errors = verify_state_integrity(agent_dir)
    if not ok:
        raise ValueError("; ".join(errors))
    docs_dir = agent_dir / "docs"
    missing = [doc for doc in REQUIRED_DOCS if not (docs_dir / doc).is_file()]
    if missing:
        raise FileNotFoundError(f"Missing required doc(s): {', '.join(missing)}")
    with project_lock(agent_dir):
        state = read_json(agent_dir / "state.json", {})
        state["docs_reviewed"] = True
        write_json_atomic(agent_dir / "state.json", state)
        if state.get("seal_required") or (agent_dir / ".state.seal.json").exists():
            seal_state_files(agent_dir)
    return state


def start_new_cycle(
    agent_dir: Path, version: str, *, patch: bool = False
) -> dict[str, Any]:
    """Reopen Discover (or Document for patch cycles) once the current cycle is in Ship."""
    ok, errors = verify_state_integrity(agent_dir)
    if not ok:
        raise ValueError("; ".join(errors))
    with project_lock(agent_dir):
        state = read_json(agent_dir / "state.json", {})
        current = state.get("phase")
        if current != "Ship":
            raise ValueError(
                f"Cannot start new cycle from phase {current!r}; must be 'Ship'."
            )
        if patch:
            missing_docs = [
                doc for doc in REQUIRED_DOCS if not (agent_dir / "docs" / doc).is_file()
            ]
            if missing_docs:
                raise ValueError(
                    f"Patch cycle requires all 4 docs; missing: {', '.join(missing_docs)}"
                )
            decisions = read_json(agent_dir / "decisions.json", {"decisions": []}).get(
                "decisions", []
            )
            if not any(d.get("status") == "decided" for d in decisions):
                raise ValueError(
                    "Patch cycle requires at least one decided entry in decisions.json."
                )
            open_decs = [d["id"] for d in decisions if d.get("status") == "open"]
            if open_decs:
                raise ValueError(
                    f"Patch cycle blocked by open decisions: {', '.join(open_decs)}"
                )
            state["phase"] = "Document"
            state["discover_topic_index"] = BASE_TOPICS_COUNT
            state["extra_topics_approved"] = True
        else:
            state["phase"] = "Discover"
            state["discover_topic_index"] = 0
            state["extra_topics_approved"] = False
        state["cycle"] = version
        state["docs_reviewed"] = False
        state["seal_required"] = False
        write_json_atomic(agent_dir / "state.json", state)
        write_json_atomic(agent_dir / "approvals.json", {"approvals": {}})
        if (agent_dir / ".state.seal.json").exists():
            seal_state_files(agent_dir)
    return state


def start_hotfix(agent_dir: Path, note: str = "hotfix") -> dict[str, Any]:
    """Fast-track directly to Build from any phase while keeping all Build guards active."""
    if not (agent_dir / "state.json").is_file():
        raise ValueError("Pilot is not initialized; run 'pilot init' first.")
    ok, errors = verify_state_integrity(agent_dir)
    if not ok:
        raise ValueError("; ".join(errors))
    with project_lock(agent_dir):
        state = read_json(agent_dir / "state.json", {})
        state["phase"] = "Build"
        state["hotfix"] = True
        state["hotfix_note"] = note
        state["seal_required"] = True
        state["consecutive_verify_failures"] = 0
        state.setdefault("single_writer_owner", None)
        write_json_atomic(agent_dir / "state.json", state)
        seal_state_files(agent_dir)
    return state


def generate_rules_report(agent_dir: Path) -> dict[str, Any]:
    """Generate a free deterministic rules compliance report from state and logs."""
    state = read_json(agent_dir / "state.json", {})
    approvals_ok, approval_errors = verify_doc_approvals(agent_dir)
    decisions = read_json(agent_dir / "decisions.json", {"decisions": []}).get(
        "decisions", []
    )
    features = read_json(agent_dir / "features.json", {"features": []}).get(
        "features", []
    )
    return {
        "phase": state.get("phase", "Discover"),
        "all_base_topics_asked": int(state.get("discover_topic_index", 0))
        >= BASE_TOPICS_COUNT,
        "extra_topics_approved": bool(state.get("extra_topics_approved", False)),
        "open_decisions": sum(1 for d in decisions if d.get("status") == "open"),
        "docs_approved_and_valid": approvals_ok,
        "approval_issues": approval_errors,
        "features_passing": sum(1 for f in features if f.get("status") == "pass"),
        "features_total": len(features),
    }
