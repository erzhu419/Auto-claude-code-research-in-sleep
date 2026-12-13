#!/usr/bin/env python3
"""Thin WSL path-normalizing stdio MCP proxy in front of ARIS mcp-servers/codex-exec/server.py.

Hardened invariants (R1-04, R1-12):
  - Leaves upstream ARIS mcp-servers/codex-exec/server.py completely untouched (zero git merge conflicts).
  - Strips any leading UTF-8 BOM sent by Windows pipes.
  - Translates Windows / WSL UNC workspace paths into native WSL POSIX paths.
  - Injects fail-closed `codex_routed_bin.py` whenever isolated accounts OR a configured
    `_router_state` directory exists (so even if the last `auth.json` disappears, MCP
    fails closed instead of falling back to `~/.codex`).
  - Installs SIGTERM/SIGINT handlers BEFORE Popen and uses bounded SIGTERM -> SIGKILL
    process-group escalation on signal or stdin EOF, returning POSIX `128 + signum`.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import Dict, List, Optional

UPSTREAM_SERVER = Path(__file__).resolve().parent.parent / "codex-exec" / "server.py"
ROUTED_BIN = Path(__file__).resolve().parent / "codex_routed_bin.py"


def build_upstream_env(
    base_env: dict[str, str] | None = None,
    accounts_root: Path | None = None,
) -> dict[str, str]:
    """Enable transparent fail-closed multi-account routing when isolated pool is configured."""
    env = dict(os.environ if base_env is None else base_env)
    if env.get("CODEX_ROUTER_DISABLED", "").strip().lower() in ("1", "true", "yes"):
        return env
    # An inherited CODEX_BIN may point straight at npm's binary. A configured
    # account pool always owns the MCP entry point unless explicitly disabled.
    root = accounts_root or Path(
        env.get("CODEX_ACCOUNTS_ROOT") or str(Path.home() / ".codex-accounts")
    ).expanduser()
    has_accounts = root.is_dir() and any(
        d.is_dir() and not d.name.startswith(("_", ".")) and (d / "auth.json").is_file()
        for d in root.iterdir()
    )
    pool_was_configured = (root / "_router_state").is_dir()
    if (has_accounts or pool_was_configured) and ROUTED_BIN.is_file():
        env["CODEX_BIN"] = str(ROUTED_BIN)
        env.setdefault("CODEX_EXEC_STATE_DIR", str(root / "_router_state" / "codex-exec"))
    return env


def normalize_wsl_path(raw: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        return raw
    s = raw.strip()
    m = re.match(r"^(?:\\\\|//)(?:wsl\.localhost|wsl\$)[\\/][^\\/]+([\\/].*)$", s, re.I)
    if m:
        return m.group(1).replace("\\", "/")
    m2 = re.match(r"^([A-Za-z]):[\\/](.*)$", s)
    if m2:
        return f"/mnt/{m2.group(1).lower()}/{m2.group(2).replace(chr(92), '/')}"
    return s


def rewrite_request(line: str) -> str:
    cleaned = line.lstrip("\ufeff").strip()
    if not cleaned:
        return ""
    try:
        msg = json.loads(cleaned)
    except ValueError:
        return cleaned
    if (
        isinstance(msg, dict)
        and msg.get("method") == "tools/call"
        and isinstance(msg.get("params"), dict)
    ):
        args = msg["params"].get("arguments")
        if isinstance(args, dict) and isinstance(args.get("cwd"), str):
            args["cwd"] = normalize_wsl_path(args["cwd"])
            return json.dumps(msg, ensure_ascii=False, separators=(",", ":"))
    return cleaned


def run_bridge(
    upstream_cmd: Optional[List[str]] = None,
    *,
    env: Optional[Dict[str, str]] = None,
    term_grace_sec: Optional[float] = None,
) -> int:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")

    grace = (
        term_grace_sec
        if term_grace_sec is not None
        else float(os.environ.get("CODEX_ROUTER_TERM_GRACE_SEC", "1.5"))
    )
    cmd = upstream_cmd or [sys.executable, str(UPSTREAM_SERVER)]
    run_env = build_upstream_env() if env is None else env

    proc_ref: List[Optional[subprocess.Popen[str]]] = [None]
    received_signal: List[int] = []
    kill_timer_ref: List[Optional[threading.Timer]] = [None]

    def _escalate_kill(pid: int) -> None:
        p = proc_ref[0]
        if p is not None and p.poll() is None:
            try:
                if os.name == "posix":
                    os.killpg(pid, signal.SIGKILL)
                else:
                    p.kill()
            except OSError:
                try:
                    p.kill()
                except OSError:
                    pass

    def _terminate_child_tree(p: subprocess.Popen[str], signum: int) -> None:
        try:
            if os.name == "posix":
                os.killpg(p.pid, signum)
            else:
                p.terminate()
        except ProcessLookupError:
            return
        except OSError:
            try:
                p.terminate()
            except OSError:
                return
        if kill_timer_ref[0] is None:
            t = threading.Timer(max(0.05, grace), _escalate_kill, args=(p.pid,))
            t.daemon = True
            t.start()
            kill_timer_ref[0] = t

    def _handle_signal(signum: int, _frame: object) -> None:
        received_signal.append(signum)
        p = proc_ref[0]
        if p is not None:
            _terminate_child_tree(p, signum)

    # Install handlers BEFORE spawn to close spawn-boundary race window (R1-12)
    prev_handlers: Dict[int, object] = {}
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            prev_handlers[sig] = signal.getsignal(sig)
            signal.signal(sig, _handle_signal)
        except (ValueError, OSError):
            pass

    proc: Optional[subprocess.Popen[str]] = None
    t: Optional[threading.Thread] = None
    try:
        if received_signal:
            return 128 + received_signal[-1]

        popen_kwargs: Dict[str, object] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": sys.stderr,
            "env": run_env,
            "text": True,
            "encoding": "utf-8",
            "bufsize": 1,
        }
        if os.name == "posix":
            popen_kwargs["start_new_session"] = True

        proc = subprocess.Popen(cmd, **popen_kwargs)  # type: ignore[arg-type]
        proc_ref[0] = proc
        assert proc.stdin and proc.stdout

        if received_signal:
            _terminate_child_tree(proc, received_signal[-1])

        def pump_stdout() -> None:
            assert proc is not None and proc.stdout is not None
            try:
                while True:
                    out_line = proc.stdout.readline()
                    if not out_line:
                        break
                    sys.stdout.write(out_line)
                    sys.stdout.flush()
            except OSError:
                pass

        t = threading.Thread(target=pump_stdout, daemon=True)
        t.start()

        while not received_signal:
            raw = sys.stdin.readline()
            if not raw:
                break
            rewritten = rewrite_request(raw)
            if not rewritten:
                continue
            try:
                proc.stdin.write(rewritten + "\n")
                proc.stdin.flush()
            except BrokenPipeError:
                break
    finally:
        if proc is not None:
            if proc.stdin is not None:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
            try:
                proc.wait(timeout=max(0.1, grace))
            except subprocess.TimeoutExpired:
                _terminate_child_tree(proc, signal.SIGTERM)
                try:
                    proc.wait(timeout=max(0.1, grace))
                except subprocess.TimeoutExpired:
                    _escalate_kill(proc.pid)
                    proc.wait()
        if kill_timer_ref[0] is not None:
            kill_timer_ref[0].cancel()
        if t is not None:
            t.join(timeout=2.0)
        for sig, prev in prev_handlers.items():
            try:
                signal.signal(sig, prev)  # type: ignore[arg-type]
            except (ValueError, OSError):
                pass

    rc = proc.returncode if proc is not None and proc.returncode is not None else 0
    if rc < 0:
        rc = 128 + abs(rc)
    elif received_signal and rc == 0:
        rc = 128 + received_signal[-1]
    return rc


def main() -> int:
    return run_bridge()


if __name__ == "__main__":
    raise SystemExit(main())
