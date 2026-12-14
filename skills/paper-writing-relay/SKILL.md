---
name: paper-writing-relay
description: >-
  Adaptive Neon-Hub paper writing, revision, and pre-submission polish workflow for Antigravity
  (supports English LaTeX top journals/conferences, standard journals, and Chinese degree theses
  in .docx/XeLaTeX). Combines original ARIS rigor (Claims-Evidence Matrix, Launch Mindset,
  Acceptance Contract, zero-context claim/citation audits, Kill-Argument) with battle-tested
  division of labor: Gemini Neon owns prose drafting, cross-section cohesion ("不拧巴/牵一发动全身"),
  and misjudgment triage; Gemini Web Neon Max audits narrative/3-referee panel/de-AI/code-agent
  scars and rendered PDF page-by-page visuals; Codex (read-only ONLY) verifies raw-ledger numbers,
  DBLP/CrossRef 3-layer citations, and reproducibility packages; ChatGPT Web 6.3 Astra Pro Max runs
  optional Tier-S Kill-Argument / proof stress-tests. Seamlessly hands off from
  research-relay-workflow upon code_stage_complete.
---

# Adaptive Paper Writing Relay (`paper-writing-relay`)

> **Core Constitution — Empirical Model Strengths, Blind Spots & Prose-vs-Truth Division of Labor (各模型实战优势、局限与文理分离铁律)**
> 1. **Gemini Neon (Antigravity Main Brain — SOLE Author & Triage Judge)**:
>    - *Strengths*: Ultra-long context keeps the full `ROADMAP.md` & narrative spine intact; excels at coherent drafting, cross-section harmony ("不拧巴/牵一发动全身"), multi-anchor synthesis, and balancing conflicting critiques.
>    - *Blind spots*: Optimism and big-picture sweeps can **prematurely declare issues closed** or overlook subtle raw-ledger / seed-pairing / timing-mixup discrepancies -> MUST verify numbers & citations via Track B before sign-off.
> 2. **Gemini Web `Neon` Max (`<project>-paper-gemini` — Prose, Structure, De-AI & PDF Visual Reviewer)**:
>    - *Strengths*: Reads full drafts + **rendered PDFs** cleanly; top-tier at simulated 3-referee panels, exemplar distribution alignment, de-AI / code-agent-scar magnifying glass sweeps, and page-by-page PDF visual/layout defect hunting.
>    - *Blind spots*: Lacks direct local code/raw-data access, so it can **misjudge results when reading only the manuscript** (and occasionally miss raw-ledger mismatches) -> Neon ALWAYS cross-checks its critiques against local code/data before editing.
> 3. **Codex Local (`read-only` ONLY — Zero-Context Ground-Truth Auditor)**:
>    - *Strengths*: Direct WSL access to raw JSON/CSV/logs, Lean proofs, anonymous reproducibility packages, and DBLP/arXiv metadata; cold, meticulous verifier of numbers, CIs, seed pairing, and 3-layer citations.
>    - *Blind spots*: Easily trapped in local pedantry/nitpicking, drifts off main story, and produces stiff/choppy prose patches ("拧巴") if allowed to edit text -> **Codex prose review & `workspace-write` are strictly DISABLED in Paper Loop.**
> 4. **ChatGPT Web `6.3 Astra Pro` Max (Same Project Session by Default — Optional Tier-S Kill-Argument & Deep Soundness Gate)**:
>    - *Strengths*: Deepest theoretical/methodological soundness and hostile Kill-Argument pressure-testing; reusing the project's existing ChatGPT session retains full historical evolution and catches contradictions against sealed findings.
>    - *Blind spots*: Slow (5–25 min), **strongly tends to be overly conservative** (pushes scope cuts / worst-case warnings), produces stiff prose & unattractive figures if asked to draft or draw, and lacks full local files -> acts strictly as worst-case advisor while Neon keeps final triage authority.

Load supporting protocols on demand (do NOT dump them blindly into context):
- Venue tiers, page limits, LaTeX & `.docx` thesis rules: `references/venue-tiers-and-formats.md`
- Launch Mindset, anti-拧巴 cohesion, terminology/symbol hygiene, & de-AI / code-agent-scar magnifying glass: `references/writing-craft-and-de-ai.md`
- Gemini Web review / PDF visual scan prompts, Codex read-only truth & citation audit prompts, GPT-6.3 Astra Pro Kill-Argument, & 3-channel figure workflow: `references/audit-and-figure-protocols.md`

---

## 0. Zero-Friction Startup & Smart Entry-Point Auto-Detection

Users invoke this skill at ANY stage (right after `code_stage_complete` in `research-relay-workflow`, while GPUs are still queued, with an existing LaTeX draft, with an advisor-annotated `.docx`, or with reviewer reports). **NEVER interrogate the user with a multi-question wizard when workspace files already tell you the state.**

