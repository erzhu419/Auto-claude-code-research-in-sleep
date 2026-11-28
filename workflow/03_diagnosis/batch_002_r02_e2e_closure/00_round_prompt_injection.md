# Round 2 — Code & Experiment Loop Prompt Pack

- **Batch**: `03_diagnosis/batch_002_r02_e2e_closure`
- **Loop Type**: `code`
- **Codex Audit Enabled**: `True`
- **North-Star Roadmap Anchor**: `/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/workflow/ROADMAP.md`
- **Routed Codex Account**: `zl701465` (`zl701465@gmail.com`, used=93.0%, rem=7.0%, CODEX_HOME=`/home/erzhu419/.codex-accounts/zl701465`)
- **Codex Quota Advisory (`zl701465`)**: DRAIN_URGENT_VOUCHER: 2 voucher(s) expiring within 4d (earliest 12-01 03:47)
- **Codex Quota Advisory (`erzhu419-gmail`)**: DRAIN_URGENT_VOUCHER: 2 voucher(s) expiring within 4d (earliest 12-01 03:50)
- **Codex Quota Advisory (`erzhu419-me`)**: DRAIN_URGENT_VOUCHER: 2 voucher(s) expiring within 4d (earliest 12-01 04:17)

## 0. Mandatory North-Star Roadmap Check (Prevent Drift & Allow Principled Pivots)
Always cross-check this round against `/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/workflow/ROADMAP.md` (original architecture, core research thesis, and prior approved revisions):
1. Does this round's work advance the core thesis and main-contribution ablations rather than drifting into local micro-fixes or shortcuts?
2. If empirical results reveal that an early roadmap assumption was overly vague or flawed, explicitly propose a `ROADMAP_UPDATE` (with evidence) and update `workflow/ROADMAP.md` instead of silently drifting.

## 1. Mandatory Previous-Issue Resolution Check (Injected into Codex & Web Pro Prompts)
Verify **each** open item from the previous round and mark it `RESOLVED`, `PARTIAL`, or `UNRESOLVED` (explicitly catch premature closure claims, cheating/shortcuts, or newly introduced regressions/leaks):

- **[R1-01 | P0 | tier1+tier2]** Cross-process race & 95% auto floor recheck in backup auto-redeem
- **[R1-02 | P0 | tier1+tier2]** Incomplete pool evidence, missing/past reset, NaN/Inf demand in backup guards
- **[R1-03 | P0 | tier1+tier2]** Pool-wide active_loop_context bleeds across projects and stays armed on disable
- **[R1-04 | P0 | tier1+tier2]** Fail-open fallback to default ~/.codex when routed selection fails/empty
- **[R1-05 | P0 | tier1+tier2]** Premature completed on max_rounds / ledger contradiction in evaluate_termination
- **[R1-06 | P0 | tier2_elevated]** Empty {} consume response treated as ok=True instead of checking outcome
- **[R1-07 | P1 | tier1+tier2]** Trigger A early returns suppress independent Trigger B imminent rescue
- **[R1-08 | P1 | tier1+tier2]** Fragile argv parsing for resume forms, --version, and path substring job-size
- **[R1-09 | P0 | tier2_elevated]** run-codex misses thread affinity capture and falls into selection on resume miss
- **[R1-10 | P1 | tier1+tier2]** Concurrent thread_accounts.json lost updates and silent alias overwrite
- **[R1-11 | P0 | tier2_elevated]** Cache resurrection race + concurrent headroom oversubscription without reservations
- **[R1-12 | P1 | tier1+tier2]** Pinned resumes use subprocess.call without SIGTERM/SIGINT forwarding
- **[R1-13 | P1 | tier1+tier2]** Blended intra-wave score can invert SRPT order (84% ahead of 85%)
- **[R1-14 | P1 | tier1+tier2]** MILP ignores ordinary_usage_allowed=false and secondary window limits
- **[R1-15 | P0 | tier2_elevated]** Unmerged stale routing save can overwrite terminal loop_state_code.json
- **[R1-16 | P0 | tier2_added]** Crash-safe PREPARED->SENT->CONFIRMED/FAILED/UNKNOWN consume tx state machine
- **[R1-17 | P0 | tier2_added]** Auth epoch & TOCTOU re-verification serialized between revoke and consume commit
- **[R1-18 | P1 | tier2_added]** Bind commit SHA, round ID, artifact/attachment SHA256, and test status into ledger

## 2. Standard Code-Loop Audit Questions (Tier-1 Codex & Tier-2 ChatGPT 6 Pro)
1. **Previous-Issue Closure**: Are all defects/counterexamples from the previous audit genuinely resolved in code and verified on fresh runs (no shortcuts or narrative-only patches)?
2. **Convergence & Main-Contribution Ablation**: Do experimental metrics show convergence, and does the core mechanism's ablation beat bare baselines and previous milestones without alternative explanations or leakage?
3. **Roadmap Alignment & Next Direction**: Relative to `workflow/ROADMAP.md`, is there any remaining high-leverage next direction or necessary experiment — OR can we declare the code stage complete?
4. **Dual-Model Convergence Declaration**: Explicitly state at the end of your reply:
   - Severity-tagged issues: `P0` (blocking bug/leak/ledger flaw), `P1` (important), `P2` (minor)
   - `new_direction_proposed`: `yes` / `no`
   - `disagreement_status`: `aligned` / `minor` / `ping_pong` (flag if asking to revert something the other model intentionally changed)
   - `goal_achieved`: `yes` / `no` (whether code stage can be considered complete)
   - `verdict`: `code_stage_complete` | `ready_for_paper` | `milestone_passed` | `needs_targeted_fix` | `strategic_fork`

## 3. PI Triage Constitution (For Antigravity Neon)
- **MUST FIX** all verified `P0` code bugs, data/eval leaks, cheating/shortcuts, numerical mismatches, and premature closures.
- **PI FINAL AUTHORITY**: Antigravity (Gemini) owns breakthrough direction and final triage decisions; GPT's overly conservative scope-shrink suggestions may be overruled with written rationale in `04_triage_decision.md`.
- Only escalate to Tier-2 ChatGPT Web Pro AFTER Tier-1 Codex clears local code/ledger defects.
