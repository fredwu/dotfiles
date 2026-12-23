# UI mockups

Before you implement a new or significant UI/UX change, draft several mockups, compare them, and implement the best direction. The agent makes the selection; the user does not review mockups unless they ask.

## When to apply

Apply this to a new screen, flow, or significant component; a change to layout, navigation, or information hierarchy; or a change to how users interact with a feature.

Do not apply it to copy changes, small style fixes, bug fixes that keep the current design, or changes that follow an existing pattern in the product. When the user or the plan specifies a design, implement that design. Explore only the decisions it leaves open.

## Draft

- Inspect the existing UI, design tokens, components, and any project design guidance first. Load a relevant design skill when one applies.
- Before sketching layouts, restate the screen from its noun to its core user verbs (what the user must notice, decide, or finish, and under what constraint). Use those verbs to explore interaction models rather than defaulting to a generic card or form layout.
- Draft three directions that differ in a material way, such as structure, hierarchy, or interaction model—including at least one direction that borrows a proven interaction pattern from an adjacent domain (such as a command palette, dense triage table, inline live-preview editor, or progressive checklist) when it fits the task. Do not draft small variants of one idea.
- Make each mockup a **local**, self-contained static HTML file (per `AGENTS.md`'s local-only mockup rule) that uses the project's real tokens, components, and content where practical. For a terminal or native UI, use the nearest local equivalent, such as a text wireframe or a local platform preview.
- Show the states that matter: typical content, empty, loading, error, and a narrow viewport where relevant.
- Independent drafts reduce anchoring. When delegation is worth its cost, draft the directions in parallel agents under [Subagent roles and reasoning](subagent-reasoning.md). Otherwise draft them in sequence. A delegated agent drafts in sequence unless its parent authorizes children, and reports the selected direction to its parent.

## Select

Render each mockup and examine a screenshot, not only its markup, using the static HTML tool routing in [Final Pass](../../final-pass/SKILL.md#visual-verification). Avoid pure self-scoring bias: check each rendered output against objective layout and accessibility criteria first (overflow or clipping across narrow and wide viewports, color contrast, and keyboard/semantic structure). When delegation is already used for drafting, prefer evaluating the rendered screenshots independently rather than relying on a drafter's self-assessment. Score each direction on:

- Fit to the task, its core user verbs, and the user's goal.
- Clarity of the visual hierarchy and of the primary action.
- Consistency with the existing product and design system.
- Coverage of the states above, accessibility, and responsiveness.
- Implementation cost and risk.

Select the best direction, or combine the strongest parts of several directions into one. Record the selected direction and a one-line reason in context. When the user asks to view or review mockups, display the local mockups using the user-facing display routing in [Final Pass](../../final-pass/SKILL.md#visual-verification) and [Host runtime adapters](host-runtimes/index.md).

## Implement and check

Implement the selected direction. During the phase `final-pass` (`Visual verification`), render and verify the real UI under [Final Pass](../../final-pass/SKILL.md#visual-verification) (inheriting its Chrome/Chromium + Firefox web requirement, tool routing, and headless/server boundaries) and compare it with the selected mockup. Correct material differences, or record why the implementation must differ.

Internal exploration mockups are temporary files under [Temporary files](../SKILL.md#temporary-files); keep local mockup files when the user asked to keep them or when an active local viewer or file link depends on them, and report their path. In the final report, give the selected direction in one line.