### Step 0A — Silent Context Scan
Before asking anything, inspect:
1. **Origin Genesis / First-Principles Idea Docs & Cross-Platform Human–AI Brainstorming Sparks (EVEN IF OLDEST DATES!)**:
   - **Local Repo Docs**: Scan `initial thought/`, `markdown/`, `md/`, `docs/`, `workflow/03_diagnosis/*/03_web_*.md`, and root files matching `*initial*`, `*thought*`, `*roadmap*`, `*answer*`, `*idea*`, `*vision*`, `*构想*`, `Gemini.md`, `Claude.md`.
   - **Antigravity & Local App Chat Logs**: Search earliest same-project Antigravity conversation transcripts (`<appDataDir>/brain/*/.system_generated/logs/transcript.jsonl`), brain artifacts (`*.md`), AND local Codex/ChatGPT Desktop App sessions (`~/.codex/sessions/`, `~/.codex-accounts/*/sessions/`) when the user references a local App thread.
   - **Same-Project ChatGPT Web & Gemini Web Chats**: Check `web_relay_status` / `web_relay_list_tabs` for bound or open same-project ChatGPT Project folders & Gemini Web ideation threads (plus `previous_threads`); pull early brainstorming sparks via `web-md-relay` (or `browser` subagent if early chats live only on the web). Focus on **co-created human–AI intellectual sparks** (both user intuitions and AI-co-evolved conceptual leaps, NOT restricted to only user or only AI turns) before late-stage bug-fix logs obscured the soul.
   - **Multi-Paper Sibling Isolation & Grounded Differentiation**: When multiple papers share a parent repo (e.g., Papers 1–5), verify `git diff` touches **0 bytes** in frozen sibling paper directories; whenever asking Web reviewers to verify novelty or non-overlap against a sibling paper, **ALWAYS attach that sibling paper's actual PDF/tex/summary + branch URL** (never just its title!).
2. `workflow/ROADMAP.md`, `workflow/loop_state_code.json`, `workflow/loop_state_paper.json`, and the latest `workflow/03_diagnosis/batch_*/` sign-off reports (e.g., `code_stage_complete` scope boundaries like "revised Option B").
3. Existing manuscript assets: `paper/`, `*.tex`, `*.bib`, `*.docx`, compiled `*.pdf`, `figures/`, raw result ledgers (`results/`, `outputs/`, `docs/evidence/`, `*.json`, `*.csv`), and any reference/exemplar folders (`reference/`, `reference thesis/`, advisor-annotated `.docx`).
4. Existing web bindings via `web_relay_status` (reuse `<project>-paper-gemini` if already bound; also note any bound `chatgpt` alias for optional Tier-S Kill-Argument).

### Step 0B — Auto-Detect Entry Point & Ask ONLY Truly Missing Essentials
Only if **target venue/tier** or **style/format anchors** cannot be inferred from chat/files, ask at most **1–2 crisp numbered questions** (e.g. venue tier + exemplar/house-style anchor). Otherwise announce the detected state in 1–2 lines and start immediately:

| Detected Entry State | Immediate First Action |
| :--- | :--- |
| **`CODE_SIGNED_OFF`** — Code loop reached `code_stage_complete` (or final experiment ledgers exist), no manuscript yet | Ingest `workflow/ROADMAP.md` + final code sign-off scope boundaries + raw ledgers -> execute **Stage 1** (`PAPER_PLAN.md` + `PAPER_ACCEPTANCE_CONTRACT.md` + `TERMINOLOGY_AND_SYMBOLS.md`) -> proceed straight to **Stage 2–3**. |
| **`EXPERIMENTS_RUNNING`** — User wants to start drafting while GPUs/jobs are still running | Build `PAPER_PLAN.md`, notation, theory/method, related work, and figure scripts using explicit `<!-- DATA_NEEDED: SLOT_ID — description -->` markers (ZERO fabricated numbers); fill slots when logs arrive. |
| **`DRAFT_OR_PRE_SUBMISSION`** — Existing `.tex` or `.docx` draft ready for audit/upgrade | Run **Stage 4** (clean compile if LaTeX) -> jump straight into **Stage 5** (Dual-Track Audit: Gemini Web full-draft/PDF scan + Codex read-only numeric/citation truth audit) -> **Stage 6** Neon triage & cohesive fixes. |
| **`ADVISOR_OR_WEB_FEEDBACK`** — User uploaded advisor-annotated `.docx`, Gemini/GPT review `.md`, or peer-review comments | Parse every comment -> upgrade advisor-approved section(s) to **Primary Anchor** -> triage every item (`TRUE_DEFECT` / `MISSING_EXPOSITION` / `REVIEWER_MISJUDGMENT` / `OVER_CONSERVATIVE_VETO`) -> execute **Stage 6** with full cross-chapter ripple updates ("牵一发动全身"). |
| **`REBUTTAL_OR_RESUBMIT`** — Peer review response or venue transfer | Freeze structure/numbers via explicit edit whitelist (`forbid_new_numbers`, `forbid_bib_mutation` when required), draft grounded `RESPONSE_TO_REVIEWERS.md` + minimal cohesive manuscript edits. |

### Step 0C — Configure `loop_controller.py` Silently for Paper Loop
Persist loop configuration without blocking on wizards:
```bash
# Assumes ~/.aris/relay-dir -> <repo>/mcp-servers/web-md-relay (auto-created by relay-kit/install_windows.ps1)
wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/loop_controller.py" configure "<wsl_project_root>" \
  --loop-type paper \
  --venue-tier <tier_s|tier_a|standard|thesis_cn> \
  --manuscript-format <latex|docx|markdown> \
  --target-venue "<e.g. Operations Research | JMLR | NeurIPS | IEEE TR-C | 中文博士/硕士学位论文>" \
  --analysis-model Neon --analysis-effort xhigh \
  --web-alias "<project>-paper-gemini" --web-model Neon --web-effort max \
  [--expert-anchor "<top_exemplar_1>" ...] \
  [--offline-anchor "<strong_related_paper_1>" ...] \
  [--anchor "<house_style_or_advisor_chapter>" ...] \
  [--enable-kill-argument] [--no-truth-audit] \
  --max-rounds 16 --remind-after-rounds 0'
```
> **Note**: In `paper` loop, `steps.codex_audit.enabled` stays `False` (Codex prose review is strictly disabled), while `steps.truth_audit` controls read-only local numeric/citation/repro verification.

---

