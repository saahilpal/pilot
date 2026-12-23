# Pilot

## About
**Pilot** is a cross-platform, disciplined multi-agent orchestration harness that runs inside the AI coding apps you already use: **Claude Code**, **Codex CLI**, and **agy**.

You talk to **one main agent**. Before any source code is written, Pilot guides you through structured discovery questions, researches domain best practices, drafts four short design documents, and freezes the design only after your explicit approval. During implementation, a Python 3.11+ standard-library Core enforces phase gates, single-writer locks, protected tests, and safe git rollback points.

## Key Guarantees
- **Design before code**: 13 base + approved extra kickoff topics -> 4 design docs -> user SHA-256 approval -> `Build`.
- **User-only approvals**: Agents can never approve docs or flip acceptance criteria to `pass`.
- **Single writer**: Only one specialist writes source code at a time; parallel work is read-only (research and review).
- **Zero external Python dependencies**: Core uses Python 3.11+ standard library only, with cross-platform file locking (`O_CREAT | O_EXCL`) and copy/sync installation (no symlinks).
- **Safe rollback**: Pre-run hidden git ref (`refs/agent/pre/<run_id>`) + working-tree snapshot without touching your active branch.
- **No token/cost display**: Never tracks, caps, or displays token counts or dollar costs.

## Repository Layout
- `pilot/` — Core Python 3.11+ package:
  - `cli.py` — `pilot <command> --json` entrypoint
  - `state_machine.py` — phase gates (`Discover -> Document -> Approve -> Build -> Verify -> Ship`) & rules report
  - `storage.py` — atomic JSON writes, cross-platform lockfile, Markdown view generator, JSONL logger
  - `security.py` — secret stripping, command deny-list, untrusted data quarantine, hook policy
  - `git_ops.py` — pre-run hidden ref snapshots, rollback, scoped milestone commits
  - `verifier.py` — test runner, protected-tests guard, sole writer of `pass`/`fail` in `features.json`
  - `checkpoint.py` — continuous per-step checkpoints
  - `installer.py` & `adapters/` — Claude Code, Codex CLI, and agy adapters + reversible install/uninstall
  - `kickoff.py`, `skills.py`, `expert.py`, `agents.py`, `memory.py`, `synapse.py` — kickoff, skill screening, domain experts, 14 specialists, memory, and Synapse integration
- `tests/` — deterministic `unittest` suite covering Core, security, rollback, adapters, and installer

## Quick Start
```bash
# Install editable package (Python 3.11+ required)
pip install -e .

# Check environment and project status
pilot status --json

# Install native hooks/configs for detected host apps (Claude Code, Codex CLI, agy)
pilot install --json

# Run unit tests
python3 -m unittest discover -s tests -v
```

## Core CLI Commands
- `pilot status --json` — Show current phase, checkpoint, detected apps, Python, and Node.js status
- `pilot cycle new <version> --json` — Reopen `Discover` from `Ship` for a new cycle
- `pilot phase <Phase> --json` — Advance phase if all gate checks pass
- `pilot approve <doc> --json` — Record user approval bound to a doc's SHA-256 hash (blocked for agents)
- `pilot verify --json` — Run configured tests and update `features.json`
- `pilot writer acquire|release|status <agent> --json` — Manage the single-writer lock
- `pilot session start|end --json` — Run session-start smoke checks and append progress entries
- `pilot checkpoint --run-id <id> --step <s> --next <n> --json` — Save a resume checkpoint
- `pilot rollback --run-id <id> [--create] --json` — Create or restore a pre-run snapshot
- `pilot docs handover|check-drift --json` — Generate `handover.md` or check doc drift
- `pilot cmd <name> --json` — Run any of the 12 slash commands (`newproject`, `status`, `resume`, `checkpoint`, `rollback`, `hunt-skills`, `skills`, `team`, `memory`, `decisions`, `refresh-expert`, `docs`)
- `pilot rules-report --json` — Print a free rules-compliance report
- `pilot install --json` / `pilot uninstall --json` — Install or cleanly restore host-app configs

## License
[MIT](LICENSE)
