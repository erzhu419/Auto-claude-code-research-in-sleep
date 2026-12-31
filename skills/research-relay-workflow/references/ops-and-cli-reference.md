# Operational Playbooks, CLI Reference & Edge-Case Recovery (`research-relay-workflow`)

Load sections of this reference **on demand** when running parallel fan-out, remote cluster sweeps, performance profiling, legacy CLI fallback, web-relay failover/rollover, or multi-account Codex pool operations.

---

## 1. Scheme A — Parallel Codex `gpt-6.3-astra @ ultra` CLI Fan-Out & Adaptive `Carbon` `/swarm` Fallback

Default to **Scheme A (Codex `gpt-6.3-astra @ ultra` CLI)** whenever the Codex pool has free quota and the user did not request `/swarm` — conserving Gemini quota strictly for the main Neon Hub (all concurrent Codex runs route automatically through `~/.codex-accounts/*` with atomic per-job quota reservations). Switch to **Mode 3 (`Gemini Carbon (High)` `/swarm`)** ONLY when **(a)** the user explicitly invokes `/swarm` / asks to use swarm, OR **(b)** ALL Codex accounts have `0%` free headroom / are saturated on tight reservations (still NEVER spawn `Claude`, `Hydrogen`, or unprompted `Neon` swarm workers).

1. **Mode 1 — Parallel Read-Only Scouting / Log Diagnostics / Independent Audits (No Worktree Needed)**:
   - Write 2–4 non-overlapping prompt files (`<batch_dir>/scout_1.md`, `scout_2.md`, ...) with exact paths/questions and output schema.
   - Launch concurrently in the **SAME turn** via background `run_command` (`WaitMsBeforeAsync=500`, `NotificationTimeoutSeconds=600`–`1200`), then **END THE TURN** to wait at **ZERO LLM turns**:
     ```bash
     wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/loop_controller.py" run-codex "<wsl_project_root>" --loop-type code --sandbox read-only --role scout --model gpt-6.3-astra --effort ultra --prompt-file "<batch_dir>/scout_1.md" -o "<batch_dir>/scout_1_report.md"'
     wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/loop_controller.py" run-codex "<wsl_project_root>" --loop-type code --sandbox read-only --role scout --model gpt-6.3-astra --effort ultra --prompt-file "<batch_dir>/scout_2.md" -o "<batch_dir>/scout_2_report.md"'
     ```
     *(Passing `--role scout` exempts parallel read-only scouts from the 3-wave per-milestone Tier-L audit cap; even without `--role scout`, parallel scouts on the same code state share 1 wave. For quick non-loop workspaces without `loop_state_code.json`, run routed WSL `codex exec --sandbox read-only -m gpt-6.3-astra -c model_reasoning_effort="ultra" -o "<report.md>" - < "<prompt.md>"`.)*
2. **Mode 2 — Parallel Multi-Hypothesis Coding / Disjoint Module Builds (Isolated `git worktree`s)**:
   - Create isolated worktrees so parallel writers never collide:
     ```bash
     wsl -- bash -lc 'git -C "<wsl_project_root>" worktree add "<wt_1>" -b "work/<slug_1>" HEAD && git -C "<wsl_project_root>" worktree add "<wt_2>" -b "work/<slug_2>" HEAD'
     ```
   - Give each branch a dedicated **Neon Surgical Harness Prompt** (exact goal, allowed file whitelist, anti-drift ban, exact test command), launch concurrent background `run_command`s (`--sandbox workspace-write --model gpt-6.3-astra --effort ultra`), and **END THE TURN**.
   - Merge verified winner(s) into main workspace; before removing any temporary worktree, run the **Worktree Deletion Guard** below (`git status --ignored -s`).
