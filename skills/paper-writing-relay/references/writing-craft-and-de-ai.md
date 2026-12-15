# Writing Craft, Anti-拧巴 Cohesion & De-AI Magnifying Glass

Load this reference during **Stage 1 (framing)**, **Stage 3 (drafting)**, and **Stage 6 (cohesive revision & pre-submission polish)**.

---

## 1. Launch Mindset & Narrative Spine (Adapted from ARIS `writing-principles.md`)

A paper is a **launch of one coherent technical story**, NOT a lab notebook or progress report.

1. **One-Sentence Contribution Test**: Before drafting Introduction, write one concrete, falsifiable sentence stating what the paper achieves. Every section, table, and ablation must serve that single spine.
2. **Front-Load High-Value Signal** (Reviewers read Title → Abstract → Intro → Figure 1 first):
   - **Abstract (Farquhar 5-part flow, 150–250 words EN / 500–800 chars CN thesis)**: (1) What we achieve (skip generic "In recent years, LLMs/RL have revolutionized…"), (2) Why it is hard, (3) Core method/mechanism, (4) Evidence/experimental protocol, (5) Strongest concrete quantitative or theoretical result (**keep only 2–3 most memorable headline anchor numbers** — do NOT cram dense four-decimal tables, repeated CI/p-value chains, or model-name lists into the Abstract!). Self-contained, zero undefined acronyms.
   - **Human WHY vs. AI HOW Discipline**: Papers teach **human readers WHY** (ideas, mechanisms, structural tradeoffs); code & appendices document **AI/repro HOW**. In main-body prose, avoid wall-to-wall four-decimal numbers/parenthetical p-values (consolidate exact stats into compact tables) and avoid repeating internal model tags (e.g., `gpt-6.2-sol @ low`) after stating the experimental setup once.
   - **Introduction (1–1.5 pages for conferences; clear chapter arc for journals/theses)**: Opening hook → concrete gap → core insight/approach → 2–4 falsifiable contribution bullets → early preview of strongest result → concise roadmap. Method begins early.
   - **Related Work**: Synthesize by methodological family, assumption class, or research question — NEVER paper-by-paper bullet dumps. End each thematic paragraph by sharpening how THIS work differs.
3. **Calibrated Confidence (Two-Way Calibration)**:
   - State evidence-backed claims **directly** — remove stacked hedges (`may potentially appear to somewhat improve`).
   - Keep unfavorable numbers honestly in tables; explain them as concrete tradeoffs ONLY where evidence supports it, otherwise state neutrally. Never narrate defeats ("our method fails miserably") and never delete unfavorable baselines.
   - Put claim-defining scope/assumptions cleanly at the point of use; consolidate broader limitations in the dedicated **Limitations** section — never scatter defensive disclaimers throughout the body.
   - **Writing instructions are never manuscript prose**: "Do not mention X" means omit X cleanly, NOT write "We do not address X".
4. **Sentence-Level Clarity (Gopen & Swan)**:
   - Context (old information) at the start of a sentence; key takeaway (new information) at the stress position at the end.
   - Keep subject and main verb close; put actions in verbs (`We analyzed` instead of `We performed an analysis of`).
   - Replace vague words (`performance`, `large`, `fast`, `good results`) with concrete metrics (`return`, `latency`, `12.4% reduction`).
   - One paragraph = one job (topic sentence → support → takeaway/transition).

### 1.5 Excavating & Weaving `ORIGIN_GENESIS.md` (第一性原理思想溯源与跨端人机共创 Spark 挖掘 — 绝不做无灵魂范文仿制品)
Late-stage engineering audits (`M10.x`, bug-fix logs, strict errata) easily bury a project's sharpest intellectual insight under dry patch bookkeeping. Meanwhile, imitating `1–2 Expert + 4–8 Offline Data` alone produces polished but generic prose.
- **Where to dig (Three Channels — Local Docs + Antigravity Chats + Same-Project ChatGPT/Gemini Web Chats)**:
  1. **Local earliest documents** (ignore recency bias even if months older than latest code): `initial thought/`, `markdown/`, `md/`, `*roadmap*`, `*answer*`, `*idea*`, `*thought*`, `Gemini.md`, `Claude.md`, and early saved `workflow/03_diagnosis/*/03_web_*.md`.
  2. **Antigravity conversation logs**: Earliest same-project `transcript.jsonl` / `transcript_full.jsonl` and brain artifacts (`*.md`) where the initial problem framing and architecture were debated.
  3. **Same-project ChatGPT Web & Gemini Web conversations**: Same-project ChatGPT Project folders/threads and Gemini Web ideation chats (discovered via `web_relay_status` / `web_relay_list_tabs`, queried/read via `web-md-relay`, or inspected via `browser` subagent if early brainstorming lives only on the web).
