"""Domain expert builder and manual /refresh-expert tracking."""

from __future__ import annotations

import re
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


def _append_sources(lines: list[str], new_sources: list[str]) -> list[str]:
    """Append unseen sources to the ## Sources section, or create it at the end."""
    if not new_sources:
        return lines

    try:
        start_idx = lines.index("## Sources")
    except ValueError:
        added = [f"- {src}" for src in new_sources]
        return [*lines, "", "## Sources", *added]

    end_idx = len(lines)
    for idx in range(start_idx + 1, len(lines)):
        if lines[idx].startswith("## "):
            end_idx = idx
            break

    existing = {line.strip() for line in lines[start_idx + 1 : end_idx]}
    to_add = [f"- {src}" for src in new_sources if f"- {src}" not in existing]
    if not to_add:
        return lines

    insert_at = end_idx
    while insert_at > start_idx + 1 and lines[insert_at - 1] == "":
        insert_at -= 1
    return [*lines[:insert_at], *to_add, *lines[insert_at:]]


def refresh_domain_expert(
    expert_dir: Path,
    *,
    new_sources: list[str] | None = None,
) -> Path:
    """Update Last refreshed to today's UTC date and append any new sources."""
    expert_path = expert_dir / "expert.md"
    if not expert_path.exists():
        raise FileNotFoundError(f"Domain expert file not found: {expert_path}")

    today = time.strftime("%Y-%m-%d", time.gmtime())
    text = expert_path.read_text(encoding="utf-8")
    updated = re.sub(
        r"^(- \*\*Last refreshed\*\*:\s*).*$",
        rf"\g<1>{today}",
        text,
        flags=re.MULTILINE,
    )
    lines = _append_sources(updated.splitlines(), new_sources or [])
    expert_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return expert_path
