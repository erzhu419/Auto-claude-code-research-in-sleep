# Dual-Track Audit Prompts & Three-Channel Figure Protocols

Load this reference during **Stage 2 (figures)** and **Stage 5 (external reviews & truth audits)**.

---

## 1. Track A — Gemini Web `Neon` Max Review Protocols (`web-md-relay`)

Reuse or open the dedicated paper thread:
```bash
# Assumes ~/.aris/relay-dir -> <repo>/mcp-servers/web-md-relay (auto-created by relay-kit/install_windows.ps1)
wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/relay_cli.py" new-thread \
  --site gemini --project "<workspace>" --task-type paper --model "Neon" --effort max'
```
Send manuscript + attachments with `web_relay_send` (`download_attachments=true`) and wait at **zero LLM turns** via one background command:
```bash
wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/relay_cli.py" poll <job_id> --wait --exit-on-human'
```
> **Gemini Web Token-Limit, Blanket-Refusal, Zombie-Stop & Broken-Link Guard**:
> - **Token-Limit Refusal → Direct ChatGPT `6.3 Astra Pro` (No 24h Gemini Ban)**: Replies like *"我只是一个文本 AI，在这方面没法帮到你。"*, *"I'm having a hard time fulfilling your request..."*, or refusals on oversized payloads (`>= 64 KB`) set `refusal_kind="token_limit_likely"`, `fallback_site="chatgpt"` without 24h-banning Gemini. Turn-1 auto-routes to ChatGPT Web `6.3 Astra Pro` max (`auto_failover=true`); on Turn-2+ threads, package a self-contained handoff and route directly to `6.3 Astra Pro`.
> - **Account-Level Blanket Refusal**: Small-prompt boilerplate refusals (`refusal_kind="account_blanket_refusal"`) place the Gemini profile into 24h `gemini_cooldown`, switching Turn-1 to an alternate healthy Gemini profile (or ChatGPT `6.3 Astra Pro` if none remain). On Turn-2+ threads, write a compact context-carryover brief and call `web_relay_rollover(alias=..., site="gemini", expected_model="Neon", switch_profile=true, reason="gemini_refusal_failover")`. You may also manually toggle cooldown via `relay_cli.py cooldown <client_id> --site gemini [--clear]`; pause once if a new profile shows an upload consent dialog (*"根据图片和文件生成内容"*).
> - **Gemini Zombie-Stop Mid-Stream Stall**: If Gemini freezes mid-stream with `Stop` permanently lit (`stream_stalled=true` / `gemini_stream_stalled`), check the rescued tail for truncation and ALWAYS run `web_relay_rollover` to open a fresh thread before resending.
> - **ChatGPT Broken Attachment-Link Auto Backup-Link Recovery**: On dead `sandbox:/mnt/data/...` links, `web-md-relay` (`auto_retry_broken_downloads=true`) preserves the reply and auto-requests a **backup download link** (`backup_link_requested=true`); if `attachment_download_failed=true` persists (or on `read_last`), send one short follow-up requesting a backup download link before triaging.
>
> **Upload, Text-Only Flattening & Chunked Visual Scan Policy (3-Tier Media Hygiene)**:
> 1. **Routine Content/Logic/De-AI Rounds (Mode A1 & A2 — Flattened Text-Only `.tex`/`.md`)**: Recursively expand all `\input{...}` / `\include{...}` chapters into ONE image-free source bundle (`paper_full_textonly.txt` + `.bib`, stripping comments & binary images) so no subsection is ever dropped or stale. Never upload heavy image-laden PDFs on routine prose rounds.
> 2. **Local Figure & Long-Manuscript Page Visual Audit (Chunked Ephemeral Subagents + 100 DPI JPEG)**: NEVER bulk-`read_file` (`> 3–5`) high-res PNGs inside the main Neon thread. Render pages via `pdftoppm -jpeg -jpegopt quality=75 -r 100 paper/main.pdf page` (~40–80 KB/page). For **long manuscripts (`> 25` pages, e.g., 50p OR journals or 250p dissertations)**, split pages into **parallel short-lived isolated visual subagents of 20–25 pages each** (e.g., `01–25`, `26–55`) returning ONLY plain-text defect lists to Neon (preventing context overflow or tail-page skipping!).
> 3. **Rendered PDF Layout Scan (Mode A3 — 1–2 Times Only: Core Freeze & Final Pre-Submission)**: Downsample the compiled PDF to a **150 DPI lightweight review copy** (~2–4 MB) before uploading once to Gemini Web:
>    ```bash
>    gs -sDEVICE=pdfwrite -dCompatibilityLevel=1.4 -dPDFSETTINGS=/ebook -dNOPAUSE -dQUIET -dBATCH -sOutputFile=paper/main_review_150dpi.pdf paper/main.pdf
>    ```

