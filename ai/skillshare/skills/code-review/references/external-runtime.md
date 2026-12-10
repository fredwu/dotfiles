# Delegated review runtime

Use this policy for every external or orchestrated delegated review (and ACP fallback) selected under [Subagent roles and reasoning](../../execute-plan/references/subagent-reasoning.md)—leaving eligible same-provider internal reviews on native subagent controls. [code-review](../SKILL.md) sets the review standard. `code-review-loop` owns assessment, repairs, rounds, and completion. These skills are instructions only: use existing tools, and do not build clients, wrappers, parsers, or validators.

## Select the runtime

Prefer the active host orchestrator whenever one is available and can satisfy the requested provider and its required review/safety constraints under [Host runtime adapters](../../execute-plan/references/host-runtimes/index.md). Missing tools alone do not prove an orchestrator is unavailable; load deferred MCP tools or check the active adapter's supported CLI/bridge as that index and adapter describe.

If no host orchestrator is available, reachable, or able to satisfy the requested provider and constraints, use the harness's [ACP fallback](../../execute-plan/references/host-runtimes/acp-fallback.md) and state the reason. Keep the same provider, model, options, repository, and scope, and confirm that earlier work stopped (or was never created) before launching a replacement. If ACP cannot keep these, report the limit. Do not substitute a provider.

Model-capacity, rate-limit, and provider API errors do not make a host orchestrator unavailable. Retry them in the same round under the recovery policy (`code-review-loop/references/failure-recovery.md`). Do not change ambient configuration or transfer credentials.

For every launch, apply [Reviewer model and effort](reviewer-settings.md).

## Hand off

Send a short brief: the intended behavior and acceptance criteria, the repository and target, read-only scope, material exclusions, a reference to the code-review instructions, and explicit instructions to perform the review directly without selecting or launching other reviews or subagents. For multi-reviewer broad passes, the brief may also include an optional primary investigative method under `code-review` (`Inspect and assess`) while keeping full broad coverage required (concrete verification methods only, never persona role-play). Describe the target, for example "the current uncommitted changes, including relevant untracked files, in /path/to/repo". For planning targets, explicitly note `code-review`'s architectural plan-review bar (goals, requirements, boundaries, invariants, feasibility, sequencing, and acceptance criteria—not micro-implementation detail). For code targets where checks already passed at the reviewed state, state which checks passed and instruct the reviewer to rely on static inspection rather than rerunning those suites (running a targeted command only if needed to prove a suspected defect). The reviewer finds the diff and reads source directly. Do not send diffs, source dumps, snapshots, manifests, or transcripts. Review the actual checkout with its dirty and untracked files; a clean worktree without the changes is not a substitute.

For loop rounds, keep the inter-round brief concise: state whether the round is `broad` or `focused` (for `focused` rounds, explicitly scope inspection to the assigned repairs, open claims/objections, directly affected invariants and consumers, and regressions rather than re-auditing unrelated unchanged areas), name the repair commit range or edited section, and list only brief one-line bullets for addressed findings, caller responses, and open objections as claims to verify independently (without multi-paragraph revision essays, expected verdicts, or provider/model attribution in a multi-reviewer panel). Use a fresh task or session for each reviewer in each round.

## Run and assess

Keep the source unchanged during the review. Whenever a review runtime or effective mode does not enforce a read-only filesystem sandbox (including assignment-only or workspace-write review modes across any host orchestrator or ACP fallback), capture a pre-launch fingerprint covering tracked Git state plus content hashes of explicitly reviewed files and in-scope untracked/ignored files (such as `.local/`), and compare it after the review; report or block if the target changed during review. Choose a time budget from scope and complexity, keep task handles, and wait on the same work; in a multi-reviewer review or panel round, launch active reviewers in parallel and wait for all active reviewers before merging findings or editing. A tool timeout or silence alone does not prove failure; do not start duplicate work. Stop and join owned work before edits or a replacement launch.

Distinguish host-orchestrated delegate waits from shell or background command waits:

- **Host-orchestrated delegate waits:** Active host runtime wait controls govern and win on conflicts (see [Host runtime adapters](../../execute-plan/references/host-runtimes/index.md)). Follow the adapter's wait mechanism rather than ad-hoc polling: T3 Code follows the returned `next` instruction without polling `task_status` on an ordinary wait timeout; Paseo uses `notifyOnFinish` or `paseo wait --timeout`; Orca ends the turn for async `worker_done`/`escalation` wakeup.
- **Shell, CLI-bridge, and ACP command waits:** Bound non-daemon shell and CLI commands with a process-terminating tool timeout or `timeout -k <grace> <duration>` (without `--foreground`, or `timeout -s KILL <duration>` for shell pipelines/subshells that spawn children) so stalled commands terminate cleanly; where a harness timeout only wakes the agent rather than killing the process (such as `NotificationTimeoutSeconds`), pair it with `timeout -k` / `-s KILL`.

Assess the content under the shared skills. Prose, Markdown, and structured output are all valid; missing bookkeeping does not need a retry or another model call. Keep useful partial findings and state material coverage gaps. Transport completion does not prove a clean review.

A single review returns without repairs or another review. Loops retry genuine failures under the recovery policy. After assessment, also after a failure, remove only task-owned scratch; keep provider state, deliverables, and unrelated files. Save reports or transcripts only on request.
