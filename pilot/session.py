"""Session startup and handoff progress tracking."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from pilot.installer import init_global_layout
from pilot.memory import replay_relevant_episodes
from pilot.security import build_clean_env
from pilot.skills import (
    CURATED_BEST_SKILLS,
    find_skills,
    hydrate_repo_skills,
    sync_active_skills,
)
from pilot.state_machine import REQUIRED_DOCS, record_user_approval
from pilot.storage import (
    append_event,
    project_lock,
    read_json,
    seal_state_files,
    write_json_atomic,
)
from pilot.synapse import build_ranked_repo_map

_RESEARCH_PROMPT_KEYWORDS = (
    "research",
    "unknown",
    "find",
    "compare",
    "best-practice",
    "best practice",
    "investigate",
    "benchmark",
    "alternatives",
)
_TEST_PROMPT_KEYWORDS = ("test", "qa", "verify", "pytest", "unittest", "coverage")
_FRONTEND_PROMPT_KEYWORDS = (
    "ui",
    "ux",
    "css",
    "frontend",
    "react",
    "component",
    "layout",
    "html",
    "style",
    "page",
)
_DOCS_PROMPT_KEYWORDS = (
    "doc",
    "docs",
    "spec",
    "prd",
    "design doc",
    "01-",
    "02-",
    "03-",
    "04-",
    "readme",
    "handover",
)
_SECURITY_PROMPT_KEYWORDS = (
    "security",
    "red",
    "red-team",
    "vuln",
    "xss",
    "sqli",
    "auth",
    "audit",
    "secret",
)

WELCOME_GUIDE = (
    "Pilot runs a 15-role AI engineering team led by Maya (PM) and Sam (EM).\n"
    "How to talk in chat: just talk naturally (every message routes to Maya), "
    "or use /pilot help, /pilot setup, /pilot status, /pilot plan, /pilot build, "
    '/pilot qa, /pilot red, and "approve all 4 docs".'
)


def build_welcome_guide() -> str:
    """Return the compact, screen-reader-friendly Pilot welcome and chat guide."""
    return WELCOME_GUIDE


def _read_git_head(repo_root: Path) -> str:
    """Return short git HEAD commit SHA, or 'none' if unavailable."""
    proc = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return "none"
    return proc.stdout.strip() or "none"


def _read_git_log(repo_root: Path, max_count: int = 5) -> list[str]:
    """Return recent git log lines, or an empty list if unavailable."""
    proc = subprocess.run(
        ["git", "log", f"--max-count={max_count}", "--oneline"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return []
    return [line for line in proc.stdout.splitlines() if line.strip()]


def _run_smoke(repo_root: Path, cmd: str) -> dict[str, Any]:
    """Run a smoke command in a secret-stripped environment."""
    proc = subprocess.run(
        cmd,
        cwd=str(repo_root),
        shell=True,
        capture_output=True,
        text=True,
        env=build_clean_env(),
        check=False,
    )
    return {
        "command": cmd,
        "returncode": proc.returncode,
        "ok": proc.returncode == 0,
        "stdout": proc.stdout[-2000:],
        "stderr": proc.stderr[-2000:],
    }


def session_start(repo_root: Path, smoke_cmd: str | None = None) -> dict[str, Any]:
    """Load session context (state, features, progress, git log) and run optional smoke check."""
    agent_dir = repo_root / ".agent"
    state = read_json(agent_dir / "state.json", {})
    features = read_json(agent_dir / "features.json", {"features": []})
    progress_path = agent_dir / "progress.md"
    progress = (
        progress_path.read_text(encoding="utf-8") if progress_path.exists() else ""
    )
    git_log = _read_git_log(repo_root)

    cmd = smoke_cmd or state.get("smoke_command")
    smoke = _run_smoke(repo_root, cmd) if cmd else None
    ok = True if smoke is None else bool(smoke["ok"])

    setup_prompt = None
    if not state.get("setup_done") and not state.get("setup_declined"):
        setup_prompt = "Launch the setup agent?"

    return {
        "ok": ok,
        "state": state,
        "features": features,
        "progress": progress,
        "git_log": git_log,
        "smoke": smoke,
        "setup_prompt": setup_prompt,
    }


def record_setup_choice(
    repo_root: Path,
    *,
    accepted: bool,
    repo_type: str | None = None,
    context_choice: str | None = None,
) -> dict[str, Any]:
    """Persist Sara setup acceptance/decline and repo baseline metadata."""
    agent_dir = repo_root / ".agent"
    with project_lock(agent_dir):
        state = read_json(agent_dir / "state.json", {})
        if accepted:
            state["setup_done"] = True
            state["setup_declined"] = False
            if repo_type:
                state["repo_type"] = repo_type
            if context_choice:
                state["context_choice"] = context_choice
        else:
            state["setup_declined"] = True
        write_json_atomic(agent_dir / "state.json", state)
    return state


def auto_detect_repo_profile(repo_root: Path) -> dict[str, Any]:
    """Detect repo type, primary stack, and suggested verify command without editing source."""
    has_pyproject = (repo_root / "pyproject.toml").is_file() or (
        repo_root / "setup.py"
    ).is_file()
    has_py_files = (
        any(repo_root.glob("*.py"))
        or ((repo_root / "src").is_dir() and any((repo_root / "src").rglob("*.py")))
        or ((repo_root / "tests").is_dir() and any((repo_root / "tests").rglob("*.py")))
    )
    has_pkg_json = (repo_root / "package.json").is_file()
    has_cargo = (repo_root / "Cargo.toml").is_file()
    has_gomod = (repo_root / "go.mod").is_file()

    stack = "unknown"
    suggested_verify = ""
    if has_pyproject or has_py_files:
        stack = "python"
        suggested_verify = (
            "python3 -m unittest discover -s tests -q"
            if (repo_root / "tests").is_dir()
            else "pytest"
        )
    elif has_pkg_json:
        stack = "node"
        suggested_verify = "npm test"
    elif has_cargo:
        stack = "rust"
        suggested_verify = "cargo test"
    elif has_gomod:
        stack = "go"
        suggested_verify = "go test ./..."

    non_meta = [
        p
        for p in repo_root.iterdir()
        if p.name not in {".git", ".agent", ".synap", ".claude", ".codex", ".agents"}
    ]
    repo_type = "existing" if (non_meta or stack != "unknown") else "new"
    return {
        "repo_type": repo_type,
        "stack": stack,
        "suggested_verify": suggested_verify,
    }


def setup_auto(
    repo_root: Path,
    *,
    use_case: str | None = None,
    profile: str = "core",
    global_dir: Path | None = None,
) -> dict[str, Any]:
    """Zero-friction Sara setup: auto-detect stack/repo_type and persist defaults."""
    detected_profile = auto_detect_repo_profile(repo_root)
    agent_dir = repo_root / ".agent"
    with project_lock(agent_dir):
        state = read_json(agent_dir / "state.json", {})
        if not state.get("phase"):
            state["phase"] = "Discover"
        state["setup_done"] = True
        state["setup_declined"] = False
        state["repo_type"] = detected_profile["repo_type"]
        state["detected_stack"] = detected_profile["stack"]
        state["seal_required"] = True
        state["profile"] = profile
        if use_case:
            state["use_case"] = use_case
        if detected_profile["suggested_verify"] and not state.get("verify_commands"):
            state["verify_commands"] = [detected_profile["suggested_verify"]]
        write_json_atomic(agent_dir / "state.json", state)
        seal_state_files(agent_dir)
    effective_global = (Path.home() / ".agent") if global_dir is None else global_dir
    global_skills = effective_global / "skills"
    if not global_skills.is_dir() or not any(global_skills.iterdir()):
        init_global_layout(effective_global)
    hydrated = hydrate_repo_skills(
        repo_root,
        global_dir=effective_global,
        task_text=use_case or "",
        stack=str(detected_profile["stack"]),
    )
    return {
        **state,
        "repo_profile": detected_profile,
        "hydrated_skills": hydrated,
        "curated_best_skills": list(CURATED_BEST_SKILLS),
    }


def _recommend_agent_for_prompt(agent_dir: Path, prompt_text: str) -> str:
    """Return phase-aware recommended specialist hint for prompt_text."""
    low = prompt_text.lower()
    state = read_json(agent_dir / "state.json", {})
    phase = str(state.get("phase") or "")
    experts_dir = agent_dir / "experts"
    experts_empty = not experts_dir.is_dir() or not any(experts_dir.iterdir())

    if phase in ("Discover", "Document"):
        if any(kw in low for kw in _DOCS_PROMPT_KEYWORDS):
            return "docs"
        return "researcher"
    if phase == "Verify":
        if any(kw in low for kw in _SECURITY_PROMPT_KEYWORDS):
            return "security"
        return "tester"
    if any(kw in low for kw in _RESEARCH_PROMPT_KEYWORDS) or (
        phase != "Build" and experts_empty
    ):
        return "researcher"
    if any(kw in low for kw in _TEST_PROMPT_KEYWORDS):
        return "tester"
    if any(kw in low for kw in _FRONTEND_PROMPT_KEYWORDS):
        return "frontend"
    return "backend"


_PHASE_PROCEDURES: dict[str, str] = {
    "Discover": "research unknowns and draft 4 docs in .agent/docs/01..04 (or `pilot cycle hotfix` for quick bugfixes)",
    "Document": "complete .agent/docs/01..04 and run blind vote before Approve",
    "Approve": "ask human for 'approve all 4 docs' (never run pilot approve)",
    "Build": "run `pilot team brief`, `pilot writer acquire <role>`, edit, then `pilot verify`",
    "Verify": "run Quinn tests + Mike red-team (.agent/vault/) before Ship",
    "Ship": "cycle shipped; run `pilot cycle new <ver>` (or `pilot cycle hotfix` for quick bugfixes) before coding",
}


_PROMPT_CACHE_FILE = ".prompt_cache.json"


def _prompt_state_fingerprint(
    project_root: Path,
    *,
    compute_repo_sha: bool = True,
    session_id: str = "default",
) -> dict[str, Any]:
    """Return current prompt-context state fingerprint."""
    agent_dir = project_root / ".agent"
    state = read_json(agent_dir / "state.json", {})
    fp: dict[str, Any] = {
        "session_id": session_id,
        "git_head": _read_git_head(project_root),
        "phase": state.get("phase") or "unknown",
        "writer": state.get("single_writer_owner") or "none",
        "setup_done": bool(state.get("setup_done")),
    }
    if compute_repo_sha:
        repo_map = build_ranked_repo_map(project_root, max_bytes=1024).strip()
        fp["repo_map_sha"] = hashlib.sha256(repo_map.encode("utf-8")).hexdigest()[:16]
    return fp


def record_prompt_cache(
    project_root: Path,
    repo_map: str | None = None,
    *,
    session_id: str = "default",
    last_prompt_sha: str | None = None,
    handover_nudged: bool | None = None,
) -> dict[str, Any]:
    """Persist prompt-context fingerprint to .agent/.prompt_cache.json."""
    agent_dir = project_root / ".agent"
    fp = _prompt_state_fingerprint(
        project_root, compute_repo_sha=repo_map is None, session_id=session_id
    )
    if repo_map is not None:
        fp["repo_map_sha"] = hashlib.sha256(repo_map.encode("utf-8")).hexdigest()[:16]
    if last_prompt_sha is not None:
        fp["last_prompt_sha"] = last_prompt_sha
    if handover_nudged is not None:
        fp["handover_nudged"] = handover_nudged
    write_json_atomic(agent_dir / _PROMPT_CACHE_FILE, fp)
    return fp


def _sync_if_changed(
    project_root: Path, agent_dir: Path, matched_skills: list[dict[str, Any]]
) -> None:
    selected = [str(m.get("name", "")).strip() for m in matched_skills if m.get("name")]
    if not selected:
        return
    loaded_data = read_json(agent_dir / ".loaded_skills.json", {})
    prev = [
        str(s).strip()
        for s in (loaded_data.get("skills", []) if isinstance(loaded_data, dict) else [])
        if str(s).strip()
    ]
    if selected[:3] != prev[:3]:
        sync_active_skills(project_root, selected)


def build_prompt_context(
    project_root: Path,
    prompt_text: str,
    max_bytes: int = 2048,
    *,
    include_repo_map: bool = True,
    include_welcome: bool = True,
    compact_delta: bool = False,
    include_skills_and_episodes: bool = False,
    sync_skills: bool = False,
) -> str:
    """Build a compact (<2 KB) prompt context or tiny (<250 B) delta when cached."""
    agent_dir = project_root / ".agent"
    state = read_json(agent_dir / "state.json", {})
    phase = state.get("phase") or "unknown"
    writer = state.get("single_writer_owner") or "none"
    rec_agent = _recommend_agent_for_prompt(agent_dir, prompt_text)
    skill_query = prompt_text.strip() or str(state.get("detected_stack") or "pilot")
    skill_dirs = [
        project_root / ".agents" / "skills",
        project_root / "skills",
        Path.home() / ".agent" / "skills",
        Path(__file__).resolve().parent / "data" / "skills",
    ]
    if compact_delta:
        parts = [f"Phase: {phase} | Writer: {writer} | RecommendedAgent: {rec_agent}"]
        if include_skills_and_episodes:
            matched_skills = find_skills(skill_query, skill_dirs, limit=3)
            if matched_skills:
                if sync_skills and (agent_dir / "state.json").is_file():
                    _sync_if_changed(project_root, agent_dir, matched_skills)
                skill_items = ", ".join(
                    f"{m['name']} ({m['path']})" for m in matched_skills
                )
                parts.append(f"Skills: {skill_items}")
            episodes = replay_relevant_episodes(agent_dir, prompt_text, limit=2)
            if episodes:
                ep_lines = ["Relevant episodes:"]
                for ep in episodes:
                    task = str(ep.get("task", ""))[:80]
                    fix = str(ep.get("fix_summary") or ep.get("fix") or "")[:80]
                    ep_lines.append(f"- {task}: {fix}")
                parts.append("\n".join(ep_lines))
        if include_repo_map:
            repo_map = build_ranked_repo_map(project_root, max_bytes=1024).strip()
            if repo_map:
                parts.append(f"Repo map:\n{repo_map}")
        delta = "\n".join(parts)
        encoded_delta = delta.encode("utf-8")
        if len(encoded_delta) > max_bytes:
            return encoded_delta[:max_bytes].decode("utf-8", errors="ignore").rstrip()
        return delta

    procedure = _PHASE_PROCEDURES.get(
        phase, "follow Discover -> Document -> Approve -> Build -> Verify -> Ship"
    )

    parts = [
        f"Phase: {phase} | Writer: {writer}",
        f"Procedure: {procedure}",
        "Orchestrator: Maya (delegate to specialists; never write source directly as Maya)",
        f"RecommendedAgent: {rec_agent}",
    ]
    if include_welcome and not state.get("setup_done"):
        parts.append(WELCOME_GUIDE)

    matched_skills = find_skills(skill_query, skill_dirs, limit=3)
    if matched_skills:
        if sync_skills and (agent_dir / "state.json").is_file():
            _sync_if_changed(project_root, agent_dir, matched_skills)
        skill_items = ", ".join(f"{m['name']} ({m['path']})" for m in matched_skills)
        parts.append(f"Skills: {skill_items}")

    episodes = replay_relevant_episodes(agent_dir, prompt_text, limit=2)
    if episodes:
        ep_lines = ["Relevant episodes:"]
        for ep in episodes:
            task = str(ep.get("task", ""))[:80]
            fix = str(ep.get("fix_summary") or ep.get("fix") or "")[:80]
            ep_lines.append(f"- {task}: {fix}")
        parts.append("\n".join(ep_lines))

    if include_repo_map:
        repo_map = build_ranked_repo_map(project_root, max_bytes=1024).strip()
        if repo_map:
            parts.append(f"Repo map:\n{repo_map}")

    ctx = "\n".join(parts)
    encoded = ctx.encode("utf-8")
    if len(encoded) > max_bytes:
        ctx = encoded[:max_bytes].decode("utf-8", errors="ignore").rstrip()
    return ctx


def build_session_start_context(root: Path, *, session_id: str = "default") -> str:
    """Build SessionStart context with full repo map and record .prompt_cache.json."""
    meta = session_start(root)
    parts = [build_prompt_context(root, "", include_repo_map=True)]
    record_prompt_cache(root, session_id=session_id, last_prompt_sha="")
    if meta.get("setup_prompt"):
        parts.append(f"Setup: {meta['setup_prompt']}")
    git_log = meta.get("git_log") or []
    if git_log:
        parts.append(f"Recent git: {git_log[0]}")
    return "\n".join(p for p in parts if p)


def build_subagent_start_context(root: Path, payload: dict[str, Any]) -> str:
    """Build concise SubagentStart context for the resolved specialist."""
    from pilot.agents import get_specialist, load_roster, resolve_specialist_name

    agent_dir = root / ".agent"
    state = read_json(agent_dir / "state.json", {})
    phase = state.get("phase") or "unknown"
    writer = state.get("single_writer_owner") or "none"
    raw_name = str(
        payload.get("agent_type")
        or payload.get("subagent_type")
        or payload.get("agent_name")
        or "main"
    ).strip()
    resolved = resolve_specialist_name(raw_name)
    if resolved in load_roster():
        spec = get_specialist(raw_name)
        write_paths = ", ".join(spec.get("write_paths", [])) or "(read-only)"
        skills = ", ".join(spec.get("skills", [])) or "(none)"
        return (
            f"Specialist: {resolved} (requested: {raw_name}) | Role: {spec.get('role', '')}\n"
            f"Phase: {phase} | Writer: {writer} | Write paths: {write_paths}\n"
            f"Skills: {skills} | Memory: ~/.agent/agents/{resolved}/memory/\n"
            "Contract: Follow 10-line handoff; acquire single-writer lock before source edits in Build; no stubs/TODOs."
        )
    return (
        f"Agent: {raw_name} | Phase: {phase} | Writer: {writer}\n"
        "Maya is orchestrator-only; delegate coding/research/QA to a specialist."
    )


def process_user_prompt_hook(
    root: Path,
    agent_dir: Path,
    prompt_text: str,
    *,
    session_id: str = "default",
) -> str:
    """Process UserPromptSubmit approvals, slash commands, and delta prompt context."""
    low = prompt_text.strip().lower()
    is_question = "?" in low
    negated = bool(
        re.search(
            r"\b(?:don't|dont|do\s+not|not|never|stop|why|if)\b",
            low,
        )
    )
    direct_approve = bool(
        re.search(
            r"^\s*(?:please\s+|i\s+)?approve(?:\s+all\s+4\s+docs|\s+all\s+docs|(?:(?:\s+|,\s*)0[1-4]-[a-z-]+(?:\.md)?)+)\s*[.!]?\s*$",
            low,
        )
    )
    if not is_question and not negated and direct_approve:
        if "approve all 4 docs" in low or "approve all docs" in low:
            targets = list(REQUIRED_DOCS)
        else:
            targets = [
                doc
                for doc in REQUIRED_DOCS
                if doc in low or doc.removesuffix(".md") in low
            ]
    else:
        targets = []
    if targets:
        approved = [
            doc
            for doc in targets
            if (agent_dir / "docs" / doc).is_file()
            and record_user_approval(agent_dir, doc)
        ]
        if approved:
            run_id = read_json(agent_dir / "state.json", {}).get(
                "active_run_id", "default"
            )
            append_event(
                agent_dir, run_id, "user_prompt:approve", {"docs": approved}
            )

    from pilot.commands import dispatch_slash_command, parse_chat_command_with_args

    chat_cmd, chat_args = parse_chat_command_with_args(prompt_text)
    has_approve = "approve" in low
    cache_path = agent_dir / _PROMPT_CACHE_FILE
    cached: dict[str, Any] | None = None
    if cache_path.is_file():
        try:
            loaded = read_json(cache_path, None)
            if isinstance(loaded, dict):
                cached = loaded
        except (OSError, ValueError):
            cached = None

    cur_fp = _prompt_state_fingerprint(
        root, compute_repo_sha=True, session_id=session_id
    )
    same_session = (
        cached is not None
        and cached.get("session_id", "default") == session_id
        and cached.get("git_head") == cur_fp["git_head"]
        and cached.get("phase") == cur_fp["phase"]
        and cached.get("writer") == cur_fp["writer"]
        and bool(cached.get("setup_done")) == cur_fp["setup_done"]
    )
    prompt_sha = (
        hashlib.sha256(prompt_text.strip().encode("utf-8")).hexdigest()[:16]
        if prompt_text.strip()
        else ""
    )
    prompt_changed = (
        bool(prompt_sha) and prompt_sha != cached.get("last_prompt_sha")
        if cached is not None
        else bool(prompt_sha)
    )
    repo_changed = bool(
        cached is not None and cached.get("repo_map_sha") != cur_fp.get("repo_map_sha")
    )
    already_nudged = bool(
        cached is not None
        and cached.get("session_id", "default") == session_id
        and cached.get("handover_nudged")
    )
    run_id = read_json(agent_dir / "state.json", {}).get("active_run_id", "default")
    events_path = agent_dir / "runs" / run_id / "events.jsonl"
    nudge_handover = (
        not already_nudged
        and events_path.is_file()
        and events_path.stat().st_size > 32768
    )
    handover_flag: bool | None = True if (already_nudged or nudge_handover) else None
    if same_session and not chat_cmd and not has_approve:
        ctx = build_prompt_context(
            root,
            prompt_text,
            include_repo_map=repo_changed,
            include_welcome=False,
            compact_delta=True,
            include_skills_and_episodes=prompt_changed,
            sync_skills=True,
        )
        if repo_changed or prompt_changed or nudge_handover:
            record_prompt_cache(
                root,
                session_id=session_id,
                last_prompt_sha=prompt_sha
                or (cached.get("last_prompt_sha") if cached else ""),
                handover_nudged=handover_flag,
            )
    else:
        ctx = build_prompt_context(
            root, prompt_text, include_repo_map=True, sync_skills=True
        )
        record_prompt_cache(
            root,
            session_id=session_id,
            last_prompt_sha=prompt_sha,
            handover_nudged=handover_flag,
        )
    if nudge_handover:
        cue = "Context high — run 'pilot docs handover' and open a fresh session."
        ctx = f"{ctx}\n{cue}".strip()

    if chat_cmd:
        try:
            cmd_result = dispatch_slash_command(root, chat_cmd, chat_args)
            cmd_summary = json.dumps(cmd_result.get("data", {}))[:1200]
            ctx = f"Command /pilot {chat_cmd}: {cmd_summary}\n{ctx}".strip()
        except Exception as exc:
            ctx = f"Command /pilot {chat_cmd} error: {exc}\n{ctx}".strip()
    return ctx


def session_end(repo_root: Path, summary: str) -> Path:
    """Append a timestamped summary entry to .agent/progress.md and return its path."""
    progress_path = repo_root / ".agent" / "progress.md"
    progress_path.parent.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    entry = f"- [{ts}] {summary.strip()}\n"
    with progress_path.open("a", encoding="utf-8") as handle:
        handle.write(entry)
    return progress_path
