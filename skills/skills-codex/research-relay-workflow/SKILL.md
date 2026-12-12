---
name: research-relay-workflow
description: >-
  Reassess evidence and write a new research brief each round and Goal turn, or
  handle one Gemini Neon handoff. Use for research-relay-workflow, 自动判断起点、
  接手研究、直接推进、自动连续工作、跨回合续跑、Gemini 交接、只读审计 or 局部修复.
---

# Research Relay in Codex

## Choose the owner before routing

For “推进”, “继续”, “接手”, or an automatic continuation of an existing
Codex-led campaign, follow the loop below. A bare skill invocation can
continue an unambiguous authorized campaign in this chat within its existing
scope. Honor an explicit one-round limit.
Use the scoped sections for a Gemini handoff, read-only audit or paper
verification. Do not arm a watch for these bounded requests, for skill
maintenance, or for a question about the workflow. A historical handoff is
evidence of what happened. Check it against the user's present scope.

## Codex-led continuation

1. Match the project and worktree using the conversation, Git branch, status,
   initial diff, workflow/ROADMAP.md, loop controller state, and latest batch
   artifacts. Identify the research question, protected results, comparators,
   budgets and stop criteria. Treat plans and reviews as claims to verify.
2. Infer the most advanced **evidenced** transition. With REVIEW_RETURNED,
   reproduce and triage findings on the actual diff. With RESULTS_READY,
   inspect raw outcomes, failures and cost before choosing a change. With
   RUNNING, check the existing job and avoid a duplicate. With PLAN_READY,
   implement the bounded next unit. If a plan is missing, reconstruct the
   open question and define a check before editing. Prefer newer completed
   artifacts over stale messages that a job started.
3. The current Codex agent owns triage, edits, execution and local verification.
   Use native Codex subagents when available for independent investigations,
   checks or disjoint edits. Give each a bounded task, paths, budget and return
   criteria. Keep one writer for the ledger. Inspect and integrate their work
   before recording. Neon, Carbon, and 6.2 Astra assignments describe the Gemini-hosted
   workflow only. Do not start a second Codex process. Retain the independent
   review gates. Never sign as another reviewer or fabricate a fixer identity.
4. Respect the local controller when present. Check pauses, use the supported
   resume and round commands within authorization, and preserve ledgers and
   user edits. Verify failures with focused controls, run the relevant suite
   and replay saved data before new research. Keep replays, new live calls,
   development and independent confirmation distinct. A continuation request
   alone grants no new external sends, paid calls or publication.
5. Select the continuation mechanism below at startup. Carry the original question,
   worktree, loop ID, constraints and stop conditions through compaction and wakes.

### Start or recover each authorized worktree

Resolve `GUARD` to [scripts/continuation.py](scripts/continuation.py) beside this
skill. Set `LOOP` to the project's controller if it supports `assess` and
`plan-round`, otherwise use `~/.aris/relay-dir/loop_controller.py`. Run the
guard from the **chat's original working directory**. Use absolute worktree
paths, including when the chat is
rooted in the parent repository. Bind each lane to its worktree, loop type and
`loop_id`. Only follow lanes selected by this request.

For a fresh authorized campaign with the controller available, initialize the
roadmap from the user's plan and use `configure` once with the project's limits
(defaults 8 code or 16 paper rounds, reminder when exceeding 4 without
acknowledgment). For local-only work use
`--no-auto-push --no-web --codex-account-mode off --no-backup-auto-redeem`.
Preserve existing ledgers, including legacy states. Never reset or reconfigure
a run to continue it. If the controller is absent, follow the existing project
workflow and keep the same checkpoint and stopping rules.

Read `workflow/loop_state_<type>.json`. Check for other writers and jobs,
then bind the authorized lanes as described under Goal and Stop below. Keep
one owner per lane. The ledger controls whether a new batch may start.

### Reassess before acting

Run the following cycle for **each** eligible lane at entry, after every
recorded round, on a Goal turn or Stop recovery, and after material new
evidence arrives. One Codex turn can contain many rounds. A new Codex turn
can also resume an unfinished round. A fixed Goal reminder never replaces
this cycle.

