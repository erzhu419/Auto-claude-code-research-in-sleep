# Round 2 Closure Handoff — All 18 Round-1 Findings (`R1-01..R1-18`) Fixed & Verified

- **Project**: `Auto-claude-code-research-in-sleep` (`origin/main` = `github.com/erzhu419/Auto-claude-code-research-in-sleep`)
- **Stage / Batch**: `03_diagnosis/batch_002_r02_e2e_closure` (Round 2 of 2-round live end-to-end verification)
- **Previous Round Commit**: `ad6cbe0`
- **Roadmap Anchor**: `workflow/ROADMAP.md`
- **Routed Tier-1 Codex Account**: `zl701465` (`zl701465@gmail.com`, `used=93%`, `rem=7%`, `auth_epoch=1`, `CODEX_HOME=/home/erzhu419/.codex-accounts/zl701465`)

---

## 1. Round 1 Verifiable Evidence Ledger (SHA256)

| Artifact | Size | SHA256 |
| :--- | ---: | :--- |
| `workflow/03_diagnosis/batch_001_r01_e2e_audit/01_handoff.md` | 9,084 B | `b5691672f0621037faee6fe80d24c143a9d1e3a540dfbe2d812c65afb3499d0c` |
| `workflow/03_diagnosis/batch_001_r01_e2e_audit/02_codex_audit.md` | 13,396 B | `5a54ca82a04d9d501597ceb02118e44342555151bc94e5b361f0da0da73a6054` |
| `workflow/03_diagnosis/batch_001_r01_e2e_audit/03_web_diagnosis.md` | 8,307 B | `a8ffaf8aaf8ec1b4fc62aa7b3f45da068cbab73382a43fa27fe3c3efa1190b3e` |
| `workflow/03_diagnosis/batch_001_r01_e2e_audit/attachments/r01_web_pro_review.md` | 10,681 B | `b0166eeb1a00d72fa3cb62e4824c3376a25cac1348e85cf572111aafd909313d` |

---

## 2. Item-by-Item Closure Matrix (`R1-01..R1-18`)

All 18 items from Tier-1 Codex (`02_codex_audit.md`) and Tier-2 ChatGPT `6 Pro` (`attachments/r01_web_pro_review.md`) were implemented without changing architecture, policy thresholds (`24h`/`36h`/`0.25w`/`95%`/`2h`/`6h`), upstream ARIS files, or default `~/.codex` / `C:\Users\erzhu\.codex`:

