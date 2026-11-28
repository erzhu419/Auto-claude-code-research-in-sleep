# Tier‑1 只读代码审计

**结论 `needs_targeted_fix`。** 本次审计锁定 `f9787a5b356d67876e540c07d3ac65a1d96a5ed1`。18 项中 **2 项 `RESOLVED`，16 项 `PARTIAL`**。新增的 `while-loop`、`6 Pro` 最高档选择、同窗新标签均为 `PARTIAL`。已复现撤销后仍发送模拟兑券 RPC、证据不足仍标记完成，以及取消后进程无法及时退出。

## Git 基线与测试

- `HEAD` 与本地 `origin/main` 一致。`git status -s` 在审计前后均显示 `workflow/loop_active.json`、`workflow/loop_state_code.json` 已修改，以及 `workflow/03_diagnosis/batch_003_r01_gmail_6pro_verify/` 未跟踪。工作区干净这一验收条件未满足。审计使用 HEAD 提交对象，并确认被审源码、测试、ROADMAP 和旧验收表与 HEAD 一致。
- 本地 `upstream/main` 与 merge-base 均为 `3fefd34146d3317e407aec65a5a29335de87b9ee`。相对该基线，HEAD 仅新增文件。`mcp-servers/codex-exec/` 零差异，`server.py` 两端 blob 均为 `357250bfab629648fa501624ac7931810e9dab2c`。
- 全量 pytest 在创建捕获临时文件时中止。加 `-s` 后，又在 `tests/conftest.py:13` 创建隔离测试目录时中止。两个目标测试文件可收集 **28 项**。使用 `--noconftest -s -p no:cacheprovider` 运行无需落盘的子集，实际结果为 **6 passed，22 deselected**。进程管道和 `multiprocessing.Barrier` 可用，依赖临时目录落盘的正式测试仍待执行。
- 补充核验使用内存账本、模拟兑券 RPC、真实子进程管道和 Node VM。两份扩展 JS 均通过语法检查。补充核验未计入 pytest 通过数。本次未写入工作区或默认 Codex home，未发送真实兑券请求，也未操作登录态 Chrome。

## 18 项验收

末列为 [test_codex_account_router.py](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/tests/test_codex_account_router.py) 中的回归用例起始行。`R1-10` 的 `PARTIAL` 仅表示运行证据待补。

