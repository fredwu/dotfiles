# Two-pass external review

Use this when a request asks for a Codex, Claude, or Gemini review or review loop to run twice. Read intent, not syntax: `codex x 2`, `codex x2`, `codex ×2`, `2x codex`, `codex twice`, `claude two passes`, and `gemini x 2` all count. A number that appears only in a path, a plan, or background context is not a repeat request.

## Passes

For both one-shot reviews (`code-review`, `*-review`) and review loops (`code-review-loop`, `*-review-loop`, `execute-plan`, and `ship-plan` execution), a two-pass request expands a provider into **both** of its model families running **in parallel**:

| Provider | Pass 1 | Pass 2 |
| -------- | ------ | ------ |
| Codex    | Sol    | Astra  |
| Claude   | Opus   | Fable  |
| Gemini   | Neon   | Carbon |

- **Review loops (`code-review-loop`, `*-review-loop`, `execute-plan`, and `ship-plan` execution):** expand each two-pass provider into both families as parallel members of the **same combined external panel loop** (`code-review-loop`), alongside any other requested external reviewers. For example, `codex x 2` runs Codex Sol + Codex Astra in parallel; `claude and codex x 2` runs Claude Opus + Codex Sol + Codex Astra in parallel; `claude x 2, codex x 2, and grok` runs Claude Opus + Claude Fable + Codex Sol + Codex Astra + Grok in parallel. Track each provider/family pair as an independent panel reviewer (separate `blocked`, `open`, `broad coverage`, failure recovery, and resolved-model reporting), sharing that external stage's target-based `code-review-loop` round cap (**5 rounds** for code/implementation targets; **3 rounds** for planning or documentation targets).
- **Plan review (`ship-plan` Stage 2):** run **Pass 1 (primary family) only** on the plan by default and reserve both parallel families for Stage 4 (`execute-plan`), unless the user explicitly asks for two-pass plan review (in which case Stage 2 runs both families in parallel too).
- **One-shot read-only reviews (`code-review` or `*-review`):** run both families in parallel against the same unchanged target (alongside any other requested reviewers) and deduplicate and merge findings.
- **Methodological diversity (optional):** In parallel broad passes (multi-provider panels or two-pass families), the caller may assign distinct primary investigative methods across panel members under `code-review` (`Inspect and assess`)—keeping full broad coverage required on every reviewer and assigning concrete verification methods, never personas.

## Resolve the models

Resolve each pass's family under [Resolve a model family](reviewer-settings.md#resolve-a-model-family); effort follows the same policy. If a pass's family is unavailable, that reviewer/pass is blocked, and the other reviewers and passes still run.

An explicit model that the user names for a specific pass replaces that pass's family. If it is not clear which pass an explicit model applies to, ask before review starts.

## Limits and reporting

Two passes are defined only for Codex, Claude, and Gemini. For another count, or a repeat request for Grok or internal review, ask before review starts; do not invent model families. Regardless of wording (`x 2`, `twice`, `two passes`), a repeat marker directly following one provider (such as `claude and codex x 2`, `claude and codex twice`, `internal and claude twice`, or `codex x 2 and claude`) binds to that adjacent provider, unless the user explicitly scopes it to multiple providers (such as `both twice`, `all x 2`, or `claude x 2 and codex x 2`). For provider binding, ask before review starts only when the phrasing itself is ambiguous about which provider(s) repeat (such as a leading multiplier before a list like `2x claude and codex`); unsupported counts, unsupported providers, and ambiguous explicit models still require asking independently.

Name each two-pass reviewer's families in progress markers, for example `Review: codex (Sol + Astra) review panel · ~P% overall` or `Review: claude (Opus) + codex (Sol + Astra) review panel · ~P% overall`. Report the resolved model, status, and coverage of each reviewer and family separately.
