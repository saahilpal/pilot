"""14-specialist roster loader, handoff brief builder, and review catch-rate tracker."""

from __future__ import annotations

import json
import posixpath
import tomllib
from pathlib import Path
from typing import Any

from pilot.storage import project_lock, read_json, write_json_atomic

_INDEX_PATH = Path(__file__).resolve().parent / "data" / "index.toml"
DEFAULT_STEP_LIMIT = 20
STUCK_OPTIONS = ["Try again", "Skip this", "Change the plan", "Explain"]
ANTI_SLOP_RULES = (
    "Search existing code before writing new helpers (no duplicate logic).",
    "No stubs, TODO/FIXME placeholders, unused imports, debug prints, or silent excepts.",
    "Never weaken or edit tests to make broken code pass.",
    "Only claim verified behavior backed by fresh command output.",
    "Say 'NO — [evidence]' when a proposal breaks invariants or adds bloat; never agree to please.",
)


def load_roster(index_path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Load compact specialist index (<4 KB)."""
    path = _INDEX_PATH if index_path is None else index_path
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    return data.get("agents", {})


def load_company_roster(index_path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Load the 15-role company roster."""
    path = _INDEX_PATH if index_path is None else index_path
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    return data.get("company", {})


def resolve_specialist_name(agent_name: str, index_path: Path | None = None) -> str:
    """Resolve a company role name (e.g. 'nina') to its specialist key ('backend')."""
    low = agent_name.strip().lower()
    agents = load_roster(index_path)
    if low in agents:
        return low
    company = load_company_roster(index_path)
    if low in company:
        return str(company[low].get("specialist") or low).lower()
    return low


def get_specialist(name: str, index_path: Path | None = None) -> dict[str, Any]:
    """Lazy-load a single specialist definition by specialist or company role name."""
    low = name.strip().lower()
    roster = load_roster(index_path)
    resolved = resolve_specialist_name(low, index_path)
    if resolved not in roster:
        raise ValueError(f"Unknown specialist: {name}")
    spec = dict(roster[resolved])
    spec["name"] = resolved
    spec["step_limit"] = DEFAULT_STEP_LIMIT
    company = load_company_roster(index_path)
    if low in company:
        comp = company[low]
        spec["company_name"] = low
        if "write_paths" in comp:
            spec["write_paths"] = list(comp["write_paths"])
        if "skills" in comp:
            spec["skills"] = list(
                dict.fromkeys([*spec.get("skills", []), *comp["skills"]])
            )
    return spec


def validate_writer_agent(agent: str, index_path: Path | None = None) -> str | None:
    """Return an error message if agent is invalid, default, orchestrator-only, or read-only, else None."""
    low = agent.strip().lower()
    if not low:
        return "Writer agent name cannot be empty."
    if low == "main":
        return "Default agent 'main' cannot acquire the single-writer lock; use a named specialist."
    company = load_company_roster(index_path)
    roster = load_roster(index_path)
    if low in company:
        comp = company[low]
        if comp.get("orchestrator_only", False):
            return f"Agent '{agent}' is orchestrator-only and cannot acquire the single-writer lock."
        write_paths = (
            comp["write_paths"]
            if "write_paths" in comp
            else roster.get(resolve_specialist_name(low, index_path), {}).get(
                "write_paths"
            )
        )
        if write_paths == []:
            return f"Agent '{agent}' is read-only and cannot acquire the single-writer lock."
        return None
    if low in roster:
        if roster[low].get("write_paths") == []:
            return f"Agent '{agent}' is read-only and cannot acquire the single-writer lock."
        return None
    return f"Unknown agent '{agent}' cannot acquire the single-writer lock; use a named specialist."


def build_handoff_brief(
    specialist_name: str,
    *,
    objective: str,
    output_format: str,
    shared_files: list[str] | None = None,
    project_root: Path | None = None,
    global_dir: Path | None = None,
    skill_dirs: list[Path] | None = None,
    task_text: str = "",
) -> dict[str, Any]:
    """Build a structured handoff brief passing file names, never summaries."""
    spec = get_specialist(specialist_name)
    files = list(
        shared_files
        or [".agent/constitution.md", ".agent/decisions.json", ".agent/docs/README.md"]
    )
    base_global = global_dir if global_dir is not None else (Path.home() / ".agent")
    private_memory_path = str(base_global / "agents" / spec["name"] / "memory")

    state: dict[str, Any] = {}
    relevant_episodes: list[dict[str, Any]] = []
    if project_root is not None:
        agent_dir = project_root / ".agent"
        state = read_json(agent_dir / "state.json", {})
        from pilot.memory import replay_relevant_episodes

        raw_episodes = replay_relevant_episodes(
            agent_dir,
            task_text or objective,
            files=shared_files,
            limit=3,
        )
        relevant_episodes = [
            {
                "task": str(ep.get("task") or "")[:120],
                "fix": " ".join(
                    str(ep.get("fix_summary") or ep.get("fix") or "").split()
                )[:120],
            }
            for ep in raw_episodes
        ]

    data_skills = Path(__file__).resolve().parent / "data" / "skills"
    default_dirs = (
        [
            project_root / ".agents" / "skills",
            project_root / "skills",
            base_global / "skills",
            data_skills,
        ]
        if project_root is not None
        else [base_global / "skills", data_skills]
    )
    effective_skill_dirs = skill_dirs if skill_dirs is not None else default_dirs
    skill_paths: list[str] = []
    if effective_skill_dirs:
        from pilot.skills import switch_skills_for_task

        switched = switch_skills_for_task(
            task_text or objective,
            specialist_name,
            effective_skill_dirs,
            allowlist=list(spec.get("skills", [])),
        )
        skill_paths = [str(item["path"]) for item in switched.get("selected", [])]

    review_stats = state.get("review_stats", {})
    skip_review_recommended = bool(
        isinstance(review_stats, dict)
        and review_stats.get("recommend_dial_down", False)
    )

    return {
        "agent": specialist_name,
        "role": spec["role"],
        "effort": spec["effort"],
        "step_limit": spec["step_limit"],
        "objective": objective,
        "output_format": output_format,
        "write_paths": spec["write_paths"],
        "internet_allowed": spec["internet"],
        "skills": spec["skills"],
        "read_files": files,
        "skill_paths": skill_paths,
        "private_memory_path": private_memory_path,
        "single_writer_owner": state.get("single_writer_owner"),
        "active_run_id": state.get("active_run_id"),
        "skip_review_recommended": skip_review_recommended,
        "relevant_episodes": relevant_episodes,
        "anti_slop_rules": list(ANTI_SLOP_RULES),
    }


def render_agent_md(name: str) -> str:
    """Render Markdown instructions for a specialist in the roster."""
    spec = get_specialist(name)
    write_paths = ", ".join(spec.get("write_paths", [])) or "(read-only)"
    skills = ", ".join(spec.get("skills", [])) or "(none)"
    return (
        f"# Specialist: {name}\n\n"
        f"- **Role**: {spec.get('role', '')}\n"
        f"- **When to use**: {spec.get('when', '')}\n"
        f"- **Effort**: {spec.get('effort', 'medium')}\n"
        f"- **Step limit**: {spec.get('step_limit', DEFAULT_STEP_LIMIT)}\n"
        f"- **Allowed skills**: {skills}\n"
        f"- **Write paths**: {write_paths}\n"
        f"- **Internet access**: {bool(spec.get('internet', False))}\n"
        f"- **Private memory path**: `~/.agent/agents/{name}/memory/`\n"
    )


def specialist_aliases(index_path: Path | None = None) -> dict[str, list[str]]:
    """Map each specialist key to its non-orchestrator company alias names."""
    aliases: dict[str, list[str]] = {}
    for cname, comp in load_company_roster(index_path).items():
        if comp.get("orchestrator_only", False):
            continue
        spec_name = str(comp.get("specialist") or "").strip().lower()
        if spec_name:
            aliases.setdefault(spec_name, []).append(cname)
    return aliases


def format_specialist_description(
    name: str, spec: dict[str, Any], aliases: list[str] | None = None
) -> str:
    """Format specialist description including company aliases for host routing."""
    role = str(spec.get("role") or name).strip()
    when = str(spec.get("when") or "").strip()
    base = f"{role}. Use when: {when}" if when else role
    if aliases:
        return f"{base} (Aliases: {', '.join(aliases)})"
    return base


def specialist_contract_lines(
    name: str,
    spec: dict[str, Any] | None = None,
    *,
    skill_path_prefix: str | None = None,
) -> list[str]:
    """Return standing role contract lines for host agent definitions."""
    info = get_specialist(name) if spec is None else spec
    write_paths = ", ".join(info.get("write_paths", [])) or "(read-only)"
    skills = [str(s) for s in info.get("skills", [])]
    lines = [
        f"Role: {info.get('role', name)}",
        f"Write paths: {write_paths}",
        f"Internet allowed: {bool(info.get('internet', False))}",
        f"Private memory path: ~/.agent/agents/{name}/memory/",
    ]
    if skills:
        if skill_path_prefix:
            refs = ", ".join(f"{skill_path_prefix}/{s}/SKILL.md" for s in skills)
            lines.append(f"Skills: {refs}")
        else:
            lines.append(f"Skills: {', '.join(skills)}")
    lines.append(
        "Token economy: locate symbols with synap/rg first; "
        "read_file only targeted StartLine..EndLine ranges (<=150 lines), never whole files."
    )
    lines.append("Rules:")
    lines.extend(f"- {rule}" for rule in ANTI_SLOP_RULES)
    return lines


def render_host_agent_markdown(
    name: str,
    *,
    tools: list[str],
    skills: list[str],
    description: str,
    disallowed_tools: list[str] | None = None,
    model: str | None = None,
    subagent: bool | None = None,
    main_agent: bool | None = None,
    spec: dict[str, Any] | None = None,
    skill_path_prefix: str | None = None,
) -> str:
    """Render host-native Markdown agent definition with YAML frontmatter."""
    fm = [
        "---",
        f"name: {name}",
        f"description: {json.dumps(description)}",
    ]
    if subagent is not None:
        fm.append(f"subagent: {'true' if subagent else 'false'}")
    if main_agent is not None:
        fm.append(f"mainAgent: {'true' if main_agent else 'false'}")
    fm.append(f"tools: {json.dumps(tools)}")
    if disallowed_tools:
        fm.append(f"disallowedTools: {json.dumps(disallowed_tools)}")
    if model:
        fm.append(f"model: {model}")
    fm.append(f"skills: {json.dumps(skills)}")
    fm.append("---")

    body_lines = [f"# Agent: {name}", ""]
    if spec is not None:
        body_lines.extend(
            specialist_contract_lines(name, spec, skill_path_prefix=skill_path_prefix)
        )
    else:
        body_lines.extend(
            [
                f"Role: {description}",
                "Orchestrator-only: route every user message through Maya and delegate coding/research/QA to specialists.",
                f"Private memory path: ~/.agent/agents/{name}/memory/",
                "Rules:",
                *(f"- {rule}" for rule in ANTI_SLOP_RULES),
            ]
        )
    return "\n".join([*fm, "", *body_lines]) + "\n"


def validate_skill_for_agent(agent_name: str, skill_name: str) -> bool:
    """Return True if skill_name is in the specialist's skills allowlist."""
    spec = get_specialist(agent_name)
    return skill_name in spec.get("skills", [])


def _extract_target_path(action: str, target_path: str | None) -> str | None:
    """Resolve target path from explicit argument or write:/edit: action string."""
    if target_path is not None:
        return target_path
    if action.startswith(("write:", "edit:")):
        return action.split(":", 1)[1]
    return None


def _normalize_rel_path(
    path_str: str, project_root: Path | None = None
) -> str | None:
    """Normalize separators, collapse '..' and symlinks, and verify project containment."""
    raw = path_str.replace("\\", "/").strip()
    if not raw:
        return None
    if project_root is not None:
        root_resolved = project_root.resolve()
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = root_resolved / raw
        try:
            resolved = candidate.resolve()
        except OSError:
            return None
        if resolved != root_resolved and root_resolved not in resolved.parents:
            return None
        return resolved.relative_to(root_resolved).as_posix()

    if raw.startswith("/"):
        return None
    norm = posixpath.normpath(raw)
    if norm == "." or norm.startswith("..") or norm.startswith("/"):
        return None
    return norm


def _path_allowed(
    path_str: str, write_paths: list[str], project_root: Path | None = None
) -> bool:
    """Return True if path_str matches any allowed write_paths prefix."""
    if not write_paths:
        return False
    norm_target = _normalize_rel_path(path_str, project_root=project_root)
    if norm_target is None:
        return False
    for prefix in write_paths:
        norm_prefix = _normalize_rel_path(prefix)
        if not norm_prefix:
            continue
        if norm_target == norm_prefix:
            return True
        dir_prefix = norm_prefix if norm_prefix.endswith("/") else f"{norm_prefix}/"
        if norm_target.startswith(dir_prefix):
            return True
    return False


def _stuck_result(reason: str) -> dict[str, Any]:
    """Build a standardized stuck-card response."""
    return {"stuck": True, "options": list(STUCK_OPTIONS), "reason": reason}


def check_agent_guard(
    agent_name: str,
    *,
    step_count: int,
    action: str,
    recent_actions: list[str],
    target_path: str | None = None,
) -> dict[str, Any]:
    """Check step limit, 3x repeated-action loop, and write_paths drift."""
    spec = get_specialist(agent_name)
    if step_count >= DEFAULT_STEP_LIMIT:
        return _stuck_result(
            f"Step limit reached ({step_count} >= {DEFAULT_STEP_LIMIT})"
        )
    if (
        len(recent_actions) >= 2
        and recent_actions[-1] == action
        and recent_actions[-2] == action
    ):
        return _stuck_result(f"Repeated action loop detected: {action}")
    if (
        len(recent_actions) >= 3
        and recent_actions[-1] != action
        and recent_actions[-2] == action
        and recent_actions[-3] == recent_actions[-1]
    ):
        return _stuck_result(
            f"Alternating action loop detected: {recent_actions[-1]} <-> {action}"
        )
    effective_path = _extract_target_path(action, target_path)
    if effective_path is not None and not _path_allowed(
        effective_path, spec.get("write_paths", [])
    ):
        return _stuck_result(
            f"Target path '{effective_path}' is outside allowed write_paths for {agent_name}"
        )
    return {"stuck": False, "options": [], "reason": ""}


def parse_handoff_files(handoff_path: Path) -> list[str]:
    """Extract scoped file paths from a 10-line handoff file's `files:` field."""
    if not handoff_path.is_file():
        return []
    for line in handoff_path.read_text(encoding="utf-8").splitlines():
        if line.lower().startswith("files:"):
            raw = line.split(":", 1)[1]
            return [item.strip() for item in raw.split(",") if item.strip()]
    return []


def record_review_outcome(agent_dir: Path, caught_real_issue: bool) -> dict[str, Any]:
    """Track how often reviewer handoffs catch a real problem to auto-tune review frequency."""
    with project_lock(agent_dir):
        state = read_json(agent_dir / "state.json", {})
        stats = state.setdefault("review_stats", {"total": 0, "caught": 0})
        stats["total"] = int(stats.get("total", 0)) + 1
        if caught_real_issue:
            stats["caught"] = int(stats.get("caught", 0)) + 1
        total = stats["total"]
        caught = stats["caught"]
        stats["catch_rate"] = round(caught / total, 3) if total else 0.0
        stats["recommend_dial_down"] = total >= 10 and stats["catch_rate"] < 0.1
        write_json_atomic(agent_dir / "state.json", state)
    return stats