## 1. Venue Tiers & Multi-Anchor Calibration (Read `references/venue-tiers-and-formats.md`)

NEVER apply one rigid bar to every manuscript. Calibrate rigor, page/chapter budgets, and required audits to the active tier:

| Tier | Representative Targets | Mandatory Audits Before Sign-Off | Default Bar & Focus |
| :--- | :--- | :--- | :--- |
| **`tier_s`** | OR, JMLR, NeurIPS, ICLR, ICML, SISC, Science/Nature family | Gemini Web 3-referee + De-AI + PDF visual scan; Codex read-only **full numeric ledger + 3-layer DBLP citation + anon repro/proof**; optional GPT-6.3 Astra Pro **Kill-Argument** | Zero overclaim, zero seed/split mismatch, airtight novelty vs closest 2–3 arXiv/published works, full appendix proofs. |
| **`tier_a`** | IEEE Trans (PAMI/ITS/TWC…), TR-C, TR-B, AAAI, ACL, CVPR | Gemini Web full review + De-AI + PDF visual scan; Codex read-only **numeric + citation** audit | Clear practical/methodological contribution, fair baselines, strict venue formatting (e.g. IEEE `\cite{}` + refs count toward page limit, non-anonymous). |
| **`standard`** | General SCI / domain conferences / technical reports | Gemini Web 1–2 round polish + PDF visual scan; lightweight Codex numeric/citation spot-check | Scientifically clean, readable, properly formatted; **do NOT stall publication with NeurIPS-Oral pedantry**. |
| **`thesis_cn`** | Chinese PhD / Master's Dissertation (`.docx` or XeLaTeX) | Gemini Web multi-anchor alignment + **Strict AIGC / De-Code-Agent Magnifying Glass** + rendered PDF page-by-page scan; Codex read-only **cross-chapter data/symbol/citation** check | Multi-chapter logical progression ("方法越复杂效果越应环环相扣"), Wikipedia/domain Chinese terminology, zero AI/agent scars, advisor-chapter anchor alignment. |

### Mandatory Anchor Set: **1–2 Experts + 4–8 Strong Offline Data** (Minimum ≥5 Papers, Quality Over Quantity)
Before writing OR doing a major structural audit of ANY paper or thesis, build a **distribution anchor set of at least 5 high-signal papers** (`references/venue-tiers-and-formats.md` §3):
1. **1–2 `Expert` Anchors** (`--expert-anchor`): Top published exemplars in the exact target venue/sub-field (or top research-group/university dissertations like `exemplar_thesis_1.pdf`, `exemplar_thesis_2.pdf`). Defines the gold-standard backbone, cadence, and visual polish.
2. **4–8 `Offline Data` Anchors** (`--offline-anchor`, **宁缺毋滥 — never pad with weak papers**) — **MANDATORY Dual-Source + Fine-Grained Sub-Category Discovery (BOTH sources MUST run; having local/GPT-6.3 Astra Pro papers NEVER exempts Neon from running fresh full-web search!)**:
   - **Source 1 (Project & GPT-6.3 Astra Pro / Gemini History Mining)**: Harvest existing `reference/` / `reference thesis/` / group papers AND mine all core strongly-related papers cited/compared in prior ChatGPT `6.3 Astra Pro` / Gemini diagnosis docs & chat logs (`workflow/03_diagnosis/`, `markdown/`, `ROADMAP.md`).
   - **Source 2 (Neon Fine-Grained Sub-Category Latest Web Search — ALWAYS REQUIRED)**:
     1. **First decompose into 3–4 concrete sub-categories (细分小类)** that pinpoint THIS project's exact mechanisms — **NEVER stop at one broad umbrella category** (e.g., do NOT just search "RSI" or "RL"; decompose into concrete technical sub-topics such as: (i) archive/tree-search self-improvement, (ii) hierarchical skill/cognitive graph evolution, (iii) executable world-model falsification & counterexample withdrawal, (iv) test-time memory utility & selective gating).
     2. **Search latest 2025–2026 papers for EVERY ONE of those 3–4 sub-categories** across arXiv / ICLR / NeurIPS / ICML / OR / JMLR / DBLP / Semantic Scholar (`search_web`) so fresh direct competitors missed in earlier chats are guaranteed to surface.
   - **Merge & Curate (`宁缺毋滥`)**: Deduplicate the union of Source 1 + Source 2, rank by topical proximity and venue authority, download real PDFs/LaTeX into `paper/anchors/`, and lock the strongest `1–2 Expert + 4–8 Offline Data`.
3. **Optional Overlays (`--anchor`)**: Personal **House-Style Anchor** (prior accepted paper like `prior_paper/paper.tex`) and **Advisor-Approved Anchor** (once the advisor marks up Chapter 1, promote it to highest-priority style & granularity anchor).

**Three Distribution Laws (Extract into `paper/DISTRIBUTION_PROFILE.md`)**:
- **In-Distribution Backbone (分布一致，允许框架内创新)**: You do NOT need to copy an Expert rigidly; innovate freely in method and story *inside* the target community's structural and stylistic distribution.
- **OOD Forbidden Zone (他们全都不做的事 = 默认禁区)**: If NONE of the 1–2 Experts + 4–8 Offline Data do something (e.g., putting `.py` filenames, internal version tags `v75`/`M10.2.1`, hash tables, defensive audit disclaimers, or `【】`/`「」` in the manuscript), treat it as out-of-distribution and **forbid it by default**.
- **Common-Support Structural Gap (他们普遍做了而我们没做的 = 显式标缺口)**: If Experts + Offline Data consistently include a structural element, baseline type, ablation, or visualization that our draft lacks, flag it explicitly as a structural gap (and emit `<!-- DATA_NEEDED: ... -->` or a separate gap list — never silently skip or fabricate).
- **Writer-Side Isolation**: Use anchors for distribution, structure, and Wikipedia/domain terminology calibration ONLY — NEVER copy prose/claims, and NEVER pass anchor profiles to Codex zero-context truth auditors.

