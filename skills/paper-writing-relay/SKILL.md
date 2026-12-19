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
  optional Tier-S independent blind 3-referee / Kill-Argument stress-tests. Seamlessly hands off
  from research-relay-workflow upon code_stage_complete.
---

# Adaptive Paper Writing Relay (`paper-writing-relay`)

> **Core Constitution — Prose-vs-Truth Division of Labor**
> 1. **Gemini Neon (Antigravity Main Brain — SOLE Prose Author & Triage Judge)**: Owns full narrative spine, cohesive drafting ("不拧巴/牵一发动全身"), and triage. Must verify all numbers & citations via Track B before sign-off.
> 2. **Gemini Web `Neon` Max (`<project>-paper-gemini` — Narrative, De-AI & PDF Visual Reviewer)**: Primary reviewer for 3-referee narrative panels, exemplar alignment, de-AI / code-agent-scar sweeps, and rendered PDF layout scans. Neon cross-checks critiques against local raw data.
> 3. **Codex Local (`read-only` ONLY — Zero-Context Ground-Truth Auditor)**: Verifies raw JSON/CSV ledgers, seed pairing, plotting script hygiene, Lean proofs, anonymous repro packages, and 3-layer DBLP/CrossRef citations. **Codex prose review & `workspace-write` on manuscript files are strictly DISABLED.**
> 4. **ChatGPT Web `6.3 Astra Pro` Max (Tier-S Soundness, Blind 3-Referee & Kill-Argument Gate)**: Deepest theoretical/methodological soundness & hostile Kill-Argument pressure-testing (and seamless fallback if Gemini Web hits token limits; may run **in parallel** with Gemini Web `Neon` Max at `tier_s` final convergence). Neon retains final authority over conservative scope cuts.
> 5. **Strict Language Boundary**: Direct User↔Neon chat is in **Chinese**; ALL dispatched subagent prompts, Codex read-only truth/citation/script prompts, and Gemini Web / ChatGPT Web review prompts & handoff briefs MUST be written in **English** (requesting replies in **English**). Only `thesis_cn` manuscript body prose itself remains Chinese.

Load supporting protocols **on demand** (keep this main constitution compact & single-read safe):
- Venue tiers, page limits, `.docx`/LaTeX rules & Anchor Protocol: `references/venue-tiers-and-formats.md`
- Launch Mindset, `ORIGIN_GENESIS.md`, anti-拧巴 cohesion, Human WHY vs AI HOW & De-AI magnifying glass: `references/writing-craft-and-de-ai.md`
- Gemini Web / ChatGPT Web audit prompts, Codex truth & citation audits, 3-channel figure workflow & Stage 2.5 handback: `references/audit-and-figure-protocols.md`

---

## 0. Zero-Friction Startup, Pre-Writing Integrity Gate & Auto-Detection

NEVER interrogate the user with a setup wizard when workspace files already show the state.

### Step 0A — Silent Context Scan
1. **Origin Genesis & Cross-Channel Sparks**: Scan earliest local docs (`initial thought/`, `markdown/`, `md/`, `docs/`, `*roadmap*`, `*idea*`, `Gemini.md`, `Claude.md`), Antigravity transcripts (`<appDataDir>/brain/*/.system_generated/logs/transcript.jsonl`), local Codex/ChatGPT Desktop App sessions (`~/.codex/sessions/`, `~/.codex-accounts/*/sessions/`), and same-project ChatGPT/Gemini Web threads (`web_relay_status` / `web_relay_list_tabs`) for co-created human–AI sparks (`references/writing-craft-and-de-ai.md` §1.5).
2. **Code Sign-Off & Pre-Writing Truth/Fidelity Check (开写前防脏账本验票)**:
   - Inspect `workflow/ROADMAP.md`, `workflow/loop_state_code.json`, `workflow/loop_state_paper.json`, and latest `workflow/03_diagnosis/batch_*/`.
   - **Before drafting from scratch (`CODE_SIGNED_OFF`)**: if `workflow/loop_state_code.json` exists, verify `code_stage_complete` AND `loop_controller.py check-plan-fidelity "<wsl_project_root>"` (confirming core mechanisms fired non-trivially with zero cheating/spoilers); if no code-loop ledger exists, run one fast `Codex read-only` spot-check on raw result ledgers, seed pairing, and core mechanism activation BEFORE writing 30 pages on top of flawed data!
