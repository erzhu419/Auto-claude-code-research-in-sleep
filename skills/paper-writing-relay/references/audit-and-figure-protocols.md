# Dual-Track Audit Prompts & Three-Channel Figure Protocols

Load this reference during **Stage 2 (figures)** and **Stage 5 (external reviews & truth audits)**.

---

## 1. Track A — Gemini Web `Neon` Max Review Protocols (`web-md-relay`)

Reuse or open the dedicated paper thread:
```bash
RELAY_DIR="/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay"
wsl -d Ubuntu-22.04 -- python3 "$RELAY_DIR/relay_cli.py" new-thread \
  --site gemini --project "<workspace>" --task-type paper --model "Neon" --effort max
```
Send manuscript + attachments with `web_relay_send` (`download_attachments=true`) and wait at **zero LLM turns** via one background command:
```bash
wsl -d Ubuntu-22.04 -- python3 "$RELAY_DIR/relay_cli.py" poll <job_id> --wait --exit-on-human
```
> **Upload Tip**: Never upload a huge raw binary ZIP (>100MB or mixed binary) to Gemini Web if Gemini cannot decompress Deflate streams cleanly — prefer uploading clean `.pdf` + `.md`/`.tex` handoff files directly (or public GitHub repo URL + focused `.md`/`.pdf`).

### Mode A1 — Simulated Top-Venue 3-Referee Panel (`tier_s` / `tier_a`)
Prompt structure (NEVER include "we already fixed X" coaching):
- Target venue & tier (e.g., *Operations Research*, *JMLR*, *NeurIPS*, *TR-C*).
- Ask Gemini Web `Neon` Max to role-play **3 distinct domain referees** (R1: Theory/Methodology, R2: Empirical/Baseline/Rigor, R3: Story/Positioning/Readability) + **Associate Editor / Area Chair synthesis**.
- Require: (1) Major vs Minor weaknesses with exact section/line/table anchors, (2) Positioning gap vs closest prior works, (3) Cohesion / "拧巴" check across sections, (4) Structured closing convergence block (`P0`, `P1`, `P2`, `new_direction_proposed`, `disagreement_status`, `goal_achieved`, `verdict`).

### Mode A2 — De-AI & Code-Agent-Scar Magnifying Glass
Upload current full `.tex`/`.md`/`.docx` and instruct Gemini Web:
- Act as a strict senior editor / university blind-review & AIGC inspector.
- Scan every chapter, table, caption, appendix, and acknowledgments for:
  1. Defensive audit-report / disclaimer phrasing;
  2. Leaked script names, experiment run IDs (`v75`, `M10.2`), branch/hash jargon;
  3. Synonym drift & non-standard Chinese/English terminology;
  4. AI clichés, mechanical parallelisms, `【】`/`「」` formatting artifacts;
  5. Cross-paragraph logical contradictions or awkward revision seams.
- Return exact quoted sentence + location + concrete natural human rewrite.

### Mode A3 — Rendered PDF Page-by-Page Visual & Layout Scan (Mandatory Before Submission)
Upload the **actual compiled `.pdf`** (NOT only source text!) and instruct Gemini Web:
- Inspect the rendered pages with a magnifying glass for visual defects invisible in source code:
  - Figure text too small at print scale, overlapping legends/axes, excessive box whitespace;
  - Missing CJK glyphs (`□`), stray English words inside Chinese figures, inconsistent font family;
  - Awkward page breaks, orphan section headers, tables spilling past margins (overfull hboxes), misaligned columns or inconsistent decimal places;
  - TOC / List of Figures / equation numbering mismatches.
- Distinguish **layout/visual hard defects** from content issues so fixes stay surgical.

---

## 2. Track B — Zero-Context Ground-Truth Audits (`Codex Read-Only` + Optional `GPT-6 Pro`)

> **HARD INVARIANT**: In `paper` mode, Codex runs **strictly `read-only`** (`sandbox="read-only"`). NEVER grant `workspace-write` to Codex on manuscript files, and NEVER pass executor summaries, `PAPER_PLAN.md`, or `04_revision_log.md` into zero-context truth audits.