---

## 2. End-to-End Writing & Revision Pipeline

### Stage 1: Origin Genesis, Distribution Profile, Narrative Blueprint & Terminology Lock
> **Three-Pillar Synthesis Law**: A landmark paper combines **`ORIGIN_GENESIS.md` (Soul — first-principles intellectual origin)** × **`DISTRIBUTION_PROFILE.md` (Form — 1–2 Expert + 4–8 Offline Data community norms & OOD bounds)** × **Sealed Raw Ledgers (Truth — honest empirical boundaries)**. NEVER merely imitate the 10 anchor papers like a soulless template!

Before writing substantial prose (or before editing an existing draft/thesis):
1. **Excavate `paper/ORIGIN_GENESIS.md` (第一性原理思想溯源 + 跨端人机共创 Spark 挖掘 — MANDATORY)**:
   - **Three-Channel Excavation (三路全掘，不止扫本地文件)**:
     1. **Local Earliest Docs**: Mine the project's **earliest** conceptual docs (`initial thought/`, `markdown/`, `md/`, `*roadmap*`, `*answer*`, `*idea*`, `*thought*`, `Gemini.md`, `Claude.md`, saved `03_web_*.md` — ignore recency bias!).
     2. **Antigravity Chat History**: Search same-project Antigravity `transcript.jsonl` / `transcript_full.jsonl` and early brain `.md` artifacts for early ideation and framing discussions.
     3. **Same-Project ChatGPT Web & Gemini Web Threads**: Search/inspect same-project **ChatGPT Project folders / threads** and **Gemini Web threads** (via `web_relay_status` / `web_relay_list_tabs` / `web_relay_read_last` / same-project web query, or `browser` subagent when early ideation threads are only on the web; skip cleanly if no web thread exists or inaccessible, never fabricate).
   - **What to Harvest — Co-Created "Sparks" (人机碰撞出的灵感火花，不限于人说或 AI 说)**:
     - Extract BOTH the user's raw intuitions, provocative questions, and domain analogies AND the AI's co-constructed conceptual leaps, unifying formalizations, and reframings — **whatever sparked the project's true originality** (e.g., worst-case robustness → generalizing uncertainty sets from aleatoric to epistemic identifiability → recursive decomposition into assumption chains → alternating optimization analogy like $\pi^* = \arg\max Q^*$), filtering out dry debugging/engineering chatter.
     - Tag each spark in `paper/ORIGIN_GENESIS.md` with its source (`local_doc` / `antigravity_chat` / `chatgpt_web` / `gemini_web`) and intended manuscript role (Intro hook / Method rationale / Discussion).
   - **Soul-vs-Claim Honesty Boundary**: Weave these sparks into the Introduction hook, Method design rationale, and Discussion so the paper carries unmistakable originality — while explicitly separating *guiding conceptual motivation / ideation sparks* from *empirically or mathematically verified claims* grounded in sealed ledgers & proofs (zero overclaiming!).
2. **Build `paper/DISTRIBUTION_PROFILE.md`** from the `1–2 Expert + 4–8 Offline Data` anchor set (3–4 sub-category web search + history mining: backbone skeleton, OOD forbidden list, common-support gap checklist, and canonical Wikipedia/domain terminology distribution).
   - **Audit-First Rule (for existing drafts / theses)**: When auditing an existing manuscript against the anchor distribution, **FIRST generate a pure systemic issue & gap report (`01_distribution_gap_audit.md`) WITHOUT modifying or rewriting any manuscript chapter yet**; apply edits only after triage/alignment!
3. **Distill Truth Boundaries**: Extract exact verified results, scope qualifiers (e.g. "revised Option B", forward-only fixes that do not retroactively alter legacy experiments), and negative-result attributions (theoretical limitation vs engineering artifact).
4. **Write `paper/PAPER_PLAN.md`**:
   - **One-Sentence Contribution Test**: If the core contribution cannot be stated in one falsifiable sentence, align framing with the user before drafting.
   - **Claims-Evidence Matrix**: Every headline claim maps to exact raw result files/tables/theorems; every experiment has an explicit argumentative duty.
   - **Section & Page Budget** calibrated to venue tier and `DISTRIBUTION_PROFILE.md`.
   - **Figure & Table Plan**: Categorized into `data_plot` / `architecture_vector` / `concept_intuition` / `comparison_table`.
   - **Gap Inventory**: Missing experiments/numbers recorded explicitly (in `GAP_REPORT` or inline `<!-- DATA_NEEDED: GAP_ID — description -->`) — NEVER fabricate.
5. **Write Lightweight `paper/PAPER_ACCEPTANCE_CONTRACT.md`** (10–15 checkable yes/no assertions — NO bloated SHA-hashing bureaucracy): every headline number traces to a raw file, required scope qualifiers appear in Abstract/Intro, zero OOD artifacts, page limit & anonymization rules hold, every figure is legible at print scale.
6. **Initialize `paper/TERMINOLOGY_AND_SYMBOLS.md`**: Canonical mapping of every concept calibrated against `DISTRIBUTION_PROFILE.md` + Wikipedia/domain conventions (one English term -> one Chinese term; e.g., `contraction mapping` -> `压缩映射`, never mixing `简易仿真/快速仿真/自建仿真`) and every math symbol (domain, meaning, first-defined section).