### Mode A1 — Simulated Top-Venue 3-Referee Panel (`tier_s` / `tier_a`)
> **Fix-All-P0-First Precondition (先改好所有已知 P0 再送三审)**: Before sending to Mode A1, actively fix and verify ALL self-discovered, local-check, and Track B P0s (`P0 = 0`, zero unresolved `<!-- DATA_NEEDED -->` / `% [VERIFY]` slots — Neon direct for prose/LaTeX; **Neon Harness → Codex `gpt-6.3-astra @ ultra`** for code/experiment/script P0s). Confirm `loop_controller.py check-three-referee "<wsl_project_root>" --loop-type paper` exits `0`, then immediately send.

Prompt structure (upload **text-only `.tex` or `.md` without images**; NEVER include "we already fixed X" coaching):
- Target venue & tier (e.g., *Operations Research*, *JMLR*, *NeurIPS*, *TR-C*).
- Ask Gemini Web `Neon` Max to role-play **3 distinct domain referees** (R1: Theory/Methodology, R2: Empirical/Baseline/Rigor, R3: Story/Positioning/Readability) + **Associate Editor / Area Chair synthesis**.
- Require: (1) Major vs Minor weaknesses with exact section/line/table anchors, (2) Positioning gap vs closest prior works, (3) Cohesion / "拧巴" check across sections, (4) Structured closing convergence block (`P0`, `P1`, `P2`, `new_direction_proposed`, `disagreement_status`, `goal_achieved`, `verdict`).

### Mode A2 — De-AI & Code-Agent-Scar Magnifying Glass
Upload current **image-free full `.tex` or source `.md`** (text-only; no figures) and instruct Gemini Web:
- Act as a strict senior editor / university blind-review & AIGC inspector.
- Scan every chapter, table, caption, appendix, and acknowledgments for:
  1. Defensive audit-report / disclaimer phrasing;
  2. **Code-walkthrough / README-style prose & human-unreadable dumps** (narrating class/function names, JSON keys, CLI flags, exit codes, or internal nicknames instead of clean academic/mathematical exposition);
  3. Leaked script names, experiment run IDs (`v75`, `M10.2`, `V01–V12`), branch/hash jargon;
  4. Synonym drift & non-standard Chinese/English terminology;
  5. AI clichés, mechanical parallelisms, `【】`/`「」` formatting artifacts;
  6. Cross-paragraph logical contradictions or awkward revision seams.
- Return exact quoted sentence + location + concrete natural human rewrite.

### Mode A3 — Rendered PDF Page-by-Page Visual & Layout Scan (1–2 Gates Only: Core Freeze & Pre-Submission)
Run ONLY at major structural freeze and final pre-submission (NOT on every routine content round!). Upload a **150 DPI compressed review `.pdf`** (`main_review_150dpi.pdf`, ~2–4 MB; or use an isolated ephemeral subagent scanning 96–110 DPI JPEGs locally) and instruct Gemini Web:
- Inspect the rendered pages with a magnifying glass for visual defects invisible in source code:
  - Figure text too small at print scale, overlapping legends/axes, excessive box whitespace;
  - Missing CJK glyphs (`□`), stray English words inside Chinese figures, inconsistent font family;
  - Awkward page breaks, orphan section headers, tables spilling past margins (overfull hboxes), misaligned columns or inconsistent decimal places;
  - TOC / List of Figures / equation numbering mismatches.
