---
name: research-relay-workflow
description: >-
  Configurable 3-tier semi-automatic research loop orchestrated from Antigravity
  (works in BOTH fresh conversations with MCP tools AND existing/old conversations via
  CLI fallback). Supports separate Code Loop (<project>-code-gpt) and Paper Loop
  (<project>-paper-gemini, excludes Codex) under the same project, interactive setup of
  per-step models/efforts (Carbon / Neon / Codex GPT / ChatGPT 6 Pro Max / Gemini Neon
  Max), a living workflow/ROADMAP.md north-star anchor, and a 4-condition Dual-Model
  Convergence completion gate with ping-pong disagreement detection.
---

# Configurable 3-Tier Research Relay Loop (Code Loop & Paper Loop)

## 1. Three-Tier Architecture (Canonical Role Split)

1. **Main Process / Breakthrough Builder — Antigravity App (Gemini 4 Carbon / Neon)**:
   - Drives bold ideas, roadmap architecture, code/experiment implementation (**Carbon**),
     and analysis / paper writing / push / triage / rollover briefs (**Neon**).
   - **Final Decision Authority**: Never blindly obey conservative GPT scope-cuts; Gemini
     owns final triage decisions (while fixing every verified concrete defect).
2. **Tier-1 Local Rigor Gate (Every Step in Code Loop; DISABLED in Paper Loop) — Codex MCP / CLI (`gpt-6.2-sol` or `gpt-6.2-astra`, `xhigh`/`ultra`)**:
   - Runs strictly inside the **exact same WSL project directory** (`cwd`).
   - Guards against Gemini carelessness, shortcuts, data/eval leakage, and mismatched numerical ledgers.
   - Default `sandbox: "read-only"`. Only for fragile core numerical/low-level modules may
     you explicitly grant narrowly scoped `workspace-write` (NEVER let Codex set research direction).
3. **Tier-2 Milestone Strategic Audit (Low-Frequency, High-Value) — Web MD Relay**:
   - Escalate ONLY after Tier-1 clears local code/ledger defects (turning "14 rounds in 2 days"
     into 1 high-leverage review per milestone).
   - **Code Loop**: ChatGPT Web **6 Pro (highest effort)**, standardized alias **`<project>-code-gpt`**.
   - **Paper Loop**: Gemini Web **Neon (highest effort)**, standardized alias **`<project>-paper-gemini`** (syncs with desktop Gemini App; Codex disabled).
   - Supports both **auto-relay** (silent background Chrome extension + silent attachment downloads + auto length-limit rollover) and **manual-review** (package `.md` + push).

## 2. Legacy / Existing Conversation Compatibility (No New Chat Required)

If running inside an old conversation where `web-md-relay` / `codex` MCP tools are not
loaded, use the 100%-equivalent WSL CLI tools via `run_command`:
```bash
RELAY_DIR="/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay"
# Create & auto-bind standardized project+task thread with max effort:
wsl -d Ubuntu-22.04 -- python3 "$RELAY_DIR/relay_cli.py" new-thread --site chatgpt --project "<workspace>" --task-type code --model "6 Pro" --effort max
wsl -d Ubuntu-22.04 -- python3 "$RELAY_DIR/relay_cli.py" new-thread --site gemini  --project "<workspace>" --task-type paper --model "Neon"  --effort max
# Send / Read / Rollover:
wsl -d Ubuntu-22.04 -- python3 "$RELAY_DIR/relay_cli.py" send -a <alias> -f <in.md> -p "<prompt>" -o <out.md> --download-attachments --attachments-dir <att_dir> --wait
wsl -d Ubuntu-22.04 -- python3 "$RELAY_DIR/relay_cli.py" read-last -a <alias> -o <out.md> --download-attachments --attachments-dir <att_dir>
wsl -d Ubuntu-22.04 -- python3 "$RELAY_DIR/relay_cli.py" rollover <alias> --expected-model "6 Pro"
# Tier-1 Codex (code loop ONLY — automatically routes across isolated ~/.codex-accounts/* with backup auto-redeem):
wsl -d Ubuntu-22.04 -- python3 "$RELAY_DIR/loop_controller.py" run-codex "<wsl_project_root>" --prompt-file <prompt.md> -o <codex_out.md>
# Inspect 3-account quota / voucher status & 7-day MILP plan anytime:
wsl -d Ubuntu-22.04 -- python3 "$RELAY_DIR/codex_account_router.py" status
wsl -d Ubuntu-22.04 -- python3 "$RELAY_DIR/codex_account_router.py" plan --daily-load 1.0 --days 7
```

