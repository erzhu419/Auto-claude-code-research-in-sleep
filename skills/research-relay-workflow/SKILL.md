---
name: research-relay-workflow
description: >-
  Adaptive Neon-Hub semi-automatic research workflow orchestrated from Antigravity
  (works in BOTH fresh conversations with MCP tools AND existing/old conversations via
  CLI fallback). Replaces rigid fixed-waterfall loops with dynamic hub-and-spoke routing:
  Gemini Neon holds the long-context workflow/ROADMAP.md north star and reserves Gemini
  subscription quota strictly for harness/architecture/triage/prose, dynamically deciding
  BOTH Review Routing (Codex gpt-6.3-astra @ ultra read-only local code/ledger audit vs
  ChatGPT Web 6.3 Astra Pro Max deep analytical review vs both at milestones vs skip) AND
  Execution/Fan-Out Routing (Scheme A default: Neon Harness + single or parallel Codex
  gpt-6.3-astra @ ultra CLI via concurrent background run_command + isolated git worktrees
  for ALL coding, refactoring, optimization, P0 fixes, and parallel read-only codebase/log
  scouting; automatically falls back to Gemini Carbon (High) `/swarm` (<= 3 workers) when
  the Codex pool has 0% free quota OR whenever the user explicitly requests `/swarm` — still
  ZERO unprompted swarm while Codex has quota, and ZERO Claude/Hydrogen/Neon swarm workers;
  Neon direct edits only for roadmap/triage/lightweight changes). Supports Code Hub (<project>-code-gpt) and
  seamless handoff to the dedicated paper-writing-relay skill for Paper Loop
  (<project>-paper-gemini, prose by Neon/Gemini Web + read-only truth audit by Codex
  gpt-6.3-astra @ ultra), true while-loop execution (no fixed-round checklists), and
  verifiable Dual-Model Convergence tracking.
---

# Adaptive Neon-Hub Research Workflow (Code Hub & Paper Loop)

> **On-Demand Detailed Playbooks**: Keep this core constitution compact (single-read safe). Load `references/ops-and-cli-reference.md` on demand for parallel `Scheme A` worktree recipes, `scheduler` cluster flags, `cProfile` commands, legacy CLI syntax, web-relay downgrade/rollover recovery, and 3-account Codex pool voucher rules.

## 0. Zero-Friction Startup & Auto Entry-Point Detection

Users invoke this skill at **any stage** — NEVER stop for a multi-question setup wizard when workspace files or chat already reveal the state.

### Step 0A — Silent Context & Binding Scan
Before acting, Neon inspects:
1. **Conversation & Cross-Channel History**: When the user mentions a *"ChatGPT App / Codex App local conversation"*, read `~/.codex/sessions/` and `~/.codex-accounts/*/sessions/` (NOT `web-md-relay` tabs); *"网页端 GPT/Gemini 标签"* lives in `web-md-relay`.
2. **Workspace, Origin Docs & Anti-Compaction `ROADMAP.md` Anchors**: Scan **early origin/thought docs** (`ORIGIN_GENESIS.md`, `initial thought/`, `markdown/`, `md/`, `*roadmap*`, `*plan*`, `*answer*`, `Gemini.md`, `Claude.md` — even if oldest by date), plus `git remote -v`, `git status`, `git log`, and recent experiment logs. Immediately populate `workflow/ROADMAP.md` Section 1 with **concrete verbatim anchors** (`Repository & Active Branch`, `Original Conception & Genesis Docs`, `External Data / Media / Benchmark URLs`, `Key Prior-Work / Baseline Anchors`) — **NEVER** leave `_(Fill from ...)_` template placeholders behind, so even after 20+ context compactions the north-star anchors remain intact on disk.
3. **Web Bindings (`web_relay_status`)**: Reuse any matching bound `<project>-code-gpt` (`6.3 Astra Pro` max) / `<project>-paper-gemini` (`Neon` max) alias automatically. Initialize `workflow/ROADMAP.md` and `loop_controller.py configure` silently (`--remind-after-rounds 0` for continuous tasks; preserve existing ledgers/budgets — see `references/ops-and-cli-reference.md` §4).