3. **Mode 3 — Adaptive `Gemini Carbon (High)` `/swarm` (Explicit `/swarm` OR Codex Pool `0%` Fallback)**:
   - Triggered ONLY when the user explicitly asks to use `/swarm` OR when `codex_account_router.py status` confirms **0 Tier-1 free Codex accounts available** while Gemini quota remains.
   - Spawn **`<= 3`** `Gemini Carbon (High)` workers via `swarm(action="add", model="Gemini Carbon (High)", workspace="share", brief=...)` for disjoint coding tracks (or `workspace="inherit"` for read-only scouts/audits), writing every `brief` strictly in **English** with exact file whitelists and test commands.
   - Tag Carbon P0 repairs with `--fixer carbon`; enforce the **2-cycle Carbon P0 circuit breaker** (stop looping Carbon on the same P0 after 2 failed cycles and escalate to Neon / Codex `gpt-6.3-astra @ ultra` once available / ChatGPT Web `6.3 Astra Pro`). Land verified diffs before calling `swarm(action="kill", ...)`, and return to Scheme A Codex automatically once Codex free quota recovers (unless the user asked to stay on `/swarm`).
4. **Watchdog & Wait Discipline**: Background `run_command` Codex CLI tasks, `relay_cli.py poll --wait`, and `scheduler.py wait-for` wake Neon automatically — never spin polling loops. Only if an ephemeral visual `invoke_subagent` is active (e.g., JPEG inspection in `paper-writing-relay`), arm a 5-min watchdog (`schedule(DurationSeconds=300, TimerCondition="any", ...)`) and inspect via `subagent_watchdog.py --stale-min 5 --alerts-only`.

---

## 2. Scale-Safety Tri-Audit, Remote `scheduler` & Anti-Fragile Ops

### A. Multi-Account (`> 1`) / Multi-CLI-Thread (`>= 2`) Scale-Safety Tri-Audit
Before launching ANY large parallel CLI sweep, verify and fix all 3 dimensions on clean committed `HEAD`:
1. **代码效率 (Code Efficiency)**: Profile 1–2 runs (`cProfile` + `profile-summary`), remove O(N²) scans / redundant `deepcopy` / repeated file re-parsing, enforce `timeout=` on every subprocess/CLI call, verify idempotent checkpoint/resume skip, and project total wall-clock.
2. **网络流量泄漏 (Network / Proxy Traffic Leakage)**: Audit per-call prompt size (no raw log dumps, base64/image bloat, or unbounded multi-turn snowballing), enforce explicit `timeout=` + strict `max_retries` + exponential backoff + circuit breaker on 429/5xx, ban per-worker `pip install`/`git clone`/remote fetches inside loops, and estimate total network MB.
3. **磁盘空间滥用 (Disk Space Abuse)**: Confirm live free disk (`>= 15 GB` free, `< 92%` used, projected `N_runs × per_run_MB <= 50%` of free disk), ban per-run full repo/dataset/venv `copytree` duplication (use symlinks / shared read-only inputs), bound per-run log/trace sizes, and clean stale tmp/prof files (respecting the Worktree Guard!).
```bash
wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/loop_controller.py" check-scale-safety "<wsl_project_root>" --accounts <A> --cli-threads <T> --estimated-runs <N> --per-run-disk-mb <MB>'
wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/loop_controller.py" record-scale-audit "<wsl_project_root>" --accounts <A> --cli-threads <T> --efficiency-ok --network-ok --disk-ok --projected-disk-gb <GB> --projected-net-mb <MB> --estimated-runs <N> --notes "..."'
wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/loop_controller.py" check-pre-experiment "<wsl_project_root>" --experiment-tier <pilot|confirmation|large_sweep> --require-plan-fidelity --accounts <A> --cli-threads <T> --estimated-runs <N> --per-run-disk-mb <MB>'
```

