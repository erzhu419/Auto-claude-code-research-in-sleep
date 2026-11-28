# Tier-2 战略审计 | Round 1/2

## 结论与证据边界

`needs_targeted_fix`。基于完整的 `01_handoff.md`、`02_codex_audit.md` 及后者引用的 `workflow/ROADMAP.md:19`；未直接读取仓库或 ROADMAP 原文，未独立运行原项目测试。Tier-1 的本地复现不等于服务端兑券语义验证。交接记录的 21/21 与 Tier-1 本轮 7 项通过是不同测试范围，不合并宣称全面通过。

保留三层架构、Bucket-EDF、Wave-SRPT、MILP 和手动优先/自动兜底策略。15/15 原始问题均 Must-Fix；R1-06/09/11/15 从 P1 升至 P0。新增三个系统级验收项 R1-16/17/18（前两项是原问题的跨故障/跨模块扩展，并非声称独立复现的新漏洞）。计数按验收 ID，不是独立根因数量。

## Round 2 必改清单

所有测试默认用 synthetic fixtures / mock RPC，不消费真实券；并发测试必须用独立 OS 进程与确定性 barrier，而非仅线程。目标文件来自 Tier-1；测试可新增至 `tests/`，至少扩展 `tests/test_codex_account_router.py`、`tests/test_web_md_relay.py`。下列验收条件均须执行，不能仅以代码审阅替代。