### Step 0B — Auto-Detect Starting Phase & Execute Immediately (1–2 Line Announcement)

| Detected State | Immediate First Action |
| :--- | :--- |
| **`PLAN_READY`** — Concrete plan/architecture ready in chat/docs | Sync `workflow/ROADMAP.md` -> write **Neon Surgical Harness Prompt** & dispatch coding/tests to **Codex `gpt-6.3-astra @ ultra` (`workspace-write`)** -> Neon verifies diff & tests -> run Two-Tier Fidelity Gate (Section 2A.1). |
| **`RESULTS_READY`** — Major build/refactor or experiment runs finished | Do NOT jump straight to `n=5`/confirmation/paper. Run **Two-Tier Plan-Fidelity & Anti-Cheating Gate** (Section 2A.1) -> at milestones compile `05_plan_fidelity_and_integrity_audit.md`, commit & push, and send to **ChatGPT Web `6.3 Astra Pro` (max)** for deep analysis & ≥2 next-step solutions. |
| **`REVIEW_RETURNED`** — Fresh Web Pro or Codex review on disk/chat | Run **Neon Triage** (verify web claims vs local code, filter Codex pedantry) -> route accepted code/P0 fixes to **Neon Harness → Codex `gpt-6.3-astra @ ultra`** (or Neon direct edit for roadmap/triage/docs). |
| **`PAPER_DRAFT_READY`** — `code_stage_complete` or manuscript ready | Hand off to **`paper-writing-relay`** (`<project>-paper-gemini` `Neon` max + Neon prose + `read-only` Codex truth/citation audit + optional `6.3 Astra Pro` Tier-S Kill-Argument). |
| **`PAPER_ESCALATED_EXPERIMENT`** — Paper paused on `strategic_fork` for method/code gap | Resume Code Hub (`loop_state_code.json`) targeting the failed gap until `code_stage_complete` -> `loop_controller.py resume --loop-type paper`. |
| **`IDEA_SEED`** — Rough intuition/notes without finalized plan | Decompose into **3–4 specific sub-categories** & `search_web` 2025–2026 top venues/arXiv for novelty & runnable baselines -> distill **2–3 competing routes** + minimal falsification pilot into `workflow/01_brainstorm/` -> stress-test on **ChatGPT Web `6.3 Astra Pro` (max)** -> synthesize 1-page Go/No-Go Brief and **pause once for user sign-off** (skip pause only if user pre-authorized autonomous launch). |
| **`GREENFIELD`** — Blank repo & ambiguous goal | Ask at most 2 concise clarifying questions, then align `workflow/ROADMAP.md` and start. |

## 0.5 Core Research Discipline

1. **Anti-Early-Stop (反早停铁律)**: Execute any remaining authorized, informative in-scope step in this same turn — never stop at a stage report or promising hint. Stop only when the objective is verified, a genuine user decision/safety gate fires, or budget is exhausted.
2. **Competing Hypotheses & Negative-Result Memory**: Compare **≥ 2 distinct mechanism candidates** under identical protocol/seeds/budget in `workflow/ROADMAP.md` & `04_triage_decision.md`; archive falsified routes so later rounds never repeat them under a new name.
3. **Ablation Pruning, Full-Baseline Gain & Dev/Confirmation Isolation**: Keep dev selection strictly separate from frozen confirmation splits; prune any module whose removal preserves or improves overall multi-metric quality/cost. **Every newly added mechanism/version MUST prove a genuine net gain on the primary metric over the prior-version/parent baseline AND simple/trivial baselines on the SAME frozen `HEAD` dev split before launching large confirmation sweeps.**
4. **Unanimous Direction-Refuted Stop-Loss Brake**: If one candidate fails while another distinct in-scope candidate remains, archive and pivot without pausing. If **Neon + ChatGPT Web `6.3 Astra Pro` + empirical evidence** unanimously confirm the core route is fundamentally refuted with no distinct in-scope fallback, close with `--verdict direction_refuted --strategic-fork`, present a 1-page post-mortem + 3 stop-loss options (new mechanism / honest failure-boundary framing / `loop_controller.py stop`), and await user sign-off.
5. **Opt-In Structured Ledger Only (`research-apply`)**: Standard workflows run on `workflow/ROADMAP.md` + `loop_controller.py`; invoke `research-status / research-apply / research-verify` ONLY when explicitly sharing a paired single-metric study with Codex Desktop across hosts.
6. **Strict Language Boundary (User↔Neon Chinese; ALL Dispatches English)**: Communicate directly with the user in **Chinese**, but write **ALL** downstream subagent briefs, Codex CLI harness/audit prompts, Web Relay prompts & handoff/fidelity dossiers (ChatGPT Web & Gemini Web), and code/commit artifacts strictly in **English** (instructing Codex and Web models to reply in **English**).

