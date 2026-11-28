#!/usr/bin/env python3
"""Thin WSL path-normalizing stdio MCP proxy in front of ARIS mcp-servers/codex-exec/server.py.

Why this exists:
  - Leaves upstream ARIS mcp-servers/codex-exec/server.py completely untouched (zero git merge conflicts).
  - Strips any leading UTF-8 BOM sent by Windows pipes.
  - Translates Windows / WSL UNC workspace paths (e.g. \\\\wsl.localhost\\Ubuntu-22.04\\home\\... or C:\\...)
    passed in `cwd` into native WSL POSIX paths so `codex exec --cd <project_root>` always runs
    inside the exact same project directory as Antigravity (matching ChatGPT/Codex App projects).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

UPSTREAM_SERVER = Path(__file__).resolve().parent.parent / "codex-exec" / "server.py"
ROUTED_BIN = Path(__file__).resolve().parent / "codex_routed_bin.py"


def build_upstream_env(
    base_env: dict[str, str] | None = None,
    accounts_root: Path | None = None,
) -> dict[str, str]:
    """Enable transparent multi-account routing when isolated accounts are configured."""
    env = dict(os.environ if base_env is None else base_env)
    if env.get("CODEX_ROUTER_DISABLED", "").strip().lower() in ("1", "true", "yes"):
        return env
    if env.get("CODEX_BIN"):
        return env
    root = accounts_root or Path(
        env.get("CODEX_ACCOUNTS_ROOT") or str(Path.home() / ".codex-accounts")
    ).expanduser()
    has_accounts = root.is_dir() and any(
        d.is_dir() and not d.name.startswith(("_", ".")) and (d / "auth.json").is_file()
        for d in root.iterdir()
    )
    if has_accounts and ROUTED_BIN.is_file():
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


def main() -> int:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")

    proc = subprocess.Popen(
        [sys.executable, str(UPSTREAM_SERVER)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=sys.stderr,
        env=build_upstream_env(),
        text=True,
        encoding="utf-8",
        bufsize=1,
    )
    assert proc.stdin and proc.stdout

    def pump_stdout() -> None:
        assert proc.stdout is not None
        while True:
            out_line = proc.stdout.readline()
            if not out_line:
                break
            sys.stdout.write(out_line)
            sys.stdout.flush()

    t = threading.Thread(target=pump_stdout, daemon=True)
    t.start()

    try:
        while True:
            raw = sys.stdin.readline()
            if not raw:
                break
            rewritten = rewrite_request(raw)
            if not rewritten:
                continue
            proc.stdin.write(rewritten + "\n")
            proc.stdin.flush()
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
        rc = proc.wait()
        t.join(timeout=2.0)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