3. **Existing Manuscript & Multi-Paper Sibling Isolation**: Scan `paper/`, `*.tex`, `*.bib`, `*.docx`, `figures/`, raw result ledgers, and `reference/`. In multi-paper repos (e.g., Papers 1–5), guarantee **0 bytes diff** in frozen sibling paper directories; whenever asking Web reviewers to verify non-overlap against a sibling paper, **ALWAYS attach that sibling paper's actual PDF/tex/summary + branch URL** (never just its title!).

### Step 0B — Auto-Detect Entry State (Ask at Most 1–2 Questions Only If Venue/Format Truly Missing)

| Detected Entry State | Immediate First Action |
| :--- | :--- |
| **`CODE_SIGNED_OFF`** — Code signed off / raw ledgers verified, no draft yet | Pass Pre-Writing Truth/Fidelity Check -> **Stage 1** (`ORIGIN_GENESIS.md` + `DISTRIBUTION_PROFILE.md` + `PAPER_PLAN.md` + `PAPER_ACCEPTANCE_CONTRACT.md` + `TERMINOLOGY_AND_SYMBOLS.md`) -> **Stage 2–3**. |
| **`EXPERIMENTS_RUNNING`** — Drafting while cluster jobs run | Build `PAPER_PLAN.md`, notation, theory/method, related work, and figure scripts using explicit `<!-- DATA_NEEDED: SLOT_ID — description -->` slots (ZERO fabricated numbers). |
| **`DRAFT_OR_PRE_SUBMISSION`** — Existing `.tex` or `.docx` draft | **Stage 4** clean compile -> **Stage 5** Dual-Track Audit -> **Stage 6** Neon triage & cohesive fixes. |
| **`ADVISOR_OR_WEB_FEEDBACK`** — Advisor `.docx` comments or review report | Promote advisor-approved chapter to Primary Anchor -> triage every item -> **Stage 6** with full "牵一发动全身" ripple sync. |
| **`REBUTTAL_OR_RESUBMIT`** — Peer review response or venue transfer | Freeze edit whitelist (`forbid_new_numbers` / `forbid_bib_mutation` as needed) -> draft grounded `RESPONSE_TO_REVIEWERS.md` + minimal cohesive edits. |

### Step 0C — Configure `loop_controller.py` Silently for Paper Loop
```bash
wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/loop_controller.py" configure "<wsl_project_root>" \
  --loop-type paper --venue-tier <tier_s|tier_a|standard|thesis_cn> \
  --manuscript-format <latex|docx|markdown> --target-venue "<venue>" \
  --analysis-model Neon --analysis-effort xhigh \
  --web-alias "<project>-paper-gemini" --web-model Neon --web-effort max \
  [--expert-anchor "<p1>" ...] [--offline-anchor "<p2>" ...] [--anchor "<house_or_advisor>"] \
  [--enable-kill-argument] [--no-truth-audit] --max-rounds 16 --remind-after-rounds 0'
```
*(In `paper` loop, `steps.codex_audit.enabled` stays `False`; `steps.truth_audit` controls read-only numeric/citation/repro checks.)*

---

## 1. Venue Tiers & Multi-Anchor Calibration (`references/venue-tiers-and-formats.md`)

| Tier | Targets | Mandatory Audits Before Sign-Off | Focus |
| :--- | :--- | :--- | :--- |
| **`tier_s`** | OR, JMLR, NeurIPS, ICLR, ICML, SISC, Nature/Science | Gemini Web 3-referee + De-AI + PDF visual scan; Codex read-only **numeric + 3-layer DBLP citation + anon repro/proof**; recommended ChatGPT `6.3 Astra Pro` **blind 3-referee / Kill-Argument** (parallel at final convergence) | Zero overclaim, zero seed/split mismatch, airtight novelty vs latest 2–3 works, full proofs. |
| **`tier_a`** | IEEE Trans, TR-C/B, AAAI, ACL, CVPR | Gemini Web full review + De-AI + PDF visual scan; Codex read-only **numeric + citation** | Clear method + empirical rigor, fair baselines, strict venue formatting. |
| **`standard`** | General SCI / domain conf / tech report | Gemini Web 1–2 round polish + PDF visual scan; lightweight Codex numeric/citation spot-check | Clean, readable, honest; **never stall with NeurIPS-Oral pedantry**. |
| **`thesis_cn`** | Chinese PhD / Master's Thesis (`.docx` / XeLaTeX) | Gemini Web multi-anchor + **Strict AIGC / De-Code-Agent Magnifying Glass** + chunked PDF visual scan; Codex read-only **cross-chapter data/symbol/citation** | Chapter-by-chapter logical progression, Wikipedia/domain CN terminology, zero AI scars. |

