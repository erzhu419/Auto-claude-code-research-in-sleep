---
name: research-relay-workflow
description: >-
  Configurable 3-tier semi-automatic research loop orchestrated from Antigravity
  (works in BOTH fresh conversations with MCP tools AND existing/old conversations via
  CLI fallback). Supports separate Code Loop (<project>-code-gpt) and Paper Loop
  (<project>-paper-gemini, excludes Codex) under the same project, interactive setup of
  per-step models/efforts (Carbon / Neon / Codex GPT / ChatGPT 6 Pro Max / Gemini Neon
  Max), a living workflow/ROADMAP.md north-star anchor, a true while-loop execution model
  (no fixed-round todo checklists; pauses for human input only after a full round), and a
  strict verifiable 4-condition Dual-Model Convergence completion gate.
---

# Configurable 3-Tier Research Relay Loop (Code Loop & Paper Loop)

## 1. Three-Tier Architecture (Canonical Role Split)

1. **Main Process / Breakthrough Builder — Antigravity App (Gemini 4 Neon Coordinator + Carbon Swarm Workers)**:
   - **Neon (Coordinator)**: Drives bold ideas, roadmap architecture, analysis / paper writing / push / triage / rollover briefs, Tier-1 Codex & Tier-2 Web orchestration, and dispatches deep research / implementation / experiments to **Carbon** via **`swarm`**.
   - **Carbon (Swarm Workers, Code Loop)**: Explicitly spawned by Neon via `swarm` (`model=<Carbon>`) for deep codebase investigation, code implementation, and bounded parallel experiments.
   - **Final Decision Authority**: Never blindly obey conservative GPT scope-cuts; Neon owns final triage decisions (while fixing every verified concrete defect).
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

## 2. True `while`-Loop Orchestration & UI Rule (NO Fixed-Round Checklists!)

A research loop is a **`while should_continue:` loop**, NOT a fixed linear todo list:
- **NEVER** create a hardcoded fixed-round `update_steps` checklist (e.g. "Step 1: Round 1, Step 2: Round 2, Step 3: Done") while an active research loop is running — there are no pre-known remaining steps!
- Instead, use `update_focus` to display the live current phase (e.g. `"Round 2: running Tier-1 Codex audit"` -> `"Round 2: waiting for ChatGPT 6 Pro verdict"`).
- **Atomic Full-Round Boundary & >4-Round Human Reminder**: Every iteration executes a full round (`next-round` -> implement/verify -> Tier-1 Codex -> push/handoff -> Tier-2 Web review + attachment flowback -> `record-round`). Even when human intervention is triggered (`ping_pong`, `strategic_fork`, `pause_each_round`, or exceeding `--remind-after-rounds 4` continuous rounds without convergence), finish recording the complete round before pausing so the user can manually `stop` (`loop_controller.py stop`) or `resume` (`loop_controller.py resume`, resetting the reminder counter).
- For script-driven continuous execution, use `loop_controller.py while-loop` (and `run-cycle` for one automated Tier-1 -> push -> Tier-2 cycle).

## 3. Legacy / Existing Conversation Compatibility (No New Chat Required)

If running inside an old conversation where `web-md-relay` / `codex` MCP tools are not
loaded, use the 100%-equivalent WSL CLI tools via `run_command`:
```bash
RELAY_DIR="/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay"
# Create & auto-bind standardized project+task thread with max effort (opens in same Chrome window):
wsl -d Ubuntu-22.04 -- python3 "$RELAY_DIR/relay_cli.py" new-thread --site chatgpt --project "<workspace>" --task-type code --model "6 Pro" --effort max
wsl -d Ubuntu-22.04 -- python3 "$RELAY_DIR/relay_cli.py" new-thread --site gemini  --project "<workspace>" --task-type paper --model "Neon"  --effort max
# Send / Read / Rollover:
wsl -d Ubuntu-22.04 -- python3 "$RELAY_DIR/relay_cli.py" send -a <alias> -f <in.md> -p "<prompt>" -o <out.md> --download-attachments --attachments-dir <att_dir> --wait
wsl -d Ubuntu-22.04 -- python3 "$RELAY_DIR/relay_cli.py" read-last -a <alias> -o <out.md> --download-attachments --attachments-dir <att_dir>
wsl -d Ubuntu-22.04 -- python3 "$RELAY_DIR/relay_cli.py" rollover <alias> --expected-model "6 Pro"
# Tier-1 Codex (code loop ONLY — strictly fail-closed multi-account routing across ~/.codex-accounts/*):
wsl -d Ubuntu-22.04 -- python3 "$RELAY_DIR/loop_controller.py" run-codex "<wsl_project_root>" --prompt-file <prompt.md> -o <codex_out.md>
# Atomic cycle or continuous while-loop:
wsl -d Ubuntu-22.04 -- python3 "$RELAY_DIR/loop_controller.py" run-cycle "<wsl_project_root>" --loop-type code --push
wsl -d Ubuntu-22.04 -- python3 "$RELAY_DIR/loop_controller.py" while-loop "<wsl_project_root>" --loop-type code --work-cmd "<round_runner_cmd>"
# Inspect 3-account quota / voucher status & 7-day MILP plan anytime:
wsl -d Ubuntu-22.04 -- python3 "$RELAY_DIR/codex_account_router.py" status
wsl -d Ubuntu-22.04 -- python3 "$RELAY_DIR/codex_account_router.py" plan --daily-load 1.0 --days 7
```

