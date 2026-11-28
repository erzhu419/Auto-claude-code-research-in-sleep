# Auto-claude-code-research-in-sleep — North-Star Research Roadmap & Architecture Anchor

> **Purpose**: Living architecture & verification blueprint for the 2-round live end-to-end validation of our
> **3-Tier Semi-Automatic Research Loop + Multi-Account Codex Quota/Voucher Optimizer**.

## 1. Original Research Thesis & Problem Framing
- **Core Claim / Engineering Goal**:
  Build a zero-interference, unattended-capable 3-tier semi-automatic research loop combining:
  1. **Antigravity (Carbon / Neon)** for coding, analysis, process/summary Markdown handoff, git push, and PI triage;
  2. **Tier-1 Local Rigor Gate (Codex CLI/MCP)** transparently routed across multiple isolated `CODEX_HOME` accounts (`~/.codex-accounts/*`) using a **Bucket-EDF + Same-Wave SRPT + Multi-Voucher Chain** optimizer, **multi-day MILP planner**, and **strictly guarded unattended Backup Auto-Redeem** safety net (manual reminders primary; auto-redeem ONLY when all accounts hit 0% free quota + long natural reset wait + substantial remaining demand, or imminent `<= 2h` voucher expiry on an already-drained `>= 95%` account);
  3. **Tier-2 Milestone Strategic Audit (ChatGPT Web 6 Pro Max)** via `web-md-relay` with background Chrome extension automation, silent in-memory attachment downloads (`.md`/`.zip`), and automatic thread length-limit rollover.
- **Primary Modules Under Audit**:
  - `mcp-servers/web-md-relay/codex_account_router.py`
  - `mcp-servers/web-md-relay/codex_routed_bin.py`
  - `mcp-servers/web-md-relay/codex_wsl_bridge.py`
  - `mcp-servers/web-md-relay/loop_controller.py`
  - `tests/test_codex_account_router.py`

## 2. Code-Stage Completion Standard (Dual-Model Convergence Gate)
This 2-round live E2E test is complete when ALL of the following hold:
1. Two full end-to-end cycles complete cleanly (`handoff .md` → Tier-1 routed Codex audit → `git push` → Tier-2 ChatGPT `6 Pro` Web send/poll + silent `.md`/`.zip` attachment archival → Antigravity triage & code fixes → Round 2 closure verification).
2. All actionable P0/P1 defects identified in Round 1 by Tier-1 Codex and Tier-2 ChatGPT `6 Pro` are fixed in code with unit tests and verified passing (`pytest` 100% pass, zero upstream ARIS modifications, zero writes to `~/.codex` or `C:\Users\erzhu\.codex`).
3. Neither Antigravity nor GPT proposes unresolved blocking defects or ping-pong reversions.
4. `loop_controller.py record-round` marks the loop `completed` and automatically disarms `active_loop_context.json`.

## 3. Architecture Evolution Log (`v1 -> ...`)
- `v1 (2026-11-28)`: Initial 2-round E2E verification roadmap for multi-account Codex router + Web MD Relay loop.