- Distinguish **layout/visual hard defects** from content issues so fixes stay surgical.

---

## 2. Track B — Zero-Context Ground-Truth Audits (`Codex Read-Only` + Optional `GPT-6.3 Astra Pro`)

> **HARD INVARIANT**: In `paper` mode, Codex runs **strictly `read-only`** (`sandbox="read-only"`). NEVER grant `workspace-write` to Codex on manuscript files, and NEVER pass executor summaries, `PAPER_PLAN.md`, or `04_revision_log.md` into zero-context truth audits.

### Mode B1 — Zero-Context Numeric & Reproducibility Audit (Codex `read-only`)
Invoke via `loop_controller.py run-codex "<wsl_project_root>" --loop-type paper --prompt-file <prompt.md> -o <02_truth_audit.md>` (or `codex` MCP `sandbox="read-only"`):
- **Inputs**: ONLY manuscript files (`paper/main.tex`, `paper/sections/*.tex`, or extracted `.docx` text) + raw evidence directories (`results/`, `outputs/`, `logs/`, `*.json`, `*.csv`, anonymous repro scripts, `.lean` files).
- **Audit Checklist**:
  1. Extract every quantitative claim (table cells, inline percentages, deltas, confidence intervals, speedups, sample/seed counts).
  2. Trace each number to its exact raw source file and recompute deltas/CIs independently.
  3. Catch: rounding inflation, best-seed cherry-picking, mixed timing rounds, mismatched network/random seeds across compared methods, config mismatches, caption-vs-table discrepancies, and scope overclaims.
  4. If an anonymous reproducibility package or plotting/table scripts exist, verify: (a) scripts reproduce headline claims cleanly without contradictions, (b) **zero hardcoded absolute local paths or hand-typed result arrays** inside figure/table scripts (must read raw JSON/CSV via relative paths), and (c) zero author/username/path identity leaks on blind-review venues.
  5. Output structured verdict: `PASS | WARN | FAIL` + itemized mismatches with exact file:line & raw values.

### Mode B2 — 3-Layer Citation & Attribution Audit (Codex `read-only` + DBLP/CrossRef/arXiv)
First run a fast deterministic BibTeX hygiene script (extract all cited keys vs `.bib` keys, flag dead/uncited entries, undefined keys, `Anonymous` authors, missing years/venues). Then have Codex verify cited entries along **three layers**:
1. **EXISTENCE**: Does the paper exist at the claimed arXiv ID / DOI / venue (via DBLP API `https://dblp.org/search/publ/api`, CrossRef `https://doi.org/<doi>`, arXiv)?
2. **METADATA**: Do author names, ordering, title, year, and published venue (not stale preprint when published) match canonical records?
3. **CONTEXT & ATTRIBUTION ACCURACY**: Read the surrounding sentence and comparison tables — (a) does the cited paper actually establish the claim it supports, AND (b) do any cited baseline model/method names and published table numbers truly belong to that cited paper (catching real-paper misattribution errors where a model or table row is attributed to the wrong authors)?
- Per-entry verdict: `KEEP` / `FIX` (metadata only) / `REPLACE` (wrong context) / `REMOVE` (fabricated/unsupportable).
- **Rule**: `FIX` metadata edits may be applied directly by Neon; `REPLACE` / `REMOVE` affecting scientific claims require explicit verification/user approval if non-trivial.

### Mode B3 — `tier_s` Independent Blind 3-Referee / Hostile Kill-Argument (`ChatGPT Web 6.3 Astra Pro Max`)
> **Fix-All-P0-First Precondition (先改好所有已知 P0 再送三审)**: Actively fix & verify all known P0 defects first (Neon direct for prose/LaTeX; **Neon Harness → Codex `gpt-6.3-astra @ ultra`** for code/script P0s) until `P0 = 0` (`loop_controller.py check-three-referee "<wsl_project_root>" --loop-type paper` exits `0`), then immediately run Mode B3.

