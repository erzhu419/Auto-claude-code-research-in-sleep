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
> **Gemini Blanket-Refusal Guard & Cross-Profile Failover**:
> - If a Gemini Web profile returns a short account-level blanket refusal (`refusal_suspected=true`), `daemon.py` automatically marks that profile into 24h `gemini` cooldown (`gemini_cooldown`) and, on fresh/Turn-1 sends, automatically switches to a healthy alternate signed-in Chrome profile and retries (`auto_failover_used=true`).
> - On Turn-2+ threads where `refusal_suspected=true` and `failover_recommended=true`, NEVER accept the refusal: write a compact context-carryover brief, call `web_relay_rollover(alias=..., site="gemini", expected_model="Neon", switch_profile=true, reason="gemini_refusal_failover")`, and resend on the healthy alternate profile.
> - You can also proactively cool down or uncool a Chrome profile locally via `relay_cli.py cooldown <client_id> --site gemini [--clear]`. If a newly switched Gemini profile pauses with `waiting_human` on a one-time upload consent dialog, ask the user to click Agree/同意 once in Chrome.
>
> **Upload & Bandwidth Hygiene Rule (3-Tier Media Policy)**:
> 1. **Routine Content/Logic/De-AI Rounds (Mode A1 & A2)**: Upload **text-only `.tex` full source** (no image binaries) OR **plain source `.md`** (no images) — NEVER upload heavy image-laden PDFs or raw binary ZIPs on routine prose/structure rounds.
> 2. **Local Figure / Page Image Audits**: NEVER bulk-`read_file` (`> 3–5`) high-res 300 DPI PNGs inside a long-running main Neon conversation (every subsequent turn re-uploads all historical images!). Always spawn a **short-lived isolated `subagent`** reading **96–110 DPI JPEGs** (`pdftoppm -jpeg -jpegopt quality=75 -r 100 ...`, ~40–80 KB/page) and returning ONLY a plain-text defect report to Neon.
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
  4. If an anonymous reproducibility package exists, verify its scripts/configs match the paper's stated protocol without contradictions.
  5. Output structured verdict: `PASS | WARN | FAIL` + itemized mismatches with exact file:line & raw values.

### Mode B2 — 3-Layer Citation & Attribution Audit (Codex `read-only` + DBLP/CrossRef/arXiv)
First run a fast deterministic BibTeX hygiene script (extract all cited keys vs `.bib` keys, flag dead/uncited entries, undefined keys, `Anonymous` authors, missing years/venues). Then have Codex verify cited entries along **three layers**:
1. **EXISTENCE**: Does the paper exist at the claimed arXiv ID / DOI / venue (via DBLP API `https://dblp.org/search/publ/api`, CrossRef `https://doi.org/<doi>`, arXiv)?
2. **METADATA**: Do author names, ordering, title, year, and published venue (not stale preprint when published) match canonical records?
3. **CONTEXT & ATTRIBUTION ACCURACY**: Read the surrounding sentence and comparison tables — (a) does the cited paper actually establish the claim it supports, AND (b) do any cited baseline model/method names and published table numbers truly belong to that cited paper (catching real-paper misattribution errors where a model or table row is attributed to the wrong authors)?
- Per-entry verdict: `KEEP` / `FIX` (metadata only) / `REPLACE` (wrong context) / `REMOVE` (fabricated/unsupportable).
- **Rule**: `FIX` metadata edits may be applied directly by Neon; `REPLACE` / `REMOVE` affecting scientific claims require explicit verification/user approval if non-trivial.

### Mode B3 — Hostile Kill-Argument & Deep Theory Gate (Optional `ChatGPT Web 6.3 Astra Pro Max`, `tier_s` only)
> **Fix-All-P0-First Precondition (先改好所有已知 P0 再送三审)**: Actively fix & verify all known P0 defects first (Neon direct for prose/LaTeX; **Neon Harness → Codex `gpt-6.3-astra @ ultra`** for code/script P0s) until `P0 = 0` (`loop_controller.py check-three-referee "<wsl_project_root>" --loop-type paper` exits `0`), then immediately run Mode B3.

Run once on a stable near-final `tier_s` draft (push scoped branch commit first if code/repro is linked):
- **Prompt**: Do NOT ask for a balanced review. Ask `6.3 Astra Pro` to write the **single strongest 200-word rejection paragraph** a senior Area Chair / OR Referee #2 would write to kill this paper (focusing on tautologies, circular assumptions, unproved steps, killer baselines, or headline-vs-evidence gaps), plus list concrete load-bearing theoretical/methodological defects.
- **Triage**: Neon reads `6.3 Astra Pro`'s attack memo, checks every point against actual manuscript text & raw code/proofs, classifies each as `ANSWERED_IN_TEXT` / `NEEDS_STRENGTHENING` / `TRUE_KILLER_FLAW` / `OVER_CONSERVATIVE_VETO`, and patches cohesively without breaking narrative flow.

---

## 3. Three-Channel Figure & Table Protocol (Stage 2)

