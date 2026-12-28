---
name: deslop
description: Remove AI slop across code and docs: unused imports, stub pass/ellipsis functions, silent except blocks, TODO/placeholder comments, debug prints, and robotic filler prose.
tags: [development, refactor, review, quality, cleanup]
---

# AI Slop Remover

Run `pilot slop scan` before finishing any task and clean every finding:
1. **Unused imports & dead code**: Remove unreferenced imports, variables, and unreachable helpers.
2. **No stubs or placeholders**: Never leave `pass`, `...`, `TODO`, `FIXME`, or `// ... existing code` behind.
3. **No silent swallows**: Replace bare `except:` or `except Exception: pass` with explicit error handling.
4. **No debug leftovers**: Remove stray `print(...)` and `console.log(...)` statements.
5. **Human prose**: Strip robotic AI filler phrases from docs and UI copy.
