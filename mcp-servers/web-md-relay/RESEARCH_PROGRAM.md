# Gemini 与 Codex 共用的研究记录协议

两个宿主使用同一个项目目录、同一个 `loop_id` 和同一份事件账本。实验写入 `workflow/loop_state_code.json`，论文写入同目录下的 `loop_state_paper.json`，论文从代码账本读取已确认的候选。交接时先查状态，保留已开的批次、作业回执和失败记录。这里的命令只处理本地决策和证据，训练、调度、送审、发布仍按原授权单独执行。

## 1. 读状态，提交一组决策

在已配置的工作流根目录执行。若运行仓库源码，将 `RELAY` 指向本文件所在目录。论文流程把 `LANE` 改成 `paper` 并重新读取状态。不要为接手已有研究另建短轮次账本或使用 `--reset`。

```bash
RELAY="${RELAY:-$HOME/.aris/relay-dir}"
ROOT="$(pwd -P)"
LANE=code
WORK="$(mktemp -d)"
relay_program_cli() {
  python3 "$RELAY/loop_controller.py" "$1" "$ROOT" --loop-type "$LANE"
}
relay_program_cli research-status > "$WORK/status.json"
cat "$WORK/status.json"
```

核对 `loop_id`、`next`、`pending`、`studies` 和 `paper`。下例是**新建研究的示范数据**，仅适合在临时项目练习。实际项目改用当前授权的问题、条件和预算。已有研究只提交接下来的事件。

```bash
cat > "$WORK/events.json" <<'JSON'
[
  {"type":"study","question":"自适应规则能否降低损失？","metric":"loss","direction":"min",
   "budget":24,"protocol":"固定输入、预处理和种子，每个样本评一次，比较配对均值。",
   "development":["d1","d2"],"confirmation":["h1","h2"],
   "control":{"id":"base","hypothesis":"固定规则","design":{"method":"fixed","width":1}}},
  {"type":"plan","batch":"screen","candidates":[
    {"id":"adaptive","hypothesis":"引入自适应","design":{"method":"adaptive","width":2}},
    {"id":"wide","hypothesis":"只增加宽度","design":{"method":"fixed","width":4}}]}
]
JSON
```

一次请求包含 `request_id`、本次 **research-status 的 digest** 和非空 `events` 数组。用以下命令封装并保留原请求，不能用 `assess` 的摘要替代。

```bash
REQUEST="$(mktemp "$WORK/request.XXXXXXXX")"
python3 - "$WORK" "$REQUEST" <<'PY'
import json, pathlib, sys, uuid
work = pathlib.Path(sys.argv[1])
status = json.loads((work / "status.json").read_text())
events = json.loads((work / "events.json").read_text())
packet = dict(request_id=uuid.uuid4().hex, digest=status["digest"], events=events)
pathlib.Path(sys.argv[2]).write_text(json.dumps(packet, ensure_ascii=False))
PY
relay_program_cli research-apply < "$REQUEST"
relay_program_cli research-verify
```

- 一组事件按顺序校验，全部通过才写入。写入需处于可执行的 `active` 或 `running` 状态。控制器先锁代码账本，论文操作再锁论文账本。候选计算可以并行，写入按锁串行。
- **响应丢失**时重发同一个 `"$REQUEST"`。已接受的请求返回 `idempotent_replay=true`，换内容沿用原 ID 会被拒绝。**摘要过期**时重新执行 `relay_program_cli research-status > "$WORK/status.json"`，核对其他人的进展，再用新 ID 提交仍有必要的事件。每次新决策都重新读状态。
- `artifact` 是项目根目录内的相对文件路径，不走符号链接或 `..`。控制器计算 SHA-256，可用 `artifact_sha256` 额外声明期望值。修订时另存文件。`research-verify` 重新核对引用文件，返回 `verified_files`。文件校验不证明实验执行、样本独立或评审身份。

