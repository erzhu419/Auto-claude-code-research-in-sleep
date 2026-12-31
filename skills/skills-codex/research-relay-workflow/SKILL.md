---
name: research-relay-workflow
description: >-
  接手或继续研究项目，自动判断起点，按最新证据推进代码、实验和网页审查，支持 Goal 跨回合续跑、补审、Gemini Neon 交接、只读审计和局部修复。
  Use for research relay, experiment follow-through, milestone review and scoped Gemini handoffs. For manuscript work use paper-writing-relay.
---

# Research Relay · Codex

先看用户最新要求、当前工作树与已有结果。优先沿用现成上下文，只补真正影响执行的信息。

## 谁在推进

- **Gemini 交接**。Neon 掌握路线、分诊和签收。按指定版本及问题读取交接材料（如 `00_codex_prompt.md`、`01_handoff.md`、`04_triage_decision.md`），默认只读。代码修复按授权的问题、文件和测试做最小改动，保留已有修改。返回版本、文件与行号、证据、测试结果、未核实项。论文交接只读，见 `$paper-writing-relay`。不替 Gemini 开轮、派单或改稿。
- **Codex 主持**。用户委托“接手、推进、继续”或已授权的任务唤醒时，接续原目标和预算。优先使用当前会话与原生子代理，独立核验可并行，写入范围互不重叠。不要另开 Codex CLI 抢占会话，或默认启动 Gemini/Claude swarm。
- **单次请求**。只做所问的诊断、审查、修复或限定的一轮。技能维护和使用咨询不启动研究循环。只读、本地、暂停、冻结、仅一轮等明确限制始终有效。
- **Language Policy (English Downstream)**。All Codex outputs, audit reports, handoff dossiers, code/commit artifacts, and any prompts dispatched to ChatGPT Web or Gemini Web MUST be written in **English** (only direct User↔Neon chat uses Chinese).

## 从现有证据选起点

先看 `workflow/ROADMAP.md`、对应 `workflow/loop_state_{code,paper}.json`、活动批次、Git 差异、工作回执和最新指示。需要还原动机时再查早期文档和相关对话。分清本地线程、工作树和 Web 审稿会话。

| 现状 | 下一步 |
| --- | --- |
| 只有想法 | 明确可证伪的问题，按需查前沿与可跑基线，选择最能区分竞争解释的小测试。 |
| 方案已定 | 对齐路线图，直接实现并测试可验证的最小改动。 |
| 作业在跑 | 按签名和已有 ID 核验、取回结果，同时做独立工作。 |
| 出结果或大改 | 先核验计划、真实输入输出及统计口径，再决定送审、消融、转向或确认。 |
| 审稿已回 | 逐项比对代码和原始证据，修真实缺陷、补缺失解释，对误判给出依据。 |
| 转写论文 | 用 `$paper-writing-relay`。若论文暴露方法缺陷，保留稿件和论文进度，在原授权内回到代码验证，再接回论文。 |

## 持续任务的每一轮

开始及恢复时读 [续跑与停止](references/continuation.md)，核对原线程的父任务、Goal、工作树、轮次和在途任务。只有持续委托需要绑定监看。以下步骤在同一回合内、跨回合唤醒后都执行。

1. 用 `assess` 读取最新快照。`plan` 开新批次，`refresh` 重评当前批次并复用作业，`hold` 保留原因并检查其他获准工作。遇到 `SKILL UPDATED` 重新读对应入口和本次所需资料。
2. 核对原始证据，写本轮专属的 `plan-round`。说明上轮判断哪里改变、剩余的关键问题、下一步为什么有区分力、成本和可观察的验收标准。读返回的 `prompt_injection_md` 后执行。不能只替换摘要或重复 Goal。
3. 保存结果和失败原因，按 `record-round` 回执处理待审事项与后续。`should_continue=true` 就在本回合重新评估。阶段通过、提出下一步、等待单个作业或已运行一段时间，都不足以结束整个目标。
4. 按原目标验收。还有授权内可执行的建议就落实。只有真实完成、明确停止、预算或安全边界、确需用户决定或所有可行路径确实受阻时才停，区分完成与阻塞。

## 实验与审查按风险选用

- 比较方法时共用输入、对照、种子和预算。继承负结果，用消融判断删减与改版，开发集择优，独立冻结集确认。默认用路线图和轮次回执记录。只有明确跨宿主共享的配对单指标研究或已启用的结构化项目才读 `~/.aris/relay-dir/RESEARCH_PROGRAM.md` 并用 `research-status / research-apply / research-verify`。
- 普通调试先本地测试。重大改版（major code/architecture revision，≥300 行代码或涉及核心、提示、评测、运行器且 ≥150 行）和异常好结果做独立只读核查（**科研 P0 威胁边界 + 单里程碑 Tier-L 硬上限 ≤3 轮**）。逐项对照计划，有证据的删减记为 Good Drift。仅把**真实代码路径/真实仿真/真实数据流**可触发的 Bug、作弊、答案泄漏、同构换皮、度量错误和机制未激活（`activation_count == 0`）列为阻塞 `P0`；任何需要手动篡改落盘 JSON/JSONL 或持测试私钥重签的合成对抗反例最高记 `P2`（除非论文本身研究密码学/拜占庭安全）。单里程碑 Tier-L 审计至多 3 轮（Pass 1 全量 → Pass 2 仅审 diff → Pass 3 仅回归闭环；严禁 Pass 4+，即使旧 P0 关闭后又冒新编号 P0），超限立刻停止本地补丁循环，将越界项降级 `P2` 或升维交 ChatGPT Web `6.3 Astra Pro`/人工裁决。涉及模型时抽查真实输入输出。主张机制生效要有 `activation_count > 0`，增益仍须实测。冻结或发起大规模/盲测确认实验前，必须在同一冻结 `HEAD` 的开发集上跑齐全部对照基线（含旧版/单维原版基线、简单基线与随机底线）并验证主指标确有净提升，禁止仅看子集臂或次指标就派大实验。
- 首次跑通、目标达到、方法转向、低收益或零收益、冻结确认与终审，按 [实验与审查](references/reviews.md) 处理。先清本地 P0，再按已有授权送审，按同一版本核实回执。小修不额外制造审查、审批或固定轮次。
- 扩容前检查成本、网络和磁盘（network/proxy traffic leakage、disk space abuse），先试一项。清理工作树前用 `git status --ignored -s` 核对忽略的实验产物。保护在跑任务与冻结数据。