### Stage 2: Three-Channel Figure & Table Generation (Read `references/audit-and-figure-protocols.md`)
0. **Reuse-First Asset Audit**: Before generating from scratch, scan the repo & prior conversation artifacts for already-praised diagrams/specs (e.g., an approved wormhole architecture sketch or SVG/Mermaid diagram) to polish/vectorize rather than discarding winning visuals.
1. **Channel A — Data Plots & Tables (100% Grounded)**: Always generate from raw experiment logs / frozen ledgers via standalone reproducible Python scripts (`figures/gen_fig*.py`). Verify every plotted number against raw files; inspect rendered outputs for clipped labels, tiny fonts, or legend overlap BEFORE inserting.
2. **Channel B — Architecture / Pipeline / Workflow Diagrams**: Keep clean, concise, and non-redundant (if pseudocode already details exact steps, keep the diagram high-level or drop redundant boxes; remove cluttered fills/colors when advisor or journal style prefers minimalist vector graphics). Prefer deterministic **SVG/PDF (`figure-spec` JSON→SVG or clean TikZ/matplotlib vector)** over noisy raster drawings.
3. **Channel C — Concept / Intuition Figures (Dual-Prompt A/B with `gpt-image-2.6` / `image-generator`)**: When a hero visual abstract or intuition diagram elevates the paper, draft two contrasting prompts (one paper-grounded from Neon, one clean visual-metaphor variant), render via **`gpt-image-2.6`** (loading credentials strictly from local `~/.aris/image_api.env` or `GPT_IMAGE_*` env vars — NEVER hardcoding keys in repo files) and/or Antigravity `image-generator`, and let the user pick per figure.

### Stage 2.5: Paper-Driven Supplementary Experiment Bridge (成文补实验闭环 — `scheduler` / Local Multi-Worker)
When `PAPER_PLAN.md` (`<!-- DATA_NEEDED: GAP_ID -->`), a 3-referee simulation, or a Kill-Argument audit legitimately requires new paper-scale ablations, multi-seed confirmations, or scaling curves:
1. **Confirm Only When Needed**: If the supplementary sweep is large or expands scope (and not already pre-authorized), briefly confirm the exact experiment grid & cost with the user (`1–2` lines); never stall for small already-approved runs.
2. **Route by Compute Topology** (full protocol in `references/audit-and-figure-protocols.md` §4):
   - **Local Multi-Agent / CLI Special Cases**: Run locally with bounded concurrency via `~/.codex-accounts/*`, writing frozen raw ledgers.
   - **Standard GPU / CPU Server Experiments**: Dispatch via **`scheduler` MCP** (`submit_task`, `cpu_plan`, `submit_cpu_batch`, `dispatch`, `status`, `doctor`, `task_log`) + WSL `scheduler.py` (`submit-jsonl`, `wait-for`) using POSIX paths, `--ckpt-dir` + `--resume-flag`, and `--result-dir` (never call unfiltered `queue_dump()`).
3. **Zero-Turn Background Wait & Automatic Paper Flowback**:
   - Launch ONE background `run_command` (`WaitMsBeforeAsync=5000`, `NotificationTimeoutSeconds=14400`) and END THE TURN:
     ```bash
     wsl -- bash -lc 'python3 ~/.claude/skills/scheduler/scheduler.py wait-for --signature "<batch_glob>" --poll 30 --timeout 14400'
     ```
   - Once complete (`exit 0`), verify pulled `--result-dir` logs, regenerate Stage 2 figures/tables from raw files, fill `<!-- DATA_NEEDED -->`, recompile, and run Track B Codex `read-only` numeric audit.
4. **Unsatisfactory / Negative Experiment Result Triage (结果不理想时的三路分流 — NEVER cherry-pick or hack blindly inside Paper Loop)**:
   If a supplementary experiment underperforms, breaks a headline claim, or yields unexpected negative results, **FIRST run root-cause attribution** (check logs/configs/seeds via Codex read-only + evidence archaeology on prior versions; optionally ask ChatGPT `6.3 Astra Pro` Web if theoretical vs. engineering cause is ambiguous), then route strictly into one of three paths:
   - **Path 1 — Pure Experiment/Script/Config Bug (工程/配置错，非方法不行)**: E.g., wrong hyperparameter, seed/split mismatch, env bug. Apply a narrow surgical script fix (NEVER silently hide failed logs), re-submit via `scheduler` / local workers (`wait-for`), and keep a **hard cap of 1 quick repair cycle** inside Paper Loop.
   - **Path 2 — Requires Algorithm/Architecture Modification (需改核心方法或 >1 轮实验调优) → Suspend Paper Loop & Hand Back to `research-relay-workflow` (Code Hub)**:
     - **NEVER iterate core algorithm design unguarded inside Paper Loop.**
     - Pause Paper Loop cleanly (`loop_controller.py record-round --loop-type paper --verdict strategic_fork --strategic-fork` — `loop_state_paper.json`, drafted `.tex`, `DISTRIBUTION_PROFILE.md`, and `<!-- DATA_NEEDED -->` stay 100% intact!).
     - Hand off to **`research-relay-workflow`** (`loop_state_code.json`: **Neon Harness + Codex `gpt-6.3-astra @ ultra`** + separate Codex `read-only` audit + ChatGPT `6.3 Astra Pro` Max) to iterate & verify until `code_stage_complete` -> then run `loop_controller.py resume <root> --loop-type paper` to flow new frozen ledgers straight back into Stage 2/3!
   - **Path 3 — Genuine Theoretical / Empirical Boundary (机制/理论本身如此) → Pause for 1-Question User Strategic Fork**:
     - Present root-cause evidence + 3 crisp options: **(A)** suspend & return to Code Hub (`research-relay-workflow`) for a deeper method redesign; **(B)** keep ALL honest numbers (zero deletion!) and reframe as an empirical boundary / tradeoff / failure analysis (or re-target a better-matched venue tier, e.g., OR → TR-C / NeurIPS → SISC); **(C)** run one small targeted diagnostic ablation to settle engineering-vs-theory ambiguity first.

