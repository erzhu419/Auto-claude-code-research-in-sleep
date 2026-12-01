# Web MD Relay (`web-md-relay`)

Non-intrusive, background-tab Markdown relay between local coding agents (**Antigravity App**, **Codex CLI**, **Claude Code**, shell scripts) and your already-logged-in **ChatGPT Web (`chatgpt.com`)** & **Gemini Web (`gemini.google.com`)** tabs.

## Why this exists

- **Unified `.md` in → `.md` out** across every agent: local agent writes one or more `.md` reports → relay attaches them natively in your background Chrome tab → waits up to 40 minutes (default `timeout_sec=2400`, configurable up to `7200`) for GPT-6 Pro / Gemini Deep Think → saves clean Markdown (preserving LaTeX math, GFM tables, fenced code blocks) to `output_md` + `.meta.json`.
- **Zero interference with your computer & browsing**:
  - Never switches your active Chrome tab or steals window focus.
  - Never touches your system clipboard (`Ctrl+C`/`Ctrl+V`).
  - Never opens OS file-picker popups (uses background DOM `DataTransfer`).
  - Pins bound tabs with `autoDiscardable: false` and drives polling from the MV3 Service Worker so Chrome background-tab throttling never stalls a 20–40 minute Pro run.
- **Keep your exact web model & thinking intensity**: open a ChatGPT Pro or Gemini Carbon/Neon tab, pick your model/effort once in Chrome, bind an alias (e.g. `hegel-gpt6`, `thesis-gemini`), and every subsequent round stays in that exact conversation thread.
- **Fail-closed on auth & verification**: if a tab logs out or triggers a human verification gate, the relay pauses with `state: "waiting_human"`, sends a Chrome notification, and waits for you to resolve it manually — it never attempts to bypass checks.

## Architecture (Windows Chrome + WSL2 Codebase)

```text
Antigravity App (Windows) ──┐
Codex CLI (WSL2)          ──┼──► mcp_server.py / relay_cli.py
Claude Code / Scripts     ──┘            │ HTTP JSON (127.0.0.1:18765, X-Relay-Token)
                                         ▼
                                 daemon.py (WSL2)  ◄── auto-maps WSL & Windows UNC paths
                                         │ WebSocket (ws://127.0.0.1:18765/ws, WSL2 localhostForwarding)
                                         ▼
                           Chrome MV3 Extension (Windows Chrome)
                            ├─ background.js (SW keepalive, tab bindings, non-throttled poll)
                            └─ content.js + md_extract.js (background-tab attach/send/extract)
```

Pure Python standard library (zero pip dependencies). Token stored at `~/.aris/web-md-relay/token` (`0600`), strictly bound to `127.0.0.1`, and WebSocket upgrades validate both token and `chrome-extension://` origin.

## Quick Setup (Windows + WSL2)

### 1. Sync & load Chrome extension (one-time)

Run in PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File "\\wsl.localhost\Ubuntu-22.04\home\erzhu419\mine_code\Auto-claude-code-research-in-sleep\mcp-servers\web-md-relay\install_windows_ext.ps1"
```

Then in Chrome:
1. Open `chrome://extensions` → enable **Developer mode**.
2. Click **Load unpacked** → select `C:\Users\<you>\.aris\web-md-relay\chrome-extension`.
3. Confirm the extension icon shows a green **`ON`** badge.

### 2. Register the MCP server

**Antigravity App** (`~/.gemini/antigravity/mcp_config.json` or `~/.gemini/config/mcp_config.json`):

```json
{
  "mcpServers": {
    "web-md-relay": {
      "command": "wsl",
      "args": [
        "-d", "Ubuntu-22.04", "--",
        "python3",
        "/home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/mcp_server.py"
      ]
    }
  }
}
```

**Codex CLI (WSL2)**:

```bash
codex mcp add web-md-relay -- python3 /home/erzhu419/mine_code/Auto-claude-code-research-in-sleep/mcp-servers/web-md-relay/mcp_server.py
```

## Usage

### Bind a project tab (recommended)
1. Open your project's ChatGPT Pro or Gemini thread in Chrome and pick the desired model/intensity.
2. Click the **ARIS Web MD Relay** extension icon → enter an alias (e.g. `hegel-gpt6`) → click **绑定**.
3. Optional: click **测试提取当前页最新 Markdown 回复** to verify extraction immediately without sending anything.

### MCP tools (shared by Antigravity & Codex)
- `web_relay_status` — daemon/extension connectivity, bindings, active jobs.
- `web_relay_list_tabs` — inspect open ChatGPT/Gemini tabs.
- `web_relay_bind_tab` — create/update/remove a tab alias.
- `web_relay_send` — attach `md_files` + `prompt` to `alias` (or `thread_url`/`tab_id`/`site`), returns `job_id`.
- `web_relay_poll` — long-poll `job_id` (`wait_seconds: 20`) until `done: true` (or `state: "waiting_human"`).
- `web_relay_read_last` — pull the latest reply from an open tab straight to `output_md`.
- `web_relay_cancel` — cancel a queued or active job.

### CLI example (WSL2 or Windows)

```bash
python3 mcp-servers/web-md-relay/relay_cli.py send \
  --alias hegel-gpt6 \
  --md-file /home/erzhu419/mine_code/project/markdown/handoff_v10.md \
  --prompt "请审计最新实验与代码改动，并给出下一步建议。" \
  --output-md /home/erzhu419/mine_code/project/markdown/gpt6_audit_v10.md \
  --wait
```

## Running Tests

```bash
python3 -m pytest tests/test_web_md_relay.py -v
```
