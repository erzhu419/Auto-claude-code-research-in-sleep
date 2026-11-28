你是本项目的 Tier-2 战略审计官（ChatGPT 6 Pro），当前正在进行 **Round 1（共 2 回合闭环验证）**。

已附两份完整文档：
1. `01_handoff.md`：本轮系统架构、多账号优化器算法（Bucket-EDF + Wave-SRPT + MILP + 4 条件兜底自动重置券）、实测数据与待审问题；
2. `02_codex_audit.md`：Tier-1 本地 Codex（已由隔离账号 `zl701465` 自动路由执行）给出的 15 项代码审计结论（`R1-01`..`R1-15`，含 5 项 P0 与 10 项 P1）。

请围绕 `workflow/ROADMAP.md` 与这两份文档给出简洁、犀利、可落地的 Tier-2 审计意见：
1. **分诊确认（Must-Fix vs Defer）**：对 Tier-1 Codex 指出的 `R1-01..R1-15`，确认哪些必须在 Round 2 立刻修复（特别关注跨进程防重复兑券锁、路由 fail-closed 隔离、项目级上下文防串扰、预算耗尽与完成态分离、Trigger A/B 协作边界），以及是否有 Codex 漏掉的系统级设计隐患。
2. **输出可下载附件（必须项，用于验证静默附件回流）**：请用 Python 代码执行环境生成一个名为 `r01_web_pro_review.md` 的 Markdown 文件（也可以附带打包 `r01_web_pro_review.zip`）并在回复中提供下载链接，文件内容包含你完整的 Round-2 必改清单（带 `ID | Priority | Target File | Exact Acceptance Test`）与双模型收敛声明。
3. **双模型收敛声明**（放在回复末尾）：明确列出 `P0_count`、`P1_count`、`new_direction_proposed`（`yes`/`no`）、`disagreement_status`（`aligned`/`minor`/`ping_pong`）、`goal_achieved`（`yes`/`no`）、`verdict`（`needs_targeted_fix` 等）。