## 3. Interactive Initialization Wizard (Run Once per Task Stage)

Because one project often runs **Code Stage** first and **Paper Stage** second, each project
keeps two independent loop states (`workflow/loop_state_code.json` and `workflow/loop_state_paper.json`)
and two distinct web aliases (`<project>-code-gpt` and `<project>-paper-gemini`).

When initializing a loop (use `ask_question` when available, else concise numbered options),
let the user pick:
1. **Task Stage**: `code` (代码/实验阶段) vs `paper` (论文精修阶段，不走 Codex).
2. **Per-Step Models & Efforts**:
   - Antigravity coding/experiments (default `Carbon / high`) & analysis/writing/push/triage (default `Neon / xhigh`).
   - Tier-1 Codex (code stage only): `gpt-6.2-sol` / `gpt-6.2-astra` / off; effort `ultra` / `xhigh`; `read-only` (default) vs allow scoped numeric `workspace-write`.
   - Tier-2 Web reviewer: auto-create/bind `<project>-code-gpt` (`6 Pro` max) or `<project>-paper-gemini` (`Neon` max), OR attach an existing bound alias; choose `auto_relay` vs `manual_review`.
3. **North-Star Roadmap (`workflow/ROADMAP.md`)**: Populate Section 1 from the initial brainstorm/plan/web-architecture docs so EVERY round cross-checks against the original framework (and may explicitly log a `ROADMAP_UPDATE` when evidence shows early ideas were too vague or flawed).
4. **Final Completion Standard (Dual-Model Convergence Gate)** + `max_rounds` + `pause_each_round`:
   - **Code Stage Done Gate** (ALL 4 must hold):
     1. Experimental results converged & main-contribution ablations hold (`P0 = 0`, zero cheating/leakage, all prior issues closed).
     2. **Neither Gemini nor GPT proposes any new next direction or required experiment.**
     3. **Zero ping-pong disagreement between Gemini and GPT** (e.g. Gemini edits → GPT asks to revert).
     4. Both agree the final code-stage target in `workflow/ROADMAP.md` is achieved.
   - **Paper Stage Done Gate** (same 4 conditions, interacting with **Gemini Web Neon Max** instead of GPT/Codex).

Persist with `loop_controller.py configure`:
```bash
LOOP_CLI="/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/loop_controller.py"
wsl -d Ubuntu-22.04 -- python3 "$LOOP_CLI" configure "<current_workspace_path>" \
  --loop-type <code|paper> \
  --code-model Carbon --analysis-model Neon \
  --codex-model gpt-6.2-sol --codex-effort ultra \
  --web-alias "<project>-<code|paper>-<gpt|gemini>" \
  --web-model "<6 Pro|Neon>" --web-effort max \
  --max-rounds 8 [--pause-each-round] [--target-venue "..."] [--anchor "..."]
```

## 4. Per-Round Execution & Convergence Recording

1. **Start Round & Auto-Inject Checklist**:
   ```bash
   wsl -d Ubuntu-22.04 -- python3 "$LOOP_CLI" next-round "<current_workspace_path>" --loop-type <code|paper> --slug "<slug>"
   ```
   Always read `00_round_prompt_injection.md` — it embeds:
   - `workflow/ROADMAP.md` north-star alignment check (+ explicit `ROADMAP_UPDATE` permission);
   - Mandatory Previous-Issue Resolution Checklist (`RESOLVED` / `PARTIAL` / `UNRESOLVED`);
   - Dual-Model Convergence fields (`new_direction_proposed`, `disagreement_status`, `goal_achieved`, `verdict`).
2. **Code Loop Round (`code`)**:
   - Neon Triage & Plan (checking `workflow/ROADMAP.md`) → Carbon implement & bounded parallel experiments → Tier-1 Codex `read-only` audit (auto-routed across isolated `~/.codex-accounts/*` via Bucket-EDF + Wave-SRPT; fix local P0s before escalating!) → Neon summary/process `.md` handoff + push → Tier-2 `<project>-code-gpt` (`6 Pro` max, `download_attachments=true`, auto-rollover if maxed).
   - **Human-in-the-loop boundary**: Keep code → summary `.md` → Tier-1 Codex → Web push/poll → fix cycling automatically without interrupting the user for account switching or routine quota handling; pause for the user ONLY on true research decisions (strategic fork, ping-pong disagreement, roadmap pivot, or final convergence sign-off).
