---
name: deep-architecture
description: Enforce Ousterhout's Deep Modules, Google RFCs (Goals, Non-Goals, Rejected Alternatives), and Nygard ADRs.
tags: [development, architecture, design, rfc, adr]
---

# Deep Architecture — Minimal Interfaces, Explicit Trade-offs

1. **Deep Modules (Ousterhout)**: Pack rich, cohesive logic behind a small, simple interface. Reject shallow pass-through wrappers and speculative abstractions.
2. **Google RFC Rigor**: Every non-trivial design (`02-design.md`) must state **Goals**, **Non-Goals**, and **Rejected Alternatives** with concrete reasons.
3. **Nygard ADRs**: Record architectural decisions with **Context**, **Decision**, and **Consequences** (both positive and negative).
4. **Plan & Risk Gate**: `04-plan-and-risks.md` must list concrete **Risks**, **Mitigations**, and **Non-Goals** before implementation.
