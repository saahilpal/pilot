"""Domain expert builder and manual /refresh-expert tracking."""

from __future__ import annotations

import time
from pathlib import Path


def write_domain_expert(
    expert_dir: Path,
    *,
    domain: str,
    glossary: list[str],
    standards: list[str],
    competitors: list[str],
    pitfalls: list[str],
    sources: list[str],
    low_confidence: list[str] | None = None,
) -> Path:
    """Write a project domain expert Markdown file with last-refreshed date and sources."""
    expert_dir.mkdir(parents=True, exist_ok=True)
    today = time.strftime("%Y-%m-%d", time.gmtime())
    lines = [
        f"# Domain Expert: {domain}",
        "",
        f"- **Last refreshed**: {today}",
        "",
        "## Glossary & Key Concepts",
        *[f"- {g}" for g in glossary],
        "",
        "## Rules, Regulations & Standards",
        *[f"- {s}" for s in standards],
        "",
        "## Competitors & Existing Solutions",
        *[f"- {c}" for c in competitors],
        "",
        "## Common Pitfalls & Best Practices",
        *[f"- {p}" for p in pitfalls],
        "",
        "## Sources",
        *[f"- {src}" for src in sources],
    ]
    if low_confidence:
        lines.extend(
            [
                "",
                "## Low Confidence (Needs User Input)",
                *[f"- [low confidence] {lc}" for lc in low_confidence],
            ]
        )
    out = expert_dir / "expert.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out