- **What to distill — Co-Created Human–AI "Sparks" (抓人机碰撞出的构思火花，不限于人说的话也不排除 AI 的洞见)**:
  - Do NOT filter strictly by speaker! Harvest BOTH the user's raw intuitions, sharp questions, and cross-domain analogies AND the AI's co-constructed conceptual leaps, unifying abstractions, and reframings — **specifically the high-voltage intellectual sparks** (e.g., how worst-case robustness generalizes to epistemic-vs-aleatoric uncertainty identification; how proofs decompose complex statements recursively into assumption chains; how coupled alternating optimization like $\pi^* = \arg\max Q^*$ illuminates co-evolving hypotheses and verifiers), while discarding mundane debugging chatter.
  - Record provenance (`local_doc` / `antigravity_chat` / `chatgpt_web` / `gemini_web`) next to each distilled spark in `paper/ORIGIN_GENESIS.md`.
- **Where & how to weave it cleanly**:
  - **Introduction & Method Rationale**: Use the first-principles spark chain to explain *why* this paradigm exists and *why* naive alternatives fail structurally — this gives referees an unforgettable conceptual hook.
  - **Honest Boundary Separation**: Explicitly separate *guiding conceptual sparks / intellectual intuition* from *empirically verified claims* grounded in sealed result ledgers & proofs. Keep the soul bold and original; keep every quantitative claim 100% calibrated and verifiable.

---

## 2. Anti-拧巴 & Cross-Chapter Ripple Checklist ("保持脉络一致，牵一发动全身")

Derived directly from recurring multi-round revision pitfalls: patching reviewer comments sentence-by-sentence turns a paper into a jarring Frankenstein monster. **Before closing ANY revision pass**, verify:

- [ ] **Chapter/Section Logical Progression**: Does each subsequent method/chapter clearly motivate WHY extra complexity is needed and demonstrate corresponding value? ("方法越复杂，目的当然是要越好的效果，否则就显得毫无意义")
- [ ] **No Jarring Grafts**: If content was relocated (e.g., moving a gap analysis to Chapter 5 or schedule coupling to Chapter 3), did you add concise forward/backward bridges in Abstract, Introduction, and chapter intros/summaries so the narrative reads organically from start to finish?
- [ ] **Contribution-to-Experiment Bijection**: Every contribution bullet in Abstract/Intro has a visible matching table/figure/theorem in the body, and no orphan experiment sits unmotivated.
- [ ] **Unified Terminology (`TERMINOLOGY_AND_SYMBOLS.md`)**:
  - Zero synonym drift for core entities (e.g., NEVER mix `简易仿真 / 快速仿真 / 自建仿真` or `model / network / architecture` randomly for the same object).
  - Chinese terms strictly follow Wikipedia / canonical academic discipline usage (e.g., `压缩映射` instead of `收缩性`; `分布外状态` instead of awkward literal translations).
  - One English acronym/concept maps to one exact Chinese translation across the entire document.
- [ ] **Symbol & Formula Hygiene**:
  - Every symbol in every equation is defined at or before first use; no orphan defined symbols that never appear.
  - Same mathematical object uses the exact same notation across all chapters and appendices (e.g., consistent `a` vs `\tilde{a}_{\text{buf}}`, consistent norm/expectation brackets).
  - Zero full-width/half-width character mixing (`（）` vs `()`, `，` vs `,`, strange Unicode math letters, stray spaces inside formulas).
  - Main-body theorem/lemma statements match Appendix restatements verbatim in hypotheses, quantifiers, domains, and case splits.

---

## 3. De-AI, OOD Distribution Test & Code-Agent-Scar Magnifying Glass (去 AI 味 / 分布外禁区清查)

Multi-round AI drafting and strict code audits leave unmistakable scars that trigger both university AIGC detectors and experienced referees. **Apply the OOD Distribution Litmus Test** on every suspicious pattern: *"Did EVEN ONE of our 1–2 Expert + 4–8 Offline Data anchor papers put this in their manuscript?"* If the answer is **NO** (e.g., `.py` filenames, script tags, hash tables, defensive audit disclaimers), it is **Out-of-Distribution (OOD)** and must be removed unless explicitly justified. **Run this full sweep before final submission or defense:**

