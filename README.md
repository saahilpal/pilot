<div align="center">

# Pilot

### The Deterministic AI Software Factory Harness

**Stop letting AI coding agents grade their own homework.**

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-zero%20dependencies-brightgreen.svg)](pyproject.toml)
[![150 Tests Passing](https://img.shields.io/badge/tests-150%20passing-brightgreen.svg)](#core-capabilities--cli-reference)
[![Mutation Score 1.0](https://img.shields.io/badge/mutation%20score-1.0-brightgreen.svg)](#core-capabilities--cli-reference)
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

## Why Raw Coding Agents Fail vs. The Pilot Software Factory

| Failure Mode in Raw Agents | How Pilot Enforces Determinism |
| :--- | :--- |
| **Coding before design** | Phase state machine (`Discover -> Document -> Approve -> Build -> Verify -> Ship`) blocks source edits until SHA-256 doc approvals are recorded. |
| **Test gaming** | `PreToolUse` hooks block implementation agents from editing `tests/`; only `tester` (`Quinn`) may modify tests. |
| **AI slop & duplicate helpers** | AST scanner (`pilot slop scan`) + `PostToolUse` sensors catch unused imports, stub functions, silent `except` blocks, `TODO` markers, and debug `print()`s. |
| **Sycophantic agreement** | Blind voting, `NO — [evidence]` invariant checks, and independent blocking gates (`Eva`, `Quinn`, `Mike`). |
| **Context rot** | 10-line specialist handoffs, `pilot compact` log compaction, and `episodes.jsonl` failure-to-fix replay. |
| **Supply-chain skill malware** | `pilot skills scan` quarantine rejects bundled `node_modules/`, install-time hooks, obfuscated scripts, and outside-root symlinks. |
| **Unisolated shell commands** | `pilot sandbox` runs commands in an OS sandbox with network disabled by default and secrets stripped; `pilot worktree` isolates git branches. |

---

## How the Factory Works

```mermaid
flowchart LR
    A["Setup & Global Skills"] --> B["Research & Domain Skills"]
    B --> C["Blind Vote & SHA-256 Freeze"]
    C --> D["Sandboxed Worktree Build"]
    D --> E["AST Anti-Slop & Mutation Gate"]
    E --> F["QA & Red-Team"]
    F --> G["Release"]
```

---

## 15-Role Engineering Company

Every specialist enforces `NO — [evidence]` when a proposal breaks invariants or adds bloat. Implementation agents hold the single-writer lock (`pilot writer acquire`) and cannot touch `tests/`.

| Group | Roles | Responsibilities & Guardrails |
| :--- | :--- | :--- |
| **Orchestrators** | **Maya** (PM), **Sam** (EM) | Human-facing only; delegate all work and never write source code directly. |
| **Discovery & Design** | **Sara** (Setup), **Ravi** (Researcher), **Dana** (Domain Expert), **Omar** (Architect), **Ben** (Docs) | Auto-detect stack, gather evidence, freeze architecture, and write concise docs. |
| **Build** | **Theo** (Senior Engineer / Ponytail), **Nina** (Backend), **Leo** (Frontend), **Isha** (UI/UX) | Minimal diffs inside isolated worktrees; `tests/` locked by `PreToolUse` hooks. |
| **QA, Red-Team & Release** | **Eva** (Edge-Case), **Quinn** (QA), **Mike** (Red Team), **Victor** (DevOps/Release) | `Eva` and `Quinn` can block release; `Quinn` owns `tests/`; `Mike` runs isolated in `.agent/vault/claude-red/`. |

---

## Core Capabilities & CLI Reference

- `pilot init` — Install native host hooks (`Claude`, `Codex`, `agy`, or `AGENTS.md` fallback) and run auto setup.
- `pilot doctor` — Check Python, PATH, git, seal integrity (`.state.seal.json`), and host hook enforcement.
- `pilot worktree create|merge|drop <name>` — Manage isolated `git worktree` sandboxes for parallel-safe builds.
- `pilot sandbox [--allow-network] <cmd>` — Execute commands inside an OS sandbox with clean environment stripping.
- `pilot verify` — Run the full verification gate: unit tests (`150/150`), seal check, and project-wide AST AI slop scan.
- `pilot eval mutate|bench|fuzz|replay` — Run security mutation testing (`1.0` score), golden benchmarks, 500-iteration hook fuzzer, and trajectory replay.
- `pilot impact <file>` — Analyze AST reverse-impact blast radius before editing a module.
- `pilot diff-preview` — Summarize uncommitted changes grouped by `Core`, `Tests`, `Docs`, and `Config`.
- `pilot skills collect|publish|catalog|scan` — Discover, quarantine-scan, catalog, and sync repo or global skills.
- `pilot compact` — Compact `events.jsonl` and `episodes.jsonl` logs to prevent context bloat.
- `pilot vault` — Inspect `Mike`'s isolated red-team vault (`.agent/vault/claude-red/`).

---

## Compatibility, Security Boundaries & License

- **Compatibility**: Pure Python 3.11+ standard library (`dependencies = []`), tested on macOS, Linux, and Windows with LF line endings and screen-reader-friendly flat output (`--json` supported).
- **Security Boundaries**:
  - `PreToolUse` hooks block reads/writes to secret paths (`.env`, private keys), `.agent/approvals.json`, host hook configs, and symlinks escaping the project root.
  - `build_clean_env` strips secret-prefixed environment variables before subprocess execution.
  - External skills must pass `pilot skills scan` before installation or global publishing.
- **License**: [MIT](LICENSE)