### B. Remote Cluster `scheduler` (`scheduleurm`) Guardrails
- **POSIX paths ONLY**: Convert `\\wsl.localhost\<distro>\home\...` -> `/home/...` for `cwd`, `ckpt_dir`, `result_dir`, `local_result_dir`, `wait_for_files`, `test_log`.
- **Pre-flight**: Check `~/.claude/scheduler/HEAL_NEEDS_CLAUDE.md`, `HEAL_NEEDS_USER.md`, `escalations.jsonl`, and run `doctor` (`doctor --fix` if safe queued-only fixes exist) before write-side submits.
- **Checkpoint + Progress + Pullback**: Wire `--ckpt-dir` + `--resume-flag` (never bypass real training with `--allow-no-resume`), ensure `tqdm` or `SCHEDULEURM_PROGRESS`, pass `--test-log` / `--test-peak-*`, and set `--result-dir` (opt `--local-result-dir`) for rsync pullback.
- **Placement & Safety**: Default `--preferred-node` over `--require-node`; NEVER target monitoring-only Windows nodes; NEVER `--force cancel` a running resumable task without user approval; use `cpu_plan` + `submit_cpu_batch` (`item_multiplier`) for Linux CPU sweeps and `submit-jsonl` for 20+ tasks.
- **Huge `queue.json` Guard**: NEVER call unfiltered `queue_dump()` (can exceed 250 MB and blow context); use `status`, `show_task`, `why`, `results`, `task_log`, or `history(signature=...)` instead.
- **Zero-Turn Background Wait**:
  ```bash
  wsl -- bash -lc 'python3 ~/.claude/skills/scheduler/scheduler.py wait-for --signature "<batch_glob>" --poll 30 --timeout 14400'
  ```

### C. Pre-Launch Canary, Anti-Fragile Remote Ops & Destructive-Cleanup Hard Guards
1. **1-Item End-to-End Canary**: Before overnight Slurm/multi-hour sweeps, run a 1-item canary on the real target node/env checking YAML/data paths, permissions, serialization, and verifier execution.
2. **NEVER Pin External Tool-Repo SHAs Inside Experiment Verifiers**: Seal ONLY the project's own `HEAD` commit + frozen data/result manifests — NEVER hardcode SHA-256 pins of mutable external tool scripts (`loop_controller.py`, `codex_account_router.py`, `~/.local/bin/codex`).
3. **Remote Large-Asset Staging (`> 1 GB`) & Watchdog**: Download/extract `> 1 GB` assets directly on remote compute nodes (never local laptop proxy) with `.part` resume + lightweight stall/reboot auto-recovery watchdog (`cron`/supervisor exiting cleanly once complete). On managed Slurm clusters, ALWAYS submit via standard user `sbatch`/`srun` (never bypass Slurm via direct SSH or touch system daemons).
4. **Zero-Silent-Retry Budget Accounting**: In live LLM/API evals, never delete a failed/pending call receipt and silently re-run off the books — account for every attempted call honestly in the budget ledger.
5. **Destructive Worktree / Disk-Cleanup Guard & Live-Data Durability**:
   - `git status --porcelain` (`dirty == 0`) **NEVER** proves a worktree is safe to delete!
   - Before ANY `git worktree remove` or cleanup, inspect `git status --ignored -s`, `du -sh` of ignored `workflow/` / `results/` / `runs/` / `outputs/` / `logs/` / `checkpoints/`, active locks / `loop_state_*.json` (`status == "running"`), and recent file mtimes (`< 14 days`). Never delete ignored live experiment data without listing the exact inventory and getting explicit user confirmation.
   - Mirror/archive paid live experiment receipts outside disposable `.worktrees/<name>/` or commit lightweight verified manifests promptly.

---

## 3. Auto Performance Optimization Detour (`>= 20 min` Local Test/Op)

- **Scope**: Applies ONLY to wall-clock runtime of a **single basic local code test, smoke suite, or core local op** (EXCLUDES AI/Codex/Web review wait time and planned multi-hour confirmation/GPU runs).
- **Triggers**: Live in-round `>= 20 min` (`1200s`), OR cross-round via `--local-test-seconds <sec>` on `record-round` (`perf_detour.stage == "perf_detour_required"`, early bloat warning at `>= 600s` & `>= 3x` baseline).
- **5-Step Protocol**:
  1. **Profile**:
     ```bash
     wsl -- bash -lc 'python3 -m cProfile -o "<batch_dir>/perf_profile.prof" <slow_local_cmd> && python3 "$HOME/.aris/relay-dir/loop_controller.py" profile-summary "<batch_dir>/perf_profile.prof" --top 30 --callers -o "<batch_dir>/perf_cprofile_top.txt"'
     ```
     *(If wall-clock >> CPU `tottime`, inspect I/O, IPC, lock contention, subprocess spawn, or GPU sync waits.)*
  2. **Analyze**: Isolate top 1–3 structural bottlenecks from `perf_cprofile_top.txt`.
  3. **Equivalence-Preserving Optimization**: Fix via `Neon Harness -> Codex gpt-6.3-astra @ ultra` — NEVER "speed up" by deleting tests, shrinking coverage/seeds without approval, or relaxing numerical tolerances.
  4. **Verify & Record**: Re-run exact same timed test + full regression suite; record `--perf-detour-applied --perf-before-seconds <old> --local-test-seconds <new> --perf-profile-file "<batch_dir>/perf_cprofile_top.txt"`.
  5. **Resume & Cap (`max_perf_detour_attempts = 2`)**: Resume main `ROADMAP.md` loop; after 2 consecutive failed detours (`perf_escalation`), redesign algorithmically, offload to remote `scheduler`, or record `--perf-irreducible-reason "..."`.

