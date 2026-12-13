# Antigravity 多模型科研与论文接力套件（Relay Kit）使用说明

> [!IMPORTANT]
> **与上游原版 ARIS 文档的区分说明（必读，避免混淆）**
> 本仓库基于上游 [ARIS (`Auto-claude-code-research-in-sleep`)](https://github.com/wanshuiyin/Auto-claude-code-research-in-sleep) Fork 扩展而来：
> - 原版 `README.md` / `README_CN.md` 介绍的是上游通用 ARIS（Claude Code / Codex / Cursor 等多平台方法论与原版技能集）。
> - **本文档 (`RELAY_KIT_GUIDE_CN.md`) 专门介绍我们为 Antigravity（Windows + WSL2）深度定制的独立套件（Relay Kit）**：包含 **Chrome 网页自动中继扩展 (`web-md-relay`)**、**WSL Codex 桥接与多账号池路由**、**5 分钟子 Agent 防卡死看门狗**，以及 **3 个开箱即用的接力 Skill**（`gpt-web-review`、`research-relay-workflow`、`paper-writing-relay`）。
> - **如果你想直接复现我们这套 Antigravity + ChatGPT Web `6.3 Astra Pro` + Gemini Web `Neon` + 本地 Codex 协同流程，只看这一篇文档即可，无需去翻原版 ARIS 的长文档。**

---

## 1. 这套工具能帮你做什么？

在 Antigravity 里用一句话驱动多模型自动接力，彻底告别手动复制粘贴文档、来回切网页、上传/下载附件和盯进程：

```mermaid
flowchart LR
    AG["Antigravity 主脑\n(Gemini Neon Harness)"]
    RELAY["web-md-relay\n(WSL 守护进程 + MCP)"]
    EXT["Chrome 扩展\n(本地 WebSocket 自动操作)"]
    GPT["ChatGPT 网页版\n(6.3 Astra Pro Max 深度诊断/Kill-Argument)"]
    GEM["Gemini 网页版\n(Neon Max 论文审稿/PDF逐页视觉扫描)"]
    CODEX["Codex CLI MCP 桥接\n(gpt-6.3-astra @ ultra 主力编码与审计)"]
    WD["5分钟 Watchdog\n(防子Agent静默卡死)"]

    AG <-->|"MCP / CLI\n(40分钟长思考零轮次等待)"| RELAY
    RELAY <-->|"127.0.0.1:18765\n本机随机 Token 鉴权"| EXT
    EXT <-->|"自动选模型/上传文件/抓Markdown/下附件"| GPT
    EXT <-->|"自动选模型/上传PDF/抓Markdown/下附件"| GEM
    AG <-->|"codex_wsl_bridge.py\n自动转WSL路径 + 路由"| CODEX
    AG -.->|"定时巡检卡死/429"| WD
```

### 核心组件一览

| 组件 | 路径 | 作用 |
| :--- | :--- | :--- |
| **一键安装脚本** | `relay-kit/install_windows.ps1` | 自动创建 WSL 便携软链、安装 3 个全局 Skill、生成你本机专属 Token 并导出 Chrome 扩展目录、打印 MCP 配置 |
| **Web 中继 + Chrome 扩展** | `mcp-servers/web-md-relay/` | 让 Antigravity 直接操作你已登录的 ChatGPT / Gemini 网页：自动上传本地文件、选择模型与思考深度、最多等待 40 分钟、完整保存 Markdown 回复并自动下载解压附件 |
| **Codex WSL 桥接与多账号路由** | `mcp-servers/web-md-relay/codex_wsl_bridge.py`<br>`mcp-servers/web-md-relay/codex_account_router.py` | 自动将 Windows UNC 路径转为 WSL 路径；单账号 `~/.codex/` 开箱即用，配置多账号池 `~/.codex-accounts/` 后自动按剩余配额路由，支持无缝手动换档 (`pin/unpin`) |
| **防卡死看门狗** | `mcp-servers/web-md-relay/subagent_watchdog.py` | 巡检正在运行的后台子 Agent，防止子任务报错卡死超过 5–10 分钟无人处理 |
| **3 个接力 Skill** | `skills/gpt-web-review/`<br>`skills/research-relay-workflow/`<br>`skills/paper-writing-relay/` | 分别对应「单次网页审稿」、「代码与实验自适应多模型闭环」、「顶刊/会议/中文学位论文全流程写作与打磨」 |

---

## 2. 环境准备（Windows 10/11 + WSL2）

开始前请确认你的电脑已有以下基础环境：
1. **Windows 10/11 + WSL2（推荐 Ubuntu 22.04 / 24.04）**，且 WSL 内已安装 `python3`（3.10+）和 `git`：
   ```bash
   python3 --version
   ```
2. **Google Chrome 浏览器**（已登录你自己的 ChatGPT 和/或 Gemini 网页账号）。
3. **Antigravity IDE**（桌面客户端）。
4. **（推荐，可选）Codex CLI**：如果你希望启用「本地代码真值审查 / 局部手术修复 / 论文数值与三层引用核验」，请在 WSL 内安装并登录 `codex`：
   ```bash
   npm install -g @openai/codex
   codex login
   ```
   > 只想先体验 **Antigravity ↔ ChatGPT/Gemini 网页自动中继 (`gpt-web-review`)** 的朋友，不装 Codex 也可以直接跑起来！

---

## 3. 五分钟一键安装

你可以任选下面两种方式获取套件：

### 方式 A：通过 GitHub 克隆（推荐，方便后续 `git pull` 更新）
在 **WSL 终端**里执行（将 `<仓库地址>` 替换为 GitHub 页面右上角绿色 `Code` 按钮复制的链接）：
```bash
git clone <仓库地址> ~/Auto-claude-code-research-in-sleep
```
然后在 **Windows PowerShell** 中运行一键安装脚本（把 `<你的WSL发行版>` 和 `<你的WSL用户名>` 替换为你自己的，例如 `Ubuntu-22.04` 和 `alice`）：
```powershell
powershell -ExecutionPolicy Bypass -File "\\wsl.localhost\Ubuntu-22.04\home\<你的WSL用户名>\Auto-claude-code-research-in-sleep\relay-kit\install_windows.ps1"
```

### 方式 B：直接解压朋友发给你的 `antigravity-relay-kit.zip`
1. 在 Windows 上将 `antigravity-relay-kit.zip` 解压到任意目录（例如 `D:\antigravity-relay-kit`）。
2. 在该目录下右键打开 **Windows PowerShell**，执行：
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\relay-kit\install_windows.ps1
   ```
   > 脚本会自动检测你的默认 WSL 发行版，将必要服务端脚本同步到 WSL 的 `~/.aris/relay-kit`，无需手动拷贝。

---

### 安装脚本自动为你做了什么？
1. 在 WSL 中创建便携软链 `~/.aris/relay-dir` 指向 `mcp-servers/web-md-relay`（所有 Skill 命令均通过 `$HOME/.aris/relay-dir` 调用，不依赖任何写死路径）。
2. 将 3 个全局 Skill 复制到 `%USERPROFILE%\.gemini\config\skills\`。
3. 在 WSL 生成**只属于你本机的随机 Token**（存放在 `~/.aris/web-md-relay/token`，权限 `600`），启动本地中继守护进程，并将干净的 Chrome 扩展连同刚生成的 `local_config.json` 复制到：
   ```text
   %USERPROFILE%\.aris\web-md-relay\chrome-extension
   ```
4. 若你的 WSL2 已开启 `systemd`，自动配置并启动 `web-md-relay.service` 开机自启（未开启也没关系，MCP 调用时会自动按需拉起）。
5. 生成 Antigravity 所需的 `mcp_config.json` 配置片段并打印在终端中。

> **小技巧**：如果你想让脚本自动帮你把 `web-md-relay` 和 `codex` 安全合并进 `%USERPROFILE%\.gemini\config\mcp_config.json`（会自动先备份原文件，不覆盖你原有的其他 MCP），在上面的命令末尾加上 `-MergeMcpConfig` 即可：
> ```powershell
> powershell -ExecutionPolicy Bypass -File .\relay-kit\install_windows.ps1 -MergeMcpConfig
> ```

---

## 4. 最后 2 步手动操作（仅首次需要）

### 第一步：在 Chrome 中加载扩展程序
1. 在 Chrome 地址栏输入 `chrome://extensions` 并回车。
2. 打开右上角的 **「开发者模式 (Developer mode)」** 开关。
3. 点击左上角 **「加载已解压的扩展程序 (Load unpacked)」**，选择文件夹：
   ```text
   C:\Users\<你的Windows用户名>\.aris\web-md-relay\chrome-extension
   ```
4. 安装完成后，右上角扩展图标会自动变为绿色 **`ON`**（说明已用你本机随机 Token 自动连上 WSL 守护进程 `127.0.0.1:18765`）。

### 第二步：更新 Antigravity 的 `mcp_config.json` 并重启
如果你刚才没有加 `-MergeMcpConfig`，请打开：
```text
C:\Users\<你的Windows用户名>\.gemini\config\mcp_config.json
```
把安装脚本打印出的 `web-md-relay` 和 `codex` 两个条目加入 `"mcpServers"` 中（示例如下，将 `<你的WSL发行版>` 和 `<你的WSL用户名>` 改为安装脚本输出的值）：

```json
{
  "mcpServers": {
    "web-md-relay": {
      "command": "wsl",
      "args": [
        "-d",
        "Ubuntu-22.04",
        "--",
        "python3",
        "/home/<你的WSL用户名>/.aris/relay-dir/mcp_server.py"
      ]
    },
    "codex": {
      "command": "wsl",
      "args": [
        "-d",
        "Ubuntu-22.04",
        "--",
        "python3",
        "/home/<你的WSL用户名>/.aris/relay-dir/codex_wsl_bridge.py"
      ]
    }
  }
}
```
保存后 **重启 Antigravity** 即可生效！

---

## 5. 首次连通性验证

1. 在 Chrome 中打开一个 ChatGPT（`https://chatgpt.com`）或 Gemini（`https://gemini.google.com/app`）标签页，确保你已登录账号。
2. 在 Antigravity 新开一个对话，输入：
   > 请调用 `web_relay_status` 和 `web_relay_list_tabs` 检查一下网页中继连接状态。
3. 如果返回 `daemon: running`、`extension_connected: true` 且列出了你的浏览器标签页，恭喜，全链路已经打通！

---

## 6. 日常使用指南（3 个核心 Skill 速查）

你不需要记住任何底层命令，直接在 Antigravity 对话中用自然语言触发即可：

### 场景 1：轻量单次网页审稿（`gpt-web-review`）
适合把一份方案、论文草稿、代码设计文档发给 ChatGPT Web `6.3 Astra Pro` 或 Gemini Web `Neon` 做一次深度审稿，自动传附件、等长思考、把完整回复保存成 Markdown 并读回来给你总结。

**直接复制使用示例：**
- 发给 ChatGPT `6.3 Astra Pro`：
  > 用 `gpt-web-review` 把 `docs/proposal.md` 发给 ChatGPT Web 6.3 Astra Pro 审一下，重点帮我挑理论漏洞和实验设计缺陷。
- 发给 Gemini `Neon`：
  > 用 `gpt-web-review` 把 `paper/main.pdf` 发给 Gemini Web Neon 做一次审稿和排版视觉检查。

---

### 场景 2：代码与实验自适应多模型闭环（`research-relay-workflow`）
适合中大型科研代码开发、算法迭代、多轮 Bug 修复与实验验证。
- **分工架构（方案 A，零 `/swarm` 配额消耗）**：Antigravity **Gemini Neon** 专职掌握全局路线图 `workflow/ROADMAP.md`、架构设计、审稿研判与边界契约（Harness，Gemini 订阅额度全部留给主脑）→ 单路或多路并发直接驱动本地 **Codex `gpt-6.3-astra @ ultra` CLI** 执行代码编写、重构、性能优化、P0 修复（`workspace-write`，多路写任务自动用独立 `git worktree` 隔离）以及并行只读代码/日志调研与真值审计（`read-only`，全自动走 `~/.codex-accounts/*` 多账号池原子预留与分流）→ 里程碑节点自动推送并发送给 **ChatGPT Web `6.3 Astra Pro` Max** 做深度架构/理论诊断。**全面停用 `swarm(action="add")` 启动任何 Gemini（Carbon/Hydrogen/Neon）或 Claude worker**，避免透支 Gemini 订阅配额。

**直接复制使用示例：**
- 新建或接手科研代码项目：
  > 启动 `research-relay-workflow` 推进本项目：目标是完成 `<你的核心研究目标>`，先扫描现有代码和实验日志建立 `workflow/ROADMAP.md`，再进入自动实现与双模型审查闭环。
- 暂停后恢复：
  > 继续当前项目的 `research-relay-workflow` 闭环，读取 `workflow/loop_state_code.json` 接着推进。

---

### 场景 3：论文与中文学位论文全流程写作/打磨（`paper-writing-relay`）
严格遵循**文理分离铁律**：
- **Gemini Neon**：唯一执笔与全局统筹（保持全篇逻辑连贯、“不拧巴/牵一发动全身”）。
- **Gemini Web `Neon` Max**：模拟顶刊三审稿人、对标 5–10 篇领域标杆范文分布、**去 AI 味/代码痕放大镜**、以及**编译后 PDF 逐页视觉扫描**。
- **Codex 本地（强制只读 `read-only`）**：严禁改文笔，专门做零上下文数值真值核验、DBLP/CrossRef/arXiv **三层引用真实性检查**、可复现性检查。
- **ChatGPT Web `6.3 Astra Pro` Max（可选）**：顶刊/顶会冲刺前做一次敌对式 **Kill-Argument** 压力测试。

**直接复制使用示例（4 类场景）：**
1. **实验刚跑完，从零写顶刊/顶会论文（如 OR / JMLR / NeurIPS / ICLR / IEEE Trans）**：
   > 使用 `paper-writing-relay` 启动论文写作，目标期刊/会议为 `<例如 NeurIPS 2026 / Operations Research / IEEE TR-C>`，请先深度溯源项目早期思路文档并检索 1-2 篇 Expert + 4-8 篇最新强相关论文建立分布基准，再生成论文大纲和初稿。
2. **已有 LaTeX 草稿，做投稿前多轮精修与三层引用核查**：
   > 使用 `paper-writing-relay` 对 `paper/main.tex` 进行投稿前双轨审查：Gemini Web 负责三审稿人+去AI味+PDF视觉扫描，Codex 只读核对所有表格数值与 BibTeX 引用，然后由你统一研判并连贯修改。
3. **中文博士/硕士学位论文（`.docx` 或 XeLaTeX）去 AI 味、对标标杆论文与导师批注**：
   > 使用 `paper-writing-relay`（`thesis_cn` 模式）审查我的中文学位论文 `thesis.docx`，参考目录 `reference thesis/` 里的标杆论文以及导师批注，先输出系统问题清单不要直接改稿。
4. **Rebuttal / 审稿意见回复**：
   > 使用 `paper-writing-relay` 处理 `reviews.md` 里的审稿人意见，冻结现有已核验数据，逐条研判并起草 `RESPONSE_TO_REVIEWERS.md` 与最小连贯正文修改。

---

## 7. 可选进阶功能

### 7.1 Codex 多账号池自动路由与无缝换档（如果你有多个 ChatGPT/Codex 账号）
- **如果你只有 1 个 Codex 账号**：什么都不用做！直接 `codex login` 登录默认 `~/.codex/`，MCP 桥接会自动使用它。
- **如果你有 2 个及以上 Codex 账号**：可以启用独立账号池（永远不会污染默认 `~/.codex/`）：
  1. 在 WSL 中为每个账号单独登录到 `~/.codex-accounts/<自定义别名>/`：
     ```bash
     mkdir -p ~/.codex-accounts/acct-a ~/.codex-accounts/acct-b
     CODEX_HOME=~/.codex-accounts/acct-a codex login
     CODEX_HOME=~/.codex-accounts/acct-b codex login
     ```
  2. 查看实时配额与推荐路由（默认按剩余量/重置时间 Wave-SRPT 智能调度，避免烧付费 Credits）：
     ```bash
     python3 ~/.aris/relay-dir/codex_account_router.py status
     ```
  3. **无缝手动换档**（想优先用某个账号，且不打断当前正在跑的多轮对话）：
     ```bash
     # 优先切到 acct-b（满额自动回退到其他免费号，绝不乱扣 Credits）
     python3 ~/.aris/relay-dir/codex_account_router.py pin acct-b

     # 切回全自动智能调度
     python3 ~/.aris/relay-dir/codex_account_router.py unpin
     ```
  4. **（可选）统一接管终端命令行里的 `codex`**：如果你在 WSL 终端里也会直接跑脚本调用 `codex`，可以加一个薄封装到 `~/.local/bin/codex`：
     ```bash
     mkdir -p ~/.local/bin
     cat > ~/.local/bin/codex <<'EOF'
     #!/bin/sh
     exec python3 "$HOME/.aris/relay-dir/codex_routed_bin.py" "$@"
     EOF
     chmod +x ~/.local/bin/codex
     ```
  5. **WSL 桌面对话单独选账号**。将 `THREAD_ID` 设为原对话的完整 UUID。固定绑定优先，其次是空闲续跑规则，其他情况沿用 tui-top。规则使用周额度的剩余比例，恰好剩 30% 时不触发。
     ```bash
     python3 ~/.aris/relay-dir/codex_thread_routes.py pin "$THREAD_ID" acct-b
     python3 ~/.aris/relay-dir/codex_thread_routes.py get "$THREAD_ID"
     python3 ~/.aris/relay-dir/codex_resume_policy.py configure acct-a acct-b --below 30
     python3 ~/.aris/relay-dir/codex_resume_policy.py status "$THREAD_ID"
     ```
     固定账号不可用时停止该请求。用 `unpin "$THREAD_ID"` 取消绑定，用续跑工具的 `clear` 关闭阈值规则。已运行的旧版入口要等桌面正常重连才加载新版。不要中断正在跑的回合。已加载的空闲对话可能需要等原服务释放约一分钟，确认释放后才能在新账号下继续。查看最近实际回合用 `status`，查看设置用 `get`。规则不会自行唤醒已停止的任务。

### 7.2 5 分钟子 Agent 防卡死巡检与开跑前强制审核门禁
- **5 分钟 Watchdog（`subagent_watchdog.py`）**：当使用轻量级 `invoke_subagent`（如论文 PDF 视觉巡检）时每 5 分钟自动巡检是否有静默卡死、429 或异常退出；并发 Codex CLI 后台任务直接走完成回调与超时保护（零空转轮次）。手动检查命令：
  ```bash
  python3 ~/.aris/relay-dir/subagent_watchdog.py --conversation-id <会话ID> --stale-min 5
  ```
- **付费/大规模实验前强制审稿门禁（`check-pre-experiment`）**：防止“写完几千行代码自测全绿后跳过 GPT/Codex 直接开烧付费实验”，代码级 fail-closed 门禁会在启动 `pilot` / `confirmation` / `large_sweep` 前核验当前 `HEAD` 是否已完成实现后的外部代码审稿（`Plan Review ≠ Code Review`）：
  ```bash
  python3 ~/.aris/relay-dir/loop_controller.py check-pre-experiment "<项目WSL路径>" --experiment-tier confirmation
  ```
- **防循环 P0 熔断升级（Neon Harness + `Codex gpt-6.3-astra @ ultra` 直派 ≤2 → `6.3 Astra Pro` 架构会诊/人工暂停）**：代码闭环中所有代码实现与 P0 修复默认直接由 **Neon 出完整根因方案与边界契约 harness `Codex gpt-6.3-astra (ultra, workspace-write)`** 执行；若第 1 轮修复未清零或同类 P0 复发，`loop_controller.py` 自动注入收紧版 `codex_astra_ultra` 根因警示；若连 **Astra 连续 2 轮也未能清零**，自动触发 `architectural_escalation` + `strategic_fork` 熔断暂停，停止盲目硬改，转交 `ChatGPT Web 6.3 Astra Pro` 做架构会诊或等待用户拍板（仍向后兼容显式 `--code-model Carbon` 的旧三段式项目）。
- **本地代码效率退化自动支线（基础测试/操作 `≥ 20 分钟` 自动插入 `cProfile` → 分析 → 等价优化 → 回归原循环）**：严格仅统计**本地代码基础测试/基本操作耗时**（不含 AI 改代码、Codex 或网页端审稿等待时间，也不含计划内的多小时全量确认实验）。一旦单次基础测试耗时达到 `1200s`（20 分钟，可通过 `--perf-detour-threshold-seconds` 调整，10 分钟且较基线膨胀 `≥ 3×` 时提前预警），`loop_controller.py` 自动触发 `perf_detour_required` 支线并给出 `cProfile` + `loop_controller.py profile-summary` 热点汇总命令；Neon 在严格保证数学/测试等价性（严禁删测试、降精度、偷工减料）前提下完成剖析、优化与提速复测，随后自动回到原研发循环继续推进（连续 2 次支线仍超阈值则升级为算法/向量化/`scheduler` 集群迁移或人工记录 `--perf-irreducible-reason`，防死循环）。

### 7.3 可选：论文概念图 API 配置（仅 `paper-writing-relay` 渠道 C 需要）
如果你希望在写论文时额外调用第三方兼容 OpenAI 接口的生图模型，请在 WSL 中手动创建仅本机可见的凭证文件（**切勿提交到 Git**）：
```bash
mkdir -p ~/.aris
cat > ~/.aris/image_api.env <<'EOF'
GPT_IMAGE_BASE_URL=https://你的接口地址/v1
GPT_IMAGE_API_KEY=你的APIKey
GPT_IMAGE_MODEL=gpt-image-2.6
EOF
chmod 600 ~/.aris/image_api.env
```

---

## 8. 常见问题排障（FAQ）

| 现象 | 原因与解决办法 |
| :--- | :--- |
| **Chrome 扩展图标是灰色或红色 `ERR`** | 1. 确认 WSL 正在运行且守护进程已启动：在 WSL 执行 `python3 ~/.aris/relay-dir/relay_cli.py status`；<br>2. 如果提示 Token 不匹配，重新跑一遍 `relay-kit/install_windows.ps1` 并在 `chrome://extensions` 点击扩展的「重新加载」图标。 |
| **网页提示 `waiting_human`** | 目标网页弹出了登录过期、Cloudflare 人机验证或临时弹窗。去 Chrome 里手动点完/登录好，回到 Antigravity 让它继续即可，不会丢任务上下文。 |
| **GPT-6.3 Astra Pro / Gemini 深度思考很久** | 套件默认全链路超时已调优为 **40 分钟（2400 秒）**，且使用后台 `relay_cli.py poll --wait` 零轮次等待，期间不会消耗主 Agent 对话轮次。 |
| **Antigravity 里看不到 `web-md-relay` 或 `codex` 工具** | 1. 检查 `%USERPROFILE%\.gemini\config\mcp_config.json` JSON 语法是否正确、WSL 发行版名（`wsl -l -v`）与路径是否匹配；<br>2. 确认修改后已**完全重启 Antigravity**；<br>3. 新开一个对话（历史老对话不会热加载新加的 MCP 工具，但 Skill 仍可通过 WSL CLI 兜底运行）。 |
| **如何升级套件？** | 若通过 GitHub 克隆：在 WSL 仓库目录执行 `git pull`，然后在 Windows PowerShell 重新运行一次 `relay-kit/install_windows.ps1`（注意：不会覆盖你自己的 Token 和 Codex 账号！），最后在 Chrome 扩展页点一下刷新图标即可。 |

---

## 9. 隐私与账号安全说明

本仓库及由 `relay-kit/build_share_bundle.py` 生成的分享包已实施**严格隐私过滤与自动漏扫**：
- **零个人账号信息**：不包含任何原作者的邮箱、ChatGPT/Gemini 登录 Cookie、Codex `auth.json`、API Key、内网服务器地址或个人论文数据。
- **本机独立凭证**：安装脚本只会在**你自己的电脑**上本地生成随机 256-bit `token` 和 `local_config.json`，并且这些文件名均已加入 `.gitignore`，绝不会被意外推送到 GitHub。
- **仅监听本机回环**：`web-md-relay` 守护进程严格绑定在 `127.0.0.1:18765`，并校验 Chrome Extension Origin 与 Token，外部网络无法访问。
