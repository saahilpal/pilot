---
name: safe-release
description: Pre-release checks for clean working trees, secret hygiene, rollback readiness, and non-destructive deploys.
tags: [ops, release, security]
---

# Safe Release

Gate every release or environment change on deterministic safety checks:

- **Secret hygiene**: Never log, commit, or pass `.env` secrets; strip sensitive variables from subprocess environments.
- **Clean state**: Confirm `git status` is clean, state seals pass, and no stale writer lock remains active.
- **Rollback path**: Record a pre-release checkpoint or ref before mutating production or global configuration.
