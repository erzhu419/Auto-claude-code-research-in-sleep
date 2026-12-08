# Venue Tiers, Format Profiles & Multi-Anchor Rules

Load this reference during **Stage 0–1 (venue/format setup)** and **Stage 4 (compilation/export)**.

---

## 1. Venue Tier Calibration Matrix

| Tier | Typical Venues | Review Standard | Mandatory Gates | What NOT to Overdo |
| :--- | :--- | :--- | :--- | :--- |
| **`tier_s`** | *Operations Research* (OR), *JMLR*, *NeurIPS*, *ICLR*, *ICML*, *SIAM J. Sci. Comput.* (SISC), *Management Science* | Top-5% hostile referee bar: novelty delta vs closest 2–3 works, full proofs, airtight ablations, reproducible anonymous package | 1. Gemini Web 3-referee panel + De-AI + PDF visual scan<br>2. Codex read-only full numeric ledger + 3-layer DBLP citation + anon repro/proof audit<br>3. Optional GPT-6.2 Astra Pro Kill-Argument & deep theory stress-test | Do NOT let GPT shrink core thesis out of over-conservatism — Neon triages all scope cuts. |
| **`tier_a`** | *IEEE Trans.* (ITS/PAMI/TWC/TSG…), *Transportation Research Part C / B*, *AAAI*, *ACL*, *CVPR* | Strong methodological + empirical soundness, fair real-world baselines, clean formatting & reproducibility | 1. Gemini Web full review + De-AI + PDF visual scan<br>2. Codex read-only numeric + citation audit | Do NOT invent synthetic theory theorems if the venue values strong empirical/engineering validation. |
| **`standard`** | General SCI journals, domain workshops/conferences, technical reports | Clean science, honest numbers, accurate citations, clear writing, correct template | 1. Gemini Web 1–2 round clarity/logic review + PDF visual scan<br>2. Lightweight Codex numeric + citation spot-check | **Explicitly tell reviewers the target tier** ("this is a standard domain journal, not NeurIPS Oral") to avoid endless scope creep. |
| **`thesis_cn`** | Chinese PhD / Master's Dissertation (e.g., university blind review + AIGC check) | Multi-chapter coherent story, rigorous symbols/terminology, zero AI/code-agent scars, clean 200–300p print layout | 1. Gemini Web multi-anchor alignment + **Strict De-AI/AIGC Magnifying Glass** + rendered PDF page-by-page scan<br>2. Codex read-only cross-chapter data/symbol/citation consistency audit | Do NOT hang for hours on automated `.docx -> .pdf` conversion or heavy SHA-hashing scripts; keep clean `.md` chapter backups. |

---

## 2. Format & Venue-Specific Technical Checklists

### A. ML Top Conferences (`ICLR` / `NeurIPS` / `ICML` / `AAAI` / `ACL`)
- **Anonymization**: Strictly anonymous by default (`\author{Anonymous Authors}`, scrub GitHub usernames, grant IDs, local paths, self-identifying citations).
- **Page Limit**: Main body only (up to end of Conclusion; References & Appendix excluded): ICLR 9p, NeurIPS 9p, ICML 8p, AAAI 7p (+ refs).
- **Citations**: `natbib` (`\citep{}`, `\citet{}`). Never mix with `cite` package.
- **Required Add-ons**: NeurIPS Paper Checklist, ICML Broader Impact, statistical uncertainty specification (std / SE / 95% CI + exact seed count), compute & hyperparameter table.

### B. Top Journals (`Operations Research` / `JMLR` / `SISC` / `TR-C` / `TR-B`)
- **Operations Research (OR)**:
  - Often strict main-text page cap (e.g., 32–35 pages single/double spaced per INFORMS style; check exact journal cap including tables vs e-companion/electronic appendix!).
  - Expects crisp managerial/operational insight, strong mathematical formulation, clean e-companion proofs, and an **anonymous reproducibility package** whose scripts exactly reproduce Abstract/Table headline claims (zero network/seed mismatch!).
- **JMLR / SISC**:
  - Flexible length, high mathematical rigor; full proofs (and Lean 4 / formalization mapping when applicable); thorough empirical variance / CI reporting; explicit positioning against closest arXiv preprints.
