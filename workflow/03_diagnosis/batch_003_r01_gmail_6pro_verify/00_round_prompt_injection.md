# Round 1 — Code & Experiment Loop Prompt Pack

- **Batch**: `03_diagnosis/batch_003_r01_gmail_6pro_verify`
- **Loop Type**: `code`
- **Codex Audit Enabled**: `True`
- **North-Star Roadmap Anchor**: `/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/workflow/ROADMAP.md`
- **Routed Codex Account**: `erzhu419-gmail` (`erzhu419@gmail.com`, used=25.0%, rem=75.0%, CODEX_HOME=`/home/erzhu419/.codex-accounts/erzhu419-gmail`)
- **Codex Quota Advisory (`erzhu419-gmail`)**: DRAIN_URGENT_VOUCHER: 2 voucher(s) expiring within 4d (earliest 12-01 03:50)
- **Codex Quota Advisory (`erzhu419-me`)**: DRAIN_URGENT_VOUCHER: 2 voucher(s) expiring within 4d (earliest 12-01 04:17)
- **Codex Quota Advisory (`zl701465`)**: REDEEM_NOW_FULL: 96% used, voucher expires 12-01 03:47 (2d12h)

## 0. Mandatory North-Star Roadmap Check (Prevent Drift & Allow Principled Pivots)
Always cross-check this round against `/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/workflow/ROADMAP.md` (original architecture, core research thesis, and prior approved revisions):
1. Does this round's work advance the core thesis and main-contribution ablations rather than drifting into local micro-fixes or shortcuts?
2. If empirical results reveal that an early roadmap assumption was overly vague or flawed, explicitly propose a `ROADMAP_UPDATE` (with evidence) and update `workflow/ROADMAP.md` instead of silently drifting.

## 1. Mandatory Previous-Issue Resolution Check (Injected into Codex & Web Pro Prompts)
Initial round of this code loop. Verify baseline implementation integrity, data/eval hygiene, and alignment with `workflow/ROADMAP.md`.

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
