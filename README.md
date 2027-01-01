<div align="center">

# Pilot

### The Deterministic AI Software Factory Harness

**Stop letting AI coding agents grade their own homework.**

> **GSTACK + GSD + Superpowers — enforced by OS sandboxes and PreToolUse hooks, not prompt wishes.**

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-zero%20dependencies-brightgreen.svg)](pyproject.toml)
[![223 Tests Passing](https://img.shields.io/badge/tests-223%20passing-brightgreen.svg)](#core-capabilities--cli-reference)
[![Security Mutation Score 1.0](https://img.shields.io/badge/security.py%20mutation-1.0-brightgreen.svg)](#core-capabilities--cli-reference)
[![MIT License](https://img.shields.io/badge/license-MIT-black.svg)](LICENSE)
[![macOS | Linux | Windows](https://img.shields.io/badge/platform-macOS%20%7C%20Linux%20%7C%20Windows-lightgrey.svg)](#compatibility-security-boundaries--license)

*Works with Claude Code, Codex CLI, Antigravity (`agy`), and any LLM via `AGENTS.md`.*

</div>

---

## One-Line Quick Start

```bash
pipx install git+https://github.com/saahilpal/pilot.git && pilot init
```

Or with `uv`:

```bash
uv tool install git+https://github.com/saahilpal/pilot.git && pilot init
```

Verify environment, hook enforcement, and state seal health:

```bash
pilot doctor
```

### Try in 5 Seconds (Zero Repo Changes)

```bash
pilot demo
```

Spins up a temporary throwaway repo, demonstrates `PreToolUse` blocking `tests/` tampering + `git reset --hard`, and runs sandboxed `pilot verify` without touching your repo.

---

## Intro & How to Talk to Pilot

Once you install Pilot and run `pilot init`, open your AI coding chat as usual. Every message routes to **Maya** (PM) and **Sam** (EM), who coordinate the 15-role engineering team behind the scenes—so you never need to run Pilot CLI commands yourself.

- **Talk naturally** — State your goal in plain English:
  - `"Build a REST API for invoices"`
  - `"Fix the failing login test"`
  - `"Audit security before release"`
- **Or use `/pilot` chat commands** — Jump directly to any workflow stage:
  - `/pilot setup` · `/pilot status` · `/pilot plan` · `/pilot build` · `/pilot qa` · `/pilot red` · `/pilot help`
- **Approve design docs in chat** — Say `"approve all 4 docs"` to unlock implementation (only you can approve; agents are blocked by hook enforcement).
- **Say `"idk"` when unsure** — During discovery, Pilot explains the trade-offs and recommends a default option so you never get stuck.

---

## Chat Commands & Use Cases

| `/pilot` Command | When to Use | What Happens |
| :--- | :--- | :--- |
| `/pilot setup` | First-time onboarding or missing tools | Triggers Sara's stack detection, hook setup, and MCP check. |
| `/pilot status` | Checking progress or active locks | Shows current phase, latest checkpoint, and detected host apps. |
| `/pilot plan` | Starting or reviewing design | Shows current design/plan phase, rules compliance, and architecture freeze status. |
| `/pilot docs` | Inspecting design-freeze documents | Lists the 4 required `.agent/docs/` files and their SHA-256 approval status. |
| `/pilot approve` | Checking who can unlock `Build` | Displays doc approval status (only the human can approve via chat). |
| `/pilot build` | Ready to implement approved design | Verifies `Build` readiness and checks the active single-writer lock. |
| `/pilot writer` | Coordinating edits across specialists | Shows the current `single_writer_owner` holding the write lock. |
| `/pilot fix` | Debugging failing tests or errors | Surfaces debugger guidance and the failing test command. |
| `/pilot qa` | Verifying acceptance criteria | Runs/shows Quinn's QA verification commands and feature status. |
| `/pilot red` | Pre-release security audit | Shows Mike's isolated red-team vault path (`.agent/vault/claude-red/`) and scope. |
| `/pilot research` | Reviewing gathered sources | Lists researcher notes under `.agent/notes/researcher/`. |
| `/pilot skills` \| `/pilot expert` | Managing domain knowledge | Lists pinned `skills.lock` entries or inspects project domain experts. |
| `/pilot mcp` | Checking external tool servers | Inspects configured MCP servers (including Synapse). |
| `/pilot retro` | After completing a cycle | Shows post-cycle retro checklist guidance and `mistakes.md` path. |
| `/pilot stop` \| `/pilot help` | Pausing work or listing commands | `/pilot stop` saves a stop checkpoint; `/pilot help` lists all commands and roles. |

---

## Why Raw Coding Agents Fail vs. The Pilot Software Factory

| Failure Mode in Raw Agents | How Pilot Enforces Determinism |
| :--- | :--- |
| **Coding before design** | Phase state machine (`Discover -> Document -> Approve -> Build -> Verify -> Ship`) blocks source edits until SHA-256 doc approvals are recorded. |
| **Test gaming** | `PreToolUse` hooks block implementation agents from editing `tests/`; only `tester` (`Quinn`) may modify tests. |
| **AI slop & duplicate helpers** | AST scanner (`pilot slop scan`) + `PostToolUse` sensors catch unused imports, stub functions, silent `except` blocks, `TODO` markers, and debug `print()`s. |
| **Sycophantic agreement** | Blind voting, `NO — [evidence]` invariant checks, and independent blocking gates (`Eva`, `Quinn`, `Mike`). |
| **Context rot** | 10-line specialist handoffs, `pilot compact` log compaction, and `episodes.jsonl` failure-to-fix replay. |
| **Supply-chain skill malware** | `pilot skills scan` quarantine rejects bundled `node_modules/`, install-time hooks, obfuscated scripts, and outside-root symlinks. |
| **Unisolated shell commands** | `pilot sandbox` and `pilot verify` run commands in an OS sandbox (`sandbox-exec` on macOS, `bwrap` on Linux) with network disabled by default and secrets stripped; `pilot worktree` isolates git branches. |

---

## How It Works (End-to-End Request Flow)

```mermaid
flowchart LR
    A["Setup & Global Skills"] --> B["Research & Domain Skills"]
    B --> C["Blind Vote & SHA-256 Freeze"]
    C --> D["Sandboxed Worktree Build"]
    D --> E["AST Anti-Slop & Mutation Gate"]
    E --> F["QA & Red-Team"]
    F --> G["Release"]
```

```mermaid
sequenceDiagram
    participant H as Human (Chat)
    participant U as UserPromptSubmit (Maya + Context/Skills)
    participant P as PreToolUse (Freeze/Lock/Tests/Vault)
    participant S as Specialist (Worktree / Sandbox)
    participant O as PostToolUse (py_compile + AST Slop)
    participant Q as Quinn (QA) + Mike (Red-Team)
    participant V as Victor (Release)

    H->>U: Prompt, "/pilot ..." command, or "approve all 4 docs"
    U->>P: Record SHA-256 approval (if human), switch skills, inject compact context
    P->>S: Allow write only if Build phase, single-writer lock held, and path in scope
    S->>O: Edit code or run command (via pilot worktree / pilot sandbox)
    O-->>S: Run py_compile + AST slop scan — warn on syntax, stubs, or unused imports
    O->>Q: Hand off to Quinn (tests/) and Mike (.agent/vault/claude-red/)
    Q-->>H: Block release on failing criteria or security findings
    Q->>V: All gates pass (verify + mutation + slop == 0)
    V->>H: Tag, package, and ship release
```

---

## System Architecture & Enforcement Layers

| Layer | What Runs | What It Stops |
| :--- | :--- | :--- |
| **SessionStart** | `pilot session_start` loads `.agent/state.json`, seal check, and latest checkpoint. | Stale context, unsealed state tampering, and lost run progress. |
| **UserPromptSubmit** | Records human-only SHA-256 doc approvals, dispatches `/pilot` commands, and switches task skills. | Agents self-approving design docs or loading bloated irrelevant skill context. |
| **PreToolUse** | `evaluate_hook_policy` checks phase freeze, `single_writer_owner`, path boundaries, secrets, and dangerous commands. | Coding before `Build`, concurrent writers, `tests/` edits by builders, `.env`/vault leaks, and symlink escapes. |
| **Worktree + Sandbox** | `pilot worktree` isolates branches; `pilot sandbox` / `pilot verify` use `sandbox-exec` (macOS) or `bwrap` (Linux) with network off and `build_clean_env`. | Dirty main-branch conflicts, secret env-var exfiltration, and unisolated shell side effects. |
| **PostToolUse** | `run_post_tool_sensors` runs `py_compile`, hook config integrity checks, and `pilot slop scan`. | Broken Python syntax, hook tampering, unused imports, stub functions, `TODO`s, and silent `except`s. |
| **Verify & Eval Gates** | `pilot verify` (unit tests + seal + slop), `pilot eval mutate\|fuzz`, Quinn (`tests/`), and Mike (`.agent/vault/`). | Regressions, weak tests (mutation < 1.0), hook bypasses, and unverified release claims. |

---

## 15-Role Engineering Company

Every specialist enforces `NO — [evidence]` when a proposal breaks invariants or adds bloat. Implementation agents hold the single-writer lock (`pilot writer acquire`) and cannot touch `tests/`.

| Group | Roles | Scope & Permissions |
| :--- | :--- | :--- |
| **Orchestrators** | **Maya** (PM), **Sam** (EM) | Human-facing only (`orchestrator_only`); route tasks, run votes, and never write source code. |
| **Discovery & Architecture** | **Sara** (Setup), **Omar** (Architect) | Sara writes `.github/`, `Dockerfile`, `pyproject.toml`; Omar is read-only (`write_paths = []`) and runs design votes. |
| **Research & Docs** | **Ravi** (Researcher), **Dana** (Domain Expert), **Ben** (Docs) | Ravi writes `.agent/notes/researcher/` (internet on); Dana also writes `pilot/data/skills/domain/` and `.agents/skills/`; Ben writes `.agent/docs/` and `README.md`. |
| **Build** | **Theo** (Senior Eng / Ponytail), **Nina** (Backend), **Leo** (Frontend), **Isha** (UI/UX) | Theo writes `src/`, `pilot/`; Nina writes `src/`, `pilot/`, `api/`; Leo & Isha write `src/ui/`, `web/`, `app/`. Require single-writer lock; `tests/` blocked by `PreToolUse`. |
| **QA & Edge-Case** | **Eva** (Edge-Case), **Quinn** (QA) | Own `tests/` (`write_paths = ["tests/"]`); independent release blockers against acceptance criteria. |
| **Red-Team & Release** | **Mike** (Red Team), **Victor** (DevOps/Release) | Mike is read-only on source and owns `.agent/vault/claude-red/` (`vault_access = true`); Victor writes `.github/`, `Dockerfile`, `pyproject.toml`. |

---

## Core Capabilities & CLI Reference

- `pilot init` — Install native host hooks (`claude`, `codex`, `agy`) or prompt-only `generic` `AGENTS.md` fallback and run auto setup.
- `pilot doctor` — Check Python, PATH, git, seal integrity (`.state.seal.json`), and host hook enforcement.
- `pilot demo` — Spin up a temporary throwaway repo, demonstrate `PreToolUse` blocking `tests/` tampering + `git reset --hard`, and run sandboxed `pilot verify` without touching your repo.
- `pilot update` — Normalize the install manifest and re-install host hook configurations.
- `pilot cycle hotfix` — Start a fast-path hotfix cycle (`--note` supported).
- `pilot worktree create|merge|drop <name>` — Manage isolated `git worktree` sandboxes for parallel-safe builds.
- `pilot sandbox [--allow-network] <cmd>` — Execute commands inside an OS sandbox (`sandbox-exec` on macOS, `bwrap` on Linux, clean-env fallback elsewhere) with secret stripping.
- `pilot verify` — Run the full verification gate (inside `sandbox-exec` / `bwrap` on POSIX): unit tests (`223/223`), seal check, and project-wide AST AI slop scan. `Stop` hooks enforce `pilot verify` before finishing `Build` on `claude`, `codex`, and `agy`.
- `pilot eval mutate|bench|fuzz|replay` — Run `pilot/security.py` mutation testing (`1.0` score), `4` deterministic policy checks (`bench`, not a full live LLM benchmark), 500-iteration hook fuzzer, and trajectory replay.
- `pilot impact <file>` — Analyze AST reverse-impact blast radius before editing a module.
- `pilot diff-preview` — Summarize uncommitted changes grouped by `Core`, `Tests`, `Docs`, and `Config`.
- `pilot skills collect|publish|catalog|scan` — Discover, quarantine-scan, catalog, and sync repo or global skills.
- `pilot compact` — Compact `events.jsonl` and `episodes.jsonl` logs to prevent context bloat.
- `pilot vault` — Inspect `Mike`'s isolated red-team vault (`.agent/vault/claude-red/`).

---

## Compatibility, Security Boundaries & License

- **Compatibility**: Pure Python 3.11+ standard library (`dependencies = []`), tested on macOS, Linux, and Windows with LF line endings and screen-reader-friendly flat output (`--json` supported).
- **Security Boundaries**:
  - Hard tool-block hooks apply to `claude`, `codex`, and `agy`; `generic` hosts are prompt-only (`AGENTS.md`) without hook enforcement.
  - `PreToolUse` hooks block reads/writes to secret paths (`.env`, private keys), `.agent/approvals.json`, host hook configs, and symlinks escaping the project root.
  - `build_clean_env` strips secret-prefixed environment variables before subprocess execution.
  - External skills must pass `pilot skills scan` before installation or global publishing.
- **License**: [MIT](LICENSE)
