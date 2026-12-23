---
name: error-review
description: Diagnose failing checks or runtime errors from tracebacks without repeating failed fixes.
---

# Error Review

1. Read the full traceback and identify the exact failing file, line, and assertion.
2. Form a single hypothesis for the root cause before editing code.
3. Make the smallest targeted fix and re-run the failing check immediately.
4. If two attempts fail on the same error, escalate with a stuck card instead of guessing.