| ID | Priority | Implementation Summary | Verified Acceptance Test |
| :--- | :--- | :--- | :--- |
| `R1-01` | P0 | Dedicated `fcntl.flock` on stable `_router_state/locks/pool.lock` serializes fresh decision, consume RPC, and audit across manual & automatic callers; re-verifies 95% auto floor and full policy on fresh candidate probe before consume. | `test_r1_01_auto_95_floor_recheck_and_multiprocess_consume_once` (2 OS processes at `mp.Barrier` → consume count == 1; 99%→94% drop → consume == 0) |
| `R1-02` | P0 | Trigger A requires complete error-free pool snapshots with valid finite usage and explicit future `primary_resets_at`; both A and B reject `NaN`/`Inf` demand or thresholds and missing/past resets. | `test_r1_02_r1_07_backup_guards_completeness_finiteness_and_independent_b` |
| `R1-03` | P0 | Replaced global `active_loop_context.json` auth with workspace-scoped `loop_contexts.json` keyed by `os.path.realpath`, honoring `-C`/`--cd` overrides and blocking nested `.git`/`workflow/` subprojects from inheriting parent auth; immediate revocation on disable/pause/terminal. | `test_r1_03_workspace_scoped_context_isolation` |
| `R1-04` | P0 | Fail-closed routed execution in `codex_routed_bin.py` and `loop_controller.py run-codex`: empty/failed selection or missing isolated `auth.json` exits non-zero (`real codex launches = 0`), never silently falling back to default `~/.codex`. | `test_r1_04_r1_09_fail_closed_routed_mode_and_resume_validation` |
| `R1-05` | P0 | Distinct non-success `budget_exhausted` status on `max_rounds`; ledger-as-single-source-of-truth rejects contradictory `p0_count`/`p1_count`; completion requires explicit `goal_achieved=True`, `min_rounds_for_completion`, and zero open P0/P1. | `test_r1_05_r1_15_r1_18_loop_controller_termination_idempotency_and_evidence` |
| `R1-06` | P0 | `_classify_consume_rpc_outcome` strictly requires `initialize` success + explicit `outcome in ("reset", "alreadyRedeemed")` for `CONFIRMED`; init failure → `FAILED` (no cooldown); `{}` / timeout / ambiguous error → `UNKNOWN` (`ok=False`). | `test_r1_06_r1_16_consume_outcome_and_unknown_freeze` |
| `R1-07` | P1 | Decoupled Trigger A and Trigger B evaluation sharing the common safety gate; Trigger A failure (e.g., 8h peer reset) no longer suppresses Trigger B imminent voucher rescue; at most one candidate returned. | `test_r1_02_r1_07_backup_guards_completeness_finiteness_and_independent_b` |
| `R1-08` | P1 | Added structured `parse_codex_argv` handling global flags, all `exec`/`resume` forms (`exec --json resume ID`, `exec resume --json ID`, `resume --last`), `--version`/`--help` passthrough (zero routing/consume), `-C`/`--cd`, and effort strictly from `-c model_reasoning_effort=...`. | `test_r1_08_codex_argv_parser_all_forms` |
| `R1-09` | P0 | `loop_controller.py run-codex` uses shared `codex_routed_bin.run_supervised_codex` with `--json` to capture `thread.started` and pin `thread_id -> alias`; `--resume` validates ownership before any selection/redemption (unknown → non-zero exit, `pick=0`, `consume=0`). | `test_r1_04_r1_09_fail_closed_routed_mode_and_resume_validation` |
| `R1-10` | P1 | `remember_thread_account` / `lookup_thread_account` locked via `_router_state/locks/threads.lock` + fsynced atomic replace; refuses silent alias/home overwrite for an existing `thread_id`. | `test_r1_10_multiprocess_thread_affinity_and_no_silent_overwrite` (15 rounds × 2 OS processes at `mp.Barrier`) |
| `R1-11` | P0 | Generation-tracked `quota_cache.json` under `cache.lock` blocks stale probe resurrection after invalidation; PID-tracked `reservations.json` under `pool.lock` prevents concurrent oversubscription of tight headroom and releases on exit/cancel/dead PID. | `test_r1_11_cache_invalidation_generation_and_concurrent_admission` (2 OS processes at `mp.Barrier` racing 10% headroom) |
| `R1-12` | P1 | Unified `run_supervised_codex` spawns child in its own process group (`start_new_session=True`), forwards `SIGTERM`/`SIGINT` via `os.killpg` for both new runs and resumes, reaps cleanly, and releases reservations in `finally`. | `test_r1_12_supervised_signal_forwarding_terminates_child_tree` |
| `R1-13` | P1 | Strict lexicographic sort tuple for same-wave `VOUCHER_UNLOCK` (`remaining_eff`, `-rho_post_reset`, `-rho_voucher`, `d0`, `t_reset`, `alias`). | `test_r1_13_strict_lexicographic_srpt_beats_reset_compression` |
| `R1-14` | P1 | `plan_schedule` constrains free allocations by `ordinary_usage_allowed` and models both `primary` and `secondary` windows + respective reset transitions. | `test_r1_14_milp_ordinary_blocked_and_secondary_window` |
| `R1-15` | P0 | Per-loop `.loop_state_<type>.lock` + monotonic `state_version` + `merge_codex_routing_state` refuses to revive terminal/paused states; `record-round` is idempotent on identical replay and rejects conflicting duplicates. | `test_r1_05_r1_15_r1_18_loop_controller_termination_idempotency_and_evidence` |
| `R1-16` | P0 | Persistent fsynced `consume_tx.json` (`PREPARED -> SENT -> CONFIRMED / FAILED / UNKNOWN`); `SENT`/`UNKNOWN` freezes automatic consumption until reconciled; dead-PID `PREPARED` reconciled safely as `aborted_before_send`. | `test_r1_06_r1_16_consume_outcome_and_unknown_freeze` |
| `R1-17` | P0 | Monotonic `auth_epoch` in `loop_contexts.json`, non-nested lock order (`pool.lock -> cache.lock -> threads.lock`; loop lock never nested with `pool.lock`), final TOCTOU epoch re-check under `pool.lock` immediately before committing `SENT`. | `test_r1_17_toctou_revoke_before_consume_blocks_rpc` |
| `R1-18` | P1 | `record-round` binds `commit_sha`, `round`, verified artifact/attachment SHA256 digests (`--evidence-file`, `--verify-sha256`), and `--tests-passed/--tests-failed` into `loop_state_code.json`. | `test_r1_05_r1_15_r1_18_loop_controller_termination_idempotency_and_evidence` |

---

## 3. Verification Ledger (Pre-Round-2 Audit)

- **Full Test Suite**: `pytest tests/test_codex_account_router.py tests/test_web_md_relay.py -v` → **26/26 passed (4.91s)** (including OS multiprocess barrier & SIGTERM child-tree tests).
- **Default Home Isolation**: `/home/erzhu419/.codex/auth.json` and `C:\Users\erzhu\.codex\auth.json` untouched; upstream ARIS files untouched.
- **Live Routing Proof**: Round 2 `next-round` automatically probed all 3 isolated accounts (`zl701465` 93%, `erzhu419-gmail` 25%, `erzhu419-me` 6%), selected `zl701465` (remaining 7% ≥ 6% medium cost), and wrote workspace-scoped `loop_contexts.json` (`auth_epoch=1`).