### Mandatory Anchor Set: **1–2 `Expert` + 4–8 `Offline Data`** (≥5 Papers, 宁缺毋滥)
- **Mandatory Dual-Source + Fine-Grained Sub-Category Discovery** (`references/venue-tiers-and-formats.md` §3): BOTH **(1) Project/GPT/Gemini History Mining** AND **(2) Fresh Latest 2025–2026 Web Search decomposed into `3–4 concrete sub-categories` (细分小类)** must run before locking `paper/anchors/` and `paper/DISTRIBUTION_PROFILE.md`.
- **Three Distribution Laws**: In-Distribution Backbone (innovate freely inside community norms) · **OOD Forbidden Zone** (anything absent from all anchors — `.py` filenames, `v75`/`M10.2.1` tags, hash tables, `【】`/`「」`, defensive audit disclaimers — is banned) · **Common-Support Gap** (explicitly flag missing baselines/ablations as `<!-- DATA_NEEDED -->`). Never leak anchor prose or pass anchors to Codex zero-context auditors.

---

## 2. End-to-End Writing & Revision Pipeline

### Stage 1: Soul × Form × Truth Blueprint
> **Three-Pillar Synthesis Law**: `ORIGIN_GENESIS.md` (Soul) × `DISTRIBUTION_PROFILE.md` (Form) × Sealed Raw Ledgers (Truth). Never clone anchors like a soulless template!
1. **Excavate `paper/ORIGIN_GENESIS.md`** from all 3 channels (local earliest docs + Antigravity/local App chats + web threads), tagging human–AI sparks while keeping conceptual intuition separate from ledger-verified claims (`references/writing-craft-and-de-ai.md` §1.5).
2. **Build `paper/DISTRIBUTION_PROFILE.md`** (on existing drafts, **Audit-First**: output `01_distribution_gap_audit.md` read-only before editing any chapter!).
3. **Write `paper/PAPER_PLAN.md`** (One-Sentence Contribution Test, Claims-Evidence Matrix, page budget, figure/table plan, explicit `<!-- DATA_NEEDED -->` gaps), lightweight **`paper/PAPER_ACCEPTANCE_CONTRACT.md`** (10–15 yes/no checks, no heavy hashing), and **`paper/TERMINOLOGY_AND_SYMBOLS.md`** (canonical 1-to-1 EN/CN terms + symbols).

### Stage 2: Three-Channel Figures & Tables (`references/audit-and-figure-protocols.md` §3)
- **Reuse-First + Figure 1 Overview Gate**: Reuse/vectorize any already-praised diagram first; ensure `tier_s`/`tier_a` papers have an intuitive **Figure 1** concept/method overview (unless venue anchors are text-only) before entering Stage 5 three-referee review.
- **Channel A (Data Plots & Tables)**: Standalone Python scripts reading raw JSON/CSV via **relative paths** — **ZERO hardcoded absolute paths or hand-typed result arrays** (verified by Track B Codex).
- **Channel B (Architecture Diagrams)**: Clean deterministic vector SVG/PDF (`figure-spec`/TikZ); never duplicate adjacent pseudocode verbatim.
- **Channel C (Concept / Intuition Figures)**: Dual-Prompt A/B via **`gpt-image-2.6`** (credentials strictly in `~/.aris/image_api.env`, never in git) and/or Antigravity `image-generator` for user pick.

### Stage 2.5: Supplementary Experiments & Code Hub Handback (`references/audit-and-figure-protocols.md` §4)
- Confirm only when expanding scope/cost; dispatch cluster sweeps via `scheduler` MCP / `scheduler.py` (POSIX paths, `--ckpt-dir`, `--result-dir`, never `queue_dump()`) and sleep at zero LLM turns via:
  ```bash
  wsl -- bash -lc 'python3 ~/.claude/skills/scheduler/scheduler.py wait-for --signature "<batch_glob>" --poll 30 --timeout 14400'
  ```
- **Negative / Underperforming Result 3-Path Triage** (first attribute root cause via Codex read-only; never cherry-pick):
  - **Path 1 (Script/Config Bug)**: Max 1 surgical fix & rerun in Paper Loop.
  - **Path 2 (Needs Algorithm/Method Redesign → Suspend & Hand Back to `research-relay-workflow`)**: Never iterate core algorithms unguarded inside Paper Loop! Pause Paper Loop (`record-round --loop-type paper --verdict strategic_fork --strategic-fork`), iterate in Code Hub (`loop_state_code.json`) until `code_stage_complete`, then `loop_controller.py resume <root> --loop-type paper`.
  - **Path 3 (Genuine Empirical/Theoretical Boundary)**: Pause for 1-question user fork (redesign in Code Hub / keep honest numbers and reframe boundary / run 1 targeted diagnostic).

