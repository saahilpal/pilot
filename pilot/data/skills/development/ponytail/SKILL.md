---
name: ponytail
description: Smallest change that fully solves the task without cutting validation, error handling, security, accessibility, or tests. Adapted from DietrichGebert/ponytail (MIT License).
tags: [development, simplicity, review, refactor]
---

# Ponytail — Minimal-Change Engineering Discipline

*Attribution: Adapted from `DietrichGebert/ponytail` (MIT License).*

Before writing any new code, walk the **Ponytail Ladder** and stop at the first rung that holds:
1. **YAGNI**: Does this need to exist at all? If not, skip it.
2. **Codebase reuse**: Does an existing helper or module already do this? Reuse it.
3. **Standard library**: Does Python 3.11+ stdlib solve it? Use stdlib.
4. **Platform native**: Does the host/platform already handle it? Use native features.
5. **Minimal diff**: Write the smallest clean change that fully solves the task.

**Non-negotiable guardrails**: Never cut input validation, error handling, security checks, accessibility, or tests to make a diff smaller.
