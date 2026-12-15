#!/usr/bin/env python3
"""Command-line interface for Web Markdown Relay.

Works from WSL2 bash, Windows PowerShell, Codex CLI, Antigravity terminal, or scripts.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import client_lib  # noqa: E402
import review_publish  # noqa: E402


def _print(obj: object) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def checked_tab_result(data: dict, binding_field: str | None = None) -> dict:
    """Opening a Chrome tab may succeed while the requested binding fails."""
    selector = data.get("result") if isinstance(data.get("result"), dict) else {}
    detail = data.get("error") or selector.get("error") or data.get("waiting_human") or data.get("message")
    if binding_field and data.get(binding_field) is not True:
        alias = data.get("alias") or "requested alias"
        action = "rebound" if binding_field == "rebound" else "bound"
        if not detail and data.get("needs_model_switch"):
            requested = data.get("requested_model") or data.get("expected_model") or "requested model"
            actual = data.get("actual_model") or "unknown"
            detail = f"Expected {requested}, detected {actual}."
        message = f"{alias} was not {action}. Check the Chrome profile and tab before sending."
        if detail:
            message += f" {detail}"
    elif (data.get("ok") is not True or selector.get("ok") is False
          or selector.get("model_matches") is False or data.get("model_matches") is False):
        message = detail or "Chrome did not confirm the requested tab operation."
    else:
        return data
    return {**data, "ok": False, "error": message}


def _print_tab_result(data: dict, binding_field: str | None = None) -> int:
    result = checked_tab_result(data, binding_field)
    _print(result)
    if not result["ok"]:
        print(result["error"], file=sys.stderr)
        return 2 if result.get("waiting_human") else 1
    return 0


def cmd_start_daemon(_args: argparse.Namespace) -> int:
    ok = client_lib.ensure_daemon_running()
    if not ok:
        print(f"Failed to start daemon; check {client_lib.LOG_FILE}", file=sys.stderr)
        return 1
    _print(client_lib.api_request("GET", "/api/status", auto_start=False))
    return 0


def cmd_stop_daemon(_args: argparse.Namespace) -> int:
    if not client_lib.daemon_healthy():
        print("Daemon is not running.")
        return 0
    _print(client_lib.api_request("POST", "/api/shutdown", payload={}, auto_start=False))
    return 0


def cmd_git_preflight(args: argparse.Namespace) -> int:
    result = review_publish.preflight(Path(args.repo_dir))
    _print(result)
    return 0 if result["ok"] else 1


def cmd_status(args: argparse.Namespace) -> int:
    _print(
        client_lib.api_request(
            "GET", "/api/status", query={"refresh": "0" if args.no_refresh else "1"}
        )
    )
    return 0


def cmd_tabs(_args: argparse.Namespace) -> int:
    _print(client_lib.api_request("GET", "/api/tabs"))
    return 0


def cmd_bind(args: argparse.Namespace) -> int:
    payload = {
        "alias": args.alias,
        "client_id": args.client_id,
        "tab_id": args.tab_id,
        "thread_url": args.thread_url,
        "site": args.site,
        "remove": args.remove,
    }
    payload = {k: v for k, v in payload.items() if v is not None and v is not False}
    return _print_tab_result(client_lib.api_request("POST", "/api/bind", payload=payload))


def _wait_loop(job: dict, wait_all: bool, *, exit_on_human: bool = False) -> int:
    job_id = job["job_id"]
    if exit_on_human and job.get("state") == "waiting_human":
        _print(job)
        return 2
    if not wait_all or job.get("done"):
        _print(job)
        return 0 if job.get("state") in {"done", "queued", "dispatching", "sending", "generating", "waiting_human"} else 1
    last_state = None
    while not job.get("done"):
        st = job.get("state")
        if st != last_state:
            sys.stderr.write(
                f"[web-md-relay] job={job_id} state={st} elapsed={job.get('elapsed_sec')}s "
                f"chars={job.get('current_chars', 0)} detail={job.get('phase_detail', '')}\n"
            )
            if st == "waiting_human":
                sys.stderr.write(
                    f"[web-md-relay] ACTION NEEDED in Chrome: {job.get('waiting_reason')}\n"
                )
            sys.stderr.flush()
            last_state = st
        if exit_on_human and st == "waiting_human":
            _print(job)
            return 2
        job = client_lib.api_request(
            "GET", f"/api/jobs/{job_id}", query={"wait_seconds": 20}, timeout=35.0
        )
        if job.get("state") == "waiting_human" and not job.get("done"):
            if exit_on_human:
                _print(job)
                return 2
            time.sleep(3.0)
    _print(job)
    return 0 if job.get("state") == "done" else 1


def cmd_send(args: argparse.Namespace) -> int:
    prompt = args.prompt or ""
    if args.prompt_file:
        prompt = Path(args.prompt_file).read_text(encoding="utf-8")
    payload = {
        "output_md": str(Path(args.output_md).expanduser().resolve()),
        "md_files": [str(Path(f).expanduser().resolve()) for f in (args.md_file or [])],
        "prompt": prompt,
        "alias": args.alias,
        "client_id": args.client_id,
        "thread_url": args.thread_url,
        "tab_id": args.tab_id,
        "site": args.site,
        "open_new_tab": args.open_new_tab,
        "expected_model": args.expected_model,
        "select_effort": args.select_effort,
        "mode": args.mode,
        "timeout_sec": args.timeout_sec,
        "stable_sec": args.stable_sec,
        "include_frontmatter": args.frontmatter,
        "download_attachments": args.download_attachments,
        "attachments_dir": str(Path(args.attachments_dir).expanduser().resolve()) if args.attachments_dir else None,
        "auto_failover": False if args.no_auto_failover else None,
        "auto_retry_broken_downloads": False if args.no_auto_retry_broken_downloads else None,
        "include_repo_context": False if args.no_repo_context else None,
        "codex_review": args.codex_review,
        "codex_client": client_lib.is_codex_client(),
        "repo_dir": str(Path(args.repo_dir).expanduser().resolve()) if args.repo_dir else None,
        "cwd": str(Path.cwd()),
        "wait_seconds": 0 if args.wait else args.wait_seconds,
    }
    payload = {k: v for k, v in payload.items() if v is not None}
    # An old daemon must refuse a publication request instead of silently
    # ignoring its new fields and dispatching without a verified push.
    endpoint = "/api/codex-review" if args.codex_review else "/api/send"
    job = client_lib.api_request("POST", endpoint, payload=payload, timeout=45.0)
    return _wait_loop(job, wait_all=args.wait, exit_on_human=bool(getattr(args, "exit_on_human", False)))


def cmd_read_last(args: argparse.Namespace) -> int:
    need_long_wait = bool(
        args.download_attachments or args.all_turns or args.reload or (args.last_n_turns is not None and args.last_n_turns > 1)
    )
    default_wait = 60 if (args.all_turns or args.reload) else (35 if need_long_wait else 20)
    payload = {
        "output_md": str(Path(args.output_md).expanduser().resolve()),
        "alias": args.alias,
        "client_id": args.client_id,
        "thread_url": args.thread_url,
        "tab_id": args.tab_id,
        "site": args.site,
        "include_frontmatter": args.frontmatter,
        "download_attachments": args.download_attachments,
        "attachments_dir": str(Path(args.attachments_dir).expanduser().resolve()) if args.attachments_dir else None,
        "all_turns": True if args.all_turns else None,
        "last_n_turns": args.last_n_turns,
        "turn_index": args.turn_index,
        "reload": True if args.reload else None,
        "scroll_to_bottom": False if args.no_scroll else None,
        "wait_seconds": args.wait_seconds if args.wait_seconds is not None else default_wait,
    }
    payload = {k: v for k, v in payload.items() if v is not None}
    http_timeout = max(45.0, float(payload["wait_seconds"]) + 45.0)
    job = client_lib.api_request("POST", "/api/read_last", payload=payload, timeout=http_timeout)
    _print(job)
    return 0 if job.get("state") == "done" else 1


def cmd_poll(args: argparse.Namespace) -> int:
    job = client_lib.api_request(
        "GET",
        f"/api/jobs/{args.job_id}",
        query={"wait_seconds": args.wait_seconds},
        timeout=args.wait_seconds + 15.0,
    )
    return _wait_loop(job, wait_all=args.wait, exit_on_human=bool(getattr(args, "exit_on_human", False)))


def cmd_probe(args: argparse.Namespace) -> int:
    payload = {
        "alias": args.alias,
        "client_id": args.client_id,
        "thread_url": args.thread_url,
        "tab_id": args.tab_id,
        "site": args.site,
    }
    payload = {k: v for k, v in payload.items() if v is not None}
    return _print_tab_result(client_lib.api_request("POST", "/api/probe", payload=payload, timeout=25.0))


def cmd_cancel(args: argparse.Namespace) -> int:
    _print(client_lib.api_request("POST", f"/api/jobs/{args.job_id}/cancel", payload={}))
    return 0


def cmd_new_thread(args: argparse.Namespace) -> int:
    payload = {
        "site": args.site,
        "project_name": args.project,
        "task_type": args.task_type,
        "alias": args.alias,
        "model": args.model,
        "effort": args.effort,
        "open_url": args.open_url,
        "client_id": args.client_id,
        "exclude_client_ids": args.exclude_client_id or None,
        "force_bind": args.force_bind,
    }
    payload = {k: v for k, v in payload.items() if v is not None and v is not False}
    if args.no_auto_bind:
        payload["auto_bind"] = False
    result = client_lib.api_request("POST", "/api/new_thread", payload=payload, timeout=55.0)
    return _print_tab_result(result, None if args.no_auto_bind else "bound")


def cmd_select_model(args: argparse.Namespace) -> int:
    payload = {
        "alias": args.alias,
        "client_id": args.client_id,
        "thread_url": args.thread_url,
        "tab_id": args.tab_id,
        "site": args.site,
        "model": args.model,
        "effort": args.effort,
    }
    payload = {k: v for k, v in payload.items() if v is not None}
    return _print_tab_result(client_lib.api_request("POST", "/api/select_model", payload=payload, timeout=30.0))


def cmd_rollover(args: argparse.Namespace) -> int:
    payload = {
        "alias": args.alias,
        "expected_model": args.expected_model,
        "select_effort": args.select_effort,
        "open_url": args.open_url,
        "site": args.site,
        "client_id": args.client_id,
        "exclude_client_ids": args.exclude_client_id or None,
        "switch_profile": args.switch_profile,
        "force_bind": args.force_bind,
        "reason": args.reason,
    }
    payload = {k: v for k, v in payload.items() if v is not None and v is not False}
    result = client_lib.api_request("POST", "/api/rollover", payload=payload, timeout=45.0)
    return _print_tab_result(result, "rebound")


def cmd_cooldown(args: argparse.Namespace) -> int:
    payload = {
        "client_id": args.client_id,
        "site": args.site,
        "clear": args.clear,
        "reason": args.reason,
        "duration_sec": args.duration_sec,
    }
    payload = {k: v for k, v in payload.items() if v is not None and v is not False}
    _print(client_lib.api_request("POST", "/api/cooldown", payload=payload, timeout=15.0))
    return 0


def cmd_map_profile(args: argparse.Namespace) -> int:
    payload: dict[str, Any] = {
        "client_id": args.target,
        "account_alias": args.account_alias,
        "email": args.email,
        "clear": args.clear,
    }
    if args.disable_chatgpt_web:
        payload["chatgpt_web_enabled"] = False
    payload = {k: v for k, v in payload.items() if v is not None and (v is not False or k == "chatgpt_web_enabled")}
    _print(client_lib.api_request("POST", "/api/profile-account", payload=payload, timeout=15.0))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="relay_cli.py", description="Web Markdown Relay CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("start-daemon", help="Ensure the local relay daemon is running")
    sp.set_defaults(func=cmd_start_daemon)

    sp = sub.add_parser("stop-daemon", help="Stop the local relay daemon")
    sp.set_defaults(func=cmd_stop_daemon)

    sp = sub.add_parser("git-preflight", help="Check local Git worktree and review settings without writing or publishing")
    sp.add_argument("--repo-dir", required=True)
    sp.set_defaults(func=cmd_git_preflight)

    sp = sub.add_parser("status", help="Show daemon, extension, bindings, and job status")
    sp.add_argument("--no-refresh", action="store_true")
    sp.set_defaults(func=cmd_status)

    sp = sub.add_parser("tabs", help="List open ChatGPT and Gemini Chrome tabs")
    sp.set_defaults(func=cmd_tabs)

    sp = sub.add_parser("bind", help="Bind or remove a project alias for a tab/URL")
    sp.add_argument("alias")
    sp.add_argument("--client-id", help="Chrome profile owning the target tab")
    sp.add_argument("--tab-id", type=int)
    sp.add_argument("--thread-url")
    sp.add_argument("--site", choices=["chatgpt", "gemini"])
    sp.add_argument("--remove", action="store_true")
    sp.set_defaults(func=cmd_bind)

    sp = sub.add_parser("send", help="Send .md files / prompt to a background web tab")
    sp.add_argument("--output-md", "-o", required=True, help="Output .md path for the reply")
    sp.add_argument("--md-file", "-f", action="append", help="Input .md/.txt/.pdf file (repeatable)")
    sp.add_argument("--prompt", "-p", default="", help="Prompt text")
    sp.add_argument("--prompt-file", help="Read prompt text from file")
    sp.add_argument("--alias", "-a", help="Bound tab alias")
    sp.add_argument("--client-id", help="Chrome profile owning the target tab")
    sp.add_argument("--thread-url", help="Target conversation URL")
    sp.add_argument("--tab-id", type=int, help="Target Chrome tab_id")
    sp.add_argument("--site", choices=["chatgpt", "gemini"])
    sp.add_argument("--open-new-tab", action="store_true")
    sp.add_argument("--expected-model", "--model", help="Web model to verify before sending (ChatGPT Astra Pro uses 6.3)")
    sp.add_argument("--select-effort", "--effort", help="Requested web effort. Astra Pro requires max.")
    sp.add_argument("--mode", choices=["auto", "attach", "inline"], default="auto")
    sp.add_argument("--timeout-sec", type=float, default=2400)
    sp.add_argument("--stable-sec", type=float, default=6.0)
    sp.add_argument("--frontmatter", action="store_true")
    sp.add_argument("--download-attachments", action="store_true", help="Auto-download output files generated by web model")
    sp.add_argument("--attachments-dir", help="Target directory for downloaded attachments")
    sp.add_argument("--no-auto-failover", action="store_true", help="Disable automatic Turn-1 cross-profile failover on Gemini refusal")
    sp.add_argument("--no-auto-retry-broken-downloads", action="store_true", help="Do not send a backup-link follow-up")
    sp.add_argument("--codex-review", action="store_true", help="Push and verify the authorized project branch before a Codex web review. Supply --repo-dir.")
    sp.add_argument("--no-repo-context", action="store_true", help="Disable the optional context header outside Codex reviews")
    sp.add_argument("--repo-dir", help="Optional local Git repository directory for automatic repo context header discovery")
    sp.add_argument("--wait-seconds", type=float, default=0.0)
    sp.add_argument("--wait", "-w", action="store_true", help="Block until completion")
    sp.add_argument("--exit-on-human", action="store_true", help="Exit immediately (code 2) if Chrome enters waiting_human")
    sp.set_defaults(func=cmd_send)

    sp = sub.add_parser("read-last", help="Extract the latest reply from an open tab to .md")
    sp.add_argument("--output-md", "-o", required=True)
    sp.add_argument("--alias", "-a")
    sp.add_argument("--client-id", help="Chrome profile owning the target tab")
    sp.add_argument("--thread-url")
    sp.add_argument("--tab-id", type=int)
    sp.add_argument("--site", choices=["chatgpt", "gemini"])
    sp.add_argument("--frontmatter", action="store_true")
    sp.add_argument("--download-attachments", action="store_true", help="Also download output attachments from latest reply")
    sp.add_argument("--attachments-dir", help="Target directory for downloaded attachments")
    sp.add_argument("--all-turns", action="store_true", help="Scroll-scan and export the entire conversation (all user + assistant turns and inline SVGs)")
    sp.add_argument("--last-n-turns", type=int, help="Export the latest N user+assistant exchanges in chronological order (fast bottom-up virtualized scan)")
    sp.add_argument("--turn-index", type=int, help="Optional assistant turn index (0-based or negative) to export")
    sp.add_argument("--reload", action="store_true", help="Silently reload tab in background before reading so new remote turns sync")
    sp.add_argument("--no-scroll", action="store_true", help="Disable automatic scroll-to-bottom before reading")
    sp.add_argument("--wait-seconds", type=float, default=None, help="Override read_last wait timeout seconds")
    sp.set_defaults(func=cmd_read_last)

    sp = sub.add_parser("poll", help="Poll job status")
    sp.add_argument("job_id")
    sp.add_argument("--wait-seconds", type=float, default=20.0)
    sp.add_argument("--wait", "-w", action="store_true", help="Block until completion")
    sp.add_argument("--exit-on-human", action="store_true", help="Exit immediately (code 2) if Chrome enters waiting_human")
    sp.set_defaults(func=cmd_poll)

    sp = sub.add_parser("probe", help="Inspect structural DOM selectors on a target tab")
    sp.add_argument("--alias", "-a")
    sp.add_argument("--client-id", help="Chrome profile owning the target tab")
    sp.add_argument("--thread-url")
    sp.add_argument("--tab-id", type=int)
    sp.add_argument("--site", choices=["chatgpt", "gemini"])
    sp.set_defaults(func=cmd_probe)

    sp = sub.add_parser("cancel", help="Cancel a job")
    sp.add_argument("job_id")
    sp.set_defaults(func=cmd_cancel)

    sp = sub.add_parser("new-thread", help="Open background ChatGPT/Gemini tab, select model+effort, bind as <project>-<code|paper>-<gpt|gemini>")
    sp.add_argument("--site", choices=["chatgpt", "gemini"], required=True)
    sp.add_argument("--project", help="Project name or path (auto-builds <project>-<code|paper>-<gpt|gemini> alias)")
    sp.add_argument("--task-type", choices=["code", "paper"], help="Distinguish code vs paper task alias")
    sp.add_argument("--alias", help="Explicit alias override")
    sp.add_argument("--model", help="Target model (defaults: Neon on Gemini, 6.3 Astra Pro on ChatGPT)")
    sp.add_argument("--effort", help="Target effort (default: max)")
    sp.add_argument("--open-url", help="Optional explicit URL (e.g. ChatGPT Project /project URL)")
    sp.add_argument("--client-id", help="Optional target Chrome profile client_id")
    sp.add_argument("--exclude-client-id", action="append", help="Chrome profile client_id(s) to exclude (repeatable)")
    sp.add_argument("--no-auto-bind", action="store_true", help="Open the tab without updating the alias")
    sp.add_argument("--force-bind", action="store_true")
    sp.set_defaults(func=cmd_new_thread)

    sp = sub.add_parser("select-model", help="Select model & effort inside an already-open tab")
    sp.add_argument("--alias", "-a")
    sp.add_argument("--client-id", help="Chrome profile owning the target tab")
    sp.add_argument("--thread-url", help="Target conversation URL")
    sp.add_argument("--tab-id", type=int)
    sp.add_argument("--site", choices=["chatgpt", "gemini"])
    sp.add_argument("--model")
    sp.add_argument("--effort")
    sp.set_defaults(func=cmd_select_model)

    sp = sub.add_parser("rollover", help="Open a background new thread (same Project or switched Chrome profile) and rebind alias")
    sp.add_argument("alias")
    sp.add_argument("--expected-model", help="Require matching model label (e.g. '6.3 Astra Pro') before auto-rebinding")
    sp.add_argument("--select-effort", "--effort", help="Requested web effort. Astra Pro requires max.")
    sp.add_argument("--open-url", help="Explicit new-chat URL (defaults to same ChatGPT Project or clean site home when switching profiles)")
    sp.add_argument("--site", choices=["chatgpt", "gemini"])
    sp.add_argument("--client-id", help="Optional explicit target Chrome profile client_id")
    sp.add_argument("--exclude-client-id", action="append", help="Chrome profile client_id(s) to exclude (repeatable)")
    sp.add_argument("--switch-profile", action="store_true", help="Switch to a different online Chrome profile for failover (auto-excludes current profile)")
    sp.add_argument("--force-bind", action="store_true")
    sp.add_argument("--reason", default="thread_limit_reached")
    sp.set_defaults(func=cmd_rollover)

    sp = sub.add_parser("cooldown", help="Mark or clear site cooldown for a Chrome profile client_id (for manual failover routing)")
    sp.add_argument("client_id", help="Chrome profile client_id from 'status'")
    sp.add_argument("--site", choices=["chatgpt", "gemini"], help="Site to cool down or clear (required when setting cooldown)")
    sp.add_argument("--duration-sec", type=float, help="Cooldown duration in seconds (default: 24h for gemini, 3h for chatgpt)")
    sp.add_argument("--reason", default="manual_cooldown", help="Reason recorded in local profile_cooldowns.json")
    sp.add_argument("--clear", action="store_true", help="Clear existing cooldown for this client_id (and optional --site)")
    sp.set_defaults(func=cmd_cooldown)

    sp = sub.add_parser("map-profile", help="Map a Chrome profile client_id (or bound tab alias) to a Codex/ChatGPT account alias for tui-top manual routing")
    sp.add_argument("target", help="Chrome profile client_id from 'status' OR an existing bound tab alias")
    sp.add_argument("account_alias", nargs="?", help="Account alias from ~/.codex-accounts (e.g. matches tui-top manual_override.json)")
    sp.add_argument("--email", help="Optional account email for fallback matching")
    sp.add_argument("--disable-chatgpt-web", action="store_true", help="Label this profile without enrolling it in the ChatGPT Web routing pool (e.g. Gemini-only profile)")
    sp.add_argument("--clear", action="store_true", help="Remove the account mapping for this Chrome profile")
    sp.set_defaults(func=cmd_map_profile)

    args = p.parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