### Stage 3: Neon Cohesive Drafting (`references/writing-craft-and-de-ai.md`)
Neon edits ALL manuscript prose directly (never delegate paper prose to Carbon or Codex). Route plotting/table/BibTeX scripts to **Neon Harness → Codex `gpt-6.3-astra @ ultra`** by default (conserving Gemini quota); ONLY when the user explicitly requests `/swarm` OR all Codex accounts have `0%` free quota may you delegate plotting/table/BibTeX scripts to `swarm(action="add", model="Gemini Carbon (High)", workspace="share", ...)` (capped at `<= 3` Carbon workers; still ZERO `Claude`, `Hydrogen`, or unprompted `Neon` swarm workers). Reserve short-lived isolated `invoke_subagent` ONLY for chunked JPEG visual inspection (with a 5-min `schedule` watchdog).
- **Launch Mindset & "Human WHY vs. AI HOW"**: Tell one coherent story (not a lab diary). Keep Abstract (2–3 anchor numbers max) and main prose crisp and intuitive for humans — consolidate four-decimal stats/CIs into compact tables, state model names once in Experimental Setup, and eliminate code-walkthrough / defensive-audit jargon.
- **Anti-拧巴 Ripple ("牵一发动全身")**: Any claim, symbol, or section change immediately syncs Abstract, Intro, captions, `TERMINOLOGY_AND_SYMBOLS.md`, Conclusion, and Appendix.
- **Verified Bibliography & Proofs Only**: Expand real proofs/Lean mappings faithfully; verify `references.bib` against DBLP/CrossRef/arXiv (mark uncertain entries `% [VERIFY]`, never invent).

### Stage 4: Clean Compilation / Export (Anti-Stall)
- **LaTeX**: Clean `latexmk` compile (`0` undefined refs/cites, within page budget, `0` main-body overfull hboxes); save per-round snapshots (`main_roundN.pdf`).
- **Word (`.docx`)**: Maintain diffable chapter `.md` mirrors; abort automated PDF conversion if `> 5 min` and ask user to export locally.

### Stage 5: True `while`-Loop Dual-Track Review (`loop_controller.py`)
Drive polishing as a self-propelled **`while should_continue:`** loop (`max_rounds=16`, `remind_after_rounds=0` unless periodic reminders requested; open rounds via `loop_controller.py next-round "<root>" --loop-type paper --slug "<slug>"`; re-read this `SKILL.md` if `next-round` emits a `SKILL UPDATED` banner):

> **Fix All Known P0s First Before 3-Referee Panel (先改好所有已知 P0 再送三审)**
> Whenever any known/self-discovered/Track-B `P0` is open (`p0_count > 0`, broken PDF, or unresolved `<!-- DATA_NEEDED -->` / `% [VERIFY]` / missing Figure 1 on `tier_s`/`tier_a`), do NOT send to Mode A1 (3-Referee Panel / 三审) or Mode B3 (Kill-Argument) yet — fix ALL P0s first (Neon direct for prose/LaTeX; **Neon Harness → Codex `gpt-6.3-astra @ ultra`** for plotting/script P0s), confirm `loop_controller.py check-three-referee "<wsl_project_root>" --loop-type paper` exits `0`, then immediately launch 3-referee review.

#### Track A — Narrative, De-AI & Visual Audit (`Gemini Web Neon Max`)
- **3-Tier Media & Chunked Visual Scan**:
  1. **Routine Rounds (~85%)**: Upload flattened image-free source (`paper_full_textonly.txt` with `\input{}` expanded + `.bib`) — never heavy image PDFs.
  2. **Local Visual Audit**: NEVER bulk-`read_file` (`> 3–5`) PNGs in the main Neon thread; render 100 DPI JPEGs (`pdftoppm`) and for **`> 25`-page manuscripts split into parallel 20–25 page short-lived visual subagents** returning plain-text defects only.
  3. **PDF Visual Scan (1–2 Gates: Core Freeze & Pre-Submission)**: Upload one **150 DPI compressed review PDF** (~2–4 MB) to Gemini Web.
