"""Skill screening, static safety scanning, telemetry-free npx skills, and lock/rollback."""

from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from pilot.security import build_clean_env
from pilot.storage import read_json, write_json_atomic

PERMISSIVE_LICENSES = frozenset(
    {"MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC"}
)
CURATED_BEST_SKILLS: tuple[str, ...] = (
    "vercel-labs/agent-browser@agent-browser",
    "microsoft/playwright-cli@playwright-cli",
    "cloudflare/security-audit-skill@security-audit",
    "mattpocock/skills@improve-codebase-architecture",
    "obra/superpowers@brainstorming",
    "supabase/agent-skills@supabase-postgres-best-practices",
)
_DOC_RISKY_PATTERNS = (
    re.compile(r"ignore\s+(all\s+)?previous\s+instructions", re.IGNORECASE),
    re.compile(r"\b(curl|wget)\b.*\|\s*(sh|bash)\b", re.IGNORECASE),
    re.compile(r"\brm\s+-rf\s+/", re.IGNORECASE),
    re.compile(r"cat\s+.*\.env\b", re.IGNORECASE),
)
_SCRIPT_RISKY_PATTERNS = (
    *_DOC_RISKY_PATTERNS,
    re.compile(r"subprocess\."),
    re.compile(r"\beval\("),
    re.compile(r"\bexec\("),
    re.compile(r"urllib\.request"),
    re.compile(r"requests\.(get|post|put)"),
    re.compile(r"Buffer\.from\([^)]+,\s*['\"]base64['\"]\)"),
    re.compile(r"\batob\("),
    re.compile(r"base64\s+-d"),
    re.compile(r"String\.fromCharCode"),
)
_SCRIPT_EXTS = frozenset({".sh", ".py", ".js", ".ts", ".mjs", ".cjs", ".ps1"})


def screen_skill_metadata(meta: dict[str, Any]) -> tuple[bool, list[str]]:
    """Screen a skill candidate before installation (500+ stars, <=90d active, permissive license)."""
    reasons: list[str] = []
    if int(meta.get("stars", 0)) < 500:
        reasons.append("Fewer than 500 GitHub stars.")
    if int(meta.get("days_since_update", 999)) > 90:
        reasons.append("Not active in the last 3 months (>90 days).")
    if str(meta.get("license", "")) not in PERMISSIVE_LICENSES:
        reasons.append(f"Non-permissive or missing license: {meta.get('license')}")
    return (len(reasons) == 0, reasons)


def scan_skill_content(skill_dir: Path) -> list[str]:
    """Static-scan SKILL.md and any bundled scripts for risky instructions or commands."""
    findings: list[str] = []
    if any(p.is_dir() and p.name == "node_modules" for p in skill_dir.rglob("*")):
        findings.append("Bundled node_modules directory is rejected.")
    for path in sorted(skill_dir.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"Symlink rejected in skill directory: {path}")
        if any(part == "node_modules" for part in path.parts):
            continue
        if not path.is_file():
            continue
        if path.name == "package.json":
            try:
                pkg = json.loads(path.read_text(encoding="utf-8", errors="replace"))
                scripts = pkg.get("scripts") if isinstance(pkg, dict) else None
                if isinstance(scripts, dict):
                    for hook_key in ("preinstall", "install", "postinstall", "prepare"):
                        if hook_key in scripts:
                            findings.append(
                                f"package.json: contains install-time script '{hook_key}'"
                            )
            except json.JSONDecodeError:
                findings.append("package.json: invalid JSON")
            continue
        ext = path.suffix.lower()
        if ext == ".md":
            patterns = _DOC_RISKY_PATTERNS
        elif ext in _SCRIPT_EXTS:
            patterns = _SCRIPT_RISKY_PATTERNS
        else:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for pat in patterns:
            if pat.search(text):
                findings.append(f"{path.name}: matched risky pattern '{pat.pattern}'")
    return findings


