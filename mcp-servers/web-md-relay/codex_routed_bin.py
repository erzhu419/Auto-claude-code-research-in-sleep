#!/usr/bin/env python3
"""Drop-in CODEX_BIN wrapper for transparent, strictly fail-closed multi-account routing.

Hardened invariants (R1-03, R1-04, R1-08, R1-09, R1-11, R1-12, R1-17):
  - Strictly fail-closed when routing is enabled (even if discovered pool is empty or
    final isolated auth.json disappears — NEVER falls back to default ~/.codex unless
    CODEX_ROUTER_DISABLED=1 explicitly!).
  - Handles all Codex CLI forms: passthrough (--version/--help/exec help/login),
    thread-bound (resume/fork/exec resume/exec fork), fresh exec, and desktop services.
  - Creates quota reservations for BOTH fresh executions AND resumes, releasing on exit/cancel.
  - Installs SIGTERM/SIGINT handlers BEFORE Popen and uses bounded SIGTERM -> SIGKILL
    escalation on the child process group so non-cooperative children can never hang pipes.
  - Always converts negative signal return codes to POSIX `128 + signum`.
"""

from __future__ import annotations

import json
import os
import re
import select
import selectors
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import codex_account_router as router  # noqa: E402
import codex_quota  # noqa: E402

_FEATURE_PLUGINS_RE = re.compile(r"^features\.plugins\s*=")
_FEATURE_REMOTE_PLUGIN_RE = re.compile(r"^features\.remote_plugin\s*=")
_MAX_ATTEMPTS = 3
_MAX_PREAMBLE = 128 * 1024
ThreadCapture = Tuple[str, str, Optional[str], Optional[str], Path]


def inject_anti_plugin_leak_flags(
    args: Sequence[str],
    parsed: Optional[router.ParsedCodexArgv] = None,
) -> List[str]:
    """Prevent Codex CLI automated runs from repeatedly downloading ~38 MB remote plugins into temp CODEX_HOME.

    Injects global `-c features.plugins=false` and `-c features.remote_plugin=false` before the subcommand
    for non-passthrough automated execution forms (`exec`, `e`, `review`, `resume`, `fork`, `--ephemeral`),
    unless explicitly opted in via `CODEX_ROUTER_ALLOW_REMOTE_PLUGINS=1` or explicit caller flags.
    """
    arg_list = list(args)
    if os.environ.get("CODEX_ROUTER_ALLOW_REMOTE_PLUGINS", "").strip().lower() in ("1", "true", "yes"):
        return arg_list

    eff_parsed = parsed if parsed is not None else router.parse_codex_argv(arg_list)
    if eff_parsed.kind not in ("exec_new", "resume", "fork") and not eff_parsed.is_ephemeral:
        return arg_list

    has_plugins = False
    has_remote_plugin = False
    i = 0
    while i < len(arg_list):
        tok = arg_list[i]
        if tok == "--":
            break
        opt_name, sep, inline_val = tok.partition("=")
        if opt_name in ("-c", "--config"):
            val = inline_val if sep else (arg_list[i + 1] if i + 1 < len(arg_list) else "")
            val_s = val.strip()
            if _FEATURE_PLUGINS_RE.match(val_s):
                has_plugins = True
            elif _FEATURE_REMOTE_PLUGIN_RE.match(val_s):
                has_remote_plugin = True
            i += 1 if sep else 2
            continue
        if opt_name in ("--enable", "--disable"):
            val = inline_val if sep else (arg_list[i + 1] if i + 1 < len(arg_list) else "")
            val_s = val.strip()
            if val_s == "plugins":
                has_plugins = True
            elif val_s == "remote_plugin":
                has_remote_plugin = True
            i += 1 if sep else 2
            continue
        i += 1

    injected: List[str] = []
    if not has_plugins:
        injected.extend(["-c", "features.plugins=false"])
    if not has_remote_plugin:
        injected.extend(["-c", "features.remote_plugin=false"])
    return injected + arg_list


