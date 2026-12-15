# Web MD Relay (`web-md-relay`)

Non-intrusive, background-tab Markdown relay between local coding agents (**Antigravity App**, **Codex CLI**, **Claude Code**, shell scripts) and your already-logged-in **ChatGPT Web (`chatgpt.com`)** & **Gemini Web (`gemini.google.com`)** tabs.

## Why this exists

- **Unified `.md` in → `.md` out** across every agent: local agent writes one or more `.md` reports → relay attaches them natively in your background Chrome tab → waits up to 40 minutes (default `timeout_sec=2400`, configurable up to `7200`) for GPT-6.3 Astra Pro / Gemini Deep Think → saves clean Markdown (preserving LaTeX math, GFM tables, fenced code blocks) to `output_md` + `.meta.json`.
- **Zero interference with your computer & browsing**:
  - Never switches your active Chrome tab or steals window focus.
  - Never touches your system clipboard (`Ctrl+C`/`Ctrl+V`).
  - Never opens OS file-picker popups (uses background DOM `DataTransfer`).
  - Pins bound tabs with `autoDiscardable: false` and drives polling from the MV3 Service Worker so Chrome background-tab throttling never stalls a 20–40 minute Pro run.
- **Keep the same review thread** by binding an alias such as `myproj-gpt6` or `thesis-gemini`. ChatGPT Astra Pro reviews use **6.3 Astra Pro** at maximum effort. Gemini keeps its own model selection.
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

## Codex research questions

For each authorized question, review the outgoing commits first. Commit only
the intended files in the project's worktree. Use `codex_review=true` and
`repo_dir` with `web_relay_send`, or use the CLI.

```bash
python3 ~/.aris/relay-dir/relay_cli.py send --codex-review --repo-dir "$ROOT" \
  -a "$ALIAS" -p "$QUESTION" -o "$OUT"
```

The daemon pushes the current commit to the same branch on GitHub origin,
then verifies that branch with `git ls-remote`. It sends the GitHub project URL,
branch, full SHA and commit link at the top of every question, including short
follow-ups. Check `repo_context.push_verified` and `repo_context_injected` in
the job or sidecar. A failed check blocks the send. Local changes are never
automatically staged. Read-only retrieval and polling never publish.

The daemon also recognizes existing Codex batches by their workflow ledger
and alias or active batch path. A legacy `include_repo_context=false` cannot
disable verification on those reviews. Standalone relay sends retain their
optional context header. ChatGPT reviews require the updated Chrome extension
with `astra_pro_guard` in each participating profile.

## WSL Codex account selection

When a WSL installation uses `codex_routed_bin.py` as its `codex` command,
`tui-top` and `codex_account_router.py pin` share the same account pool.
Use `command -v codex` to check the shell entry point. Keep the original CLI
available as `~/.local/bin/codex-real` for isolated quota checks.

| Entry point | When the router selects the account |
| --- | --- |
| Desktop or IDE using WSL `app-server` over stdio | Before a client turn, including a new turn on a resumed desktop thread |
| CLI, review, debug send-message, cloud exec | When the job starts |
| Gemini WSL bridge and Claude `codex mcp-server` | Each new MCP job through the shared `codex-exec` bridge |
| Socket listeners, daemon startup, remote-control host | When the service starts |

