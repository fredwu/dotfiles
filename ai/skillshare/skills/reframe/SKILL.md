---
name: reframe
description: Challenge a brief before planning or execution using Altitude, Depth, and Range to surface higher-leverage goals, expert methods, raw sources, and outside judges (explicit requests only).
metadata:
  origin: custom
---

# Reframe

Stress-test a rough task or brief read-only before planning or implementation starts. This skill is opt-in (explicit requests only); it never expands scope or turns proposals into requirements unless the user adopts them. Use Altitude, Depth, and Range to surface higher-leverage goals, specialist methods, raw evidence sources, and external verification criteria. Keep the result in conversation so later skills (`ask-me`, `write-plan`, `execute-plan`) can use whatever the user adopts. Do not edit files, run mutating checks, change external state, or start planning or implementation.

## Ground in raw evidence

Read repository instructions and inspect relevant code, schemas, tests, git history, or already-authorized local telemetry only as far as needed to verify premises and name real project sources and tools. Apply `write-plan`'s `Original planning` exclusions (`write-plan/SKILL.md`) by default—do not read or derive ideas from peer or prior plans unless the user explicitly supplies a specific plan as input. Do not invent unavailable tools or data, and do not make unauthorized external or billed calls.

If the brief embeds an unverified diagnosis or root cause (for example, assuming a specific bottleneck or failure mode), test that premise adversarially against raw project evidence first rather than building on top of it.

## Run three passes

Keep each pass concrete, proportionate to the task, and grounded in this repository:

1. **Altitude (goal beyond the goal):** Identify the ultimate outcome behind the asked-for artifact or change. Check whether a one-off fix, script, or manual review is actually a recurring workflow problem better solved by a durable automated check, guardrail, or closed-loop system. Propose 1–2 higher-altitude options when clearly warranted, naming the data, tooling, or environment each requires.
2. **Depth (specialist methods, not vocabulary):** Go one layer deeper without expanding unrelated scope. Answer four concrete questions:
   - What would a top practitioner in this area do here that the brief does not yet ask for?
   - What is the rawest primary material to start from instead of digested summaries or assumptions?
   - Which specific specialist tools, measurements, or methods should run here (never merely expert terminology)?
   - What **outside judge**—a deterministic command, benchmark, query plan, property/differential test, or rendered visual/accessibility check, not model or human self-assessment—proves the result is right?
   Where a measurable target applies (latency, query count, test time, bundle size, error rate), propose a specific ambitious target that favors structural solutions over minor local tweaks.
3. **Range (verbs and cross-disciplinary methods):** Restate the task by replacing its central nouns with verbs—what the work must cause, prove, or let someone decide. Identify 1–2 adjacent disciplines whose concrete investigative, verification, or interaction methods transfer cleanly here. Specify **methods and actions**, never character role-play or stylistic personas.

## Respond

Return a concise, scannable brief with only the sections that add real value:

- **Premise check:** what raw evidence confirms, refutes, or leaves unverified.
- **Altitude:** the higher-leverage or durable-workflow alternative(s), if any.
- **Depth:** rawest source, specialist tool/method, ambitious target (when applicable), and outside judge.
- **Range:** verb reframing and 1–2 transferable methods from adjacent fields.
- **Suggested sharper brief:** 3–6 tight bullets the user can adopt, edit, or ignore before running `ask-me`, `write-plan`, or `execute-plan`.

State clearly that these are proposals, not active requirements, until the user adopts them. Then stop and let the user choose the next step.