## 2. 从并行实验到独立确认

每条事件都放进上面的数组。实验默认使用 `study="main"`。另一个独立研究要在相关事件指定新的 `study` ID，在新 `study` 事件提供 `independent_budget_basis`，说明独立预算来源。不能重复分配相同问题或协议，也不能换名重置上限。

**计算预算。** 一个候选在一个样本上计一个单位。首批至少两个候选，自动加入共享对照。开发集有 D 个样本、确认集有 H 个样本时，最低总额为 `3D + 2H`。整批同时占用 `allocated`，入账结果计入 `spent`，`remaining = limit - allocated`。开发阶段需从余量中留出 `reserved_for_confirmation = 2H`。样本次数、研究轮数、算力和费用分别核算。

| 事件 | 输入与处理 |
|---|---|
| `gap`、`failure` | 提交 `source`、`finding`、`implication` 和 `artifact`，保存研究缺口或失败依据。失败记录不会代替分数或自动消除待办。 |
| `study`、`plan` | 见上例。方向为 `min` 或 `max`。样本 ID 不重复且两个集合互斥。`design` 只放实际组件和标量值。已有设计不能改名重跑。 |
| `bind_job` | 按 `pending[].key` 和调度器的真实 `job_id` 绑定一次，例如 `{"type":"bind_job","key":"实际待办键","job_id":"实际回执"}`。 |
| `result` | 每个待办一份实测结果，严格覆盖 `pending[].units`。下例的结果文件为不超过 16 MiB 的 JSON，至少包含与事件相同的 `batch`、`candidate` 和 `scores`。不能重复使用产物哈希。 |
| `ablation` | 例如 `{"type":"ablation","batch":"drop","parent":"adaptive","component":"width"}`。删除指定组件，与已测设计相同时直接复用，否则按新 `pending` 采集结果。 |
| 后续 `plan` | 每个子代引用父候选和已测消融批次，只改该组件。例如 `{"type":"plan","batch":"revise","candidates":[{"id":"compact","parent":"adaptive","ablation":"drop","hypothesis":"减小宽度","design":{"method":"adaptive","width":1}}]}`。 |
| `confirm` | `{"type":"confirm","batch":"holdout"}` 锁定开发胜者和对照。两者都要在原先冻结的独立样本上重新测量。 |
| `reopen` | 仅在 `confirmation_failed` 且 `can_reopen=true` 时，用 `{"type":"reopen","confirmation":["n1","n2"]}` 登记同样大小、与开发及历次确认均无交集的新样本。保留失败和原预算，必须有新子代胜出才能再确认。 |

```json
{"type":"result","batch":"screen","candidate":"base","scores":{"d1":6,"d2":8},"artifact":"results/screen-base.json"}
```

**调度与恢复。** 先查 `pending` 和真实队列。已有 `receipt` 就按原 ID 查进度、结果和失败原因。无回执也要先按任务签名核查是否已提交。由一个负责人提交并立即绑定回执，超时或写入冲突时先对账。账本锁无法撤回两端已经分别发出的调度请求。本地直接计算的结果可以直接提交 `result`，无需虚构调度 ID。

**如何判定。** 整批齐全后才排名。`gain` 为按优化方向计算的配对平均改善，严格大于零才胜过对照，候选并列取申报顺序靠前者。`ranking` 保留淘汰记录，`negative` 保存未胜过对照的结果，`ablations` 和 `lineage` 可追踪组件效果与改版。`winner` 仅表示开发选优，独立确认也胜出才得到 `confirmed` 和 `finished=true`。均值优势不等于统计显著。执行方还须核对样本来源、划分、随机种子与实际计算预算，避免同一数据换 ID 后再次使用。

## 3. 论文版本、独立评审与交付

