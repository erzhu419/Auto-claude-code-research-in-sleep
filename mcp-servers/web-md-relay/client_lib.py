#!/usr/bin/env python3
"""Shared pure-stdlib HTTP client and daemon lifecycle helper for web-md-relay."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

HOST = os.environ.get("WEB_MD_RELAY_HOST", "127.0.0.1")
PORT = int(os.environ.get("WEB_MD_RELAY_PORT", "18765"))
BASE_URL = f"http://{HOST}:{PORT}"
STATE_DIR = Path(
    os.environ.get("WEB_MD_RELAY_STATE_DIR", str(Path.home() / ".aris" / "web-md-relay"))
).expanduser().resolve()
TOKEN_FILE = STATE_DIR / "token"
LOG_FILE = STATE_DIR / "daemon.log"
DAEMON_SCRIPT = Path(__file__).resolve().parent / "daemon.py"
# Always talk to local loopback daemon directly, even when HTTP_PROXY / Clash is active.
_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def is_codex_client() -> bool:
    return bool(os.environ.get("CODEX_THREAD_ID") or os.environ.get("CODEX_SESSION_ID"))


def get_token() -> str:
    env_tok = os.environ.get("WEB_MD_RELAY_TOKEN", "").strip()
    if env_tok:
        return env_tok
    if TOKEN_FILE.is_file():
        tok = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if tok:
            return tok
    raise RuntimeError(
        f"relay token not found at {TOKEN_FILE}; start the daemon first or set WEB_MD_RELAY_TOKEN"
    )


def daemon_healthy(base_url: str = BASE_URL, timeout: float = 1.5) -> bool:
    try:
        req = urllib.request.Request(f"{base_url}/health", method="GET")
        with _LOCAL_OPENER.open(req, timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def ensure_daemon_running(base_url: str = BASE_URL, wait_sec: float = 5.0) -> bool:
    """Ensure local daemon is reachable; spawn detached daemon if on default local port."""
    if daemon_healthy(base_url):
        return True
    if os.environ.get("WEB_MD_RELAY_NO_AUTOSTART", "") == "1":
        return False

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    log_fh = LOG_FILE.open("ab")
    try:
        kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": log_fh,
            "stderr": log_fh,
            "close_fds": True,
        }
        if os.name == "nt":
            kwargs["creationflags"] = (
                getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            )
        else:
            kwargs["start_new_session"] = True
        subprocess.Popen([sys.executable, str(DAEMON_SCRIPT)], **kwargs)
    finally:
        log_fh.close()

    deadline = time.monotonic() + wait_sec
    while time.monotonic() < deadline:
        if daemon_healthy(base_url, timeout=0.8):
            return True
        time.sleep(0.15)
    return False


def api_request(
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    query: dict[str, Any] | None = None,
    timeout: float = 40.0,
    auto_start: bool = True,
    base_url: str = BASE_URL,
    token: str | None = None,
) -> dict[str, Any]:
    if auto_start and not daemon_healthy(base_url, timeout=1.0):
        if not ensure_daemon_running(base_url):
            raise RuntimeError(
                f"could not reach or start web-md-relay daemon at {base_url}; check {LOG_FILE}"
            )
    tok = token if token is not None else get_token()
    url = f"{base_url}{path}"
    if query:
        qs = urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
        if qs:
            url += "?" + qs
    data = None
    headers = {"X-Relay-Token": tok}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    try:
        with _LOCAL_OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        try:
            err_json = json.loads(err_body)
            msg = err_json.get("error") or err_body
        except ValueError:
            msg = err_body or str(exc)
        raise RuntimeError(f"HTTP {exc.code}: {msg}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"daemon connection failed ({base_url}): {exc.reason}") from exc