## 4. Interactive Initialization Wizard (Run Once per Task Stage)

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
   - **Code Stage Done Gate** (ALL 4 + verifiable evidence MUST hold by default):
     1. Experimental results converged & main-contribution ablations hold (`P0 = 0`, `P1 = 0`, zero cheating/leakage, all prior issues closed).
     2. **Neither Gemini nor GPT proposes any new next direction or required experiment.**
     3. **Zero ping-pong disagreement between Gemini and GPT** (e.g. Gemini edits -> GPT asks to revert).
     4. Both agree the final code-stage target in `workflow/ROADMAP.md` is achieved (`goal_achieved=True`, valid git `commit_sha`, active-batch SHA256-verified evidence/attachments, `tests_verified=True`, and approved `tier1_verdict` + `tier2_verdict`).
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

## 5. Per-Round Execution & Convergence Recording

Loop continuously (`while should_continue:`):
1. **Open Round & Auto-Inject Checklist**:
   ```bash
   wsl -d Ubuntu-22.04 -- python3 "$LOOP_CLI" next-round "<current_workspace_path>" --loop-type <code|paper> --slug "<slug>"
   ```
   Always read `00_round_prompt_injection.md` — it embeds `workflow/ROADMAP.md` north-star alignment, mandatory Previous-Issue Resolution Checklist, and Dual-Model Convergence fields.
