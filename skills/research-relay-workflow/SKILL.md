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
  Execution/Fan-Out Routing (Scheme A: Neon Harness + single or parallel Codex
  gpt-6.3-astra @ ultra CLI via concurrent background run_command + isolated git worktrees
  for ALL coding, refactoring, optimization, P0 fixes, and parallel read-only codebase/log
  scouting — ZERO `/swarm` workers of ANY model including Gemini Carbon/Hydrogen/Neon and
  Claude; Neon direct edits only for roadmap/triage/lightweight changes). Supports Code Hub (<project>-code-gpt) and
  seamless handoff to the dedicated paper-writing-relay skill for Paper Loop
  (<project>-paper-gemini, prose by Neon/Gemini Web + read-only truth audit by Codex
  gpt-6.3-astra @ ultra), true while-loop execution (no fixed-round checklists), and
  verifiable Dual-Model Convergence tracking.
---

# Adaptive Neon-Hub Research Workflow (Code Hub & Paper Loop)

## 0. Zero-Friction "Foolproof" Startup & Smart Entry-Point Auto-Detection

Users may invoke this skill at **any point** in an ongoing project or conversation (after brainstorming a plan, right after a big code refactor + experiment run finishes, right after a web review comes back, or from scratch). **NEVER stop to interrogate the user with a multi-question setup wizard when the context already tells you what to do!**

### Step 0A — Silent Context & Binding Scan (Do This First, Zero Questions)
Before taking action, Neon inspects (1) the current conversation history — including **cross-channel disambiguation**: when the user references a *"ChatGPT App / Codex App local conversation"*, read local session logs under `~/.codex/sessions/` and `~/.codex-accounts/*/sessions/` (NOT `web-md-relay` browser tabs!), whereas *"ChatGPT/Gemini Web `<alias>` tab"* lives in `web-md-relay` — (2) workspace files, including **early origin/thought docs** (`initial thought/`, `markdown/`, `md/`, `*roadmap*`, `*answer*`, `Gemini.md`, `Claude.md`, even if oldest by timestamp, so original first-principles insights are preserved in `workflow/ROADMAP.md`!) — plus recent `git status` & `git log` / experiment logs, and (3) `web_relay_status` existing bindings:
- **Auto-infer defaults silently**:
  - Stage: `paper` only if the task is manuscript writing/revision; otherwise `code`.
  - Existing web thread: If `web_relay_status` already has a bound ChatGPT `6.3 Astra Pro` thread matching this project/conversation (e.g., `<project>-code-gpt` or an existing project alias), **reuse that alias automatically** rather than creating a stray duplicate (with automatic rollover / cross-profile failover if needed).
  - Auto-initialize `workflow/ROADMAP.md` and `loop_controller.py configure` silently using smart defaults (`Neon` harness + `Codex gpt-6.3-astra @ ultra` coder/auditor + `6.3 Astra Pro max` web reviewer, preserve the actual authorized round ceiling and set `remind_after_rounds=0` for continuous tasks unless requested) distilled from the existing plan/chat — **do NOT pause for a wizard** unless the workspace is completely blank and the user's goal is genuinely unspecified.

### Step 0B — Auto-Detect Current Entry Phase & Jump Straight Into Step 1
Announce in **1–2 concise lines** what starting phase you detected and what Step 1 you are launching, then **execute immediately**:

| Detected Starting State (from chat + repo + logs) | Immediate First Action (Skip Earlier Steps!) |
| :--- | :--- |
| **`PLAN_READY`** — Concrete plan/architecture already exists in chat or docs (especially if already refined with GPT-6.3 Astra Pro Web, e.g., ready to code) | Sync `workflow/ROADMAP.md` from the plan -> **IMMEDIATELY write Neon's Surgical Harness Prompt and dispatch coding + tests to Codex `gpt-6.3-astra @ ultra` (`workspace-write`)** -> Neon verifies diff & tests -> route post-build review (default: **GPT-6.3 Astra Pro Web** to evaluate construction quality, test results, and next-step adjustments; plus independent `read-only` Codex forensic audit before live experiments/milestones). |
| **`RESULTS_READY`** — Significant code changes (e.g., multi-thousand-line refactor/implementation) and/or first-green / experiment runs just finished and logs/results are ready to evaluate | **Do NOT jump straight to scale-up (`n=5`), confirmation, or paper writing, and do NOT dump overall result interpretation onto Codex.** First run the mandatory **Post-First-Green Plan-Fidelity, Mechanism-Activation & Anti-Cheating Audit** (Section 2A.1) to compile `05_plan_fidelity_and_integrity_audit.md`, commit & push, then **send straight to GPT-6.3 Astra Pro Web** (reusing existing project thread if bound) with public repo URL + pushed SHA + 1–3 key result/fidelity docs to judge construction fidelity, deviations, results, and next steps -> then Neon triages and routes fixes. |
| **`REVIEW_RETURNED`** — A fresh GPT-6.3 Astra Pro Web or Codex review is already on disk / in chat | Jump straight to **Neon Triage** (cross-checking web claims against local code, filtering Codex pedantry) -> immediately dispatch accepted code/experiment fixes via Decision 2B (**Neon Harness → Codex `gpt-6.3-astra @ ultra` `workspace-write`** for implementation & P0 fixes, or Neon direct edit for roadmap/triage/docs). |
| **`PAPER_DRAFT_READY`** — Code stage signed off (`code_stage_complete`) or manuscript/section draft ready for writing/polish | **Hand off to `paper-writing-relay`** (`SKILL.md` in global skills): uses `<project>-paper-gemini` (`Neon` max) + Antigravity Neon for prose/cohesion/de-AI/PDF visuals, Codex `gpt-6.3-astra @ ultra` strictly `read-only` for zero-context numeric/citation/repro truth audits (never prose edits), and optional ChatGPT `6.3 Astra Pro` Kill-Argument on Tier-S submissions. |
| **`PAPER_ESCALATED_EXPERIMENT`** — `loop_state_paper.json` is paused on `strategic_fork` because a paper-stage supplementary experiment underperformed and needs method/code iteration | **Resume Code Hub (`loop_state_code.json`)** targeting the exact failed gap/experiment -> run **Neon Harness + Codex `gpt-6.3-astra @ ultra`** + `scheduler`/local sweeps + Codex `read-only` / GPT-6.3 Astra Pro audit until `code_stage_complete` -> immediately hand back to `paper-writing-relay` (`loop_controller.py resume --loop-type paper`). |
| **`IDEA_SEED`** — User drops a rough research intuition, pain point, or scattered notes/links without a finalized plan yet | Do NOT jump straight into heavy coding and do NOT interrogate first unless the goal is completely unintelligible. Immediately: (1) decompose into **3–4 specific sub-categories** and run `search_web` for latest 2025–2026 top-venue/arXiv works to check novelty, closest 3 competitors, and runnable open-source baselines; (2) distill **2–3 competing candidate routes** + a minimal falsification pilot into `workflow/01_brainstorm/`; (3) send automatically to **ChatGPT Web `6.3 Astra Pro` (max)** for hostile novelty/theory/killer-flaw stress-testing; (4) synthesize a **1-page Go/No-Go Decision Brief** and **pause once for user sign-off** before coding (skip this pause and flow straight into `PLAN_READY` only if the user explicitly authorized autonomous pilot launch). |
| **`GREENFIELD`** — Brand-new project with no plan, no code, and ambiguous goal | Ask at most 2 concise clarifying questions, then align `workflow/ROADMAP.md` and start. |


