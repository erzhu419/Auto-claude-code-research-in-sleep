# 实验核验与审查

用 `LOOP="$HOME/.aris/relay-dir/loop_controller.py"`，`ROOT` 为获准工作树的绝对路径。下列实验与保真检查针对代码。论文核验另见 [论文流程](../../paper-writing-relay/references/manuscript.md)。

## 先核实现场

- 重大修改、可疑结果、首次成功或达标先做独立本地只读核查（活跃循环内走 `loop_controller.py run-codex`，默认上限 **≤3 轮/里程碑**：Pass 1 全量 → Pass 2 仅审修复 diff → Pass 3 仅回归闭环，禁止 Pass 4+）。对照路线图、差异和实际运行物，核验种子、输入、分割、超时、指标分母、成本、失败行和核心机制。**明确科研 P0 威胁边界**：仅真实代码/真实仿真/真实数据流能触发的缺陷、泄漏或作弊算 `P0`；任何需要手动篡改落盘 JSON/JSONL、构造真实管线永不产出的合成载荷或持测试私钥重签的对抗探针最高记 `P2`（留档不阻塞，除非研究主题就是防篡改安全），避免防御性堆叠校验反致误杀真实样本。修本地真实 `P0` 并复测；同一问题两次修复无效、旧 P0 关完不断换号冒新 P0 或达到 3 轮里程碑上限时，立即停止本地补丁循环并升维重评/交 Web Pro 或人工裁决。没有通过的核验不得签收。
- 里程碑或效果差时，在当前批次 `05_plan_fidelity_and_integrity_audit.md` 逐项列 `EXACT`、`MODIFIED_OR_COMPROMISED`、`DROPPED_OR_DEFERRED`、原因、代表性证据和实际触发次数。仅按实证填写 `record-fidelity-audit "$ROOT"` 的 `--plan-compared-ok --no-cheating-ok --mechanism-active-ok --mechanism-activations N --dossier-file FILE`，按需附 `--trace-file FILE`、遗漏与妥协数量、备注。原始轨迹保留在本地。
- 代码送审前用 `check-plan-fidelity "$ROOT" --before-web-review`，三审前用 `check-three-referee "$ROOT" --loop-type code`。不能用预检代替完整签收。冻结确认、大规模实验及正式签收按同一版本核实本地和网页审核。改动后重新检查凭据有效性。
- 实跑前用 `python3 "$LOOP" check-pre-experiment "$ROOT" --experiment-tier "$TIER"`（`pilot`、`confirmation`、`large_sweep`）。按项目约定和确认要求加 `--require-plan-fidelity` 并完整跑 `check-plan-fidelity "$ROOT"`。多账号或多线程扩容先用 `check-scale-safety` 检查账号、并发、次数和单次磁盘量，用 `record-scale-audit` 如实记录核验。查询各子命令 `--help` 获取参数。
- 集群作业使用现有 Scheduler 和 POSIX 路径，核对资源、签名、检查点、恢复参数及结果目录。提交前核对是否已创建，保留 ID。用状态或 `wait-for` 按签名有界等待，取回并验收实际结果。超时先查原作业。

## 如何决定外审

在 `assess`、轮次回执或恢复时看 `web_review`。普通调试先本地解决。小于 150 行、不涉及核心逻辑、运行器、提示、数据或评测的机械修改，有确定性测试可记 `--review-kind minor` 并解释。其他日常开发用 `auto`，检查控制器给出的候选。

| 场景 | `record-round --review-kind` 与问题 |
| --- | --- |
| 首次跑通、试点、达标、低收益或零收益 | `result`，清零代码与泄漏 P0 后给出对照和脱敏失败样本。效果不佳时要求归因并给出至少两条可区分的改进路线。 |
| 方法、架构、理论或基准转向 | `design`，列假设、竞争解释和反证条件。 |
| 重大实现、冻结确认前、论文交接或终审 | `milestone`，核对实际版本、偏差、证据和未决项。 |
| 按意见修复后 | `recheck`，在修订版本上回到原问题。 |

## 已授权的 Web 提交

