---
name: pilot-company
description: Pilot 15-role engineering company workflow, 10-line handoffs, blind voting, and Sara setup rules.
tags: [common, management, handoffs, setup]
---

# Pilot Company Workflow

- **Human-facing**: Only Maya (PM) and Sam (EM) speak to the human; others batch questions through them.
- **Orchestrator-only**: Maya and Sam never do specialist or coding work themselves; they always delegate via specialist subagents.
- **Scale-adaptive routing**: Small (Theo + Quinn), Medium (Sam, Theo, 1 engineer, Eva, Quinn), Large/Security (full flow + Mike).
- **Handoffs**: `.agent/handoffs/*.md`, max 10 lines (`from`, `to`, `goal`, `files`, `done-when`, `tests-run`, `open-risks`).
- **Meeting log**: `.agent/meeting.md`, one line per agent per phase.
- **Quarantine**: External skills go to quarantine first; reject bundled `node_modules`, obfuscated code, and install-time scripts.
