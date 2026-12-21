---
name: gpt-web-review
description: >-
  Lightweight single-shot web document review via web-md-relay (NO Codex, NO 3-tier
  research loop, NO loop_controller, NO workflow/ROADMAP.md). Use whenever the user asks
  to send a local document, draft, plan, paper section, or just-discussed idea to
  ChatGPT Web (GPT-6.3 Astra Pro max effort by default, or Gemini Web Neon max if requested) for
  a single review, automatically drafting the web review prompt from conversation
  context, silently uploading the file(s), saving the full Markdown reply, silently
  downloading and auto-extracting any attachments (including .zip), and reading
  everything back to summarize and advise the user.
---

# Lightweight Single-Shot Web Document Review (`gpt-web-review`)

Use this skill for **fast, single-shot web review** of a local document or just-discussed plan via `web-md-relay`.

## Hard Scope Guard (Do NOT Over-Escalate)

- **NEVER** invoke Codex (`codex` MCP / CLI).
- **NEVER** initialize `research-relay-workflow`, `loop_controller.py`, or `workflow/ROADMAP.md`.
- **NEVER** use the generic `browser` subagent — always use `web-md-relay` MCP tools (or the WSL `relay_cli.py` fallback below in older conversations where MCP tools are not loaded).
- **NEVER** block the user with a multi-question setup wizard. Execute immediately unless the target file is genuinely ambiguous.

## Workflow (4 Automatic Steps)

### Step 1 — Locate Input Document(s) & Auto-Draft Web Review Prompt

1. **Input files (`md_files`) — Save Project Plans Inside the Git Repo**:
   - Use the local file path(s) the user named, or the document just drafted/edited in this conversation.
   - If the user discussed a plan or pivot in chat (or you are drafting a new project plan), save it **inside the project Git repo** (e.g., `<project_root>/workflow/01_plan/<YYYYMMDD>_<slug>.md` or `<project_root>/reviews/<YYYYMMDD_HHMM>_draft_for_review.md`) rather than leaving it ONLY in `.gemini/antigravity/brain/`, and commit + push when authorized.
   - Whenever sending files staged in a scratch/brain directory (`/.gemini/antigravity/brain/` or `/tmp/`), ALWAYS pass `repo_dir="<project_root>"` — `web-md-relay` now **refuses** `brain/`/`scratch` sends that omit both `repo_dir` and any repo URL unless `include_repo_context=false` is explicitly passed for genuinely non-repository documents.
   - `web_relay_send` natively attaches `.md`, `.txt`, `.json`, `.pdf` (and falls back cleanly under `mode: "auto"`).
2. **Self-Containment, Compaction-Recovery & Provenance Audit (CRITICAL for Fresh Zero-Memory Web Threads)**:
   - A fresh ChatGPT / Gemini web thread has **ZERO memory** of prior chats, local repos, or unpublished manuscripts — and long conversations suffer **compaction amnesia** that silently strips exact URLs, discussed paper links, and early user conception!
   - **Mandatory Pre-Draft Disk & Transcript Excavation (NEVER Draft Fresh-Thread Plans From Compressed Memory)**: Before drafting or sending a research plan, architecture pivot, or milestone brief to a fresh web tab (or whenever the conversation has undergone compaction), first recover verbatim ground-truth from disk:
     1. Run `git remote -v`, `git branch --show-current`, `git rev-parse HEAD` (and push `HEAD` before sending so the reviewer can inspect live commits);
     2. Read `workflow/ROADMAP.md`, `ORIGIN_GENESIS.md` (if present), `initial thought/` / `md/` / earlier `*plan*.md`;
     3. If exact external URLs, video/dataset sources, prior-work names, or original user ideas were discussed earlier in a long/compacted chat, grep `<appDataDir>/brain/<conversation-id>/.system_generated/logs/transcript.jsonl` to recover verbatim links and quotes.
   - **5-Anchor Fresh-Thread Checklist + Anti-Name-Drop Rule (NEVER Bulk-Dump Whole Repos, NEVER Drop Bare Names)**:
     - **① Repo & Reusable Code Asset Anchor**: Include the exact GitHub/GitLab HTTPS URL, active branch, pushed commit SHA, and concrete paths to existing reusable code/modules (note clearly if a repo is private and summarize key code). Still pass `repo_dir="<project_root>"` so `web-md-relay`'s `[Repository Context: ...]` fallback verifies repo/branch/SHA.
     - **② Original Conception & Evolution Arc**: Include a dedicated section summarizing the user's original motivation/intuition, prior dead ends/pivots, and how the current proposal evolved from them (attach or excerpt `ORIGIN_GENESIS.md` when available).
     - **③ Verbatim External Data / Media / Benchmark URLs**: Whenever referencing an external dataset, video channel, benchmark, or open-source simulator, include its **exact verbatim URL** and empirical counts/stats — NEVER mention an external channel/dataset by bare name without its link.
     - **④ Concrete Prior-Work / Competitor Contrasts (Zero Bare Name-Drops)**: Whenever claiming to extend, fix, or outperform a specific prior paper/system, **NEVER** reduce it to a bare parenthetical name-drop — provide its arXiv/GitHub URL (when known/recoverable) plus 2–4 crisp lines covering its exact mechanism, concrete limitation, and exact differentiation from this proposal.
     - **⑤ Minimal High-Signal Attachments (1–3 key files)**: Attach the target doc(s) plus at most 1–2 directly referenced core artifacts (e.g., `ORIGIN_GENESIS.md`, Paper 1 PDF/tex/summary, or a concise `context_brief.md`). For tracked projects, run `python3 "$HOME/.aris/relay-dir/loop_controller.py" check-web-package "<project_root>" --doc "<plan.md>" --fresh-thread` before sending.
   - **Fix-All-P0-First Pre-Check for 3-Referee Panel (三审) / Pre-Submission Reviews**: Before sending a simulated **3-Referee Panel (三审)** or final pre-submission review, actively fix & verify all known/self-discovered `P0` blockers first (Neon direct for prose; **Neon Harness → Codex `gpt-6.3-astra @ ultra`** for code/scripts) until `P0 = 0` (`loop_controller.py check-three-referee` exits `0` in tracked loops), then immediately send.