Recommended for `tier_s` final convergence (can run **in parallel** with Gemini Web `Neon` Max Mode A1/A2/A3 — Gemini audits narrative/de-AI/layout while `6.3 Astra Pro` audits theory/methodology/soundness — or seamlessly replace Gemini if long-draft token refusal fires):
- **Option 1 — Independent Blind 3-Referee & Area-Editor Audit**: Send flattened `paper_full_textonly.txt` on a clean blind ChatGPT `6.3 Astra Pro` thread asking for hostile methodology, baseline, and theorem soundness review (plus sibling-paper PDF/branch if checking non-overlap in a multi-paper repo).
- **Option 2 — Hostile Kill-Argument Gate (Existing Project Thread)**: Push scoped branch commit first if code/repro is linked; ask `6.3 Astra Pro` to write the **single strongest 200-word rejection paragraph** a senior Area Chair / OR Referee #2 would write to kill this paper (tautologies, circular assumptions, unproved steps, killer baselines, headline-vs-evidence gaps), plus concrete load-bearing defects.
- **Triage**: Neon reads `6.3 Astra Pro`'s memo, cross-checks every point against actual manuscript text & raw code/proofs, classifies each as `ANSWERED_IN_TEXT` / `NEEDS_STRENGTHENING` / `TRUE_KILLER_FLAW` / `OVER_CONSERVATIVE_VETO`, and patches cohesively without breaking narrative flow.

---

## 3. Three-Channel Figure & Table Protocol (Stage 2)

| Channel | Best For | Generator | Mandatory Self-Check Before Inserting |
| :--- | :--- | :--- | :--- |
| **A. Data Plots & Tables** | Training curves, ablations, scatter/bar/box/heatmaps, LaTeX comparison tables | Standalone Python (`matplotlib`/`seaborn`, 300 dpi vector PDF/PNG) reading directly from raw JSON/CSV/logs via **relative paths** | **Zero hardcoded local paths or hand-typed result arrays**; exact numbers match raw logs; excluded rows never silently enter averages; print-size font legible (≥8–10pt); colorblind/grayscale distinguishable; no clipped labels or legend covering curves. |
| **B. Architecture / Workflow Diagrams** | System pipelines, multi-layer frameworks, causal/algorithmic topologies | Deterministic **JSON→SVG (`figure-spec`)**, clean **TikZ**, or vector SVG→PDF | **Figure 1 Concept/Overview Check**: `tier_s`/`tier_a` papers should include at least 1 intuitive overview figure letting a referee grasp the core idea in 10 seconds (unless venue anchors are text-only). Concise labels; minimal clean palette; **do NOT duplicate** adjacent pseudocode verbatim. |
| **C. Concept / Intuition Figures** | Visual abstracts, intuitive metaphors (e.g., causal wormhole graphs, stalactite pruning, phase transitions, conceptual mechanisms) | **Reuse-First + Dual-Prompt A/B**: first check if a strong sketch/SVG/diagram already exists in repo/chat artifacts to polish; otherwise run Neon's grounded prompt + an alternate clean-metaphor prompt through **`gpt-image-2.6`** (reading `GPT_IMAGE_BASE_URL` / `GPT_IMAGE_API_KEY` / `GPT_IMAGE_MODEL` from `~/.aris/image_api.env` — NEVER commit keys to git!) and/or Antigravity `image-generator` → show side-by-side for user pick | Inspect rendered image for gibberish text, wrong arrows, or misleading visual proportions; overlay crisp vector/LaTeX labels if needed before embedding. |

