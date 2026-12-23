"""Capability matrix loader, research notes writer, and principles library writer."""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

from pilot.storage import read_json

_DATA_DIR = Path(__file__).resolve().parent / "data"


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", value.strip().lower()).strip("-")
    return slug or "note"


def load_capability_matrix(path: Path | None = None) -> dict[str, Any]:
    """Load the verified per-app capability matrix from JSON."""
    target = (_DATA_DIR / "capabilities.json") if path is None else path
    return read_json(target, {})


def write_research_note(
    notes_dir: Path,
    *,
    topic: str,
    findings: list[str],
    sources: list[str],
    low_confidence: list[str] | None = None,
) -> Path:
    """Write a structured Markdown research note under notes_dir."""
    notes_dir.mkdir(parents=True, exist_ok=True)
    today = time.strftime("%Y-%m-%d", time.gmtime())
    lines = [
        f"# Research Note: {topic}",
        "",
        f"- **Updated**: {today}",
        "",
        "## Findings",
        *[f"- {item}" for item in findings],
        "",
        "## Sources",
        *[f"- {src}" for src in sources],
    ]
    if low_confidence:
        lines.extend(
            [
                "",
                "## Low Confidence",
                *[f"- [low confidence] {item}" for item in low_confidence],
            ]
        )
    out = notes_dir / f"{_slugify(topic)}.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def write_principles_library(
    principles_dir: Path,
    *,
    entries: list[dict[str, str]],
) -> Path:
    """Write the engineering principles library Markdown file."""
    principles_dir.mkdir(parents=True, exist_ok=True)
    lines = ["# Engineering Principles Library", ""]
    for entry in entries:
        title = entry.get("title", "Untitled Principle")
        summary = entry.get("summary", "")
        source = entry.get("source", "")
        lines.append(f"## {title}")
        if summary:
            lines.append(summary)
        if source:
            lines.append(f"- **Source**: {source}")
        lines.append("")
    out = principles_dir / "principles.md"
    out.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return out
