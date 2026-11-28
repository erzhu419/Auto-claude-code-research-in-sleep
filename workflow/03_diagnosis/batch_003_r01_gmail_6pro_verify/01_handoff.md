# Batch 003 — Round 1 Handoff (`erzhu419@gmail.com` / ChatGPT `6 Pro` 最高强度)

## 1. 本轮上下文与可验证基线
- **代码仓库**：`https://github.com/erzhu419/Auto-claude-code-research-in-sleep`（分支 `main`）
- **被审提交（Clean Code HEAD）**：`f9787a5b356d67876e540c07d3ac65a1d96a5ed1`（包含 `8c9b74d` 全部 16 项 R2 修复 + `314aff8` `while-loop` >4 轮提醒/`stop`/`resume` 与 ChatGPT `GPT-6 → 6 Pro` 滑块最高档修复 + `f9787a5` `ROADMAP.md` v2 更新）
- **本地完整测试（可写 WSL 环境）**：`pytest tests/test_codex_account_router.py tests/test_web_md_relay.py -v` → **`28 passed in 12.27s`**（含 100× OS 进程 barrier、真实跨进程 `revoke_loop_context` vs `SENT` 竞争、`SIGKILL` 升级回收、`while-loop` >4 轮提醒与手动 `stop`/`resume`）；Windows Node `v22.18.0` `node --check` 两份扩展 JS 通过；仓库与全局 `SKILL.md` `diff -u` 为零。
- **零侵入核验**：默认 WSL `/home/erzhu419/.codex/auth.json`（`2026-11-21 09:48:51`）与 Windows `C:\Users\erzhu\.codex\auth.json`（`2026-11-28 08:31:40`）完全未动；上游 `mcp-servers/codex-exec/server.py` 零差异（blob `357250bfab629648fa501624ac7931810e9dab2c`）。
- **Tier-1 Codex 路由实测**：因 `zl701465` 余量降至 `4%`（`96% used`，自动降级为 Tier-2 `TIGHT_FREE_FINISH`），路由器自动将本轮 Tier-1 Codex（`gpt-6.2-sol`, `ultra`, `read-only`）路由至 **`erzhu419-gmail` (`erzhu419@gmail.com`, 剩余 75%)**，线程 `01a22103-5b04-7661-b93c-1c3261aa3a77` 已固定绑定。
- **随附 Tier-1 审计证据**：
  - `02_codex_audit.md`：`15,159 B`，SHA256 `c454b2147f51db76a9e652f612e883a75ad281c137475ceb3359bd1c433adf43`

## 2. 本轮 PI 诚实分诊（绝不宣称提前关闭）
我们完整复核了 Tier-1 Codex 在 `02_codex_audit.md` 中通过对抗脚本复现的精确反例。**本轮认同 `needs_targeted_fix`（不申请提前关闭）**，并拟在下一轮（Round 2）一次性彻底收口以下真实缺口，同时请 Tier-2 `6 Pro` 对收敛边界与分诊优先级给出战略裁决：

### A. 确认真实且将在 Round 2 全部修复的核心缺口
1. **事务与授权硬边界（P0）**：
   - `R1-17`：在 `_execute_redeem_tx_unlocked` 中将 `contexts.lock` 持续持有跨越“最终授权/epoch 校验 + `SENT` fsync 落盘”（严格锁序 `pool.lock -> contexts.lock`，无死锁），彻底消灭 `PREPARED → revoke → SENT → RPC` 窗口。
   - `R1-03`：在 `loop_contexts.json` 引入跨 `configure --reset` 的工作区级单调 `workspace_gen`（记录最新 `loop_id` 与递增代次），防止旧 `loop_id` 的延迟 `"running"` 发布在新 loop 停止后复活授权。
   - `R1-01`：当 `consume_tx.json` 已存在同一 `voucher_id` 的 `CONFIRMED` 记录（即使服务端读取滞后仍返回该券）时，自动与手动入口均拒绝重复消费同一券。
   - `R1-06`：JSON-RPC 响应若同时包含 `"result"` 和 `"error"` 判为 `UNKNOWN`（不得判 `FAILED`）；核对握手 `result` 必需字段（遵循 Codex app-server 协议），不满足则不发送 `consume`。
   - `R1-16`：`consume_tx.json` 加载增加记录级结构校验（拒绝 `[{}]` 等缺必需字段的伪 JSON 损坏）；未决 `SENT`/`UNKNOWN` 事务不再允许普通 `--force` 绕过（仅显式人工对账命令后解除）。
