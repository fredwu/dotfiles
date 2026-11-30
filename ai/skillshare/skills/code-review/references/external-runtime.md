# Delegated review runtime

Use this policy for every external or orchestrated delegated review (and ACP fallback) selected under [Subagent roles and reasoning](../../execute-plan/references/subagent-reasoning.md)—leaving eligible same-provider internal reviews on native subagent controls. [code-review](../SKILL.md) sets the review standard. `code-review-loop` owns assessment, repairs, rounds, and completion. These skills are instructions only: use existing tools, and do not build clients, wrappers, parsers, or validators.

## Select the runtime

Prefer [T3's orchestrator](t3-runtime.md) whenever it is available, in any host harness. Missing tools alone do not prove that it is unavailable; check as that reference describes.

If T3 orchestration is absent, unsupported, or confirmed unavailable, use the harness's [ACP client](acp-runtime.md) and state the reason. Keep the same provider, model, options, repository, and scope, and confirm that earlier work stopped before you launch a replacement. If ACP cannot keep these, report the limit. Do not substitute a provider.

Model-capacity, rate-limit, and provider API errors do not make T3 unavailable. Retry them in the same round under the recovery policy (`code-review-loop/references/failure-recovery.md`). Do not change ambient configuration or transfer credentials.

For every launch, apply [Reviewer model and effort](reviewer-settings.md).

## Hand off

Send a short brief: the intended behavior and acceptance criteria, the repository and target, read-only scope, material exclusions, a reference to the code-review instructions, and explicit instructions to perform the review directly without selecting or launching other reviews or subagents. For multi-reviewer broad passes, the brief may also include an optional primary investigative method under `code-review` (`Inspect and assess`) while keeping full broad coverage required (concrete verification methods only, never persona role-play). Describe the target, for example "the current uncommitted changes, including relevant untracked files, in /path/to/repo". For planning targets, explicitly note `code-review`'s architectural plan-review bar (goals, requirements, boundaries, invariants, feasibility, sequencing, and acceptance criteria—not micro-implementation detail). For code targets where checks already passed at the reviewed state, state which checks passed and instruct the reviewer to rely on static inspection rather than rerunning those suites (running a targeted command only if needed to prove a suspected defect). The reviewer finds the diff and reads source directly. Do not send diffs, source dumps, snapshots, manifests, or transcripts. Review the actual checkout with its dirty and untracked files; a clean worktree without the changes is not a substitute.

For loop rounds, keep the inter-round brief concise: state whether the round is `broad` or `focused` (for `focused` rounds, explicitly scope inspection to the assigned repairs, open claims/objections, directly affected invariants and consumers, and regressions rather than re-auditing unrelated unchanged areas), name the repair commit range or edited section, and list only brief one-line bullets for addressed findings, caller responses, and open objections as claims to verify independently (without multi-paragraph revision essays, expected verdicts, or provider/model attribution in a multi-reviewer panel). Use a fresh task or session for each reviewer in each round.

## Run and assess

Keep the source unchanged during the review. Choose a time budget from scope and complexity, keep task handles, and wait on the same work; in a multi-reviewer review or panel round, launch active reviewers in parallel and wait for all active reviewers before merging findings or editing. A tool timeout or silence alone does not prove failure; do not start duplicate work. Stop and join owned work before edits or a replacement launch.

Assess the content under the shared skills. Prose, Markdown, and structured output are all valid; missing bookkeeping does not need a retry or another model call. Keep useful partial findings and state material coverage gaps. Transport completion does not prove a clean review.

A single review returns without repairs or another review. Loops retry genuine failures under the recovery policy. After assessment, also after a failure, remove only task-owned scratch; keep provider state, deliverables, and unrelated files. Save reports or transcripts only on request.
