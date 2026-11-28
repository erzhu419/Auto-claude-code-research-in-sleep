# Auto-claude-code-research-in-sleep — North-Star Research Roadmap & Architecture Anchor

> **Purpose**: Living architecture & verification blueprint for the **3-Tier Semi-Automatic Research Loop + Multi-Account Codex Quota/Voucher Optimizer** (`while`-loop model, strictly fail-closed routing, and ChatGPT `6 Pro` Max Web Relay).

## 1. Original Research Thesis & Problem Framing
- **Core Claim / Engineering Goal**:
  Build a zero-interference, unattended-capable 3-tier semi-automatic research loop combining:
  1. **Antigravity (Carbon / Neon)** for coding, analysis, process/summary Markdown handoff, git push, and PI triage;
  2. **Tier-1 Local Rigor Gate (Codex CLI/MCP)** transparently routed across multiple isolated `CODEX_HOME` accounts (`~/.codex-accounts/*`) using a **Bucket-EDF + Strict Same-Wave SRPT + Multi-Voucher Chain** optimizer, **dual-window + 50%-floor MILP planner**, and **strictly guarded unattended Backup Auto-Redeem** safety net (manual reminders primary; auto-redeem ONLY when all accounts hit 0% free quota + long dual-window natural recovery + substantial remaining demand, or imminent `<= 2h` voucher expiry on an already-drained `>= 95%` account);
  3. **Tier-2 Milestone Strategic Audit (ChatGPT Web `6 Pro` 最高强度)** via `web-md-relay` with background Chrome extension automation (`GPT-6` + max slider -> `6 Pro`), same-window tab creation, silent in-memory attachment downloads (`.md`/`.zip`), and automatic thread length-limit rollover;
  4. **True `while`-Loop Orchestration**: continuous `while should_continue:` rounds (`loop_controller.py while-loop` / `run-cycle`), pausing for human intervention ONLY after a complete round (`ping_pong`, `strategic_fork`, `pause_each_round`, or exceeding `--remind-after-rounds 4`), with explicit `stop` / `resume` commands and workspace authorization revocation in `loop_contexts.json`.
- **Primary Modules Under Audit**:
  - `mcp-servers/web-md-relay/codex_account_router.py`
  - `mcp-servers/web-md-relay/codex_routed_bin.py`
  - `mcp-servers/web-md-relay/codex_wsl_bridge.py`
  - `mcp-servers/web-md-relay/loop_controller.py`
  - `mcp-servers/web-md-relay/chrome-extension/content.js`
  - `mcp-servers/web-md-relay/chrome-extension/background.js`
  - `tests/test_codex_account_router.py`
  - `tests/test_web_md_relay.py`

## 2. Code-Stage Completion Standard (Dual-Model Convergence Gate)
This Code Loop stage is complete when ALL of the following hold:
1. All 18 audit items (`R1-01..R1-18`) from [r02_web_pro_verdict.md](03_diagnosis/batch_002_r02_e2e_closure/attachments/r02_web_pro_verdict.md), plus the true `while-loop` (`remind_after_rounds=4`, `stop`/`resume`) and ChatGPT `6 Pro` max-slider selection fixes, are verified in code on a clean committed revision (`commit_sha`) with full tests passing (`pytest` 100% pass, zero upstream ARIS modifications, zero writes to `~/.codex` or `C:\Users\erzhu\.codex`).
2. Active-batch Tier-1 Codex (`erzhu419-gmail`) and Tier-2 ChatGPT `6 Pro` (`erzhu419@gmail.com`) both independently verify the committed revision, with silent attachment flowback SHA256-verified on disk.
3. Zero unresolved P0/P1 defects, zero new required direction, zero ping-pong disagreement (`disagreement_status == aligned`), and explicit dual-model approval (`goal_achieved=true`, `tier1_verdict` + `tier2_verdict` approved).
4. `loop_controller.py record-round` marks the loop `completed` and automatically revokes workspace authorization in `~/.codex-accounts/_router_state/loop_contexts.json` (legacy `active_loop_context.json` removed).

## 3. Architecture Evolution Log (`v1 -> v2`)
- `v1 (2026-11-28)`: Initial 2-round E2E verification roadmap (`batch_001` & `batch_002`, ended `budget_exhausted` with 2 RESOLVED / 16 PARTIAL).
- `v2 (2026-11-28, ROADMAP_UPDATE)`: Closed all 16 PARTIAL items (`8c9b74d`), replaced legacy `active_loop_context.json` with monotonic version-guarded `loop_contexts.json` under `contexts.lock`, added true `while-loop` (`remind_after_rounds=4`, `stop`/`resume`), and fixed ChatGPT `6 Pro` max-slider selection + same-window tab creation (`314aff8`). Re-auditing end-to-end in `erzhu419@gmail.com` (`GPT-6 Pro` 最高强度).