2. **隔离准入、CLI、信号与状态机（P0/P1）**：
   - `R1-04`：`codex_wsl_bridge.build_upstream_env` 在显式配置了 `CODEX_ACCOUNTS_ROOT` 时一律注入 fail-closed `codex_routed_bin.py`（即使空池尚无 `_router_state`），并清除继承的默认 `CODEX_HOME`。
   - `R1-08 / R1-09`：`review --help` / `exec review --help` 归入 `passthrough`；`--last --all` 跨全表检测多 home 歧义并 fail-closed 拒绝。
   - `R1-11`：`reserve_for_alias` 与 `force_alias` 同样校验剩余可用余量并拒绝超卖；预留提交前在同一 `cache.lock` 临界区复核 generation。
   - `R1-12`：`codex_routed_bin` 按进程组存活（`os.killpg(pid, 0)`）升级 `SIGKILL` 回收孤儿孙进程；`codex_wsl_bridge` 在上游子进程退出后不再死等 stdin EOF。
   - `R1-15`：`record-round` 校验预期 `loop_id` + `state_version` CAS；重放签名纳入 `sha256_asserted`。
   - `R1-18`：在 Git 仓库内用 `git rev-parse --verify <sha>^{commit}` 验证真实存在的提交，完成态强制要求 `--verify-sha256` 明确断言且拒绝空/虚构 SHA。
   - `R1-02 / R1-14`：拒绝 `secondary_used_pct=NaN` 触发 Trigger A；MILP 对 `ordinary_usage_allowed is None`（未知资格）采取保守处理（不假设可用或自动恢复）。
3. **新增功能缺陷（P1）**：
   - `while-loop`：同时兼容 `disagreement_status` 与 `disagreement` 字段；worker 非零退出时自动回滚悬空未记账轮次使 `resume` 可恢复；`_open_next_round` 探测结束后再复核一次状态（若期间已 `stop` 则不启动 worker）。
   - `content.js` / `background.js`：`parseChatGptTarget` 剥离括号内强度文本（修复 rollover 复用 `6 Pro (最高)` 留括号问题）；`applySliderMax` 在滑块无响应时返回 `false`；`open_new_thread` 支持传入 `source_tab_id` 精确定位源标签所在 `windowId`。

### B. 请 Tier-2 `GPT-6 Pro` 重点仲裁的 3 个战略问题
1. **关于 `R1-02` 的 97% 守卫线**：我们保留 `97%` 免费额度提前护栏（避免直接烧付费 credits）是否合理，还是应当仅在 `ordinaryUsageAllowed=false` 或 `100%` 时才允许 Trigger A？
2. **关于 `R1-05` 的 `P0` 台账与最少轮次**：若调用方只传 `--p0-count 1` 未传 `--new-issue`，应自动生成占位 open issue 记入台账（还是直接拒绝无对应明细的 `--p0-count > ledger_p0`）？默认 `min_rounds_for_completion` 保持 `1`（由任务按需配置 `--min-rounds 2`）是否合理？
3. **收敛止损清单**：请给出下一轮（Round 2）**精确、封闭、不继续无限膨胀的最终验收清单**（明确哪些是真正阻塞生产的 P0/P1、哪些应停止过度设计），以便 Round 2 修复并跑完真实可写全量 `pytest` 后能够干脆收敛签收。

## 3. 请 Tier-2 输出要求
1. 请务必在回复中生成一个完整、可直接下载的 **`.md` 附件**（例如 `r01_gmail_6pro_verdict.md`），以便本地 `web-md-relay` 静默回流并校验 SHA256。
2. 请在正文中或附件末尾给出标准双模型收敛声明 YAML（`P0_count`, `P1_count`, `unresolved_prev_count`, `new_direction_proposed`, `disagreement_status`, `goal_achieved`, `verdict`）。