3. **Paper Loop Round (`paper`, NO Codex)**:
   - Neon manuscript handoff (latest `.md`/`.tex`/`.docx`/`.pdf` + change ledger) → `<project>-paper-gemini` (`Neon` max, `download_attachments=true`) → Neon cross-checks reviewer claims against local data/code, applies cohesive revisions ("牵一发动全身"), strips AI/code-agent tone, logs `04_revision_log.md`.
4. **Record Round & Evaluate 4-Point Convergence Gate**:
   ```bash
   wsl -d Ubuntu-22.04 -- python3 "$LOOP_CLI" record-round "<current_workspace_path>" \
     --loop-type <code|paper> --verdict <verdict> --p0-count <N> --p1-count <M> \
     [--resolved-id <id> ...] [--open-issues-json '<json>'] \
     [--new-direction-proposed] --disagreement <aligned|minor|ping_pong> \
     [--goal-achieved | --not-goal-achieved] [--roadmap-updated] [--strategic-fork]
   ```
   - If `disagreement == "ping_pong"` or `strategic_fork`: loop **auto-pauses** and surfaces both models' arguments for a single human tie-break.
   - If `should_continue == true`: start next round; if `status == "completed"`: report convergence proof cleanly and update `workflow/PROJECT_STATE.md`.

## 5. Automatic Thread Length-Limit Rollover

Whenever `error_code == "thread_limit_reached"` or `thread_limit_reached == true`:
1. Harvest final reply & attachments from maxed-out thread (`read_last`, `download_attachments=true`).
2. Write self-contained `workflow/05_handoff/batch_NNN_rollover/01_rollover_brief.md` (Neon) distilling `ROADMAP.md`, `PROJECT_STATE.md`, verified ledger, and open issues.
3. Call `web_relay_rollover(alias=..., expected_model=...)` (auto-opens same ChatGPT Project `/project` or Gemini `/app` in background, auto-selects expected model + max effort, archives old thread into `previous_threads`, rebinds alias).
4. Resend `[01_rollover_brief.md, <current_input_md>]` + prompt; daemon auto-locks the new `/c/<id>` or `/app/<id>` on turn 1.

## 6. Automatic Multi-Account Codex Routing & Guarded Backup Auto-Redeem (Code Loop)

- **Zero-Interference Account Pool**: Isolated `CODEX_HOME` profiles under `~/.codex-accounts/<alias>/` (never modifies `~/.codex/` or Windows Desktop `C:\Users\erzhu\.codex/`).
- **Transparent MCP + CLI Routing**:
  - `codex_wsl_bridge.py` injects `codex_routed_bin.py` automatically, so Antigravity `codex` MCP picks the optimal account per new thread and pins `threadId -> alias` so `codex-reply` stays on the owning account.
  - `loop_controller.py next-round` / `codex-route` / `run-codex` synchronize active remaining loop demand into `~/.codex-accounts/_router_state/active_loop_context.json` so both MCP and CLI share the exact same policy.
- **Two-Stage Voucher Policy (Manual Primary + Unattended Backup Safety Net)**:
  1. **Primary (Manual Advisory)**: While any account has free included quota (`usedPercent < 97%`), routes via Bucket-EDF + Same-Wave SRPT and emits advisory alerts (`REDEEM_NOW_FULL`, `DRAIN_URGENT_VOUCHER`). Users manually run `codex_account_router.py redeem <alias>`.
  2. **Backup Auto-Redeem (Unattended Overnight Safety Net)**: Enabled in Code Loop (`--no-backup-auto-redeem` to opt out) and triggers `account/rateLimitResetCredit/consume` **ONLY** when ALL guards hold simultaneously (audited in `auto_redeem_audit.jsonl`, 6h per-account cooldown, fresh non-cached re-probe before redeeming):
     - **Trigger A (`ALL_ACCOUNTS_EXHAUSTED_BACKUP`)**: All accounts hit `0%` free quota (`used >= 97%` or `ordinaryUsageAllowed=false`) with no manual redeem yet **AND** earliest natural reset across all accounts is `>= 24h` away (candidate's own reset `>= 36h`) **AND** remaining Code Loop expected demand `>= 0.25` weekly windows **AND** candidate is `>= 95%` used with an available voucher.
     - **Trigger B (`IMMINENT_VOUCHER_DEATH_RESCUE`)**: An already-drained account (`used >= 95%`) has a voucher expiring in `<= 2h` while its natural reset is `>= 36h` away and remaining loop demand `>= 0.25` windows.
     - Automatically disarms once `loop_controller.py record-round` marks the loop `completed` or `paused`.