def extract_resume_thread_id(argv: Sequence[str]) -> Optional[str]:
    parsed = router.parse_codex_argv(argv)
    return parsed.thread_id if parsed.kind in ("resume", "fork") else None


def resolve_routing_target(
    argv: Sequence[str],
    *,
    accounts_root: Optional[Path] = None,
    cwd: Optional[str] = None,
    reserve: bool = True,
    excluded_aliases: Optional[set[str]] = None,
) -> Tuple[str, Optional[str], Optional[str], Optional[str], Optional[str], router.ParsedCodexArgv]:
    """Resolve target account strictly fail-closed in routed mode."""
    parsed = router.parse_codex_argv(argv)
    if parsed.kind == "passthrough":
        return "passthrough", None, None, None, None, parsed

    if os.environ.get("CODEX_ROUTER_DISABLED", "").strip().lower() in ("1", "true", "yes"):
        return "passthrough", None, None, None, None, parsed

    if parsed.kind == "unknown_subcmd":
        raise router.RoutingError(
            f"Unrecognized Codex subcommand '{parsed.subcommand}' in routed mode (fail-closed)"
        )

    root, shadowed = router.resolve_effective_accounts_root(accounts_root or router.get_accounts_root())
    if shadowed:
        print(
            f"[codex-router] shadow CODEX_ACCOUNTS_ROOT redirected to real pool '{root}'",
            file=sys.stderr,
        )
    discovered = router.discover_accounts(root)
    if not discovered:
        # Strict fail-closed (R1-04): NEVER fall back to default ~/.codex when routing is enabled!
        raise router.RoutingError(
            f"No usable isolated Codex accounts found under '{root}' (fail-closed; set CODEX_ROUTER_DISABLED=1 for explicit default-home execution)"
        )

    # These transports admit work per request. No credentials or reservation on
    # the lifetime of the wrapper, and keep the original desktop history/settings.
    if parsed.kind in ("app_server", "mcp_server"):
        return parsed.kind, None, None, None, None, parsed

    effective_cwd = parsed.effective_cwd or cwd or os.getcwd()
    job_size = os.environ.get("CODEX_ROUTER_JOB_SIZE", "").strip() or parsed.job_size

    # 1. Thread-bound path (resume / fork): validate owning home BEFORE any selection or consume (R1-09)
    if parsed.kind in ("resume", "fork"):
        pinned: Optional[Dict[str, object]] = None
        if parsed.thread_id:
            pinned = router.lookup_thread_account(parsed.thread_id, accounts_root=root)
            if not pinned:
                raise router.RoutingError(
                    f"Unknown thread_id '{parsed.thread_id}' for '{parsed.kind}' in routed mode (fail-closed)"
                )
        elif parsed.is_last:
            pinned = router.lookup_last_thread_for_workspace(effective_cwd, accounts_root=root)
            if not pinned:
                raise router.RoutingError(
                    f"Ambiguous or unknown '--last' thread for workspace '{effective_cwd}' in routed mode"
                )
        else:
            raise router.RoutingError(f"'{parsed.kind}' command missing thread_id or --last in routed mode")

        home_str = str(pinned.get("codex_home") or "")
        home_path = Path(home_str)
        alias = str(pinned.get("alias") or "")
        if not home_str or not home_path.is_dir() or not (home_path / "auth.json").is_file():
            raise router.RoutingError(
                f"Pinned codex_home '{home_str}' for {parsed.kind} is missing or lacks auth.json (fail-closed)"
            )
        # Reserve headroom for resumes/forks too (R1-11)
        res_id = router.reserve_for_alias(root, alias=alias, job_size=job_size, kind="cli") if (reserve and alias) else None
        return (
            "routed",
            alias,
            home_str,
            str(pinned.get("email") or "") or None,
            res_id,
            parsed,
        )

    # 2. Fresh exec / interactive job: workspace-scoped authorization + strict Tier-1 admission + reservation
    # Socket listeners have no JSONL stream to inspect. Select at launch, with
    # no idle reservation or automatic credit redemption for starting a service.
    if parsed.kind == "service":
        reserve = False
        loop_ctx = {}
    else:
        loop_ctx = router.read_active_loop_context(accounts_root=root, cwd=effective_cwd) or {}
    pinned_from_ctx = (
        str(loop_ctx.get("pinned_alias") or "").strip()
        if str(loop_ctx.get("routing_mode") or "").strip() == "pinned"
        else ""
    )
    force_alias = (
        os.environ.get("CODEX_ROUTER_ACCOUNT", "").strip()
        or pinned_from_ctx
        or None
    )

    backup_policy = router.BackupAutoRedeemPolicy.from_dict(loop_ctx.get("backup_auto_redeem"))
    env_backup = os.environ.get("CODEX_ROUTER_BACKUP_AUTO_REDEEM", "").strip().lower()
    if env_backup in ("0", "false", "no"):
        backup_policy.enabled = False
    elif env_backup in ("1", "true", "yes"):
        # Only enable if workspace has bound authorization (R1-17: no unbound auto-consume!)
        backup_policy.enabled = bool(loop_ctx and loop_ctx.get("authorized"))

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
            backup_policy=backup_policy if backup_policy.enabled and not excluded_aliases else None,
            expected_demand_windows=expected_demand,
            reserve=reserve,
            reservation_kind="cli",
            workspace_cwd=ws_for_auth,
            expected_auth_epoch=int(auth_epoch) if auth_epoch is not None else None,
            require_free=parsed.kind == "service" or bool(excluded_aliases),
            excluded_aliases=excluded_aliases,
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
        override = router.get_manual_override(root)
        if override and override.get("mode") == "strict":
            raise router.RoutingError(
                f"Strict manual override pinned to '{override.get('alias')}' ({override.get('email')}), "
                f"which currently has no Tier-1 free headroom (fail-closed; run 'codex_account_router.py unpin' "
                f"or re-pin with '--mode priority')"
            )
        raise router.RoutingError("No available isolated Codex account with sufficient free headroom (fail-closed)")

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