## 0.5 Core Research Discipline (Anti-Early-Stop, Competing Hypotheses & Ablation Pruning)

Apply these four lightweight research principles on every round and wake-up (no rigid JSON boilerplate required):
1. **Do the Proposed Next Step (反早停铁律)**: Before writing a final answer, check every actionable in-scope suggestion you would propose. If an informative, authorized next step remains (including continuing an open experiment, verifying a counterexample, or closing an open review finding), execute it immediately in this same turn — NEVER treat a stage report, promising direction, or timer tick as completion. Stop only when the full objective is verified, a genuine user decision/safety gate fires, or budget is exhausted.
2. **Same-Budget Competing Hypotheses & Negative-Result Memory (竞争假设 + 负结果档案)**: During method exploration/selection, avoid endlessly tweaking one mechanism in isolation — compare **≥ 2 distinct mechanism candidates** against a shared strong control under identical protocol, seeds, and compute budget in `workflow/ROADMAP.md` & `04_triage_decision.md`. Explicitly archive negative results and failure root causes so later rounds NEVER re-run a falsified approach under a new name.
3. **Ablation-Driven Simplification & Dev/Confirmation Isolation (消融删繁就简 + 开发/确认分离)**: Keep development selection strictly separate from the frozen confirmation split/benchmark. Run component ablations on winning candidates and evaluate the full multi-metric trade-off (never tunnel-vision on one scalar while another key metric regresses): if removing a module preserves or improves overall quality/cost, prune the unnecessary complexity rather than stacking modules.
4. **Unanimous Direction-Refuted Stop-Loss Brake (几方共识路子错了立即止损)**: If only ONE sub-candidate fails while another genuinely distinct in-scope candidate remains, archive the negative evidence and pivot immediately without pausing. Conversely, when **Neon local verification + ChatGPT Web `6.3 Astra Pro` + empirical/code evidence** unanimously confirm the core route/thesis is fundamentally refuted and no distinct in-scope mechanism remains, **NEVER force cosmetic micro-patches just to satisfy Anti-Early-Stop** — immediately close the round with `--verdict direction_refuted --strategic-fork` (`status="paused"`), present a 1-page falsification post-mortem + 3 stop-loss options (pivot to a genuinely new core mechanism / reframe honestly as a failure-boundary or negative-result study / close cleanly with `loop_controller.py stop`), and await user sign-off.
5. **Opt-In Structured Ledger Only (`research-apply` 仅按需启用)**: Standard **`Neon Harness + Codex gpt-6.3-astra @ ultra`** workflows run directly on `workflow/ROADMAP.md` + `loop_controller.py next-round / record-round / check-pre-experiment / check-three-referee` (do NOT force `research-apply` JSON envelopes on general coding, multi-metric, or theoretical/proof tasks). Invoke `research-status / research-apply / research-verify` (`~/.aris/relay-dir/RESEARCH_PROGRAM.md`) **ONLY** when explicitly joining or sharing a paired single-metric scalar comparison study with Codex Desktop across hosts.

Neon owns the plan, harness, and ledger, dispatching single or parallel coding/refactoring/P0 repairs via **Scheme A: Neon Harness → concurrent Codex `gpt-6.3-astra @ ultra` CLI (`workspace-write`, isolated `git worktree`s when parallel)** and parallel read-only codebase/log scouting & forensic audits via separate clean **`read-only` Codex `gpt-6.3-astra @ ultra` CLI** runs — **NEVER call `swarm(action="add", ...)` with ANY model (ZERO Gemini Carbon/Hydrogen/Neon `/swarm` workers, ZERO Claude workers — conserve Gemini subscription quota strictly for the main Neon Hub!)**. On every `next-round` or wake, verify live job receipts and fresh evidence first (never resubmit a running job) and sleep at zero LLM turns while waiting on background `run_command` Codex CLI tasks, `relay_cli.py poll --wait`, or remote `scheduler wait-for` batches.

## 1. Hub-and-Spoke Architecture (Empirical Model Strengths & Guardrails)

Instead of a rigid mechanical 3-tier waterfall, **Gemini Neon** acts as the single long-context north-star hub and routes each **Review** and **Execution/Fix** step to whichever model fits the task best:

1. **Gemini Neon (Main Brain & Harness Owner — Always in Charge)**:
   - **Strengths**: Very long context keeps the full `workflow/ROADMAP.md` thesis intact; optimistic, constructive, breakthrough-oriented even when instructions are sparse; strong at synthesis, architecture design, writing Surgical Harness Contracts, paper cohesion, and resolving conflicting critiques.
   - **Blind spot**: Big-picture sweeps can overlook subtle implementation details or allow accidental shortcuts/cheating.
   - **Authority**: Sole owner of `workflow/ROADMAP.md`, architectural plans, Surgical Harness Contracts, final triage decisions, and dynamic routing. Never surrender research direction to GPT.
2. **Codex Local (`gpt-6.3-astra @ ultra` via unified `~/.codex-accounts/*` pool — Primary Code Implementer under Neon Harness & Ground-Truth Auditor, Code Hub ONLY)**:
   - **Strengths**: Direct access to full local WSL repo, test runners, and data/metric ledgers; top-tier multi-file code synthesis, refactoring, optimization, numerical accuracy, math/stat alignment, edge-case handling, data/eval leakage detection, and strict unit testing.
   - **Dual Scoped Roles (ALWAYS separate write vs audit sessions)**:
     - **Primary Implementation & P0-Fix Engine (`workspace-write` under Neon Harness)**: Default coder for features, multi-module builds, refactors, experiment runners, performance optimizations, and P0 fixes — strictly executing Neon's architectural spec, file whitelist, anti-drift guardrails, and verification tests.
     - **Forensic Ground-Truth Auditor (`read-only`)**: Separate clean `read-only` session for independent code/data/leakage verification (and Paper Loop Track B numeric/citation/repro checks; NEVER edits paper prose).
   - **Blind spots & Anti-Drift Guard**: Can get **trapped by self-imposed local thresholds / alignment pedantry** or **drift off the main research roadmap** if given open-ended autonomy.
   - **Rule**: NEVER let Codex own open-ended research strategy or unilaterally alter `workflow/ROADMAP.md`. Always harness `workspace-write` runs with Neon's explicit contract, verify `git diff` + tests directly in Neon, and veto Codex's off-roadmap pedantry.
