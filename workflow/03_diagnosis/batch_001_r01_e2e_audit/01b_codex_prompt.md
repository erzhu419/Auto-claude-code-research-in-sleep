You are the Tier-1 Local Rigor Gate (read-only audit) for Round 1 of the Code Loop in `/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep`.

Read:
- `workflow/ROADMAP.md`
- `workflow/03_diagnosis/batch_001_r01_e2e_audit/00_round_prompt_injection.md`
- `workflow/03_diagnosis/batch_001_r01_e2e_audit/01_handoff.md`
- `mcp-servers/web-md-relay/codex_account_router.py`
- `mcp-servers/web-md-relay/codex_routed_bin.py`
- `mcp-servers/web-md-relay/codex_wsl_bridge.py`
- `mcp-servers/web-md-relay/loop_controller.py`

Do a concise, rigorous, evidence-backed code audit (cite exact file paths and line numbers). Focus specifically on concrete P0/P1 bugs, concurrency/race conditions, backup auto-redeem guard edge cases, `codex_routed_bin.py` argv/resume parsing, and `loop_controller.py` integration bugs. Do NOT suggest scope cuts.

Output clean Markdown structured as:
1. Findings table (`ID | Severity | File:Line | Concrete Defect | Minimal Fix`)
2. Verification checks you ran (if any)
3. Dual-Model Convergence Declaration (`P0_count`, `P1_count`, `new_direction_proposed`, `disagreement_status`, `goal_achieved`, `verdict`).
