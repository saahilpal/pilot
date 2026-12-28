---
name: test-first-qa
description: Red-green-refactor verification with failing tests before fixes, boundary coverage, and fresh exit codes.
tags: [qa, testing, tdd, verification]
---

# Test-First QA

Validate behavior with reproducible evidence before marking work complete:

- **Fail first**: Reproduce the bug or missing behavior in a targeted test before editing implementation code.
- **Real assertions**: Test observable outputs and error paths without weakening existing assertions or mocking away the subject under test.
- **Fresh proof**: Run the targeted test suite and linter after the final edit and report exact command exit codes.
