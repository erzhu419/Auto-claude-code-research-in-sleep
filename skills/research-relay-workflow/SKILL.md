---
name: research-relay-workflow
description: >-
  Adaptive Neon-Hub semi-automatic research workflow orchestrated from Antigravity
  (works in BOTH fresh conversations with MCP + /swarm tools AND existing/old
  conversations via CLI fallback). Replaces rigid fixed-waterfall loops with dynamic
  hub-and-spoke routing: Gemini Neon holds the long-context workflow/ROADMAP.md north
  star and dynamically decides BOTH Review Routing (Codex local code/ledger audit vs
  ChatGPT Web 6.2 Astra Pro Max deep analytical review vs both at milestones vs skip) AND
  Execution/Fix Routing (Gemini Carbon /swarm workers for bold builds/exploration vs
  Codex gpt-6.2-sol/astra scoped workspace-write surgical fixes for localized precision
  defects vs Neon direct edits). Supports Code Hub (<project>-code-gpt) and seamless handoff
  to the dedicated paper-writing-relay skill for Paper Loop (<project>-paper-gemini, prose
  by Neon/Gemini Web + read-only truth audit by Codex), true while-loop execution (no
  fixed-round checklists), and verifiable Dual-Model Convergence tracking.
---

# Adaptive Neon-Hub Research Workflow (Code Hub & Paper Loop)

## 0. Zero-Friction "Foolproof" Startup & Smart Entry-Point Auto-Detection

Users may invoke this skill at **any point** in an ongoing project or conversation (after brainstorming a plan, right after a big code refactor + experiment run finishes, right after a web review comes back, or from scratch). **NEVER stop to interrogate the user with a multi-question setup wizard when the context already tells you what to do!**

### Step 0A — Silent Context & Binding Scan (Do This First, Zero Questions)
Before taking action, Neon inspects (1) the current conversation history, (2) workspace files — including **early origin/thought docs** (`initial thought/`, `markdown/`, `md/`, `*roadmap*`, `*answer*`, `Gemini.md`, `Claude.md`, even if oldest by timestamp, so original first-principles insights are preserved in `workflow/ROADMAP.md`!) — plus recent `git status` & `git log` / experiment logs, and (3) `web_relay_status` existing bindings:
- **Auto-infer defaults silently**:
  - Stage: `paper` only if the task is manuscript writing/revision; otherwise `code`.
  - Existing web thread: If `web_relay_status` already has a bound ChatGPT `6.2 Astra Pro` thread matching this project/conversation (e.g., `<project>-code-gpt` or an existing project alias), **reuse that alias automatically** rather than creating a stray duplicate (with automatic rollover / cross-profile failover if needed).
  - Auto-initialize `workflow/ROADMAP.md` and `loop_controller.py configure` silently using smart defaults (`Carbon` + `Neon` + `Codex` + `6.2 Astra Pro max`, `max_rounds=8`, `remind_after_rounds=4`) distilled from the existing plan/chat — **do NOT pause for a wizard** unless the workspace is completely blank and the user's goal is genuinely unspecified.

### Step 0B — Auto-Detect Current Entry Phase & Jump Straight Into Step 1
Announce in **1–2 concise lines** what starting phase you detected and what Step 1 you are launching, then **execute immediately**:

| Detected Starting State (from chat + repo + logs) | Immediate First Action (Skip Earlier Steps!) |
| :--- | :--- |
| **`PLAN_READY`** — Concrete plan/architecture already exists in chat or docs (especially if already refined with GPT-6.2 Astra Pro Web, e.g., ready to code) | Sync `workflow/ROADMAP.md` from the plan -> **IMMEDIATELY dispatch coding + tests via `/swarm` to Gemini Carbon** -> once built & tested, route post-build review (default: **GPT-6.2 Astra Pro Web** to evaluate construction quality, test results, and next-step adjustments; use Codex only if targeted local bug/leakage forensics are needed). |
| **`RESULTS_READY`** — Significant code changes (e.g., multi-thousand-line refactor/implementation) and/or experiment runs just finished and logs/results are ready to evaluate | **Do NOT re-code and do NOT dump overall result interpretation onto Codex.** Immediately distill change summary + experiment results/logs + public repo URL (minimal 1–3 key files) and **send straight to GPT-6.2 Astra Pro Web** (reusing existing project thread if bound) to judge whether the changes make sense, what the results prove/expose, and what to adjust next -> then Neon triages and routes fixes. |
| **`REVIEW_RETURNED`** — A fresh GPT-6.2 Astra Pro Web or Codex review is already on disk / in chat | Jump straight to **Neon Triage** (cross-checking web claims against local code, filtering Codex pedantry) -> immediately dispatch accepted fixes via Decision 2B (Carbon `/swarm` for architectural/feature work vs Codex `workspace-write` for localized surgical precision defects). |
| **`PAPER_DRAFT_READY`** — Code stage signed off (`code_stage_complete`) or manuscript/section draft ready for writing/polish | **Hand off to `paper-writing-relay`** (`SKILL.md` in global skills): uses `<project>-paper-gemini` (`Neon` max) + Antigravity Neon for prose/cohesion/de-AI/PDF visuals, Codex strictly `read-only` for zero-context numeric/citation/repro truth audits (never prose edits), and optional ChatGPT `6.2 Astra Pro` Kill-Argument on Tier-S submissions. |
| **`PAPER_ESCALATED_EXPERIMENT`** — `loop_state_paper.json` is paused on `strategic_fork` because a paper-stage supplementary experiment underperformed and needs method/code iteration | **Resume Code Hub (`loop_state_code.json`)** targeting the exact failed gap/experiment -> run Carbon `/swarm` + `scheduler`/local sweeps + Codex/GPT-6.2 Astra Pro audit until `code_stage_complete` -> immediately hand back to `paper-writing-relay` (`loop_controller.py resume --loop-type paper`). |
| **`GREENFIELD`** — Brand-new project with no plan, no code, and ambiguous goal | Ask at most 2 concise clarifying questions, then align `workflow/ROADMAP.md` and start. |

## 1. Hub-and-Spoke Architecture (Empirical Model Strengths & Guardrails)

Instead of a rigid mechanical 3-tier waterfall, **Gemini Neon** acts as the single long-context north-star hub and routes each **Review** and **Execution/Fix** step to whichever model fits the task best:

1. **Gemini Neon (Main Brain / Swarm Coordinator — Always in Charge)**:
   - **Strengths**: Very long context keeps the full `workflow/ROADMAP.md` thesis intact; optimistic, constructive, breakthrough-oriented even when instructions are sparse; strong at synthesis, architecture, paper cohesion, and resolving conflicting critiques.
   - **Blind spot**: Big-picture sweeps can overlook subtle implementation details or allow accidental shortcuts/cheating.
   - **Authority**: Sole owner of `workflow/ROADMAP.md`, final triage decisions, and dynamic routing. Never surrender research direction to GPT.