class _ExecAttempt:
    """Buffer only pre-work events. MCP must never see a discarded thread or failed turn."""

    def __init__(self, capture: Optional[ThreadCapture], json_mode: bool) -> None:
        self.capture = capture
        self.json_mode = json_mode
        self.tid: Optional[str] = None
        self.quota = False
        self.reset: Optional[float] = None
        self.terminal_failure = False
        self.replayable = True
        self.pending: list[tuple[bool, bytes]] = []
        self.size = 0

    def publish(self) -> None:
        self.replayable = False
        if self.capture and self.tid:
            alias, home, email, workspace, root = self.capture
            self.capture = None
            try:
                router.remember_thread_account(
                    self.tid, alias=alias, codex_home=home, email=email, accounts_root=root, workspace=workspace,
                )
            except (ValueError, router.RoutingError) as exc:
                print(f"[codex-router][WARN] thread capture warning: {exc}", file=sys.stderr)
        for stderr, line in self.pending:
            stream = (sys.stderr if stderr else sys.stdout).buffer
            stream.write(line)
            stream.flush()
        self.pending.clear()

    def observe(self, stderr: bool, line: bytes) -> None:
        self.pending.append((stderr, line))
        self.size += len(line)
        error = None
        before_work = not line.strip()
        if stderr:
            diagnostic = line.decode("utf-8", errors="replace").strip()
            # Plain CLI stderr can echo a prompt or a tool's output. Only
            # classify standalone diagnostics before any other output.
            if self.replayable:
                error = diagnostic
            before_work |= diagnostic.lower() == "reading prompt from stdin..."
            if self.json_mode and re.match(r"^(?:\S+\s+)?WARN(?:ING)?[:\s]", diagnostic):
                before_work = True
        elif self.json_mode and len(line) <= _MAX_PREAMBLE:
            try:
                obj = json.loads(line)
            except (ValueError, RecursionError):
                obj = None
            if isinstance(obj, dict):
                kind = obj.get("type")
                if kind == "thread.started" and obj.get("thread_id") and not self.tid:
                    self.tid = str(obj["thread_id"])
                    before_work = True
                elif kind == "turn.started":
                    before_work = True
                elif kind in ("error", "turn.failed"):
                    error = obj
                    self.terminal_failure = kind == "turn.failed"
        if error is not None and codex_quota.is_quota_exhausted(error):
            self.quota = True
            self.reset = codex_quota.reset_at(error) or self.reset
            before_work = True
        # Any item (including a tool start), plain output, unknown event or
        # large preamble commits the attempt. Never infer safety from exit code.
        if not before_work or not self.replayable or self.size > _MAX_PREAMBLE:
            self.publish()

    def pump(self, proc: subprocess.Popen[bytes], input_bytes: Optional[bytes]) -> None:
        """Drain both streams while feeding stdin, including prompts larger than a pipe."""
        assert proc.stdout is not None and proc.stderr is not None
        pending = {proc.stdout: bytearray(), proc.stderr: bytearray()}
        with selectors.DefaultSelector() as poll:
            for stream in pending:
                poll.register(stream, selectors.EVENT_READ)
            if proc.stdin is not None:
                data = memoryview(input_bytes or b"")
                poll.register(proc.stdin, selectors.EVENT_WRITE)
            while poll.get_map():
                ready = poll.select(timeout=0.5)
                if not ready and proc.poll() is not None:
                    # A detached grandchild may have inherited a pipe.
                    for stream, buf in pending.items():
                        if buf:
                            self.observe(stream is proc.stderr, bytes(buf))
                        stream.close()
                    if proc.stdin is not None:
                        proc.stdin.close()
                    break
                for key, _ in ready:
                    stream = key.fileobj
                    if stream is proc.stdin:
                        try:
                            data = data[os.write(key.fd, data[:4096]):]
                            if data:
                                continue
                        except BrokenPipeError:
                            pass
                    else:
                        buf = pending[stream]
                        block = os.read(key.fd, 65536)
                        buf.extend(block)
                        while buf:
                            end = buf.find(b"\n") + 1
                            if not end and block and len(buf) < _MAX_PREAMBLE:
                                break
                            end = end or len(buf)
                            self.observe(stream is proc.stderr, bytes(buf[:end]))
                            del buf[:end]
                        if block:
                            continue
                    poll.unregister(stream)
                    stream.close()


