# Venue Tiers, Format Profiles & Multi-Anchor Rules

Load this reference during **Stage 0–1 (venue/format setup)** and **Stage 4 (compilation/export)**.

---

## 1. Venue Tier Calibration Matrix

| Tier | Typical Venues | Review Standard | Mandatory Gates | What NOT to Overdo |
| :--- | :--- | :--- | :--- | :--- |
| **`tier_s`** | *Operations Research* (OR), *JMLR*, *NeurIPS*, *ICLR*, *ICML*, *SIAM J. Sci. Comput.* (SISC), *Management Science* | Top-5% hostile referee bar: novelty delta vs closest 2–3 works, full proofs, airtight ablations, reproducible anonymous package | 1. Gemini Web 3-referee panel + De-AI + PDF visual scan<br>2. Codex read-only full numeric ledger + 3-layer DBLP citation + anon repro/proof audit<br>3. Optional GPT-6 Pro Kill-Argument & deep theory stress-test | Do NOT let GPT shrink core thesis out of over-conservatism — Neon triages all scope cuts. |
| **`tier_a`** | *IEEE Trans.* (ITS/PAMI/TWC/TSG…), *Transportation Research Part C / B*, *AAAI*, *ACL*, *CVPR* | Strong methodological + empirical soundness, fair real-world baselines, clean formatting & reproducibility | 1. Gemini Web full review + De-AI + PDF visual scan<br>2. Codex read-only numeric + citation audit | Do NOT invent synthetic theory theorems if the venue values strong empirical/engineering validation. |
| **`standard`** | General SCI journals, domain workshops/conferences, technical reports | Clean science, honest numbers, accurate citations, clear writing, correct template | 1. Gemini Web 1–2 round clarity/logic review + PDF visual scan<br>2. Lightweight Codex numeric + citation spot-check | **Explicitly tell reviewers the target tier** ("this is a standard domain journal, not NeurIPS Oral") to avoid endless scope creep. |
| **`thesis_cn`** | Chinese PhD / Master's Dissertation (e.g., 中南大学 blind review + AIGC check) | Multi-chapter coherent story, rigorous symbols/terminology, zero AI/code-agent scars, clean 200–300p print layout | 1. Gemini Web multi-anchor alignment + **Strict De-AI/AIGC Magnifying Glass** + rendered PDF page-by-page scan<br>2. Codex read-only cross-chapter data/symbol/citation consistency audit | Do NOT hang for hours on automated `.docx -> .pdf` conversion or heavy SHA-hashing scripts; keep clean `.md` chapter backups. |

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

## 3. Three-Layer Anchor Protocol

When the user supplies anchors (`--anchor`), record their role explicitly in `PAPER_PLAN.md`:

| Anchor Type | Example | What to Align | Strict Boundary |
| :--- | :--- | :--- | :--- |
| **1. Exemplar Paper / Thesis** | `马金洺.pdf`, top OR/JMLR paper | Section balance, length slimming, theorem/figure density, scholarly register | Structural guidance ONLY — NEVER copy prose, claims, or examples; NEVER leak to independent truth auditors. |
| **2. Personal House-Style Anchor** | User's accepted `RE-SAC/paper/paper.tex` | Author name order (e.g., Surname First), funding wording, no bold/italic in body prose (math only), sentence-case titles, figure/map aesthetics | Apply consistently across all sections unless target venue stylesheet explicitly overrides it. |
| **3. Advisor-Approved Anchor** | `导师批注.docx` Chapter 1 | Highest-priority anchor for tone, terminology, diagram minimalism, and level of detail across all subsequent chapters | Log every advisor comment (`A1..Ak`) with exact disposition (`applied` / `discussed`). |