3. **Auto-draft the web review prompt in English (save the user from writing it)**:
   - **Language Rule**: Direct conversation & final synthesis with the user (Step 4) are in **Chinese**, but the **web review prompt sent to ChatGPT Web / Gemini Web** (and any auto-distilled draft/context brief you create for the web reviewer) MUST ALWAYS be written in **English** and request the web model's critique in **English** (even if the user asked in Chinese or the attached manuscript is a Chinese thesis).
   - Synthesize the background, goal, constraints, and any specific focus areas the user mentioned in the current conversation.
   - Ask the web reviewer for a sharp, structured critique:
     1. **Fatal / High-Priority Blockers** (logic gaps, mathematical/methodological flaws, hidden assumptions, experimental or reviewer-fatal risks);
     2. **Medium Issues & Concrete Edits** (specific actionable changes, not vague hand-waving);
     3. **What Already Holds Up** (avoid unnecessary scope cuts);
     4. **Attachment Guidance**: Put the full structured verdict directly in the main Markdown response, and if generating a revised draft, detailed patch, or multi-file bundle, provide it as downloadable file attachment(s) (`.md` / `.zip`).

### Step 2 — Check Relay & Select / Open Background Web Tab

1. Call `web_relay_status` first.
   - If `ext_connected` is `false` (or daemon unreachable), ask the user to open their Chrome window with the `web-md-relay` extension signed into ChatGPT (no need to keep Chrome in the foreground) and pause.
2. **Target model & Pre-Send Thread Reuse Decision (Reuse-First by Default)**:
   - Default model: `site="chatgpt"`, `model="6.3 Astra Pro"`, `effort="max"`. (If the user explicitly asks for Gemini Web, use `site="gemini"`, `model="Neon"`, `effort="max"`.)
   - **Pre-Send Decision Check (Reuse vs. New Tab — NEVER Blindly Spawn a New Tab Every Turn)**:
     1. **Reuse existing thread (DEFAULT for the same conversation / continuous project line)**: Inspect this conversation's previously used alias and `web_relay_status` bindings first. If a healthy bound tab for the same project/workstream already exists on the target site (and has NOT hit `thread_limit_reached`, stall, or downgrade), **reuse that exact alias/tab** and send a concise delta update (new commit SHA / changes / specific questions) so the reviewer keeps full repository & design context instead of re-reading from scratch.
     2. **Open a new clean thread (ONLY when explicitly justified — state 1-line reason first)**: Call `web_relay_new_thread` (or `web_relay_rollover` on the canonical alias) ONLY when:
        - **(a)** No healthy tab exists yet for this project line on the target site/account;
        - **(b)** The review is for an unrelated project or independent side topic;
        - **(c)** A genuine **blind / zero-bias audit** (independent 3-referee panel, Kill-Argument, or anti-anchoring critique) is intentionally needed;
        - **(d)** The prior thread hit `thread_limit_reached`/downgrade/stall, stale turns from an obsolete paradigm would actively mislead, OR you intentionally make a one-time account shift onto a `tui-top`/higher-quota account (then **reuse** that new tab for all subsequent turns!).
     3. **Anti-Alias-Proliferation**: Stick to ONE canonical alias per continuous line (`<project>-review-gpt` / `<project>-review-gemini`, distinct from `<project>-code-gpt` / `<project>-paper-gemini` unless intentionally continuing a loop thread); do NOT invent throwaway per-milestone aliases (`...-m1-review-gpt`, `...-plan-review-gpt`) on every round. When creating a new thread, call `web_relay_new_thread` with `site`, `model`, `effort="max"`, canonical `alias`, and `force_bind=true`.