def _run_once(
    cmd: List[str],
    *,
    env: Dict[str, str],
    capture_thread_for: Optional[ThreadCapture] = None,
    cwd: Optional[str] = None,
    input_bytes: Optional[bytes] = None,
    term_grace_sec: Optional[float] = None,
    app_server_root: Optional[Path] = None,
    attempt: Optional[_ExecAttempt] = None,
) -> Tuple[int, Optional[str]]:
    """Run real Codex in its own process group with pre-spawn handlers & bounded SIGKILL escalation (R1-12)."""
    grace = (
        term_grace_sec
        if term_grace_sec is not None
        else float(os.environ.get("CODEX_ROUTER_TERM_GRACE_SEC", "1.5"))
    )
    capture = capture_thread_for is not None
    proc_ref: List[Optional[subprocess.Popen[bytes]]] = [None]
    received_signal: List[int] = []
    kill_timer_ref: List[Optional[threading.Timer]] = [None]

    def _escalate_kill(pid: int) -> None:
        p = proc_ref[0]
        if p is not None and p.poll() is None:
            try:
                os.killpg(pid, signal.SIGKILL)
            except OSError:
                try:
                    p.kill()
                except OSError:
                    pass

    def _terminate_tree(p: subprocess.Popen[bytes], signum: int) -> None:
        try:
            os.killpg(p.pid, signum)
        except ProcessLookupError:
            return
        except OSError:
            try:
                p.send_signal(signum)
            except OSError:
                return
        # Bounded escalation to SIGKILL for non-cooperative children that trap SIGTERM (R1-12)
        if kill_timer_ref[0] is None:
            t = threading.Timer(max(0.05, grace), _escalate_kill, args=(p.pid,))
            t.daemon = True
            t.start()
            kill_timer_ref[0] = t

    def _forward_signal(signum: int, _frame: object) -> None:
        received_signal.append(signum)
        p = proc_ref[0]
        if p is not None:
            _terminate_tree(p, signum)

    # Install signal handlers BEFORE spawn to close the spawn-boundary race window (R1-12)
    prev_handlers: Dict[int, object] = {}
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            prev_handlers[sig] = signal.getsignal(sig)
            signal.signal(sig, _forward_signal)
        except (ValueError, OSError):
            pass

    captured_tid: Optional[str] = None
    proc: Optional[subprocess.Popen[bytes]] = None
    try:
        if received_signal:
            return 128 + received_signal[-1], None

        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE if input_bytes is not None or app_server_root is not None else sys.stdin,
            stdout=subprocess.PIPE if capture or app_server_root is not None or attempt else sys.stdout,
            stderr=subprocess.PIPE if attempt else sys.stderr,
            env=env,
            cwd=cwd,
            start_new_session=True,
        )
        proc_ref[0] = proc

        if received_signal:
            _terminate_tree(proc, received_signal[-1])

        if app_server_root is not None:
            from codex_app_server_router import relay_stdio

            relay_stdio(proc, app_server_root)
            try:
                proc.wait(timeout=max(1.0, grace))
            except subprocess.TimeoutExpired:
                _terminate_tree(proc, signal.SIGTERM)

        if attempt:
            attempt.pump(proc, input_bytes)
        elif input_bytes is not None and proc.stdin is not None:
            try:
                proc.stdin.write(input_bytes)
            except BrokenPipeError:
                pass
            finally:
                try:
                    proc.stdin.close()
                except OSError:
                    pass

        if capture and proc.stdout is not None and not attempt:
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
        if rc < 0:
            rc = 128 + abs(rc)
        elif received_signal:
            rc = 128 + received_signal[-1]
        return rc, captured_tid
    finally:
        if kill_timer_ref[0] is not None:
            kill_timer_ref[0].cancel()
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except OSError:
                pass
            try:
                proc.wait(timeout=max(0.2, grace))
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