### A. Code-Agent, Code-Walkthrough & Audit-Report Scars (Highest Risk — Delete Completely)
- [ ] **Code-walkthrough / README-style prose (严禁通篇解释代码)**: Narrating Python class/function names (`ProbeReceiptStore`, `run_episode()`), JSON schema keys, CLI flags, exit codes (`rc=2`), retry/lock plumbing, or line-by-line control flow in the main text -> **Abstract implementation UP into clean mathematical definitions, conceptual mechanisms, and concise high-level pseudocode** that a domain professor can read smoothly without ever seeing the codebase. Push unavoidable engineering details to a brief Implementation Details subsection or Appendix.
- [ ] **Human-unreadable jargon, number fatigue & model-name spam (人类可读性测试)**: Dense strings of internal nicknames (`M10.2.1`, `V01–V12`, `b02/S11`, `Scope-1 v2`), untranslated repo acronyms, paragraphs crammed with consecutive four-decimal numbers / parenthetical `p`-values & CIs, or repeating exact LLM snapshot names in every sentence -> Consolidate exact statistics into compact tables, state model names once in Experimental Setup, and ensure every paragraph reads naturally aloud to a human researcher who has zero prior knowledge of this repository.
- [ ] **Defensive audit-report tone**: Phrases like `评价合约`、`口径披露`、`墙钟耗时`、`本节不主张...`、`需要诚实披露的是...`、`为避免过度宣称，我们明确限定...`、`strictly audited under frozen ledger` -> Rewrite into natural, direct scholarly exposition ("我们在相同硬件与评测条件下对比了…", "本文方法适用于…场景").
- [ ] **Internal engineering artifacts leaked into prose/tables/appendices**: Script names (`run_all.py`, `eval_v75.py`), internal version tags (`v75`, `v104`, `M10.2.1`, `batch_003`, `zeroshot_fix`), git branch names, commit SHAs, file paths, or SHA256 hash tables -> Replace with clean algorithmic/experimental names in plain academic language (unless a reproducibility appendix explicitly cites public repo release filenames).
- [ ] **Meta-revision confessions**: "As requested in the previous revision…", "After fixing the earlier bug…", "Unlike our failed attempt…" -> Manuscripts present the finished scientific work cleanly.

### B. English Academic AI Clichés to Eliminate
- Overused telltale verbs/adjectives: `delve`, `pivotal`, `tapestry`, `landscape`, `underscores`, `testament`, `nuanced`, `realm`, `paramount`, `meticulous`, `seamlessly`, `foster`, `holistic`, `leverage` (overused), `cutting-edge`, `game-changing`.
- Empty throat-clearing transitions: `It is worth noting that`, `Importantly,`, `Notably,`, `Interestingly,`, `In the realm of`, `In today's rapidly evolving`.
- Mechanical parallelism: Repetitive `"Not only X, but also Y"` or identical 3-item noun triplets in every paragraph.

### C. Chinese Academic & Dissertation AI / AIGC Clichés to Eliminate
- [ ] **Non-academic punctuation/formatting**: Heavy brackets `【】`, corner quotes `「」`, excessive Markdown bolding inside Word/LaTeX prose paragraphs, emoji/icon leftovers.
- [ ] **Templated transitions & empty intensifiers**: `值得注意的是`、`需要指出的是`、`综上所述，我们可以清晰地看到`、`显著地/极大地提升了`、`为核心问题提供了全新范式`、`赋能`、`抓手`、`闭环`（非控制论语境下慎用）.
- [ ] **AI-formulaic Acknowledgments (《致谢》)**: Generic hollow praise ("时光荏苒，白驹过隙，站在毕业的十字路口…") -> Keep genuine, concrete, understated human tone.
- [ ] **Translationese**: Literal English passive voice (`被广泛地研究`) and stacked long modifiers (`基于多智能体强化学习的面向复杂非平稳城市公交动态调度的鲁棒优化方法`) -> Break into crisp, idiomatic Chinese scholarly sentences.
- [ ] **Redundant visual clutter**: Over-colored flowcharts, overly wordy boxes inside diagrams, or architecture figures that merely duplicate an adjacent pseudocode algorithm block.