2. **Gemini Carbon (`/swarm` Workers — Bold Builder & Deep Explorer, Code Hub)**:
   - **Strengths**: Same long-context north-star retention and breakthrough drive; builds multi-module features, refactors, deep repo/literature exploration, and parallel experiments without getting paralyzed by local pedantry.
   - **Blind spot**: Same detail-slip and accidental eval/data-cheating risk -> Neon routes Carbon's output to Codex or `6.2 Astra Pro` when rigor verification is needed.
3. **Codex Local (`gpt-6.2-sol` / `gpt-6.2-astra` via unified 3-account pool — Precision Scalpel & Ground-Truth Auditor, Code Hub ONLY)**:
   - **Strengths**: Direct access to full local WSL repo, test runners, and data/metric ledgers; meticulous on numerical accuracy, math/stat alignment, edge cases, data/eval leakage, and strict unit tests.
   - **Blind spots & Anti-Drift Guard**: Easily gets **trapped by self-imposed local thresholds / alignment pedantry** and **drifts off the main research roadmap** over time if given autonomy.
   - **Rule**: NEVER let Codex own research strategy or open-ended multi-step plans. Use it strictly as a targeted `read-only` local fact-checker OR a tightly scoped `workspace-write` surgical fixer under Neon's explicit contract.
4. **ChatGPT Web `6.2 Astra Pro` Max (via `web-md-relay` — Heavyweight Strategic & Deep Code Analyst)**:
   - **Strengths**: Markedly stronger analytical depth than Codex even on hard code architecture, algorithms, math proofs, experimental validity, and reviewer-fatal flaws.
   - **Blind spots & Grounding Guard**: Slow (5–25 min), **strongly tends to be overly conservative** (treats short-term or local drawbacks as fatal blockers and prefers shrinking ambition), and lacks full local repo/files so critiques can occasionally be partial or misread local implementation details.
   - **Rule**: Send minimal high-signal self-contained packages (public repo URL + 1–3 key docs + crisp factual boundaries). Treat `6.2 Astra Pro` as a worst-case adversarial advisor — when `6.2 Astra Pro` replies, Neon ALWAYS cross-checks web claims against local code reality and retains final decision authority (overruling over-conservative scope cuts with written rationale when justified).
5. **Paper Loop Handoff (`paper` stage — Delegate to `paper-writing-relay`)**:
   - Once Code Hub reaches `code_stage_complete` (or the user asks to write/polish a paper/thesis), load and run the dedicated **`paper-writing-relay`** skill: Neon owns all prose & cross-section cohesion ("不拧巴/牵一发动全身"), Gemini Web `Neon` Max (`<project>-paper-gemini`) audits narrative/3-referee panel/de-AI/rendered PDF visuals, Codex (`read-only` ONLY, never prose edits) audits raw-ledger numbers & 3-layer DBLP citations, and ChatGPT `6.2 Astra Pro` runs optional Tier-S Kill-Argument stress-tests.

## 2. Neon's Two Dynamic Routing Decisions (Core Operating Loop)

Do **NOT** mechanically force every minor iteration through `Carbon -> Codex -> Web Pro`. At every step in Code Hub, **Neon** makes two explicit routing decisions:

### 2A. Dynamic Review Router (审阅环节 — Who Reviews This Change?)

| Situation / Dominant Risk | Neon Routes Review To | Mandatory Guardrail |
| :--- | :--- | :--- |
| **Evaluating overall construction quality, large multi-thousand-line changes, test/experiment results & logs, "what do these results mean & should we adjust the next step?"**, OR deep algorithmic/theoretical/architectural/reviewer-fatal critique | **ChatGPT Web `6.2 Astra Pro` Max** (`web-md-relay`, reuse bound project thread if present, else `<project>-code-gpt`) — **DEFAULT for milestone/result evaluation** | First `commit` + `push` scoped changes (`auto_push: true`), then send **repo URL + branch + pushed `commit SHA` + changed-file summary + 1–3 key result/log/handoff files** so `6.2 Astra Pro` can audit the actual implemented code against the plan and results (not just plans!). Save full Markdown reply + auto-download & auto-extract all `.zip` attachments; **Neon verifies web claims against local code** to filter partial views. |
| **Targeted local forensic audit**: checking specific modules for silent cheating, data/eval leakage, metric-ledger mismatch, or subtle local edge-case bugs where Web `6.2 Astra Pro` cannot inspect every local file | **Codex (`read-only`)** (`gpt-6.2-sol` / `astra`, auto-routed across `~/.codex-accounts/*`) | Scope prompt strictly to concrete code/data facts (NEVER ask Codex to judge big-picture strategy or interpret overall experimental direction). **Neon explicitly vetoes Codex's self-invented local thresholds or off-roadmap demands.** |
| **Major milestone / pre-submission / pre-confirmation gate** | **Sequential Both**: Codex targeted local fact-check (`read-only`) -> `6.2 Astra Pro` deep review | Mandatory before any frozen confirmation matrix, large paid sweep, or final code sign-off so `6.2 Astra Pro` audits clean, verified code & ledgers instead of local noise. **Fix-All-P0-First Gate (先改好所有已知 P0 再送三审/二审)**: Whenever any self-discovered or Codex `P0` is open (`P0 > 0`), actively fix all P0s first (**Carbon `/swarm` up to 2 attempts → if still unresolved after 2 Carbon tries, immediately escalate via Neon Harness to Codex `gpt-6.2-astra @ ultra`**), re-verify to `P0 = 0` (`loop_controller.py check-three-referee` exits `0`), then immediately send to Tier-2 `6.2 Astra Pro` / 3-Referee Panel (only exception: Stage-2 `architectural_escalation` after Carbon + 2× Astra cap). |
| Tiny mechanical edit **STRICTLY `< 150` changed code lines** with **ZERO changes** to core algorithm, theory, objective, data splits, metrics, or experiment runners, already proven by deterministic tests | **Skip external review** | **Hard Anti-Skip Cap**: NEVER skip external review when changed code lines are `>= 300` (or `>= 150` touching core/runner/eval files), even if unit tests pass `100%`. |