def run_supervised_codex(
    cmd: List[str],
    *,
    env: Dict[str, str],
    capture_thread_for: Optional[ThreadCapture] = None,
    cwd: Optional[str] = None,
    input_bytes: Optional[bytes] = None,
    term_grace_sec: Optional[float] = None,
    app_server_root: Optional[Path] = None,
    retry_for: Optional[Tuple[Path, str]] = None,
) -> Tuple[int, Optional[str]]:
    """Retry only a fresh local execution rejected before its first observable work."""
    args = cmd[1:]
    parsed = router.parse_codex_argv(args)
    if capture_thread_for and not retry_for:
        retry_for = (capture_thread_for[4], capture_thread_for[0])
    # A resumed thread belongs to its original home. No native cross-home
    # continuation exists here, and a fresh prompt would lose its context.
    if (not retry_for or app_server_root is not None or parsed.kind != "exec_new"
            or parsed.subcommand not in ("exec", "review") or "--worktree" in args
            or "--remote" in args or any(a.startswith("--remote=") for a in args)):
        return _run_once(
            cmd, env=env, capture_thread_for=capture_thread_for, cwd=cwd,
            input_bytes=input_bytes, term_grace_sec=term_grace_sec, app_server_root=app_server_root,
        )

    can_repeat = True
    if input_bytes is None:
        # Preserve piped prompt bytes exactly, in memory only. A terminal
        # prompt cannot be read twice, even when no work was reported.
        if sys.stdin.isatty():
            can_repeat = "-" not in args
        elif "-" in args or select.select([sys.stdin], [], [], 0)[0]:
            input_bytes = sys.stdin.buffer.read()
        else:
            # A caller with a positional prompt may leave stdin open.
            # Preserve inherited stdin and never replay a possible late write.
            can_repeat = False
    options = args[:args.index("--")] if "--" in args else args
    root, alias = retry_for
    excluded: set[str] = set()
    retry_reservation = None
    try:
        while True:
            attempt = _ExecAttempt(capture_thread_for, "--json" in options)
            rc, _ = _run_once(
                cmd, env=env, cwd=cwd, input_bytes=input_bytes,
                term_grace_sec=term_grace_sec, attempt=attempt,
            )
            if not (attempt.quota and 0 <= rc < 128 and (rc != 0 or attempt.terminal_failure)):
                attempt.publish()
                return rc, attempt.tid

            router.mark_quota_exhausted(root, alias, reset_at=attempt.reset)
            excluded.add(alias)
            if not can_repeat or not attempt.replayable or len(excluded) >= _MAX_ATTEMPTS:
                attempt.publish()
                return rc or 1, attempt.tid

            if retry_reservation:
                router.release_reservation(root, retry_reservation)
                retry_reservation = None
            try:
                mode, alt, home, email, retry_reservation, _ = resolve_routing_target(
                    args, accounts_root=root, cwd=cwd, reserve=True, excluded_aliases=excluded,
                )
            except router.RoutingError:
                mode = "unavailable"
            if mode != "routed" or not alt or not home or alt in excluded:
                attempt.publish()
                return rc or 1, attempt.tid
            print(f"[codex-router] account usage exhausted before work; retrying on {alt}", file=sys.stderr)
            alias = alt
            env = dict(env, CODEX_HOME=home)
            if capture_thread_for:
                capture_thread_for = (alt, home, email, capture_thread_for[3], root)
    finally:
        # The initial reservation and cache entry belong to the caller.
        if retry_reservation:
            router.release_reservation(root, retry_reservation)
        for used in (excluded | {alias}) - {retry_for[1]}:
            router.invalidate_cache(root, used)