## 1. Hub-and-Spoke Model Roles & Hard Quota Guard

1. **Gemini Neon (Antigravity Main Brain & Harness Owner — Always in Charge)**:
   - Sole owner of `workflow/ROADMAP.md`, Surgical Harness Contracts, final triage decisions, dynamic routing, and paper prose cohesion. Never surrender research direction to GPT.
2. **Codex Local (`gpt-6.3-astra @ ultra` via `~/.codex-accounts/*` — Primary Coder, Debugger & Full-Repo Forensic Auditor)**:
   - **Implementation & Debugging (`workspace-write` under Neon Harness)**: Owns ALL coding, refactors, runners, optimizations, routine code debugging, test failures, and P0/P1 repairs under Neon's contract (file whitelist, anti-drift ban, exact tests).
   - **Forensic Ground-Truth Auditor (`read-only`, separate clean session)**: Owns full-repo line-by-line anti-cheating, prompt-spoiler, leakage, and metric-ledger verification (Web Pro cannot see every local file!). Neon vetoes off-roadmap micro-threshold pedantry.
3. **ChatGPT Web `6.3 Astra Pro` Max (via `web-md-relay` — Research Analyst & Solution Architect, NOT a Routine Code Debugger)**:
   - Reserved for **deep research/experimental analysis, failure attribution, plan-vs-reality compromise judgment, math proofs, and proposing ≥2 concrete architectural/methodological solutions** — PLUS Stage-2 architectural escalation **ONLY** when an apparent bug survives **2 Codex repair cycles** (signaling a math/design contradiction).
   - Slow (5–25 min), **tends to be overly conservative**, and lacks full local repo access. Send minimal self-contained packages (repo URL + pushed SHA + 1–3 key docs); Neon verifies claims against local code and retains final authority.
4. **Adaptive Quota-Aware Execution & `Carbon` `/swarm` Policy (Codex Primary → Carbon Fallback / Manual `/swarm`)**:
   - **Default (No `/swarm` requested & Codex pool has free quota)**: Route coding, debugging, P0 fixes, and parallel fan-out via **Scheme A: Neon Parallel Codex `gpt-6.3-astra @ ultra` CLI** to conserve Gemini quota for Neon Hub. Never spawn unprompted `/swarm` workers while Codex has free quota.
   - **Authorized `Gemini Carbon (High)` `/swarm` (2 Explicit Triggers ONLY)**: You ARE authorized to call `swarm(action="add", model="Gemini Carbon (High)", workspace="share", ...)` (or `workspace="inherit"` for read-only scouts; **capped at `<= 3` Carbon workers**, English briefs only, tagging `--fixer carbon` with the 2-cycle P0 circuit breaker) when: **(1) the user explicitly invokes `/swarm` or asks to use swarm**, OR **(2) ALL Codex accounts have `0%` free quota / no Tier-1 headroom** (in which case Carbon also serves as read-only local audit stand-in alongside ChatGPT Web `6.3 Astra Pro` at milestones). Still NEVER spawn `Claude`, `Hydrogen`, or unprompted `Neon` swarm workers.
5. **Paper Loop Handoff**: On `code_stage_complete` or writing requests, load **`paper-writing-relay`**.

## 2. Neon's Dynamic Routing & Core Gates

### 2A. Dynamic Review Router

