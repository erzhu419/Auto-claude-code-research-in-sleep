#!/usr/bin/env python3
"""Stdio MCP server for Web Markdown Relay (ChatGPT Web / Gemini Web).

Usable simultaneously by Antigravity App, Codex CLI, and Claude Code.
All calls route through the shared local daemon (127.0.0.1:18765) which talks
to the non-intrusive Chrome extension running in background tabs.
"""

from __future__ import annotations

import json
import os
import sys
import traceback
from pathlib import Path
from typing import Any

# Ensure sibling client_lib is importable regardless of cwd
sys.path.insert(0, str(Path(__file__).resolve().parent))
import client_lib  # noqa: E402
from relay_cli import checked_tab_result  # noqa: E402

SERVER_NAME = "web-md-relay"
SERVER_VERSION = "1.0.0"
PROTOCOL_VERSION = "2024-11-05"
_codex_client = client_lib.is_codex_client()

_PROFILE = {
    "type": "string",
    "description": "Chrome profile client_id from web_relay_list_tabs. Pair it with tab_id to disambiguate profiles.",
}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "web_relay_status",
        "description": (
            "Check Web MD Relay daemon status, whether the Chrome extension is connected, "
            "saved project-to-tab aliases, and active/recent relay jobs."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "refresh": {
                    "type": "boolean",
                    "description": "Refresh open browser tabs before reporting (default true).",
                }
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "web_relay_list_tabs",
        "description": (
            "List all currently open ChatGPT (chatgpt.com) and Gemini (gemini.google.com) "
            "tabs in Chrome along with saved aliases, so you can target a specific project thread "
            "without disturbing the user's active browser window."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "web_relay_bind_tab",
        "description": (
            "Bind a friendly project alias (e.g. 'myproj-gpt6', 'thesis-gemini') to an open "
            "ChatGPT/Gemini tab or conversation URL so future sends reuse that exact thread "
            "(ChatGPT Astra Pro review threads migrate to 6.3 Astra Pro at max effort)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "alias": {"type": "string", "description": "Short alias name for this project thread."},
                "client_id": _PROFILE,
                "tab_id": {"type": "integer", "description": "Chrome tab_id from web_relay_list_tabs."},
                "thread_url": {"type": "string", "description": "Conversation URL (chatgpt.com/c/... or gemini.google.com/app/...)."},
                "site": {"type": "string", "enum": ["chatgpt", "gemini"]},
                "remove": {"type": "boolean", "description": "If true, remove the alias binding."},
            },
            "required": ["alias"],
            "additionalProperties": False,
        },
    },
    {
        "name": "web_relay_send",
        "description": (
            "Send local Markdown report file(s) and/or a prompt to a background ChatGPT Web or "
            "Gemini Web tab without stealing window focus or clipboard, and save the full "
            "Markdown reply (preserving LaTeX math, tables, code fences) to output_md. "
            "Async-safe for up to 40-minute Pro/Deep-Think runs: returns job_id immediately "
            "(or after optional short wait_seconds), then use web_relay_poll until done=true. "
            "IMPORTANT: When sending files stored in a scratch/artifact folder (e.g. .gemini/antigravity/brain/), "
            "pass repo_dir='<project_root>' (or include the GitHub/GitLab URL explicitly); otherwise sends are "
            "refused unless include_repo_context=false is explicitly set for genuinely non-repository documents."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "output_md": {
                    "type": "string",
                    "description": "Absolute path (.md) where the web model's Markdown response will be saved.",
                },
                "md_files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Absolute paths to local .md/.txt/.json/.pdf files to attach (or inline).",
                },
                "prompt": {
                    "type": "string",
                    "description": "Instruction prompt sent alongside md_files (or standalone).",
                },
                "alias": {
                    "type": "string",
                    "description": "Bound project thread alias. ChatGPT Astra Pro reviews require 6.3 Astra Pro at max effort.",
                },
                "expected_model": {"type": "string", "description": "Requested web model. Legacy ChatGPT Astra Pro requests use 6.3 Astra Pro."},
                "select_effort": {"type": "string", "description": "Requested web effort. Astra Pro requires max."},
                "client_id": _PROFILE,
                "thread_url": {
                    "type": "string",
                    "description": "Target conversation URL if not using an alias.",
                },
                "tab_id": {
                    "type": "integer",
                    "description": "Specific Chrome tab_id from web_relay_list_tabs.",
                },
                "site": {
                    "type": "string",
                    "enum": ["chatgpt", "gemini"],
                    "description": "Target site when selecting an open tab by site or opening a background tab.",
                },
                "open_new_tab": {
                    "type": "boolean",
                    "description": "If true and no matching tab is open, open a new background tab (active=false).",
                },
                "mode": {
                    "type": "string",
                    "enum": ["auto", "attach", "inline"],
                    "description": "'attach' uploads md_files natively, 'inline' embeds text into prompt, 'auto' (default) attaches and falls back to inline only if upload UI is unavailable.",
                },
                "timeout_sec": {
                    "type": "number",
                    "description": "Max wait seconds for web generation (default 2400 = 40 min).",
                },
                "stable_sec": {
                    "type": "number",
                    "description": "Seconds output must stay unchanged after stop button disappears (default 6).",
                },
                "include_frontmatter": {
                    "type": "boolean",
                    "description": "If true, prepend YAML metadata header to output_md (default false; sidecar .meta.json is always written).",
                },
                "download_attachments": {
                    "type": "boolean",
                    "description": "If true, automatically download any output files/cards generated by the web model (e.g. .md/.json/.zip from ChatGPT Pro) into attachments_dir (default <output_md_dir>/attachments) without opening popups.",
                },
                "attachments_dir": {
                    "type": "string",
                    "description": "Optional absolute directory to store downloaded output attachments (defaults to <output_md_parent>/attachments).",
                },
                "auto_failover": {
                    "type": "boolean",
                    "description": "Default true: if a fresh (Turn-1) Gemini Web send hits a likely token-limit / text-AI refusal (e.g. '我只是一个文本 AI，在这方面没法帮到你。' or 'I'm having a hard time fulfilling your request.'), auto-route directly to ChatGPT (6.3 Astra Pro) without 24h-banning the Gemini profile; if it hits an account-level blanket refusal, cool that profile and retry on a healthy alternate Gemini profile (or ChatGPT 6.3 Astra Pro if no healthy Gemini profile remains).",
                },
                "auto_retry_broken_downloads": {
                    "type": "boolean",
                    "description": "Default true (when download_attachments=true on ChatGPT): if ChatGPT generates a broken/dead download link (e.g. dead sandbox:/mnt/data/... link, HTTP 404/0B/HTML error, or download click yielding no file), automatically preserve the original full Markdown reply and send one short follow-up in the same thread asking ChatGPT for a fresh backup download link.",
                },
                "codex_review": {
                    "type": "boolean",
                    "description": "Set true for every authorized Codex research review and follow-up. Supply repo_dir. Pushes committed HEAD to GitHub origin, verifies it and adds the project and commit links. ChatGPT requires 6.3 Astra Pro (max).",
                },
                "include_repo_context": {
                    "type": "boolean",
                    "description": "Default true. Auto-prepends [Repository Context: Repo | branch | commit] outside Codex reviews when prompt omits a repo URL. Codex reviews always include the verified GitHub URL and commit. Set include_repo_context=false explicitly ONLY for genuinely non-repository/personal documents when sending from brain/scratch folders without repo_dir.",
                },
                "repo_dir": {
                    "type": "string",
                    "description": "Local Git repository root directory for automatic repository context header discovery. REQUIRED whenever md_files/output_md live in a scratch/artifact folder (e.g. .gemini/antigravity/brain/ or /tmp/) and the prompt/attachments omit a repository URL.",
                },
                "wait_seconds": {
                    "type": "number",
                    "description": "Optional short initial wait (0-30s, default 0 for immediate async job_id).",
                },
            },
            "required": ["output_md"],
            "additionalProperties": False,
        },
    },
    {
        "name": "web_relay_poll",
        "description": (
            "Poll an active web_relay_send / web_relay_read_last job. Supports long-polling up to "
            "30 seconds via wait_seconds so you don't busy-spin. If state='waiting_human', alert "
            "the user to resolve login/verification in Chrome and then continue polling."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string", "description": "Job ID returned by web_relay_send or web_relay_read_last."},
                "wait_seconds": {
                    "type": "number",
                    "description": "Long-poll duration in seconds (0-30, default 20).",
                },
            },
            "required": ["job_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "web_relay_read_last",
        "description": (
            "Extract the latest assistant reply from an already-open ChatGPT/Gemini tab directly "
            "to output_md without sending a new message. Great for verifying selectors or pulling "
            "a reply from a manual web chat."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "output_md": {"type": "string", "description": "Absolute .md path to save the extracted reply."},
                "alias": {"type": "string"},
                "client_id": _PROFILE,
                "thread_url": {"type": "string"},
                "tab_id": {"type": "integer"},
                "site": {"type": "string", "enum": ["chatgpt", "gemini"]},
                "include_frontmatter": {"type": "boolean"},
                "download_attachments": {
                    "type": "boolean",
                    "description": "If true, also download generated output attachment cards from the latest reply into attachments_dir.",
                },
                "attachments_dir": {"type": "string"},
                "all_turns": {
                    "type": "boolean",
                    "description": "If true, scroll-scan and export EVERY user and assistant turn in the entire conversation in chronological order (including ChatGPT virtualized turns and all inline SVG diagrams into attachments_dir).",
                },
                "last_n_turns": {
                    "type": "integer",
                    "description": "Export the latest N user+assistant exchanges in chronological order (fast bottom-up virtualized scroll scan with all inline SVG diagrams).",
                },
                "turn_index": {
                    "type": "integer",
                    "description": "Optional 0-based (or negative, e.g. -1, -2) assistant turn index to export instead of only the latest reply.",
                },
                "reload": {
                    "type": "boolean",
                    "description": "If true, silently reload the Chrome tab in the background before reading so turns sent from another device/window are freshly synced.",
                },
                "scroll_to_bottom": {
                    "type": "boolean",
                    "description": "Automatically scroll virtualized conversations to the true bottom before extracting the latest reply (default true).",
                },
                "wait_seconds": {"type": "number", "description": "Seconds to wait for extraction (default 20; use 45-60 when all_turns=true, reload=true, or download_attachments=true)."},
            },
            "required": ["output_md"],
            "additionalProperties": False,
        },
    },
    {
        "name": "web_relay_cancel",
        "description": "Cancel a queued or running relay job cleanly.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string"},
            },
            "required": ["job_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "web_relay_select_model",
        "description": "Select a model and effort in the specified ChatGPT or Gemini tab without sending a prompt.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "alias": {"type": "string"},
                "client_id": _PROFILE,
                "thread_url": {"type": "string"},
                "tab_id": {"type": "integer"},
                "site": {"type": "string", "enum": ["chatgpt", "gemini"]},
                "model": {"type": "string"},
                "effort": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "web_relay_new_thread",
        "description": (
            "Silently open a brand-new background ChatGPT or Gemini conversation tab (never "
            "stealing focus), automatically select the requested model and reasoning effort "
            "(defaults: Gemini='Neon'+'max', ChatGPT='6.3 Astra Pro'+'max'), and bind it to the "
            "standardized project+task alias '<project>-code-gpt' or '<project>-paper-gemini'."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "site": {"type": "string", "enum": ["chatgpt", "gemini"], "description": "Target web site."},
                "project_name": {"type": "string", "description": "Antigravity project name or workspace path; auto-generates alias '<project>-<code|paper>-<gpt|gemini>'."},
                "task_type": {"type": "string", "enum": ["code", "paper"], "description": "Distinguish code vs paper thread under the same project (produces '-code-gpt' or '-paper-gemini')."},
                "alias": {"type": "string", "description": "Optional explicit alias override."},
                "auto_bind": {"type": "boolean", "description": "Default true. Set false to open a tab without updating the alias."},
                "model": {"type": "string", "description": "Model to select (defaults: 'Neon' on Gemini, '6.3 Astra Pro' on ChatGPT)."},
                "effort": {"type": "string", "description": "Reasoning effort to select (default 'max' for highest intensity)."},
                "open_url": {"type": "string", "description": "Optional URL (e.g. ChatGPT Project '/g/g-p-.../project' or 'https://gemini.google.com/app')."},
                "client_id": {"type": "string", "description": "Optional Chrome profile client_id (from web_relay_status) to pin this thread to a specific logged-in browser profile."},
                "exclude_client_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional Chrome profile client_ids to skip (e.g. a profile whose ChatGPT 6.3 Astra Pro hit quota downgrade).",
                },
                "force_bind": {"type": "boolean", "description": "Allow a mismatch for optional models. Cannot override Astra Pro verification."},
            },
            "required": ["site"],
            "additionalProperties": False,
        },
    },
    {
        "name": "web_relay_rollover",
        "description": (
            "Handle ChatGPT/Gemini conversation length limits OR cross-profile failover (ChatGPT Pro downgrade "
            "or Gemini account-level blanket refusal) cleanly: silently opens a fresh background tab (in the same "
            "Project for length-limit rollover, or on clean site home inside another signed-in Chrome profile when "
            "switch_profile=true), verifies expected_model, archives the old thread into bindings[alias].previous_threads, "
            "and rebinds the alias ready for a context-carryover .md handoff."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "alias": {"type": "string", "description": "Bound project thread alias to roll over (e.g. 'myproj-code-gpt')."},
                "expected_model": {"type": "string", "description": "Expected model label. Legacy ChatGPT Pro bindings migrate to 6.3 Astra Pro."},
                "select_effort": {"type": "string", "description": "Requested web effort. Astra Pro requires max."},
                "open_url": {"type": "string", "description": "Optional explicit new-chat URL; defaults to the same ChatGPT Project /project URL (or https://chatgpt.com/ when switch_profile=true)."},
                "site": {"type": "string", "enum": ["chatgpt", "gemini"]},
                "client_id": {"type": "string", "description": "Optional explicit target Chrome profile client_id."},
                "exclude_client_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional Chrome profile client_ids to exclude when picking target profile.",
                },
                "switch_profile": {
                    "type": "boolean",
                    "description": "If true, switch to a DIFFERENT online Chrome profile serving the same site (auto-excluding the current profile and using clean site home URL for cross-account safety). Always attach a context carryover brief when sending on the new profile!",
                },
                "force_bind": {"type": "boolean", "description": "Allow a mismatch for optional models. Cannot override Astra Pro verification."},
                "reason": {"type": "string", "description": "Archive note for the retired thread (e.g. 'thread_limit_reached' or 'model_downgrade_failover')."},
            },
            "required": ["alias"],
            "additionalProperties": False,
        },
    },
]