def main(argv: Optional[List[str]] = None) -> int:
    args = sys.argv[1:] if argv is None else list(argv)
    real_codex = router.resolve_real_codex_bin()
    root, shadowed = router.resolve_effective_accounts_root(router.get_accounts_root())
    if shadowed:
        print(
            f"[codex-router] shadow CODEX_ACCOUNTS_ROOT redirected to real pool '{root}'",
            file=sys.stderr,
        )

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
    if shadowed:
        env["CODEX_ACCOUNTS_ROOT"] = str(root)
    if action == "mcp_server":
        # Recent Codex builds no longer ship mcp-server. Use the same per-call
        # bridge as Gemini, including its thread map for codex-reply.
        import codex_wsl_bridge as bridge

        return bridge.run_bridge(env=bridge.build_upstream_env(base_env=env, accounts_root=root))

    if action == "routed":
        assert codex_home is not None
        env["CODEX_HOME"] = codex_home

    capture_spec = None
    if action == "routed" and parsed.kind in ("exec_new", "fork") and (not parsed.is_ephemeral) and alias and codex_home:
        eff_ws = parsed.effective_cwd or os.getcwd()
        capture_spec = (alias, codex_home, email, eff_ws, root)

    final_args = inject_anti_plugin_leak_flags(args, parsed)

    rc = 1
    try:
        rc, _ = run_supervised_codex(
            [real_codex, *final_args],
            env=env,
            capture_thread_for=capture_spec,
            **({"retry_for": (root, alias)} if action == "routed" and parsed.kind == "exec_new" and alias else {}),
            **({"app_server_root": root} if action == "app_server" else {}),
        )
        return rc
    finally:
        if res_id:
            router.release_reservation(root, res_id)
        if action == "routed" and alias and (
            (not parsed.is_ephemeral)
            or rc != 0
            or router.is_cached_near_credits_guard(root, alias, threshold_pct=85.0)
        ):
            router.invalidate_cache(root, alias)


if __name__ == "__main__":
    raise SystemExit(main())
