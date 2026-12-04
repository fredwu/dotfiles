# ACP review fallback

Use this only when no host orchestrator is available, reachable, or able to satisfy the requested provider and its required review/safety constraints under [Delegated review runtime](../../../code-review/references/external-runtime.md#select-the-runtime) and [Host runtime adapters](index.md).

Use the harness's existing ACP client and authentication to ask the selected provider to review the actual repository or worktree. Apply and verify the provider, model, and effort under [Reviewer model and effort](../../../code-review/references/reviewer-settings.md), and capture the pre-launch and post-review target fingerprint required by `external-runtime.md`. If the harness cannot use ACP with these settings or cannot reach the actual target, report the limit. Do not build a runtime, send source in the prompt, or change the provider.

Start a fresh session for each round, keep its handle, and wait for the result. Stop and join the session before edits or a replacement.
