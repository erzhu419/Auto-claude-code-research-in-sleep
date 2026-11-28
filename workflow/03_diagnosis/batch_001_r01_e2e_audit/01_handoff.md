# Round 1 Handoff — 3-Tier Research Loop + Multi-Account Codex Quota/Voucher Optimizer

- **Project**: `Auto-claude-code-research-in-sleep` (branch `main`, remote `origin = github.com/erzhu419/Auto-claude-code-research-in-sleep`)
- **Stage / Batch**: `03_diagnosis/batch_001_r01_e2e_audit` (Round 1 of 2-round live end-to-end verification)
- **Roadmap Anchor**: `workflow/ROADMAP.md`
- **Routed Tier-1 Codex Account**: `zl701465` (`zl701465@gmail.com`, `used=90%`, `rem=10%`, `CODEX_HOME=/home/erzhu419/.codex-accounts/zl701465`)

---

## 1. Process Summary & Architecture Built

We implemented and unit-tested a non-intrusive 3-tier semi-automatic research loop with multi-account Codex quota/reset-voucher scheduling:

1. **Isolated Multi-Account Pool (`~/.codex-accounts/<alias>/`)**:
   - Three isolated Pro accounts (`zl701465`, `erzhu419-gmail`, `erzhu419-me`), each with its own independent OAuth `auth.json` token chain and synced non-secret `config.toml`.
   - Zero writes to `~/.codex/` or Windows Desktop `C:\Users\erzhu\.codex/` (zero risk of refresh-token rotation collisions with running desktop/WSL jobs).
2. **Official Read-Only Live Probing (`codex_account_router.py`)**:
   - Spawns short-lived `codex app-server --stdio -c mcp_servers={} -c features.memories=false` in parallel across isolated homes (~2.3s total for 3 accounts, zero LLM token consumption).
   - Reads `account/read (refreshToken: false)` and `account/rateLimits/read (excludeResetCreditDetails: false)` to obtain `primary.usedPercent`, `primary.resetsAt`, `credits.balance`, and `rateLimitResetCredits.credits[].expiresAt`.
3. **Online Selection Algorithm (Bucket-EDF + Same-Wave SRPT + Multi-Voucher Chain)**:
   - **Tier 0 Feasibility & Paid-Credits Guard**: Never routes normal jobs to accounts at `usedPercent >= 97%` or `remaining < job_cost` (`light=2%`, `medium=6%`, `heavy=15%`) while another account has free included quota.
   - **Cross-Wave Bucket-EDF**: Models each account's active window as a perishable bucket with effective deadline $d_{i,0} = \min(t^{\text{reset}}_i, e_{i,1})$ quantized into 12h expiry waves. Earlier-wave buckets strictly precede later-wave buckets (once an account redeems its Wave 0 voucher and moves to Wave 1, work shifts immediately to remaining Wave 0 accounts).
   - **Intra-Wave Policy Split**:
     - `VOUCHER_UNLOCK` wave: **SRPT / Sunk-Progress First** (highest `usedPercent` / smallest remaining gap to 100% first) to lock in full 100% reset redemptions early, tie-broken by post-voucher natural-reset compression and chained voucher urgency $\max_m (r_i + m - 1)/(e_{i,m} - t)$.
     - `NATURAL_EXPIRY` wave: Highest natural burn rate $r_i / (t^{\text{reset}}_i - t)$ first.
   - **Cold-Account Deferral**: Avoids waking up an idle `0%`-used unstarted 7d clock while active windows have expiring quota.
   - **Global Lookahead (`plan`)**: Exact discrete-time MILP via `scipy.optimize.milp` with pre/post-redemption split variables $x_{i,s}^{\text{pre}}, x_{i,s}^{\text{post}}$.
4. **Two-Stage Reset-Voucher Policy (Manual Primary + Unattended Backup Auto-Redeem)**:
   - Primary mode emits manual advisory alerts (`REDEEM_NOW_FULL`, `REDEEM_SOON_EXPIRING`, `DRAIN_URGENT_VOUCHER`).
   - Guarded backup auto-redeem (`evaluate_backup_auto_redeem` + `pick_with_backup_auto_redeem`) triggers `account/rateLimitResetCredit/consume` ONLY under strict multi-condition guards:
     - **Trigger A (`ALL_ACCOUNTS_EXHAUSTED_BACKUP`)**: ALL accounts hit `0%` free quota (`used >= 97%` or `ordinaryUsageAllowed=false`), earliest natural reset across all accounts `>= 24h`, candidate natural reset `>= 36h`, expected upcoming demand `>= 0.25` weekly windows, candidate `used >= 95%` with available voucher, and outside 6h anti-runaway cooldown.
     - **Trigger B (`IMMINENT_VOUCHER_DEATH_RESCUE`)**: Already-drained account (`>= 95%`) with a voucher expiring in `<= 2h`, candidate reset `>= 36h`, upcoming demand `>= 0.25w`, outside 6h cooldown.
     - Forces a fresh non-cached re-probe before calling `consume`, appends full audit record to `auto_redeem_audit.jsonl`, and auto-disarms when `loop_controller.py record-round` marks the loop `completed` or `paused`.
5. **MCP & Research Loop Integration**:
   - `codex_wsl_bridge.py` injects `CODEX_BIN=codex_routed_bin.py` without modifying upstream `mcp-servers/codex-exec/server.py`.
   - `codex_routed_bin.py` captures `thread.started` and pins `threadId -> alias` so `codex-reply` (`exec resume <tid>`) always routes back to the owning `CODEX_HOME`, while inheriting `active_loop_context.json` from `loop_controller.py`.