| Channel | Best For | Generator | Mandatory Self-Check Before Inserting |
| :--- | :--- | :--- | :--- |
| **A. Data Plots & Tables** | Training curves, ablations, scatter/bar/box/heatmaps, LaTeX comparison tables | Standalone Python (`matplotlib`/`seaborn`, 300 dpi vector PDF/PNG) reading directly from raw JSON/CSV/logs | Exact numbers match raw logs; excluded rows never silently enter averages; print-size font legible (≥8–10pt); colorblind/grayscale distinguishable; no clipped labels or legend covering curves. |
| **B. Architecture / Workflow Diagrams** | System pipelines, multi-layer frameworks, causal/algorithmic topologies | Deterministic **JSON→SVG (`figure-spec`)**, clean **TikZ**, or vector SVG→PDF | Concise labels (no walls of text); minimal clean palette (no loud fills if journal/advisor prefers minimalist style); **do NOT duplicate** what an adjacent pseudocode block already says verbatim. |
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

## 4. Large-Scale Experiment Dispatch Playbook (`scheduler` MCP + CLI & Local Multi-Worker)

Use this playbook in **Stage 2.5** (supplementary experiments for paper completeness or rebuttal) and whenever experiments run in parallel with drafting.

### A. Compute Topology Routing
1. **Special Local Multi-Agent / CLI Workloads** (e.g., launching a local pool of Codex CLI workers):
   - Execute locally in WSL via the unified `~/.local/bin/codex` shim (routed automatically across `~/.codex-accounts/*` with 180s quiet-window stickiness; never touches `~/.codex/`).
   - Respect WSL RAM headroom (keep ≥25% RAM free so Windows host never OOM-freezes).
2. **Standard GPU / CPU Server Experiments** (training, multi-seed sweeps, ablations, checkpoint evaluation):
   - Route through **`scheduler`** across your configured Linux GPU/CPU nodes (plus local GPU fallback). **All monitoring-only Windows nodes — never dispatch compute jobs there.**

### B. Pre-Flight Checklist (Mandatory Before Submitting Jobs)
```bash
# 1. Check heal inboxes & pending escalations first
wsl -- bash -lc '
  test -s ~/.claude/scheduler/HEAL_NEEDS_CLAUDE.md && cat ~/.claude/scheduler/HEAL_NEEDS_CLAUDE.md
  test -s ~/.claude/scheduler/HEAL_NEEDS_USER.md && cat ~/.claude/scheduler/HEAL_NEEDS_USER.md
  true
'
# 2. Run queue invariant doctor (or call MCP `scheduler.doctor(fix=False)`)
wsl -- bash -lc 'python3 "$HOME/.claude/skills/scheduler/scheduler.py" doctor --json'
# If queued-only safe fixes are reported, apply before submitting:
wsl -- bash -lc 'python3 "$HOME/.claude/skills/scheduler/scheduler.py" doctor --fix --json'
```

### C. MCP Tools vs. CLI Subcommands (Antigravity Hybrid Contract)
- **Available via `scheduler` MCP** (fresh Antigravity chats after registering in `%USERPROFILE%\.gemini\config\mcp_config.json`):
  `submit_task`, `cpu_plan`, `submit_cpu_batch`, `dispatch`, `status`, `doctor`, `show_task`, `cancel_task`, `cancel_tasks`, `history`, `task_log` (and `queue_dump` — **AVOID calling `queue_dump()` unfiltered** because `queue.json` can grow huge and overflow context!).
- **Use WSL `scheduler.py` CLI directly** in older chats OR whenever you need MCP-uncovered capabilities:
  - **Zero-turn completion wakeup**: `wait-for --signature '<glob>' --poll 30 --timeout 14400`
  - **Large sweep bulk submit (20+ jobs under 1 lock)**: `submit-jsonl <specs.jsonl>`
  - **Node/campaign reservations & anti-eviction**: `submit ... --reserve-node <node> --reserve-signature-prefix '<prefix>' --reserve-until-file <path> --protect-from-auto-eviction` + `release-node --owner-task <tid>`
  - **Diagnostics & artifact lookup**: `why <tid>`, `results --signature '<glob>'`, `profile-local ...`, `edit <tid> ...`, `priority <tid> high`, `compact` (when `queue.json` grows huge).

### D. Mandatory Submission Rules & Zero-Turn Wakeup Pattern
1. **Convert Paths**: Always pass WSL POSIX paths (`/home/<user>/...`), NEVER Windows UNC paths (`\\wsl.localhost\...`).
2. **Checkpoint & Progress**: Real training runs MUST save full-state checkpoints (`--ckpt-dir` + `--resume-flag`, never bypass with `--allow-no-resume`) and emit `tqdm` or `SCHEDULEURM_PROGRESS` JSON lines; pass `--test-log` / `--test-peak-*` when locally preflighted.
3. **Auto Result Pullback**: Always set `--result-dir` (and optional `--local-result-dir`) on remote jobs so `scheduler.service` automatically rsyncs final logs/metrics back to local on `status=done`.
4. **Soft Pin Default**: Use `--preferred-node` unless a true node-local dependency requires `--require-node`. Never `--force cancel` a running resumable task without explicit user confirmation.
5. **Submit → Dispatch → Zero-Turn `wait-for`**:
   ```bash
   # Launch ONE background run_command (WaitMsBeforeAsync=5000, NotificationTimeoutSeconds=14400) and END TURN:
   wsl -- bash -lc 'python3 ~/.claude/skills/scheduler/scheduler.py wait-for \
     --signature "<Project>/<paper_sweep>/*" --poll 30 --timeout 14400'
   ```
   When `wait-for` exits `0`, ingest auto-pulled `--result-dir` logs, regenerate Stage 2 plots/tables, replace `<!-- DATA_NEEDED -->` slots, recompile, and run Track B read-only numeric verification!

### E. Paper Loop ⇄ Code Hub Handback Commands (When Results Require Algorithm Redesign)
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