def _configure_stdio() -> None:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")


def _send(msg: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(msg, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def _tool_ok(data: dict[str, Any]) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}],
        "structuredContent": data,
        "isError": data.get("ok") is False or data.get("state") == "error",
    }


def _tool_err(message: str) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": message}],
        "isError": True,
    }


def handle_tool_call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    try:
        if name == "web_relay_status":
            refresh = "1" if args.get("refresh", True) else "0"
            return _tool_ok(client_lib.api_request("GET", "/api/status", query={"refresh": refresh}))

        if name == "web_relay_list_tabs":
            return _tool_ok(client_lib.api_request("GET", "/api/tabs"))

        if name == "web_relay_bind_tab":
            return _tool_ok(checked_tab_result(client_lib.api_request("POST", "/api/bind", payload=args)))

        if name == "web_relay_select_model":
            result = client_lib.api_request("POST", "/api/select_model", payload=args, timeout=30.0)
            return _tool_ok(checked_tab_result(result))

        if name == "web_relay_send":
            wait_sec = float(args.get("wait_seconds", 0.0) or 0.0)
            endpoint = "/api/codex-review" if args.get("codex_review") is True else "/api/send"
            return _tool_ok(
                client_lib.api_request(
                    "POST", endpoint, payload={**args, "codex_client": _codex_client}, timeout=max(40.0, wait_sec + 15.0)
                )
            )

        if name == "web_relay_poll":
            job_id = str(args.get("job_id") or "").strip()
            if not job_id:
                return _tool_err("job_id is required")
            wait_sec = float(args.get("wait_seconds", 20.0) or 0.0)
            wait_sec = max(0.0, min(wait_sec, 30.0))
            return _tool_ok(
                client_lib.api_request(
                    "GET",
                    f"/api/jobs/{job_id}",
                    query={"wait_seconds": wait_sec},
                    timeout=wait_sec + 15.0,
                )
            )

        if name == "web_relay_read_last":
            payload = dict(args)
            need_long = bool(
                payload.get("all_turns")
                or payload.get("reload")
                or (payload.get("last_n_turns") is not None and int(payload["last_n_turns"]) > 1)
            )
            default_wait = 60.0 if (payload.get("all_turns") or payload.get("reload")) else (35.0 if need_long else 20.0)
            wait_sec = float(payload.setdefault("wait_seconds", default_wait) or default_wait)
            return _tool_ok(
                client_lib.api_request(
                    "POST", "/api/read_last", payload=payload, timeout=max(45.0, wait_sec + 35.0)
                )
            )

        if name == "web_relay_cancel":
            job_id = str(args.get("job_id") or "").strip()
            if not job_id:
                return _tool_err("job_id is required")
            return _tool_ok(client_lib.api_request("POST", f"/api/jobs/{job_id}/cancel", payload={}))

        if name == "web_relay_new_thread":
            result = client_lib.api_request("POST", "/api/new_thread", payload=args, timeout=55.0)
            return _tool_ok(checked_tab_result(result, None if args.get("auto_bind") is False else "bound"))

        if name == "web_relay_rollover":
            alias = str(args.get("alias") or "").strip()
            if not alias:
                return _tool_err("alias is required")
            result = client_lib.api_request("POST", "/api/rollover", payload=args, timeout=45.0)
            return _tool_ok(checked_tab_result(result, "rebound"))

        return _tool_err(f"unknown tool: {name}")
    except Exception as exc:
        return _tool_err(str(exc))


def handle_rpc(msg: dict[str, Any]) -> dict[str, Any] | None:
    req_id = msg.get("id")
    method = msg.get("method")
    params = msg.get("params") or {}

    if method == "initialize":
        global _codex_client
        _codex_client = client_lib.is_codex_client() or "codex" in str((params.get("clientInfo") or {}).get("name", "")).lower()
        client_proto = params.get("protocolVersion") or PROTOCOL_VERSION
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": client_proto,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        }
    if method == "notifications/initialized":
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = params.get("name", "")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "arguments must be an object"},
            }
        return {"jsonrpc": "2.0", "id": req_id, "result": handle_tool_call(name, args)}
    if req_id is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"method not found: {method}"},
    }


def main() -> int:
    _configure_stdio()
    while True:
        raw = sys.stdin.readline()
        if not raw:
            break
        line = raw.lstrip("\ufeff").strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        try:
            resp = handle_rpc(msg)
        except Exception:
            if msg.get("id") is not None:
                resp = {
                    "jsonrpc": "2.0",
                    "id": msg["id"],
                    "error": {"code": -32603, "message": traceback.format_exc()},
                }
            else:
                resp = None
        if resp is not None:
            _send(resp)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