---

## 2. Verified Live State & Test Ledger (Pre-Round-1)

- **Unit Test Suite**: `pytest tests/test_codex_account_router.py tests/test_web_md_relay.py -v` → **21/21 passed (3.29s)**.
- **Live 3-Account Snapshot (`2026-11-28 11:57+08`)**:
  - `zl701465` (`zl701465@gmail.com`): `used=90%`, `rem=10%`, `resetsAt=12-01 18:02`, 4 vouchers (`12-01 03:47`, `12-02 06:22`, `12-13`, `12-26`), `credits=9,977`.
  - `erzhu419-gmail` (`erzhu419@gmail.com`): `used=25%`, `rem=75%`, `resetsAt=12-04 23:27`, 4 vouchers (`12-01 03:50`, `12-02 06:25`, `12-13`, `12-26`), `credits=36,084`.
  - `erzhu419-me` (`erzhu419@me.com`): `used=6%`, `rem=94%`, `resetsAt=12-05 10:30`, 4 vouchers (`12-01 04:17`, `12-02 06:47`, `12-13`, `12-26`), `credits=23,399`.
- **Upstream Hygiene**: `git status --short` confirms zero upstream ARIS files modified.

---

## 3. Specific Audit Questions for Tier-1 Codex & Tier-2 ChatGPT 6 Pro

Please critically audit the actual code in `mcp-servers/web-md-relay/{codex_account_router.py,codex_routed_bin.py,codex_wsl_bridge.py,loop_controller.py}` and `tests/test_codex_account_router.py` against `workflow/ROADMAP.md`:

1. **Concurrency / Race & Atomicity Bugs**: Are there any race conditions or state-corruption bugs in `quota_cache.json`, `thread_accounts.json`, `auto_redeem_audit.jsonl`, or concurrent `pick_with_backup_auto_redeem` invocations (e.g., two parallel Codex calls triggering duplicate backup auto-redeem before cooldown is recorded)?
2. **Algorithm & Edge-Case Flaws**: Are there subtle bugs in:
   - `score_accounts` (wave quantization, `VOUCHER_UNLOCK` vs `NATURAL_EXPIRY`, `secondary` 5h window interaction, `credits_guard_pct`)?
   - `evaluate_backup_auto_redeem` (e.g. `min_candidate_natural_reset_hours=36h` blocking a legitimate Trigger B imminent voucher rescue when a voucher expires in 1h and natural reset is 20h away, or `expected_demand_windows` under-estimating demand on a 2-round loop)?
   - `plan_schedule` MILP formulation (natural reset slot transitions or voucher-shifts-window assumptions)?
3. **Loop & Bridge Integration Bugs**: Any failure modes in `codex_routed_bin.py` (signal handling, stderr/stdout streaming, `resume` arg parsing when flags precede `resume`, fallback behavior) or `loop_controller.py run-codex`?
4. **Dual-Model Convergence Declaration**: End with severity-tagged issues (`P0`/`P1`/`P2`), `new_direction_proposed`, `disagreement_status`, `goal_achieved`, and `verdict`.

---

## 4. Tier-1 Codex Audit Summary (`02_codex_audit.md`, Routed via `zl701465`)

- **Execution Proof**: `loop_controller.py run-codex` routed cleanly into isolated `CODEX_HOME=/home/erzhu419/.codex-accounts/zl701465` (`gpt-6.2-sol`, `effort=medium`, `sandbox=read-only`), advancing `zl701465` from `90% → 91%` without touching `~/.codex/` or Windows `C:\Users\erzhu\.codex/`.
- **Tier-1 Verdict**: `needs_targeted_fix` (`P0_count=5`, `P1_count=10`, `disagreement_status=aligned`).
- **Key Concrete Bugs Caught (see attached `02_codex_audit.md` for full table)**:
  - **P0s (`R1-01..R1-05`)**:
    1. `R1-01`: Cross-process race in `pick_with_backup_auto_redeem` / `redeem_voucher` (two callers can pass cooldown simultaneously and send two fresh idempotency keys; manual 50% floor doesn't re-enforce auto 95% floor).
    2. `R1-02`: `evaluate_backup_auto_redeem` Trigger A ignores failed peer probes, treats missing/past `resets_at` as a full 7d window, and lets `NaN` demand bypass `<` comparison.
    3. `R1-03`: Pool-wide `active_loop_context.json` ignores workspace/project root (cross-project bleed & stale context on disable).
    4. `R1-04`: Routed mode silently falls back to inherited default `~/.codex` when selection fails/returns empty.
    5. `R1-05`: `evaluate_termination` marks `max_rounds` exhaustion as `completed` instead of `budget_exhausted`, and allows caller-supplied `p0_count` to contradict open ledger entries.
  - **P1s (`R1-06..R1-15`)**: Empty `{}` consume response treated as `ok=True` (`R1-06`), Trigger A early return suppressing Trigger B (`R1-07`), fragile `exec resume` & job-size argv parsing (`R1-08`), `run-codex` missing thread affinity capture (`R1-09`), cross-process file locks on `thread_accounts.json` (`R1-10`), cache invalidation race + reservations (`R1-11`), wrapper signal forwarding on resumes (`R1-12`), strict lexicographic SRPT sorting (`R1-13`), MILP `ordinary_usage_allowed` + secondary window modeling (`R1-14`), and locked state merge in `loop_controller.py` (`R1-15`).