3. **ChatGPT Web `6.3 Astra Pro` Max (via `web-md-relay` — Heavyweight Research Analyst & Solution Architect, NOT a Code Debugger)**:
   - **Primary Purpose (分析问题 & 提出解决方案，绝不用于 Debug)**: Use `6.3 Astra Pro` strictly for deep **research/algorithmic/experimental analysis, failure-mode attribution, plan-vs-reality compromise judgment, math proofs, and proposing concrete architectural/methodological solutions**. **NEVER** waste slow Web Pro turns on code debugging, runtime tracebacks, syntax/schema fixes, or unit-test failures — ALL debugging and local code/P0 repairs belong to **`Neon Harness -> Codex gpt-6.3-astra @ ultra`**, so `6.3 Astra Pro` only ever sees clean, debugged code & verified results!
   - **Blind spots & Grounding Guard**: Slow (5–25 min), **strongly tends to be overly conservative** (treats short-term or local drawbacks as fatal blockers and prefers shrinking ambition), and lacks full local repo/files so critiques can occasionally be partial or misread local implementation details.
   - **Rule**: Send minimal high-signal self-contained packages (public repo URL + 1–3 key docs + crisp factual boundaries). Treat `6.3 Astra Pro` as an adversarial analyst & solution architect — when `6.3 Astra Pro` replies, Neon ALWAYS cross-checks web claims against local code reality and retains final decision authority (overruling over-conservative scope cuts with written rationale when justified).
4. **Hard Gemini Quota Conservation Policy (ZERO `/swarm` Workers of ANY Model — NO Carbon/Hydrogen/Neon/Claude)**:
   - **Why**: Antigravity's `gemini-4-carbon-*`, `gemini-4-hydrogen-*`, and `gemini-4-neon-*` ALL share the **exact same Gemini subscription quota pool**. Spawning ANY `/swarm` worker (whether Carbon, Hydrogen, or Neon — even for read-only scouting!) rapidly exhausts Gemini quota needed for the main Neon Hub's harness, architecture, triage, and paper prose.
   - **Rule**: **NEVER call `swarm(action="add", ...)` to spawn ANY Gemini (`Carbon` / `Hydrogen` / `Neon`) or `Claude` worker** — NOT for coding AND NOT for read-only codebase/log scouting! Even if the user's message includes `/swarm`, override it with **Scheme A: Neon Parallel Codex `gpt-6.3-astra @ ultra` CLI Fan-Out** (see Section 2B below) unless the user explicitly overrides with *"force Gemini swarm workers"*.
5. **Paper Loop Handoff (`paper` stage — Delegate to `paper-writing-relay`)**:
   - Once Code Hub reaches `code_stage_complete` (or the user asks to write/polish a paper/thesis), load and run the dedicated **`paper-writing-relay`** skill: Neon owns all prose & cross-section cohesion ("不拧巴/牵一发动全身"), Gemini Web `Neon` Max (`<project>-paper-gemini`) audits narrative/3-referee panel/de-AI/rendered PDF visuals, Codex `gpt-6.3-astra @ ultra` (`read-only` ONLY, never prose edits) audits raw-ledger numbers & 3-layer DBLP citations, and ChatGPT `6.3 Astra Pro` runs optional Tier-S Kill-Argument stress-tests.

## 2. Neon's Two Dynamic Routing Decisions (Core Operating Loop)

Do **NOT** mechanically force every minor iteration through `Codex Write -> Codex Audit -> Web Pro`. At every step in Code Hub, **Neon** makes two explicit routing decisions:

### 2A. Dynamic Review Router (审阅环节 — Who Reviews This Change?)

| Situation / Dominant Risk | Neon Routes Review To | Mandatory Guardrail |
| :--- | :--- | :--- |
| **Deep research/experimental analysis & proposing solutions** (evaluating post-first-green or post-major-change fidelity, interpreting results & failure modes, judging compromises, designing next-step algorithmic/methodological breakthroughs — **NOT routine code debugging!**) | **ChatGPT Web `6.3 Astra Pro` Max** (`web-md-relay`, reuse bound project thread if present, else `<project>-code-gpt`) — **DEFAULT for analysis & solution design** | **Debug locally with Codex `gpt-6.3-astra @ ultra` FIRST** (never send raw bugs/tracebacks to Web Pro!). Commit + push clean code (`auto_push: true`) + Plan-Fidelity/Deviation Dossier, then send **repo URL + branch + pushed `commit SHA` + 1–3 key result/dossier files** asking for **root-cause analysis & ≥2 concrete solution paths** (not mere critique). Save full Markdown reply + auto-download & auto-extract all `.zip` attachments; **Neon verifies web claims against local code**. |
| **Targeted local forensic audit**: checking specific modules for silent cheating, data/eval leakage, metric-ledger mismatch, or subtle local edge-case bugs where Web `6.3 Astra Pro` cannot inspect every local file | **Codex (`read-only`)** (`gpt-6.3-astra @ ultra`, fresh clean session auto-routed across `~/.codex-accounts/*`) | MUST be a fresh `read-only` session independent of any `workspace-write` coder session. Scope prompt strictly to concrete code/data facts (NEVER ask Codex to judge big-picture strategy or interpret overall experimental direction). **Neon explicitly vetoes Codex's self-invented local thresholds or off-roadmap demands.** |
| **Major milestone / pre-submission / pre-confirmation gate** | **Sequential Both**: Codex targeted local fact-check (`read-only`, `gpt-6.3-astra @ ultra`) -> `6.3 Astra Pro` deep review | Mandatory before any frozen confirmation matrix, large paid sweep, or final code sign-off so `6.3 Astra Pro` audits clean, verified code & ledgers instead of local noise. **Fix-All-P0-First Gate (先改好所有已知 P0 再送三审/二审)**: Whenever any self-discovered or Codex `P0` is open (`P0 > 0`), actively fix all P0s first directly via **Neon Harness → Codex `gpt-6.3-astra @ ultra` (`workspace-write`)** (max 2 repair cycles before Stage-2 architectural escalation), re-verify to `P0 = 0` (`loop_controller.py check-three-referee` exits `0`), then immediately send to Tier-2 `6.3 Astra Pro` / 3-Referee Panel (only exception: Stage-2 `architectural_escalation` after 2× Astra cap). |
| Tiny mechanical edit **STRICTLY `< 150` changed code lines** with **ZERO changes** to core algorithm, theory, objective, data splits, metrics, or experiment runners, already proven by deterministic tests | **Skip external review** | **Hard Anti-Skip Cap**: NEVER skip external review when changed code lines are `>= 300` (or `>= 150` touching core/runner/eval files), even if unit tests pass `100%`. |

#### Mandatory Post-First-Green / Target-Achieved / Post-Major-Change Plan-Fidelity, Anti-Drift & Anti-Cheating Gate (硬红线 — 初次调通/达标及每次大改后必检!)
Whenever a new architecture, method, or experiment pipeline **(a) first runs end-to-end green** (`pytest`/CLI smoke passes), **(b) first achieves its target headline metrics**, OR **(c) completes ANY major code/architecture revision (`每次大改后`: `>= 300` changed code lines, OR `>= 150` lines touching core/algorithm/prompt/eval/runner files, OR any method/benchmark/objective rewrite)** — **NEVER jump straight to scale-up (`n=5`), confirmation sweeps, or paper writing!** You MUST execute this 4-step checkpoint first (any code change automatically invalidates the prior `HEAD`-bound fidelity audit in `loop_controller.py`):
1. **Plan-vs-Implementation Itemized Audit (逐项对照原计划，绝不静默遗漏或缩水)**:
   - Cross-check EVERY planned component, mechanism, baseline, dataset/track, and metric from `workflow/ROADMAP.md` & the design plan (plus `initial thought/` origin docs) into a structured table: **`EXACT`** / **`MODIFIED_OR_COMPROMISED`** / **`DROPPED_OR_DEFERRED`**.
   - For every item NOT implemented as originally planned, explicitly record *why* (empirical falsification vs practical real-world mismatch vs temporary deferral vs oversight) — NEVER silently omit a planned baseline or quietly prune core branches of the user's thesis!