| ID | Priority | Target File | Exact Acceptance Test |
|---|---|---|---|
| R1-01 | P0 | `mcp-servers/web-md-relay/codex_account_router.py` | 两个独立进程 barrier 同时进入，mock consume 总调用=1；候选99%→94%时自动调用=0；手动与自动竞争亦最多一次。 |
| R1-02 | P0 | `mcp-servers/web-md-relay/codex_account_router.py` | 逐一注入 peer probe error、missing/past reset、NaN/Inf demand、过期券；A调用=0；共享条件无效时B调用=0。 |
| R1-03 | P0 | `mcp-servers/web-md-relay/codex_account_router.py`; `mcp-servers/web-md-relay/codex_routed_bin.py`; `mcp-servers/web-md-relay/loop_controller.py` | A项目授权、B项目执行（含 symlink、-C覆盖、嵌套目录歧义），B不继承pin/demand/spend；A disable后旧授权不可消费。 |
| R1-04 | P0 | `mcp-servers/web-md-relay/codex_routed_bin.py`; `mcp-servers/web-md-relay/loop_controller.py` | 注入空结果、异常、缺失home、继承默认CODEX_HOME；真实Codex启动次数=0；默认home文件哈希不变。 |
| R1-05 | P0 | `mcp-servers/web-md-relay/loop_controller.py` | 第2轮仍有P0→budget_exhausted；第1轮pass→非completed；伪造p0_count=0拒绝；满足全部条件才completed。 |
| R1-06 | P0 | `mcp-servers/web-md-relay/codex_account_router.py` | 初始化失败、{}、错误RPC均不记录成功；发送后超时→UNKNOWN且不重试；符合已验证协议的成功回执才CONFIRMED。 |
| R1-07 | P1 | `mcp-servers/web-md-relay/codex_account_router.py` | 全池耗尽、peer reset 8h、候选99%/48h、券1h、需求合格→B；候选20h→不触发；两者同时满足只调用一次；冷却中均拒绝。 |
| R1-08 | P1 | `mcp-servers/web-md-relay/codex_routed_bin.py`; `mcp-servers/web-md-relay/codex_account_router.py` | 覆盖 global flags、exec --json resume ID、exec resume --json ID、resume --last、--version、/tmp/highlights；resume不调用fresh picker，--version不消费，路径不判heavy。 |
| R1-09 | P0 | `mcp-servers/web-md-relay/loop_controller.py`; `mcp-servers/web-md-relay/codex_routed_bin.py` | run-codex创建thread后新进程resume使用原home；未知/冲突thread退出非零且pick/consume=0；--last无唯一归属则拒绝。 |
| R1-10 | P1 | `mcp-servers/web-md-relay/codex_account_router.py` | 两个独立进程 barrier 写不同tid，重复100次均保留两项且JSON合法；同tid不同alias拒绝静默覆盖。 |
| R1-11 | P0 | `mcp-servers/web-md-relay/codex_account_router.py`; `mcp-servers/web-md-relay/codex_routed_bin.py`; `mcp-servers/web-md-relay/loop_controller.py` | probe旧结果在invalidate后返回不得复活；两进程竞争10% headroom各需6%，最多一个获准；取消回收reservation；未知活跃状态不盲目释放。 |
| R1-12 | P1 | `mcp-servers/web-md-relay/codex_routed_bin.py`; `mcp-servers/web-md-relay/codex_wsl_bridge.py` | 对new/resume分别发送SIGTERM/SIGINT，受控子进程树退出、pipes EOF、reservation释放，退出码正确；无孤儿。 |
| R1-13 | P1 | `mcp-servers/web-md-relay/codex_account_router.py` | 85%与84%同wave同券期，85%优先；仅gap相同时后续tie-break生效；早wave仍优先；12h边界及稳定排序测试。 |
| R1-14 | P1 | `mcp-servers/web-md-relay/codex_account_router.py` | ordinary=false且secondary耗尽时，reset前10%需求免费供给=0；单独primary/secondary重置及券前后容量守恒；独立可行性检查。 |
| R1-15 | P0 | `mcp-servers/web-md-relay/loop_controller.py` | barrier暂停probe，另一进程record-round完成/暂停/预算耗尽，再释放probe，状态不回running；同round同payload幂等，冲突payload拒绝。 |
| R1-16 | P0 | `mcp-servers/web-md-relay/codex_account_router.py` | mock服务端已扣券后丢响应或kill进程；重启并发自动请求不产生第二次consume；pending可见、不会伪造成功；明确未发送才允许新决策。 |
| R1-17 | P0 | `mcp-servers/web-md-relay/codex_account_router.py`; `mcp-servers/web-md-relay/loop_controller.py`; `mcp-servers/web-md-relay/codex_routed_bin.py` | barrier在决策后、发送前撤销授权→consume=0；消费已提交后撤销→禁止新提交、保留在途对账；并发pause/pick/resume无死锁且无旧epoch准入。 |
| R1-18 | P1 | `mcp-servers/web-md-relay/loop_controller.py`; `workflow/ROADMAP.md` | 正确附件回流后hash一致且round/commit匹配；篡改、旧round、重复提交、缺附件或失败测试不能完成；相同提交幂等。 |

## 对应修复动作

- **R1-01**：跨进程池锁覆盖 fresh decision、consume、audit；手动和自动共用锁；自动执行重新检查95%门槛。
- **R1-02**：A要求全池新鲜完整证据；两个触发器均校验有限数值、有效未来时间及候选状态。
- **R1-03**：按 canonical workspace + loop ID + round 绑定授权；按有效cwd解析；disable/pause/terminal撤销。
- **R1-04**：routed 模式空选择/异常/无效home一律拒绝；默认home仅显式非路由模式允许。
- **R1-05**：预算耗尽独立非成功态；账本为唯一事实来源；完成需两轮有效E2E、显式goal及双模型确认、无开放P0/P1。
- **R1-06**：明确区分未发送、明确失败、明确成功和发送后未知；禁止空响应成功。
- **R1-07**：A/B独立评估，共享安全门；一次决策最多一个候选消费。
- **R1-08**：按实际CLI语法解析；非任务命令无消费；未知/歧义resume拒绝；按实际effort参数分类。
- **R1-09**：统一线程事件捕获；resume在选择和消费之前验证归属及home。
- **R1-10**：稳定锁文件保护 affinity 全部读改写；原子替换；保留有效归属。
- **R1-11**：cache generation + 原子准入reservation；退出/取消/崩溃恢复；主副窗口及免费资格保守约束。
- **R1-12**：new/resume共用子进程监督、信号转发、回收与退出码；不修改上游server。
- **R1-13**：同wave同policy可行账号按gap、reset compression、chain urgency字典序；跨wave优先不变。
- **R1-14**：MILP约束ordinary eligibility、primary/secondary与各自reset；语义未知保守或标为不可验证。
- **R1-15**：per-loop锁与版本CAS合并元数据；terminal状态不可被旧快照复活；记录幂等。
- **R1-16**：持久化PREPARED/SENT/CONFIRMED/FAILED/UNKNOWN；先落盘再发送；未知事务冻结自动消费，核实服务端幂等契约前不重发。
- **R1-17**：统一授权epoch及准入线性化点；定义pool/loop锁顺序或无嵌套CAS方案；消费前再次核验，撤销与消费提交串行化。
- **R1-18**：闭环账本绑定commit、round、Tier-1/Tier-2附件SHA256、测试记录和验收状态；附件验证与落盘确认分离。