在同一根目录切换到 `LANE=paper`，重读 `research-status`。每条事件都有 `type`、`version` 和独立的 `artifact`。除 `paper_version` 外还需 `manuscript_sha256`，取该版本稿件文件的 SHA-256。评分、审计、评审、回应和锁定使用独立的 UTF-8 JSON 回执，内容包含事件字段，可省略路径和哈希传输字段 `artifact`、`artifact_sha256`。不要自行传入 `confirmed_candidates`。

例如，只有当 `compact` 已出现在 `confirmed_candidates`，并且稿件实际引用了该实验，才能使用下面的版本记录。后续事件的稿件哈希可用 `sha256sum paper/v1.pdf` 取得。

```json
{"type":"paper_version","version":"v1","artifact":"paper/v1.pdf","author":"writer","source":"author-team","candidates":["compact"]}
```

| 顺序与事件 | 其他字段和要求 |
|---|---|
| 1. `paper_version` | `artifact` 指向冻结稿件。填 `author`、`source`、`candidates` 数组，改稿加 `parent`。只能引用代码账本已独立确认的候选。 |
| 2. `paper_response` | 新版在审计前逐条填 `issue` 和 `response`。补实验还要填 `candidate`，须已独立确认、写入新版且旧稿未引用。 |
| 3. `paper_score` | 填 `reviewer`、`source` 和 `scores`。每版只评一次，`soundness`、`evidence`、`clarity`、`reproducibility` 各 0–10 分，等权平均。 |
| 4. `paper_audit` | 填 `reviewer`、`source`、`verdict`、`issues`，另填布尔值对象 `checks`，逐项核对 `claims`、`numbers`、`citations`。三项全真才可通过。 |
| 5. `paper_review` | 审计通过后至少两份独立通过意见。字段同审计，去掉 `checks`。评审者和来源均应独立于作者、审计者及其他评审者。 |
| 6. `paper_package` | 无未解决问题时选择 `paper.best`，即最高分合格版本。实际复现后填 `reproduced=true`、`report`，`artifact` 指向复现包。 |
| 7. `paper_lock` | 填匹配的 `package_sha256`，另附锁定回执。核对 `paper.selected`、`paper.ready` 并运行 `research-verify`。锁定后不能继续改稿。 |

审计或评审通过填 `"verdict":"pass","issues":[]`。要求返修或拒绝时填 `revise` 或 `reject`，并列出问题，例如 `[{"id":"q1","kind":"experiment","detail":"缺少独立消融"}]`。普通修复用 `kind="fix"`。问题 ID 全稿唯一，改稿通过审计和独立复审后再确认问题关闭。评分不替代审计和复审。

研究事件不会替代 `record-round`、网页审查队列或原目标验收。跨回合先查原账本和作业，更新证据后再生成下一轮计划。真实外审另按 [网页审查流程](README.md#codex-research-reviews) 核验授权与回执。交付前复核真实审稿来源、原始实验档案、复现日志及论文结论的适用范围。

## 4. 消融候选与工作流自检

每次有效结果到达后重读 `research-status`。若删除某组件后指标改善，`studies.<id>.proposals` 会用已登记设计中的同类型替代值生成未测的单组件变体，按消融效果和剩余开发预算筛选。负责人核对机制意义、可行性和实际成本，再把适用项作为下一批 `plan.candidates` 提交。未采用的提议不预占调度额度。没有可用替代值时，依据已测消融自行提出变体或转入确认。

使用 `python3 ~/.aris/relay-dir/relay_benchmark.py` 复测流程。两个合成任务各有 8 个开发和 8 个确认样本，各消耗 56 次样本计分。检查稳定关系、分布变化导致的反转、改版、留出、重复提交、文件篡改和三份模拟稿的择优。结果不能证明外部模型效果、真实审稿独立性或实际科研成功率。

新建持续任务时，用户给了轮数就使用原始 `--max-rounds N`。明确持续委托且未给数值上限时使用 `--continuous`。不要把存储窗口当作用户预算，也不要通过新建工作流或修改旧配置改变已给定的预算。
