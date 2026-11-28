# Round 1 PI Triage Decision (`batch_001_r01_e2e_audit`)

- **Round 1 Commit**: `ad6cbe0` (pushed to `origin/main`)
- **Tier-1 Codex Audit**: `02_codex_audit.md` (routed via isolated `zl701465`, `90% → 91%`, verdict `needs_targeted_fix`, 5 P0 / 10 P1)
- **Tier-2 ChatGPT 6 Pro Audit**: `03_web_diagnosis.md` + silently downloaded attachment `attachments/r01_web_pro_review.md` (`10,681 B`, thread `https://chatgpt.com/c/6b0a52d8-78b4-83ee-92b1-2e139b60a31c`, verdict `needs_targeted_fix`, 11 P0 / 7 P1, `disagreement_status=minor`)

## PI Triage Decision (Accept All 18 Must-Fix Items, Zero Architecture Rewrite)

All 18 items (`R1-01..R1-18`) are accepted into Round 2 implementation in 4 structured phases, keeping existing Bucket-EDF + Wave-SRPT + MILP + manual-first/guarded-backup policy thresholds unchanged (`24h`/`36h`/`0.25w`/`95%`/`2h`/`6h`):

1. **Phase 1 — Transaction Safety & Concurrency (`R1-01`, `R1-02`, `R1-06`, `R1-11`, `R1-16`)**:
   - Stable cross-process `fcntl.flock` lock files (`pool.lock`, `cache.lock`, `threads.lock`, `reservations.lock`) — never locking replaced JSON inodes.
   - Persistent auto-redeem transaction state machine (`PREPARED → SENT → CONFIRMED / FAILED / UNKNOWN`) with `fsync` before RPC send; `UNKNOWN` freezes auto-redeem until reconciled; explicit consume outcome verification (`outcome in ("reset", "alreadyRedeemed")`).
   - Strict completeness & finiteness validation in `evaluate_backup_auto_redeem` (all peer probes succeeded for Trigger A, explicit future `resets_at`, `math.isfinite` checks).
   - Locked cache merge with per-alias invalidation generation counters + PID-tracked quota reservations (`reservations.json`, cleaned up on exit/cancel/dead-PID recovery).
2. **Phase 2 — Isolation, Authorization Epoch & Trusted Termination (`R1-03`, `R1-04`, `R1-05`, `R1-09`, `R1-15`, `R1-17`)**:
   - Workspace-keyed authorization registry (`loop_contexts.json`, keyed by canonical `os.path.realpath(project_root)`) with monotonic `auth_epoch`; re-checked under pool lock immediately prior to `consume` commit; revoked immediately on `disable`, `pause`, `completed`, `budget_exhausted`.
   - Fail-closed routed execution (`codex_routed_bin.py` & `loop_controller.py run-codex`): when routing is enabled and isolated accounts exist, empty/failed selection or unknown/ambiguous resume exits non-zero instead of silently falling back to default `~/.codex`.
   - Unified thread-event capture in `run-codex` + `codex_routed_bin.py`; pre-selection resume resolution & validation.
   - `loop_controller.py`: distinct `budget_exhausted` terminal status (never falsely `completed`), ledger-as-single-source-of-truth validation rejecting contradictory `p0_count`/`p1_count`, per-loop file lock + CAS preventing stale probe overwrites of terminal states, and idempotent `record-round`.
3. **Phase 3 — Execution Hygiene & Optimizer Precision (`R1-07`, `R1-08`, `R1-10`, `R1-12`, `R1-13`, `R1-14`)**:
   - Decoupled Trigger A and Trigger B evaluation sharing common safety gate (Trigger A ineligible no longer suppresses Trigger B).
   - Proper Codex CLI argv parser (handles global flags, `exec [flags] resume [flags] ID`, `resume --last`, `--version`/`--help` pass-through without routing/consumption, and effort extraction strictly from `-c model_reasoning_effort=...`).
   - Locked `thread_accounts.json` refusing silent alias overwrite for an existing `thread_id`.
   - Unified child supervision (`Popen` + `SIGTERM`/`SIGINT` forwarding + reaping + reservation release) for both new executions and resumes in `codex_routed_bin.py`.
   - Strict lexicographic SRPT tuple for same-wave `VOUCHER_UNLOCK` (`remaining_gap`, then reset compression, then voucher-chain urgency).
   - MILP `ordinary_usage_allowed` + dual-window (`primary` & `secondary`) constraints.
4. **Phase 4 — Evidence Ledger (`R1-18`)**:
   - Bind git `commit_sha`, `round`, Tier-1/Tier-2 artifact & attachment SHA256 digests, and test verification summary into `workflow/loop_state_code.json` (`record-round --evidence-file ... --commit-sha ... --tests-passed`).