## 执行顺序与策略边界

1. 先修复 R1-01/02/03/04/06/09/11/15/16/17，封闭不可逆消费、身份隔离、准入和状态边界；R1-05 同阶段修复。使用稳定锁文件，不能锁定随后被 replace 的 JSON inode；持久化事务记录需考虑 fsync 与崩溃恢复。项目授权默认拒绝；撤销前已提交的 RPC 不承诺可取消。
2. 修复 R1-07/08/10/12，统一执行与 resume 路径；R1-13/14 修正优化器的声明与实现偏差；R1-18 完成证据链。禁止为了通过测试放宽生产保护。
3. A/B 独立评估：共享授权、候选完整新鲜证据、有限需求≥0.25w、候选用量≥95%、候选未来自然重置≥36h、6h cooldown、有效券和无未决消费；A 额外要求完整全池耗尽证据及最早自然重置≥24h；B 额外要求券剩余有效期>0且≤2h。A 策略不满足继续检查 B，共享安全门失败均拒绝。双触发只执行一笔。保持当前政策阈值；0.225w 不触发是预期。
4. reservation 仅提供估计准入安全，不等价于服务端零付费保证；若无法验证服务端禁止付费能力或实际用量上界，不宣称严格零付费，保守拒绝不确定任务。MILP 不应成为消费授权来源。
5. Round 2 必须保留完整回归日志、修复 commit、两个 E2E round 的真实证据、附件回流哈希、默认home未写入证据（与其他进程写入区分）、零开放 P0/P1，以及 Tier-1/Tier-2 对相同最终版本的显式确认。Round 1 证据只证明已发生的流程，不能替代 Round 2 回归。若 ROADMAP 原文要求更严格，以原文为准。没有证据证明静默附件回流成功前，不标记成功；本文件生成本身不是回流完成。若两轮额度耗尽但未达标，记录 budget_exhausted（非成功）并撤销授权，不自动增加第三轮。paused/disabled/completed/budget_exhausted 均禁止新自动消费。

## Defer（不阻塞本轮）

阈值调优、需求预测校准、12h 波次宽度优化、MILP 性能提升、分布式数据库迁移、生产环境真实券消费验证（若未取得单独授权）。若服务端幂等/成功回执契约无法核实，则自动兑券保持禁用或不确定状态拒绝，不能将其宣称为已验证可用；若 ROADMAP 必须验证真实消费，则目标尚未完成。

## 双模型收敛声明

`minor` 表示方向和原15项修复一致，但存在四项严重度提升与三项新增验收范围，尚未获 Tier-1 复核。`new_direction_proposed=no` 表示没有替换现有算法或架构路线。以下为 Round 1 未关闭验收项，不是修复后数量。

```yaml
P0_count: 11
P1_count: 7
new_direction_proposed: "no"
disagreement_status: minor
goal_achieved: "no"
verdict: needs_targeted_fix
```
