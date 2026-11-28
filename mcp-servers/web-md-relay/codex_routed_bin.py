#!/usr/bin/env python3
"""Drop-in CODEX_BIN wrapper for transparent, fail-closed multi-account routing.

Hardened invariants (R1-03, R1-04, R1-08, R1-09, R1-11, R1-12, R1-17):
  - Parses Codex CLI argv properly (global flags, all resume forms, --version/--help
    passthrough, -C/--cd effective cwd, exact model_reasoning_effort job sizing).
  - Fail-closed when routing is enabled and isolated accounts exist: empty/failed
    selection, missing home, or unknown/ambiguous resume exits non-zero instead of
    silently running in the default ~/.codex home.
  - Workspace-scoped authorization: matches effective_cwd against loop_contexts.json
    and propagates auth_epoch into pick_with_backup_auto_redeem.
  - Atomic quota reservation on admission, always released on exit/SIGTERM/SIGINT.
  - Unified child supervision (process-group signal forwarding, clean reaping, pipe EOF)
    for BOTH new executions and resumes.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import codex_account_router as router  # noqa: E402


def extract_resume_thread_id(argv: Sequence[str]) -> Optional[str]:
    parsed = router.parse_codex_argv(argv)
    return parsed.thread_id if parsed.kind == "resume" else None


def resolve_routing_target(
    argv: Sequence[str],
    *,
    accounts_root: Optional[Path] = None,
    cwd: Optional[str] = None,
    reserve: bool = True,
) -> Tuple[str, Optional[str], Optional[str], Optional[str], Optional[str], router.ParsedCodexArgv]:
    """Resolve target account cleanly.

    Returns (action, alias, codex_home, email, reservation_id, parsed):
      action == "passthrough": run real codex directly without routing (e.g. --version, or router disabled / no pool)
      action == "routed": run real codex with env["CODEX_HOME"] = codex_home
    Raises router.RoutingError on fail-closed errors in routed mode.
    """
    parsed = router.parse_codex_argv(argv)
    if parsed.kind == "passthrough":
        return "passthrough", None, None, None, None, parsed

    if os.environ.get("CODEX_ROUTER_DISABLED", "").strip().lower() in ("1", "true", "yes"):
        return "passthrough", None, None, None, None, parsed

    root = accounts_root or router.get_accounts_root()
    discovered = router.discover_accounts(root)
    if not discovered:
        return "passthrough", None, None, None, None, parsed

    effective_cwd = parsed.effective_cwd or cwd or os.getcwd()

    # 1. Resume path: resolve & validate owning home BEFORE any selection or backup redeem (R1-09)
    if parsed.kind == "resume":
        pinned: Optional[Dict[str, object]] = None
        if parsed.thread_id:
            pinned = router.lookup_thread_account(parsed.thread_id, accounts_root=root)
            if not pinned:
                raise router.RoutingError(
                    f"Unknown thread_id '{parsed.thread_id}' in routed mode (refusing fresh selection or default home fallback)"
                )
        elif parsed.is_last:
            pinned = router.lookup_last_thread_for_workspace(effective_cwd, accounts_root=root)
            if not pinned:
                raise router.RoutingError(
                    f"Ambiguous or unknown '--last' thread for workspace '{effective_cwd}' in routed mode"
                )
        else:
            raise router.RoutingError("Resume command missing thread_id or --last in routed mode")

        home_str = str(pinned.get("codex_home") or "")
        home_path = Path(home_str)
        if not home_str or not home_path.is_dir() or not (home_path / "auth.json").is_file():
            raise router.RoutingError(
                f"Pinned codex_home '{home_str}' for resume is missing or lacks auth.json (fail-closed)"
            )
        return (
            "routed",
            str(pinned.get("alias") or ""),
            home_str,
            str(pinned.get("email") or "") or None,
            None,
            parsed,
        )

    # 2. Fresh exec / interactive job: workspace-scoped authorization + atomic admission + reservation
    loop_ctx = router.read_active_loop_context(accounts_root=root, cwd=effective_cwd) or {}
    force_alias = (
        os.environ.get("CODEX_ROUTER_ACCOUNT", "").strip()
        or str(loop_ctx.get("pinned_alias") or "").strip()
        or None
    )
    job_size = os.environ.get("CODEX_ROUTER_JOB_SIZE", "").strip() or parsed.job_size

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
        except ValueError as exc:
            raise router.RoutingError(f"Invalid CODEX_ROUTER_EXPECTED_DEMAND={env_demand!r}") from exc
    else:
        expected_demand = float(loop_ctx.get("expected_demand_windows") or 0.0)

    auth_epoch = loop_ctx.get("auth_epoch") if loop_ctx else None
    ws_for_auth = effective_cwd if loop_ctx else None

    try:
        best, _, auto_ev, res_id = router.pick_with_backup_auto_redeem(
            root,
            job_size=job_size,
            force_alias=force_alias,
            use_cache=True,
            backup_policy=backup_policy if backup_policy.enabled else None,
            expected_demand_windows=expected_demand,
            reserve=reserve,
            workspace_cwd=ws_for_auth,
            expected_auth_epoch=int(auth_epoch) if auth_epoch is not None else None,
        )
    except Exception as exc:
        raise router.RoutingError(f"Routed account selection failed (fail-closed): {exc}") from exc

    if auto_ev:
        print(
            f"[codex-router][BACKUP_AUTO_REDEEM] {json.dumps(auto_ev, ensure_ascii=False)}",
            file=sys.stderr,
        )

    if best is None:
        if res_id:
            router.release_reservation(root, res_id)
        raise router.RoutingError("No available isolated Codex account (fail-closed; refusing default ~/.codex)")

    home_path = Path(best.snapshot.codex_home)
    if not home_path.is_dir() or not (home_path / "auth.json").is_file():
        if res_id:
            router.release_reservation(root, res_id)
        raise router.RoutingError(
            f"Selected isolated codex_home '{best.snapshot.codex_home}' is missing or lacks auth.json"
        )

    for alert in best.alerts:
        print(f"[codex-router][ALERT] {best.snapshot.alias}: {alert}", file=sys.stderr)
    print(
        f"[codex-router] routed to {best.snapshot.alias} ({best.snapshot.email}) | {best.reason}",
        file=sys.stderr,
    )
    return "routed", best.snapshot.alias, best.snapshot.codex_home, best.snapshot.email, res_id, parsed


def run_supervised_codex(
    cmd: List[str],
    *,
    env: Dict[str, str],
    capture_thread_for: Optional[Tuple[str, str, Optional[str], Optional[str], Path]] = None,
    cwd: Optional[str] = None,
    input_bytes: Optional[bytes] = None,
) -> Tuple[int, Optional[str]]:
    """Run real Codex in its own process group with unified SIGTERM/SIGINT forwarding & reaping (R1-12)."""
    capture = capture_thread_for is not None
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE if input_bytes is not None else sys.stdin,
        stdout=subprocess.PIPE if capture else sys.stdout,
        stderr=sys.stderr,
        env=env,
        cwd=cwd,
        start_new_session=True,
    )

    received_signal: List[int] = []

    def _forward_signal(signum: int, _frame: object) -> None:
        received_signal.append(signum)
        try:
            os.killpg(proc.pid, signum)
        except ProcessLookupError:
            pass
        except OSError:
            try:
                proc.send_signal(signum)
            except OSError:
                pass

    prev_handlers: Dict[int, object] = {}
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            prev_handlers[sig] = signal.getsignal(sig)
            signal.signal(sig, _forward_signal)
        except (ValueError, OSError):
            pass

    captured_tid: Optional[str] = None
    try:
        if input_bytes is not None and proc.stdin is not None:
            try:
                proc.stdin.write(input_bytes)
            except BrokenPipeError:
                pass
            finally:
                try:
                    proc.stdin.close()
                except OSError:
                    pass

        if capture and proc.stdout is not None:
            out_buf = sys.stdout.buffer
            alias, codex_home, email, ws, root = capture_thread_for  # type: ignore[misc]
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
                                accounts_root=root,
                                workspace=ws,
                            )
                    except (ValueError, router.RoutingError) as exc:
                        print(f"[codex-router][WARN] thread capture warning: {exc}", file=sys.stderr)
            try:
                proc.stdout.close()
            except OSError:
                pass

        rc = proc.wait()
        if received_signal and rc == 0:
            rc = 128 + received_signal[-1]
        return rc, captured_tid
    finally:
        # Ensure child process group is fully terminated & reaped on abnormal exit
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except OSError:
                pass
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    pass
                proc.wait()
        for sig, prev in prev_handlers.items():
            try:
                signal.signal(sig, prev)  # type: ignore[arg-type]
            except (ValueError, OSError):
                pass


def main(argv: Optional[List[str]] = None) -> int:
    args = sys.argv[1:] if argv is None else list(argv)
    real_codex = router.resolve_real_codex_bin()
    root = router.get_accounts_root()

    try:
        action, alias, codex_home, email, res_id, parsed = resolve_routing_target(
            args,
            accounts_root=root,
            reserve=True,
        )
    except router.RoutingError as exc:
        print(f"[codex-router][ERROR] {exc}", file=sys.stderr)
        return 2

    env = os.environ.copy()
    if action == "routed":
        assert codex_home is not None
        env["CODEX_HOME"] = codex_home

    capture_spec = None
    if action == "routed" and parsed.kind == "exec_new" and alias and codex_home:
        eff_ws = parsed.effective_cwd or os.getcwd()
        capture_spec = (alias, codex_home, email, eff_ws, root)

    try:
        rc, _ = run_supervised_codex(
            [real_codex, *args],
            env=env,
            capture_thread_for=capture_spec,
        )
        return rc
    finally:
        if res_id:
            router.release_reservation(root, res_id)
        if action == "routed" and alias:
            router.invalidate_cache(root, alias)


if __name__ == "__main__":
    raise SystemExit(main())