### Step 3 — Silently Send, Poll Until Complete, Save Reply & Auto-Download/Unzip Attachments

1. Build unique timestamped output paths so repeated reviews never overwrite each other:
   - Base dir: `<doc_parent>/reviews` (or `<workspace>/reviews` when sending multiple files from different folders).
   - `output_md`: `<base_dir>/<YYYYMMDD_HHMM>_<doc_stem>_gpt63_astra_pro_review.md` (or `_gemini_neon_review.md`).
   - `attachments_dir`: `<base_dir>/<YYYYMMDD_HHMM>_<doc_stem>_attachments`.
2. Call `web_relay_send`:
   - `alias`: chosen alias
   - `md_files`: `[<absolute_input_paths>...]`
   - `mode`: `"auto"`
   - `prompt`: auto-drafted review prompt
   - `output_md`: `<output_md>`
   - `download_attachments`: `true`
   - `attachments_dir`: `<attachments_dir>`
   - `timeout_sec`: `2400` (40 min; ChatGPT 6.3 Astra Pro deep thinking commonly runs 5–35 minutes)
3. **Zero-Turn-Burn Background Wait (CRITICAL — Do NOT Spin 60+ `web_relay_poll` Turns!)**:
   - ChatGPT `6.3 Astra Pro` deep reviews often run 10–35 minutes; looping `web_relay_poll(wait_seconds=20)` wastes 30–100+ LLM turns and risks hitting turn limits!
   - Instead, right after `web_relay_send` returns `job_id`, launch **ONE** background `run_command` (`WaitMsBeforeAsync=5000`, `NotificationTimeoutSeconds=2450`) and **END YOUR TURN (call no more tools)** so Antigravity sleeps at **ZERO LLM turns** and automatically wakes you the instant the job completes (or hits `waiting_human`):
     ```bash
     wsl -- bash -lc 'python3 "$HOME/.aris/relay-dir/relay_cli.py" poll <job_id> --wait --exit-on-human'
     ```
   - When woken by task completion:
     - Exit code `2` (`state == "waiting_human"`): pause and tell the user what Chrome needs (login / verification), then resume waiting once they confirm.
     - Exit code `0` (`state == "done"`): parse the JSON output (all attachment cards are already downloaded into `attachments_dir`, and any `.zip` archives are safely auto-extracted into `extracted_dir` / `extracted_files`).
     - If `length_limit_detected == true` on a reused thread, call `web_relay_rollover` with a brief carryover summary and resend.