| Situation / Dominant Risk | Route To | Key Guardrail |
| :--- | :--- | :--- |
| **Milestone analysis & solution design** (first-green/pilot results, target achieved, method/benchmark pivot, pre-confirmation, or Stage-2 escalation after 2 failed Codex cycles — **NOT routine code debugging**) | **ChatGPT Web `6.3 Astra Pro` Max** (`<project>-code-gpt`) | Debug routine bugs & hunt code cheating locally with Codex FIRST. Commit + push (`auto_push: true`), send **repo URL + branch + pushed SHA + 1–3 result/dossier files** asking for **root-cause analysis & ≥2 concrete solution paths**. Auto-extract `.zip` attachments; Neon verifies claims vs local code. |
| **Full-repo local forensic audit** (post-major-change anti-cheating, prompt spoilers, Track-2 isomorphism, eval leakage, metric-ledger accuracy) | **Codex (`read-only`)** (`gpt-6.3-astra @ ultra`, fresh session via `loop_controller.py run-codex`) | Scope strictly to **real-runtime code/trace/data facts** (max **3 Tier-L passes / milestone**; never ask Codex to set high-level strategy or run unbounded red-team disk-tamper hunts). Neon MUST downgrade synthetic disk-tamper / private-key forgery probes and off-roadmap pedantry to `P2`. |
| **Pre-confirmation / final sign-off** | **Sequential Both**: Codex `read-only` -> ChatGPT Web `6.3 Astra Pro` | **Fix-All-P0-First Gate (先清零真实 P0 再送三审/二审)**: Resolve all open real-runtime P0s via `Neon Harness -> Codex gpt-6.3-astra @ ultra` (**max 2 fix cycles / `<= 3` Tier-L passes per milestone**) until `P0 = 0` (`loop_controller.py check-three-referee` exits `0`) before sending to Tier-2 / 3-Referee Panel — **EXCEPT** when the 3-pass Tier-L cap or Stage-2 `architectural_escalation` trips (STOP local looping and escalate directly via `--allow-p0-escalation` or human decision). |
| Tiny mechanical edit **STRICTLY `< 150` changed code lines** touching zero core/eval/runner/prompt files with deterministic tests | **Skip external review** | **Hard Anti-Skip Cap**: Never skip external review at `>= 300` changed code lines (or `>= 150` touching core/runner/eval files). |

#### 2A.1 Two-Tier Plan-Fidelity, Anti-Cheating & Good-vs-Bad Drift Gate (轻重分层)
Protect scientific integrity **without choking exploration speed**:
- **Good Drift vs. Bad Drift**:
  - **Good Drift (Encouraged)**: Empirical evidence proves a planned component hurts or is redundant -> prune/pivot cleanly, update `workflow/ROADMAP.md`, and state the delta transparently.
  - **Bad Drift (Forbidden)**: Silently omitting planned baselines/mechanisms, re-skinning Track 1 as a fake heterogeneous Track 2, sneaking answer formulas/spoilers into prompts, or celebrating aggregate metrics when claimed core mechanisms fired **`0` times** (`0.0 pp` causal delta).