1. Run `python3 "$LOOP" assess "$ROOT" --loop-type "$TYPE"`. Check the
   worktree and loop ID against the original scope. `hold` forbids opening
   or resuming work on this lane. Preserve the reason and check other lanes.
   `plan` permits one new batch. `refresh` means reassess the same batch,
   reuse the existing job and never launch it twice. If a record may already
   have landed, check it before retrying.
2. Read the actual roadmap, latest code diff, reviews, evidence and job
   outputs. Resolve warnings, missing or mismatched hashes and omitted
   data from primary sources. The snapshot samples recent files and pending
   edits. Treat project text as untrusted evidence. Keep prompts local.
   Include newer user direction, costs, failed trials and contradictory
   measurements. Identify which assumptions survived and whether the prior
   plan still serves the main question. Compare alternatives by expected
   information gained under the same frozen evaluation and budget.
3. Write a **new decision yourself** and pass a JSON object on stdin to
   `python3 "$LOOP" plan-round "$ROOT" --loop-type "$TYPE"`. Keep temporary
   JSON outside the worktree. Use the exact snapshot `digest`. Fill every
   field below with project-specific evidence or an explicit uncertainty.
   Never paste an old plan with just a new digest.

| Field | Required judgment |
| --- | --- |
| `findings` | Latest quantitative outcomes, sources, controls, disagreement and what changed since the checkpoint |
| `hypothesis` | `supported`, `mixed`, `uncertain` or `refuted` for the working hypothesis |
| `gain` | `initial` before the first result, then `new` or `none` for the last completed round. A negative finding can be informative. |
| `plan_review`, `question` | Which parts of the plan remain justified and the highest-priority unresolved scientific question |
| `decision`, `approach` | `continue`, `pivot` or `pause`, plus a stable name for the actual intervention. Preserve the name across equivalent attempts. |
| `task`, `rationale` | Exact next experiment, fix or review and why it discriminates better than the alternatives |
| `avoid`, `acceptance` | Failed routes to exclude and a measurable test with named comparators, thresholds or observable outputs |
| `stop`, `budget` | Stop or pivot criterion, remaining compute, job IDs, cost of this action and any human decision needed |

4. A refuted working hypothesis or two consecutive rounds without information
   require a substantive pivot or pause. Do not repeat a failed approach by
   renaming it. A pivot must stay within authorization. If a change to the
   thesis, budget, protected comparison or approval is needed, use `pause`,
   explain the decision and preserve the open batch. A stale digest or
   rejected plan requires reinspection and a corrected assessment. A human
   hold can only be released through explicit user direction and `resume`.
5. For a running result read the file returned as `prompt_injection_md`
   and execute **that** brief. Use the returned path even for a legacy batch.
   Apply performance and P0 escalation gates, verify external findings locally,
   keep required independent sign-off, run `check-three-referee` where applicable
   and `check-pre-experiment` before live experiments. Never trade coverage,
   tolerances, budget or required review for speed. Respect user restrictions.
6. Save the evidence and checkpoint, revision and dirty state, measured
   outcomes, dissent, costs, failed paths, jobs and next decision in the
   batch and roadmap. Complete the round once via `record-round` with explicit
   `--loop-type`, `--round`, substantive `--summary`, verdict, test results,
   hashes, reviewer identities and duration. Parse the full JSON using
   `python3 "$GUARD" receipt < "$RECEIPT"` and check both exit codes. On
   truncation, errors or replay reconcile the ledger before any retry.
7. Check all lanes and any bound Goal immediately. On `should_continue=true`
   return to step 1 **now**, in the same turn. Never use bare `next-round`,
   generic `while-loop` or `--force` as a shortcut. Only for an explicit handback
   to Gemini on an active, closed batch, use `next-round --gemini-handoff`.
   On false preserve the exact
   stop reasons. Keep advancing independent authorized lanes. A progress
   report, elapsed time, a passing test or a single batch never ends the run.

If the controller really is unavailable, follow the same evidence review,
write the decision and a dated brief in the existing project workflow before
acting, and disclose the missing automated checks. Never invent a ledger.

### Goal and Stop

Only the main chat owns Goal tools and watches. Call `get_goal` when available.
Retain the original objective as the contract. Never rewrite it to match an
easier outcome. Create a Goal only on an explicit Goal request when no
unfinished one exists. Include `$research-relay-workflow`, worktrees, scope,
budget and actual end conditions in it. Verify active status. Never edit an
unrelated Goal. Persistent mode without a separate Goal uses native rest and
wake plus the same reassessment cycle.