2. **Prompt / Harness / Eval Anti-Cheating & Anti-Isomorphism Inspection (`Codex read-only` + Neon)**:
   - Run an independent `read-only` Codex (`gpt-6.3-astra @ ultra`) + Neon inspection targeting **LLM prompts, harnesses, data generators, verifiers, and multi-track/multi-domain adapters** to catch:
     - **Prompt spoilers / hardcoded answer formulas** (e.g., sneaking exact solver formulas/recurrences into system/task prompts);
     - **Structural isomorphism shortcuts** (a "second domain/track" that merely re-skins Track 1's identical underlying math/conflict graph);
     - **Eval/split leakage, degenerate fallbacks, or mock placeholders** masquerading as real runs.
3. **Core Mechanism Non-Trivial Activation & Causal Attribution Proof (核心机制真实激活核验)**:
   - Extract actual runtime trigger counts (`activation_count`) and ablation deltas of the paper's claimed core mechanisms (e.g., `Aufhebung` / `conservative_lift` / `WithdrawalReceipt` / reverse constraint pruning / meta-priors).
   - **HARD BAN**: NEVER accept or celebrate strong aggregate metrics (`Utility`, `Pass%`, `Opt%`) if the claimed core mechanism fired **`0` times** or delivered **`0.0 pp`** causal delta (meaning a prompt spoiler, base LLM, or auxiliary heuristic silently produced the score!).
4. **Write Deviation & Evidence Dossier → Push → Mandatory ChatGPT Web `6.3 Astra Pro` (max) Constructive Audit**:
   - Synthesize Items 1–3 into `workflow/03_diagnosis/batch_NNN/05_plan_fidelity_and_integrity_audit.md`, commit & `git push` code + dossier, and submit to **ChatGPT Web `6.3 Astra Pro` (max)** (with public repo URL + branch + pushed SHA + dossier + key raw metrics).
   - **Constructive Framing Rule (防把 GPT 问成纯保守枪毙机)**: Ask `6.3 Astra Pro` not only to hunt cheating/gaps, but explicitly to: (a) judge whether each plan-vs-reality compromise is scientifically defensible or must be rebuilt, (b) diagnose root cause (*generation vs constraint vs engineering bug vs genuine theoretical boundary*), and (c) propose **≥ 2 concrete constructive paths** to make the user's core thesis succeed before any scope cut.
   - **Multi-Paper Sibling Differentiation Rule**: When evaluating novelty or non-overlap against a sibling paper in the same parent repo (e.g., Paper 1/2/3/4/5), **ALWAYS upload that sibling paper's actual PDF/tex/summary + GitHub branch URL** (never just its title!) AND verify `git diff` touches **0 bytes** in frozen sibling paper directories.
   - **Programmatic Enforcement (`loop_controller.py`)**:
     ```bash
     # 1) Record HEAD-bound Plan-Fidelity, Mechanism-Activation (>0) & Anti-Cheating audit + tamper-checked dossier SHA-256
     wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/loop_controller.py" record-fidelity-audit "<wsl_project_root>" --plan-compared-ok --no-cheating-ok --mechanism-active-ok --mechanism-activations <N> --dossier-file "<batch_dir>/05_plan_fidelity_and_integrity_audit.md" --omissions-count <O> --compromises-count <C> --notes "..."'
     # 2) Verify items 1-3 + dossier right before pushing & sending to ChatGPT Web 6.3 Astra Pro
     wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/loop_controller.py" check-plan-fidelity "<wsl_project_root>" --before-web-review'
     # 3) After ChatGPT Web 6.3 Astra Pro review completes (tier2_verdict recorded on HEAD or --web-reviewed), pass full fail-closed gate before scale-up / paper writing
     wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/loop_controller.py" check-plan-fidelity "<wsl_project_root>" && python3 "$HOME/.aris/relay-dir/loop_controller.py" check-pre-experiment "<wsl_project_root>" --experiment-tier confirmation --require-plan-fidelity'
     ```

#### Mandatory Pre-Live-Experiment & Post-Build Audit Gate (硬红线 — NEVER Bypass!)
1. **Plan Review ≠ Post-Build Code Review**: A prior ChatGPT `6.3 Astra Pro` / Codex review of a *design blueprint or roadmap* (before code was written) **NEVER** waives post-build audit once the implementation is written!
2. **Never Self-Write → Self-Test → Immediately Burn Paid/Large Live Experiments**:
   - Passing unit tests (`pytest` 100% green) is **necessary, NEVER sufficient** to launch paid live LLM / multi-CLI / multi-hour GPU experiments on newly implemented code (`>= 300` lines, or `>= 150` lines touching core/runner/eval modules).
   - **Before launching a small live `pilot`** on a new build: commit & push the build first, run at least **one post-build external audit** (`Codex read-only` forensic code/leakage check OR `ChatGPT Web 6.3 Astra Pro` review on the pushed `HEAD` commit), and record it via `loop_controller.py record-round`.
   - **Before launching ANY frozen `confirmation` matrix or `large_sweep`**: MUST complete **BOTH** post-build `Codex read-only` (`tier1_verdict`) AND `ChatGPT Web 6.3 Astra Pro` (`tier2_verdict`) audits on the clean, frozen `HEAD` commit (covering both the built code AND pilot telemetry/results).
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
| **ALL primary coding, new features, architectural refactors, experiment runners, performance optimizations, and P0/P1 precision fixes** (Code Hub default!) | **Neon Harness → Codex `gpt-6.3-astra` (`ultra`, `workspace-write`)** (unified `~/.codex-accounts/*` pool) | **Mandatory Neon Surgical Harness Contract**: Neon owns the full architectural plan, invariants, and harness — NEVER surrender strategy to Codex. Prompt MUST specify: (1) exact goal/defect IDs, design spec & `workflow/ROADMAP.md` alignment, (2) allowed file scope/boundaries, (3) hard ban on changing core research thesis, deleting tests/features, or adding unapproved thresholds, (4) exact verification & regression commands Astra must run and pass before returning diff + proof to Neon. Neon independently verifies `git diff` & tests against `ROADMAP.md`. |
| **P0 surviving 1 failed Astra repair cycle OR cyclic P0 reopen** (`p0_escalation.stage == "codex_astra_ultra"`, Code Hub ONLY) | **Tightened Neon Harness → Codex `gpt-6.3-astra` (`ultra`, `workspace-write`)** (2nd & final repair cycle) | **Anti-Stuck P0 Guard Stage 1 (防循环卡死)**: Neon MUST include a root-cause post-mortem of what the 1st Astra attempt tried and why it failed/regressed before dispatching the 2nd cycle (max 2 Astra P0 repair cycles total). |
| **P0 STILL unresolved after 2 Astra (`ultra`) cycles** (`p0_escalation.stage == "architectural_escalation"`, auto `strategic_fork` pause) | **ChatGPT Web `6.3 Astra Pro` Architectural Diagnosis / Human Decision** | **Anti-Stuck P0 Circuit Breaker Stage 2**: Stop brute-force patching with Codex `gpt-6.3-astra`; diagnose the underlying design/math contradiction with `6.3 Astra Pro` (`max`) or pause for human decision. |
| **Roadmap updates, triage/tie-break decisions, lightweight edits, handoff briefs, paper-wide prose edits** | **Neon Direct Edit** | Maintains narrative cohesion and single decision authority. |
| **Parallel read-only codebase/log scouting, multi-angle diagnostics, or parallel multi-hypothesis implementation** (replaces `/swarm`!) | **Scheme A: Neon Parallel Codex `gpt-6.3-astra @ ultra` CLI Fan-Out** (concurrent background `run_command`s) | **ZERO `/swarm` workers (NO Carbon/Hydrogen/Neon/Claude)!** Launch 2–4 concurrent `run-codex --sandbox read-only` tasks for scouting/audits, or 2–3 concurrent `run-codex --sandbox workspace-write` tasks in isolated `git worktree`s for parallel coding. See Scheme A Protocol below. |

#### Neon Surgical Harness Protocol & Anti-Stuck P0 Circuit Breaker (Code Hub ONLY — NEVER Paper Loop)
To combine Neon's long-context architectural north star with Codex `gpt-6.3-astra @ ultra`'s coding precision — while preventing infinite P0 patch loops:
1. **Step 1 — Filter False-P0 / Moving-Goalpost Pedantry First (Neon Authority)**:
   - Whenever an audit raises a new or recurring P0, **Neon FIRST inspects primary code & tests against `workflow/ROADMAP.md`**.
   - If `Codex read-only` is inventing off-roadmap micro-thresholds or moving the goalposts on a minor edge case, **Neon explicitly overrules/downgrades it to P2** with written rationale in `04_triage_decision.md` rather than looping forever.
2. **Step 2 — Direct `Neon Harness -> Codex gpt-6.3-astra @ ultra` Execution & P0 Repair (Max 2 Repair Cycles per P0)**:
   - **Neon ALWAYS owns the full plan, architectural spec, and harness** — NEVER surrender open-ended research strategy to Codex!
   - Neon writes a crisp **Surgical Harness Prompt** (`neon_astra_harness_prompt.md`) specifying:
     1. Exact feature/refactor spec or P0 IDs, failing assertions/reproduction commands, and root-cause hypothesis;
     2. On a retry (after 1st failed cycle or cyclic reopen, `p0_escalation.stage == "codex_astra_ultra"`): concise post-mortem of what the prior attempt already tried and why it failed or broke another invariant (so Astra does NOT repeat the same cycle);
     3. Neon's approved design & strict allowed file whitelist;
     4. Hard ban on modifying `workflow/ROADMAP.md` core thesis, deleting tests/features, or adding unapproved thresholds;
     5. Exact verification & full-regression command(s) Astra must pass before returning diff + proof to Neon.
   - Dispatch **`gpt-6.3-astra` at `ultra` effort (`workspace-write`)** via the unified isolated Codex pool (tag `--fixer codex_astra_ultra` on `record-round` when repairing a P0):
     ```bash
     wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/loop_controller.py" run-codex "<wsl_project_root>" --loop-type code --sandbox workspace-write --model gpt-6.3-astra --effort ultra --prompt-file "<neon_astra_harness_prompt.md>" -o "<codex_astra_fix_report.md>"'
     ```
   - After Astra finishes, **Neon independently verifies `git diff`, `ROADMAP.md` compliance, and full tests**, then runs a separate clean `read-only` confirmation pass (`gpt-6.3-astra @ ultra`) before proceeding to `6.3 Astra Pro` / `check-pre-experiment`.
3. **Step 3 — Stage-2 Circuit Breaker After 2 Failed Astra P0 Cycles (`Auto strategic_fork -> ChatGPT Web 6.3 Astra Pro / Human`)**:
   - If **`Neon Harness + Codex gpt-6.3-astra (ultra)`** fails **2 consecutive repair cycles** to clear the P0 (`loop_controller.py` automatically transitions to `p0_escalation.stage == "architectural_escalation"` and **auto-pauses the loop with `strategic_fork`**):
     - **STOP brute-force patching completely** (do NOT loop Astra a 3rd time!).
     - This signals an underlying mathematical/architectural contradiction or an irreconcilable reviewer dispute. Neon packages a concise conflict brief (root conflict + what Neon Harness & Astra already tried + `workflow/ROADMAP.md` north star) and escalates to **ChatGPT Web `6.3 Astra Pro`** (`max`) for architectural consultation OR pauses to ask the user for a strategic decision.
   - Once P0s clear to `0`, escalation resets automatically to `normal`.

### Parallel Fan-Out Protocol — Scheme A (Neon -> Concurrent Codex `gpt-6.3-astra @ ultra` CLI, ZERO `/swarm` Workers)

To conserve Gemini subscription quota strictly for the main Neon Hub (harness, architecture, triage, paper prose), **DO NOT spawn ANY `/swarm` workers** (`Gemini Carbon`, `Gemini Hydrogen`, `Gemini Neon`, or `Claude`). Whenever a task benefits from parallel execution (multi-angle read-only scouting, log diagnostics, independent forensic checks, or parallel multi-hypothesis coding/ablations), execute **Scheme A** directly from Neon:

1. **Zero-Swarm-Worker Quota Guard (ALL Gemini & Claude Models)**:
   - **NEVER** call `swarm(action="add", ...)` with ANY Gemini (`Carbon` / `Hydrogen` / `Neon`) or `Claude` model — even if the user's message invokes `/swarm` or asks for parallel scouts/workers, translate that directly into **parallel `Codex gpt-6.3-astra @ ultra` CLI** background tasks unless the user explicitly says *"force Gemini swarm workers"*.
   - All concurrent Codex CLI runs route automatically through `~/.codex-accounts/*` with atomic per-job quota reservations (`codex_account_router.py`), protecting Gemini's quota completely.
2. **Mode 1 — Parallel Read-Only Scouting / Log Diagnostics / Independent Audits (No Worktree Needed)**:
   - Write 2–4 crisp, non-overlapping prompt files (`<batch_dir>/scout_1.md`, `scout_2.md`, ...) specifying exact paths/questions and required output report format.
   - Launch them concurrently in the **SAME turn** as background `run_command`s (`WaitMsBeforeAsync=500`, `NotificationTimeoutSeconds=600`–`1200`), then **END THE TURN (call no more tools)** to wait at **ZERO LLM turns**:
     ```bash
     wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/loop_controller.py" run-codex "<wsl_project_root>" --loop-type code --sandbox read-only --model gpt-6.3-astra --effort ultra --prompt-file "<batch_dir>/scout_1.md" -o "<batch_dir>/scout_1_report.md"'
     wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/loop_controller.py" run-codex "<wsl_project_root>" --loop-type code --sandbox read-only --model gpt-6.3-astra --effort ultra --prompt-file "<batch_dir>/scout_2.md" -o "<batch_dir>/scout_2_report.md"'
     ```
     *(For quick non-loop workspaces without `loop_state_code.json`, invoke routed WSL `codex exec --sandbox read-only -m gpt-6.3-astra -c model_reasoning_effort="ultra" -o "<report.md>" - < "<prompt.md>"` directly.)*
3. **Mode 2 — Parallel Multi-Hypothesis Coding / Disjoint Module Builds (Isolated `git worktree`s)**:
   - Create isolated worktrees so parallel writers NEVER collide on the same working tree:
     ```bash
     wsl -- bash -lc 'git -C "<wsl_project_root>" worktree add "<wt_1>" -b "work/<slug_1>" HEAD && git -C "<wsl_project_root>" worktree add "<wt_2>" -b "work/<slug_2>" HEAD'
     ```
   - Write a dedicated **Neon Surgical Harness Prompt** for each branch (exact goal, allowed file whitelist, anti-drift ban, exact test command), launch concurrent background `run_command`s (`WaitMsBeforeAsync=500`, `NotificationTimeoutSeconds=900`–`1800`) targeting each worktree (`--sandbox workspace-write --model gpt-6.3-astra --effort ultra`), and **END THE TURN** to sleep at zero LLM turns.
   - As tasks finish, Neon inspects diffs/tests across all worktrees, cherry-picks/merges the verified winner(s) into the main workspace, removes temporary worktrees (`git worktree remove`), and applies Decision 2A (Review Router).
4. **Watchdog & Wait Discipline (Zero Wasted Turns)**:
   - Waiting on background `run_command` Codex CLI tasks, `relay_cli.py poll --wait`, or remote `scheduler wait-for` batches wakes Neon automatically via completion notification + `NotificationTimeoutSeconds` — **do NOT spin polling loops and NEVER call `swarm_wait`**.
   - Only if a rare lightweight Antigravity `invoke_subagent` is active (e.g., ephemeral JPEG visual inspection in `paper-writing-relay` — strictly non-Claude, non-Carbon), arm a 5-min watchdog (`schedule(DurationSeconds=300, TimerCondition="any", ...)`) and inspect via `subagent_watchdog.py --stale-min 5 --alerts-only`.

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

#### Pre-Launch Canary, Anti-Fragile Remote Ops & Destructive-Cleanup Hard Guards (防白跑、防失联、防误删)
1. **1-Item End-to-End Canary Before Overnight / Multi-Hour Jobs**: Before submitting any overnight Slurm/GPU/CPU batch or multi-hour sweep, run a **1-item end-to-end canary** on the real target environment/node (verifying YAML/data paths, permissions, checkpoint/result serialization, and post-processor/verifier execution) so a silent path/config typo NEVER wastes a full night.
2. **NEVER Pin External Tool-Repo SHAs Inside Experiment Verifiers**: Seal and verify ONLY the **project repo's own** `HEAD` commit + frozen data/result manifests — **NEVER** hardcode SHA-256 pins of external utility scripts (`loop_controller.py`, `codex_account_router.py`, `~/.local/bin/codex`) that other concurrent conversations legitimately update during multi-hour runs.
3. **Remote Large-Asset Staging (`> 1 GB`), Resumable Crash/Reboot Watchdog & Shared-Cluster Compliance**:
   - Download/extract large datasets/weights (`> 1 GB`) **directly on the remote GPU/CPU cluster node** — NEVER funnel hundreds of GB through local laptop proxy/disk.
   - Any multi-hour download or remote pipeline (`> 1h`) MUST use atomic `.part`/checkpoint resume plus a lightweight stall/reboot auto-recovery watchdog (`cron`/supervisor checking stale state mtime and exiting cleanly once done).
   - On managed Slurm clusters, ALWAYS submit via standard user-level `sbatch`/`srun` (or user-space pilot lease); NEVER bypass Slurm via direct SSH onto compute nodes or touch system daemons.
4. **Zero-Silent-Retry Budget Accounting**: In live LLM/API experiments, NEVER delete a failed/pending call receipt and silently re-run off the books — lock the partial state and account for every billed/attempted call honestly in the budget ledger.
5. **Destructive Worktree / Disk-Cleanup Hard Guard & Live-Data Durability (删 worktree 防误删红线)**:
   - **`git status --porcelain` (`dirty == 0`) NEVER proves a worktree or directory is safe to delete!** Paid live experiment results almost always sit in `.gitignore`d folders (`workflow/`, `results/`, `runs/`, `outputs/`, `logs/`, `checkpoints/`).
   - Before ANY `git worktree remove` or disk cleanup, MUST check: (a) `git status --ignored -s` and `du -sh` of all ignored data/workflow subdirectories, (b) active locks / `loop_state_*.json` (`status == "running"`) / live processes, and (c) recent file mtimes (`< 14 days`). **NEVER delete any worktree containing ignored experiment data without listing the exact ignored inventory and obtaining explicit user confirmation!**
   - **Live-Experiment Durability**: Never keep hours of paid live experiment ledgers solely inside a `.gitignore`d disposable `.worktrees/<name>/` directory — mirror/archive raw receipts outside `.worktrees/` or promptly commit lightweight verified manifest/summary ledgers.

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
  3. **Equivalence-Preserving Optimization**: Fix bottlenecks via **`Neon Harness -> Codex gpt-6.3-astra @ ultra` (`workspace-write`, primary)** or Neon direct edit. **STRICT SCIENTIFIC INTEGRITY BAN**: NEVER "speed up" by deleting tests, shrinking coverage/seeds/horizons without approval, relaxing numerical tolerances, or short-circuiting real computation!
  4. **Verify Equivalence & Record Speedup**: Re-run the exact same timed local test + full regression suite; confirm 0 behavioral/numerical regressions and record `--perf-detour-applied --perf-before-seconds <old> --local-test-seconds <new> --perf-profile-file "<batch_dir>/perf_cprofile_top.txt"` on `record-round`.
  5. **Resume Original Loop**: Once runtime drops back under threshold, immediately resume the interrupted main research/code loop step along `workflow/ROADMAP.md` with zero drift.
- **Anti-Loop Cap (`max_perf_detour_attempts = 2`)**: If **2 consecutive** optimization detours still leave runtime `>= 1200s` (`perf_detour.stage == "perf_escalation"`), STOP repeating trivial `cProfile` loops — escalate to algorithmic/vectorization/Cython-Numba redesign (`Neon Harness -> Codex gpt-6.3-astra @ ultra`), offload to remote `scheduler` GPU/CPU cluster, OR if profiling proves remaining cost is mathematically irreducible at current scale, document it with `--perf-irreducible-reason "..."` (or raise `--perf-detour-threshold-seconds`) and resume the main loop.

## 3. True `while`-Loop Orchestration, Zero-Turn Web Wait & Anti-Interrupt Rules

A research campaign is a self-propelled **`while should_continue:` loop**, NOT a fixed linear todo list:
- **NEVER** create a hardcoded fixed-round `update_steps` checklist (e.g. "Step 1: Round 1, Step 2: Round 2, Step 3: Done") while an active loop is running.
- Use `update_focus` to reflect the live active step (e.g. `"Neon Harness + Codex 6.3 Astra implementing ablation"`, `"Codex 6.3 Astra read-only forensic audit"`, `"Waiting for ChatGPT 6.3 Astra Pro review"`).
- **Auto-Commit & Auto-Push Authorized by Default**: The user has explicitly pre-authorized automatic `git commit` & `git push` before web review handoffs (`auto_push: true`). Stage ONLY scoped changes for the active project (NEVER commit secrets, giant binary dumps, or frozen unrelated directories such as Paper 1). If the parent repo's current branch holds unrelated or frozen uncommitted changes, create/use a dedicated branch in the same repo (e.g., `paper2/<subproject>` or `auto/<project>`), `git add` ONLY the active subproject paths, `commit`, and `push -u origin <branch>` — never skip pushing just because unrelated parent-repo files are dirty.
- **Zero-Turn-Burn Wait for ChatGPT `6.3 Astra Pro` / Gemini Web (CRITICAL)**: Always use `timeout_sec=2400` (40 min, relay default) on `web_relay_send` / `relay_cli.py send`, and NEVER spin `web_relay_poll(wait_seconds=20)` 60+ times in a loop during a 20–35+ min Pro run (wastes context/turns and risks turn-limit stops!). Right after `web_relay_send` returns `job_id`, launch **ONE** background `run_command` (`WaitMsBeforeAsync=5000`, `NotificationTimeoutSeconds=2450`) and **END THE TURN (call no more tools)**:
  ```bash
  wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/relay_cli.py" poll <job_id> --wait --exit-on-human'
  ```
  Antigravity sleeps at **ZERO LLM turns** and automatically wakes Neon when `done` (exit 0) or `waiting_human` (exit 2)!
- **Anti-Polite-Stop Rule (Keep Self-Propelled!)**: After `loop_controller.py record-round` returns `should_continue == true` (and NO genuine pause gate triggered: `strategic_fork`, `ping_pong`, `a user-requested reminder`, `all_profiles_downgraded`, `waiting_human`, or `pause_before_large_experiment`), **NEVER stop to politely summarize and ask "Should I continue to the next round?"** Immediately call `next-round` and launch the next step's **Neon Harness → Codex `gpt-6.3-astra @ ultra`** implementation/fix, `read-only` Codex audit, or Web `6.3 Astra Pro` review in the SAME turn so execution never stalls!
- **Anti-Image-Upload-Bloat Rule (防主脑上下文图片百轮重传)**: NEVER bulk-`read_file` (`> 3–5`) high-res PNG plots/PDF page renders directly inside a long-running main Neon conversation (every subsequent turn re-uploads all images left in context, burning tens of GB of proxy upload traffic!). For bulk local visual checks, spawn a **short-lived isolated `subagent`** reading **96–110 DPI JPEGs** and returning ONLY a plain-text report to Neon; for routine web reviews, send text-only `.md`/`.tex` (without image binaries).
- **Atomic Round Boundary**: Even when human intervention triggers (`ping_pong`, `strategic_fork`, `pause_each_round`, or a reminder expressly requested by the user), finish recording the current round cleanly before pausing so the user can `stop` (`loop_controller.py stop`) or `resume` (`loop_controller.py resume`).

## 4. Legacy / Existing Conversation CLI Compatibility

When running in an older conversation without `web-md-relay` / `codex` MCP tools loaded, use the 100%-equivalent WSL CLI tools via `run_command` (the installer links `$HOME/.aris/relay-dir` to `<repo>/mcp-servers/web-md-relay`):
```bash
RELAY_DIR="$HOME/.aris/relay-dir"
# Create & auto-bind standardized project+task thread with max effort (opens in same Chrome window):
python3 "$RELAY_DIR/relay_cli.py" new-thread --site chatgpt --project "<workspace>" --task-type code --model "6.3 Astra Pro" --effort max
python3 "$RELAY_DIR/relay_cli.py" new-thread --site gemini  --project "<workspace>" --task-type paper --model "Neon"  --effort max
# Send / Read / Rollover (auto-downloads & auto-extracts .zip attachments; default timeout 2400s = 40 min):
python3 "$RELAY_DIR/relay_cli.py" send -a <alias> -f <in.md> -p "<prompt>" -o <out.md> --download-attachments --attachments-dir <att_dir> --timeout-sec 2400 --wait
python3 "$RELAY_DIR/relay_cli.py" read-last -a <alias> -o <out.md> --download-attachments --attachments-dir <att_dir>
python3 "$RELAY_DIR/relay_cli.py" rollover <alias> --expected-model "6.3 Astra Pro"
# Local Codex (read-only audit OR Neon-harnessed primary workspace-write build/fix; auto-routed across ~/.codex-accounts/*):
python3 "$RELAY_DIR/loop_controller.py" run-codex "<wsl_project_root>" --prompt-file <prompt.md> -o <codex_out.md>
python3 "$RELAY_DIR/loop_controller.py" run-codex "<wsl_project_root>" --loop-type code --sandbox workspace-write --model gpt-6.3-astra --effort ultra --prompt-file <neon_astra_harness_prompt.md> -o <astra_fix_report.md>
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
  - Neon Hub & Harness + Codex **`gpt-6.3-astra @ ultra`** (`workspace-write` primary coder/fixer under Neon Harness + separate `read-only` forensic auditor) + ChatGPT Web `6.3 Astra Pro` max (or Gemini Web `Neon` max for Paper Loop);
  - preserve the actual authorized round ceiling and set `remind_after_rounds=0` for continuous tasks unless requested, Dual-Model Convergence Gate (`P0=0`, `P1=0`, no new required direction, `disagreement=aligned`, `goal_achieved=True`, valid `commit_sha`, `tests_verified=True`, SHA256-verified evidence).
- **Only ask 1–2 brief questions** if the project is `GREENFIELD` (zero plan, zero code, unclear objective) or if the user explicitly asks to customize models/limits.

Configure a new workflow only. For ongoing work keep existing settings and the full remaining allowance. Supply the original user limit for `AUTHORIZED_ROUNDS`. For an explicitly open-ended assignment without a numerical limit, replace `--max-rounds "$AUTHORIZED_ROUNDS"` with `--continuous`. The controller advances the local storage window automatically. Keep all scope, cost, sample and compute limits. Never replace an existing ledger.
```bash
LOOP_CLI="$HOME/.aris/relay-dir/loop_controller.py"
python3 "$LOOP_CLI" configure "<current_workspace_path>" \
  --loop-type <code|paper> \
  --code-model gpt-6.3-astra --code-effort ultra --analysis-model Neon \
  --codex-model gpt-6.3-astra --codex-effort ultra \
  --web-alias "<project>-<code|paper>-<gpt|gemini>" \
  --web-model "<6.3 Astra Pro|Neon>" --web-effort max \
  --max-rounds "$AUTHORIZED_ROUNDS" --remind-after-rounds 0 [--pause-each-round] [--target-venue "..."] [--anchor "..."]
```

## 6. Per-Round Tracking, Artifact Flowback & Automatic Thread Rollover

1. **Open Round & Load Roadmap/Open-Issue Anchor**:
   ```bash
   wsl -d Ubuntu-22.04 -- python3 "$LOOP_CLI" next-round "<current_workspace_path>" --loop-type <code|paper> --slug "<slug>"
   ```
   Read `00_round_prompt_injection.md` for `workflow/ROADMAP.md` alignment and open items.
2. **Execute Adaptively Under Neon's Two Routers (Section 2)**:
   - Every time `web-md-relay` is invoked, it saves BOTH full web reply Markdown (`03_web_diagnosis.md` / `03_web_review.md`) AND every attachment, **automatically extracting all `.zip` bundles into `attachments/<stem>_extracted/` with SHA256 verification**; Neon ingests ALL reply + attachment/unzipped files + any Codex audit before making triage & routing decisions (`04_triage_decision.md`).
   - **ChatGPT Broken Attachment-Link Auto Backup-Link Recovery**: If ChatGPT Web outputs a broken/expired `.md`/`.zip` download link (dead `sandbox:/mnt/data/...`, HTTP 404/0B/HTML error, or download click yielding no file), `web-md-relay` (`auto_retry_broken_downloads=true` by default on `web_relay_send`) preserves the full original `6.3 Astra Pro` reply and automatically sends ONE short follow-up in the same thread requesting a backup download link (`backup_link_requested=true`). If `attachment_download_failed=true` still persists (or after read-only `web_relay_read_last`), immediately send a short follow-up in the same ChatGPT thread asking for a backup download link before triaging.
   - **Silent `6.3 Astra Pro` Downgrade Guard & Cross-Profile Auto-Failover WITH Context Carryover**: ChatGPT Web may silently hit its `6.3 Astra Pro` limit and downgrade to a fast/cheaper model (~1–3 min reply instead of typical 10–25+ min `6.3 Astra Pro` thinking). Always inspect `model_downgrade_suspected`, `model_downgrade_severity`, `model_label`, `turn_model_slug`, `thinking_sec`, `elapsed_sec`, `downgrade_notice`, `failover_recommended`, and `alternate_profiles`. If `model_downgrade_suspected == true`, **NEVER accept it as a genuine `6.3 Astra Pro` verdict or close a milestone on it**:
     - If `failover_recommended == true` (another healthy ChatGPT Pro Chrome profile is online, max 1 retry per healthy profile):
       1. **Mandatory Context Carryover**: Write a self-contained `workflow/05_handoff/batch_NNN_rollover/01_account_switch_brief.md` (distilling `workflow/ROADMAP.md`, public repo URL, prior valid rounds' settled conclusions & open P0/P1 checklist — excluding the discarded downgraded reply — and this round's target); if Round 1 Turn 1, resend the full self-contained original package.
       2. Call `web_relay_rollover(alias=..., expected_model="6.3 Astra Pro", switch_profile=true, reason="model_downgrade_failover")` (puts degraded profile in 3h cooldown, switches to the healthy alternate Chrome profile on clean `https://chatgpt.com/` so private Project URLs never 404 across accounts, selects `6.3 Astra Pro` max, and rebinds the alias).
       3. Resend `[01_account_switch_brief.md, <current_key_docs...>]` via `web_relay_send` with `download_attachments=true`.
     - If NO healthy alternate Chrome profile remains: pause and alert the user with exact telemetry to switch ChatGPT Pro account manually before retrying.
   - Intermediate rounds do **not** require running both Codex and Web Pro mechanically on tiny `< 150`-line mechanical edits — Neon invokes whichever reviewer(s) and fixer(s) fit the round's actual risk. However, **Post-Build builds (`>= 300` code lines or `>= 150` core/runner lines) and ALL Pre-Live-Experiment gates (`pilot` / `confirmation` / `large_sweep`) MUST pass `loop_controller.py check-pre-experiment`** before burning live compute/tokens, and final convergence / confirmation matrices always require dual-model sign-off.
   - Pause for the user ONLY after finishing a round when a genuine research decision arises (strategic fork, ping-pong disagreement, roadmap pivot, explicit user reminder, budget exhaustion, or final convergence sign-off).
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
- **Supreme Operator Manual Selection & Anti-Hidden-Override Rule (硬红线)**: The operator's manual account choice (`tui-top` / `codex_account_router.py pin <alias_or_email>` -> `manual_override.json`, default `mode=priority, transition=next-gap`) is **STRICTLY the highest-precedence routing decision** across CLI and Desktop (`manual_override` > AUTO-only `thread_routes` > AUTO-only `resume_policy` > AUTO-only `CODEX_ROUTER_ACCOUNT` / workspace pin > Wave-SRPT auto-scheduler; only physical CLI `resume <thread_id>` files and `priority`-mode 100%-exhausted paid-credit spill-over remain). **NEVER** write experiment runners, benchmark wrappers, or helper scripts that hardcode a specific account alias, set `CODEX_ROUTER_ACCOUNT`, set `CODEX_ROUTER_DISABLED=1`, or build temporary/shadow `CODEX_ACCOUNTS_ROOT` directories symlinking/copying a single profile from `~/.codex-accounts` to bypass the operator's global choice (the router also actively redirects shadow pools back to `~/.codex-accounts`). Restore pure auto-optimization anytime via `unpin` or `tui-top` `AUTO`.
- **Task Continuity & Quiet-Window Account Switching**: Running tasks and `resume`/`fork`/`codex-reply` threads stay strictly pinned (`threadId -> alias`) and never switch mid-task. Additionally, **Quiet-Window Stickiness** (`CODEX_ROUTER_QUIET_SWITCH_SEC=180`s) prevents rotating away from the currently active account mid-burst (e.g., between two consecutive benchmark questions or right after an in-place voucher reset while Codex CLI tasks are still actively firing); account rotation happens cleanly only during a genuine quiet gap (`0` live Codex CLI reservations AND `>= 3 min` idle — e.g., during Web `6.3 Astra Pro` review), unless the active account is truly exhausted with no available auto-redeem and must fail over to avoid paid Credits.
- **Two-Stage Voucher Policy (Manual Primary + Guarded Auto-Redeem Safety Net)** backed by fsynced `consume_tx.json`, 6h per-account cooldown, in-lock full-pool fresh re-probe, and bound `auth_epoch`:
  - **Trigger A (`ALL_ACCOUNTS_EXHAUSTED_BACKUP`)**: All accounts hit `0%` free quota AND earliest dual-window recovery across all accounts is `>= 24h` (candidate reset `>= 36h`) AND demand `>= 0.25w` AND candidate `>= 97%` used (or `ordinaryUsageAllowed=false` with `>= 50%`) with known-expiry available voucher.
  - **Trigger B (`IMMINENT_VOUCHER_DEATH_RESCUE`)**: Any drained account (`0%` free-guard remaining: `used >= 97%` or `ordinaryUsageAllowed=false` with `>= 50%`) has a voucher expiring within **`<= 5 days (120h)`** while its natural reset is `>= 36h` away and demand `>= 0.25w` — automatically consumes the **earliest-expiring** available voucher (independent of peer quota/reset).
  - Toggle pool-wide persistent policy anytime via `codex_account_router.py pool-policy <enable|disable|status>`; explicit per-workspace revocations always override `*`.