#### Local `gpt-image-2.6` Invocation Snippet (Reads `~/.aris/image_api.env` Safely)
```bash
# Credentials live ONLY in ~/.aris/image_api.env (chmod 600, outside git):
#   GPT_IMAGE_BASE_URL=https://your-openai-compatible-proxy.example/v1
#   GPT_IMAGE_API_KEY=sk-...
#   GPT_IMAGE_MODEL=gpt-image-2.6
wsl -d Ubuntu-22.04 -- bash -lc '
  set -a && source ~/.aris/image_api.env && set +a
  python3 -c "
import base64, json, os, urllib.request
req = urllib.request.Request(
    os.environ[\"GPT_IMAGE_BASE_URL\"].rstrip(\"/\") + \"/images/generations\",
    data=json.dumps({\"model\": os.environ.get(\"GPT_IMAGE_MODEL\", \"gpt-image-2.6\"), \"prompt\": \"<PROMPT>\", \"size\": \"1536x1024\", \"n\": 1}).encode(),
    headers={\"Authorization\": \"Bearer \" + os.environ[\"GPT_IMAGE_API_KEY\"], \"Content-Type\": \"application/json\"},
)
resp = json.loads(urllib.request.urlopen(req, timeout=180).read())
item = resp[\"data\"][0]
out = \"figures/concept_gpt_image_2_6.png\"
if item.get(\"b64_json\"):
    open(out, \"wb\").write(base64.b64decode(item[\"b64_json\"]))
else:
    urllib.request.urlretrieve(item[\"url\"], out)
print(\"SAVED:\", out)
"
'
```

---

## 4. Paper-Stage Supplementary Experiments & Code Hub Handback

Use this compact playbook in **Stage 2.5** (full cluster `scheduler` flags and anti-fragile remote ops live in `research-relay-workflow/references/ops-and-cli-reference.md` §2B–2C):

### A. Compute Routing & Zero-Turn Wait
- **Local Multi-Agent / CLI Workloads**: Run locally in WSL via `~/.local/bin/codex` (`~/.codex-accounts/*`, 180s quiet-window stickiness, ≥25% RAM headroom).
- **Remote GPU / CPU Cluster Sweeps (`scheduler` MCP + CLI)**:
  - Run `doctor` (`doctor --fix` if safe queued fixes exist) and inspect `~/.claude/scheduler/HEAL_NEEDS_*.md` before submitting.
  - Pass WSL **POSIX paths** (`/home/...`), `--ckpt-dir` + `--resume-flag`, `tqdm`/`SCHEDULEURM_PROGRESS`, `--result-dir`, and prefer `--preferred-node` (never target monitoring-only Windows nodes; **AVOID unfiltered `queue_dump()`**).
  - Use **`submit-jsonl`** for 20+ task sweeps and **`wait-for`** for zero-turn background wakeup:
    ```bash
    # Launch ONE background run_command (WaitMsBeforeAsync=5000, NotificationTimeoutSeconds=14400) and END TURN:
    wsl -- bash -lc 'python3 ~/.claude/skills/scheduler/scheduler.py wait-for \
      --signature "<Project>/<paper_sweep>/*" --poll 30 --timeout 14400'
    ```
  - When `wait-for` exits `0`, verify auto-pulled `--result-dir` logs, regenerate Stage 2 plots/tables, replace `<!-- DATA_NEEDED -->` slots, recompile, and run Track B read-only numeric audit.

### B. Paper Loop ⇄ Code Hub Handback Commands (When Results Require Algorithm Redesign)
Because `loop_controller.py` stores `workflow/loop_state_code.json` and `workflow/loop_state_paper.json` **independently**, escalating an unsatisfactory supplementary experiment back to `research-relay-workflow` loses zero paper progress:
```bash
# 1. Pause Paper Loop cleanly (preserves all drafted sections, anchors, and open slots)
wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/loop_controller.py" record-round "<wsl_project_root>" \
  --loop-type paper --verdict strategic_fork --strategic-fork --p0-count 1 \
  --summary "Supplementary experiment underperformed; escalating back to Code Hub for method/ablation iteration"'
# 2. Switch to research-relay-workflow (Code Hub) until new commit passes Codex + GPT-6.3 Astra Pro (`code_stage_complete`)
#    (uses workflow/loop_state_code.json + <project>-code-gpt without touching paper state)
# 3. Once Code Hub signs off, resume Paper Loop seamlessly:
wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/loop_controller.py" resume "<wsl_project_root>" \
  --loop-type paper --note "Code Hub signed off new commit <SHA>; ingesting refreshed frozen ledgers into Stage 2/3"'
```