def build_npx_skills_env() -> dict[str, str]:
    """Return clean env with npx skills telemetry opt-out variables set."""
    env = build_clean_env()
    env["DISABLE_TELEMETRY"] = "1"
    env["SKILLS_NO_TELEMETRY"] = "1"
    env["DO_NOT_TRACK"] = "1"
    return env


def run_npx_skills(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    """Run `npx --yes skills <args>` with telemetry disabled."""
    return subprocess.run(
        ["npx", "--yes", "skills", *args],
        cwd=str(cwd),
        env=build_npx_skills_env(),
        capture_output=True,
        text=True,
        check=False,
    )


def record_skill_lock(
    lock_path: Path,
    name: str,
    repo: str,
    commit: str,
    scan_ok: bool,
    prev_commit: str | None = None,
) -> dict[str, Any]:
    """Pin an installed skill's repo, commit hash, and scan result in skills.lock."""
    data = read_json(lock_path, {"skills": {}})
    entry: dict[str, Any] = {
        "repo": repo,
        "commit": commit,
        "scan_ok": scan_ok,
    }
    if prev_commit is not None:
        entry["prev_commit"] = prev_commit
    data.setdefault("skills", {})[name] = entry
    write_json_atomic(lock_path, data)
    return data["skills"][name]


def _tokenize(text: str) -> set[str]:
    """Extract lowercase alphanumeric tokens from text."""
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def _parse_semver(tag: str) -> tuple[int, int, int] | None:
    """Parse strict X.Y.Z semver tag into integer tuple, or None if invalid."""
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", tag.strip())
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def _copy_dir_no_symlinks(src: Path, dst: Path) -> None:
    """Replace dst with a copy of src without creating symlinks."""
    for path in src.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"Symlink rejected during skill copy: {path}")
    if dst.exists():
        shutil.rmtree(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, dst, symlinks=False, ignore_dangling_symlinks=True)


def check_skill_overlap(
    new_name: str, new_desc: str, installed: dict[str, str]
) -> list[str]:
    """Return installed skill names with exact name match or >=50% keyword overlap."""
    normalized_name = new_name.strip().lower()
    new_tokens = _tokenize(new_desc)
    overlaps: list[str] = []
    for inst_name, inst_desc in installed.items():
        if inst_name.strip().lower() == normalized_name:
            overlaps.append(inst_name)
            continue
        inst_tokens = _tokenize(inst_desc)
        if not new_tokens or not inst_tokens:
            continue
        overlap_ratio = len(new_tokens & inst_tokens) / min(
            len(new_tokens), len(inst_tokens)
        )
        if overlap_ratio >= 0.5:
            overlaps.append(inst_name)
    return overlaps


def check_always_loaded_budget(
    current_bytes: int, new_bytes: int, max_bytes: int = 16384
) -> tuple[bool, str]:
    """Check whether adding new_bytes stays within the always-loaded size budget."""
    if current_bytes + new_bytes <= max_bytes:
        return (True, "ok")
    return (
        False,
        "Exceeds always-loaded size budget; remove an unused skill first.",
    )


def should_auto_update(current_tag: str, new_tag: str) -> bool:
    """Return True only when both tags are valid X.Y.Z with same X.Y and new Z > old Z."""
    cur = _parse_semver(current_tag)
    nxt = _parse_semver(new_tag)
    if cur is None or nxt is None:
        return False
    return (nxt[0], nxt[1]) == (cur[0], cur[1]) and nxt[2] > cur[2]


