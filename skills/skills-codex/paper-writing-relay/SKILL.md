---
name: paper-writing-relay
description: >-
  论文写作与修订、定稿前核查、图表和引文审计、补实验分诊、导师意见、审稿回复、学位论文和复现包交付。
  Use for paper writing, manuscript revision, rebuttal, thesis review and read-only verification in Gemini Paper Loop.
---

# Paper Writing Relay · Codex

按用户要求、当前稿件和已有证据进入相应阶段。一次校对、核查或改稿只做约定范围。连续委托再接续论文循环。

## 确定职责和版本

- **Gemini Neon 主持的 Paper Loop 或只读任务**。Codex 独立核实数字、来源、证明、图表和复现性，返回具体位置、依据、影响及更正意见。正文和审稿取舍由 Neon 负责。不改稿、不改账本、不擅自外发。独立委托的绘图或排版代码修复仅改获准文件。All Codex verification reports, harness outputs, and dispatched Web review prompts MUST be written in **English** (only `thesis_cn` manuscript body prose itself remains Chinese).
- **用户直接委托 Codex 写作或修改**。在获准的稿件、章节和格式内落笔。检查从哪一版起改、冻结的兄弟论文及初始差异。未授权改稿时只报告发现。没有明确目标期刊时，可先做与期刊无关的工作。
- 先读有关的路线图、原始动机、代码与论文进度、稿件、审稿意见、数据来源。按需要查相关历史、导师认可的样稿和同类论文。区分原始设想、实际实现与已经证实的结论。复用已有计划、验收约定和术语表，避免为一个小任务新建整套文档。

## 选当前最有用的工作

| 已有材料 | 直接行动 |
| --- | --- |
| 有结果，尚无稿件 | 先过下方证据检查，再定研究问题、主张与证据对应关系、结构及关键图表。 |
| 试验仍在跑 | 先写已确定的理论、方法、相关工作和制图脚本，用 `<!-- DATA_NEEDED: 指标及来源 -->` 或 LaTeX 注释标出空缺。 |
| 已有草稿或 PDF | 先检查当前稿与编译产物，定位最影响可信度、理解或投稿的缺陷。保留优于新稿的旧段落和图表。 |
| 导师或网页反馈 | 对每条意见区分真实缺陷、阐释不足、误判和过度保守的要求，按证据取舍，记录修改与未采纳理由。 |
| 返修、答辩或转投 | 沿用修改白名单和禁止新增数字、文献等约定。逐条回应，标出改动位置和支撑材料。 |

### 开写前核实证据

从零撰写实证结论时，如果存在 `workflow/loop_state_code.json`，核对 `code_stage_complete` 和 `python3 ~/.aris/relay-dir/loop_controller.py check-plan-fidelity "$ROOT"`。`ROOT` 为项目绝对路径。缺少账本时直接抽查原始记录、配对条件、比较基线、机制是否实际触发。缺证据就标待核实，先做不依赖它的部分。核验已有稿件不要求先通过代码签收。

从原始表格、日志和脚本追到正文，不补造数字、显著性、引文、证明或实验。说明冻结验证、开发结果和回放各能支持什么。负结果保留。脚本或配置错误在授权内做一次针对性修复和复测。方法需要重设计就交回 `$research-relay-workflow`，保留论文进度。确为方法边界时收窄结论。

### 写作与交付

从读者关心的问题和关键证据组织叙述，正文交代机制与限制，精细数值放表格。参考样稿的结构和信息密度，不复制表达，不把版本号、内部审计和工程日志带进正文。改一项主张时同步检查摘要、引言、符号、图表、结论、附录和回复信。

涉及引文、审稿、版面或交付时，按需查 [核验与交付](references/manuscript.md)。先消除已知 P0，再进入正式独立审稿。`tier_s` 可按授权并行安排 Gemini Web Neon Max 审叙事与版面，ChatGPT Web 6.3 Astra Pro max 独立质疑论证。保留各自的回执，核实同一版。投稿需要用户授权。

### 仅持续委托

用 [共用续跑流程](../research-relay-workflow/references/continuation.md) 和 `--loop-type paper`。同一回合及每次恢复都用最新稿、意见、证据与预算重新 `assess → plan-round`，核对返回的提示后执行并 `record-round`。根据验收约定择优和复核，仍有可做的授权内修改就继续。仅在确需网页审核时看 [送审流程](../research-relay-workflow/references/reviews.md)。保留原 Goal 和轮次上限，不因换入口重置进度。