#### Mandatory Pre-Live-Experiment & Post-Build Audit Gate (硬红线 — NEVER Bypass!)
1. **Plan Review ≠ Post-Build Code Review**: A prior ChatGPT `6.2 Astra Pro` / Codex review of a *design blueprint or roadmap* (before code was written) **NEVER** waives post-build audit once the implementation is written!
2. **Never Self-Write → Self-Test → Immediately Burn Paid/Large Live Experiments**:
   - Passing unit tests (`pytest` 100% green) is **necessary, NEVER sufficient** to launch paid live LLM / multi-CLI / multi-hour GPU experiments on newly implemented code (`>= 300` lines, or `>= 150` lines touching core/runner/eval modules).
   - **Before launching a small live `pilot`** on a new build: commit & push the build first, run at least **one post-build external audit** (`Codex read-only` forensic code/leakage check OR `ChatGPT Web 6.2 Astra Pro` review on the pushed `HEAD` commit), and record it via `loop_controller.py record-round`.
   - **Before launching ANY frozen `confirmation` matrix or `large_sweep`**: MUST complete **BOTH** post-build `Codex read-only` (`tier1_verdict`) AND `ChatGPT Web 6.2 Astra Pro` (`tier2_verdict`) audits on the clean, frozen `HEAD` commit (covering both the built code AND pilot telemetry/results).
   - **NEVER schedule multi-stage review deferral** in a plan/ruling (e.g., NEVER write *"Build -> Pilot -> Large Confirmation -> Review only at the end"*).
3. **Mandatory Programmatic Gate Check (`loop_controller.py`)**:
   - NEVER replace `workflow/loop_state_code.json` with a hand-written stub JSON — always manage it via `loop_controller.py configure / next-round / record-round`.
   - Right BEFORE launching any paid/large live experiment (`pilot`, `confirmation`, or `large_sweep`), run the fail-closed code gate and proceed **ONLY on exit `0` (`allowed: true`)**:
     ```bash
     wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/loop_controller.py" check-pre-experiment "<wsl_project_root>" --experiment-tier <pilot|confirmation|large_sweep> [--accounts <A> --cli-threads <T> --estimated-runs <N> --per-run-disk-mb <MB>]'
     ```
4. **Mandatory Multi-Account (`> 1`) / Multi-CLI-Thread (`>= 2`) Scale-Safety Tri-Audit (硬红线 — Before Launching ANY Large Parallel CLI Task)**:
   - **Trigger**: Whenever a task uses **`> 1` account OR `>= 2` concurrent CLI threads** (e.g., multi-account Codex CLI sweeps, parallel CLI benchmarks, multi-worker LLM/agent runs).
   - **MUST inspect & verify ALL THREE dimensions BEFORE launching** (and fix any defect on committed `HEAD` first):
     1. **代码效率 (Code Efficiency)**: Inspect hot loops (`cProfile` + `profile-summary` on a 1–2 run slice), eliminate O(N²) scans / redundant `deepcopy` / repeated file re-parsing, enforce `timeout=` on every subprocess/CLI call, verify idempotent checkpoint/resume skip so reruns never re-burn finished runs, and project total wall-clock (`runs × sec_per_run / workers`).
     2. **网络流量泄漏 (Network / Proxy Traffic Leakage)**: Audit per-call prompt/context size (no raw log dumps, no binary/base64/image bloat, no unbounded multi-turn history snowballing), enforce explicit `timeout=` + strict `max_retries` + exponential backoff + circuit breaker on 429/5xx (no retry storms burning proxy GB across accounts), ban per-worker `pip install`/`git clone`/remote dataset fetches inside loops (cache once upfront), and estimate total network MB across `runs × turns`.
     3. **磁盘空间滥用 (Disk Space Abuse)**: Check live free space (`df -h` on workspace, `/tmp`, `$HOME` — hard floor `>= 15 GB` free, `< 92%` used, and projected `N_runs × per_run_MB <= 50%` of free disk), ban per-run full repo/dataset/venv `copytree` duplication (use symlinks / shared read-only inputs), bound per-run log/trace/checkpoint sizes (compress or prune raw dumps; never write tens of MB of verbose traces per run across hundreds of runs), and clean stale tmp/prof/orphan worktrees before launch.
   - **Programmatic Enforcement (`loop_controller.py`)**:
     ```bash
     # 1) Run live disk + static risk scan (efficiency / network_leak / disk_abuse)
     wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/loop_controller.py" check-scale-safety "<wsl_project_root>" --accounts <A> --cli-threads <T> --estimated-runs <N> --per-run-disk-mb <MB>'
     # 2) After verifying/fixing all 3 dimensions on clean committed HEAD, record HEAD-bound attestation
     wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/loop_controller.py" record-scale-audit "<wsl_project_root>" --accounts <A> --cli-threads <T> --efficiency-ok --network-ok --disk-ok --projected-disk-gb <GB> --projected-net-mb <MB> --estimated-runs <N> --notes "..."'
     # 3) Pass fail-closed combined pre-experiment gate (blocks automatically if HEAD changes or disk is low!)
     wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/loop_controller.py" check-pre-experiment "<wsl_project_root>" --experiment-tier <pilot|confirmation|large_sweep> --accounts <A> --cli-threads <T> --estimated-runs <N> --per-run-disk-mb <MB>'
     ```

### 2B. Dynamic Execution / Fix Router (修改环节 — Who Implements or Fixes?)

| Nature of Work / Review Findings | Neon Routes Execution To | Dispatch Protocol & Guardrail |
| :--- | :--- | :--- |
| **New research directions, architectural changes, multi-module features, deep codebase/literature exploration, bounded parallel experiments** | **Gemini Carbon via `/swarm`** | See Swarm Dispatch Protocol below. Keeps long-context north-star momentum without stalling on micro-gates. |
| **Localized, surgical precision defects found in review** (numerical stability, strict math/stat alignment, fixing data/eval leakage, subtle boundary bugs, strict regression-test hardening) | **Codex (`workspace-write`)** (`gpt-6.2-sol` / `gpt-6.2-astra`, unified 3-account pool) | **Mandatory Surgical Fix Contract**: Neon owns the plan & harness. Prompt MUST specify (1) exact approved defect IDs & allowed file scope ONLY, (2) hard ban on changing core research thesis/architecture or adding unapproved thresholds, (3) required test command + diff report back to Neon. Neon verifies diff & tests against `ROADMAP.md`. |
| **Stuck / Same-Class / Cyclic P0 surviving > 2 Carbon fix attempts** (or `loop_controller.py` sets `p0_escalation.stage == "codex_astra_ultra"`, Code Hub ONLY) | **Neon Harness → Codex `gpt-6.2-astra` (`ultra`, `workspace-write`)** | **Anti-Stuck P0 Escalation Stage 1 (防循环卡死)**: Stop re-dispatching Carbon! Stay on Astra until P0 clears (do NOT switch back to Carbon mid-P0); max 2 Astra cycles. |
| **P0 STILL unresolved after 2 Astra (`ultra`) cycles** (`p0_escalation.stage == "architectural_escalation"`, auto `strategic_fork` pause) | **ChatGPT Web `6.2 Astra Pro` Architectural Diagnosis / Human Decision** | **Anti-Stuck P0 Circuit Breaker Stage 2**: Stop brute-force patching (neither Carbon nor Astra); diagnose underlying design/math conflict with `6.2 Astra Pro` or pause for human decision. |
| **Roadmap updates, triage/tie-break decisions, lightweight edits, handoff briefs, paper-wide prose edits** | **Neon Direct Edit** | Maintains narrative cohesion and single decision authority. |

