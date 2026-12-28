---
name: domain-modeling
description: Consistent domain vocabulary, explicit state invariants, and clear boundaries across modules and schemas.
tags: [domain, modeling, architecture]
---

# Domain Modeling

Keep domain concepts sharp and consistent across code, data files, and docs:

- **Ubiquitous language**: Use one canonical term per concept across TOML schemas, Python modules, and CLI output.
- **Explicit invariants**: Encode valid states and transitions in code rather than relying on caller conventions.
- **Narrow boundaries**: Keep domain rules independent of CLI formatting and storage serialization details.