| ID | 优先级 | 判定 | 代码核验与反例 | 回归行 |
|---|---|---|---|---|
| R1-01 | P0 | `PARTIAL` | 已在池锁内重探并绑定券 ID 和触发器。模拟自动兑券已 `CONFIRMED`、额度读取仍返回该券可用时，随后手动入口对同一券再发送一次，两次幂等键不同。现有竞争测试让首次发送后券立即消失，未覆盖读取滞后。[决定重检](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/codex_account_router.py:2380) · [事务入口](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/codex_account_router.py:2112) | 511 |
| R1-02 | P0 | `PARTIAL` | 次窗口 1 小时恢复、未知或过期券、非有限需求的现有断言通过只读直调。另复现主窗口已用 98%、普通使用仍允许时，97% 守卫将其判作耗尽并触发 A。次窗口为 `NaN` 也可被忽略并触发 A。[双窗口恢复](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/codex_account_router.py:1579) · [免费额度判断](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/codex_account_router.py:1661) | 345 |
| R1-03 | P0 | `PARTIAL` | 同一 `loop_id` 有版本保护，旧镜像已退出授权读取路径。跨 `configure --reset` 时，复现新循环 B 停止后，旧循环 A 的延迟 `running` 写入重新授权。版本比较只适用于相同 ID。[发布版本检查](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/codex_account_router.py:1245) | 619 |
| R1-04 | P0 | `PARTIAL` | 包装器和控制器直接入口拒绝空池。WSL 桥对显式配置的空池，在缺少 `_router_state` 时仍保留继承的 `CODEX_HOME`，且未注入包装器。已只读复验环境构建结果，上游随后可直接启动 `codex`。[桥接环境](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/codex_wsl_bridge.py:36) · [上游启动](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/codex-exec/server.py:187) | 676、1285 |
| R1-05 | P0 | `PARTIAL` | 跳过首轮直接记第 2 轮会被拒绝。默认最少轮数仍为 1，内存 CLI 可在首轮完成。也复现了第 1 轮只填 `P0=1` 时，该问题未进入台账，第 2 轮无需解决 ID 即可完成。[默认轮数](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/loop_controller.py:99) · [计数与台账](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/loop_controller.py:1143) | 953 |
| R1-06 | P0 | `PARTIAL` | 缺 `result` 会阻断发送。模拟子进程只回 `result:{}`，仍收到 `consume`，尽管正式握手要求 `codexHome` 等字段。发送后同时收到成功 `result` 和错误 `-32602` 时，分类为 `FAILED`，没有进入 `UNKNOWN`。公开协议已确认成功回执枚举。[握手判断](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/codex_account_router.py:675) · [回执分类](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/codex_account_router.py:1503) · [握手协议](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/app-server-protocol/src/protocol/v1.rs#L69-L80) · [兑券协议](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/app-server-protocol/src/protocol/v2/account.rs#L414-L440) | 397 |
| R1-07 | P1 | `RESOLVED` | 只读实测 8 小时 peer 不妨碍 48 小时候选执行 B 救援。A、B 共用已确认事务的冷却，同次评估最多返回一个决定。[触发器选择](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/codex_account_router.py:1644) | 345 |
| R1-08 | P1 | `PARTIAL` | `exec --help` 正确透传。原生 CLI 支持的 `review --help`、`exec review --help` 均被解析成 `exec_new`，可先进入账号选择及自动兑券判断。[参数解析](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/codex_account_router.py:558) | 709 |
| R1-09 | P0 | `PARTIAL` | 普通显式 resume/fork 已按线程查账。原生 `exec resume --last --all` 取消 cwd 过滤，包装器仍只查当前 workspace 并原样转发。模拟 A、B 两个 workspace 分属两个 home 时，即使 B 有更新线程，也用 A 的 home 启动，跨 home 歧义未被拒绝。[`--last` 路由](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/codex_routed_bin.py:79) · [workspace 过滤](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/codex_account_router.py:1188) | 709 |
| R1-10 | P1 | `PARTIAL` | 源码在锁内合并线程表并拒绝归属冲突。已补齐 100 对 OS 进程、200 条记录、JSON 可解析及冲突拒绝的用例。只读挂载阻断该用例所需的真实落盘，执行结果待验。[线程表写入](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/codex_account_router.py:1134) | 803 |
| R1-11 | P0 | `PARTIAL` | resume/fork 会写预留，但固定 alias 路径不查剩余额度，单账号剩 10% 时可同时准入两个各需 6% 的任务。fresh 强制 alias 也可越过严格准入。缓存 generation 检查释放缓存锁后，失效仍可发生在预留提交之前。[固定预留](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/codex_account_router.py:1094) · [强制 alias](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/codex_account_router.py:2072) · [generation 检查](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/codex_account_router.py:2330) | 827 |
| R1-12 | P1 | `PARTIAL` | 已在 spawn 前装 handler。真实子进程复现两例：组长收到 SIGTERM 后退出，忽略 SIGTERM 的后代仍占着 stdout，组长已退出导致升级跳过；桥接子进程已退出，但输入管道保持打开时桥仍阻塞，关闭输入才返回 `143`。[组信号升级](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/codex_routed_bin.py:197) · [桥接读取](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/codex_wsl_bridge.py:199) | 895 |
| R1-13 | P1 | `RESOLVED` | 生产协议的整数用量范围内，85% 优先于 84%，同缺口才比较 reset。相关 pytest 通过，另实测距边界 1 秒、恰好 12 小时和反转输入顺序后的稳定排序。[排序键](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/codex_account_router.py:1949) · [用量字段协议](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/app-server-protocol/src/protocol/v2/account.rs#L795-L805) | 274、284 |
| R1-14 | P1 | `PARTIAL` | 已通过显式 blocked、50% 兑券门槛和容量守恒的 pytest。MILP 只排除 `False`，仍将协议定义为资格不可用的 `null` 计作可用。实测已用 90% 的 `null` 账户获配 10% 免费容量。[MILP 资格判断](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/codex_account_router.py:2510) · [资格字段协议](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/app-server-protocol/src/protocol/v2/account.rs#L347-L350) | 302 |
| R1-15 | P0 | `PARTIAL` | 路由元数据已有 CAS，轮次裁决提交缺少预期 `loop_id` 和版本。内存复验在取证与提交锁之间重置，新循环打开同号轮次后，旧裁决仍被记入。重放时新增期望 SHA 断言也仍被视为相同请求。[取证与提交](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/loop_controller.py:1015) · [重放签名](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/loop_controller.py:872) | 953 |
| R1-16 | P0 | `PARTIAL` | 冷却已从持久 `CONFIRMED` 推导，未决事务有保留规则。但手动 `--force` 可绕过 `SENT/UNKNOWN` 冻结，现有测试还要求此行为。可解析的损坏日志 `[{}]` 通过浅层校验。[日志校验](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/codex_account_router.py:1416) · [手动绕过](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/codex_account_router.py:2112) | 433 |
| R1-17 | P0 | `PARTIAL` | 无 workspace/epoch 会拒绝。最终授权检查在 `SENT` 提交前已释放 `contexts.lock`。以生产函数、线程屏障和模拟 RPC 复现 `PREPARED → 撤销成功 → SENT → RPC`。原测试钩子设在最终检查之前，未命中此区间。[授权锁](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/codex_account_router.py:1390) · [事务提交](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/codex_account_router.py:2186) | 564 |
| R1-18 | P1 | `PARTIAL` | 内存 CLI 接受 Git 中不存在的 40 位 SHA、未提供期望摘要的任意批内文件，以及单独的 `--tests-passed` 布尔值，并标记完成。门槛未核验 HEAD、干净树、真实测试结果，或两份独立审计与附件对同一 revision 的绑定。[证据采集](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/loop_controller.py:375) · [完成门槛](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/loop_controller.py:756) | 953 |

## 新增项

| 项目 | 判定 | 核验结论 |
|---|---|---|
| `while-loop`、提醒、`stop` / `resume` | `PARTIAL` · P1 | 默认 `4` 按 ROADMAP 的“超过 4 轮”实现，第 5 个连续轮次完整记账后暂停。内存 CLI 复现三条边界：提示要求的 `disagreement_status: ping_pong` 被 worker 读取路径当成 `aligned`；worker 非零退出后轮次悬空，`resume` 返回成功但再次执行跑零轮；开轮后的探测期间 `stop` 已返回，探测结束后仍启动 worker。[提醒门槛](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/loop_controller.py:819) · [worker 启动](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/loop_controller.py:1826) · [裁决字段](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/loop_controller.py:1845) |
| ChatGPT `GPT-6 → 6 Pro` 最高档 | `PARTIAL` · P1 | Node VM 正例可从 `6.2 (中)` 选中 `GPT-6` 并到 `6 Pro (最高)`。滑块不响应时，仍报告 `ok:true` 和 `slider:max`。Rollover 复用 `6 Pro (最高)` 时，解析留下括号并无法定位 `GPT-6`，可误把默认的 `GPT-6.2` 拉到最高，随后因模型不匹配而无法自动绑定。[目标解析](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/chrome-extension/content.js:314) · [滑块结果](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/chrome-extension/content.js:694) · [Rollover 参数](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/daemon.py:824) |
| Chrome 同窗新标签 | `PARTIAL` · P1 | Node VM 模拟同一 profile 的两个窗口均打开 ChatGPT。源线程在窗口 2，后台实际以 `active:false, windowId:1` 创建标签。Daemon 选中了正确 profile，扩展仍只按列表中首个同站标签选窗。现有 Python rollout 用例直接模拟插件返回，未执行这段 JS。[创建参数](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/chrome-extension/background.js:1245) · [RPC 参数](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/daemon.py:826) · [现有回归](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/tests/test_web_md_relay.py:687) |

## 收敛证据

已从 HEAD 重算第 002 批账本的 4 份证据，摘要全部匹配。Tier‑2 附件为 **8,330 B**，SHA256 为 `61bab9ee2d7a3c3efd5f37f10266ead55781102b1bb5f46e40ce6df6de4223a3`。该轮绑定的是 `4921e71`，状态为 `budget_exhausted`，回流元数据仅记录 `model_label: "中"`。当前 HEAD 尚无提交内的第 003 批双模型签署与回流证据，因此未达到 ROADMAP 的完成门槛。[旧轮账本](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/workflow/loop_state_code.json:175) · [旧轮回流元数据](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/workflow/03_diagnosis/batch_002_r02_e2e_closure/03_web_diagnosis.md.meta.json:7) · [ROADMAP](/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/workflow/ROADMAP.md:22)

计数沿用上一批按验收项统计的口径。P1 包含原 5 项和新增 3 项，其中 `R1-10` 是运行证据缺口。`aligned` 指本次 Tier‑1 与上一批 Tier‑2 的否决方向及原验收项判定一致。当前 HEAD 的 Tier‑2 独立复核仍待完成。

```yaml
P0_count: 11
P1_count: 8
unresolved_prev_count: 16
new_direction_proposed: "no"
disagreement_status: aligned
goal_achieved: "no"
verdict: needs_targeted_fix
```