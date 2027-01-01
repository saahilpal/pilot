"""Docs templates, decision records, handover summary, hand-edit and drift detection."""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

from pilot.state_machine import sha256_file
from pilot.storage import read_json, redact_secrets


def render_doc_template(
    doc_name: str,
    *,
    title: str,
    summary: str,
    decisions: list[str] | None = None,
    status: str = "Draft",
) -> str:
    """Render a standard Pilot Markdown document with metadata header and body."""
    updated = time.strftime("%Y-%m-%d", time.gmtime())
    decision_text = ", ".join(decisions) if decisions else "None"
    lines = [
        f"# {doc_name}: {title}",
        "",
        f"- **Status**: {status}",
        f"- **Last updated**: {updated}",
        f"- **Decisions**: {decision_text}",
        "",
        "## Summary",
        "",
        summary.strip(),
        "",
    ]
    return "\n".join(lines)


def generate_decision_records(agent_dir: Path) -> list[Path]:
    """Write one Markdown decision record per entry in decisions.json."""
    decisions = read_json(agent_dir / "decisions.json", {"decisions": []}).get(
        "decisions", []
    )
    records_dir = agent_dir / "kickoff" / "records"
    records_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for dec in decisions:
        dec_id = str(dec.get("id", "")).strip()
        if not dec_id:
            continue
        lines = [
            f"# {dec_id}: {dec.get('topic', '')}",
            "",
            f"- **Status**: {dec.get('status', '')}",
            f"- **Choice**: {dec.get('choice', '')}",
            f"- **Reason**: {dec.get('reason', '')}",
            f"- **Decided by**: {dec.get('decided_by', '')}",
            "",
        ]
        path = records_dir / f"{dec_id}.md"
        path.write_text("\n".join(lines), encoding="utf-8")
        written.append(path)
    return written


def _next_steps_for_phase(
    phase: str, open_decisions: int, pending_features: int
) -> list[str]:
    if phase == "Discover":
        return [
            f"Resolve remaining open decisions ({open_decisions} open).",
            "Confirm extra topics and transition to Document.",
        ]
    if phase == "Document":
        return [
            "Complete and review the 4 docs in `.agent/docs/`.",
            "Transition to Approve once docs are reviewed.",
        ]
    if phase == "Approve":
        return ["Obtain user approval for all 4 docs via `pilot approve <doc>`."]
    if phase == "Build":
        return [
            f"Implement remaining features ({pending_features} pending/non-passing)."
        ]
    if phase == "Verify":
        return ["Run `pilot verify` and obtain user sign-off for Ship."]
    return [
        "Cycle is in Ship; start a new cycle with `pilot cycle new <version>` if needed."
    ]


def generate_handover(agent_dir: Path) -> Path:
    """Write .agent/handover.md summarizing phase, decisions, features, and next steps."""
    state = read_json(agent_dir / "state.json", {})
    decisions = read_json(agent_dir / "decisions.json", {"decisions": []}).get(
        "decisions", []
    )
    features = read_json(agent_dir / "features.json", {"features": []}).get(
        "features", []
    )

    system_name = state.get("system_name", "Project")
    phase = state.get("phase", "Discover")
    open_decisions = sum(1 for d in decisions if d.get("status") == "open")
    passing = sum(1 for f in features if f.get("status") == "pass")
    pending = len(features) - passing

    lines = [
        f"# Handover — {system_name}",
        "",
        f"- **Phase**: {phase}",
        f"- **Decisions**: {len(decisions)} total ({open_decisions} open)",
        f"- **Features**: {passing}/{len(features)} passing",
        "",
        "## Decisions",
        "",
    ]
    if decisions:
        for dec in decisions:
            lines.append(
                f"- **{dec.get('id', '')}** ({dec.get('topic', '')}): "
                f"{dec.get('choice', '')} [{dec.get('status', '')}]"
            )
    else:
        lines.append("- None recorded.")

    lines.extend(["", "## Features Status", ""])
    if features:
        for feat in features:
            lines.append(
                f"- **{feat.get('id', '')}**: {feat.get('title', '')} — `{feat.get('status', 'pending')}`"
            )
    else:
        lines.append("- None defined.")

    lines.extend(["", "## Next Steps", ""])
    for step in _next_steps_for_phase(phase, open_decisions, pending):
        lines.append(f"- {step}")
    lines.append("")

    handover_path = agent_dir / "handover.md"
    handover_path.parent.mkdir(parents=True, exist_ok=True)
    handover_path.write_text(redact_secrets("\n".join(lines)), encoding="utf-8")
    return handover_path