- **Zero-Turn Wait**: Send with `timeout_sec=2400`, then launch ONE background `relay_cli.py poll <job_id> --wait --exit-on-human` and END THE TURN.
- **Gemini Web Token-Limit & Blanket-Refusal Guard** (`references/audit-and-figure-protocols.md` §1):
  - Replies like *"我只是一个文本 AI，在这方面没法帮到你。"* or oversized (`>= 64 KB`) refusals (`token_limit_likely`) route straight to **ChatGPT Web `6.3 Astra Pro` max** without 24h-banning Gemini (Turn-1 automatic; Turn-2+ self-contained handoff).
  - Account-level blanket refusals trigger 24h Gemini cooldown + alternate Gemini profile (or `6.3 Astra Pro` fallback); `gemini_stream_stalled` requires `web_relay_rollover`; broken ChatGPT links auto-request a **backup download link** (`auto_retry_broken_downloads=true`).

#### Track B — Zero-Context Truth & `tier_s` Soundness (`Codex Read-Only` + `ChatGPT 6.3 Astra Pro`)
1. **Codex Local (`read-only` ONLY)** (`references/audit-and-figure-protocols.md` §2): Zero-context numeric audit (raw JSON/CSV vs text/tables, zero hardcoded paths/numbers in plot scripts), **3-layer DBLP/CrossRef citation & attribution audit** (`KEEP/FIX/REPLACE/REMOVE`), and anonymous repro/proof verification.
2. **ChatGPT Web `6.3 Astra Pro` Max (`tier_s` Dual-Channel Convergence / Kill-Argument)**: Recommended at `tier_s` final convergence — run **in parallel** with Gemini Web `Neon` Max (Gemini audits narrative/de-AI/layout while `6.3 Astra Pro` runs independent blind 3-referee or 200-word hostile Kill-Argument on theory/methodology/soundness).

### Stage 6: Neon Triage, Convergence & Pre-Submission Release Gate
1. **Triage (`04_revision_log.md`)**: Classify every critique into `TRUE_DEFECT` / `MISSING_EXPOSITION` / `REVIEWER_MISJUDGMENT` / `OVER_CONSERVATIVE_VETO`. Apply cohesive edits with "牵一发动全身" ripple check; revert if a rewrite regresses relative to prior verified `main_roundN.pdf`.
2. **Record Round & Anti-Polite-Stop**: Log via `loop_controller.py record-round --loop-type paper ...`. Stop **ONLY** on **(1) Submittable Convergence (`status == "completed"`)** OR **(2) Genuine Human Decision Gate** (strategic fork, `ping_pong`, substantive `REPLACE`/`REMOVE` citation claim change, `waiting_human`, user-configured reminder, or `max_rounds=16`). Otherwise immediately open `next-round` in the same turn.
3. **5-Item Pre-Submission Release Checklist (终稿封板前 5 项必检)**:
   - [ ] Blind-review anonymization clean (zero author/email/local path/GitHub username leaks);
   - [ ] Anonymous reproducibility & plotting scripts verified clean-run from relative paths (zero hardcoded paths/numbers);
   - [ ] Frozen sibling paper directories in shared repo verified at **0 bytes diff**;
   - [ ] Clean final PDF (`0` undefined refs/cites, `0` main-body Overfull hboxes, within page cap, chunked visual scan clean);
   - [ ] Full round-by-round PDF snapshots + final submission bundle summary delivered.

---

## 3. Hard Guardrails (Never Violate)
1. **Never fabricate** numbers, citations, p-values, baselines, or proofs — emit `<!-- DATA_NEEDED -->` or `% [VERIFY]`.
2. **Never let Codex edit prose** — Codex in paper mode is strictly `read-only` truth/citation/repro audit.
3. **Never leak** `--anchor` prose into the manuscript or into independent zero-context auditors.
4. **Never patch blindly into a "拧巴" Frankenstein** — protect global narrative flow & human readability above local appeasement.
5. **Never bloat context/traffic** with repeated image PDFs or bulk raw PNG reads in the main Neon thread (use flattened text-only `.tex`, 100 DPI chunked visual subagents, and 1–2 150 DPI PDF gates).
6. **Fix all known P0s BEFORE 3-Referee Panel (先清零 P0 再送三审)** — verify `loop_controller.py check-three-referee --loop-type paper` exits `0` first.
7. **Web Thread Reuse-First**: Reuse the existing healthy `<project>-paper-gemini` (and any active `<project>-paper-gpt`) tab across follow-up rounds so the reviewer retains full manuscript context; open a new tab (`new_thread` / `rollover`, stating a 1-line reason) ONLY for true blind 3-referee / Kill-Argument audits, `thread_limit_reached`, `gemini_stream_stalled`, or an intentional one-time account shift.
