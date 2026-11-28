你是本项目的 **Tier-1 本地严谨代码审计官（Codex `read-only` 沙箱）**。
请严格审计当前仓库 **已提交且工作区干净的 HEAD revision**，对照 `workflow/ROADMAP.md` 与上一批次留下的 18 项验收表（`workflow/03_diagnosis/batch_002_r02_e2e_closure/attachments/r02_web_pro_verdict.md`），逐项核查全部 18 项（`R1-01..R1-18`）以及新增的 `while-loop`（`remind_after_rounds=4`、`stop`/`resume`）和 Chrome 插件 `content.js` / `background.js`（ChatGPT `GPT-6 -> 6 Pro` 滑块最高强度 & 同窗口新建标签）改动。

## 必须核查的 5 件事（基于真实代码与只读核验，严禁偷懒或臆测）
1. **Git 树与基线卫生**：检查 `git rev-parse HEAD`、`git status -s`、确认上游 ARIS 文件（如 `mcp-servers/codex-exec/server.py`）未被修改。
2. **18 项逐条代码+测试核对（`R1-01..R1-18`）**：
   - 核查 `mcp-servers/web-md-relay/codex_account_router.py`（`R1-01, R1-02, R1-03, R1-06, R1-07, R1-08, R1-09, R1-10, R1-11, R1-13, R1-14, R1-16, R1-17`）、`codex_routed_bin.py`（`R1-04, R1-08, R1-09, R1-11, R1-12, R1-17`）、`codex_wsl_bridge.py`（`R1-04, R1-12`）、`loop_controller.py`（`R1-03, R1-04, R1-05, R1-09, R1-11, R1-15, R1-18` + `while-loop`/`remind_after_rounds`/`stop`/`resume`）与 `chrome-extension/{content.js,background.js}`。
   - 重点寻找任何真实可触发的反例、边界漏洞、竞态、或与验收表不符之处；若某项确实彻底关闭则诚实标 `RESOLVED`，若仍有真实反例则标 `PARTIAL` 或 `UNRESOLVED` 并给精确行号和反例。
3. **测试核验**：在只读沙箱内尽量运行 `pytest`（注意若沙箱限制 `/tmp` 或子进程/multiprocessing，明确标注实际通过与受限项，不要把沙箱权限受限误判为代码失败，也不要编造未运行的通过数）。
4. **明确给出结构化 18 项验收表 + 新增项（`while-loop` / `6 Pro` 选择器）核查结论**。
5. **在末尾输出规范的双模型收敛声明（YAML）**：
   ```yaml
   P0_count: <N>
   P1_count: <M>
   unresolved_prev_count: <K>
   new_direction_proposed: "yes" | "no"
   disagreement_status: aligned | minor | ping_pong
   goal_achieved: "yes" | "no"
   verdict: code_stage_complete | needs_targeted_fix | strategic_fork
   ```
请用清晰精炼的中文直接输出完整审计报告。
