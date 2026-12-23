---
name: verify-before-done
description: Run Pilot's deterministic verification suite and inspect fresh output before claiming completion.
---

# Verify Before Done

1. Run `pilot verify --json` or the project's configured test commands after the final edit.
2. Confirm every test and lint check exits with code 0 and zero skipped or relaxed assertions.
3. Never claim a task is complete from memory or prior runs.
4. Report exact commands run, observed pass/fail counts, and file paths.