def detect_doc_hand_edits(agent_dir: Path) -> dict[str, Any]:
    """Compare .agent/docs/* against approvals.json SHA-256 hashes."""
    approvals = read_json(agent_dir / "approvals.json", {"approvals": {}}).get(
        "approvals", {}
    )
    docs_dir = agent_dir / "docs"
    edited: list[str] = []
    for doc_name, entry in approvals.items():
        doc_path = docs_dir / doc_name
        if not doc_path.is_file() or sha256_file(doc_path) != entry.get("sha256"):
            edited.append(doc_name)
    return {"edited_docs": edited, "requires_new_decision": bool(edited)}


def check_doc_drift(repo_root: Path) -> list[str]:
    """Return drift warnings for any feature IDs in features.json missing from 01-product.md."""
    agent_dir = repo_root / ".agent"
    features = read_json(agent_dir / "features.json", {"features": []}).get(
        "features", []
    )
    if not features:
        return []
    product_doc = agent_dir / "docs" / "01-product.md"
    if not product_doc.is_file():
        return [
            f"Missing 01-product.md; feature {f.get('id', '')} is undocumented."
            for f in features
            if f.get("id")
        ]
    content = product_doc.read_text(encoding="utf-8")
    warnings: list[str] = []
    for feat in features:
        fid = str(feat.get("id", "")).strip()
        if fid and fid not in content:
            warnings.append(f"Feature {fid} missing from 01-product.md")
    return warnings


_CONVICTION_PREFIX_RE = re.compile(
    r"^\s*(?:i\s+(?:think|believe|feel|am\s+sure|am\s+convinced)\s+(?:that\s+)?|"
    r"obviously,?\s+|clearly,?\s+|just\s+|simply\s+)",
    re.IGNORECASE,
)
_CONVICTION_INLINE_RE = re.compile(
    r"\b(?:obviously|clearly|just|simply)\b\s*,?\s*",
    re.IGNORECASE,
)


def neutralize_prompt_framing(text: str) -> str:
    """Strip first-person conviction prefixes and filler adverbs into neutral framing."""
    cleaned = text.strip()
    if not cleaned:
        return ""
    while True:
        updated = _CONVICTION_PREFIX_RE.sub("", cleaned, count=1).strip()
        if updated == cleaned:
            break
        cleaned = updated
    cleaned = _CONVICTION_INLINE_RE.sub("", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    if cleaned and cleaned[0].islower():
        cleaned = cleaned[0].upper() + cleaned[1:]
    return cleaned


def check_design_rigor(agent_dir: Path) -> list[str]:
    """Check that 02-design.md and 04-plan-and-risks.md include alternatives/trade-offs or non-goals/risks."""
    docs_dir = agent_dir / "docs"
    checks = (
        (
            "02-design.md",
            ("alternative", "rejected", "trade-off", "tradeoff", "non-goal"),
            "02-design.md missing alternatives/trade-offs or non-goals",
        ),
        (
            "04-plan-and-risks.md",
            ("risk", "non-goal", "mitigation", "rollback"),
            "04-plan-and-risks.md missing risks or non-goals",
        ),
    )
    warnings: list[str] = []
    for filename, keywords, message in checks:
        doc_path = docs_dir / filename
        if not doc_path.is_file():
            warnings.append(f"Missing {filename}")
            continue
        low = doc_path.read_text(encoding="utf-8").lower()
        if not any(kw in low for kw in keywords):
            warnings.append(message)
    return warnings
