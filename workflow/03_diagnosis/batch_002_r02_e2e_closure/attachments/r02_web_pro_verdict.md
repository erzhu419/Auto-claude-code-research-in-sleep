# Tier-2 战略审计｜Round 2/2 最终验收

## 判定
`needs_targeted_fix`；2 RESOLVED、16 PARTIAL、0 UNRESOLVED。11 P0 + 5 P1 未关闭。与 Tier-1 最终审计一致；不认可 handoff 的全关闭声明。计数按原验收 ID，非独立根因。R1-10 为纯覆盖缺口，其余 PARTIAL 有具体缺陷或反例。未发现需独立新增 ID 的证据；不等于证明不存在其他漏洞。

## 18 项最终验收表
目标文件 basename 默认位于 `mcp-servers/web-md-relay/`；ROADMAP 路径单列。回归扩展 `tests/test_codex_account_router.py` 和 `tests/test_web_md_relay.py`。所有消费测试默认 mock，不触发真实券。

| ID | Priority | Status | Target File | Remaining defect / evidence | Exact Acceptance Test |
|---|---|---|---|---|---|
| R1-01 | P0 | PARTIAL | codex_account_router.py | 锁外 peer 快照及仅 alias 匹配 | 锁内重探全池并绑定 exact voucher ID/trigger/epoch；手动与自动 barrier 竞争最多一次，快照或券变化时旧决策不得发送。 |
| R1-02 | P0 | PARTIAL | codex_account_router.py | secondary 1h 恢复仍判 earliest 48h；未知券期获准 | 按真实双窗口恢复计算最早可用时间；未知/过期券及非有限输入拒绝；保留 A/B 独立性。 |
| R1-03 | P0 | PARTIAL | codex_account_router.py; codex_routed_bin.py; loop_controller.py | 延迟 running 发布复活撤销授权；legacy mirror 陈旧 | 生产路径 barrier：暂停发布，disable/pause/terminal 后释放，旧授权不得恢复；清除或禁用 legacy mirror。 |
| R1-04 | P0 | PARTIAL | codex_routed_bin.py; loop_controller.py | 零可用 homes 时仍继承默认环境 | 两入口分别测试空发现、最后 auth.json 消失、继承默认 home；实际启动=0，默认 home 无写入。 |
| R1-05 | P0 | PARTIAL | loop_controller.py | 首条记录为 round 2 仍可 completed | 强制有效连续 round 1/2、active round 与真实历史；缺轮或伪造计数拒绝，预算耗尽非成功。 |
| R1-06 | P0 | PARTIAL | codex_account_router.py | 初始化发送与分类定义不一致 | mock 缺 result 的 initialize：consume=0；任何已发送后不明确结果均 UNKNOWN；成功契约需验证，否则禁用自动消费。 |
| R1-07 | P1 | RESOLVED | codex_account_router.py | 8h peer / 48h candidate 的 B 救援、共享冷却及单一决策已验证 | 保留回归，不重开；与 R1-02/01 的共享安全门联合测试。 |
| R1-08 | P1 | PARTIAL | codex_account_router.py; codex_routed_bin.py | exec help/fork 错判 fresh | help 不 pick/consume；fork 按明确线程归属或拒绝；未知命令默认拒绝路由。 |
| R1-09 | P0 | PARTIAL | codex_account_router.py; codex_routed_bin.py; loop_controller.py | --last 多 home 歧义、独立 run 绕过 affinity | 所有入口 controller create→新进程 resume/fork 固定 home；未知或歧义 pick=consume=0。 |
| R1-10 | P1 | PARTIAL | codex_account_router.py | 15/100 进程对，覆盖未达标 | 100 次 OS barrier 两写入均保留、JSON 合法；冲突归属拒绝。仅测试缺口。 |
| R1-11 | P0 | PARTIAL | codex_account_router.py; codex_routed_bin.py; loop_controller.py | 单账号10%仍准入两个6%；resume 无 reservation；活跃 PID TTL 被清 | 无替代账号 barrier 最多准入一个；过期 generation 不得用于准入；resume 同样预留，活跃/未知状态不释放。 |
| R1-12 | P1 | PARTIAL | codex_routed_bin.py; codex_wsl_bridge.py | spawn 后才装 handler；非协作子进程可阻塞 | new/resume 在 spawn 边界及运行中测试 SIGTERM/SIGINT；不响应者有界升级终止，整个进程组回收、EOF、正确退出码。 |
| R1-13 | P1 | RESOLVED | codex_account_router.py | 严格 SRPT、12h 边界、稳定排序已验证 | 保留原测试，不重开。 |
| R1-14 | P1 | PARTIAL | codex_account_router.py | blocked 账号可通过10%用量兑券获得免费供给，低于50%执行门槛 | 有券和 in-horizon reset 的反例；兑券动作满足实际门槛及可用资格，未知资格不假设恢复，独立检查容量守恒。 |
| R1-15 | P0 | PARTIAL | loop_controller.py | 仅 round 匹配；不同 issue 内容可视作相同 replay | 跨 loop reset barrier 拒绝旧 merge；CAS/版本检查；完整规范化 payload 哈希，同内容幂等、异内容拒绝。 |
| R1-16 | P0 | PARTIAL | codex_account_router.py | CONFIRMED 后 audit 前崩溃丢冷却；损坏日志默认空；裁剪可丢未决 | kill/restart 注入各事务边界，冷却由耐久事务推导，损坏拒绝，未决不可裁剪，手动也不能绕过未知事务。 |
| R1-17 | P0 | PARTIAL | codex_account_router.py; codex_routed_bin.py; loop_controller.py | 缺 workspace/epoch 仍授权；未测真实撤销路径 | 所有自动消费入口要求绑定授权；独立进程实际 revoke 与 SENT 提交竞争，撤销先发生则 RPC=0，已提交仅对账。 |
| R1-18 | P1 | PARTIAL | loop_controller.py; workflow/ROADMAP.md | 证据可选，无有效 commit、附件及测试也可完成 | 强制有效 revision、active batch/round、两模型批准、附件实际回流 SHA256、完整测试结果；缺失/篡改/跨轮/失败一律不能完成。 |