### Stage 3: Neon Section-by-Section Drafting & Cohesive Assembly (Read `references/writing-craft-and-de-ai.md`)
Neon writes and edits ALL manuscript prose directly (chunked cleanly by section to avoid stalled subagent runs). **NEVER call `swarm(action="add", ...)` to spawn ANY `/swarm` worker (NO Gemini Carbon/Hydrogen/Neon workers, NO Claude workers)** — all Gemini models share the same subscription quota pool, which must stay strictly reserved for the main Neon Hub! Route plotting/table/data/BibTeX scripting and parallel read-only codebase/log scouting to **Neon Harness → Codex `gpt-6.3-astra @ ultra` CLI** (`workspace-write` ONLY on non-prose plotting/experiment scripts, strictly `read-only` on manuscript/citation/raw-data audits — NEVER let Codex edit manuscript prose). Reserve lightweight ephemeral `invoke_subagent` ONLY for visual JPEG/PDF-page inspection (to avoid keeping raw images in Neon's long-running context; arm a 5-min `schedule` watchdog checking `manage_subagents` + `subagent_watchdog.py` whenever an `invoke_subagent` is running):
- **Launch Mindset & "Human WHY vs. AI HOW" Balance**: Lead with the strongest supported contribution; organize as one coherent technical story (What / Why / So What), NOT a chronological progress report ("we first tried A, then B"). Keep the **Abstract and main prose crisp and intuitive for human readers (explain the WHY cleanly)** — do NOT drown paragraphs in wall-to-wall four-decimal numbers or repeated model names (consolidate exact metrics/CIs into compact tables and implementation HOW into code/appendices). Keep unfavorable numbers honestly in tables and explain tradeoffs only where evidence supports it.
- **No Code-Walkthrough Prose or Defensive Audit Scars (人类可读、绝不通篇解释代码)**: Write scholarly mathematical/conceptual prose for a human reader who has NEVER seen the repository — NEVER narrate class/function names, JSON fields, CLI flags, exit codes, internal milestone codes (`M10.2.1`, `V01–V12`, `v75`), script filenames, hash/ledger jargon, or defensive disclaimers in the main text. Keep claim-defining scope concise at point of use and consolidate broader limitations in Limitations.
- **Anti-拧巴 & Cross-Section Ripple Rule ("牵一发动全身")**: Whenever a section moves, a claim narrows, or a symbol changes, immediately synchronize Abstract, Introduction bullets, transitions, captions, `TERMINOLOGY_AND_SYMBOLS.md`, Conclusion, and Appendix so the whole manuscript reads seamlessly.
- **Theory / Lean Grounding**: If standalone full proofs or Lean 4 formalizations exist, expand theorem statements, proof sketches, counterexamples, and full appendix proofs faithfully (never leave "proof omitted" placeholders when full proofs exist; audit exact restatement consistency between main body and appendix).
- **Verified Bibliography Only**: Populate `references.bib` using real DBLP / CrossRef / arXiv metadata (`curl` lookup). Filter uncited entries; mark unverified entries `% [VERIFY]` — NEVER invent BibTeX fields.

### Stage 4: Clean Compilation / Formatting Export (Anti-Stall Guard)
- **LaTeX (`pdflatex` / `xelatex` via `latexmk`)**: Compile cleanly (`0` undefined refs/citations, check page budget vs venue limit, fix main-body overfull hboxes). Preserve per-round snapshots (`main_round0.pdf`, `main_round1.pdf`, ...).
- **Word (`.docx`)**: Always keep clean section `.md` sources alongside `.docx` builds so edits are diffable and fast; update TOC/figure/table numbering cleanly; **NEVER let a slow LibreOffice/Word PDF conversion hang for >5 minutes** — if local export stalls, save the clean `.docx` + `.md` and ask the user to export PDF locally if needed.

### Stage 5: True `while`-Loop Dual-Track Review Engine (`loop_controller.py`)
Real publication-grade papers routinely take **6–14+ revision rounds** — drive polishing as a **self-propelled `while should_continue:` loop** (`max_rounds=16`, `remind_after_rounds=0` by default unless user requests periodic reminders) stopping **ONLY** on **(A) Submittable Convergence** OR **(B) a genuine Human Decision Gate**:

- **NEVER** create a fixed-round `update_steps` todo list during the active polish loop; use `update_focus` to display the live round and active review/edit step.
- Open each review round via:
```bash
wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/loop_controller.py" next-round "<wsl_project_root>" --loop-type paper --slug "<slug>"'
```
Execute the two tracks according to the round's dominant risk and venue tier (do NOT blindly run heavy checks on tiny typo edits):

> **Fix All Known P0s First Before 3-Referee Panel (先改好所有已知 P0 再送三审 — 不是停住，而是先清零再送)**
> - Whenever **we, local verification, or Codex Track B discover any `P0`** (`p0_count > 0`, open P0 items in `loop_state_paper.json` / `04_revision_log.md`, unresolved numeric/citation/repro P0s, broken PDF, or unresolved `<!-- DATA_NEEDED: ... -->` / `% [VERIFY]` / `TODO(P0)` placeholders), do **NOT** send to **Mode A1 (Simulated Top-Venue 3-Referee Panel / 三审)** or **Mode B3 (Kill-Argument)** yet — and do **NOT** pause early. Immediately enter the active P0-closure loop first:
>   - **Prose / LaTeX / citation / cohesion P0s**: Neon fixes directly and re-verifies;
>   - **Code / experiment / plotting / repro-script P0s**: dispatch directly via **Neon Harness → Codex `gpt-6.3-astra @ ultra` (`workspace-write`)** (max 2 cycles before Stage-2 architectural escalation; NEVER let Codex edit manuscript prose directly).
> - Once **ALL self-discovered & audit P0s are fixed and verified (`P0 = 0`)**, confirm with the programmatic gate (`exit 0`, `allowed: true`) and **immediately launch the 3-Referee Panel (三审)**:
>   ```bash
>   wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/loop_controller.py" check-three-referee "<wsl_project_root>" --loop-type paper'
>   ```

#### Track A — Prose, Structure, Exemplar, De-AI & PDF Visual Review (`Gemini Web Neon Max`)
- **Thread Binding**: Reuse `<project>-paper-gemini` (or create via `relay_cli.py new-thread --site gemini --project "<workspace>" --task-type paper --model "Neon" --effort max`).
- **3-Tier Bandwidth & Context Hygiene Rule**:
  1. **Routine Prose/Logic/De-AI Rounds (~85% — Text-Only)**: Upload ONLY image-free `.tex`/`.bib` or plain `.md` (never heavy image PDFs).
  2. **Local Figure Audit (Ephemeral Subagent + 96–110 DPI JPEG)**: Never bulk-`read_file` (`> 3–5`) high-res PNGs in the long-running Neon thread; spawn a short-lived isolated `subagent` reading 96–110 DPI JPEGs returning ONLY plain-text defects.
  3. **Compiled PDF Visual Scan (1–2 Gates Only — Core Freeze & Pre-Submission)**: Upload a **150 DPI compressed review PDF** (`~2–4 MB`) to Gemini Web (or batched subagent JPEGs).
- **Four Gemini Web Modes** (honest adversarial evaluation — never coach the reviewer): (1) **3-Referee Panel** (text-only), (2) **Exemplar & Advisor-Anchor Alignment** (text-only), (3) **De-AI & Code-Agent-Scar Magnifying Glass** (text-only), (4) **Rendered PDF Visual Scan** (150 DPI PDF, 1–2 gates only).
- **Zero-Turn-Burn Wait**: Send with `timeout_sec=2400`, then run ONE background `run_command` (`WaitMsBeforeAsync=5000`, `NotificationTimeoutSeconds=2450`) and END THE TURN:
  ```bash
  wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/relay_cli.py" poll <job_id> --wait --exit-on-human'
  ```
- **Gemini Web Token-Limit & Blanket-Refusal Guard**:
  - **Token-Limit Refusal → ChatGPT `6.3 Astra Pro`**: Replies like *"我只是一个文本 AI，在这方面没法帮到你。"* / *"I'm having a hard time fulfilling your request..."* or oversized (`>= 64 KB`) refusals set `refusal_kind="token_limit_likely"`, `fallback_site="chatgpt"` without 24h-banning Gemini; Turn-1 auto-routes to ChatGPT Web `6.3 Astra Pro` max (`auto_failover=true`), while Turn-2+ sends a self-contained handoff directly to `6.3 Astra Pro`.
  - **Account-Level Blanket Refusal / Consent / Zombie-Stop**: Small-prompt refusals trigger 24h Gemini cooldown + alternate Gemini profile (or ChatGPT `6.3 Astra Pro` fallback); pause once on one-time upload consent modals (*"根据图片和文件生成内容"*); on `stream_stalled=true` / `gemini_stream_stalled`, rollover to a fresh thread (`web_relay_rollover`).
  - **ChatGPT Broken Attachment-Link Recovery**: On dead `sandbox:/mnt/data/...` links, `web-md-relay` auto-requests a **backup download link** (`auto_retry_broken_downloads=true`); if `attachment_download_failed=true` persists (or on `read_last`), send one short follow-up requesting a backup download link before triaging.

#### Track B — Zero-Context Ground-Truth & Adversarial Soundness Audit (`Codex Read-Only` + Optional `GPT-6.3 Astra Pro Web`)
Run on first complete draft, after major numerical/structural changes, and mandatorily before final sign-off (`tier_s` / `tier_a` / `thesis_cn` data chapters):
1. **Codex Local (`read-only` ONLY, NEVER `workspace-write`)** via `loop_controller.py run-codex --loop-type paper` (or `codex` MCP with `sandbox="read-only"`):
   - **Zero-Context Claim-to-Evidence Audit**: Pass ONLY manuscript files + raw result JSON/CSV/logs (NO executor summaries, NO `PAPER_PLAN.md`). Verify every number, delta, seed count, CI, pairing seed, and caption matches raw evidence verbatim.
   - **3-Layer Citation & Attribution Audit**: For every cited entry, verify via web/DBLP/arXiv/CrossRef: (1) Existence, (2) Canonical metadata (authors/title/year/venue), (3) **Context & attribution accuracy** (the cited paper actually supports the sentence's claim, AND any cited model/method name or published baseline number in tables truly belongs to that cited paper rather than a misattributed neighboring work). Output `KEEP / FIX / REPLACE / REMOVE`.
   - **Reproducibility & Proof Audit** (when code/anonymous package/theorems/Lean exist): Verify anonymous scripts reproduce headline claims and theorems/appendix proofs have no circular assumptions or missing hypotheses.
2. **Optional ChatGPT Web `6.3 Astra Pro` Max — Kill-Argument & Deep Theory Gate** (`tier_s` pre-submission only, **reusing the project's existing ChatGPT session by default** to preserve full project history unless the user requests a fresh blind thread):
   - First push scoped commit (`auto_push`) if referencing code/repro repo; ask `6.3 Astra Pro` to write the **single strongest 200-word rejection paragraph** a hostile Area Chair would write, plus any deep mathematical/methodological killer flaws.

### Stage 6: Neon Triage, Anti-拧巴 Revision & Convergence Recording
1. **Mandatory Triage (`04_revision_log.md`)**: NEVER blindly apply every critique. Cross-check every Gemini Web / Codex / GPT-6.3 Astra Pro finding against local code, raw data, and `workflow/ROADMAP.md`, classifying each into:
   - `TRUE_DEFECT` (real data/citation/logic/layout bug -> **MUST FIX**);
   - `MISSING_EXPOSITION` (valid result already exists in code/logs, manuscript failed to state it clearly -> **CLARIFY**);
   - `REVIEWER_MISJUDGMENT` (web reviewer missed code/raw file -> **REJECT WITH EVIDENCE**, optionally add 1 concise clarifying phrase if a real referee could also misread);
   - `OVER_CONSERVATIVE_VETO` (conflicts with target venue bar or breaks narrative cohesion -> **OVERRULE WITH RATIONALE**).
2. **Apply Cohesive Edits & Non-Regression Check (Neon Direct)**: Fix all accepted items while explicitly running the **Anti-拧巴 & Cross-Section Ripple Check** (`references/writing-craft-and-de-ai.md`). Preserve immutable per-round manuscript/PDF snapshots (`main_roundN.pdf`): if a heavy rewrite introduces new factual mismatches or degrades narrative/review quality relative to the prior verified snapshot, **revert to the stronger verified draft** rather than keeping a regression. For `REPLACE` / `REMOVE` citation verdicts that change substantive claims, confirm with the user if ambiguous.
3. **Record Round & Check Convergence**:
   ```bash
   wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/loop_controller.py" record-round "<wsl_project_root>" \
     --loop-type paper --verdict <verdict> --p0-count <N> --p1-count <M> \
     [--resolved-id <id> ...] [--open-issues-json "<json>"] \
     --disagreement <aligned|minor|ping_pong> [--goal-achieved | --not-goal-achieved] \
     [--tier1-verdict <truth_verdict>] [--tier2-verdict <web_verdict>] \
     [--summary "<concise round closure>"]'
   ```
4. **True `while`-Loop Termination & Anti-Polite-Stop Rule**:
   - **ONLY TWO Valid Stop Conditions**:
     1. **Submittable Convergence (`status == "completed"`)**: Venue-tier bar satisfied (`P0=0`, prior issues closed, `new_direction_proposed=no`, `disagreement=aligned`, `goal_achieved=yes`, Track B Codex read-only numeric & 3-layer citation audits clean, De-AI/OOD magnifying glass clean, and Rendered PDF page-by-page visual scan clean).
     2. **Genuine Human Decision Gate (`status == "paused"` or `"budget_exhausted"`)**: Strategic fork (venue change, major story pivot, or large supplementary sweep), dual-model `ping_pong` disagreement, non-trivial `REPLACE`/`REMOVE` citation claim change, `waiting_human` on web login/captcha, user-configured periodic reminder (`--remind-after-rounds N`, default `0` = disabled), or `max_rounds` cap (`16`).
   - **Anti-Polite-Stop Rule**: While `should_continue == true` and NO genuine human decision gate triggered, **NEVER stop to politely summarize and ask "Shall I run another polish round?"** Immediately call `next-round --loop-type paper`, recompile, and dispatch the next review/audit in the SAME turn!
5. **Final Submission / Defense Delivery**: Once converged (`status == "completed"`), output a crisp deliverable summary listing final PDF/LaTeX/`.docx`, round-by-round PDF snapshots, verified citation/claim status, and any remaining manual submission steps.

---

## 3. Hard Guardrails (Never Violate)
1. **Never fabricate** numbers, citations, p-values, baselines, or theorem proofs — emit `<!-- DATA_NEEDED: ... -->` or `% [VERIFY]` instead.
2. **Never let Codex edit prose** — Codex in paper mode is strictly `read-only` truth/citation/repro verification.
3. **Never leak** `--anchor` / exemplar prose into manuscript text or into independent reviewers.
4. **Never patch blindly into a "拧巴" Frankenstein** — protect global narrative flow and chapter-to-chapter logical progression above local reviewer appeasement.
5. **Never block on heavy hashing or hanging exports** — keep runs fast, incremental, and resumable (`loop_state_paper.json` + per-round `04_revision_log.md`).
6. **Never bloat context or proxy traffic with repeated image-laden PDFs or bulk raw PNG reads in the main thread** — routine web reviews upload text-only `.tex`/`.md` (no images); bulk local image/figure audits (>3–5 images) run inside a short-lived isolated subagent on 96–110 DPI JPEGs returning plain text only; compiled PDF visual scans run only 1–2 times (core freeze + pre-submission) using a 150 DPI compressed review PDF.
7. **Fix all self-discovered/known P0s BEFORE sending to 3-Referee Panel (先改好所有已知 P0 再送三审)** — do NOT send Mode A1 (3-Referee Panel) or Mode B3 (Kill-Argument) while any known P0 remains open; actively fix all P0s first (Neon direct for prose/LaTeX; **Neon Harness → Codex `gpt-6.3-astra @ ultra`** for code/experiment/script P0s), re-verify to `P0 = 0` (`loop_controller.py check-three-referee --loop-type paper` exits `0`), then immediately send to 3-referee review.