1. 复用用户已批准的范围，区分本地、Git 发布、外审和实验预算。核对工作树、分支、GitHub 来源和待推提交。只提交本次已核对的修改，保留用户差异。排除敏感文件、私有材料、原始日志、本地提示和无关提交。不强推。遇到权限报错先查 `relay_cli.py git-preflight --repo-dir "$ROOT"`。
2. **每次提问、追问、复审都先验证推送**。ChatGPT Web 用 **6.3 Astra Pro，max**。队列会推送并核对远端 HEAD，把项目 URL、分支、完整 SHA 和提交链接放在问题开头。独立提问用 `web_relay_send` 的 `codex_review=true`、`repo_dir`，或 `relay_cli.py send --codex-review --repo-dir "$ROOT" -a "$ALIAS" -p "$QUESTION" -o "$OUT"`。核对 `repo_context.push_verified`、`repo_context_injected`、模型和附件回执。推送或版本校验失败先处理，不能绕过。
   - **新标签 / 重大计划自包含溯源门禁（防压缩失忆与裸点名）**：向零记忆新标签发送研究计划、架构转向或里程碑评审前，禁止仅凭压缩记忆起草。先从 `git remote -v`、`workflow/ROADMAP.md`、`ORIGIN_GENESIS.md`、早期计划文档及本地历史记录恢复原始事实，把计划落盘到项目 Git 仓库内并推送，确保包含 5 项锚点：（1）GitHub URL + 分支 + 已推 SHA + 现有可复用代码路径，（2）用户原始构想与演进脉络，（3）外部数据/视频/基准的精确原链接，（4）每个点名对比的论文/基线的链接与 2–4 行具体机制/局限对照（禁止一行括号裸点名），（5）明确的反证/验收指标；发送前可跑 `python3 "$LOOP" check-web-package "$ROOT" --doc "<plan.md>" --fresh-thread`。
3. `python3 "$LOOP" review-status "$ROOT" --loop-type "$TYPE"` 查看全部 `due`、`jobs`、`needs_fix`。下列队列命令替换 `review-status` 并从 stdin 读 JSON。先核实手工审核的覆盖范围。用 `review-queue` 加入漏审的 `loop_id` 和准确的 `rounds` 数组。只合并同一问题。
4. 当前轮用 `record-round --review-packet` 传包，历史待审用 `review-submit`，也可随新 `plan-round` 的 `review_packet` 提交。字段为 `loop_id`、`rounds`、`alias`、绝对 `repo_dir`、`branch`、完整 `commit`、`question`（问题、边界及改动摘要）、`files`（至多三个获准文档的绝对路径）。核对授权后才标 `authorized: true`，可附本地 `scope` 记录出处。同一项目连续推进默认复用现有健康别名（不按里程碑反复新建一次性标签），仅在无关主题、确需无偏盲审、上下文满长/降级或一次性切号时才开新标签/rollover 并继续复用。独立项目用各自绑定的别名，先发获准的独立任务再等待，同一追问沿用原别名。此队列只用于 ChatGPT，Gemini 审稿用独立通道。

## 收件与异常

- 按 ID 用 `relay_cli.py poll JOB_ID --wait --exit-on-human` 有界等候，并推进其他可做的事。先核实际模型和原答复，再逐条本地验证。`review-resolve` 传 `loop_id`、`job_id`、`decision`（`accept` 或 `fix`）及 `summary`。修复并测试后以原轮次、原别名、新提交和 `recheck_of` 原 ID 复审。
- 超时、快答警告、疑似降级先查绑定和实际回执。仅在确认失败后用 `decision=retry` 记录依据再重发。尊重真实冷却和登录限制。遇到暂时阻塞时保留队列，独立工作需先行可在当轮计划给出具体 `review_defer`。
- 仅因审稿依赖暂停且原授权仍覆盖时，可在 `review-submit` 附 `recover_dependency`，给出 `codex_hold.pause_review` 中的 `proposal_digest`、`authorization` 和现状 `evidence`。保留暂停及实验边界。
- 路由被错误关闭且用户原授权明确时，用 `review-policy` 传 `loop_id`、`authorized`、`scope` 和需修正的 `web` 或 `auto_push`。仅本地工作或已有完整后续覆盖时，用 `review-disposition` 传 `loop_id`、单个 `round`、`authorized`、`scope`、工作树内证明文件绝对路径 `evidence`，以及 `decision=local` 或 `superseded`（附 `covered_by`）。这些记录不能代替 Web 签收。