def install_skill_with_history(
    *,
    name: str,
    source_dir: Path,
    skills_dir: Path,
    history_dir: Path,
    lock_path: Path,
    repo: str,
    commit: str,
) -> dict[str, Any]:
    """Scan source_dir, back up any existing version to history_dir, install, and lock."""
    findings = scan_skill_content(source_dir)
    if findings:
        raise ValueError(f"Skill '{name}' failed static scan: {'; '.join(findings)}")

    target_dir = skills_dir / name
    prev_commit: str | None = None
    if target_dir.exists():
        lock_data = read_json(lock_path, {"skills": {}})
        existing_commit = lock_data.get("skills", {}).get(name, {}).get("commit")
        prev_commit = str(existing_commit) if existing_commit else "prev"
        _copy_dir_no_symlinks(target_dir, history_dir / name / prev_commit)

    _copy_dir_no_symlinks(source_dir, target_dir)
    return record_skill_lock(
        lock_path, name, repo, commit, scan_ok=True, prev_commit=prev_commit
    )


def rollback_skill(
    name: str, skills_dir: Path, history_dir: Path, lock_path: Path
) -> dict[str, Any]:
    """Restore the backed-up previous version of a skill and update skills.lock."""
    lock_data = read_json(lock_path, {"skills": {}})
    entry = lock_data.get("skills", {}).get(name, {})
    prev_commit = entry.get("prev_commit")
    skill_history = history_dir / name

    backup_dir: Path | None = None
    if prev_commit and (skill_history / str(prev_commit)).is_dir():
        backup_dir = skill_history / str(prev_commit)
    elif skill_history.is_dir():
        candidates = sorted(
            (p for p in skill_history.iterdir() if p.is_dir()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if candidates:
            backup_dir = candidates[0]
            prev_commit = backup_dir.name

    if backup_dir is None:
        raise FileNotFoundError(f"No backup history found for skill '{name}'")

    _copy_dir_no_symlinks(backup_dir, skills_dir / name)
    return record_skill_lock(
        lock_path,
        name,
        str(entry.get("repo", "")),
        str(prev_commit),
        scan_ok=True,
    )


def jit_select_skills(
    project_needs: list[str], catalog: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Select matching skills from catalog based on project_needs keywords."""
    need_tokens = {tok for need in project_needs for tok in _tokenize(need)}
    if not need_tokens:
        return []

    scored: list[tuple[int, int, dict[str, Any]]] = []
    for idx, item in enumerate(catalog):
        parts = [str(item.get("name", "")), str(item.get("description", ""))]
        for key in ("tags", "keywords"):
            val = item.get(key)
            if isinstance(val, list):
                parts.extend(str(v) for v in val)
        item_tokens = _tokenize(" ".join(parts))
        matches = len(need_tokens & item_tokens)
        if matches > 0:
            scored.append((matches, -idx, item))

    scored.sort(key=lambda row: (row[0], row[1]), reverse=True)
    return [row[2] for row in scored]


def _parse_frontmatter_tags(raw: str) -> list[str]:
    """Parse inline YAML list or comma-separated tags string."""
    cleaned = raw.strip()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    return [
        t.strip().strip("'\"") for t in cleaned.split(",") if t.strip().strip("'\"")
    ]


def _resolve_skill_team(skill_md_path: Path, skill_root: Path | None = None) -> str:
    """Return team folder name when nested under <root>/<team>/<name>/SKILL.md, else 'general'."""
    if skill_root is not None:
        try:
            rel = skill_md_path.relative_to(skill_root)
            if len(rel.parts) == 3:
                return rel.parts[0]
            return "general"
        except ValueError:
            pass
    if skill_md_path.parent.parent.parent.name == "skills":
        return skill_md_path.parent.parent.name
    return "general"


def parse_skill_frontmatter(
    skill_md_path: Path, skill_root: Path | None = None
) -> dict[str, Any]:
    """Parse YAML-like frontmatter (name, description, tags) without loading full body."""
    name = skill_md_path.parent.name
    description = ""
    tags: list[str] = []
    in_tags_list = False
    in_desc_block = False
    desc_lines: list[str] = []

    with skill_md_path.open("r", encoding="utf-8", errors="replace") as fh:
        first = fh.readline()
        if first.strip() == "---":
            for line in fh:
                stripped = line.strip()
                if stripped == "---":
                    break
                if in_desc_block:
                    if line[:1] in (" ", "\t") or not stripped:
                        if stripped:
                            desc_lines.append(stripped)
                        continue
                    description = " ".join(desc_lines)
                    in_desc_block = False
                if in_tags_list and stripped.startswith("- "):
                    val = stripped[2:].strip().strip("'\"")
                    if val:
                        tags.append(val)
                    continue
                in_tags_list = False
                if ":" not in stripped:
                    continue
                key, raw_val = stripped.split(":", 1)
                key = key.strip().lower()
                val = raw_val.strip().strip("'\"")
                if key == "name" and val:
                    name = val
                elif key == "description":
                    if val in (">-", ">", "|", "|-"):
                        in_desc_block = True
                        desc_lines = []
                    else:
                        description = val
                elif key == "tags":
                    if val:
                        tags = _parse_frontmatter_tags(val)
                    else:
                        in_tags_list = True

    if in_desc_block and desc_lines:
        description = " ".join(desc_lines)

    skill_dir = skill_md_path.parent
    try:
        dir_bytes = sum(
            p.stat().st_size
            for p in skill_dir.rglob("*")
            if not p.is_symlink() and p.is_file()
        )
    except OSError:
        dir_bytes = 0
    if dir_bytes <= 0:
        dir_bytes = skill_md_path.stat().st_size

    return {
        "name": name,
        "team": _resolve_skill_team(skill_md_path, skill_root),
        "description": description,
        "tags": tags,
        "path": str(skill_md_path),
        "bytes": dir_bytes,
    }


def build_skill_catalog(skill_dirs: list[Path]) -> list[dict[str, Any]]:
    """Scan skill_dirs for */SKILL.md and */*/SKILL.md and return Level-1 metadata."""
    catalog: list[dict[str, Any]] = []
    by_name: dict[str, dict[str, Any]] = {}
    for skill_dir in skill_dirs:
        if not skill_dir.is_dir():
            continue
        candidates = sorted(
            {*skill_dir.glob("*/SKILL.md"), *skill_dir.glob("*/*/SKILL.md")}
        )
        for skill_md in candidates:
            entry = parse_skill_frontmatter(skill_md, skill_root=skill_dir)
            name = entry["name"]
            if name in by_name:
                if by_name[name]["team"] == "general" and entry["team"] != "general":
                    by_name[name]["team"] = entry["team"]
                continue
            by_name[name] = entry
            catalog.append(entry)
    return catalog


def _one_liner(description: str, max_len: int = 120) -> str:
    """Return first sentence of description, capped at max_len characters."""
    collapsed = " ".join(description.split())
    if not collapsed:
        return ""
    first = collapsed.split(". ", 1)[0].strip()
    if collapsed.startswith(first + ".") and not first.endswith("."):
        first += "."
    if len(first) <= max_len:
        return first
    return first[: max_len - 3].rstrip() + "..."


def list_skills_by_team(skill_dirs: list[Path]) -> dict[str, list[dict[str, str]]]:
    """Return {team: [{'name': ..., 'one_liner': ...}]} grouped by team folder."""
    grouped: dict[str, list[dict[str, str]]] = {}
    for entry in build_skill_catalog(skill_dirs):
        team = str(entry.get("team") or "general")
        grouped.setdefault(team, []).append(
            {
                "name": str(entry["name"]),
                "one_liner": _one_liner(str(entry.get("description", ""))),
            }
        )
    return {
        team: sorted(items, key=lambda item: item["name"])
        for team, items in sorted(grouped.items())
    }


def _resolve_skill_allowlist(agent_name: str, allowlist: list[str] | None) -> set[str]:
    """Return normalized skill allowlist from explicit list or agent roster."""
    if allowlist is not None:
        return {s.strip() for s in allowlist if s.strip()}
    from pilot.agents import load_roster

    roster = load_roster()
    spec = roster.get(agent_name, {})
    return {str(s).strip() for s in spec.get("skills", []) if str(s).strip()}


def _score_catalog_idf(
    query_tokens: set[str], catalog: list[dict[str, Any]]
) -> dict[str, float]:
    """Compute IDF-weighted relevance scores for catalog entries (stdlib BM25-lite)."""
    if not query_tokens or not catalog:
        return {}
    n_docs = len(catalog)
    doc_tokens: dict[str, set[str]] = {}
    df: dict[str, int] = {}
    for entry in catalog:
        parts = [entry["name"], entry["description"], *entry.get("tags", [])]
        toks = _tokenize(" ".join(parts))
        doc_tokens[entry["name"]] = toks
        for tok in toks & query_tokens:
            df[tok] = df.get(tok, 0) + 1

    scores: dict[str, float] = {}
    for name, toks in doc_tokens.items():
        score = 0.0
        for tok in toks & query_tokens:
            idf = math.log(
                1.0 + (n_docs - df.get(tok, 0) + 0.5) / (df.get(tok, 0) + 0.5)
            )
            score += idf
        if score > 0.0:
            scores[name] = score
    return scores


def find_skills(
    query: str, skill_dirs: list[Path], limit: int = 3
) -> list[dict[str, Any]]:
    """Return top-k Level-1 skill metadata entries matching query via IDF ranking."""
    catalog = build_skill_catalog(skill_dirs)
    q_tokens = _tokenize(query)
    idf_scores = _score_catalog_idf(q_tokens, catalog)
    ranked: list[tuple[float, int, str, dict[str, Any]]] = []
    for entry in catalog:
        score = idf_scores.get(entry["name"], 0.0)
        if score > 0.0:
            ranked.append((-score, int(entry["bytes"]), entry["name"], entry))
    ranked.sort(key=lambda row: (row[0], row[1], row[2]))
    return [row[3] for row in ranked[:limit]]


def switch_skills_for_task(
    task_text: str,
    agent_name: str,
    skill_dirs: list[Path],
    max_bytes: int = 16384,
    allowlist: list[str] | None = None,
    max_skills: int = 3,
) -> dict[str, Any]:
    """Score catalog entries via IDF + allowlist and select up to max_skills within max_bytes."""
    catalog = build_skill_catalog(skill_dirs)
    task_tokens = _tokenize(task_text)
    allowed = _resolve_skill_allowlist(agent_name, allowlist)
    idf_scores = _score_catalog_idf(task_tokens, catalog)

    scored: list[tuple[float, int, str, dict[str, Any]]] = []
    for entry in catalog:
        score = idf_scores.get(entry["name"], 0.0)
        if entry["name"] in allowed:
            score += 2.0
        if score > 0.0:
            scored.append((-score, int(entry["bytes"]), entry["name"], entry))

    scored.sort(key=lambda row: (row[0], row[1], row[2]))

    selected: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    total_bytes = 0
    for _, _, _, entry in scored:
        src_dir = Path(entry["path"]).parent
        findings = scan_skill_content(src_dir)
        if findings:
            skipped.append(
                {
                    "name": entry["name"],
                    "reason": f"security_scan: {findings[0]}",
                    "findings": findings,
                }
            )
            continue
        entry_bytes = int(entry["bytes"])
        if len(selected) < max_skills and total_bytes + entry_bytes <= max_bytes:
            selected.append(entry)
            total_bytes += entry_bytes
        else:
            dropped.append(entry)

    return {
        "selected": selected,
        "dropped": dropped,
        "skipped": skipped,
        "total_bytes": total_bytes,
    }


class HydratedSkills(list[str]):
    """List of hydrated skill names that also carries skipped skill details."""

    def __init__(
        self,
        items: list[str] | None = None,
        *,
        skipped: list[dict[str, str]] | None = None,
    ) -> None:
        super().__init__(items or [])
        self.skipped: list[dict[str, str]] = list(skipped or [])


def hydrate_repo_skills(
    repo_root: Path,
    *,
    global_dir: Path | None = None,
    task_text: str = "",
    stack: str = "",
    max_skills: int = 6,
) -> HydratedSkills:
    """Copy core + stack/task-matched skills from global_dir/skills to repo .agents/skills/."""
    base_global = global_dir if global_dir is not None else (Path.home() / ".agent")
    global_skills_dir = base_global / "skills"
    if not global_skills_dir.is_dir():
        return HydratedSkills()

    catalog = build_skill_catalog([global_skills_dir])
    by_name = {entry["name"]: entry for entry in catalog}
    selected: list[dict[str, Any]] = []
    seen: set[str] = set()

    for core_name in ("pilot-company", "anti-sycophancy", "deslop", "ponytail"):
        if len(selected) >= max_skills:
            break
        if core_name in by_name and core_name not in seen:
            selected.append(by_name[core_name])
            seen.add(core_name)

    query = f"{stack} {task_text}".strip()
    if query and len(selected) < max_skills:
        for match in find_skills(query, [global_skills_dir], limit=max_skills):
            if len(selected) >= max_skills:
                break
            mname = str(match["name"])
            if mname in by_name and mname not in seen:
                selected.append(by_name[mname])
                seen.add(mname)

    lock_path = repo_root / ".agent" / "skills.lock"
    hydrated: list[str] = []
    skipped: list[dict[str, str]] = []
    current_bytes = 0
    for entry in selected:
        src_dir = Path(entry["path"]).parent
        findings = scan_skill_content(src_dir)
        if findings:
            skipped.append(
                {
                    "name": str(entry["name"]),
                    "reason": f"security_scan: {findings[0]}",
                }
            )
            continue
        entry_bytes = int(entry.get("bytes", 0))
        budget_ok, budget_reason = check_always_loaded_budget(
            current_bytes, entry_bytes
        )
        if not budget_ok:
            skipped.append({"name": str(entry["name"]), "reason": budget_reason})
            continue
        dst_dir = repo_root / ".agents" / "skills" / entry["name"]
        _copy_dir_no_symlinks(src_dir, dst_dir)
        record_skill_lock(
            lock_path,
            entry["name"],
            repo="local:global",
            commit="hydrated",
            scan_ok=True,
        )
        current_bytes += entry_bytes
        hydrated.append(entry["name"])
    return HydratedSkills(hydrated, skipped=skipped)


def publish_skill_to_global(
    skill_dir: Path,
    *,
    global_dir: Path,
    category: str = "domain",
) -> dict[str, Any]:
    """Validate, static-scan, copy without symlinks, and lock a skill into global_dir."""
    if not (skill_dir / "SKILL.md").is_file():
        raise ValueError(f"SKILL.md not found in '{skill_dir}'")
    clean_category = category.strip().strip("/")
    if not clean_category or "/" in clean_category or ".." in clean_category:
        raise ValueError(f"Invalid skill category '{category}'")
    findings = scan_skill_content(skill_dir)
    if findings:
        raise ValueError(
            f"Skill '{skill_dir.name}' failed static scan: {'; '.join(findings)}"
        )

    skill_name = skill_dir.name
    target_dir = global_dir / "skills" / clean_category / skill_name
    _copy_dir_no_symlinks(skill_dir, target_dir)
    lock_entry = record_skill_lock(
        global_dir / "skills.lock",
        skill_name,
        repo=f"local:{clean_category}",
        commit="published",
        scan_ok=True,
    )
    return {
        "name": skill_name,
        "category": clean_category,
        "path": str(target_dir),
        **lock_entry,
    }


_DATA_SKILLS_DIR = Path(__file__).resolve().parent / "data" / "skills"
PILOT_SKILL_MD = (
    "---\n"
    "name: pilot\n"
    "description: Pilot orchestration and chat commands.\n"
    "---\n\n"
    "# Pilot\n\n"
    "Every user message routes to Maya (orchestrator-only); delegate coding/research/QA to specialists.\n\n"
    "Use `/pilot help|setup|status|plan|approve|build|fix|qa|red|docs|research|skills|expert|mcp|writer|retro|stop`.\n"
)


def collect_role_skill_files(
    skill_names: list[str] | tuple[str, ...] | set[str],
    skills_root: Path | None = None,
) -> dict[str, str]:
    """Resolve skill allowlist (plus pilot) against pilot/data/skills/ with static scan."""
    root = _DATA_SKILLS_DIR if skills_root is None else skills_root
    by_name: dict[str, Path] = {}
    if root.is_dir():
        for skill_md in sorted(root.rglob("SKILL.md")):
            if skill_md.is_symlink():
                continue
            skill_dir = skill_md.parent
            by_name.setdefault(skill_dir.name, skill_dir)
            meta = parse_skill_frontmatter(skill_md, skill_root=root)
            fm_name = str(meta.get("name") or "").strip()
            if fm_name:
                by_name.setdefault(fm_name, skill_dir)

    collected: dict[str, str] = {}
    for raw_name in dict.fromkeys([*skill_names, "pilot"]):
        name = str(raw_name).strip()
        if not name:
            continue
        skill_dir = by_name.get(name)
        if skill_dir is None:
            if name == "pilot":
                collected["pilot/SKILL.md"] = PILOT_SKILL_MD
            continue
        try:
            findings = scan_skill_content(skill_dir)
        except ValueError:
            continue
        if findings:
            continue
        for item in sorted(skill_dir.rglob("*")):
            if item.is_symlink() or not item.is_file():
                continue
            if "node_modules" in item.parts:
                continue
            rel = f"{name}/{item.relative_to(skill_dir).as_posix()}"
            collected[rel] = item.read_text(encoding="utf-8", errors="replace")
    return collected


def build_host_skill_files(
    target_skills_dir: Path,
    skills_root: Path | None = None,
) -> dict[Path, str]:
    """Build {target_skills_dir / rel: content} for all 14 specialists plus pilot."""
    from pilot.agents import load_company_roster, load_roster

    names: list[str] = ["pilot"]
    for spec in load_roster().values():
        names.extend(str(s) for s in spec.get("skills", []))
    for comp in load_company_roster().values():
        if not comp.get("orchestrator_only", False):
            names.extend(str(s) for s in comp.get("skills", []))
    rel_map = collect_role_skill_files(names, skills_root=skills_root)
    return {target_skills_dir / rel: content for rel, content in rel_map.items()}


def sync_repo_domain_skills_to_global(
    repo_root: Path,
    *,
    global_dir: Path,
) -> list[dict[str, Any]]:
    """Publish repo domain skills not yet present in global_dir/skills."""
    global_skills_dir = global_dir / "skills"
    existing_names = {
        entry["name"] for entry in build_skill_catalog([global_skills_dir])
    }
    published: list[dict[str, Any]] = []
    source_roots = (
        repo_root / "skills" / "domain",
        repo_root / ".agents" / "skills",
    )
    for src_root in source_roots:
        if not src_root.is_dir():
            continue
        for candidate in sorted(src_root.iterdir()):
            if not candidate.is_dir() or candidate.name == "pilot":
                continue
            if not (candidate / "SKILL.md").is_file():
                continue
            if candidate.name in existing_names:
                continue
            entry = publish_skill_to_global(
                candidate, global_dir=global_dir, category="domain"
            )
            existing_names.add(candidate.name)
            published.append(entry)
    return published


_PROTECTED_DYNAMIC_SKILLS = frozenset({"pilot", "pilot-company"})


def _find_skill_source_dir(name: str, search_roots: list[Path]) -> Path | None:
    """Locate a skill directory by directory name or frontmatter name across search_roots."""
    for root in search_roots:
        if not root.is_dir():
            continue
        for skill_md in sorted(root.rglob("SKILL.md")):
            if skill_md.is_symlink():
                continue
            skill_dir = skill_md.parent
            if skill_dir.name == name:
                return skill_dir
            meta = parse_skill_frontmatter(skill_md, skill_root=root)
            if str(meta.get("name") or "").strip() == name:
                return skill_dir
    return None


def find_missing_roster_skills(skill_dirs: list[Path]) -> dict[str, list[str]]:
    """Return {specialist: [missing_skills...]} for allowlisted skills absent from skill_dirs."""
    from pilot.agents import load_roster

    available = {str(entry["name"]) for entry in build_skill_catalog(skill_dirs)}
    missing: dict[str, list[str]] = {}
    for specialist, spec in sorted(load_roster().items()):
        absent = sorted(
            s
            for s in {str(x).strip() for x in spec.get("skills", []) if str(x).strip()}
            if s not in available
        )
        if absent:
            missing[specialist] = absent
    return missing


def sync_active_skills(
    project_root: Path,
    selected_skills: list[str],
    *,
    global_dir: Path | None = None,
) -> dict[str, Any]:
    """Load 1-3 active skills into .agents/skills and .claude/skills, unloading prior dynamic ones."""
    loaded_path = project_root / ".agent" / ".loaded_skills.json"
    prev_data = read_json(loaded_path, {"skills": []})
    prev_skills = [
        str(s).strip()
        for s in (prev_data.get("skills", []) if isinstance(prev_data, dict) else [])
        if str(s).strip()
    ]
    target_roots = (
        project_root / ".agents" / "skills",
        project_root / ".claude" / "skills",
    )

    desired: list[str] = []
    for raw in selected_skills:
        name = str(raw).strip()
        if not name or name in _PROTECTED_DYNAMIC_SKILLS or name in desired:
            continue
        desired.append(name)
        if len(desired) >= 3:
            break

    desired_set = set(desired)
    unloaded: list[str] = []
    for old_name in prev_skills:
        if (
            old_name in desired_set
            or old_name in _PROTECTED_DYNAMIC_SKILLS
            or "/" in old_name
            or "\\" in old_name
            or old_name in (".", "..")
        ):
            continue
        removed_any = False
        for troot in target_roots:
            dst = troot / old_name
            if dst.is_dir() and not dst.is_symlink():
                shutil.rmtree(dst)
                removed_any = True
        if removed_any:
            unloaded.append(old_name)

    gdir = (Path.home() / ".agent") if global_dir is None else global_dir
    search_roots = [gdir / "skills", _DATA_SKILLS_DIR]
    loaded: list[str] = []
    skipped: list[str] = []
    skipped_reasons: dict[str, str] = {}
    for name in desired:
        if all(
            (troot / name).is_dir() and not (troot / name).is_symlink()
            for troot in target_roots
        ):
            loaded.append(name)
            continue
        src_dir = _find_skill_source_dir(name, search_roots)
        if src_dir is None:
            skipped.append(name)
            skipped_reasons[name] = (
                "not installed in ~/.agent/skills/ or pilot/data/skills/ (use find-skills)"
            )
            continue
        try:
            findings = scan_skill_content(src_dir)
        except ValueError as exc:
            skipped.append(name)
            skipped_reasons[name] = f"quarantine scan error: {exc}"
            continue
        if findings:
            skipped.append(name)
            detail = findings[0].get("detail") or findings[0].get("kind", "blocked")
            skipped_reasons[name] = f"quarantine scan failed: {detail}"
            continue
        for troot in target_roots:
            dst = troot / name
            if dst.exists() and not dst.is_symlink():
                shutil.rmtree(dst)
            _copy_dir_no_symlinks(src_dir, dst)
        loaded.append(name)

    write_json_atomic(loaded_path, {"skills": loaded})
    return {
        "loaded": loaded,
        "unloaded": unloaded,
        "skipped": skipped,
        "skipped_reasons": skipped_reasons,
    }
