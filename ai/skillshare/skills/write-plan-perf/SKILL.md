---
name: write-plan-perf
description: Save a performance audit plan for project-owned code covering latency, data access, concurrency, rendering, and tests (explicit invocation only).
metadata:
  origin: custom
---

# Write Plan Perf

Audit the app's runtime performance and the test suite's value and speed, and save a prioritized plan. Apply `write-plan` in full and the audit plan rules (`write-plan/references/audit-plans.md`), with the rules below. The default topic is `perf-audit`. Save the plan; do not execute it.

## Measure

Base findings on real instruments and measurement rather than static prose tables where you can. Test any user-stated bottleneck premise adversarially against measurement and raw data before building a plan around it. This skill extends `write-plan`'s read-only checks:

- Run already-installed local test, profiling, and diagnostic commands against the existing local test environment where safe and read-only for tracked files: for example `mix test --slowest 50`, per-file Jest timings, already-installed stack-native profilers or microbenchmarks (`:eprof`, `:fprof`, Benchee, Node/V8 CPU or heap profiles), SQL `EXPLAIN (ANALYZE, BUFFERS)` against the local test database for verified read-only `SELECT` statements (or rolled-back transactions / isolated ephemeral test data for mutating statements), or existing bundle/source-map analysis tasks. Build outputs, test databases, and tool caches are acceptable side effects; narrowing `plan-standards.md`'s no-scratch rule for profiling only, write any temporary profiler files to a system scratch directory, delete them after use (also after failure or abandonment), and verify the deletion. Do not install packages, fetch tools, change tracked files, or run coverage.
- Query already-configured CI and observability tools read-only, for job and step durations, slow transactions, and query timings. Create no notes, dashboards, triggers, or reruns.
- Do not start dev or production servers, native builds, simulators, or devices. Do not deploy, make billed external calls, or change shared or remote state.

When a measurement is unavailable, unsafe, or too slow during read-only investigation, use static evidence, label estimates, and plan baseline capture as an early phase outcome where execution can run it safely within existing authority; otherwise specify the closest reproducible local proxy and record the verification limit (blocking only work that depends on the missing measurement). Account for run-to-run variance; do not claim small differences.

## App performance

Examine the lenses that apply to the stack:

- **Data access:** N+1 and repeated queries, missing or unused indexes, over-fetching, unbounded or unpaginated reads, transaction scope, and pool sizing. For example, Ecto preloads and query shape, or client request waterfalls and duplicate fetches.
- **Hot paths:** synchronous external calls, repeated expensive work, serialization, and payload and asset size.
- **Concurrency:** blocking work on request, render, or UI threads; serial work that can run concurrently; single-process bottlenecks; queue concurrency, timeouts, and back-pressure. For example, GenServer serialization, `Task.async_stream`, and Oban queue limits, or JS-thread blocking in React Native.
- **Rendering and lifecycle:** for LiveView, work repeated across the disconnected and connected mount, `mount` versus `handle_params`, async assigns, streams versus large assigns, broken change tracking, and PubSub subscription scope. For React or React Native, unnecessary re-renders, effect dependencies and cleanup, list virtualization, and startup and bundle cost.
- **Background work:** idempotency under retries, and batched versus per-item work.

Rank findings by evidenced user-facing or resource impact and confidence, against effort and risk. Where the brief gives an open-ended speed goal, propose concrete ambitious target budgets (such as p95 latency, query count per request, bundle size, or test wall time) as design guides—not user requirements—so the plan evaluates structural wins rather than settling for incremental local tweaks; treat a target as a hard acceptance threshold only when the user sets or adopts it, or when baseline evidence confirms it is achievable within scope. Leave out speculative micro-optimizations. A cache needs an invalidation and consistency approach. A concurrency change needs a correctness argument for ordering, transactions, idempotency, and test isolation. Behavior, security boundaries, and data guarantees stay unchanged.

## Test suite

Judge the suite by the confidence it gives for changes and refactors, not by test count or coverage. It must protect behavior contracts, boundaries, regressions, security, data integrity, and concurrency.

- **Coverage:** unless the brief or an explicit external or team requirement keeps coverage, remove coverage measurement and the rules around it: tooling and dependencies, test configuration, CI jobs, partitions, caches, and gates, artifacts and ignore entries, thresholds, and coverage rules in instructions and documentation. Do not add coverage tooling.
- **Value:** classify tests as keep, merge, move to a faster layer, or delete. Delete candidates include redundant or cross-layer duplicates, tests of framework, library, or upstream behavior, implementation-detail tests, trivial assertions, and superseded tests. Each deletion names the surviving test or contract that covers its behavior, or says why the behavior needs no test. A drastic reduction is acceptable when this holds.
- **Browser and device tests:** keep a small set for flows that need a real browser or device, such as JS hooks, browser or native APIs, and critical cross-page journeys. Move the rest to faster layers, such as LiveView, request, or component tests, or React Native Testing Library and Jest integration tests.
- **Speed:** parallelism and its isolation blockers, setup and fixture cost, sleeps and polling that deterministic synchronization can replace, timeouts, external-call stubs, compile cost, and CI partitioning, caching, and job layout.
- **Reliability:** flaky and nondeterministic tests are findings.

## Plan content

Include a baseline table with each metric, its value, method, and source, and mark estimates. Give each finding its expected effect, and write acceptance criteria that re-measure with the same instrument and method (distinguishing hard user/evidenced thresholds from aspirational design targets). For high-impact or recurring bottlenecks, include durable automated regression guards where practical—preferring deterministic proxies (such as query-count assertions, bundle-size budgets, or allocation counts), and using timing thresholds only on controlled runners or with variance-derived margins and repeated samples—so resolved bottlenecks do not silently return.

Remove a test that guards code the plan changes only after its replacement or the change lands. Remove coverage gates and the instructions or documentation that require them in the same phase.
