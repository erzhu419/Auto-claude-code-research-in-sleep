#!/usr/bin/env python3
"""Drop-in CODEX_BIN wrapper for transparent multi-account routing.

Used by `codex_wsl_bridge.py` (via CODEX_BIN) so upstream `codex-exec/server.py`
stays 100% untouched while gaining:
  - Automatic optimal CODEX_HOME selection on new `codex exec` calls.
  - Persistent `threadId -> account` pinning so `codex exec resume <thread_id>`
    (`codex-reply`) always runs against the exact CODEX_HOME that owns the thread.
  - Zero-latency transparent stdout streaming + signal forwarding.
  - Graceful fallback to the default `codex` binary if routing is disabled
    (`CODEX_ROUTER_DISABLED=1`) or no isolated accounts exist.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import codex_account_router as router  # noqa: E402


def extract_resume_thread_id(argv: List[str]) -> Optional[str]:
    """Detect `exec resume <thread_id>` in argv."""
    if len(argv) >= 3 and argv[0] == "exec" and argv[1] == "resume":
        cand = argv[2]
        if cand and not cand.startswith("-"):
            return cand
    return None


def select_target_home(argv: List[str]) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """Return (alias, codex_home, email) or (None, None, None) for default fallback."""
    if os.environ.get("CODEX_ROUTER_DISABLED", "").strip().lower() in ("1", "true", "yes"):
        return None, None, None

    root = router.get_accounts_root()
    discovered = router.discover_accounts(root)
    if not discovered:
        return None, None, None

    # 1. Resume call -> stay pinned to owning thread account
    resume_tid = extract_resume_thread_id(argv)
    if resume_tid:
        pinned = router.lookup_thread_account(resume_tid, accounts_root=root)
        if pinned and Path(pinned["codex_home"]).is_dir():
            return pinned.get("alias"), pinned["codex_home"], pinned.get("email")
        # Unknown legacy thread -> fall back to default environment CODEX_HOME
        return None, None, None

    # 2. Explicit account override & active research loop context (for backup auto-redeem)
    loop_ctx = router.read_active_loop_context(accounts_root=root) or {}
    force_alias = (
        os.environ.get("CODEX_ROUTER_ACCOUNT", "").strip()
        or str(loop_ctx.get("pinned_alias") or "").strip()
        or None
    )
    job_size = (
        os.environ.get("CODEX_ROUTER_JOB_SIZE", "").strip()
        or router.infer_job_size_from_codex_args(argv)
    )

    backup_policy = router.BackupAutoRedeemPolicy.from_dict(loop_ctx.get("backup_auto_redeem"))
    env_backup = os.environ.get("CODEX_ROUTER_BACKUP_AUTO_REDEEM", "").strip().lower()
    if env_backup in ("1", "true", "yes"):
        backup_policy.enabled = True
    elif env_backup in ("0", "false", "no"):
        backup_policy.enabled = False

    env_demand = os.environ.get("CODEX_ROUTER_EXPECTED_DEMAND", "").strip()
    if env_demand:
        try:
            expected_demand = float(env_demand)
        except ValueError:
            expected_demand = float(loop_ctx.get("expected_demand_windows") or 0.0)
    else:
        expected_demand = float(loop_ctx.get("expected_demand_windows") or 0.0)

    try:
        best, _, auto_ev = router.pick_with_backup_auto_redeem(
            root,
            job_size=job_size,
            force_alias=force_alias,
            use_cache=True,
            backup_policy=backup_policy if backup_policy.enabled else None,
            expected_demand_windows=expected_demand,
        )
        if auto_ev:
            print(
                f"[codex-router][BACKUP_AUTO_REDEEM] {json.dumps(auto_ev, ensure_ascii=False)}",
                file=sys.stderr,
            )
        if best is not None:
            for alert in best.alerts:
                print(f"[codex-router][ALERT] {best.snapshot.alias}: {alert}", file=sys.stderr)
            print(
                f"[codex-router] routed to {best.snapshot.alias} ({best.snapshot.email}) | {best.reason}",
                file=sys.stderr,
            )
            return best.snapshot.alias, best.snapshot.codex_home, best.snapshot.email
    except Exception as exc:
        print(f"[codex-router] routing failed ({exc}); falling back to default codex", file=sys.stderr)
    return None, None, None


def main() -> int:
    argv = sys.argv[1:]
    real_codex = router.resolve_real_codex_bin()
    alias, codex_home, email = select_target_home(argv)

    env = os.environ.copy()
    if codex_home:
        env["CODEX_HOME"] = codex_home

    is_new_exec = bool(argv and argv[0] == "exec" and extract_resume_thread_id(argv) is None)
    if not (alias and codex_home and is_new_exec):
        # No need to intercept stdout; exec directly (or wait & invalidate cache)
        rc = subprocess.call([real_codex, *argv], env=env)
        if alias:
            router.invalidate_cache(router.get_accounts_root(), alias)
        return rc

    # Stream stdout line-by-line with zero buffering delay to capture thread_id
    proc = subprocess.Popen(
        [real_codex, *argv],
        stdin=sys.stdin,
        stdout=subprocess.PIPE,
        stderr=sys.stderr,
        env=env,
    )
    assert proc.stdout is not None

    def _forward_signal(signum: int, _frame: object) -> None:
        try:
            proc.send_signal(signum)
        except OSError:
            pass

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, _forward_signal)
        except (ValueError, OSError):
            pass

    out_buf = sys.stdout.buffer
    captured_tid: Optional[str] = None
    try:
        for raw_line in iter(proc.stdout.readline, b""):
            out_buf.write(raw_line)
            out_buf.flush()
            if captured_tid is None and b"thread.started" in raw_line:
                try:
                    ev = json.loads(raw_line.decode("utf-8", errors="replace"))
                    if ev.get("type") == "thread.started" and ev.get("thread_id"):
                        captured_tid = str(ev["thread_id"])
                        router.remember_thread_account(
                            captured_tid,
                            alias=alias,
                            codex_home=codex_home,
                            email=email,
                        )
                except ValueError:
                    pass
    finally:
        rc = proc.wait()
        router.invalidate_cache(router.get_accounts_root(), alias)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