---

## 4. Legacy / Existing Conversation CLI Reference

When running without MCP tools loaded, use the 100%-equivalent WSL CLIs (`$HOME/.aris/relay-dir` -> `<repo>/mcp-servers/web-md-relay`):
```bash
RELAY_DIR="$HOME/.aris/relay-dir"
LOOP_CLI="$RELAY_DIR/loop_controller.py"

# Configure new workflow only (keep existing ledgers/budgets; use --continuous for open-ended assignments):
python3 "$LOOP_CLI" configure "<wsl_project_root>" \
  --loop-type <code|paper> \
  --code-model gpt-6.3-astra --code-effort ultra --analysis-model Neon \
  --codex-model gpt-6.3-astra --codex-effort ultra \
  --web-alias "<project>-<code|paper>-<gpt|gemini>" \
  --web-model "<6.3 Astra Pro|Neon>" --web-effort max \
  --max-rounds "$AUTHORIZED_ROUNDS" --max-tier-l-audits 3 --remind-after-rounds 0 [--require-plan-fidelity]

# Open / record round:
python3 "$LOOP_CLI" next-round "<wsl_project_root>" --loop-type <code|paper> --slug "<slug>"
python3 "$LOOP_CLI" record-round "<wsl_project_root>" \
  --loop-type <code|paper> --verdict <verdict> --p0-count <N> --p1-count <M> \
  [--resolved-id <id> ...] [--open-issues-json '<json>'] \
  [--new-direction-proposed] --disagreement <aligned|minor|ping_pong> \
  [--goal-achieved | --not-goal-achieved] [--roadmap-updated] [--strategic-fork] \
  [--commit-sha <sha>] [--evidence-file <path> ...] [--verify-sha256 <path=hex> ...] \
  [--tests-passed | --tests-failed] [--tier1-verdict <v>] [--tier2-verdict <v>]

# Pre-send web package & ROADMAP provenance preflight (catches missing repo URL, unpushed HEAD, brain/ artifacts, unfilled ROADMAP placeholders, missing origin arc):
python3 "$LOOP_CLI" check-web-package "<wsl_project_root>" --doc "<plan_or_dossier.md>" [--prompt-file "<prompt.md>"] [--fresh-thread]

# Web relay CLI (default timeout 2400s = 40 min):
python3 "$RELAY_DIR/relay_cli.py" new-thread --site chatgpt --project "<workspace>" --task-type code --model "6.3 Astra Pro" --effort max
python3 "$RELAY_DIR/relay_cli.py" new-thread --site gemini  --project "<workspace>" --task-type paper --model "Neon"  --effort max
python3 "$RELAY_DIR/relay_cli.py" send -a <alias> -f <in.md> -p "<prompt>" -o <out.md> --download-attachments --attachments-dir <att_dir> --timeout-sec 2400 --wait
python3 "$RELAY_DIR/relay_cli.py" poll <job_id> --wait --exit-on-human
python3 "$RELAY_DIR/relay_cli.py" read-last -a <alias> -o <out.md> --download-attachments --attachments-dir <att_dir>
python3 "$RELAY_DIR/relay_cli.py" rollover <alias> --expected-model "6.3 Astra Pro"

# Local Codex & multi-account pool (`--role tier-l` enforces 3-wave cap; `--role scout` exempts scouts; `--allow-tier-l-override` requires human sign-off):
python3 "$LOOP_CLI" run-codex "<wsl_project_root>" --role tier-l --prompt-file <prompt.md> -o <codex_out.md>
python3 "$LOOP_CLI" run-codex "<wsl_project_root>" --loop-type code --sandbox workspace-write --model gpt-6.3-astra --effort ultra --prompt-file <neon_astra_harness_prompt.md> -o <astra_fix_report.md>
python3 "$RELAY_DIR/codex_account_router.py" status
python3 "$RELAY_DIR/codex_account_router.py" pin <alias_or_email>
python3 "$RELAY_DIR/codex_account_router.py" unpin
python3 "$RELAY_DIR/codex_account_router.py" plan --daily-load 1.0 --days 7

# Optional remote cluster scheduler:
SCHED_PY="$HOME/.claude/skills/scheduler/scheduler.py"
python3 "$SCHED_PY" doctor --json && python3 "$SCHED_PY" status
python3 "$SCHED_PY" submit --description "..." --cwd "/home/..." --signature "Proj/exp" --cmd "..." --ckpt-dir "/home/..." --resume-flag "--resume_from" --result-dir "/home/..."
python3 "$SCHED_PY" dispatch && python3 "$SCHED_PY" wait-for --signature "Proj/*" --poll 30 --timeout 14400
```

