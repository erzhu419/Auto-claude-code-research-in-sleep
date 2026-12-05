---
name: research-relay-workflow
description: >-
  Execute one scoped audit or localized code fix handed off by Gemini Neon in
  the research relay. Use with a Codex prompt, triage decision, or issue list
  from the Gemini Code Hub or Paper Loop (Gemini 交接、只读审计、局部修复).
---

# Research Relay in Codex

Handle one handoff. Gemini Neon owns the roadmap, review and execution routing,
triage, and final sign-off. Return local evidence for Neon to decide what happens
next.

## Resolve the handoff

Use the prompt, file, or issues named by the user. A relay batch may supply
`00_codex_prompt.md`, `01_handoff.md`, or `04_triage_decision.md`. Use the
active batch only when it is unambiguous and the request identifies the task.
If the task is missing, ask for the handoff or the issue to check. If the mode
is unspecified, audit. Read `workflow/ROADMAP.md` and relevant evidence when
the handoff refers to them.

Check the requested revision and scope before making findings. Use Git status
and diffs to distinguish the named revision from worktree changes. If the
current checkout differs, inspect the named revision without switching the
user's worktree, and report any checks you cannot run against it.

## Audit

Use read-only access for code, tests, experiment ledgers, and evaluation paths.
Check the handoff's concrete claims against source and raw evidence. Run focused
checks that leave the audited checkout intact. Paper Loop work is read-only
verification of reported numbers, citations, and reproducibility evidence.
When auditing runners or harnesses destined for large multi-account (`> 1`) or
multi-CLI-thread (`>= 2`) sweeps, explicitly flag (1) code efficiency / hot-loop
or missing-resume waste, (2) network/proxy traffic leakage (unbounded prompts,
base64/image blobs, missing timeouts or uncapped retry storms, redundant per-worker
fetches), and (3) disk space abuse (per-run repo/data duplication, unbounded logs
or uncompressed checkpoints).
Send prose or narrative findings back to Gemini for triage.

## Code Hub fix

Use workspace-write for explicit fix requests that supply approved issue IDs or
equivalent defect descriptions, allowed files, and the required test command.
If that scope is incomplete, perform the read-only diagnosis and report what
the fix handoff needs. Capture the initial diff, preserve existing edits, and
change only the allowed files. Keep the research thesis, architecture, and
acceptance thresholds intact. Run the named tests and review the resulting diff
against the initial state. Return any out-of-scope issue to Gemini for triage.

## Return to Gemini

Report the inspected revision or worktree basis, per-issue findings or fixes with
file and line references, changed files when applicable, and the exact checks
run with their outcomes. State which checks remain unverified. Honor the handoff's
requested report format and write a local report only when explicitly requested.
Any verdict is Codex's local result. Gemini records round state, dispatches
workers or external review, and decides convergence. Keep this handoff local
to the requested audit or fix, including verification.