## 证据链核对
- Round 1 `01_handoff.md`：9084 B，SHA256 `b5691672f0621037faee6fe80d24c143a9d1e3a540dfbe2d812c65afb3499d0c`，本地独立重算匹配。
- Round 1 `02_codex_audit.md`：13396 B，SHA256 `5a54ca82a04d9d501597ceb02118e44342555151bc94e5b361f0da0da73a6054`，本地独立重算匹配。
- Round 1 `03_web_diagnosis.md`：8307 B，声明 SHA256 `a8ffaf8aaf8ec1b4fc62aa7b3f45da068cbab73382a43fa27fe3c3efa1190b3e`；当前沙箱无原件，仅 Tier-1 报告匹配，未独立重算。
- Round 1 `r01_web_pro_review.md`：10681 B，SHA256 `b0166eeb1a00d72fa3cb62e4824c3376a25cac1348e85cf572111aafd909313d`，本地独立重算匹配。说明原附件与交接账本字节一致；本地回流实际路径由 Tier-1 报告支持。
- Round 2 输入 handoff：8147 B，SHA256 `117f2cefd06e38e0d2a993affad51b0caac4c0acb0704d268434af3a3fbd0039`。
- Round 2 输入 Codex audit：13262 B，SHA256 `3a050e5468b128e1dc8dc47f2c10547e60d9f0fca8a7879d0999a387965d16df`。
- 26/26 (4.91s) 为 handoff 自报；Tier-1 只运行 8 passed / 18 deselected，不能算作18失败，也不能确认26通过。反例足以否决关闭。
- Tier-1 报告审计时 HEAD=ad6cbe0、修复在 working tree，与用户称刚推送并不一定矛盾（可能先审后推），但无最终 SHA/树一致性证据，不能签署 origin/main 最终版本。账本仍 running 且只有 Round 1 verdict。handoff 的 next-round probe 是部分 E2E，不是最终闭环。
- 默认 home/上游未改为 handoff 声明，非本次独立验证。服务端 consume 成功回执契约仍未证实。
- 本报告生成不代表 Round 2 静默回流完成；本地接收方需重算 SHA256、绑定 batch/round/revision，并记录接收证据。没有直接读取仓库或 ROADMAP 原文，没有独立运行项目测试；以 Tier-1 引用的 ROADMAP 完成约束及 Round 1 原验收表复核。

## 最终处置
1. 到达 2 轮预算后，控制器应记录 `budget_exhausted` 非成功态并撤销自动消费授权；若控制器自身不可信，先通过独立操作禁用自动消费及阻止不安全路由，再记录真实状态。不得把本报告当作通过签名，不自动启动第三轮。
2. 后续修复需另行授权预算。按事务与授权（01/02/03/06/16/17）、隔离准入（04/09/11）、状态及证据（05/15/18）、CLI/取消/优化器与覆盖（08/10/12/14）收敛；07/13仅保留回归。无须重构或调参。
3. 全量可写环境回归、反例及故障注入通过后，绑定最终 commit 与测试日志及两份模型审计；验证连续两轮历史与附件回流，才可由控制器标记 completed。若另行开新批次，保留本批次失败事实。
4. 预算/配额预留仅为估计保护，不能声称服务端零付费保证。自动消费的安全测试不要求真实券消费；协议不明时禁用或拒绝。

## 最终双模型收敛声明
双方对否决、开放项及严重度一致，`aligned` 不代表产品完成。
```yaml
P0_count: 11
P1_count: 5
unresolved_prev_count: 16
new_direction_proposed: "no"
disagreement_status: aligned
goal_achieved: "no"
verdict: needs_targeted_fix
```