---

## 5. Web-Relay Edge-Case Recovery (Downgrades, Broken Links & Thread Rollover)

1. **Auto-Extraction**: Every `web-md-relay` reply saves full Markdown (`03_web_diagnosis.md` / `03_web_review.md`) + downloads & auto-extracts all `.zip` attachments (`attachments/<stem>_extracted/` with SHA-256 verification). Neon ingests ALL extracted files before writing `04_triage_decision.md`.
2. **Broken ChatGPT Attachment-Link Backup Recovery**: When ChatGPT emits a dead `sandbox:/mnt/data/...` link (404/0B/HTML error), `web-md-relay` (`auto_retry_broken_downloads=true`) preserves the original reply and automatically sends ONE short follow-up requesting a **backup download link** (`backup_link_requested=true`). If `attachment_download_failed=true` still persists (or on `read_last`), send one short follow-up in the same thread requesting a backup download link before triaging.
3. **Silent `6.3 Astra Pro` Downgrade Guard & Cross-Profile Auto-Failover**:
   - Always check `model_downgrade_suspected`, `model_downgrade_severity`, `model_label`, `thinking_sec`, `failover_recommended`, and `alternate_profiles`. If `model_downgrade_suspected == true`, NEVER close a milestone on the downgraded reply:
   - If `failover_recommended == true` (healthy alternate ChatGPT Pro profile online, max 1 retry per profile):
     1. Write self-contained `workflow/05_handoff/batch_NNN_rollover/01_account_switch_brief.md` (distilling `ROADMAP.md`, public repo URL, prior valid rounds' settled conclusions & open P0/P1 checklist — excluding the discarded reply — and current target).
     2. Call `web_relay_rollover(alias=..., expected_model="6.3 Astra Pro", switch_profile=true, reason="model_downgrade_failover")` (puts degraded profile in 3h cooldown, opens clean `https://chatgpt.com/` on healthy profile so private Project URLs never 404, selects `6.3 Astra Pro` max, rebinds alias).
     3. Resend `[01_account_switch_brief.md, <key_docs...>]` via `web_relay_send(download_attachments=true)`.
   - If no healthy alternate profile remains, pause and alert the user with exact telemetry.
4. **Automatic Thread Length-Limit Rollover**: On `error_code == "thread_limit_reached"` / `thread_limit_reached == true`, harvest final reply (`read_last`), write `workflow/05_handoff/batch_NNN_rollover/01_rollover_brief.md`, call `web_relay_rollover(alias=..., expected_model=...)`, and resend `[01_rollover_brief.md, <current_input_md>]`.

---

## 6. Unified 3-Account Codex Pool & 5-Day 0%-Free Auto-Redeem

- **Zero-Interference Isolated Pool**: All non-Desktop, non-Web WSL Codex calls route transparently through `~/.codex-accounts/<alias>/` via `~/.local/bin/codex` + `codex_wsl_bridge.py` (never touching `~/.codex/` or Windows `%USERPROFILE%\.codex\`). Fail-closed unless `CODEX_ROUTER_DISABLED=1`.
- **Supreme Operator Manual Selection & Anti-Hidden-Override Rule**: Operator's manual selection (`tui-top` / `codex_account_router.py pin <alias_or_email>` -> `manual_override.json`, default `mode=priority, transition=next-gap`) is **STRICTLY highest precedence** across CLI, Desktop, **and ChatGPT Web (`web-md-relay`)**:
  - CLI/Desktop: `manual_override` > AUTO-only `thread_routes` > AUTO-only `resume_policy` > AUTO-only `CODEX_ROUTER_ACCOUNT`/workspace pin > Wave-SRPT. **NEVER** hardcode account aliases, set `CODEX_ROUTER_ACCOUNT` / `CODEX_ROUTER_DISABLED=1`, or construct shadow `CODEX_ACCOUNTS_ROOT` symlinks/copies in experiment runners. Restore pure auto anytime via `unpin` or `tui-top` `AUTO`.
  - ChatGPT Web (`web-md-relay`): Map each ChatGPT-Web-eligible Chrome profile once in local `~/.aris/web-md-relay/profile_accounts.json` via `relay_cli.py map-profile <client_id_or_bound_alias> <account_alias> [--email <email>]` (omit or pass `--disable-chatgpt-web` for Gemini-only/non-Pro profiles). For all fresh ChatGPT Web threads (`new-thread`, unbound `send`, standard non-Project `rollover`, and Gemini→ChatGPT failover):
    1. If `tui-top`'s `manual_override.json` selects an account enrolled in the ChatGPT Web pool (online & healthy), it wins first (`priority` spills over cleanly if cooled down or missing `6.3 Astra Pro`; `strict` stays pinned).
    2. Otherwise — in `AUTO` mode OR whenever `tui-top` selects an account NOT enrolled in the ChatGPT Web pool — `web-md-relay` reads `~/.codex-accounts/_router_state/quota_cache.json` and automatically picks the enrolled ChatGPT Web account with the **highest remaining free quota** (existing bound `/c/...` conversations and private `/g/g-p-.../project` threads remain on their owning profile; Gemini Web routing stays independent).
- **Task Continuity & Quiet-Window Stickiness**: Running tasks and `resume`/`fork`/`codex-reply` threads stay pinned (`threadId -> alias`). `CODEX_ROUTER_QUIET_SWITCH_SEC=180`s avoids mid-burst account churn; rotation happens cleanly only during genuine quiet gaps (`0` live reservations AND `>= 3 min` idle) unless the active account is truly exhausted with no auto-redeem available.
- **Two-Stage Guarded Auto-Redeem Safety Net** (fsynced `consume_tx.json`, 6h per-account cooldown, in-lock fresh re-probe, bound `auth_epoch`):
  - **Trigger A (`ALL_ACCOUNTS_EXHAUSTED_BACKUP`)**: All accounts hit `0%` free AND earliest dual-window recovery `>= 24h` (candidate reset `>= 36h`) AND demand `>= 0.25w` AND candidate `>= 99%` used (or `ordinaryUsageAllowed=false` with `>= 50%`) with known-expiry voucher. Single-flight free admission admits any idle account down to **`>= 1%` remaining** (`used <= 99%`), while concurrent multi-worker admission still enforces per-size reservation headroom (`heavy=15% / medium=6%`).
  - **Trigger B (`IMMINENT_VOUCHER_DEATH_RESCUE`)**: Any drained account (`0%` free remaining) has a voucher expiring within **`<= 5 days (120h)`** while natural reset `>= 36h` away and demand `>= 0.25w` -> auto-consumes earliest-expiring voucher. Toggle pool-wide policy via `codex_account_router.py pool-policy <enable|disable|status>`.
