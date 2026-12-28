---
name: accessible-ui
description: Keyboard-first, semantic UI checks covering focus order, contrast, ARIA labels, and responsive states.
tags: [uiux, accessibility, frontend]
---

# Accessible UI

Verify every UI change against core accessibility baselines before sign-off:

- **Semantic structure**: Use native landmarks, headings in order, and `<button>`/`<a>` for interactive controls.
- **Keyboard navigation**: Confirm full Tab/Shift-Tab reachability, visible focus rings, and Escape-to-close on overlays.
- **Contrast and labels**: Meet WCAG AA contrast (4.5:1 text, 3:1 UI) and bind every input to a visible `<label>` or `aria-label`.
- **Complete states**: Cover loading, empty, validation error, and recovery states without layout shift.
