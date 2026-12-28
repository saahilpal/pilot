<div align="center">

# Pilot

**A zero-dependency, security-hardened multi-agent harness for Claude Code, Codex CLI, Antigravity (`agy`), and any LLM.**

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-stdlib%20only-brightgreen.svg)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-black.svg)](LICENSE)
[![Cross-Platform](https://img.shields.io/badge/platform-macOS%20%7C%20Linux%20%7C%20Windows-lightgrey.svg)](#compatibility)

*Design before code. One writer at a time. Zero AI slop. Human-only approvals.*

</div>

---

## Why Pilot?

Most AI coding agents fail in predictable ways: they jump straight into editing files, duplicate helpers, weaken tests to make builds pass, or leak secrets across shell commands.

**Pilot wraps your AI coding host in deterministic Python 3.11+ standard-library guardrails** while keeping the human experience effortless—just type `/pilot` commands in chat.

| Problem in Raw AI Coding | How Pilot Solves It |
| :--- | :--- |
| **Coding before thinking** | Enforces `Discover -> Document -> Approve -> Build -> Verify -> Ship` with SHA-256 doc approvals. |
| **Test gaming** | `PreToolUse` hooks block implementation agents from editing `tests/`; only `tester` / `quinn` own test edits. |
| **AI slop & bloat** | AST scanner + `PostToolUse` sensors + `verifier` gate block unused imports, stubs, silent `except`s, and duplicate functions. |
| **Parallel edit collisions** | Single-writer lock (`pilot writer acquire`) + isolated `git worktree` sandboxes (`pilot worktree`). |
| **Context rot & amnesia** | Episodic memory (`episodes.jsonl`) replays verified failure-to-fix lessons into new specialist handoffs. |
| **Malicious third-party skills** | Quarantine scanner rejects bundled `node_modules`, `package.json` install hooks, and obfuscated scripts. |

---

## Quick Start

```bash
pipx install git+https://github.com/saahilpal/pilot.git && pilot init
```

Or with `uv`:

```bash
uv tool install git+https://github.com/saahilpal/pilot.git && pilot init
```

Then verify environment, hook health, and seal integrity:

```bash
pilot doctor
```

For local development from a cloned repo:

```bash
pipx install -e . && pilot init
```

---

## 30-Second Demo

Run a quick check of initialization, guardrails, skill quarantine, and verification:

```bash
# 1. Initialize Pilot state with generic host fallback
pilot init --fallback-generic

# 2. Test-gaming hook blocks non-tester edits to tests/ (exit 2)
echo '{"tool_name":"Edit","tool_input":{"file_path":"tests/test_core.py"},"agent":"builder"}' | pilot hook --app claude
# -> exit 2 (blocked: only tester/quinn may edit tests/)

# 3. Skill quarantine blocks bundled node_modules/
pilot skills scan ./untrusted-skill --json
# -> blocked (node_modules detected)

# 4. Run full verification gate (tests, .state.seal.json, AST slop scan)
pilot verify
```

---

## Architecture

```mermaid
flowchart LR
    Human["Human (Chat: /pilot ...)"] --> Host["Host Adapter (Claude / Codex / agy / AGENTS.md)"]
    Host --> Pre["PreToolUse Guide (Freeze, Lock, Vault, Test-Gaming)"]
    Pre --> Agent["15-Role Company (Maya, Sam, Sara, Theo, Nina, Quinn, Mike...)"]
    Agent --> Post["PostToolUse Sensor (py_compile + AST Slop + Hook Guard)"]
    Post --> Verify["Verifier Gate (Tests + Seal + Slop + Golden Bench)"]
```

---

## Chat Commands (Human-Facing)

Type any command in chat as `/pilot <cmd>` or `pilot <cmd>`:

- **Lifecycle**: `help`, `setup`, `status`, `plan`, `approve`, `build`, `fix`, `qa`, `red`, `stop`
- **Knowledge & Tools**: `docs`, `research`, `skills`, `expert`, `mcp`, `writer`, `retro`

---

## The 15-Role Company

Only **Maya** (Product Manager) and **Sam** (Engineering Manager) talk to the human. Work scales automatically:
- **Small fix**: Theo + Quinn
- **Medium feature**: Sam, Theo, Nina/Leo, Eva, Quinn
- **Large / security-sensitive**: Full flow + **Mike** (Red Team, isolated in `.agent/vault/claude-red/`)

---

## Core CLI Reference

- `pilot init --yes` — Non-interactive hook install and auto setup with default use case & profile
- `pilot status` / `pilot doctor` — Project phase, checkpoint, host enforcement, and seal health
- `pilot setup --auto` — Zero-friction repo & stack detection (`python`, `node`, `rust`, `go`)
- `pilot worktree create|merge|drop <name>` — Isolated `git worktree` sandboxes with hooks disabled
- `pilot diff-preview` — Intent-clustered change summary (`Core`, `Tests`, `Docs`, `Config`)
- `pilot impact <file>` — AST reverse-impact blast-radius analysis
- `pilot verify` — Runs tests, `.state.seal.json` check, and project-wide AI slop gate
- `pilot eval replay|fuzz|bench|mutate` — Deterministic trajectory replay, 500-iter security fuzzer, golden benchmark, and security mutation eval
- `pilot skills find|screen|scan|install|rollback|switch|catalog` — IDF progressive skill discovery, quarantine scanner, and skill catalog

---

## Compatibility & Accessibility

- **Zero Python dependencies**: Pure Python 3.11+ standard library (`pipx`, `uv`, `venv`, `python3`, `py -3`).
- **Cross-platform**: macOS, Linux, and Windows (LF line endings, OS-aware path quoting, `O_CREAT | O_EXCL` file locking).
- **Accessible by default**: Screen-reader-friendly flat key-value output, zero ANSI escape codes or spinners, explicit `[OK]` / `[ERROR]` labels, and `--json` for automation.

## License

[MIT](LICENSE)