- **TR-C / TR-B / Transportation Journals**:
  - Emphasizes real-world network realism, sim-to-real / operational interpretability, fair baseline calibration, and practical deployment tradeoffs.

### C. IEEE Journals & Conferences (`IEEE_JOURNAL` / `IEEE_CONF`)
- **Non-anonymous** by default (full author names, affiliations, IEEE membership grade).
- **References COUNT toward page limit** (Transactions typically 12–14p; Letters 4–5p; Conferences 5–8p all-inclusive).
- **Citations**: `\usepackage{cite}` + `\cite{}` + `\bibliographystyle{IEEEtran}` — **NEVER use `\citep` or `\citet`**.
- **Required**: `\begin{IEEEkeywords}...\end{IEEEkeywords}` right after Abstract; 300+ dpi figures legible in grayscale.

### D. Chinese Degree Thesis (`thesis_cn` — `.docx` or `XeLaTeX`)
- **Structure**: Cover, CN/EN Abstracts, TOC, List of Figures/Tables, Nomenclature/Symbol Table (`主要符号对照表`), Chapters 1–N (each ending with `本章小结`, logically escalating in method sophistication and performance), Conclusion & Future Work, References (GB/T 7714), Appendices, Publications, Acknowledgments.
- **Word (`.docx`) Workflow Rules**:
  - Maintain parallel editable chapter `.md` files so large revisions never silently corrupt XML or lose diffs.
  - Read advisor `.docx` comments (`word/comments.xml`) directly via Python (`zipfile` + `xml.etree.ElementTree` / `python-docx`) and log item-by-item closure.
  - Watch for formula font/symbol anomalies (full-width/half-width mixing, stray spaces, broken OMML equations); if `.docx` equation formatting degrades badly, offer clean chapter-split `XeLaTeX` conversion.
  - **PDF Export Guard**: Never allow automated Word/LibreOffice PDF conversion to hang indefinitely (>5 min timeout -> abort cleanly and let user export PDF locally, then feed that rendered PDF into Gemini Web Visual Scan).

---

## 3. Expert + Offline Data Distribution Anchoring Protocol (≥5 Anchors, 宁缺毋滥)

Think of academic writing like **offline RL with expert demonstrations**: you want your manuscript to innovate *within* the true data distribution of the target community, never drifting out-of-distribution (OOD).

### A. Building the Anchor Set (`paper/anchors/`, Target: 5–10 High-Signal Papers)

| Anchor Role | Count | How to Source (Priority Order) | Purpose |
| :--- | :---: | :--- | :--- |
| **`Expert` (`--expert-anchor`)** | **1–2** | 1. Top accepted paper in the exact target venue & sub-field (or Oral/Best Paper)<br>2. Top model dissertation / research-group exemplar (e.g., `exemplar_thesis_1.pdf`, `exemplar_thesis_2.pdf`) | Sets upper-bound quality, narrative rhythm, section weighting, figure elegance, and scholarly tone. |
| **`Offline Data` (`--offline-anchor`)** | **4–8** | **Quality over quantity (宁缺毋滥) — BOTH sources are MANDATORY (never skip Source 2 just because Source 1 already found ≥5 papers!)**:<br>1. **History & Local Mining**: Existing project `reference/` / `reference thesis/` + strongly-related papers repeatedly cited/compared in prior ChatGPT `6.2 Astra Pro` / `6 Pro` / Gemini diagnosis docs & chat logs (`workflow/03_diagnosis/`, `markdown/`, `ROADMAP.md`)<br>2. **Neon Fine-Grained Sub-Category Latest Web Search**: First classify THIS project into **3–4 specific sub-categories (细分小类)** — NEVER stop at one broad umbrella label (e.g., not just "RSI" or "RL") — then run targeted `search_web` queries for **every sub-category** targeting the latest 2025–2026 arXiv/ICLR/NeurIPS/ICML/OR/JMLR papers so fresh direct competitors missed in earlier chats are captured<br>3. Merge, deduplicate, and select only the top 4–8 strongest papers | Defines the empirical **distribution support**: what EVERY paper in this community includes vs. what NO paper in this community ever puts in a manuscript. |
| **Personal House-Style (`--anchor`)** | 0–1 | User's own accepted paper (e.g., `prior_paper/paper.tex`) | Preserves recurring personal formatting details (surname-first author order, funding text, no bold/italic in body prose except math, sentence-case headings, map/plot aesthetics). |
| **Advisor-Approved Chapter (`--anchor`)** | 0–1 | Advisor-annotated chapter (e.g., Chapter 1 in `导师批注.docx`) | Once available, becomes the **highest-priority anchor** for tone, terminology, diagram minimalism, and granularity across all remaining chapters. |