### Mode B1 — Zero-Context Numeric & Reproducibility Audit (Codex `read-only`)
Invoke via `loop_controller.py run-codex "<wsl_project_root>" --loop-type paper --prompt-file <prompt.md> -o <02_truth_audit.md>` (or `codex` MCP `sandbox="read-only"`):
- **Inputs**: ONLY manuscript files (`paper/main.tex`, `paper/sections/*.tex`, or extracted `.docx` text) + raw evidence directories (`results/`, `outputs/`, `logs/`, `*.json`, `*.csv`, anonymous repro scripts, `.lean` files).
- **Audit Checklist**:
  1. Extract every quantitative claim (table cells, inline percentages, deltas, confidence intervals, speedups, sample/seed counts).
  2. Trace each number to its exact raw source file and recompute deltas/CIs independently.
  3. Catch: rounding inflation, best-seed cherry-picking, mixed timing rounds, mismatched network/random seeds across compared methods, config mismatches, caption-vs-table discrepancies, and scope overclaims.
  4. If an anonymous reproducibility package exists, verify its scripts/configs match the paper's stated protocol without contradictions.
  5. Output structured verdict: `PASS | WARN | FAIL` + itemized mismatches with exact file:line & raw values.

### Mode B2 — 3-Layer Citation Authenticity Audit (Codex `read-only` + DBLP/CrossRef/arXiv)
First run a fast deterministic BibTeX hygiene script (extract all cited keys vs `.bib` keys, flag dead/uncited entries, undefined keys, `Anonymous` authors, missing years/venues). Then have Codex verify cited entries along **three layers**:
1. **EXISTENCE**: Does the paper exist at the claimed arXiv ID / DOI / venue (via DBLP API `https://dblp.org/search/publ/api`, CrossRef `https://doi.org/<doi>`, arXiv)?
2. **METADATA**: Do author names, ordering, title, year, and published venue (not stale preprint when published) match canonical records?
3. **CONTEXT APPROPRIATENESS**: Read the surrounding manuscript sentence — does the cited paper actually establish the claim it is cited to support (catching real-but-wrong-context citations)?
- Per-entry verdict: `KEEP` / `FIX` (metadata only) / `REPLACE` (wrong context) / `REMOVE` (fabricated/unsupportable).
- **Rule**: `FIX` metadata edits may be applied directly by Neon; `REPLACE` / `REMOVE` affecting scientific claims require explicit verification/user approval if non-trivial.

### Mode B3 — Hostile Kill-Argument & Deep Theory Gate (Optional `ChatGPT Web 6 Pro Max`, `tier_s` only)
Run once on a stable near-final `tier_s` draft (push scoped branch commit first if code/repro is linked):
- **Prompt**: Do NOT ask for a balanced review. Ask `6 Pro` to write the **single strongest 200-word rejection paragraph** a senior Area Chair / OR Referee #2 would write to kill this paper (focusing on tautologies, circular assumptions, unproved steps, killer baselines, or headline-vs-evidence gaps), plus list concrete load-bearing theoretical/methodological defects.
- **Triage**: Neon reads `6 Pro`'s attack memo, checks every point against actual manuscript text & raw code/proofs, classifies each as `ANSWERED_IN_TEXT` / `NEEDS_STRENGTHENING` / `TRUE_KILLER_FLAW` / `OVER_CONSERVATIVE_VETO`, and patches cohesively without breaking narrative flow.

---

## 3. Three-Channel Figure & Table Protocol (Stage 2)

| Channel | Best For | Generator | Mandatory Self-Check Before Inserting |
| :--- | :--- | :--- | :--- |
| **A. Data Plots & Tables** | Training curves, ablations, scatter/bar/box/heatmaps, LaTeX comparison tables | Standalone Python (`matplotlib`/`seaborn`, 300 dpi vector PDF/PNG) reading directly from raw JSON/CSV/logs | Exact numbers match raw logs; excluded rows never silently enter averages; print-size font legible (≥8–10pt); colorblind/grayscale distinguishable; no clipped labels or legend covering curves. |
| **B. Architecture / Workflow Diagrams** | System pipelines, multi-layer frameworks, causal/algorithmic topologies | Deterministic **JSON→SVG (`figure-spec`)**, clean **TikZ**, or vector SVG→PDF | Concise labels (no walls of text); minimal clean palette (no loud fills if journal/advisor prefers minimalist style); **do NOT duplicate** what an adjacent pseudocode block already says verbatim. |
| **C. Concept / Intuition Figures** | Visual abstracts, intuitive metaphors (e.g., stalactite pruning, phase transitions, conceptual mechanisms) | **Dual-Prompt A/B**: Neon writes a deeply paper-grounded prompt + write a clean aesthetics-first alternate prompt → render both via Antigravity `image-generator` (or `gpt-image-2` if API configured) → show side-by-side for user pick | Inspect rendered image for gibberish text, wrong arrows, or misleading visual proportions; clean or re-label text crisply if needed before embedding. |