The desktop keeps its home directory, history, hooks and databases. The router
uses the [app-server temporary login API](https://learn.chatgpt.com/docs/app-server)
and checks the quota account ID after each switch. An idle desktop holds no
reservation. Each backend keeps one login while work is active. A rejected
login or mismatched quota identity blocks the request. An existing connection
loads a wrapper upgrade on its next normal reconnect.

### Route an existing Desktop thread

Use a complete Desktop thread UUID and local aliases from the account pool.
The optional rule below checks the last observed account and the remaining
weekly quota on an idle continuation. Exactly 30 percent does not trigger it.

```bash
python3 codex_thread_routes.py pin "$THREAD_ID" acct-b
python3 codex_thread_routes.py get "$THREAD_ID"
python3 codex_resume_policy.py configure acct-a acct-b --below 30
python3 codex_resume_policy.py status "$THREAD_ID"
```

* A thread pin has priority over a resume preference and the pool default.
  An unavailable pinned account blocks work. Remove the pin with
  `python3 codex_thread_routes.py unpin "$THREAD_ID"`.
* A resume preference applies when the previous account matches, its weekly
  window is current and the target has free headroom. Otherwise the usual
  pool policy applies. `python3 codex_resume_policy.py clear` disables it.
  The status record is updated on an accepted turn, never on a configuration
  change. It stores IDs, an account alias and a timestamp, without prompts.
* The stdio entry point multiplexes dedicated app-server workers with
  process-local login and the original Desktop history. It routes approvals,
  child threads, interrupts and Goal events to the owner. A warm handover
  waits for the old backend to unload, which normally takes about a minute.
  It checks the loaded list before resuming by ID. A cancellation, timeout or
  ambiguous transfer stops dispatch. Do not open a second CLI on the thread.
* These rules do not change the browser profile, desktop sign-in, or the
  isolated CLI/MCP resume database. Native Goal turns already running inside
  a backend keep its current identity. The rule never wakes paused work.

Manual selection takes priority over saved job pins for new jobs. Priority mode
allows another eligible account when headroom runs out. Strict mode blocks
instead. Clearing the selection restores the normal job policy. An existing CLI
or MCP resume/fork keeps its owning isolated home. Help, login management,
internal probes, direct vendor binaries and Windows-native profiles are separate.

### Recover from exhausted account quota

The WSL stdio router waits for a terminal account usage error. It ignores
ordinary 429s, server retries, authentication failures and user interruptions.
It rereads the current `tui-top` priority, excludes the failed account and
aliases sharing its quota, and verifies the replacement account. A short
hold of up to five minutes prevents a stale quota cache from immediately
reselecting the failed account. A retry never redeems a voucher. Strict pins
and an empty eligible pool stop recovery.

* A rejected desktop start can retry the original input. Once a turn entered
  history, recovery checks that it is still the latest failed turn and sends
  a checkpoint continuation on that thread. Existing jobs must be checked
  before repeating actions. A competing turn on the same connection delays
  a change of identity. New input or a stop supersedes a queued recovery.
* A native Goal can resume only from `usageLimited` and with budget left.
  The router requests an automatic status update on the existing Goal. It
  preserves the objective and counters and lets Codex start the next turn.
  Paused, blocked, completed and budget-limited Goals stay stopped.
* A fresh local `codex exec` or `review` can try up to three eligible accounts
  if quota rejected it before work and the input can be repeated safely.
  Interactive terminals, remote jobs, existing CLI threads and jobs that
  have already emitted work are never replayed across account homes.

A stdio wrapper cannot attach to an older running app-server. For a migration,
`codex_desktop_recovery.arm_handoff` can register specific active turn IDs
and Goal creation times in the private router state. The next normal
`thread/resume` on the updated connection consumes each entry once. It verifies
the original turn or Goal and the latest failed quota error before continuing.
Entries expire after seven days. The router never starts a competing process
for a desktop thread or edits the desktop's databases.

### Continuing research and independent checks

Gemini and Codex share [the research event format](RESEARCH_PROGRAM.md).
Read the current lane before assigning a candidate or resuming an experiment.
Run `python3 ~/.aris/relay-dir/relay_benchmark.py` for the offline comparison
and manuscript replay. Fresh ongoing work can use `configure --continuous`
when there is no numerical limit. Use the original limit when one exists.
Explicit checkpoints, stop requests and resource budgets take precedence.

The Desktop wrapper starts its recovery checks on the successful initialize
response. It scans enrolled objectives every 45 seconds while connected.
An idle thread needs the expected worktree, turn and authorized objective.
Recovery preserves existing usage. An unresolved approval, interrupt, new
input, user pause or exhausted allowance prevents automatic work. An old
dependency block can be reconsidered after a verified newer continuation.
The Stop hook checks suggested follow-ups independently of the per-chat watch.
Only the owning agent evaluates whether a suggestion is useful and in scope.

### Expiring reset credits

The optional [user timer](systemd/codex-voucher-rescue.timer) invokes its
[oneshot service](systemd/codex-voucher-rescue.service) on each wall-clock minute.
It requires an explicitly enabled pool policy. It can run while all chats are
idle, provided WSL is running. It does not wake the computer. Check the next
tick with `systemctl --user list-timers codex-voucher-rescue.timer`.

Before the final ten minutes, the configured usage and reset-distance
thresholds apply. Within the last ten minutes of the enabled expiry window,
the service considers each unexpired, available credit even with zero usage.
It checks the live account and exact credit again before sending. The server
may return `nothingToReset`. Uncertain transactions remain frozen until
reconciled. Inspect the service journal to distinguish actual confirmations
from checks or declined attempts. This timer is independent of account routing.

## Quick Setup (Windows + WSL2)

### 1. Sync & load Chrome extension (one-time)

Run in PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File "\\wsl.localhost\Ubuntu-22.04\home\<YOUR_WSL_USER>\<REPO_PATH>\mcp-servers\web-md-relay\install_windows_ext.ps1"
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
        "/home/<YOUR_WSL_USER>/<REPO_PATH>/mcp-servers/web-md-relay/mcp_server.py"
      ]
    }
  }
}
```

**Codex CLI (WSL2)**:

```bash
codex mcp add web-md-relay -- python3 /home/<YOUR_WSL_USER>/<REPO_PATH>/mcp-servers/web-md-relay/mcp_server.py
```

## Usage

### Codex research reviews

Use [Research Relay](../../skills/skills-codex/research-relay-workflow/SKILL.md) for research campaigns and [Paper Writing Relay](../../skills/skills-codex/paper-writing-relay/SKILL.md) for manuscripts. For authorized web reviews, follow the [review procedure](../../skills/skills-codex/research-relay-workflow/references/reviews.md).
Use the same worktree, loop type and loop ID on recovery. The following check only inspects the local queue.

```bash
python3 ~/.aris/relay-dir/loop_controller.py review-status "$ROOT" --loop-type code
```

- Mark result, design, milestone and correction rounds with `record-round --review-kind`. Major builds, pivots and every third otherwise unclassified round create a checkpoint. A candidate stays on the ledger until the owner handles its scope.
- For an authorized, reviewed packet, `record-round --review-packet` consumes JSON on stdin and submits asynchronously. On a fresh `plan-round`, include `review_packet` to serve an earlier decision. Use `review-queue` and `review-submit` to recover uncovered historical decisions. Neither the hook nor the controller infers publication permission from files.
- The packet specifies `loop_id`, `rounds`, `authorized`, `alias`, `repo_dir`, `branch`, full `commit`, `question` and up to three vetted absolute paths in `files`. The daemon checks the repository, branch and commit at dispatch, verifies the pushed GitHub ref and injects its links. A dedicated publication worktree must point to the same GitHub project.
- A preallocated job ID survives lost acknowledgements. Resolve a returned answer with `review-resolve` only after independent verification. Exit code 2 on inline submission preserves the recorded round and reports the outstanding review separately. Inspect the browser and saved receipt before marking a failed attempt for retry.
- Each eligible lane may start its own job. Review evidence for the same conversation is serialized. Explicit offline scope, P0 defects, user stops and exhausted budgets prevent new sends. A final inline packet can complete as part of the budgeted round. Receiving an answer does not imply scientific approval.

### Bind a project tab (recommended)
1. Open your project's ChatGPT Pro or Gemini thread in Chrome and pick the desired model/intensity.
2. Click the **ARIS Web MD Relay** extension icon → enter an alias (e.g. `myproj-gpt6`) → click **绑定**.
3. Optional: click **测试提取当前页最新 Markdown 回复** to verify extraction immediately without sending anything.

### Upgrade an existing ChatGPT review

Reload the updated extension in each Chrome profile. Check `relay_cli.py status` for
`astra_pro_guard: true` on the profile that owns the thread. Legacy Astra Pro bindings
and requests are upgraded on their original profile before sending. The relay
keeps the original thread URL and records a new model label after verification.
If verification fails, the send stops. A forced bind cannot override this check.

Use `relay_cli.py send --expected-model "6.3 Astra Pro" --select-effort max`
with the usual alias, prompt and output options. To move to a compatible profile,
use `relay_cli.py rollover <alias> --expected-model "6.3 Astra Pro" --switch-profile`
and carry the context forward in a handoff file. These settings apply to web
reviews only. The local Codex CLI model and Gemini defaults stay unchanged.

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
  --alias myproj-gpt6 \
  --md-file /home/<YOUR_WSL_USER>/projects/demo/handoff_v1.md \
  --prompt "请审计最新实验与代码改动，并给出下一步建议。" \
  --output-md /home/<YOUR_WSL_USER>/projects/demo/gpt6_audit_v1.md \
  --wait
```

## Running Tests

```bash
python3 -m pytest tests/test_web_md_relay.py -v
```