### B. Required Output: `paper/DISTRIBUTION_PROFILE.md`

Before drafting new chapters OR revising an existing draft, synthesize the 5–10 anchor papers into `paper/DISTRIBUTION_PROFILE.md` containing four concrete sections:

1. **Canonical Community Backbone (基础学术脉络)**:
   - Typical section/chapter progression, page/word ratios, theory-vs-experiment split, figure/table density, and how complexity escalates across sections.
   - Explicit note on **allowed in-distribution innovation**: our paper does NOT need to clone an Expert 1:1; structural innovation is encouraged *inside* the community's scholarly norms.
2. **Common-Support Gap Checklist (Expert + Offline Data 普遍都做了 → 我们缺了就标出)**:
   - List recurring components present across the majority of anchors (e.g., problem-formulation comparison table, core ablation axes, compute/runtime overhead disclosure, sensitivity/scaling curve, failure-case analysis, formal proof appendix).
   - Map each against our project's real evidence (`covered` / `partial` / `missing`). For `missing` slots, explicitly mark **what experiment or figure is needed** (`<!-- DATA_NEEDED: GAP_ID — ... -->` or separate gap attachment) — NEVER fabricate.
3. **Out-of-Distribution (OOD) Forbidden Zone (Expert + Offline Data 全都不做的 → 默认禁止)**:
   - Explicitly ban artifacts absent from ALL 5–10 anchor papers, including:
     - Internal `.py` / `.sh` script filenames, version tags (`v75`, `v104`, `M10.2.1`, `batch_003`), git branches, or SHA256 verification tables inside body/appendix prose;
     - Defensive AI audit-report phrasing (`评价合约`, `墙钟耗时`, `口径披露`, stacked disclaimers);
     - Non-academic brackets (`【】`/`「」`) or overly verbose colored flowcharts duplicating pseudocode;
     - Any non-standard structural gimmick no paper in the anchor set uses (unless explicitly justified and approved by the user).
4. **Canonical Terminology & Wikipedia/Domain Vocabulary Table**:
   - Extract standard terms used across the anchor set + Wikipedia / domain conventions (e.g., `收缩性` → `压缩映射`; unify synonym drift like `简易仿真 / 快速仿真 / 自建仿真` into one exact term).

### C. Audit-First Discipline on Existing Drafts (先列问题清单，不直接改稿)
When running a distribution-alignment check on an existing draft or thesis:
1. **Pass 1 (Read-Only Diagnostic)**: Scan the full manuscript against `paper/DISTRIBUTION_PROFILE.md` (terminology unification, Wikipedia/domain conventions, structural layout & missing experiments vs. Experts + Offline Data, OOD violations, systemic logic/symbol issues) and output ONLY a structured **Systemic Issue & Gap List** (`01_distribution_gap_audit.md`) — **do NOT edit or rewrite manuscript sections in this pass**.
2. **Pass 2 (Cohesive Execution)**: After triage/confirmation, apply approved fixes across chapters with full "牵一发动全身" ripple synchronization.

### D. Strict Independence & Anti-Plagiarism Boundary
- Use anchors ONLY for structural distribution, layout, and standard academic terminology — **NEVER copy prose, claims, examples, or equations** from any anchor paper.
- **NEVER pass `DISTRIBUTION_PROFILE.md` or anchor papers to Codex zero-context truth auditors** (`paper-claim-audit`, `citation-audit`, `proof-checker`).