4. **Silent `6.3 Astra Pro` Downgrade Guard & Auto Cross-Profile Failover WITH Context Carryover (CRITICAL)**:
   - ChatGPT Web can silently hit its `6.3 Astra Pro` quota cap and fall back to a cheaper/faster model while keeping the conversation alive (true `6.3 Astra Pro` deep reviews typically think for many minutes, often 10–25+ min, whereas a downgraded cheaper model finishes in ~1–3 min).
   - On completion, ALWAYS check `model_downgrade_suspected`, `model_downgrade_severity`, `model_downgrade_reason`, `model_label`, `turn_model_slug`, `thinking_sec`, `elapsed_sec`, `failover_recommended`, and `alternate_profiles`:
     - If `model_downgrade_suspected == true` (rate-limit banner, model label/slug drifted away from `6.3 Astra Pro`, OR suspiciously fast `< 3–3.5 min` reply on a heavy document review):
       - **DO NOT** treat it as a valid `6.3 Astra Pro` audit!
       - **If `failover_recommended == true` (another healthy ChatGPT Pro Chrome profile is online in `alternate_profiles`, max 1 retry per healthy profile)**:
         1. **ALWAYS carry full context across accounts** (the backup Chrome profile is a separate ChatGPT account with ZERO shared memory or Projects):
            - *If Turn 1 got downgraded*: keep the **exact same self-contained original `md_files` + full original prompt** (repo URL + 1–3 key docs + factual boundaries).
            - *If Turn 2+ (reused thread) got downgraded*: write a concise, self-contained `<base_dir>/<YYYYMMDD_HHMM>_account_switch_context_brief.md` distilling project goal/URL, key decisions from all prior valid turns on the old account (excluding the discarded downgraded reply), current verified state, and this turn's exact review question; attach `[context_brief.md, <key_docs...>]`.
         2. Call `web_relay_rollover(alias=..., expected_model="6.3 Astra Pro", switch_profile=true, reason="model_downgrade_failover")` (daemon automatically puts the degraded profile in 3h cooldown, opens a clean `https://chatgpt.com/` `6.3 Astra Pro` max tab on the healthy alternate Chrome profile without leaking private Project URLs across accounts, and rebinds the alias).
         3. Re-run `web_relay_send` into a fresh `output_md` (e.g. `..._retry_p2_gpt63_astra_pro_review.md`) + fresh `attachments_dir`, poll until done, and verify the new reply is genuinely `6.3 Astra Pro`.
       - **If NO healthy alternate profile remains** (all connected ChatGPT profiles degraded, or only 1 ChatGPT profile connected): stop, report exact telemetry (`model_label`, `turn_model_slug`, `thinking_sec`, `elapsed_sec`, `downgrade_notice`), mark the saved file as suspected downgraded, and ask the user to switch ChatGPT Pro account in Chrome before resending.
   - **Broken ChatGPT Attachment-Link Guard & Auto Backup-Link Recovery**: ChatGPT Web occasionally generates a broken/expired `.md`/`.zip` download link (dead `sandbox:/mnt/data/...`, HTTP 404/0B/HTML error, or download click yielding no file).
     - On `web_relay_send(..., download_attachments=true)` (`auto_retry_broken_downloads=true` by default): `web-md-relay` detects this automatically, preserves the full original `6.3 Astra Pro` reply Markdown, and sends ONE short follow-up in the **same ChatGPT thread** asking ChatGPT to generate a fresh backup download link (`backup_link_requested=true`), downloading & unzipping the fresh file automatically.
     - If `attachment_download_failed=true` still persists (e.g. on read-only `web_relay_read_last` or if the automatic retry failed): NEVER silently ignore missing attachments — inspect `failed_downloads` and send a short follow-up in the same ChatGPT thread asking for a fresh backup download link (or inline fenced Markdown output if the sandbox expired), then harvest the recovered file.
5. **Gemini Web Token-Limit & Blanket-Refusal Guard (Auto Route to ChatGPT `6.3 Astra Pro` / Cross-Profile Failover)**:
   - When reviewing on `site="gemini"`:
     - **Token-limit / text-AI canned refusal** (e.g., *"我只是一个文本 AI，在这方面没法帮到你。"*, *"我只是一个语言模型，不具备这方面的信息或能力，因此没法帮到你。"*, *"I'm having a hard time fulfilling your request..."*, or a refusal on an oversized `>= 64 KB` payload): `daemon.py` flags `refusal_suspected=true`, `refusal_kind="token_limit_likely"`, `fallback_site="chatgpt"` **without** 24h-banning the Gemini profile, and on fresh/Turn-1 sends (`auto_failover=true`) **automatically routes the exact prompt + attachments directly to a healthy ChatGPT Web (`6.3 Astra Pro`, `max`) tab** (`auto_failover_used=true`, `failover_from_site="gemini"`). On Turn-2+ reused threads where `fallback_site="chatgpt"` is returned, NEVER retry on Gemini — package a self-contained brief and send directly to **ChatGPT Web (`6.3 Astra Pro`)**.
     - **Account-level blanket refusal** (e.g., *"我只是一个语言模型，理解不了这个问题，因此没法帮上忙。"* / *"I'm just a language model and can't help with that."* on a small prompt): `daemon.py` flags `refusal_kind="account_blanket_refusal"`, places the degraded profile into 24h `gemini` cooldown (`gemini_cooldown`), and on fresh/Turn-1 sends switches to a healthy alternate Gemini profile — or **falls back directly to ChatGPT Web (`6.3 Astra Pro`)** if no healthy Gemini profile remains. On Turn-2+ reused threads, NEVER treat the refusal as a valid review: package a concise context-carryover brief and rollover to the alternate Gemini profile (or route to ChatGPT `6.3 Astra Pro` when `fallback_site="chatgpt"`).
     - If an alternate Gemini profile enters `waiting_human` for Gemini's one-time upload consent dialog, pause cleanly and ask the user to click Agree/同意 once in Chrome.
     - If a Gemini reply hits a server-side zombie `Stop` freeze (`stream_stalled=true` or `error_code="gemini_stream_stalled"`), inspect any rescued partial Markdown tail for truncation and open a fresh thread (`web_relay_rollover`) before retrying rather than reusing the wedged thread.