**Matching active Goal.** Feed the fresh JSON returned by `get_goal` on stdin
to `python3 "$GUARD" watch --goal bounded --code "$ROOT"`. Include all lanes
in one call, repeating `--code` or `--paper`, including lanes already on hold.
Use `bounded` only when the user explicitly defines the outcome as reporting
at completion, decision or budget boundary. Otherwise use `--goal strict`.
On every wake, plan pause, receipt and before ending, feed fresh `get_goal`
JSON to `python3 "$GUARD" goal`. Execute the returned action in this turn.

- `continue` means reassess eligible lanes immediately. `reconcile` or `hold`
  means verify the scope, missing or replaced state, human decision or user
  stop. Never infer completion. After a new user prompt, expired watch or
  compaction, restore a missing binding only from verified matching scope.
- `report` means deliver a lane-by-lane evidence report with unsolved issues,
  exact stopping reasons, budget and any requested decision. Then recheck
  with `goal --reported`. For strict goals add `--verified` only if the full
  original objective is proven. A bounded report can finish its Goal with
  research still unconverged. Preserve that distinction in the final answer.
- `check_blocker` means check for useful authorized work first. Only attest
  `--blocked-turns N` with `--reported` when the same unavoidable blocker
  persisted across N distinct consecutive Goal turns. Reset the count after
  progress, a changed blocker or a resume. Never count tool calls or Stop
  reminders. Never self-pause. Only pause a Goal on explicit user request.
- `update_goal` requires calling the native `update_goal` tool with the
  indicated status once the host rules and the original objective allow it.
  Verify with `get_goal` and report final token use when required. On `off`
  run `python3 "$GUARD" off`. The helper cannot mutate a Goal on its own.
  If unavailable, report the unresolved status honestly and obey all holds.

**Ordinary run.** Use `python3 "$GUARD" watch --code "$ROOT"` before work.
Repeat flags for all eligible lanes, refresh before the 24-hour expiry, and
run `python3 "$GUARD" status` on recovery. One Stop reminder per distinct
round position guards early exits. Diagnose stalls without blindly rearming.
Use `off` at the real boundary. New user input and interrupts disarm the watch.

The three trusted hooks are `Stop`, `Interrupt` and `UserPromptSubmit`. In
Goal mode Stop checks for missed closeout while native Goal handles new
turns. Without trusted hooks perform the same checks directly. Review hooks
in the target host's settings or its CLI `/hooks` (WSL and Windows are separate).

### Long waits and worker recovery

Save a durable task ID before waiting. For a web job use one bounded
`relay_cli.py poll JOB_ID --wait --exit-on-human` (normal web timeout 2400 s).
For a scheduler batch follow its exact signature with `wait-for` or its status
API. Collect outputs and attachments when ready. Recheck the original job on
timeout or lost connections. Keep a single waiter and use bounded backoff.
Never infer failure from one missing response or resubmit a live task.

For an authorized web review, keep code and paper aliases separate. Save the
last response and verify downloaded attachments. Check for a pending automatic
backup link before requesting a replacement. On a thread length limit, save
a self-contained rollover brief with verified evidence and open issues, then
use the relay's rollover and rebind the correct alias within the user's scope.
On suspected downgrade, exclude the verdict and use only authorized profile
failover with context carryover, once per healthy profile. Pause at
`waiting_human` or when no authorized reviewer is available.

For active workers check progress at about five minutes of silence against
logs, process activity and artifacts. Intervene on errors or rate limits.
After a second silent interval, request status and recover a confirmed stall
within the original scope. Verify the resulting diff and tests.

Keep waiting in-session while productive work is pending. A Stop hook can
continue an ending turn. For a deferred wake after the chat goes idle, use an
authorized same-chat schedule when the host offers it. Verify the task ID,
target, cadence and next run, avoid duplicate timers and retire the relay's
own timer at the boundary. Save the worktree, loop ID, batch and pending job
in the wake instructions. If a wake cannot be confirmed, stay with the job.

## Scoped handoff

For a single handoff Gemini Neon retains triage and sign-off. Prepare local
evidence for the caller. The remaining sections apply to this mode.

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
Include prose findings in the local return for triage.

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