#### Anti-Stuck P0 Escalation Ladder & Anti-Codex-Pedantry Protocol (Code Hub ONLY — NEVER Paper Loop)
To prevent infinite `Codex read-only -> Carbon fix -> Codex re-audit -> P0 again` loops:
1. **Step 1 — Filter False-P0 / Moving-Goalpost Pedantry First (Neon Authority)**:
   - Whenever `Codex read-only` re-audits a fix and raises a new or recurring P0, **Neon FIRST inspects primary code & tests against `workflow/ROADMAP.md`**.
   - If Codex is inventing off-roadmap micro-thresholds or moving the goalposts on a minor edge case, **Neon explicitly overrules/downgrades it to P2** with written rationale in `04_triage_decision.md` rather than looping forever.
2. **Step 2 — Stage-1 Escalation After 2 Failed Carbon P0 Attempts (`Neon Harness -> Codex gpt-6.2-astra @ ultra`)**:
   - If a **genuine P0** (same P0 ID, same bug class/module family, cyclic reopen after prior resolution, OR `>= 3` consecutive audit rounds with `P0 > 0` — i.e., **> 2 Carbon repair attempts** failed to clear P0s, tracked both in-session AND automatically flagged by `loop_controller.py record-round` / `status` via `p0_escalation.stage == "codex_astra_ultra"`):
     - **STOP sending a 3rd Carbon attempt on that P0!** Stay on Astra until P0 clears (do NOT flip back to Carbon while the P0 remains open; pass `--fixer codex_astra_ultra` on `record-round`).
     - **Neon STILL owns the full plan, architectural spec, and harness** — NEVER surrender research strategy or open-ended refactoring to Astra!
     - Neon writes a crisp **Surgical Harness Prompt** (`neon_astra_harness_prompt.md`) specifying:
       1. Exact stuck/cyclic P0 IDs, failing assertions/reproduction commands, and root-cause hypothesis;
       2. Concise post-mortem of what Carbon already tried in prior attempts and why it failed or broke another invariant (so Astra does NOT repeat the same cycle);
       3. Neon's approved fix architecture & strict allowed file whitelist;
       4. Hard ban on modifying `workflow/ROADMAP.md` core thesis, deleting tests/features, or adding unapproved thresholds;
       5. Exact verification & full-regression command(s) Astra must pass before returning diff + proof to Neon.
     - Dispatch **`gpt-6.2-astra` at `ultra` effort (`workspace-write`)** via the unified isolated Codex pool:
       ```bash
       wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/loop_controller.py" run-codex "<wsl_project_root>" --loop-type code --sandbox workspace-write --model gpt-6.2-astra --effort ultra --prompt-file "<neon_astra_harness_prompt.md>" -o "<codex_astra_fix_report.md>"'
       ```
     - After Astra finishes, **Neon independently verifies `git diff`, `ROADMAP.md` compliance, and full tests**, then runs a clean `read-only` confirmation pass (separate from Astra's write session) before proceeding to `6.2 Astra Pro` / `check-pre-experiment`.
3. **Step 3 — Stage-2 Circuit Breaker After 2 Failed Astra P0 Attempts (`Auto strategic_fork -> ChatGPT Web 6.2 Astra Pro / Human`)**:
   - If even **`Neon Harness + Codex gpt-6.2-astra (ultra)`** fails **2 consecutive repair cycles** to clear the P0 (`loop_controller.py` automatically transitions to `p0_escalation.stage == "architectural_escalation"` and **auto-pauses the loop with `strategic_fork`**):
     - **STOP brute-force patching completely** (do NOT loop Astra a 3rd time and do NOT fall back to Carbon!).
     - This signals an underlying mathematical/architectural contradiction or an irreconcilable reviewer dispute. Neon packages a concise conflict brief (what Carbon & Astra already tried + `workflow/ROADMAP.md` north star) and escalates to **ChatGPT Web `6.2 Astra Pro`** for architectural consultation OR pauses to ask the user for a strategic decision.
   - Once P0s clear to `0`, escalation resets automatically to `normal` (Carbon `/swarm` resumes for new features).

### Swarm Dispatch Protocol (Neon Coordinator -> Carbon Workers)

When Neon dispatches bold implementation, deep exploration, or parallel experiments to **Carbon**:
1. **Strict Gemini-Only Model Policy (ZERO Claude / Anthropic)**:
   - Run `swarm(action="models", all=true)` once to resolve the exact **Gemini Carbon** model identifier accepted by `swarm` (e.g., `Gemini 4 Carbon (High)`).
   - **NEVER spawn or `swarm(action="model")` switch ANY worker to Claude (`Claude Opus`, `Claude Sonnet`, or any Anthropic model)** — not even during `429` / quota fallback! On quota/capacity issues, stay strictly inside the **Gemini** family (`Gemini 4 Carbon (High)` ↔ `Gemini 4 Neon`).
2. Name the swarm via `swarm(action="title", title="<project> Research Hub")` (and load `swarm_pane` if inside an active `/swarm` session).
3. Spawn Carbon worker(s) via `swarm(action="add", name="carbon-<task>", model="<Carbon>", workspace="inherit" | "share", brief="...")`:
   - Use `workspace="inherit"` for read-only deep investigation or a single writer;
   - Use `workspace="share"` when running multiple Carbon workers editing/building in parallel (**ALWAYS land/merge `share` commits back into the main workspace BEFORE calling `swarm(action="kill", ...)`**).
4. **Mandatory Worker Anti-Hang Brief Contract**: Because workers start fresh with zero parent chat history, every `brief` MUST include:
   - Exact absolute paths (`workflow/ROADMAP.md`, `04_triage_decision.md`, saved web review `.md`, downloaded/extracted attachment files, Codex audit `.md`), owned scope, and verifiable definition of done;
   - **Command Timeout Guard**: MUST pass `NotificationTimeoutSeconds=180`–`300` on every non-trivial `run_command` (NEVER launch unguarded scripts that can hang silently for 30+ min);
   - **Progress Heartbeat & Fast-Fail**: Post a 1-line `@coordinator [progress] ...` update on the board whenever work exceeds ~5 minutes or hits a milestone; report errors / `429` / unexpected slowness immediately instead of spinning silently.
5. **Mandatory 5-Min Coordinator Watchdog & Escalation Ladder (NEVER Sleep Unsupervised!)**:
   - Reactive wakeup alone does NOT fire if a worker hangs on an unguarded shell command, freezes on a `429`/error, or forgets to `@coordinator`.
   - Therefore, whenever **ANY** `/swarm` worker or `invoke_subagent` is active (`working`), BEFORE ending your turn you **MUST** arm a 5-minute watchdog:
     ```
     schedule(DurationSeconds=300, TimerCondition="any", Prompt="[5-min Watchdog] Check swarm(action='status') / manage_subagents, read_board, active WSL procs/git diff, and subagent_watchdog.py; intervene on stalls/errors/429 or re-arm 5-min watchdog.")
     ```
     (`TimerCondition="any"` auto-cancels the timer at **ZERO wasted turns** whenever a worker reports early, while capping silent stall detection at **≤ 5 minutes** even across context compactions.)
   - **Watchdog Inspection & Intervention Ladder (on every 5-min wakeup)**:
     - **T+5m (1st silent tick)**: Do NOT blindly re-sleep just because status says `working`! Run `swarm(action="status")` (or `manage_subagents(action="list")`) + `read_board` + a 1-second health check (`python3 ~/.aris/relay-dir/subagent_watchdog.py --stale-min 5 --alerts-only` and/or workspace `git status` + WSL `ps`):
       - If any worker shows `ERROR_OR_429`, `HUNG_TASK`, `stopped`, or `CLAUDE_MODEL_VIOLATION` → **intervene immediately** (kill hung child process, switch model strictly within Gemini via `swarm(action="model")`, nudge on board, or `kill` + respawn cleanly).
       - If genuinely progressing (files/logs/CPU advancing normally) → quietly re-arm the next 5-min `schedule(DurationSeconds=300, TimerCondition="any", ...)`.
     - **T+10m (2nd consecutive silent tick with zero progress)**: Immediately `@mention` the worker demanding live status/blockers AND inspect its running WSL processes & `transcript.jsonl` tail; terminate any runaway/wedged shell command or `kill` + respawn a fresh worker if wedged.
   - **Scope Boundary & No `swarm_wait` Trap**: Do NOT arm 5-min watchdogs when waiting ONLY on a 40-min web relay (`relay_cli.py poll --wait`), a local Codex `run_command`, or a remote `scheduler wait-for` batch with **0 active `/swarm` or `invoke_subagent` workers** — and **NEVER call `swarm_wait` while waiting ONLY on a background `run_command`** (simply end your turn with no tool calls so the background task completion notification wakes you cleanly!).
6. Once workers complete, verify diffs/tests directly, then apply Decision 2A (Review Router).

### 2C. Large-Scale Experiment Execution Router (Remote `scheduler` vs Local Multi-Worker)

Distinguish compute topology explicitly before launching any large experiment or multi-seed sweep:

| Experiment Workload | Execution Route | Key Guardrails |
| :--- | :--- | :--- |
| **Local Multi-Agent / CLI Sweeps** (e.g., running parallel local Codex CLI workers, or local-only simulator dependencies) | **Local WSL Execution** (respecting 25% WSL RAM headroom + `~/.codex-accounts/*` isolated pool & 180s quiet-window stickiness) | **Mandatory Scale-Safety Tri-Audit (`> 1` account or `>= 2` CLI threads)**: BEFORE launch, pass `check-scale-safety` + `record-scale-audit` + `check-pre-experiment --accounts <A> --cli-threads <T>` checking **(1) code efficiency**, **(2) network/proxy traffic leakage**, and **(3) disk space abuse**. Bound concurrency to local RAM/CPU budget; log progress & frozen raw ledgers; never bypass the isolated Codex pool. |
| **All Standard GPU / CPU Server Experiments** (training, multi-seed ablations, large sweeps, checkpoint evals on configured remote GPU/CPU clusters) | **`scheduler` (`scheduleurm`, optional if installed)**: use **`scheduler` MCP tools** in fresh conversations (`submit_task`, `cpu_plan`, `submit_cpu_batch`, `dispatch`, `status`, `doctor`, `show_task`, `cancel_task`, `cancel_tasks`, `history`, `task_log`) + **WSL `scheduler.py` CLI** for older chats & MCP-uncovered subcommands (`wait-for`, `submit-jsonl`, `why`, `results`, `profile-local`, `edit`, `priority`, `release-node`); otherwise run locally with bounded concurrency | **1. POSIX paths ONLY**: convert `\\wsl.localhost\<distro>\home\...` -> `/home/...` for `cwd`, `ckpt_dir`, `result_dir`, `local_result_dir`, `wait_for_files`, `test_log`.<br>**2. Pre-flight**: check `~/.claude/scheduler/HEAL_NEEDS_CLAUDE.md`, `HEAL_NEEDS_USER.md`, pending `escalations.jsonl`, and run `doctor` (`doctor --fix` if safe queued-only fixes exist) before write-side submits.<br>**3. Checkpoint + Progress + Pullback**: wire full-state resume (`--ckpt-dir` + `--resume-flag`, never bypass real training with `--allow-no-resume`), ensure `tqdm` or `SCHEDULEURM_PROGRESS` logging, pass `--test-log` / `--test-peak-*` when preflighted, and set `--result-dir` (opt `--local-result-dir`) for automatic rsync pullback.<br>**4. Placement & Safety**: default `--preferred-node` (soft pin) over `--require-node`; NEVER target monitoring-only Windows nodes; NEVER `--force cancel` a running resumable task without explicit user approval; use `cpu_plan` + `submit_cpu_batch` (`item_multiplier`) for Linux CPU sweeps and `submit-jsonl` for 20+ task sweeps under one lock.<br>**5. Huge `queue.json` Guard**: NEVER call unfiltered `queue_dump()` (can exceed 250 MB and blow context); use `status`, `show_task`, `why`, `results`, `task_log`, or `history(signature=...)` instead (run `scheduler.py compact` periodically if `queue.json` grows huge). |

**Zero-Turn-Burn Background Wait for `scheduler` Batches**:
Right after submitting a batch (`submit_task` / `submit_cpu_batch` / `submit-jsonl`) + calling `dispatch`, launch **ONE** background `run_command` (`WaitMsBeforeAsync=5000`, `NotificationTimeoutSeconds=14400`) and **END THE TURN (call no more tools)**:
```bash
wsl -- bash -lc 'python3 ~/.claude/skills/scheduler/scheduler.py wait-for --signature "<batch_glob>" --poll 30 --timeout 14400'
```
Antigravity sleeps at **ZERO LLM turns** and wakes automatically when all tasks finish (`exit 0` = all terminal, `1` = timeout, `2` = no match), verifies auto-pulled `--result-dir` artifacts, and continues straight to Decision 2A (Review Router)!

### 2D. Auto Performance Optimization Detour (`>= 20 min` Local Code Test/Op -> Temporary `cProfile` -> Optimize -> Resume Main Loop)

Codebases frequently accumulate silent efficiency debt across iterative research rounds (O(N²) loops, repeated recomputation/missing caches, excessive `deepcopy`/serialization, unvectorized Python inner loops, lock/I/O thrashing). To prevent basic iteration from grinding to a halt:

- **Strict Timing Scope (WHAT COUNTS vs WHAT DOES NOT)**:
  - **COUNTS**: Wall-clock runtime of a **single basic local code test, smoke suite, or core local operation** (e.g., `pytest`, single-seed smoke check, local simulator/evaluator step).
  - **EXCLUDED**: AI coding/thinking time, Codex CLI audit time, ChatGPT/Gemini Web review wait time, or explicitly planned multi-hour full confirmation sweeps / remote GPU training runs.
- **Dual Trigger (Live In-Round + Programmatic `loop_controller.py`)**:
  - **Live In-Round Trigger**: If ANY basic local code test/op takes **`>= 20 minutes` (`1200s`)** wall-clock during a round, **immediately pause feature/fix iteration and insert a Temporary Performance Detour** before continuing.
  - **Programmatic Cross-Round Tracking**: Log `--local-test-seconds <sec>` (and optional `--local-test-cmd "<cmd>"`) on `loop_controller.py record-round` (Code Loop only; Paper Loop excluded). Crossing `>= 1200s` (configurable via `--perf-detour-threshold-seconds`) automatically triggers `perf_detour.stage == "perf_detour_required"` and injects the `## 0.6` detour banner + ready-to-run `cProfile` command into `00_round_prompt_injection.md` (with early bloat warning at `>= 600s` & `>= 3x` baseline).
- **5-Step Temporary Detour Protocol (Interrupt -> Optimize -> Resume Original Loop)**:
  1. **Insert `cProfile`**: Profile the slow local test/op (or a representative bounded slice if full run > 20 min) into the active batch dir and extract Top-30 `cumtime` + `tottime` hotspots:
     ```bash
     wsl -- bash -lc 'python3 -m cProfile -o "<batch_dir>/perf_profile.prof" <slow_local_cmd> && python3 "$HOME/.aris/relay-dir/loop_controller.py" profile-summary "<batch_dir>/perf_profile.prof" --top 30 --callers -o "<batch_dir>/perf_cprofile_top.txt"'
     ```
     If wall-clock >> CPU `tottime`, also inspect blocking I/O, disk/IPC, lock contention, subprocess spawn overhead, or GPU sync waits (`py-spy` / `perf` / `torch.profiler` for non-Python hotspots).
  2. **Analyze Hotspots (Neon)**: Inspect `perf_cprofile_top.txt` (`cumtime`, `tottime`, `ncalls`, callers) to isolate the top 1–3 structural bottlenecks rather than guessing.
  3. **Equivalence-Preserving Optimization**: Fix bottlenecks via Neon direct edit, Carbon `/swarm`, or `Neon Harness -> Codex gpt-6.2-astra @ ultra` (for deep numerical/algorithmic bottlenecks). **STRICT SCIENTIFIC INTEGRITY BAN**: NEVER "speed up" by deleting tests, shrinking coverage/seeds/horizons without approval, relaxing numerical tolerances, or short-circuiting real computation!
  4. **Verify Equivalence & Record Speedup**: Re-run the exact same timed local test + full regression suite; confirm 0 behavioral/numerical regressions and record `--perf-detour-applied --perf-before-seconds <old> --local-test-seconds <new> --perf-profile-file "<batch_dir>/perf_cprofile_top.txt"` on `record-round`.
  5. **Resume Original Loop**: Once runtime drops back under threshold, immediately resume the interrupted main research/code loop step along `workflow/ROADMAP.md` with zero drift.
- **Anti-Loop Cap (`max_perf_detour_attempts = 2`)**: If **2 consecutive** optimization detours still leave runtime `>= 1200s` (`perf_detour.stage == "perf_escalation"`), STOP repeating trivial `cProfile` loops — escalate to algorithmic/vectorization/Cython-Numba redesign (`Neon Harness -> Codex gpt-6.2-astra @ ultra`), offload to remote `scheduler` GPU/CPU cluster, OR if profiling proves remaining cost is mathematically irreducible at current scale, document it with `--perf-irreducible-reason "..."` (or raise `--perf-detour-threshold-seconds`) and resume the main loop.

## 3. True `while`-Loop Orchestration, Zero-Turn Web Wait & Anti-Interrupt Rules

A research campaign is a self-propelled **`while should_continue:` loop**, NOT a fixed linear todo list:
- **NEVER** create a hardcoded fixed-round `update_steps` checklist (e.g. "Step 1: Round 1, Step 2: Round 2, Step 3: Done") while an active loop is running.
- Use `update_focus` to reflect the live active step (e.g. `"Carbon swarm implementing ablation"`, `"Codex surgical fix for leakage bug"`, `"Waiting for ChatGPT 6.2 Astra Pro review"`).
- **Auto-Commit & Auto-Push Authorized by Default**: The user has explicitly pre-authorized automatic `git commit` & `git push` before web review handoffs (`auto_push: true`). Stage ONLY scoped changes for the active project (NEVER commit secrets, giant binary dumps, or frozen unrelated directories such as Paper 1). If the parent repo's current branch holds unrelated or frozen uncommitted changes, create/use a dedicated branch in the same repo (e.g., `paper2/<subproject>` or `auto/<project>`), `git add` ONLY the active subproject paths, `commit`, and `push -u origin <branch>` — never skip pushing just because unrelated parent-repo files are dirty.
- **Zero-Turn-Burn Wait for ChatGPT `6.2 Astra Pro` / Gemini Web (CRITICAL)**: Always use `timeout_sec=2400` (40 min, relay default) on `web_relay_send` / `relay_cli.py send`, and NEVER spin `web_relay_poll(wait_seconds=20)` 60+ times in a loop during a 20–35+ min Pro run (wastes context/turns and risks turn-limit stops!). Right after `web_relay_send` returns `job_id`, launch **ONE** background `run_command` (`WaitMsBeforeAsync=5000`, `NotificationTimeoutSeconds=2450`) and **END THE TURN (call no more tools)**:
  ```bash
  wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/relay_cli.py" poll <job_id> --wait --exit-on-human'
  ```
  Antigravity sleeps at **ZERO LLM turns** and automatically wakes Neon when `done` (exit 0) or `waiting_human` (exit 2)!
- **Anti-Polite-Stop Rule (Keep Self-Propelled!)**: After `loop_controller.py record-round` returns `should_continue == true` (and NO genuine pause gate triggered: `strategic_fork`, `ping_pong`, `remind_after_rounds > 4`, `all_profiles_downgraded`, `waiting_human`, or `pause_before_large_experiment`), **NEVER stop to politely summarize and ask "Should I continue to the next round?"** Immediately call `next-round` and launch the next step's Carbon `/swarm` worker, Codex surgical fix, or Web `6.2 Astra Pro` review in the SAME turn so execution never stalls!
- **Anti-Image-Upload-Bloat Rule (防主脑上下文图片百轮重传)**: NEVER bulk-`read_file` (`> 3–5`) high-res PNG plots/PDF page renders directly inside a long-running main Neon conversation (every subsequent turn re-uploads all images left in context, burning tens of GB of proxy upload traffic!). For bulk local visual checks, spawn a **short-lived isolated `subagent`** reading **96–110 DPI JPEGs** and returning ONLY a plain-text report to Neon; for routine web reviews, send text-only `.md`/`.tex` (without image binaries).
- **Atomic Round Boundary & >4-Round Human Reminder**: Even when human intervention triggers (`ping_pong`, `strategic_fork`, `pause_each_round`, or exceeding `--remind-after-rounds 4` continuous rounds without convergence), finish recording the current round cleanly before pausing so the user can `stop` (`loop_controller.py stop`) or `resume` (`loop_controller.py resume`).

## 4. Legacy / Existing Conversation CLI Compatibility

When running in an older conversation without `web-md-relay` / `codex` MCP tools loaded, use the 100%-equivalent WSL CLI tools via `run_command` (the installer links `$HOME/.aris/relay-dir` to `<repo>/mcp-servers/web-md-relay`):
```bash
RELAY_DIR="$HOME/.aris/relay-dir"
# Create & auto-bind standardized project+task thread with max effort (opens in same Chrome window):
python3 "$RELAY_DIR/relay_cli.py" new-thread --site chatgpt --project "<workspace>" --task-type code --model "6.2 Astra Pro" --effort max
python3 "$RELAY_DIR/relay_cli.py" new-thread --site gemini  --project "<workspace>" --task-type paper --model "Neon"  --effort max
# Send / Read / Rollover (auto-downloads & auto-extracts .zip attachments; default timeout 2400s = 40 min):
python3 "$RELAY_DIR/relay_cli.py" send -a <alias> -f <in.md> -p "<prompt>" -o <out.md> --download-attachments --attachments-dir <att_dir> --timeout-sec 2400 --wait
python3 "$RELAY_DIR/relay_cli.py" read-last -a <alias> -o <out.md> --download-attachments --attachments-dir <att_dir>
python3 "$RELAY_DIR/relay_cli.py" rollover <alias> --expected-model "6.2 Astra Pro"
# Local Codex (read-only audit OR Neon-harnessed surgical workspace-write fix; auto-routed across ~/.codex-accounts/*):
python3 "$RELAY_DIR/loop_controller.py" run-codex "<wsl_project_root>" --prompt-file <prompt.md> -o <codex_out.md>
python3 "$RELAY_DIR/loop_controller.py" run-codex "<wsl_project_root>" --loop-type code --sandbox workspace-write --model gpt-6.2-astra --effort ultra --prompt-file <neon_astra_harness_prompt.md> -o <astra_fix_report.md>
# Inspect multi-account quota / voucher status, smooth manual pin/unpin, & 7-day MILP plan anytime:
python3 "$RELAY_DIR/codex_account_router.py" status
python3 "$RELAY_DIR/codex_account_router.py" pin <alias_or_email>    # smooth next-gap gear-shift
python3 "$RELAY_DIR/codex_account_router.py" unpin                   # restore automatic optimizer
python3 "$RELAY_DIR/codex_account_router.py" plan --daily-load 1.0 --days 7
# Optional remote cluster scheduler (when `scheduler` skill is installed):
SCHED_PY="$HOME/.claude/skills/scheduler/scheduler.py"
python3 "$SCHED_PY" doctor --json
python3 "$SCHED_PY" status
python3 "$SCHED_PY" submit --description "..." --cwd "/home/..." --signature "Proj/exp" --cmd "..." --ckpt-dir "/home/..." --resume-flag "--resume_from" --result-dir "/home/..."
python3 "$SCHED_PY" dispatch
python3 "$SCHED_PY" wait-for --signature "Proj/*" --poll 30 --timeout 14400
```

## 5. Smart-Default Auto-Configuration (Zero Questionnaire Unless Greenfield)

Each project maintains independent states (`workflow/loop_state_code.json` and `workflow/loop_state_paper.json`) and distinct web aliases (reusing an existing matching bound alias when present, else `<project>-code-gpt` / `<project>-paper-gemini`).
- **Default Behavior (Foolproof)**: Do **NOT** ask a 4-question setup wizard! Automatically infer stage (`code` vs `paper`), reuse existing bound web thread if available, populate `workflow/ROADMAP.md` from the active plan/conversation, and persist smart defaults silently via `loop_controller.py configure`:
  - Neon Coordinator + Carbon `/swarm` workers + Codex (`gpt-6.2-sol`/`astra`, `read-only` audit & Neon-scoped `workspace-write` surgical fixes) + ChatGPT Web `6.2 Astra Pro` max (or Gemini Web `Neon` max for Paper Loop);
  - `max_rounds=8`, `remind_after_rounds=4`, Dual-Model Convergence Gate (`P0=0`, `P1=0`, no new required direction, `disagreement=aligned`, `goal_achieved=True`, valid `commit_sha`, `tests_verified=True`, SHA256-verified evidence).
- **Only ask 1–2 brief questions** if the project is `GREENFIELD` (zero plan, zero code, unclear objective) or if the user explicitly asks to customize models/limits.

Persist silently with `loop_controller.py configure`:
```bash
LOOP_CLI="$HOME/.aris/relay-dir/loop_controller.py"
python3 "$LOOP_CLI" configure "<current_workspace_path>" \
  --loop-type <code|paper> \
  --code-model Carbon --analysis-model Neon \
  --codex-model gpt-6.2-sol --codex-effort ultra \
  --web-alias "<project>-<code|paper>-<gpt|gemini>" \
  --web-model "<6.2 Astra Pro|Neon>" --web-effort max \
  --max-rounds 8 [--pause-each-round] [--target-venue "..."] [--anchor "..."]
```

## 6. Per-Round Tracking, Artifact Flowback & Automatic Thread Rollover

1. **Open Round & Load Roadmap/Open-Issue Anchor**:
   ```bash
   wsl -d Ubuntu-22.04 -- python3 "$LOOP_CLI" next-round "<current_workspace_path>" --loop-type <code|paper> --slug "<slug>"
   ```
   Read `00_round_prompt_injection.md` for `workflow/ROADMAP.md` alignment and open items.
2. **Execute Adaptively Under Neon's Two Routers (Section 2)**:
   - Every time `web-md-relay` is invoked, it saves BOTH full web reply Markdown (`03_web_diagnosis.md` / `03_web_review.md`) AND every attachment, **automatically extracting all `.zip` bundles into `attachments/<stem>_extracted/` with SHA256 verification**; Neon ingests ALL reply + attachment/unzipped files + any Codex audit before making triage & routing decisions (`04_triage_decision.md`).
   - **ChatGPT Broken Attachment-Link Auto Backup-Link Recovery**: If ChatGPT Web outputs a broken/expired `.md`/`.zip` download link (dead `sandbox:/mnt/data/...`, HTTP 404/0B/HTML error, or download click yielding no file), `web-md-relay` (`auto_retry_broken_downloads=true` by default on `web_relay_send`) preserves the full original `6.2 Astra Pro` reply and automatically sends ONE short follow-up in the same thread requesting a backup download link (`backup_link_requested=true`). If `attachment_download_failed=true` still persists (or after read-only `web_relay_read_last`), immediately send a short follow-up in the same ChatGPT thread asking for a backup download link before triaging.
   - **Silent `6.2 Astra Pro` Downgrade Guard & Cross-Profile Auto-Failover WITH Context Carryover**: ChatGPT Web may silently hit its `6.2 Astra Pro` limit and downgrade to a fast/cheaper model (~1–3 min reply instead of typical 10–25+ min `6.2 Astra Pro` thinking). Always inspect `model_downgrade_suspected`, `model_downgrade_severity`, `model_label`, `turn_model_slug`, `thinking_sec`, `elapsed_sec`, `downgrade_notice`, `failover_recommended`, and `alternate_profiles`. If `model_downgrade_suspected == true`, **NEVER accept it as a genuine `6.2 Astra Pro` verdict or close a milestone on it**:
     - If `failover_recommended == true` (another healthy ChatGPT Pro Chrome profile is online, max 1 retry per healthy profile):
       1. **Mandatory Context Carryover**: Write a self-contained `workflow/05_handoff/batch_NNN_rollover/01_account_switch_brief.md` (distilling `workflow/ROADMAP.md`, public repo URL, prior valid rounds' settled conclusions & open P0/P1 checklist — excluding the discarded downgraded reply — and this round's target); if Round 1 Turn 1, resend the full self-contained original package.
       2. Call `web_relay_rollover(alias=..., expected_model="6.2 Astra Pro", switch_profile=true, reason="model_downgrade_failover")` (puts degraded profile in 3h cooldown, switches to the healthy alternate Chrome profile on clean `https://chatgpt.com/` so private Project URLs never 404 across accounts, selects `6.2 Astra Pro` max, and rebinds the alias).
       3. Resend `[01_account_switch_brief.md, <current_key_docs...>]` via `web_relay_send` with `download_attachments=true`.
     - If NO healthy alternate Chrome profile remains: pause and alert the user with exact telemetry to switch ChatGPT Pro account manually before retrying.
   - Intermediate rounds do **not** require running both Codex and Web Pro mechanically on tiny `< 150`-line mechanical edits — Neon invokes whichever reviewer(s) and fixer(s) fit the round's actual risk. However, **Post-Build builds (`>= 300` code lines or `>= 150` core/runner lines) and ALL Pre-Live-Experiment gates (`pilot` / `confirmation` / `large_sweep`) MUST pass `loop_controller.py check-pre-experiment`** before burning live compute/tokens, and final convergence / confirmation matrices always require dual-model sign-off.
   - Pause for the user ONLY after finishing a round when a genuine research decision arises (strategic fork, ping-pong disagreement, roadmap pivot, >4 continuous rounds reminder, budget exhaustion, or final convergence sign-off).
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
4. **Automatic Thread Length-Limit Rollover**:
   Whenever `error_code == "thread_limit_reached"` or `thread_limit_reached == true`:
   - Harvest final reply & attachments (`read_last`, `download_attachments=true`).
   - Write self-contained `workflow/05_handoff/batch_NNN_rollover/01_rollover_brief.md` (Neon) distilling `ROADMAP.md`, `PROJECT_STATE.md`, verified ledger, and open issues.
   - Call `web_relay_rollover(alias=..., expected_model=...)` (auto-opens same ChatGPT Project or Gemini `/app` in same Chrome window, selects model + max effort, archives old thread, rebinds alias) and resend `[01_rollover_brief.md, <current_input_md>]`.

## 7. Unified 3-Account Codex Pool & 5-Day 0%-Free Auto-Redeem

- **Zero-Interference Isolated Pool**: All non-Desktop-App, non-Web WSL Codex calls (both `read-only` audits and surgical `workspace-write` fixes) route transparently through `~/.codex-accounts/<alias>/` via the unified `~/.local/bin/codex` shim + `codex_wsl_bridge.py` (never touches `~/.codex/` or Windows Desktop `%USERPROFILE%\.codex\`). Strictly fail-closed unless `CODEX_ROUTER_DISABLED=1`.
- **Smooth Manual Gear-Shift (`pin` / `unpin`)**: Users can pin global routing to any account via `codex_account_router.py pin <alias_or_email>` (default `mode=priority, transition=next-gap`: never kills in-flight tasks or breaks `resume` threads, shifts cleanly at each service gap, protects paid Credits) and restore auto-optimization via `unpin`.
- **Task Continuity & Quiet-Window Account Switching**: Running tasks and `resume`/`fork`/`codex-reply` threads stay strictly pinned (`threadId -> alias`) and never switch mid-task. Additionally, **Quiet-Window Stickiness** (`CODEX_ROUTER_QUIET_SWITCH_SEC=180`s) prevents rotating away from the currently active account mid-burst (e.g., between two consecutive benchmark questions or right after an in-place voucher reset while Codex CLI tasks are still actively firing); account rotation happens cleanly only during a genuine quiet gap (`0` live Codex CLI reservations AND `>= 3 min` idle — e.g., during Web `6.2 Astra Pro` review), unless the active account is truly exhausted with no available auto-redeem and must fail over to avoid paid Credits.
- **Two-Stage Voucher Policy (Manual Primary + Guarded Auto-Redeem Safety Net)** backed by fsynced `consume_tx.json`, 6h per-account cooldown, in-lock full-pool fresh re-probe, and bound `auth_epoch`:
  - **Trigger A (`ALL_ACCOUNTS_EXHAUSTED_BACKUP`)**: All accounts hit `0%` free quota AND earliest dual-window recovery across all accounts is `>= 24h` (candidate reset `>= 36h`) AND demand `>= 0.25w` AND candidate `>= 97%` used (or `ordinaryUsageAllowed=false` with `>= 50%`) with known-expiry available voucher.
  - **Trigger B (`IMMINENT_VOUCHER_DEATH_RESCUE`)**: Any drained account (`0%` free-guard remaining: `used >= 97%` or `ordinaryUsageAllowed=false` with `>= 50%`) has a voucher expiring within **`<= 5 days (120h)`** while its natural reset is `>= 36h` away and demand `>= 0.25w` — automatically consumes the **earliest-expiring** available voucher (independent of peer quota/reset).
  - Toggle pool-wide persistent policy anytime via `codex_account_router.py pool-policy <enable|disable|status>`; explicit per-workspace revocations always override `*`.