### Step 4 — Read Everything Back & Present Actionable Synthesis

1. Verify `output_md` exists and is non-empty, then read:
   - The full saved `output_md`, AND
   - Every downloaded attachment and every file inside `extracted_files` (for extracted `.zip` archives).
2. Report back concisely to the user with:
   - Clickable `file://` links to the saved Markdown reply and all downloaded/extracted attachment files;
   - **Balanced Gemini Triage** (do not blindly obey overly conservative GPT cuts):
     - **Recommended to Adopt** (concrete bugs, real logic/math/method flaws);
     - **Debatable / Hold Back** (points where GPT is overly conservative or misreads project intent);
     - **Ready Next Step** (concrete edit / deep-research plan ready to dispatch).

### Step 5 — Post-Triage Implementation & Parallel Fan-Out (`Scheme A` Codex Default → `Carbon` `/swarm` on Explicit `/swarm` or Codex `0%`)

- **Neon ALWAYS completes Step 4 triage first** — never waste a worker merely to summarize GPT-6.3 Astra Pro's reply.
- **Quota-Aware Execution Policy**:
  - **Default (No `/swarm` requested & Codex pool has free quota)**: Dispatch via **Scheme A — Neon Harness → Codex `gpt-6.3-astra @ ultra` CLI** to conserve Gemini quota strictly for Neon Hub (never spawn unprompted `/swarm` workers while Codex has free quota, and NEVER spawn `Claude`, `Hydrogen`, or unprompted `Neon` swarm workers):
    - **Single-track code/script edits**: Neon writes a crisp Surgical Harness Prompt in English (approved review findings, file whitelist, invariants, verification tests) and dispatches **Codex `gpt-6.3-astra @ ultra` (`workspace-write`)** via the `codex` MCP tool or WSL `codex exec --sandbox workspace-write -m gpt-6.3-astra -c model_reasoning_effort="ultra"`, then verifies `git diff` & tests directly.
    - **Parallel read-only scouting / diagnostics**: Launch 2–4 concurrent background `run_command`s (`WaitMsBeforeAsync=500`, `NotificationTimeoutSeconds=600`–`1200`) calling `codex exec --sandbox read-only -m gpt-6.3-astra -c model_reasoning_effort="ultra" -o "<report_k.md>" - < "<prompt_k.md>"` in the same turn and **END THE TURN** to wait at zero LLM turns.
    - **Parallel multi-track coding**: Isolate each writer in its own `git worktree add <wt_k> -b work/<slug_k> HEAD`, launch concurrent background `codex exec --sandbox workspace-write -m gpt-6.3-astra -c model_reasoning_effort="ultra"` tasks, then Neon verifies diffs/tests, merges clean commits into the main workspace, and removes temporary worktrees (after `git status --ignored -s` safety check).
  - **Authorized `Gemini Carbon (High)` `/swarm` (Explicit `/swarm` OR Codex Pool `0%` Exhausted)**: Whenever the user explicitly invokes `/swarm` (or asks to use swarm) OR all Codex accounts have `0%` free headroom while Gemini still has quota, you ARE authorized to use `swarm(action="add", model="Gemini Carbon (High)", workspace="share", ...)` (or `workspace="inherit"` for read-only scouts; capped at **`<= 3` Carbon workers**, English briefs only). Land verified edits before killing workers.

## CLI Fallback (Old Conversations Without `web-md-relay` MCP Loaded)

If `web_relay_*` MCP tools are unavailable in the current conversation, run the 100%-equivalent WSL CLI via `run_command`:

```bash
RELAY_DIR="$HOME/.aris/relay-dir"

# 1. Check Chrome extension connection
python3 "$RELAY_DIR/relay_cli.py" status

# 2. Silently open & bind a clean GPT-6.3 Astra Pro (max) tab
python3 "$RELAY_DIR/relay_cli.py" new-thread \
  --site chatgpt --alias "<project>-review-gpt" --model "6.3 Astra Pro" --effort max --force-bind

# 3. Upload local file(s), wait for completion, save reply .md, and auto-download/unzip attachments
python3 "$RELAY_DIR/relay_cli.py" send \
  -a "<project>-review-gpt" \
  -f "<wsl_input_file_path>" \
  --prompt-file "<wsl_prompt_file_path>" \
  -o "<wsl_output_md>" \
  --download-attachments \
  --attachments-dir "<wsl_attachments_dir>" \
  --timeout-sec 2400 \
  --wait
```