2. **Execute Complete Round Body**:
   - **Code Loop (`code`)**: Neon Triage & Plan -> **Neon dispatches implementation & bounded parallel experiments to Carbon via `swarm`** -> Tier-1 Codex `read-only` audit (auto-routed across isolated `~/.codex-accounts/*`) -> Neon summary/process `.md` handoff + push -> Tier-2 `<project>-code-gpt` (`6 Pro` max, `download_attachments=true`, auto-rollover if maxed; `web-md-relay` saves BOTH full web reply Markdown `03_web_diagnosis.md` AND every attachment, **automatically extracting all `.zip` bundles into `attachments/<stem>_extracted/` with SHA256 verification** -> Neon ingests `03_web_diagnosis.md` + all attachments/unzipped files + `02_codex_audit.md`, writes `04_triage_decision.md`, and dispatches the next round's deep research / implementation / experiments to Carbon via `swarm`).
   - **Swarm Dispatch Protocol (Code Loop — Neon Coordinator -> Carbon Workers)**:
     1. Run `swarm(action="models", all=true)` once to discover the exact **Carbon** model name accepted by `swarm`.
     2. Name the swarm with `swarm(action="title", title="<project> Code Loop")` (and load `swarm_pane` if inside an active `/swarm` session).
     3. Spawn Carbon worker(s) with `swarm(action="add", name="carbon-<task>", model="<Carbon>", workspace="inherit" | "share", brief="...")` — use `workspace="inherit"` for read-only deep investigation or a single writer, and `workspace="share"` when running multiple Carbon authors/experimenters in parallel (ALWAYS land/merge `share` edits back into the main workspace BEFORE `swarm(action="kill", ...)`).
     4. Because workers start fresh, every `brief` MUST pass exact absolute paths (`04_triage_decision.md`, `03_web_diagnosis.md`, downloaded/extracted attachment files, `02_codex_audit.md`, `workflow/ROADMAP.md`), owned scope, and verifiable done criteria. Wait reactively for Carbon's report (never poll), verify diffs/tests, then run Tier-1 Codex -> Tier-2 Web.
   - **Paper Loop (`paper`, NO Codex, NO Carbon swarm)**: Neon manuscript handoff -> `<project>-paper-gemini` (`Neon` max, `download_attachments=true`; saves full reply `03_web_review.md` + auto-extracts any `.zip` attachments into `attachments/<stem>_extracted/`) -> Neon cross-checks all reply & attachment claims against local data/code, applies cohesive revisions ("牵一发动全身"), strips AI/code-agent tone, logs `04_revision_log.md`.
   - **Human-in-the-loop boundary**: Keep cycling automatically without interrupting for account switching or routine quota handling; pause for the user ONLY after finishing a full round when a true research decision arises (strategic fork, ping-pong disagreement, roadmap pivot, budget exhaustion, or final convergence sign-off).
3. **Record Round & Evaluate Convergence Gate**:
   ```bash
   wsl -d Ubuntu-22.04 -- python3 "$LOOP_CLI" record-round "<current_workspace_path>" \
     --loop-type <code|paper> --verdict <verdict> --p0-count <N> --p1-count <M> \
     [--resolved-id <id> ...] [--open-issues-json '<json>'] \
     [--new-direction-proposed] --disagreement <aligned|minor|ping_pong> \
     [--goal-achieved | --not-goal-achieved] [--roadmap-updated] [--strategic-fork] \
     [--commit-sha <sha>] [--evidence-file <path> ...] [--verify-sha256 <path=hex> ...] \
     [--tests-passed | --tests-failed] [--tier1-verdict <v>] [--tier2-verdict <v>]
   ```
   - `should_continue == true` -> immediately continue the `while` loop into the next round.
   - `status == "paused"` -> stop cleanly after this finished round and present both models' arguments for a single human decision.
   - `status == "completed"` -> verified convergence proof recorded & workspace router authorization revoked.
   - `status == "budget_exhausted"` -> non-success budget cap reached & workspace router authorization automatically revoked.

## 6. Automatic Thread Length-Limit Rollover

Whenever `error_code == "thread_limit_reached"` or `thread_limit_reached == true`:
1. Harvest final reply & attachments from maxed-out thread (`read_last`, `download_attachments=true`).
2. Write self-contained `workflow/05_handoff/batch_NNN_rollover/01_rollover_brief.md` (Neon) distilling `ROADMAP.md`, `PROJECT_STATE.md`, verified ledger, and open issues.
3. Call `web_relay_rollover(alias=..., expected_model=...)` (auto-opens same ChatGPT Project `/project` or Gemini `/app` in the same Chrome window, auto-selects expected model + max effort, archives old thread into `previous_threads`, rebinds alias).
4. Resend `[01_rollover_brief.md, <current_input_md>]` + prompt; daemon auto-locks the new `/c/<id>` or `/app/<id>` on turn 1.

## 7. Automatic Multi-Account Codex Routing & Guarded Backup Auto-Redeem (Code Loop)

- **Zero-Interference Account Pool**: Isolated `CODEX_HOME` profiles under `~/.codex-accounts/<alias>/` (never modifies `~/.codex/` or Windows Desktop `C:\Users\erzhu\.codex/`). Strictly fail-closed when routing is enabled (never falls back to default `~/.codex` unless `CODEX_ROUTER_DISABLED=1`).
- **Transparent MCP + CLI Routing**:
  - `codex_wsl_bridge.py` injects `codex_routed_bin.py` automatically, routing new threads across isolated homes and pinning `threadId -> alias` so `resume`/`fork`/`codex-reply` stays on the owning account.
  - `loop_controller.py` synchronizes workspace-scoped authorization (`loop_id`, `state_version`, monotonic `auth_epoch`) into `~/.codex-accounts/_router_state/loop_contexts.json` and atomically revokes it on pause, completion, disable, or budget exhaustion.
- **Two-Stage Voucher Policy (Manual Primary + Unattended Backup Safety Net)**:
  1. **Primary (Manual Advisory)**: While any account has free included quota (`usedPercent < 97%`), routes via Bucket-EDF + Strict Same-Wave SRPT and emits advisory alerts (`REDEEM_NOW_FULL`, `DRAIN_URGENT_VOUCHER`). Users manually run `codex_account_router.py redeem <alias>`.
  2. **Backup Auto-Redeem (Unattended Overnight Safety Net)**: Enabled in Code Loop (`--no-backup-auto-redeem` to opt out), backed by a single-source-of-truth fsynced transaction journal (`consume_tx.json`), per-account 6h cooldown, in-lock full-pool fresh re-probe, and bound workspace `auth_epoch` check:
     - **Trigger A (`ALL_ACCOUNTS_EXHAUSTED_BACKUP`)**: All accounts hit `0%` free quota with no manual redeem yet **AND** earliest dual-window natural recovery across all accounts is `>= 24h` away (candidate reset `>= 36h`) **AND** remaining Code Loop demand `>= 0.25` weekly windows **AND** candidate is `>= 95%` used with a known-expiry available voucher.
     - **Trigger B (`IMMINENT_VOUCHER_DEATH_RESCUE`)**: An already-drained account (`0%` free-guard remaining: `used >= 97%` or `ordinaryUsageAllowed=false`) has a voucher expiring within `<= 5 days (120h)` while its natural reset is `>= 36h` away and demand `>= 0.25` windows — automatically consumes the **earliest-expiring** available voucher (independent of peer quota/reset time).
     - Pool-wide unified WSL auto-redeem can be toggled anytime via `codex_account_router.py pool-policy <enable|disable|status>`; explicit per-workspace revocations (`completed`, `paused`, `stopped_by_user`, `disabled`, `budget_exhausted`) always override the pool-wide default for that workspace.
