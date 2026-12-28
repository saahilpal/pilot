---
name: skill-finder
description: Multi-sector primary-source research, 3-query triangulation, progressive skill discovery, and supply-chain quarantine screening.
tags: [research, finding, discovery, skills, search]
---

# Skill Finder & Deep Discovery

1. **Triangulate**: Search across official docs, engineering blogs, benchmarks, and security advisories (minimum 3 independent angles).
2. **Progressive Disclosure**: Query Level-1 metadata first (`pilot skills find --query ...`); load at most 3 `SKILL.md` files per task.
3. **Quarantine First**: Never auto-install third-party skills. Download to quarantine, reject bundled `node_modules` and install-time `package.json` scripts, scan `.mjs`/`.cjs`/`.py`/`.sh`/`.md`, and require human approval + commit SHA pin.
4. **Confidence Tagging**: Mark unverified claims `[low confidence]` and cite primary sources with dates.