- **Tier-L — Fast Local Check with Hard 3-Pass Milestone Cap & Scientific P0 Threat-Model Boundary (每次大改后 `>= 300` code lines / `>= 150` core/prompt/eval lines，或结果异常好/可疑时必做)**:
  - Independent `read-only` Codex `gpt-6.3-astra @ ultra` (dispatched via `loop_controller.py run-codex` inside active loops — NEVER bypass with unbounded raw `codex exec` loops!) + Neon inspect: (1) `ROADMAP.md` alignment (`Good Drift` logged, zero `Bad Drift`), (2) raw Prompt/Harness/Eval source for spoilers/isomorphism/leakage, and (3) **at least 1 real raw LLM input prompt + raw output trace** plus core mechanism `activation_count > 0`. Pure engineering refactors/bugfixes stay fast locally — do NOT block 20 min on Web Pro.
  - **Scientific P0 Threat-Model Boundary (Anti-Red-Team-Drift)**: **ONLY** bugs, crashes, silent NaNs/wrong denominators, cheating/spoilers, train/eval leakage, or inactive claimed mechanisms (`activation_count == 0`) reachable via **real production code paths / real simulator outputs / real datasets** qualify as blocking **`P0`**. Any adversarial counterexample requiring **manually editing/forging on-disk JSON/JSONL/artifact files, crafting synthetic payloads that no real code path emits, or using test/offline signing keys to re-sign tampered files** is **MAX `P2`** (log in triage, NEVER block experiments or add defensive anti-tamper code that bloats validators or breaks real runs — unless cryptographic/Byzantine tamper resistance is the paper's core thesis). Also **NEVER defensively over-harden prototypes** out of fear of hypothetical ChatGPT Web boundary probes; if Web Pro asks about a synthetic-tamper edge case, state the trusted-local-pipeline threat model cleanly instead of burning rounds patching.
  - **Hard Milestone Cap = `<= 3` Tier-L Passes (`max_tier_l_audits_per_milestone = 3`, enforced programmatically by `loop_controller.py`)**: **Pass 1** = full post-build Tier-L audit under the scientific threat model -> **Pass 2** = **DIFF-ONLY** verification of Pass-1 fixes (prohibited from launching a fresh greenfield red-team hunt) -> **Pass 3 (FINAL)** = **NARROW REGRESSION-ONLY** closure check -> **HARD STOP (ZERO Pass 4+!)**, **even if every prior P0 ID was closed and brand-new P0 IDs appeared ("whack-a-mole" P0 churn)**. If items remain after Pass 3: (a) Neon formally downgrades synthetic/out-of-threat-model probes to `P2` with written rationale to close `P0 = 0`, OR (b) genuine real-runtime conflicts trip `tier_l_milestone_cap_exceeded` / `strategic_fork` and escalate directly to **ChatGPT Web `6.3 Astra Pro`** (`--allow-p0-escalation`) or **Human decision**.
- **Full-Baseline Dominance Gate (禁子集臂错觉 — 发大规模实验/冻结签字前必验全臂净提升)**: Running a 2–3 arm subset during rapid dev iteration is fine for speed, **BUT BEFORE requesting freeze sign-off (`code_stage_complete`) OR launching ANY `confirmation` / `large_sweep` / blind holdout matrix**, you MUST evaluate the **COMPLETE baseline matrix on the SAME frozen `HEAD` dev split** — explicitly including **(1) prior-version / ablated parent baseline** (e.g., 1D `horizontal_only`), **(2) simple/unassisted control** (e.g., `flat_base`), **(3) trivial/random floor**, and **(4) strong baseline** — and verify a **genuine positive primary-metric gain** (NEVER celebrate positive secondary/interaction metrics like $I_{VH}$ or `Opt%` while headline net utility loses to the prior version or bare baseline!).
- **Tier-W — Deviation Dossier + Push + ChatGPT Web `6.3 Astra Pro` (里程碑或结果不好时触发，前提：先本地 Codex 清零代码/作弊 P0)**:
  - Trigger at: **(a) first end-to-end green / initial pilot**, **(b) first target achievement**, **(c) poor / underperforming / zero-gain results once local code & cheating P0s are cleared (`P0=0`)** *(do NOT spin locally micro-patching blindly — send clean metrics + raw failure trace samples to `6.3 Astra Pro` for root-cause diagnosis & ≥2 breakthrough solutions; only skip `P0=0` on Stage-2 escalation after 2 failed Codex cycles)*, **(d) substantive method/benchmark/scope pivot**, OR **(e) before `n=5`/frozen confirmation sweeps or paper writing**.
  - Write `workflow/03_diagnosis/batch_NNN/05_plan_fidelity_and_integrity_audit.md` (`EXACT` / `MODIFIED_OR_COMPROMISED` / `DROPPED_OR_DEFERRED` with reasons, full-baseline dev table on `HEAD`, raw trace/activation proof, compromises), commit & push, and send to **ChatGPT Web `6.3 Astra Pro` (max)** with **Constructive Framing** (judge compromises, attribute root cause, propose **≥2 concrete paths** to make the core thesis work).
  - **Fresh-Thread & Major-Plan Provenance Gate (Anti-Compaction & Anti-Name-Drop)**: Before sending ANY research plan, architecture pivot, or milestone brief to a **fresh zero-memory web tab** (or after conversation compaction), NEVER draft purely from compressed memory. Recover verbatim anchors from `git remote -v`, `workflow/ROADMAP.md`, `ORIGIN_GENESIS.md`, early `md/`/`*plan*.md`, and `transcript.jsonl` grep; save project plans **inside the project Git repo** (not only `brain/`), commit & push, pass `repo_dir="<project_root>"`, and ensure all 5 anchors are present: **(1)** GitHub URL + branch + pushed SHA + reusable code inventory, **(2)** original user conception & evolution arc (attach/excerpt `ORIGIN_GENESIS.md`), **(3)** exact verbatim external data/video/benchmark URLs + counts, **(4)** arXiv/GitHub URL + 2–4 line concrete mechanism/limitation contrast for every named prior paper/baseline (ZERO bare parenthetical name-drops), and **(5)** concrete falsification criteria. Run `python3 "$HOME/.aris/relay-dir/loop_controller.py" check-web-package "<wsl_project_root>" --doc "<plan_or_dossier.md>" --fresh-thread` before sending; `web-md-relay` fails closed if `brain/` artifact sends omit both `repo_dir` and repo URL.
  - **Multi-Paper Sibling Differentiation**: When checking non-overlap against a sibling paper in the same repo, **ALWAYS attach that sibling paper's actual PDF/tex/summary + branch URL** (never just its title) and guarantee **0 diff** in frozen sibling directories.
  - **Programmatic Gate (`loop_controller.py`)** *(minor `<= 50`-line non-core tweaks like timeout/logging preserve a verified sign-off; any edit in core/prompt/eval/llm files or `> 50` lines invalidates it; `--method-score <= --best-baseline-score` or missing `--baseline-beat-ok` automatically fails closed before `confirmation`/`large_sweep`)*:
    ```bash
    wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/loop_controller.py" record-fidelity-audit "<wsl_project_root>" --plan-compared-ok --no-cheating-ok --mechanism-active-ok --mechanism-activations <N> --baseline-beat-ok --primary-metric "<metric>" --method-score <M> --best-baseline-score <B> --baseline-arms "<arm1,arm2,...>" --dossier-file "<batch_dir>/05_plan_fidelity_and_integrity_audit.md" [--trace-file "<raw_trace.jsonl>"] --omissions-count <O> --compromises-count <C> --notes "..."'
    wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/loop_controller.py" check-plan-fidelity "<wsl_project_root>" --before-web-review'
    wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/loop_controller.py" check-plan-fidelity "<wsl_project_root>" && python3 "$HOME/.aris/relay-dir/loop_controller.py" check-pre-experiment "<wsl_project_root>" --experiment-tier confirmation --require-plan-fidelity'
    ```

#### 2A.2 Pre-Live-Experiment & Scale-Safety Hard Gates
1. **Plan Review ≠ Post-Build Code Review**: A blueprint review never waives post-build audit. Before launching a live **`pilot`** on new code (`>= 300` lines or `>= 150` core/runner lines), commit & push and pass ≥1 post-build audit; before **`confirmation`** or **`large_sweep`**, pass **BOTH** Codex `tier1` + ChatGPT Web `6.3 Astra Pro` `tier2` audits + Plan-Fidelity Gate on frozen `HEAD` (never schedule multi-stage review deferral).
2. **Fail-Closed Pre-Experiment Gate** (manage `loop_state_code.json` strictly via `loop_controller.py`, never hand-written stubs):
   ```bash
   wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/loop_controller.py" check-pre-experiment "<wsl_project_root>" --experiment-tier <pilot|confirmation|large_sweep> [--require-plan-fidelity] [--accounts <A> --cli-threads <T> --estimated-runs <N> --per-run-disk-mb <MB>]'
   ```
3. **Scale-Safety Tri-Audit (`> 1` Account OR `>= 2` CLI Threads)**: Before ANY parallel multi-account / multi-CLI sweep, verify **(1) 代码效率**, **(2) 网络流量泄漏**, and **(3) 磁盘空间滥用** (`>= 15 GB` free, `< 92%` used), then run `check-scale-safety` -> `record-scale-audit` -> `check-pre-experiment --require-plan-fidelity` (exact checklist & commands in `references/ops-and-cli-reference.md` §2A).

### 2B. Dynamic Execution / Fix Router & Neon Surgical Harness

| Work Type | Route To | Protocol |
| :--- | :--- | :--- |
| **ALL coding, features, refactors, runners, optimizations, routine debugging, and P0/P1 fixes** | **Neon Harness → Codex `gpt-6.3-astra` (`ultra`, `workspace-write`)** | Neon writes `neon_astra_harness_prompt.md` (spec/P0 IDs, file whitelist, anti-drift ban, exact tests; on retries include 1st-cycle failure post-mortem), dispatches via `loop_controller.py run-codex --sandbox workspace-write --model gpt-6.3-astra --effort ultra` (tag `--fixer codex_astra_ultra`), then verifies `git diff` + tests + clean `read-only` confirmation. |
| **P0 surviving 2 Astra cycles OR 3 Tier-L milestone passes** (`architectural_escalation` / `tier_l_milestone_cap_exceeded`) | **Stage-2 Circuit Breaker → ChatGPT Web `6.3 Astra Pro` / Human** | Stop local Tier-L patching immediately (never loop a 3rd fix cycle or 4th Tier-L pass, even when brand-new P0 IDs replace closed ones); downgrade synthetic disk-tamper/private-key probes to `P2` OR escalate genuine design/math conflicts to `6.3 Astra Pro` (`max`) or human decision. |
| **Roadmap, triage, lightweight docs, paper prose** | **Neon Direct Edit** | Single decision authority & cohesion. |
| **Parallel scouting or multi-hypothesis coding** (default vs. `/swarm` / Codex `0%`) | **Scheme A: Codex `gpt-6.3-astra @ ultra` CLI (default) → `Gemini Carbon (High)` `/swarm` (`<= 3` workers)** | Default: 2–4 parallel Codex `read-only` runs OR 2–3 `workspace-write` runs in isolated `git worktree`s. When user invokes `/swarm` OR Codex pool has `0%` free headroom: use `Gemini Carbon (High)` `/swarm` (`<= 3` workers, `workspace="share"`, `--fixer carbon`, 2-cycle P0 circuit breaker; `references/ops-and-cli-reference.md` §1). |

*(Before fixing any Codex P0, Neon inspects code vs `ROADMAP.md` and the Scientific P0 Threat-Model Boundary first — actively downgrading off-roadmap pedantry and synthetic on-disk JSON tampering / private-key forgery probes to `P2` in `04_triage_decision.md`.)*

### 2C. Experiment Compute Topology & Operational Safety Guards
- **Local Multi-Agent / CLI Sweeps**: Local WSL respecting 25% RAM headroom, `~/.codex-accounts/*` isolated pool, and Scale-Safety Tri-Audit.
- **Standard GPU / CPU Cluster Sweeps**: Dispatch via **`scheduler` MCP** (`submit_task`, `cpu_plan`, `submit_cpu_batch`, `dispatch`, `status`, `doctor`, `task_log`) + WSL `scheduler.py` (`submit-jsonl`, `wait-for`), then sleep at zero LLM turns via background `python3 ~/.claude/skills/scheduler/scheduler.py wait-for --signature "<batch_glob>" --poll 30 --timeout 14400` (full guardrails in `references/ops-and-cli-reference.md` §2B).
- **Five Operational Hard Guards** (`references/ops-and-cli-reference.md` §2C):
  1. **1-Item Canary**: Dry-run 1 item on the real target node/env before overnight/multi-hour runs.
  2. **No External Tool SHA-Pinning**: Seal only the project's own `HEAD`, never external scripts (`loop_controller.py`, router scripts).
  3. **Remote Large Assets & Slurm Hygiene**: Stage `> 1 GB` datasets directly on remote nodes with `.part` resume + stall/reboot watchdog; submit Slurm jobs via standard user `sbatch`/`srun` only.
  4. **Zero-Silent-Retry Accounting**: Never delete failed/pending live LLM receipts to retry off the books.
  5. **Destructive Worktree / Cleanup Guard**: `git status --porcelain` (`dirty == 0`) NEVER proves safety! Always check `git status --ignored -s`, `du -sh` of ignored data/workflow dirs, active locks, and mtime `< 14d` before ANY `git worktree remove` or cleanup, and never leave hours of paid live results exclusively inside disposable `.worktrees/`.

### 2D. Auto Performance Optimization Detour (`>= 20 min` Local Code Test/Op)
If any single **basic local code test/op** (excluding AI/web wait time and planned multi-hour sweeps) takes `>= 20 min` (`1200s`) live or via `--local-test-seconds` on `record-round`, pause feature iteration -> run `cProfile` + `loop_controller.py profile-summary` -> apply equivalence-preserving optimization via `Neon Harness -> Codex gpt-6.3-astra @ ultra` -> verify zero regression -> resume main loop (`max_perf_detour_attempts = 2`; exact commands in `references/ops-and-cli-reference.md` §3).

## 3. True `while`-Loop, Zero-Turn Web Wait & Context Hygiene

- **True `while`-Loop**: Never create a fixed-round `update_steps` list during an active loop; use `update_focus`. While `record-round` returns `should_continue == true` and no genuine human gate fires (`strategic_fork`, `ping_pong`, `direction_refuted`, user-requested reminder, `all_profiles_downgraded`, `waiting_human`, `pause_before_large_experiment`), **never stop to politely ask "Should I continue?"** — immediately run `next-round` and dispatch the next step in the same turn.
- **Auto-Commit & Auto-Push Authorized**: Stage ONLY active-project files (use a dedicated branch if parent repo has unrelated/frozen changes), commit, and push before web handoffs (`auto_push: true`).
- **Zero-Turn-Burn Web Wait**: Use `timeout_sec=2400` on `web_relay_send` / `relay_cli.py send`, then launch ONE background `run_command` (`WaitMsBeforeAsync=5000`, `NotificationTimeoutSeconds=2450`) and **END THE TURN**:
  ```bash
  wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/relay_cli.py" poll <job_id> --wait --exit-on-human'
  ```
- **Web Thread Reuse-First & Pre-Send Decision Gate**: Before EVERY web send, explicitly decide **Reuse vs. New Tab** — **default = REUSE** the conversation's existing healthy canonical alias (`<project>-code-gpt` / `<project>-paper-gemini`) with concise delta updates so `6.3 Astra Pro` / `Neon` does not waste 15–30 min re-reading repo context from zero; NEVER spawn throwaway per-milestone aliases (`...-m1-review-gpt`, `...-b1-b2-review-gpt`). Open a new tab (`new_thread`/`rollover`, stating a 1-line reason) ONLY for: (a) unrelated topic/project, (b) genuine blind/zero-bias audit (independent 3-referee / Kill-Argument), (c) `thread_limit_reached`/downgrade/stall or intentional one-time account shift to a `tui-top`/higher-quota profile (preferring `rollover` on the canonical alias, then reusing that new tab for all subsequent turns), or (d) paradigm pivot where obsolete history would actively mislead.
- **Web-Relay Edge Cases & Rollover**: Handle broken ChatGPT attachments via automatic **backup download link** retry, silent `6.3 Astra Pro` downgrades via cross-profile failover with context carryover, and `thread_limit_reached` via `web_relay_rollover` (`references/ops-and-cli-reference.md` §5).
- **Anti-Image-Upload-Bloat**: Never bulk-`read_file` (`> 3–5`) high-res PNGs in a long-running main Neon thread (delegate bulk visual checks to an isolated short-lived subagent reading 96–110 DPI JPEGs returning plain text only).
- **Codex 3-Account Pool & Supreme Manual Override**: All WSL Codex CLI calls and fresh ChatGPT Web threads/rollovers (`web-md-relay` via local `profile_accounts.json`) obey operator `manual_override.json` (`tui-top` / `pin`) when enrolled in the ChatGPT Web pool, and otherwise automatically pick the enrolled ChatGPT Web account with the **highest remaining free quota** (`quota_cache.json`) — existing bound `/c/...` conversations stay on their owning account, and never hardcode account aliases or build shadow `CODEX_ACCOUNTS_ROOT` pools (`references/ops-and-cli-reference.md` §6).
- **Skill Hot-Update Alert**: Whenever `next-round` injects a `SKILL UPDATED` banner into `00_round_prompt_injection.md`, re-read this `SKILL.md` before executing the round.
