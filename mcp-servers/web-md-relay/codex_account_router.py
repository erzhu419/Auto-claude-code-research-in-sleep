#!/usr/bin/env python3
"""Multi-account Codex quota & reset-voucher optimizer and router.

Hardened zero-interference design (R1-01..R1-17):
  - Isolated CODEX_HOME profiles under ~/.codex-accounts/<alias>/.
  - NEVER writes to ~/.codex/ or C:\\Users\\erzhu\\.codex/.
  - Cross-process safety via stable lock files (fcntl.flock) in strict lock order:
      pool.lock -> cache.lock -> threads.lock
  - Crash-safe consume transaction state machine (fsynced before RPC send):
      PREPARED -> SENT -> CONFIRMED | FAILED | UNKNOWN
    Any SENT/UNKNOWN transaction freezes automatic consumption until reconciled.
  - Workspace-scoped authorization registry (`loop_contexts.json`) keyed by
    canonical realpath with monotonic `auth_epoch`, re-verified under `pool.lock`
    immediately prior to commit.
  - Generation-tracked quota cache + PID-tracked quota reservations so concurrent
    jobs cannot oversubscribe remaining headroom or resurrect invalidated entries.
  - Decoupled Trigger A (all-exhausted backup) & Trigger B (imminent voucher
    rescue) sharing strict finiteness, completeness, reset-horizon, and cooldown gates.
  - Strict lexicographic same-wave SRPT for VOUCHER_UNLOCK buckets & burn-rate
    ordering for NATURAL_EXPIRY buckets; dual-window + ordinary-eligibility MILP.
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import contextlib
import dataclasses
import datetime as dt
import fcntl
import json
import math
import os
import re
import select
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

ACCOUNTS_ROOT_DEFAULT = Path.home() / ".codex-accounts"
CACHE_TTL_DEFAULT_SEC = 60.0
RESERVATION_TTL_DEFAULT_SEC = 7200.0
CREDITS_GUARD_USED_PCT = 97.0
VOUCHER_FULL_ALERT_PCT = 95.0
VOUCHER_SOON_ALERT_HOURS = 6.0
VOUCHER_DRAIN_URGENT_HOURS = 72.0
WAVE_TIE_HOURS = 12.0
TAU_FLOOR_HOURS = 2.0
VOUCHER_HORIZON_DAYS = 14.0
VOUCHER_URGENCY_WEIGHT = 1.5

JOB_SIZE_COSTS: Dict[str, float] = {
    "light": 0.02,
    "medium": 0.06,
    "heavy": 0.15,
}

SENSITIVE_CONFIG_RE = re.compile(
    r"^\s*[A-Za-z0-9_.-]*(?:api_key|token|secret|password|bearer)[A-Za-z0-9_.-]*\s*=",
    re.IGNORECASE,
)

# Codex CLI option specs for accurate argv parsing (R1-08)
GLOBAL_VALUE_OPTS = {
    "-c", "--config",
    "-m", "--model",
    "-p", "--profile",
    "-s", "--sandbox",
    "-C", "--cd",
    "-a", "--ask-for-approval",
    "-i", "--image",
    "--add-dir",
    "--remote",
    "--remote-auth-token-env",
    "--local-provider",
    "--enable",
    "--disable",
}
EXEC_VALUE_OPTS = {
    "-c", "--config",
    "-m", "--model",
    "-p", "--profile",
    "-s", "--sandbox",
    "-C", "--cd",
    "-o", "--output-last-message",
    "-i", "--image",
    "--output-schema",
    "--color",
    "--add-dir",
    "--local-provider",
    "--enable",
    "--disable",
}
PASSTHROUGH_SUBCOMMANDS = {
    "help", "login", "logout", "doctor", "features", "completion",
    "app-server", "mcp", "plugin", "update", "sandbox", "debug",
    "apply", "archive", "delete", "unarchive", "fork", "queue",
    "agents", "cloud", "exec-server", "remote-control",
    "migrate-rollouts", "migrate-nfs-db",
}


class RoutingError(RuntimeError):
    """Fail-closed routing error (must not silently fall back to default ~/.codex)."""


class AuthorizationRevokedError(RoutingError):
    """Raised when workspace authorization was revoked or epoch changed before commit."""


class PendingTransactionFreezeError(RoutingError):
    """Raised when an unresolved SENT/UNKNOWN consume tx freezes automatic consumption."""


def local_tz() -> dt.tzinfo:
    return dt.datetime.now().astimezone().tzinfo or dt.timezone.utc


def fmt_ts(ts: Optional[float]) -> str:
    if ts is None:
        return "-"
    return dt.datetime.fromtimestamp(ts, tz=local_tz()).strftime("%m-%d %H:%M")


def fmt_delta(seconds: Optional[float]) -> str:
    if seconds is None:
        return "-"
    if seconds <= 0:
        return "expired"
    mins = int(seconds // 60)
    days, rem = divmod(mins, 1440)
    hours, rem_m = divmod(rem, 60)
    if days > 0:
        return f"{days}d{hours:02d}h"
    if hours > 0:
        return f"{hours}h{rem_m:02d}m"
    return f"{rem_m}m"


def canonical_workspace(path: str | Path) -> str:
    return os.path.realpath(str(Path(path).expanduser()))


def get_accounts_root(override: Optional[str] = None) -> Path:
    raw = override or os.environ.get("CODEX_ACCOUNTS_ROOT")
    return Path(raw).expanduser() if raw else ACCOUNTS_ROOT_DEFAULT


def get_state_dir(accounts_root: Path) -> Path:
    return accounts_root / "_router_state"


def _locks_dir(accounts_root: Path) -> Path:
    return get_state_dir(accounts_root) / "locks"


@contextlib.contextmanager
def file_lock(lock_path: Path) -> Iterator[None]:
    """Acquire an advisory exclusive OS lock on a stable lock file (never on replaced JSON inodes)."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def pool_lock(accounts_root: Path) -> contextlib.AbstractContextManager[None]:
    return file_lock(_locks_dir(accounts_root) / "pool.lock")


def cache_lock(accounts_root: Path) -> contextlib.AbstractContextManager[None]:
    return file_lock(_locks_dir(accounts_root) / "cache.lock")


def threads_lock(accounts_root: Path) -> contextlib.AbstractContextManager[None]:
    return file_lock(_locks_dir(accounts_root) / "threads.lock")


def resolve_real_codex_bin() -> str:
    env_bin = os.environ.get("CODEX_REAL_BIN")
    if env_bin and os.path.isfile(env_bin):
        return env_bin
    local_bin = Path.home() / ".local" / "bin" / "codex"
    if local_bin.is_file():
        return str(local_bin)
    found = shutil.which("codex")
    if found and Path(found).name != "codex_routed_bin.py":
        return found
    return "codex"


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}.{uuid.uuid4().hex[:6]}")
    payload = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(payload)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    try:
        dir_fd = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        # Unknown status -> conservatively treat as alive so we don't prematurely release
        return True


def _is_finite_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


# ─── Dataclasses ─────────────────────────────────────────────────────────────

@dataclasses.dataclass
class ResetCredit:
    id: str
    status: str
    granted_at: Optional[int]
    expires_at: Optional[int]
    reset_type: str = "codexRateLimits"
    title: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ResetCredit":
        return cls(
            id=str(data.get("id", "")),
            status=str(data.get("status", "unknown")),
            granted_at=data.get("granted_at"),
            expires_at=data.get("expires_at"),
            reset_type=str(data.get("reset_type", "codexRateLimits")),
            title=data.get("title"),
        )


@dataclasses.dataclass
class AccountSnapshot:
    alias: str
    codex_home: str
    email: Optional[str] = None
    plan_type: Optional[str] = None
    account_id: Optional[str] = None
    ordinary_usage_allowed: Optional[bool] = None
    primary_used_pct: Optional[float] = None
    primary_window_mins: Optional[int] = None
    primary_resets_at: Optional[int] = None
    secondary_used_pct: Optional[float] = None
    secondary_window_mins: Optional[int] = None
    secondary_resets_at: Optional[int] = None
    credits_has: bool = False
    credits_unlimited: bool = False
    credits_balance: Optional[float] = None
    reset_credits: List[ResetCredit] = dataclasses.field(default_factory=list)
    fetched_at: float = 0.0
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        d = dataclasses.asdict(self)
        d["reset_credits"] = [c.to_dict() for c in self.reset_credits]
        return d

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "AccountSnapshot":
        rc = [ResetCredit.from_dict(c) for c in (data.get("reset_credits") or [])]
        kwargs = dict(data)
        kwargs["reset_credits"] = rc
        return cls(**kwargs)


@dataclasses.dataclass
class ScoredAccount:
    snapshot: AccountSnapshot
    tier: int  # 1=OPTIMAL_FREE, 2=TIGHT_FREE_FINISH, 3=CREDITS_FALLBACK, 4=UNAVAILABLE
    tier_label: str
    remaining_eff: float
    is_cold: bool
    bucket_type: str  # VOUCHER_UNLOCK | NATURAL_EXPIRY | CREDITS_ONLY | UNAVAILABLE
    effective_deadline: Optional[float]
    wave_index: int
    rho_natural: float
    rho_voucher_chain: float
    score: float
    sort_key: Tuple[Any, ...]
    alerts: List[str]
    reason: str
    reserved_pct: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "alias": self.snapshot.alias,
            "email": self.snapshot.email,
            "codex_home": self.snapshot.codex_home,
            "tier": self.tier,
            "tier_label": self.tier_label,
            "used_pct": self.snapshot.primary_used_pct,
            "reserved_pct": round(self.reserved_pct, 2),
            "remaining_pct": round(self.remaining_eff * 100.0, 2),
            "is_cold": self.is_cold,
            "bucket_type": self.bucket_type,
            "effective_deadline": self.effective_deadline,
            "effective_deadline_str": fmt_ts(self.effective_deadline),
            "resets_at": self.snapshot.primary_resets_at,
            "resets_at_str": fmt_ts(self.snapshot.primary_resets_at),
            "wave_index": self.wave_index,
            "rho_natural_per_day": round(self.rho_natural, 4),
            "rho_voucher_chain_per_day": round(self.rho_voucher_chain, 4),
            "score": round(self.score, 4),
            "available_vouchers": len(
                [c for c in self.snapshot.reset_credits if c.status == "available"]
            ),
            "credits_balance": self.snapshot.credits_balance,
            "alerts": self.alerts,
            "reason": self.reason,
            "error": self.snapshot.error,
        }


@dataclasses.dataclass
class ParsedCodexArgv:
    kind: str  # passthrough | exec_new | resume | interactive
    thread_id: Optional[str] = None
    is_last: bool = False
    effective_cwd: Optional[str] = None
    reasoning_effort: Optional[str] = None
    job_size: str = "medium"


@dataclasses.dataclass
class BackupAutoRedeemPolicy:
    enabled: bool = False
    min_all_natural_reset_hours: float = 24.0
    min_candidate_natural_reset_hours: float = 36.0
    min_expected_demand_windows: float = 0.25
    min_used_pct_for_redeem: float = 95.0
    rescue_imminent_voucher_hours: float = 2.0
    cooldown_hours: float = 6.0

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "BackupAutoRedeemPolicy":
        if not isinstance(data, dict):
            return cls()
        return cls(
            enabled=bool(data.get("enabled", False)),
            min_all_natural_reset_hours=float(data.get("min_all_natural_reset_hours", 24.0)),
            min_candidate_natural_reset_hours=float(data.get("min_candidate_natural_reset_hours", 36.0)),
            min_expected_demand_windows=float(data.get("min_expected_demand_windows", 0.25)),
            min_used_pct_for_redeem=float(data.get("min_used_pct_for_redeem", 95.0)),
            rescue_imminent_voucher_hours=float(data.get("rescue_imminent_voucher_hours", 2.0)),
            cooldown_hours=float(data.get("cooldown_hours", 6.0)),
        )

    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)


@dataclasses.dataclass
class AutoRedeemDecision:
    trigger: str  # ALL_ACCOUNTS_EXHAUSTED_BACKUP | IMMINENT_VOUCHER_DEATH_RESCUE
    alias: str
    email: Optional[str]
    voucher: ResetCredit
    used_pct: float
    candidate_reset_hours: float
    min_all_reset_hours: float
    expected_demand_windows: float
    reason: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "trigger": self.trigger,
            "alias": self.alias,
            "email": self.email,
            "voucher_id": self.voucher.id,
            "voucher_expires_at": self.voucher.expires_at,
            "voucher_expires_str": fmt_ts(self.voucher.expires_at),
            "used_pct": self.used_pct,
            "candidate_reset_hours": round(self.candidate_reset_hours, 2),
            "min_all_reset_hours": round(self.min_all_reset_hours, 2),
            "expected_demand_windows": round(self.expected_demand_windows, 3),
            "reason": self.reason,
        }


# ─── Codex CLI Argv Parser (R1-08, R1-03) ───────────────────────────────────

def _extract_effort_from_config_arg(val: str) -> Optional[str]:
    m = re.match(r"^\s*model_reasoning_effort\s*=\s*['\"]?([A-Za-z0-9_-]+)['\"]?\s*$", val)
    return m.group(1).lower() if m else None


def effort_to_job_size(effort: Optional[str]) -> str:
    if not effort:
        return "medium"
    e = effort.strip().lower()
    if e in ("ultra", "xhigh", "high"):
        return "heavy"
    if e == "low":
        return "light"
    return "medium"


def parse_codex_argv(argv: Sequence[str]) -> ParsedCodexArgv:
    """Parse Codex CLI argv accurately (R1-08): global flags, exec/resume forms, -C, effort."""
    args = list(argv)
    if not args:
        return ParsedCodexArgv(kind="interactive")

    effective_cwd: Optional[str] = None
    effort: Optional[str] = None
    i = 0
    subcmd: Optional[str] = None

    # 1. Scan global flags before the first subcommand / positional
    while i < len(args):
        tok = args[i]
        if tok in ("-h", "--help", "-V", "--version"):
            return ParsedCodexArgv(kind="passthrough")
        if tok == "--":
            i += 1
            break
        if tok.startswith("-"):
            opt_name = tok.split("=", 1)[0]
            has_eq = "=" in tok
            if opt_name in GLOBAL_VALUE_OPTS:
                val = tok.split("=", 1)[1] if has_eq else (args[i + 1] if i + 1 < len(args) else "")
                if opt_name in ("-C", "--cd") and val:
                    effective_cwd = val
                elif opt_name in ("-c", "--config") and val:
                    eff = _extract_effort_from_config_arg(val)
                    if eff:
                        effort = eff
                i += 1 if has_eq else 2
                continue
            i += 1
            continue
        subcmd = tok
        i += 1
        break

    if subcmd is None:
        return ParsedCodexArgv(
            kind="interactive",
            effective_cwd=effective_cwd,
            reasoning_effort=effort,
            job_size=effort_to_job_size(effort),
        )

    if subcmd in PASSTHROUGH_SUBCOMMANDS:
        return ParsedCodexArgv(kind="passthrough")

    # 2. Top-level `codex resume [opts] [thread_id]`
    if subcmd == "resume":
        tid: Optional[str] = None
        is_last = False
        while i < len(args):
            tok = args[i]
            if tok in ("-h", "--help"):
                return ParsedCodexArgv(kind="passthrough")
            if tok == "--last":
                is_last = True
                i += 1
                continue
            if tok == "--":
                if i + 1 < len(args) and tid is None:
                    tid = args[i + 1]
                break
            if tok.startswith("-"):
                opt_name = tok.split("=", 1)[0]
                has_eq = "=" in tok
                if opt_name in EXEC_VALUE_OPTS:
                    val = tok.split("=", 1)[1] if has_eq else (args[i + 1] if i + 1 < len(args) else "")
                    if opt_name in ("-C", "--cd") and val:
                        effective_cwd = val
                    elif opt_name in ("-c", "--config") and val:
                        eff = _extract_effort_from_config_arg(val)
                        if eff:
                            effort = eff
                    i += 1 if has_eq else 2
                    continue
                i += 1
                continue
            if tid is None:
                tid = tok
            i += 1
        return ParsedCodexArgv(
            kind="resume",
            thread_id=tid,
            is_last=is_last,
            effective_cwd=effective_cwd,
            reasoning_effort=effort,
            job_size=effort_to_job_size(effort),
        )

    # 3. `codex exec|e [exec_opts] [resume [resume_opts] <tid|--last>]`
    if subcmd in ("exec", "e"):
        is_resume = False
        tid = None
        is_last = False
        after_ddash = False
        while i < len(args):
            tok = args[i]
            if not after_ddash and tok in ("-h", "--help"):
                return ParsedCodexArgv(kind="passthrough")
            if not after_ddash and tok == "--":
                after_ddash = True
                i += 1
                continue
            if not after_ddash and tok == "--last" and is_resume:
                is_last = True
                i += 1
                continue
            if not after_ddash and tok.startswith("-") and tok != "-":
                opt_name = tok.split("=", 1)[0]
                has_eq = "=" in tok
                if opt_name in EXEC_VALUE_OPTS:
                    val = tok.split("=", 1)[1] if has_eq else (args[i + 1] if i + 1 < len(args) else "")
                    if opt_name in ("-C", "--cd") and val:
                        effective_cwd = val
                    elif opt_name in ("-c", "--config") and val:
                        eff = _extract_effort_from_config_arg(val)
                        if eff:
                            effort = eff
                    i += 1 if has_eq else 2
                    continue
                i += 1
                continue
            # Positional inside exec
            if not is_resume and not after_ddash and tok == "resume":
                is_resume = True
                i += 1
                continue
            if is_resume and tid is None and tok != "-":
                tid = tok
                i += 1
                continue
            i += 1

        return ParsedCodexArgv(
            kind="resume" if is_resume else "exec_new",
            thread_id=tid,
            is_last=is_last,
            effective_cwd=effective_cwd,
            reasoning_effort=effort,
            job_size=effort_to_job_size(effort),
        )

    # Interactive prompt invocation
    return ParsedCodexArgv(
        kind="interactive",
        effective_cwd=effective_cwd,
        reasoning_effort=effort,
        job_size=effort_to_job_size(effort),
    )


def infer_job_size_from_codex_args(argv: Sequence[str]) -> str:
    return parse_codex_argv(argv).job_size


# ─── Discovery & Official App-Server Probe ──────────────────────────────────

def _decode_auth_email(auth_path: Path) -> Tuple[Optional[str], Optional[str]]:
    try:
        raw = json.loads(auth_path.read_text(encoding="utf-8"))
        tok = (raw.get("tokens") or {}).get("id_token", "")
        if tok.count(".") < 2:
            return None, None
        part = tok.split(".")[1]
        part += "=" * (-len(part) % 4)
        payload = json.loads(base64.urlsafe_b64decode(part.encode()).decode())
        email = payload.get("email") or (payload.get("https://api.openai.com/profile") or {}).get("email")
        plan = (payload.get("https://api.openai.com/auth") or {}).get("chatgpt_plan_type")
        return email, plan
    except Exception:
        return None, None


def discover_accounts(accounts_root: Optional[Path] = None) -> List[Tuple[str, Path]]:
    root = accounts_root or get_accounts_root()
    if not root.exists():
        return []
    found: List[Tuple[str, Path]] = []
    for entry in sorted(root.iterdir(), key=lambda p: p.name):
        if entry.name.startswith(("_", ".")) or not entry.is_dir():
            continue
        if (entry / "auth.json").is_file():
            found.append((entry.name, entry))
    return found


def _app_server_rpc(
    codex_home: Path,
    requests: Sequence[Tuple[str, Dict[str, Any]]],
    timeout: float = 20.0,
) -> Tuple[Dict[int, Dict[str, Any]], str]:
    """Run one short-lived `codex app-server --stdio` session against isolated codex_home."""
    env = os.environ.copy()
    env["CODEX_HOME"] = str(codex_home)
    codex_bin = resolve_real_codex_bin()
    proc = subprocess.Popen(
        [
            codex_bin,
            "app-server",
            "--stdio",
            "-c",
            "mcp_servers={}",
            "-c",
            "features.memories=false",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
    assert proc.stdin and proc.stdout and proc.stderr

    def send(msg: Dict[str, Any]) -> None:
        proc.stdin.write(json.dumps(msg, separators=(",", ":")) + "\n")
        proc.stdin.flush()

    def wait_id(target_id: int, deadline: float) -> Optional[Dict[str, Any]]:
        while time.time() < deadline:
            rem = max(0.05, deadline - time.time())
            ready, _, _ = select.select([proc.stdout], [], [], min(rem, 0.5))
            if not ready:
                if proc.poll() is not None:
                    break
                continue
            line = proc.stdout.readline()
            if not line:
                break
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict) and obj.get("id") == target_id:
                return obj
        return None

    deadline = time.time() + timeout
    responses: Dict[int, Dict[str, Any]] = {}
    stderr_tail = ""
    try:
        send({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "clientInfo": {
                    "name": "codex-account-router",
                    "title": "Codex Account Router",
                    "version": "1.1.0",
                },
                "capabilities": {"experimentalApi": True},
            },
        })
        init_resp = wait_id(1, deadline)
        responses[1] = init_resp or {"error": {"message": "initialize timeout"}}
        if not init_resp or "error" in init_resp:
            return responses, stderr_tail

        send({"jsonrpc": "2.0", "method": "initialized", "params": {}})

        for idx, (method, params) in enumerate(requests, start=2):
            send({"jsonrpc": "2.0", "id": idx, "method": method, "params": params})
            resp = wait_id(idx, deadline)
            responses[idx] = resp or {"error": {"message": f"{method} timeout", "timeout": True}}
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=3.0)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=1.0)
            except Exception:
                pass
        try:
            stderr_tail = proc.stderr.read()[-800:].strip()
        except Exception:
            pass
    return responses, stderr_tail


def probe_account(alias: str, codex_home: Path, timeout: float = 20.0) -> AccountSnapshot:
    now = time.time()
    fallback_email, fallback_plan = _decode_auth_email(codex_home / "auth.json")
    snap = AccountSnapshot(
        alias=alias,
        codex_home=str(codex_home),
        email=fallback_email,
        plan_type=fallback_plan,
        fetched_at=now,
    )
    try:
        resps, stderr_tail = _app_server_rpc(
            codex_home,
            [
                ("account/read", {"refreshToken": False}),
                ("account/rateLimits/read", {"excludeResetCreditDetails": False}),
            ],
            timeout=timeout,
        )
    except Exception as exc:
        snap.error = f"app-server launch failed: {exc}"
        return snap

    init_err = (resps.get(1) or {}).get("error")
    if init_err:
        snap.error = f"initialize error: {init_err}" + (f" | {stderr_tail}" if stderr_tail else "")
        return snap

    acct_res = (resps.get(2) or {}).get("result") or {}
    acct_obj = acct_res.get("account") or {}
    if acct_obj.get("email"):
        snap.email = acct_obj["email"]
    if acct_obj.get("planType"):
        snap.plan_type = acct_obj["planType"]

    rl_resp = resps.get(3) or {}
    if "error" in rl_resp:
        snap.error = f"rateLimits error: {rl_resp['error']}"
        return snap

    rl_res = rl_resp.get("result") or {}
    snap.account_id = rl_res.get("accountId")
    snap.ordinary_usage_allowed = rl_res.get("ordinaryUsageAllowed")

    rl = rl_res.get("rateLimits") or {}
    if rl.get("planType"):
        snap.plan_type = rl["planType"]

    primary = rl.get("primary") or {}
    if primary:
        snap.primary_used_pct = float(primary.get("usedPercent", 0.0))
        snap.primary_window_mins = primary.get("windowDurationMins")
        snap.primary_resets_at = primary.get("resetsAt")

    secondary = rl.get("secondary") or {}
    if secondary:
        snap.secondary_used_pct = float(secondary.get("usedPercent", 0.0))
        snap.secondary_window_mins = secondary.get("windowDurationMins")
        snap.secondary_resets_at = secondary.get("resetsAt")

    credits = rl.get("credits") or {}
    if credits:
        snap.credits_has = bool(credits.get("hasCredits", False))
        snap.credits_unlimited = bool(credits.get("unlimited", False))
        bal = credits.get("balance")
        if bal is not None:
            try:
                snap.credits_balance = float(bal)
            except (TypeError, ValueError):
                snap.credits_balance = None

    rc_summary = rl_res.get("rateLimitResetCredits") or {}
    credits_rows = rc_summary.get("credits") or []
    parsed_credits: List[ResetCredit] = []
    for row in credits_rows:
        parsed_credits.append(
            ResetCredit(
                id=str(row.get("id", "")),
                status=str(row.get("status", "unknown")),
                granted_at=row.get("grantedAt"),
                expires_at=row.get("expiresAt"),
                reset_type=str(row.get("resetType", "codexRateLimits")),
                title=row.get("title"),
            )
        )
    parsed_credits.sort(key=lambda c: (c.expires_at is None, c.expires_at or 0))
    snap.reset_credits = parsed_credits
    return snap


# ─── Generation-Tracked Cache & Reservations (R1-11) ────────────────────────

def _load_cache_doc_unlocked(accounts_root: Path) -> Dict[str, Any]:
    raw = _read_json(get_state_dir(accounts_root) / "quota_cache.json", {})
    if isinstance(raw, dict) and "entries" in raw and "generations" in raw:
        return {
            "generations": dict(raw.get("generations") or {}),
            "entries": dict(raw.get("entries") or {}),
        }
    # Migrate legacy flat cache dict
    entries: Dict[str, Any] = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            if isinstance(v, dict) and "alias" in v:
                entries[k] = v
    return {"generations": {}, "entries": entries}


def load_cache(accounts_root: Path) -> Dict[str, AccountSnapshot]:
    with cache_lock(accounts_root):
        doc = _load_cache_doc_unlocked(accounts_root)
    out: Dict[str, AccountSnapshot] = {}
    for alias, item in (doc.get("entries") or {}).items():
        if isinstance(item, dict):
            try:
                out[alias] = AccountSnapshot.from_dict(item)
            except Exception:
                pass
    return out


def invalidate_cache(accounts_root: Path, alias: Optional[str] = None) -> None:
    """Bump invalidation generation & drop cached entry under cache.lock (prevents resurrection)."""
    with cache_lock(accounts_root):
        doc = _load_cache_doc_unlocked(accounts_root)
        gens: Dict[str, int] = doc["generations"]
        entries: Dict[str, Any] = doc["entries"]
        if alias is None:
            targets = set(entries.keys()) | set(gens.keys()) | {a for a, _ in discover_accounts(accounts_root)}
            for a in targets:
                gens[a] = int(gens.get(a, 0)) + 1
            entries.clear()
        else:
            gens[alias] = int(gens.get(alias, 0)) + 1
            entries.pop(alias, None)
        _atomic_write_json(get_state_dir(accounts_root) / "quota_cache.json", doc)


def probe_all_accounts(
    accounts_root: Optional[Path] = None,
    *,
    use_cache: bool = True,
    cache_ttl: Optional[float] = None,
    timeout: float = 20.0,
) -> List[AccountSnapshot]:
    root = accounts_root or get_accounts_root()
    ttl = (
        cache_ttl
        if cache_ttl is not None
        else float(os.environ.get("CODEX_ROUTER_CACHE_TTL", str(CACHE_TTL_DEFAULT_SEC)))
    )
    discovered = discover_accounts(root)
    if not discovered:
        return []

    now = time.time()
    results: Dict[str, AccountSnapshot] = {}
    to_probe: List[Tuple[str, Path, int]] = []

    with cache_lock(root):
        doc = _load_cache_doc_unlocked(root)
        gens: Dict[str, int] = doc["generations"]
        entries: Dict[str, Any] = doc["entries"]
        for alias, path in discovered:
            gen_now = int(gens.get(alias, 0))
            raw_entry = entries.get(alias)
            c: Optional[AccountSnapshot] = None
            if use_cache and isinstance(raw_entry, dict):
                try:
                    c = AccountSnapshot.from_dict(raw_entry)
                except Exception:
                    c = None
            if (
                use_cache
                and c is not None
                and c.error is None
                and c.codex_home == str(path)
                and (now - c.fetched_at) <= ttl
            ):
                results[alias] = c
            else:
                to_probe.append((alias, path, gen_now))

    if to_probe:
        probed: Dict[str, Tuple[AccountSnapshot, int]] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(to_probe))) as ex:
            futs = {ex.submit(probe_account, alias, path, timeout): (alias, gen_before) for alias, path, gen_before in to_probe}
            for fut in concurrent.futures.as_completed(futs):
                alias, gen_before = futs[fut]
                try:
                    snap = fut.result()
                except Exception as exc:
                    snap = AccountSnapshot(
                        alias=alias,
                        codex_home=str(root / alias),
                        fetched_at=time.time(),
                        error=str(exc),
                    )
                results[alias] = snap
                probed[alias] = (snap, gen_before)

        # Merge ONLY aliases whose invalidation generation did not advance during our probe (R1-11)
        with cache_lock(root):
            doc = _load_cache_doc_unlocked(root)
            gens = doc["generations"]
            entries = doc["entries"]
            changed = False
            for alias, (snap, gen_before) in probed.items():
                if snap.error is None and int(gens.get(alias, 0)) == gen_before:
                    entries[alias] = snap.to_dict()
                    changed = True
            if changed:
                _atomic_write_json(get_state_dir(root) / "quota_cache.json", doc)

    return [results[alias] for alias, _ in discovered]


# ─── Quota Reservations (under pool.lock, R1-11) ────────────────────────────

def _reservations_path(accounts_root: Path) -> Path:
    return get_state_dir(accounts_root) / "reservations.json"


def _prune_reservations_unlocked(
    data: Dict[str, Any],
    now: float,
) -> Tuple[Dict[str, Any], bool]:
    kept: Dict[str, Any] = {}
    changed = False
    for rid, rec in data.items():
        if not isinstance(rec, dict):
            changed = True
            continue
        pid = int(rec.get("pid") or 0)
        created = float(rec.get("created_at") or 0.0)
        ttl = float(rec.get("ttl_sec") or RESERVATION_TTL_DEFAULT_SEC)
        if (now - created) > ttl:
            changed = True
            continue
        if pid > 0 and not _pid_is_alive(pid):
            changed = True
            continue
        kept[rid] = rec
    return kept, changed


def _active_reserved_by_alias_unlocked(accounts_root: Path, now: float) -> Dict[str, float]:
    p = _reservations_path(accounts_root)
    raw = _read_json(p, {})
    if not isinstance(raw, dict):
        raw = {}
    kept, changed = _prune_reservations_unlocked(raw, now)
    if changed:
        _atomic_write_json(p, kept)
    totals: Dict[str, float] = {}
    for rec in kept.values():
        alias = str(rec.get("alias") or "")
        cost = float(rec.get("cost") or 0.0)
        if alias and _is_finite_number(cost) and cost > 0:
            totals[alias] = totals.get(alias, 0.0) + cost
    return totals


def _create_reservation_unlocked(
    accounts_root: Path,
    *,
    alias: str,
    cost: float,
    pid: Optional[int] = None,
    ttl_sec: float = RESERVATION_TTL_DEFAULT_SEC,
    now: Optional[float] = None,
) -> str:
    t_now = time.time() if now is None else float(now)
    p = _reservations_path(accounts_root)
    raw = _read_json(p, {})
    if not isinstance(raw, dict):
        raw = {}
    kept, _ = _prune_reservations_unlocked(raw, t_now)
    rid = f"res_{uuid.uuid4().hex[:12]}"
    kept[rid] = {
        "alias": alias,
        "cost": float(cost),
        "pid": int(os.getpid() if pid is None else pid),
        "created_at": t_now,
        "ttl_sec": float(ttl_sec),
    }
    _atomic_write_json(p, kept)
    return rid


def release_reservation(accounts_root: Path, reservation_id: Optional[str]) -> bool:
    if not reservation_id:
        return False
    with pool_lock(accounts_root):
        p = _reservations_path(accounts_root)
        raw = _read_json(p, {})
        if isinstance(raw, dict) and reservation_id in raw:
            del raw[reservation_id]
            _atomic_write_json(p, raw)
            return True
    return False


# ─── Thread Affinity Store (locked, no silent overwrite, R1-10) ─────────────

def remember_thread_account(
    thread_id: str,
    alias: str,
    codex_home: str,
    email: Optional[str] = None,
    accounts_root: Optional[Path] = None,
    *,
    workspace: Optional[str] = None,
    allow_reassign: bool = False,
) -> None:
    root = accounts_root or get_accounts_root()
    path = get_state_dir(root) / "thread_accounts.json"
    canon_home = canonical_workspace(codex_home)
    canon_ws = canonical_workspace(workspace) if workspace else None
    with threads_lock(root):
        data = _read_json(path, {})
        if not isinstance(data, dict):
            data = {}
        existing = data.get(thread_id)
        if isinstance(existing, dict) and not allow_reassign:
            old_alias = existing.get("alias")
            old_home = existing.get("codex_home")
            if (old_alias and old_alias != alias) or (
                old_home and canonical_workspace(old_home) != canon_home
            ):
                raise RoutingError(
                    f"Refusing silent thread affinity overwrite for {thread_id}: "
                    f"existing=({old_alias}, {old_home}) vs new=({alias}, {codex_home})"
                )
        data[thread_id] = {
            "alias": alias,
            "codex_home": codex_home,
            "email": email,
            "workspace": canon_ws,
            "updated_at": time.time(),
        }
        if len(data) > 2000:
            ordered = sorted(data.items(), key=lambda kv: kv[1].get("updated_at", 0.0), reverse=True)[:2000]
            data = dict(ordered)
        _atomic_write_json(path, data)


def lookup_thread_account(
    thread_id: str,
    accounts_root: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    root = accounts_root or get_accounts_root()
    with threads_lock(root):
        data = _read_json(get_state_dir(root) / "thread_accounts.json", {})
    if isinstance(data, dict):
        entry = data.get(thread_id)
        if isinstance(entry, dict) and entry.get("codex_home"):
            return entry
    return None


def lookup_last_thread_for_workspace(
    cwd: str | Path,
    accounts_root: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Resolve `resume --last` ONLY if a single unambiguous owning home exists for this workspace."""
    root = accounts_root or get_accounts_root()
    canon_cwd = canonical_workspace(cwd)
    with threads_lock(root):
        data = _read_json(get_state_dir(root) / "thread_accounts.json", {})
    if not isinstance(data, dict):
        return None
    matches: List[Dict[str, Any]] = []
    for tid, entry in data.items():
        if not isinstance(entry, dict) or not entry.get("codex_home"):
            continue
        ws = entry.get("workspace")
        if ws and canonical_workspace(ws) == canon_cwd:
            rec = dict(entry)
            rec["thread_id"] = tid
            matches.append(rec)
    if not matches:
        return None
    matches.sort(key=lambda r: float(r.get("updated_at") or 0.0), reverse=True)
    # Require unambiguous latest owner (no tied timestamps with different aliases)
    top_ts = float(matches[0].get("updated_at") or 0.0)
    top_aliases = {m.get("alias") for m in matches if abs(float(m.get("updated_at") or 0.0) - top_ts) < 1e-6}
    if len(top_aliases) != 1:
        return None
    return matches[0]


# ─── Workspace-Scoped Loop Authorization Registry & Epoch (R1-03, R1-17) ────

def _loop_contexts_path(accounts_root: Path) -> Path:
    return get_state_dir(accounts_root) / "loop_contexts.json"


def _load_loop_contexts_unlocked(accounts_root: Path) -> Dict[str, Any]:
    raw = _read_json(_loop_contexts_path(accounts_root), {})
    if isinstance(raw, dict) and isinstance(raw.get("workspaces"), dict):
        return {"epoch": int(raw.get("epoch") or 0), "workspaces": dict(raw["workspaces"])}
    return {"epoch": 0, "workspaces": {}}


def write_active_loop_context(
    context: Dict[str, Any],
    accounts_root: Optional[Path] = None,
) -> Path:
    """Persist workspace-scoped loop context with monotonic auth_epoch under pool.lock."""
    root = accounts_root or get_accounts_root()
    raw_ws = context.get("wsl_project_root") or context.get("project_root")
    if not raw_ws:
        raise ValueError("loop context requires project_root or wsl_project_root")
    canon_ws = canonical_workspace(raw_ws)
    status = str(context.get("status") or "")
    routing_mode = str(context.get("routing_mode") or "auto")
    authorized = (status in ("active", "running")) and (routing_mode != "off")

    with pool_lock(root):
        doc = _load_loop_contexts_unlocked(root)
        new_epoch = int(doc.get("epoch") or 0) + 1
        doc["epoch"] = new_epoch
        entry = dict(context)
        entry["project_root"] = canon_ws
        entry["wsl_project_root"] = canon_ws
        entry["auth_epoch"] = new_epoch
        entry["authorized"] = authorized
        entry["updated_at"] = time.time()
        doc["workspaces"][canon_ws] = entry
        p = _loop_contexts_path(root)
        _atomic_write_json(p, doc)
        # Keep legacy single-file pointer synced ONLY as read-only status summary (never used for auth!)
        _atomic_write_json(
            get_state_dir(root) / "active_loop_context.json",
            {
                "schema_note": "Informational mirror only; authorization is workspace-scoped in loop_contexts.json",
                "latest_workspace": canon_ws,
                "status": status,
                "authorized": authorized,
                "auth_epoch": new_epoch,
                "updated_at": entry["updated_at"],
            },
        )
    return p


def revoke_loop_context(
    project_root: str | Path,
    accounts_root: Optional[Path] = None,
    *,
    reason: str = "revoked",
) -> int:
    """Revoke workspace authorization atomically under pool.lock and return new epoch."""
    root = accounts_root or get_accounts_root()
    canon_ws = canonical_workspace(project_root)
    with pool_lock(root):
        doc = _load_loop_contexts_unlocked(root)
        new_epoch = int(doc.get("epoch") or 0) + 1
        doc["epoch"] = new_epoch
        existing = doc["workspaces"].get(canon_ws) or {}
        existing = dict(existing)
        existing["project_root"] = canon_ws
        existing["wsl_project_root"] = canon_ws
        existing["authorized"] = False
        existing["status"] = reason
        existing["routing_mode"] = "off"
        existing["auth_epoch"] = new_epoch
        existing["updated_at"] = time.time()
        doc["workspaces"][canon_ws] = existing
        _atomic_write_json(_loop_contexts_path(root), doc)
        return new_epoch


def _has_closer_project_boundary(ancestor: Path, child: Path) -> bool:
    """Return True if an intermediate directory between child and ancestor has its own .git or workflow/."""
    cur = child
    while cur != ancestor and cur != cur.parent:
        if (cur / ".git").exists() or (cur / "workflow").is_dir():
            return True
        cur = cur.parent
    return False


def _match_workspace_context_unlocked(
    doc: Dict[str, Any],
    cwd: str | Path,
    *,
    max_age_hours: float = 12.0,
    now: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    t_now = time.time() if now is None else float(now)
    canon_cwd = canonical_workspace(cwd)
    cwd_path = Path(canon_cwd)
    workspaces: Dict[str, Any] = doc.get("workspaces") or {}

    # Find longest matching canonical workspace root (exact match wins over parent!)
    matched_key: Optional[str] = None
    matched_entry: Optional[Dict[str, Any]] = None
    for ws_key, entry in workspaces.items():
        if not isinstance(entry, dict):
            continue
        canon_ws = canonical_workspace(ws_key)
        try:
            common = os.path.commonpath([canon_cwd, canon_ws])
        except ValueError:
            continue
        if common != canon_ws:
            continue
        if matched_key is None or len(canon_ws) > len(matched_key):
            matched_key = canon_ws
            matched_entry = entry

    if matched_key is None or matched_entry is None:
        return None
    # Prevent unrelated nested subproject from inheriting parent workspace's authorization (R1-03)
    if matched_key != canon_cwd and _has_closer_project_boundary(Path(matched_key), cwd_path):
        return None
    if not matched_entry.get("authorized"):
        return None
    if matched_entry.get("status") not in ("active", "running"):
        return None
    updated = float(matched_entry.get("updated_at") or 0.0)
    if (t_now - updated) > max_age_hours * 3600.0:
        return None
    return matched_entry


def read_active_loop_context(
    accounts_root: Optional[Path] = None,
    *,
    cwd: Optional[str | Path] = None,
    max_age_hours: float = 12.0,
    now: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """Read workspace-matched loop context strictly scoped to `cwd` (never leaks across projects)."""
    root = accounts_root or get_accounts_root()
    target_cwd = cwd if cwd is not None else os.getcwd()
    with pool_lock(root):
        doc = _load_loop_contexts_unlocked(root)
        return _match_workspace_context_unlocked(doc, target_cwd, max_age_hours=max_age_hours, now=now)


def _verify_auth_epoch_unlocked(
    accounts_root: Path,
    *,
    workspace_cwd: Optional[str | Path],
    expected_auth_epoch: Optional[int],
    now: float,
) -> Tuple[bool, str]:
    if workspace_cwd is None and expected_auth_epoch is None:
        return True, "no_workspace_epoch_bound"
    if workspace_cwd is None:
        return False, "missing workspace_cwd for bound auth_epoch"
    doc = _load_loop_contexts_unlocked(accounts_root)
    entry = _match_workspace_context_unlocked(doc, workspace_cwd, now=now)
    if entry is None:
        return False, f"workspace authorization missing or revoked for {workspace_cwd}"
    if expected_auth_epoch is not None and int(entry.get("auth_epoch") or -1) != int(expected_auth_epoch):
        return (
            False,
            f"auth_epoch mismatch (expected={expected_auth_epoch}, current={entry.get('auth_epoch')})",
        )
    policy = BackupAutoRedeemPolicy.from_dict(entry.get("backup_auto_redeem"))
    if not policy.enabled:
        return False, "backup_auto_redeem disabled in current workspace context"
    return True, "authorized"


# ─── Crash-Safe Consume Transaction State Machine & Audit (R1-01/06/16/17) ──

def _audit_log_path(accounts_root: Path) -> Path:
    return get_state_dir(accounts_root) / "auto_redeem_audit.jsonl"


def _consume_tx_path(accounts_root: Path) -> Path:
    return get_state_dir(accounts_root) / "consume_tx.json"


def _load_consume_tx_unlocked(accounts_root: Path) -> List[Dict[str, Any]]:
    raw = _read_json(_consume_tx_path(accounts_root), [])
    return list(raw) if isinstance(raw, list) else []


def _save_consume_tx_unlocked(accounts_root: Path, txs: List[Dict[str, Any]]) -> None:
    _atomic_write_json(_consume_tx_path(accounts_root), txs[-200:])


def record_auto_redeem_audit(
    record: Dict[str, Any],
    accounts_root: Optional[Path] = None,
) -> Path:
    root = accounts_root or get_accounts_root()
    p = _audit_log_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    entry = dict(record)
    entry.setdefault("timestamp", time.time())
    entry.setdefault("timestamp_local", time.strftime("%Y-%m-%dT%H:%M:%S%z"))
    with open(p, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    return p


def load_recent_auto_redeems(
    accounts_root: Optional[Path] = None,
    *,
    now: Optional[float] = None,
    within_hours: float = 24.0,
) -> List[Dict[str, Any]]:
    root = accounts_root or get_accounts_root()
    p = _audit_log_path(root)
    if not p.is_file():
        return []
    t_now = time.time() if now is None else float(now)
    cutoff = t_now - within_hours * 3600.0
    out: List[Dict[str, Any]] = []
    try:
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict) and float(rec.get("timestamp") or 0.0) >= cutoff:
                out.append(rec)
    except OSError:
        return []
    return out


def list_pending_unknown_transactions(accounts_root: Optional[Path] = None) -> List[Dict[str, Any]]:
    root = accounts_root or get_accounts_root()
    with pool_lock(root):
        txs = _load_consume_tx_unlocked(root)
    return [tx for tx in txs if tx.get("state") in ("SENT", "UNKNOWN")]


def _reconcile_prepared_txs_unlocked(accounts_root: Path, txs: List[Dict[str, Any]]) -> bool:
    """Any PREPARED tx from a dead PID never reached RPC send -> mark ABORTED_BEFORE_SEND."""
    changed = False
    for tx in txs:
        if tx.get("state") == "PREPARED":
            pid = int(tx.get("pid") or 0)
            if pid != os.getpid() and not _pid_is_alive(pid):
                tx["state"] = "FAILED"
                tx["stage"] = "aborted_before_send"
                tx["updated_at"] = time.time()
                changed = True
    return changed


def _classify_consume_rpc_outcome(
    resps: Dict[int, Dict[str, Any]],
) -> Tuple[str, bool, str]:
    """Classify app-server consume RPC into (tx_state, ok, detail).

    tx_state in {'CONFIRMED', 'FAILED', 'UNKNOWN'}.
    NEVER treats empty `{}` or init failure as success (R1-06).
    """
    init_resp = resps.get(1)
    if not isinstance(init_resp, dict) or "error" in init_resp or "result" not in init_resp:
        return "FAILED", False, f"initialize failed before consume send: {init_resp}"

    consume_resp = resps.get(2)
    if not isinstance(consume_resp, dict) or not consume_resp:
        return "UNKNOWN", False, "empty or missing consume response after send"

    if "error" in consume_resp:
        err = consume_resp["error"]
        err_str = str(err).lower()
        if (isinstance(err, dict) and err.get("timeout")) or "timeout" in err_str:
            return "UNKNOWN", False, f"consume RPC timeout (outcome unknown): {err}"
        # Explicit non-timeout JSON-RPC error
        code = err.get("code") if isinstance(err, dict) else None
        if isinstance(code, int) and code in (-32600, -32601, -32602):
            return "FAILED", False, f"consume RPC rejected client error: {err}"
        return "UNKNOWN", False, f"consume RPC ambiguous error: {err}"

    res = consume_resp.get("result")
    if not isinstance(res, dict):
        return "UNKNOWN", False, f"consume response missing result object: {consume_resp}"

    outcome = res.get("outcome")
    if outcome in ("reset", "alreadyRedeemed"):
        return "CONFIRMED", True, f"consume confirmed (outcome={outcome})"
    if outcome in ("nothingToReset", "noCredit"):
        return "FAILED", False, f"consume declined by server (outcome={outcome})"
    return "UNKNOWN", False, f"unrecognized consume outcome={outcome!r}"


# ─── Guarded Backup Auto-Redeem Evaluator (R1-02, R1-07) ────────────────────

def _available_vouchers(snap: AccountSnapshot, now: float) -> List[ResetCredit]:
    avail = [
        c
        for c in snap.reset_credits
        if c.status == "available" and (c.expires_at is None or c.expires_at > now)
    ]
    avail.sort(key=lambda c: (c.expires_at is None, c.expires_at or 0))
    return avail


def evaluate_backup_auto_redeem(
    snapshots: Sequence[AccountSnapshot],
    *,
    policy: BackupAutoRedeemPolicy,
    expected_demand_windows: float,
    now: Optional[float] = None,
    recent_audits: Optional[Sequence[Dict[str, Any]]] = None,
    pending_txs: Optional[Sequence[Dict[str, Any]]] = None,
    accounts_root: Optional[Path] = None,
    credits_guard_pct: float = CREDITS_GUARD_USED_PCT,
) -> Tuple[Optional[AutoRedeemDecision], str]:
    """Evaluate strictly guarded unattended backup auto-redeem (Trigger A & Trigger B independent).

    Shared safety gate (MUST hold for both Trigger A and Trigger B):
      - policy.enabled is True
      - All numeric guard inputs & expected_demand_windows are finite (rejects NaN/Inf)
      - No SENT/UNKNOWN consume transaction is pending
      - expected_demand_windows >= policy.min_expected_demand_windows
      - Candidate snapshot has error=None, finite primary_used_pct >= policy.min_used_pct_for_redeem,
        explicit known future primary_resets_at >= policy.min_candidate_natural_reset_hours away,
        an available unexpired voucher, and is outside cooldown_hours.

    Trigger A (ALL_ACCOUNTS_EXHAUSTED_BACKUP):
      - Requires COMPLETE pool evidence (every discovered snapshot succeeded with valid future reset)
      - ALL accounts exhausted free included quota (used >= 97% or ordinary_usage_allowed=False)
      - Earliest natural reset across ALL accounts >= policy.min_all_natural_reset_hours

    Trigger B (IMMINENT_VOUCHER_DEATH_RESCUE):
      - Evaluated independently if Trigger A did not qualify (A's failure never suppresses B)
      - Candidate passes Shared Safety Gate and earliest voucher expires in (0, rescue_imminent_voucher_hours].
    """
    t_now = time.time() if now is None else float(now)
    if not policy.enabled:
        return None, "backup_auto_redeem disabled"

    # Reject NaN / Inf in demand or policy thresholds (R1-02)
    guard_vals = [
        expected_demand_windows,
        policy.min_all_natural_reset_hours,
        policy.min_candidate_natural_reset_hours,
        policy.min_expected_demand_windows,
        policy.min_used_pct_for_redeem,
        policy.rescue_imminent_voucher_hours,
        policy.cooldown_hours,
        credits_guard_pct,
    ]
    if not all(_is_finite_number(v) for v in guard_vals):
        return None, "non-finite guard parameter or demand rejected"

    if float(expected_demand_windows) < float(policy.min_expected_demand_windows):
        return (
            None,
            f"expected demand {expected_demand_windows:.2f}w < threshold {policy.min_expected_demand_windows:.2f}w",
        )

    if not snapshots:
        return None, "no account snapshots"

    # Freeze automatic redemption if ANY SENT/UNKNOWN consume tx exists (R1-16)
    tx_list = list(pending_txs) if pending_txs is not None else (
        list_pending_unknown_transactions(accounts_root) if accounts_root else []
    )
    if any(tx.get("state") in ("SENT", "UNKNOWN") for tx in tx_list):
        return None, "frozen_pending_unknown_tx: unresolved consume transaction requires reconciliation"

    audits = (
        list(recent_audits)
        if recent_audits is not None
        else (
            load_recent_auto_redeems(accounts_root, now=t_now, within_hours=max(policy.cooldown_hours, 1.0))
            if accounts_root
            else []
        )
    )
    cooldown_cut = t_now - policy.cooldown_hours * 3600.0
    cooled_aliases = {
        str(a.get("alias"))
        for a in audits
        if (
            a.get("tx_state") == "CONFIRMED"
            or (a.get("ok") and not a.get("dry_run") and a.get("tx_state") != "FAILED")
        )
        and float(a.get("timestamp") or 0.0) >= cooldown_cut
    }

    def _valid_future_reset_hours(snap: AccountSnapshot) -> Optional[float]:
        if snap.primary_resets_at is None or not _is_finite_number(snap.primary_resets_at):
            return None
        diff_hrs = (float(snap.primary_resets_at) - t_now) / 3600.0
        return diff_hrs if diff_hrs > 0.0 else None

    def _has_free_quota(snap: AccountSnapshot) -> bool:
        if snap.ordinary_usage_allowed is False:
            return False
        if snap.primary_used_pct is None or not _is_finite_number(snap.primary_used_pct):
            return False
        if float(snap.primary_used_pct) >= credits_guard_pct:
            return False
        if snap.secondary_used_pct is not None and _is_finite_number(snap.secondary_used_pct):
            if float(snap.secondary_used_pct) >= credits_guard_pct:
                return False
        return True

    # Shared candidate eligibility check
    def _eligible_candidate_info(snap: AccountSnapshot) -> Optional[Tuple[float, float, ResetCredit]]:
        if snap.error is not None:
            return None
        if snap.alias in cooled_aliases:
            return None
        if snap.primary_used_pct is None or not _is_finite_number(snap.primary_used_pct):
            return None
        used = float(snap.primary_used_pct)
        if used < policy.min_used_pct_for_redeem:
            return None
        cand_reset_hrs = _valid_future_reset_hours(snap)
        if cand_reset_hrs is None or cand_reset_hrs < policy.min_candidate_natural_reset_hours:
            return None
        avail = _available_vouchers(snap, t_now)
        if not avail:
            return None
        return used, cand_reset_hrs, avail[0]

    # ── Trigger A: ALL_ACCOUNTS_EXHAUSTED_BACKUP (requires COMPLETE pool evidence, R1-02)
    pool_complete = all(
        s.error is None
        and s.primary_used_pct is not None
        and _is_finite_number(s.primary_used_pct)
        and _valid_future_reset_hours(s) is not None
        for s in snapshots
    )
    a_note = "pool evidence incomplete for Trigger A"
    min_all_reset_hrs = float("inf")
    if pool_complete:
        reset_hours_all = [_valid_future_reset_hours(s) for s in snapshots]
        min_all_reset_hrs = min(h for h in reset_hours_all if h is not None)
        all_exhausted = not any(_has_free_quota(s) for s in snapshots)
        if not all_exhausted:
            a_note = "free quota still available on at least one account"
        elif min_all_reset_hrs < policy.min_all_natural_reset_hours:
            a_note = (
                f"all accounts exhausted, but earliest natural reset is only "
                f"{min_all_reset_hrs:.1f}h away (< {policy.min_all_natural_reset_hours:.1f}h)"
            )
        else:
            candidates_a: List[Tuple[Tuple[Any, ...], AutoRedeemDecision]] = []
            for s in snapshots:
                info = _eligible_candidate_info(s)
                if info is None:
                    continue
                used, cand_reset_hrs, v0 = info
                exp_key = float(v0.expires_at) if v0.expires_at is not None else 1e18
                dec = AutoRedeemDecision(
                    trigger="ALL_ACCOUNTS_EXHAUSTED_BACKUP",
                    alias=s.alias,
                    email=s.email,
                    voucher=v0,
                    used_pct=used,
                    candidate_reset_hours=cand_reset_hrs,
                    min_all_reset_hours=min_all_reset_hrs,
                    expected_demand_windows=float(expected_demand_windows),
                    reason=(
                        f"all {len(snapshots)} accounts exhausted free quota; earliest natural reset in "
                        f"{min_all_reset_hrs:.1f}h ({cand_reset_hrs:.1f}h for {s.alias}); "
                        f"expected demand={expected_demand_windows:.2f}w; "
                        f"auto-redeeming {s.alias} ({used:.0f}% used) voucher expiring {fmt_ts(v0.expires_at)}"
                    ),
                )
                candidates_a.append(((exp_key, -cand_reset_hrs, -used, s.alias), dec))
            if candidates_a:
                candidates_a.sort(key=lambda item: item[0])
                return candidates_a[0][1], "triggered_all_exhausted_backup"
            a_note = "all accounts exhausted, but no candidate passed reset/cooldown/voucher guards"

    # ── Trigger B: IMMINENT_VOUCHER_DEATH_RESCUE (evaluated independently of A, R1-07)
    if policy.rescue_imminent_voucher_hours > 0.0:
        valid_resets = [h for h in (_valid_future_reset_hours(s) for s in snapshots) if h is not None]
        min_known_reset = min(valid_resets) if valid_resets else 0.0
        candidates_b: List[Tuple[Tuple[Any, ...], AutoRedeemDecision]] = []
        for s in snapshots:
            info = _eligible_candidate_info(s)
            if info is None:
                continue
            used, cand_reset_hrs, v0 = info
            if v0.expires_at is None:
                continue
            hrs_to_exp = (float(v0.expires_at) - t_now) / 3600.0
            if not (0.0 < hrs_to_exp <= policy.rescue_imminent_voucher_hours):
                continue
            dec = AutoRedeemDecision(
                trigger="IMMINENT_VOUCHER_DEATH_RESCUE",
                alias=s.alias,
                email=s.email,
                voucher=v0,
                used_pct=used,
                candidate_reset_hours=cand_reset_hrs,
                min_all_reset_hours=min_known_reset,
                expected_demand_windows=float(expected_demand_windows),
                reason=(
                    f"{s.alias} is {used:.0f}% used with voucher expiring in {hrs_to_exp:.2f}h "
                    f"(natural reset {cand_reset_hrs:.1f}h away, upcoming demand={expected_demand_windows:.2f}w)"
                ),
            )
            candidates_b.append(((hrs_to_exp, -used, -cand_reset_hrs, s.alias), dec))
        if candidates_b:
            candidates_b.sort(key=lambda item: item[0])
            return candidates_b[0][1], "triggered_imminent_voucher_rescue"

    return None, a_note


# ─── Online Optimization Algorithm (Bucket-EDF + Strict Wave-SRPT, R1-13) ───

def score_accounts(
    snapshots: Sequence[AccountSnapshot],
    *,
    now: Optional[float] = None,
    job_size: str = "medium",
    credits_guard_pct: float = CREDITS_GUARD_USED_PCT,
    wave_tie_hours: float = WAVE_TIE_HOURS,
    voucher_horizon_days: float = VOUCHER_HORIZON_DAYS,
    reserved_by_alias: Optional[Dict[str, float]] = None,
) -> List[ScoredAccount]:
    """Score and rank accounts using Bucket-EDF + Strict Lexicographic Wave-SRPT + Voucher Chain."""
    t_now = time.time() if now is None else float(now)
    job_cost = JOB_SIZE_COSTS.get(job_size, JOB_SIZE_COSTS["medium"])
    tau_floor_days = TAU_FLOOR_HOURS / 24.0
    reserved_map = reserved_by_alias or {}

    prelim: List[Dict[str, Any]] = []
    for snap in snapshots:
        alerts: List[str] = []
        if snap.error or snap.primary_used_pct is None or not _is_finite_number(snap.primary_used_pct):
            prelim.append({
                "snap": snap,
                "tier": 4,
                "tier_label": "UNAVAILABLE",
                "r_eff": 0.0,
                "used_pct": 100.0,
                "reserved_pct": 0.0,
                "is_cold": False,
                "bucket_type": "UNAVAILABLE",
                "d0": None,
                "t_reset": None,
                "rho_nat": 0.0,
                "rho_voucher": 0.0,
                "rho_post_reset": 0.0,
                "avail_vouchers": [],
                "alerts": [f"PROBE_ERROR: {snap.error or 'missing rate limits'}"],
            })
            continue

        res_frac = max(0.0, float(reserved_map.get(snap.alias, 0.0)))
        res_pct = res_frac * 100.0
        raw_used_p = max(0.0, min(100.0, float(snap.primary_used_pct)))
        eff_used_p = min(100.0, raw_used_p + res_pct)
        r_p = max(0.0, 1.0 - eff_used_p / 100.0)

        if snap.secondary_used_pct is not None and _is_finite_number(snap.secondary_used_pct):
            eff_used_s = min(100.0, max(0.0, float(snap.secondary_used_pct)) + res_pct)
            r_s = max(0.0, 1.0 - eff_used_s / 100.0)
            r_eff = min(r_p, r_s)
            effective_used_max = max(eff_used_p, eff_used_s)
        else:
            r_eff = r_p
            effective_used_max = eff_used_p

        window_sec = float((snap.primary_window_mins or 10080) * 60)
        is_cold = (raw_used_p <= 0.0 and res_pct <= 0.0) and (
            snap.primary_resets_at is None or snap.primary_resets_at <= t_now
        )
        t_reset = (
            float(snap.primary_resets_at)
            if (snap.primary_resets_at is not None and snap.primary_resets_at > t_now)
            else (t_now + window_sec)
        )

        avail_v = _available_vouchers(snap, t_now)
        next_v_exp = float(avail_v[0].expires_at) if (avail_v and avail_v[0].expires_at) else None

        if avail_v:
            v0 = avail_v[0]
            hrs_v0 = ((v0.expires_at - t_now) / 3600.0) if v0.expires_at else 1e9
            if raw_used_p >= VOUCHER_FULL_ALERT_PCT:
                alerts.append(
                    f"REDEEM_NOW_FULL: {raw_used_p:.0f}% used, voucher expires {fmt_ts(v0.expires_at)} ({fmt_delta((v0.expires_at - t_now) if v0.expires_at else None)})"
                )
            elif hrs_v0 <= VOUCHER_SOON_ALERT_HOURS and raw_used_p >= 50.0:
                alerts.append(
                    f"REDEEM_SOON_EXPIRING: {raw_used_p:.0f}% used, voucher expires in {fmt_delta(v0.expires_at - t_now)}"
                )
            elif hrs_v0 <= VOUCHER_DRAIN_URGENT_HOURS:
                alerts.append(
                    f"DRAIN_URGENT_VOUCHER: {len([c for c in avail_v if c.expires_at and (c.expires_at - t_now) <= 96*3600])} voucher(s) expiring within 4d (earliest {fmt_ts(v0.expires_at)})"
                )

        ordinary_ok = snap.ordinary_usage_allowed is not False
        has_credits = snap.credits_unlimited or ((snap.credits_balance or 0.0) > 0.0)
        if ordinary_ok and effective_used_max < credits_guard_pct and (r_eff + 1e-9) >= job_cost:
            tier = 1
            tier_label = "OPTIMAL_FREE"
        elif ordinary_ok and effective_used_max < credits_guard_pct and r_eff > 0.01:
            tier = 2
            tier_label = "TIGHT_FREE_FINISH"
        elif has_credits:
            tier = 3
            tier_label = "CREDITS_FALLBACK"
            if avail_v:
                alerts.append("FREE_EXHAUSTED_REDEEM_VOUCHER_BEFORE_CREDITS")
        else:
            tier = 4
            tier_label = "UNAVAILABLE"

        if tier in (1, 2):
            if next_v_exp is not None and next_v_exp < t_reset:
                d0 = next_v_exp
                bucket_type = "VOUCHER_UNLOCK"
            else:
                d0 = t_reset
                bucket_type = "NATURAL_EXPIRY"
        elif tier == 3:
            d0 = next_v_exp or t_reset
            bucket_type = "CREDITS_ONLY"
        else:
            d0 = None
            bucket_type = "UNAVAILABLE"

        dt_reset_days = max((t_reset - t_now) / 86400.0, tau_floor_days)
        rho_nat = r_eff / dt_reset_days

        rho_voucher = 0.0
        for m_idx, v in enumerate(avail_v, start=1):
            if v.expires_at is None:
                continue
            dt_v_days = (v.expires_at - t_now) / 86400.0
            if dt_v_days <= voucher_horizon_days:
                rho_m = (r_eff + (m_idx - 1)) / max(dt_v_days, tau_floor_days)
                if rho_m > rho_voucher:
                    rho_voucher = rho_m

        if snap.secondary_used_pct is not None and snap.secondary_resets_at and snap.secondary_resets_at > t_now:
            r_s_raw = max(0.0, 1.0 - float(snap.secondary_used_pct) / 100.0)
            dt_s_days = max((snap.secondary_resets_at - t_now) / 86400.0, tau_floor_days)
            rho_nat = max(rho_nat, 0.5 * (r_s_raw / dt_s_days))

        rho_post_reset = 0.0
        if bucket_type == "VOUCHER_UNLOCK" and t_reset > t_now:
            rho_post_reset = (r_eff + 1.0) / dt_reset_days

        prelim.append({
            "snap": snap,
            "tier": tier,
            "tier_label": tier_label,
            "r_eff": r_eff,
            "used_pct": raw_used_p,
            "eff_used_pct": eff_used_p,
            "reserved_pct": res_pct,
            "is_cold": is_cold,
            "bucket_type": bucket_type,
            "d0": d0,
            "t_reset": t_reset,
            "rho_nat": rho_nat,
            "rho_voucher": rho_voucher,
            "rho_post_reset": rho_post_reset,
            "avail_vouchers": avail_v,
            "alerts": alerts,
        })

    free_items = [p for p in prelim if p["tier"] in (1, 2) and p["d0"] is not None]
    min_d0 = min((p["d0"] for p in free_items), default=None)
    has_active_expiring = any(
        (not p["is_cold"]) and (p["rho_nat"] >= 0.05 or p["rho_voucher"] > 0.0)
        for p in free_items
    )

    scored: List[ScoredAccount] = []
    for p in prelim:
        snap = p["snap"]
        tier = p["tier"]
        d0 = p["d0"]
        bucket_type = p["bucket_type"]

        if tier in (1, 2) and min_d0 is not None and d0 is not None:
            wave_idx = int(max(0.0, d0 - min_d0) // (wave_tie_hours * 3600.0))
            cold_defer = 1 if (p["is_cold"] and has_active_expiring) else 0
            base_urgency = max(p["rho_nat"], VOUCHER_URGENCY_WEIGHT * p["rho_voucher"])

            if bucket_type == "VOUCHER_UNLOCK":
                # Strict lexicographic SRPT tuple (R1-13):
                # 1. Smallest remaining gap to full usage (highest effective used%)
                # 2. Highest post-voucher reset compression
                # 3. Highest chained voucher urgency
                # 4. Earlier effective deadline, earlier natural reset, alias
                gap_key = round(p["r_eff"], 6)
                display_score = (
                    (100.0 if tier == 1 else 50.0)
                    - wave_idx * 20.0
                    - cold_defer * 30.0
                    + (1.0 - gap_key) * 10.0
                    + base_urgency
                )
                reason = (
                    f"wave {wave_idx} VOUCHER_UNLOCK ({fmt_ts(d0)}), "
                    f"sunk={p['used_pct']:.0f}% (rem {p['r_eff']*100:.0f}% to unlock 100% reset), "
                    f"chain={p['rho_voucher']*100:.1f}%/d, reset={fmt_ts(p['t_reset'])}"
                )
                sort_key: Tuple[Any, ...] = (
                    tier,
                    cold_defer,
                    wave_idx,
                    0,
                    gap_key,
                    -round(p["rho_post_reset"], 6),
                    -round(p["rho_voucher"], 6),
                    d0,
                    p["t_reset"],
                    snap.alias,
                )
            else:
                display_score = (
                    (100.0 if tier == 1 else 50.0)
                    - wave_idx * 20.0
                    - cold_defer * 30.0
                    + p["rho_nat"] * 10.0
                )
                reason = (
                    f"wave {wave_idx} NATURAL_EXPIRY ({fmt_ts(d0)}), "
                    f"burn_rate={p['rho_nat']*100:.1f}%/d (rem {p['r_eff']*100:.0f}%)"
                )
                sort_key = (
                    tier,
                    cold_defer,
                    wave_idx,
                    1,
                    -round(p["rho_nat"], 6),
                    -round(p["r_eff"], 6),
                    d0,
                    p["t_reset"],
                    snap.alias,
                )

            if cold_defer:
                reason = f"cold clock deferred while active windows expire; {reason}"
            if p["reserved_pct"] > 0.0:
                reason += f" [reserved={p['reserved_pct']:.0f}%]"
        elif tier == 3:
            wave_idx = 99
            bal = snap.credits_balance or 0.0
            display_score = -100.0 + (1000.0 if snap.credits_unlimited else math.log1p(max(0.0, bal)))
            reason = (
                f"free quota exhausted ({p['used_pct']:.0f}% used); "
                + (
                    f"REDEEM voucher first (earliest {fmt_ts(p['avail_vouchers'][0].expires_at)})"
                    if p["avail_vouchers"]
                    else f"credits fallback (balance={bal:.1f})"
                )
            )
            sort_key = (
                tier,
                0 if p["avail_vouchers"] else 1,
                -(1e12 if snap.credits_unlimited else bal),
                snap.alias,
            )
        else:
            wave_idx = 999
            display_score = -999.0
            reason = snap.error or "unavailable"
            sort_key = (tier, snap.alias)

        scored.append(
            ScoredAccount(
                snapshot=snap,
                tier=tier,
                tier_label=p["tier_label"],
                remaining_eff=p["r_eff"],
                is_cold=p["is_cold"],
                bucket_type=bucket_type,
                effective_deadline=d0,
                wave_index=wave_idx,
                rho_natural=p["rho_nat"],
                rho_voucher_chain=p["rho_voucher"],
                score=display_score,
                sort_key=sort_key,
                alerts=p["alerts"],
                reason=reason,
                reserved_pct=p["reserved_pct"],
            )
        )

    scored.sort(key=lambda s: s.sort_key)
    return scored


def pick_best_account(
    snapshots: Sequence[AccountSnapshot],
    *,
    now: Optional[float] = None,
    job_size: str = "medium",
    force_alias: Optional[str] = None,
    reserved_by_alias: Optional[Dict[str, float]] = None,
) -> Tuple[Optional[ScoredAccount], List[ScoredAccount]]:
    ranked = score_accounts(
        snapshots,
        now=now,
        job_size=job_size,
        reserved_by_alias=reserved_by_alias,
    )
    if not ranked:
        return None, []
    if force_alias:
        for s in ranked:
            if s.snapshot.alias == force_alias or s.snapshot.email == force_alias:
                return s, ranked
        raise ValueError(f"Unknown account alias/email: {force_alias}")
    best = ranked[0] if ranked[0].tier < 4 else None
    return best, ranked


# ─── Serialized Transactional Redeem & Admission (R1-01/06/11/16/17) ────────

def _execute_redeem_tx_unlocked(
    root: Path,
    *,
    alias: str,
    home: Path,
    credit_id: Optional[str],
    min_used_pct: float,
    dry_run: bool,
    force: bool,
    source: str,
    trigger: Optional[str] = None,
    workspace_cwd: Optional[str | Path] = None,
    expected_auth_epoch: Optional[int] = None,
    before_hook: Optional[Callable[[], None]] = None,
    policy_check_fn: Optional[Callable[[AccountSnapshot], Tuple[bool, str]]] = None,
) -> Dict[str, Any]:
    """Execute consume transaction while caller holds pool_lock(root)."""
    txs = _load_consume_tx_unlocked(root)
    if _reconcile_prepared_txs_unlocked(root, txs):
        _save_consume_tx_unlocked(root, txs)

    # Automatic consume refuses if ANY SENT/UNKNOWN tx is pending (R1-16)
    if source == "auto" and any(tx.get("state") in ("SENT", "UNKNOWN") for tx in txs):
        return {
            "ok": False,
            "tx_state": "FROZEN",
            "error": "frozen_pending_unknown_tx: unresolved consume tx blocks automatic redemption",
        }

    # Re-verify workspace authorization epoch under pool_lock BEFORE probing/sending (R1-17)
    if source == "auto":
        ok_auth, auth_msg = _verify_auth_epoch_unlocked(
            root,
            workspace_cwd=workspace_cwd,
            expected_auth_epoch=expected_auth_epoch,
            now=time.time(),
        )
        if not ok_auth:
            return {
                "ok": False,
                "tx_state": "ABORTED_AUTH_REVOKED",
                "error": auth_msg,
            }

    before = probe_account(alias, home)
    if before.error or before.primary_used_pct is None:
        return {"ok": False, "tx_state": "FAILED", "error": before.error or "missing rate limits"}

    now = time.time()
    avail = _available_vouchers(before, now)
    if not avail:
        return {"ok": False, "tx_state": "FAILED", "error": f"{alias} has no available reset credits"}

    target = avail[0]
    if credit_id:
        matches = [c for c in avail if c.id == credit_id]
        if not matches:
            return {
                "ok": False,
                "tx_state": "FAILED",
                "error": f"credit_id '{credit_id}' not found among available credits",
            }
        target = matches[0]

    used_pct = float(before.primary_used_pct)
    if used_pct < min_used_pct and not force:
        return {
            "ok": False,
            "tx_state": "FAILED",
            "error": (
                f"Refusing to redeem while usedPercent is {used_pct:.0f}% "
                f"(< required floor {min_used_pct:.0f}%). Target voucher expires {fmt_ts(target.expires_at)}."
            ),
            "before": before.to_dict(),
            "target_voucher": target.to_dict(),
        }

    if policy_check_fn is not None:
        ok_pol, pol_msg = policy_check_fn(before)
        if not ok_pol:
            return {"ok": False, "tx_state": "FAILED", "error": pol_msg}

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "tx_state": "DRY_RUN",
            "alias": alias,
            "email": before.email,
            "used_pct": used_pct,
            "resets_at_str": fmt_ts(before.primary_resets_at),
            "target_voucher": target.to_dict(),
            "target_expires_str": fmt_ts(target.expires_at),
        }

    # Test hook (for deterministic barrier injection between decision and send, R1-17)
    if before_hook is not None:
        before_hook()

    # Final TOCTOU auth re-check right before committing SENT (R1-17)
    if source == "auto":
        ok_auth, auth_msg = _verify_auth_epoch_unlocked(
            root,
            workspace_cwd=workspace_cwd,
            expected_auth_epoch=expected_auth_epoch,
            now=time.time(),
        )
        if not ok_auth:
            return {
                "ok": False,
                "tx_state": "ABORTED_AUTH_REVOKED",
                "error": auth_msg,
            }

    idem = str(uuid.uuid4())
    tx_id = f"tx_{uuid.uuid4().hex[:12]}"
    tx_rec: Dict[str, Any] = {
        "tx_id": tx_id,
        "idempotency_key": idem,
        "state": "PREPARED",
        "source": source,
        "trigger": trigger,
        "alias": alias,
        "email": before.email,
        "voucher_id": target.id,
        "voucher_expires_at": target.expires_at,
        "before_used_pct": used_pct,
        "before_resets_at": before.primary_resets_at,
        "auth_epoch": expected_auth_epoch,
        "pid": os.getpid(),
        "created_at": time.time(),
        "updated_at": time.time(),
    }
    txs.append(tx_rec)
    _save_consume_tx_unlocked(root, txs)

    # Persist SENT with fsync BEFORE calling consume RPC (R1-16)
    tx_rec["state"] = "SENT"
    tx_rec["sent_at"] = time.time()
    tx_rec["updated_at"] = time.time()
    _save_consume_tx_unlocked(root, txs)

    stderr_tail = ""
    try:
        resps, stderr_tail = _app_server_rpc(
            home,
            [
                (
                    "account/rateLimitResetCredit/consume",
                    {"creditId": target.id, "idempotencyKey": idem},
                ),
                ("account/rateLimits/read", {"excludeResetCreditDetails": False}),
            ],
        )
        tx_state, ok, detail = _classify_consume_rpc_outcome(resps)
    except Exception as exc:
        resps = {}
        tx_state, ok, detail = "UNKNOWN", False, f"exception during consume RPC: {exc}"

    tx_rec["state"] = tx_state
    tx_rec["detail"] = detail
    tx_rec["updated_at"] = time.time()
    _save_consume_tx_unlocked(root, txs)

    if tx_state == "CONFIRMED":
        invalidate_cache(root, alias)

    after = probe_account(alias, home) if tx_state == "CONFIRMED" else None
    result = {
        "ok": ok,
        "tx_id": tx_id,
        "tx_state": tx_state,
        "detail": detail,
        "source": source,
        "trigger": trigger,
        "alias": alias,
        "email": before.email,
        "idempotency_key": idem,
        "target_voucher": target.to_dict(),
        "consume_response": resps.get(2),
        "before_used_pct": before.primary_used_pct,
        "before_resets_at": fmt_ts(before.primary_resets_at),
        "after_used_pct": after.primary_used_pct if after else None,
        "after_resets_at": fmt_ts(after.primary_resets_at) if after else None,
        "stderr_tail": stderr_tail,
    }
    record_auto_redeem_audit(result, accounts_root=root)
    return result


def redeem_voucher(
    alias: str,
    *,
    accounts_root: Optional[Path] = None,
    credit_id: Optional[str] = None,
    dry_run: bool = False,
    force: bool = False,
) -> Dict[str, Any]:
    """Manually redeem a reset voucher (serialized under pool.lock with auto-redeem, R1-01)."""
    root = accounts_root or get_accounts_root()
    discovered = dict(discover_accounts(root))
    if alias not in discovered:
        raise ValueError(f"Unknown account alias '{alias}'. Available: {sorted(discovered)}")
    home = discovered[alias]
    with pool_lock(root):
        return _execute_redeem_tx_unlocked(
            root,
            alias=alias,
            home=home,
            credit_id=credit_id,
            min_used_pct=50.0,
            dry_run=dry_run,
            force=force,
            source="manual",
        )


def pick_with_backup_auto_redeem(
    accounts_root: Optional[Path] = None,
    *,
    job_size: str = "medium",
    force_alias: Optional[str] = None,
    use_cache: bool = True,
    backup_policy: Optional[BackupAutoRedeemPolicy] = None,
    expected_demand_windows: float = 0.0,
    dry_run_backup: bool = False,
    reserve: bool = False,
    workspace_cwd: Optional[str | Path] = None,
    expected_auth_epoch: Optional[int] = None,
    before_consume_hook: Optional[Callable[[], None]] = None,
) -> Tuple[Optional[ScoredAccount], List[ScoredAccount], Optional[Dict[str, Any]], Optional[str]]:
    """Pick optimal account with serialized backup auto-redeem & optional quota reservation.

    Returns (best, ranked, auto_redeem_event, reservation_id).
    """
    root = accounts_root or get_accounts_root()
    snaps = probe_all_accounts(root, use_cache=use_cache)
    if not snaps:
        return None, [], None, None

    auto_redeem_event: Optional[Dict[str, Any]] = None

    # Serialize backup auto-redeem evaluation + commit AND quota reservation under pool.lock!
    # Lock order: pool.lock -> cache.lock (inside probe_all_accounts / invalidate_cache)
    with pool_lock(root):
        if backup_policy and backup_policy.enabled and not force_alias:
            txs = _load_consume_tx_unlocked(root)
            if _reconcile_prepared_txs_unlocked(root, txs):
                _save_consume_tx_unlocked(root, txs)
            pending = [tx for tx in txs if tx.get("state") in ("SENT", "UNKNOWN")]
            now = time.time()
            decision, _ = evaluate_backup_auto_redeem(
                snaps,
                policy=backup_policy,
                expected_demand_windows=expected_demand_windows,
                now=now,
                pending_txs=pending,
                accounts_root=root,
            )
            if decision is not None:
                # Re-probe fresh under pool_lock before spending any voucher (R1-01)
                if use_cache and not dry_run_backup:
                    snaps = probe_all_accounts(root, use_cache=False)
                    now = time.time()
                    decision, _ = evaluate_backup_auto_redeem(
                        snaps,
                        policy=backup_policy,
                        expected_demand_windows=expected_demand_windows,
                        now=now,
                        pending_txs=pending,
                        accounts_root=root,
                    )
            if decision is not None:
                discovered = dict(discover_accounts(root))
                home = discovered.get(decision.alias)
                if home is not None:
                    if dry_run_backup:
                        auto_redeem_event = {
                            "ok": True,
                            "dry_run": True,
                            "tx_state": "DRY_RUN",
                            "decision": decision.to_dict(),
                        }
                    else:
                        def _auto_candidate_recheck(fresh_snap: AccountSnapshot) -> Tuple[bool, str]:
                            # Re-verify ALL candidate auto-redeem guards on fresh_snap (R1-01)
                            dec2, note2 = evaluate_backup_auto_redeem(
                                [fresh_snap if s.alias == fresh_snap.alias else s for s in snaps],
                                policy=backup_policy,
                                expected_demand_windows=expected_demand_windows,
                                now=time.time(),
                                pending_txs=pending,
                                accounts_root=root,
                            )
                            if dec2 is None or dec2.alias != decision.alias:
                                return False, f"fresh recheck invalidated auto-redeem: {note2}"
                            return True, "ok"

                        res = _execute_redeem_tx_unlocked(
                            root,
                            alias=decision.alias,
                            home=home,
                            credit_id=decision.voucher.id,
                            min_used_pct=backup_policy.min_used_pct_for_redeem,
                            dry_run=False,
                            force=False,
                            source="auto",
                            trigger=decision.trigger,
                            workspace_cwd=workspace_cwd,
                            expected_auth_epoch=expected_auth_epoch,
                            before_hook=before_consume_hook,
                            policy_check_fn=_auto_candidate_recheck,
                        )
                        auto_redeem_event = {
                            "ok": bool(res.get("ok")),
                            "dry_run": False,
                            "tx_state": res.get("tx_state"),
                            "alias": decision.alias,
                            "decision": decision.to_dict(),
                            "redeem_result": res,
                        }
                        if res.get("ok"):
                            snaps = probe_all_accounts(root, use_cache=False)

        now = time.time()
        reserved_map = _active_reserved_by_alias_unlocked(root, now)
        best, ranked = pick_best_account(
            snaps,
            now=now,
            job_size=job_size,
            force_alias=force_alias,
            reserved_by_alias=reserved_map,
        )
        reservation_id: Optional[str] = None
        if reserve and best is not None and best.tier in (1, 2):
            job_cost = JOB_SIZE_COSTS.get(job_size, JOB_SIZE_COSTS["medium"])
            reservation_id = _create_reservation_unlocked(
                root,
                alias=best.snapshot.alias,
                cost=job_cost,
                now=now,
            )

    return best, ranked, auto_redeem_event, reservation_id


# ─── Multi-Day Global MILP Planner (Dual-Window + Ordinary Eligibility, R1-14)

def plan_schedule(
    snapshots: Sequence[AccountSnapshot],
    *,
    now: Optional[float] = None,
    daily_load: float = 0.8,
    horizon_days: int = 7,
    slot_hours: int = 6,
) -> Dict[str, Any]:
    """Solve exact discrete-time MILP with ordinary eligibility and dual-window constraints."""
    t_now = time.time() if now is None else float(now)
    valid = [
        s
        for s in snapshots
        if s.error is None and s.primary_used_pct is not None and _is_finite_number(s.primary_used_pct)
    ]
    if not valid:
        return {"error": "no valid accounts to plan"}

    try:
        import numpy as np
        from scipy.optimize import Bounds, LinearConstraint, milp
    except ImportError:
        return {"error": "scipy/numpy not available for MILP planning"}

    n_acc = len(valid)
    slot_sec = float(slot_hours * 3600)
    n_slots = int(math.ceil((horizon_days * 24.0) / slot_hours))
    t_end = t_now + n_slots * slot_sec
    demand_per_slot = daily_load * (slot_hours / 24.0)

    acc_vouchers: List[List[ResetCredit]] = [_available_vouchers(s, t_now) for s in valid]
    has_secondary: List[bool] = [
        s.secondary_used_pct is not None and _is_finite_number(s.secondary_used_pct)
        for s in valid
    ]

    idx_x_pre: Dict[Tuple[int, int], int] = {}
    idx_x_post: Dict[Tuple[int, int], int] = {}
    idx_u: Dict[Tuple[int, int], int] = {}
    idx_u2: Dict[Tuple[int, int], int] = {}
    idx_y: Dict[Tuple[int, int, int], int] = {}
    idx_ovf: Dict[int, int] = {}

    n_vars = 0
    for i in range(n_acc):
        for s in range(n_slots):
            idx_x_pre[(i, s)] = n_vars; n_vars += 1
            idx_x_post[(i, s)] = n_vars; n_vars += 1
            idx_u[(i, s)] = n_vars; n_vars += 1
            if has_secondary[i]:
                idx_u2[(i, s)] = n_vars; n_vars += 1
    for i in range(n_acc):
        for m, v in enumerate(acc_vouchers[i]):
            for s in range(n_slots):
                slot_start = t_now + s * slot_sec
                if v.expires_at is None or slot_start < v.expires_at:
                    idx_y[(i, m, s)] = n_vars; n_vars += 1
    for s in range(n_slots):
        idx_ovf[s] = n_vars; n_vars += 1

    nat_reset_slots: List[set[int]] = [set() for _ in range(n_acc)]
    sec_reset_slots: List[set[int]] = [set() for _ in range(n_acc)]
    for i, snap in enumerate(valid):
        win_sec = float((snap.primary_window_mins or 10080) * 60)
        if snap.primary_resets_at and snap.primary_resets_at > t_now:
            t_r = float(snap.primary_resets_at)
            while t_r <= t_end:
                slot_idx = int((t_r - t_now) // slot_sec)
                if 0 <= slot_idx < n_slots:
                    nat_reset_slots[i].add(slot_idx)
                t_r += win_sec
        if has_secondary[i]:
            sec_win_sec = float((snap.secondary_window_mins or 300) * 60)
            if snap.secondary_resets_at and snap.secondary_resets_at > t_now:
                t_r2 = float(snap.secondary_resets_at)
                while t_r2 <= t_end:
                    slot_idx = int((t_r2 - t_now) // slot_sec)
                    if 0 <= slot_idx < n_slots:
                        sec_reset_slots[i].add(slot_idx)
                    t_r2 += sec_win_sec

    c = np.zeros(n_vars, dtype=float)
    lb = np.zeros(n_vars, dtype=float)
    ub = np.ones(n_vars, dtype=float)
    integrality = np.zeros(n_vars, dtype=int)

    for s in range(n_slots):
        c[idx_ovf[s]] = 1000.0
        ub[idx_ovf[s]] = max(demand_per_slot * 2.0, 1.0)

    for (i, m, s), var_i in idx_y.items():
        integrality[var_i] = 1
        v = acc_vouchers[i][m]
        expires_in_horizon = v.expires_at is not None and v.expires_at <= t_end
        base_cost = 0.02 if expires_in_horizon else 0.85
        c[var_i] = base_cost + 1e-4 * (n_slots - s) / max(1, n_slots)

    for i in range(n_acc):
        c[idx_u[(i, n_slots - 1)]] = 0.25
        for s in range(n_slots):
            c[idx_x_pre[(i, s)]] = 1e-4 * i
            c[idx_x_post[(i, s)]] = 1e-4 * i + 1e-5

    rows_A: List[Dict[int, float]] = []
    rows_lb: List[float] = []
    rows_ub: List[float] = []

    def add_row(terms: Dict[int, float], lo: float, hi: float) -> None:
        rows_A.append(terms)
        rows_lb.append(lo)
        rows_ub.append(hi)

    for s in range(n_slots):
        terms: Dict[int, float] = {idx_ovf[s]: 1.0}
        for i in range(n_acc):
            terms[idx_x_pre[(i, s)]] = 1.0
            terms[idx_x_post[(i, s)]] = 1.0
        add_row(terms, demand_per_slot, demand_per_slot)

    for i in range(n_acc):
        for m in range(len(acc_vouchers[i])):
            v_vars = [idx_y[(i, m, s)] for s in range(n_slots) if (i, m, s) in idx_y]
            if v_vars:
                add_row({v_i: 1.0 for v_i in v_vars}, 0.0, 1.0)

    for i, snap in enumerate(valid):
        # Conservative ordinary_usage_allowed=False handling (R1-14):
        # No pre-reset free allocation allowed while ordinary usage is blocked!
        ordinary_blocked = snap.ordinary_usage_allowed is False
        u0 = 1.0 if ordinary_blocked else max(0.0, min(1.0, float(snap.primary_used_pct or 0.0) / 100.0))
        u2_0 = (
            1.0
            if ordinary_blocked
            else max(0.0, min(1.0, float(snap.secondary_used_pct or 0.0) / 100.0))
        ) if has_secondary[i] else 0.0

        for s in range(n_slots):
            is_nat = s in nat_reset_slots[i]
            is_sec_nat = s in sec_reset_slots[i]
            y_in_slot = [idx_y[(i, m, s)] for m in range(len(acc_vouchers[i])) if (i, m, s) in idx_y]
            if y_in_slot:
                add_row({yv: 1.0 for yv in y_in_slot}, 0.0, 1.0)

            # Primary window pre-reset capacity
            if s == 0:
                add_row({idx_x_pre[(i, s)]: 1.0}, 0.0, max(0.0, 1.0 - u0))
            else:
                add_row({idx_u[(i, s - 1)]: 1.0, idx_x_pre[(i, s)]: 1.0}, -np.inf, 1.0)

            # Secondary window pre-reset capacity (R1-14)
            if has_secondary[i]:
                if s == 0:
                    add_row({idx_x_pre[(i, s)]: 1.0}, 0.0, max(0.0, 1.0 - u2_0))
                else:
                    add_row({idx_u2[(i, s - 1)]: 1.0, idx_x_pre[(i, s)]: 1.0}, -np.inf, 1.0)

            # Post-reset usage allowed only when primary or secondary reset or voucher occurs
            if not (is_nat or is_sec_nat):
                post_terms: Dict[int, float] = {idx_x_post[(i, s)]: 1.0}
                for yv in y_in_slot:
                    post_terms[yv] = -1.0
                add_row(post_terms, -np.inf, 0.0)

            # Primary state transition
            add_row({idx_u[(i, s)]: 1.0, idx_x_post[(i, s)]: -1.0}, 0.0, np.inf)
            if not is_nat:
                trans: Dict[int, float] = {
                    idx_u[(i, s)]: 1.0,
                    idx_x_pre[(i, s)]: -1.0,
                    idx_x_post[(i, s)]: -1.0,
                }
                for yv in y_in_slot:
                    trans[yv] = 1.0
                if s == 0:
                    add_row(trans, u0, np.inf)
                else:
                    trans[idx_u[(i, s - 1)]] = -1.0
                    add_row(trans, 0.0, np.inf)

            # Secondary state transition (R1-14)
            if has_secondary[i]:
                add_row({idx_u2[(i, s)]: 1.0, idx_x_post[(i, s)]: -1.0}, 0.0, np.inf)
                if not is_sec_nat:
                    trans2: Dict[int, float] = {
                        idx_u2[(i, s)]: 1.0,
                        idx_x_pre[(i, s)]: -1.0,
                        idx_x_post[(i, s)]: -1.0,
                    }
                    for yv in y_in_slot:
                        trans2[yv] = 1.0
                    if s == 0:
                        add_row(trans2, u2_0, np.inf)
                    else:
                        trans2[idx_u2[(i, s - 1)]] = -1.0
                        add_row(trans2, 0.0, np.inf)

    A = np.zeros((len(rows_A), n_vars), dtype=float)
    for r_idx, terms in enumerate(rows_A):
        for col, val in terms.items():
            A[r_idx, col] = val

    res = milp(
        c=c,
        integrality=integrality,
        bounds=Bounds(lb, ub),
        constraints=LinearConstraint(A, rows_lb, rows_ub),
    )
    if not res.success or res.x is None:
        return {"error": f"MILP failed: {res.message}"}

    sol = res.x
    total_demand = demand_per_slot * n_slots
    total_overflow = float(sum(sol[idx_ovf[s]] for s in range(n_slots)))
    total_free_served = total_demand - total_overflow

    day_rows: List[Dict[str, Any]] = []
    redemptions: List[Dict[str, Any]] = []
    slots_per_day = max(1, int(round(24.0 / slot_hours)))

    for day in range(horizon_days):
        s_start = day * slots_per_day
        s_end = min(n_slots, (day + 1) * slots_per_day)
        if s_start >= n_slots:
            break
        day_ts = t_now + s_start * slot_sec
        per_acc: Dict[str, float] = {}
        day_ovf = 0.0
        for s in range(s_start, s_end):
            day_ovf += float(sol[idx_ovf[s]])
            for i, snap in enumerate(valid):
                used_slot = float(sol[idx_x_pre[(i, s)]] + sol[idx_x_post[(i, s)]])
                per_acc[snap.alias] = per_acc.get(snap.alias, 0.0) + used_slot
                for m, v in enumerate(acc_vouchers[i]):
                    if (i, m, s) in idx_y and sol[idx_y[(i, m, s)]] > 0.5:
                        pre_u = (
                            max(0.0, min(1.0, float(snap.primary_used_pct or 0.0) / 100.0))
                            if s == 0
                            else float(sol[idx_u[(i, s - 1)]])
                        ) + float(sol[idx_x_pre[(i, s)]])
                        redemptions.append({
                            "time_str": fmt_ts(t_now + s * slot_sec),
                            "alias": snap.alias,
                            "email": snap.email,
                            "voucher_id": v.id,
                            "voucher_expires_str": fmt_ts(v.expires_at),
                            "used_pct_at_redeem": round(min(100.0, pre_u * 100.0), 1),
                        })
        day_rows.append({
            "day": day + 1,
            "date": dt.datetime.fromtimestamp(day_ts, tz=local_tz()).strftime("%m-%d"),
            "allocation_pct": {k: round(v * 100.0, 1) for k, v in per_acc.items()},
            "credits_overflow_pct": round(day_ovf * 100.0, 1),
        })

    expiring_in_horizon = sum(
        1
        for i in range(n_acc)
        for v in acc_vouchers[i]
        if v.expires_at is not None and v.expires_at <= t_end
    )
    rescued_expiring = sum(
        1
        for i in range(n_acc)
        for m, v in enumerate(acc_vouchers[i])
        if v.expires_at is not None
        and v.expires_at <= t_end
        and any(sol[idx_y[(i, m, s)]] > 0.5 for s in range(n_slots) if (i, m, s) in idx_y)
    )

    return {
        "horizon_days": horizon_days,
        "daily_load_windows": daily_load,
        "total_demand_pct": round(total_demand * 100.0, 1),
        "free_served_pct": round(total_free_served * 100.0, 1),
        "credits_overflow_pct": round(total_overflow * 100.0, 1),
        "vouchers_expiring_in_horizon": expiring_in_horizon,
        "vouchers_rescued_in_plan": rescued_expiring,
        "planned_redemptions": redemptions,
        "daily_schedule": day_rows,
    }


# ─── Non-Secret Config Sync ──────────────────────────────────────────────────

def sanitize_config_toml(raw_text: str) -> str:
    kept: List[str] = [
        "# Synced non-secret base config for isolated CODEX_HOME (auto-generated).",
        "# Original ~/.codex/config.toml is never modified.",
    ]
    for line in raw_text.splitlines():
        if SENSITIVE_CONFIG_RE.match(line):
            continue
        kept.append(line)
    return "\n".join(kept).rstrip() + "\n"


def sync_configs(
    *,
    accounts_root: Optional[Path] = None,
    source_config: Optional[Path] = None,
    force: bool = False,
) -> Dict[str, Any]:
    root = accounts_root or get_accounts_root()
    src = source_config or (Path.home() / ".codex" / "config.toml")
    if not src.is_file():
        return {"ok": False, "error": f"source config not found: {src}"}

    sanitized = sanitize_config_toml(src.read_text(encoding="utf-8", errors="replace"))
    updated: List[str] = []
    skipped: List[str] = []
    for alias, home in discover_accounts(root):
        dst = home / "config.toml"
        if dst.exists() and not force:
            skipped.append(alias)
            continue
        dst.write_text(sanitized, encoding="utf-8")
        updated.append(alias)
    return {"ok": True, "source": str(src), "updated": updated, "skipped": skipped}


# ─── CLI Rendering & Entrypoints ────────────────────────────────────────────

def _print_status_table(ranked: Sequence[ScoredAccount], job_size: str, now: float) -> None:
    print(f"Codex Multi-Account Quota & Voucher Optimizer  [job_size={job_size}, now={fmt_ts(now)}]")
    print("-" * 116)
    print(
        f"{'#':<2} {'Alias':<15} {'Email':<22} {'Used':>5} {'Rem':>5} "
        f"{'NatReset':<11} {'Vch':>3} {'NextVchExp':<12} {'Credits':>9} {'Status':<17}"
    )
    print("-" * 116)
    for idx, s in enumerate(ranked, start=1):
        snap = s.snapshot
        avail = _available_vouchers(snap, now)
        v_exp = fmt_ts(avail[0].expires_at) if avail else "-"
        used_s = f"{snap.primary_used_pct:.0f}%" if snap.primary_used_pct is not None else "ERR"
        rem_s = f"{s.remaining_eff * 100:.0f}%" if snap.primary_used_pct is not None else "-"
        cred_s = f"{snap.credits_balance:,.0f}" if snap.credits_balance is not None else "-"
        marker = "*" if idx == 1 and s.tier < 4 else " "
        print(
            f"{idx}{marker} {snap.alias:<15} {(snap.email or '-'):<22} {used_s:>5} {rem_s:>5} "
            f"{fmt_ts(snap.primary_resets_at):<11} {len(avail):>3} {v_exp:<12} {cred_s:>9} {s.tier_label:<17}"
        )
    print("-" * 116)
    if ranked and ranked[0].tier < 4:
        top = ranked[0]
        print(f"RECOMMENDED: {top.snapshot.alias} ({top.snapshot.email}) -> {top.reason}")
    else:
        print("RECOMMENDED: NONE (all accounts unavailable)")

    all_alerts = [(s.snapshot.alias, a) for s in ranked for a in s.alerts]
    if all_alerts:
        print("\nADVISORY ALERTS (manual voucher redemption only):")
        for alias, msg in all_alerts:
            print(f"  [{alias}] {msg}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Codex multi-account quota & voucher optimizer")
    parser.add_argument("--accounts-root", default=None, help="Isolated accounts root (default ~/.codex-accounts)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_status = sub.add_parser("status", help="Show live quota, reset times, vouchers, and ranked recommendation")
    p_status.add_argument("--size", choices=list(JOB_SIZE_COSTS), default="medium")
    p_status.add_argument("--fresh", action="store_true", help="Bypass 60s local cache")
    p_status.add_argument("--json", action="store_true", dest="as_json")

    p_pick = sub.add_parser("pick", help="Pick the single best account for the next job")
    p_pick.add_argument("--size", choices=list(JOB_SIZE_COSTS), default="medium")
    p_pick.add_argument("--account", default=None, help="Optional explicit alias/email override")
    p_pick.add_argument("--fresh", action="store_true")
    p_pick.add_argument("--backup-auto-redeem", action="store_true")
    p_pick.add_argument("--dry-run-backup", action="store_true")
    p_pick.add_argument("--expected-demand", type=float, default=0.5)
    p_pick.add_argument("--min-reset-hours", type=float, default=24.0)
    p_pick.add_argument("--min-candidate-reset-hours", type=float, default=36.0)
    p_pick.add_argument("--rescue-imminent-hours", type=float, default=2.0)
    p_pick.add_argument("--json", action="store_true", dest="as_json")

    p_run = sub.add_parser("run", help="Run codex with optimal CODEX_HOME injected")
    p_run.add_argument("--size", choices=list(JOB_SIZE_COSTS), default=None)
    p_run.add_argument("--account", default=None)
    p_run.add_argument("--fresh", action="store_true")
    p_run.add_argument("--backup-auto-redeem", action="store_true")
    p_run.add_argument("--expected-demand", type=float, default=0.5)
    p_run.add_argument("codex_args", nargs=argparse.REMAINDER)

    p_plan = sub.add_parser("plan", help="Solve multi-day MILP optimal quota & voucher schedule")
    p_plan.add_argument("--daily-load", type=float, default=0.8)
    p_plan.add_argument("--days", type=int, default=7)
    p_plan.add_argument("--slot-hours", type=int, default=6)
    p_plan.add_argument("--fresh", action="store_true")
    p_plan.add_argument("--json", action="store_true", dest="as_json")

    p_redeem = sub.add_parser("redeem", help="Manually redeem earliest available reset voucher on an account")
    p_redeem.add_argument("alias")
    p_redeem.add_argument("--credit-id", default=None)
    p_redeem.add_argument("--dry-run", action="store_true")
    p_redeem.add_argument("--force", action="store_true")

    p_sync = sub.add_parser("sync-config", help="Copy non-secret ~/.codex/config.toml settings into isolated homes")
    p_sync.add_argument("--source", default=None)
    p_sync.add_argument("--force", action="store_true")

    args = parser.parse_args(argv)
    root = get_accounts_root(args.accounts_root)

    if args.cmd == "sync-config":
        res = sync_configs(
            accounts_root=root,
            source_config=Path(args.source) if args.source else None,
            force=args.force,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("ok") else 1

    if args.cmd == "redeem":
        res = redeem_voucher(
            args.alias,
            accounts_root=root,
            credit_id=args.credit_id,
            dry_run=args.dry_run,
            force=args.force,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("ok") else 1

    now = time.time()
    if args.cmd in ("status", "plan"):
        snaps = probe_all_accounts(root, use_cache=not getattr(args, "fresh", False))
        if not snaps:
            print(f"No isolated accounts found under {root}", file=sys.stderr)
            return 2

    if args.cmd == "status":
        with pool_lock(root):
            res_map = _active_reserved_by_alias_unlocked(root, now)
        ranked = score_accounts(snaps, now=now, job_size=args.size, reserved_by_alias=res_map)
        if args.as_json:
            print(json.dumps({"now": now, "job_size": args.size, "accounts": [r.to_dict() for r in ranked]}, indent=2, ensure_ascii=False))
        else:
            _print_status_table(ranked, args.size, now)
        return 0

    if args.cmd == "pick":
        policy = BackupAutoRedeemPolicy(
            enabled=bool(args.backup_auto_redeem),
            min_all_natural_reset_hours=float(args.min_reset_hours),
            min_candidate_natural_reset_hours=float(args.min_candidate_reset_hours),
            rescue_imminent_voucher_hours=float(args.rescue_imminent_hours),
        )
        best, ranked, auto_ev, _ = pick_with_backup_auto_redeem(
            root,
            job_size=args.size,
            force_alias=args.account,
            use_cache=not getattr(args, "fresh", False),
            backup_policy=policy if args.backup_auto_redeem else None,
            expected_demand_windows=float(args.expected_demand),
            dry_run_backup=bool(args.dry_run_backup),
            reserve=False,
        )
        if best is None:
            print("No available account", file=sys.stderr)
            return 1
        if args.as_json:
            print(
                json.dumps(
                    {
                        "selected": best.to_dict(),
                        "ranked": [r.to_dict() for r in ranked],
                        "backup_auto_redeem_event": auto_ev,
                    },
                    indent=2,
                    ensure_ascii=False,
                )
            )
        else:
            if auto_ev:
                print(f"[codex-router][BACKUP_AUTO_REDEEM] {json.dumps(auto_ev, ensure_ascii=False)}", file=sys.stderr)
            print(f"{best.snapshot.alias}\t{best.snapshot.codex_home}\t{best.reason}")
        return 0

    if args.cmd == "plan":
        res = plan_schedule(
            snaps,
            now=now,
            daily_load=args.daily_load,
            horizon_days=args.days,
            slot_hours=args.slot_hours,
        )
        if args.as_json or "error" in res:
            print(json.dumps(res, indent=2, ensure_ascii=False))
            return 0 if "error" not in res else 1
        print(
            f"Global MILP Plan ({res['horizon_days']}d @ {res['daily_load_windows']:.2f} windows/day = "
            f"{res['total_demand_pct']:.0f}% demand)"
        )
        print(
            f"  Free quota served: {res['free_served_pct']:.1f}% | "
            f"Credits overflow: {res['credits_overflow_pct']:.1f}% | "
            f"Expiring vouchers rescued: {res['vouchers_rescued_in_plan']}/{res['vouchers_expiring_in_horizon']}"
        )
        print("\nDaily Allocation (% of 7d window):")
        for row in res["daily_schedule"]:
            alloc_str = ", ".join(f"{k}={v:.0f}%" for k, v in row["allocation_pct"].items() if v > 0.1) or "-"
            ovf_s = f" | OVERFLOW={row['credits_overflow_pct']:.0f}%" if row["credits_overflow_pct"] > 0.1 else ""
            print(f"  Day {row['day']} ({row['date']}): {alloc_str}{ovf_s}")
        if res["planned_redemptions"]:
            print("\nRecommended Manual Voucher Redemptions:")
            for r in res["planned_redemptions"]:
                print(
                    f"  {r['time_str']}  [{r['alias']}] redeem {r['voucher_id']} "
                    f"(expires {r['voucher_expires_str']}, est used={r['used_pct_at_redeem']:.0f}%)"
                )
        return 0

    if args.cmd == "run":
        codex_args = list(args.codex_args)
        if codex_args and codex_args[0] == "--":
            codex_args = codex_args[1:]
        parsed = parse_codex_argv(codex_args)
        if parsed.kind == "passthrough":
            return subprocess.call([resolve_real_codex_bin(), *codex_args])
        job_size = args.size or parsed.job_size
        policy = BackupAutoRedeemPolicy(enabled=bool(args.backup_auto_redeem))
        best, _, auto_ev, res_id = pick_with_backup_auto_redeem(
            root,
            job_size=job_size,
            force_alias=args.account,
            use_cache=not getattr(args, "fresh", False),
            backup_policy=policy if args.backup_auto_redeem else None,
            expected_demand_windows=float(args.expected_demand),
            reserve=True,
        )
        if best is None or not Path(best.snapshot.codex_home).is_dir():
            if res_id:
                release_reservation(root, res_id)
            print("No available Codex account (fail-closed)", file=sys.stderr)
            return 1
        try:
            if auto_ev:
                print(f"[codex-router][BACKUP_AUTO_REDEEM] {json.dumps(auto_ev, ensure_ascii=False)}", file=sys.stderr)
            print(
                f"[codex-router] selected={best.snapshot.alias} ({best.snapshot.email}) | {best.reason}",
                file=sys.stderr,
            )
            for alert in best.alerts:
                print(f"[codex-router][ALERT] {best.snapshot.alias}: {alert}", file=sys.stderr)
            env = os.environ.copy()
            env["CODEX_HOME"] = best.snapshot.codex_home
            return subprocess.call([resolve_real_codex_bin(), *codex_args], env=env)
        finally:
            release_reservation(root, res_id)
            invalidate_cache(root, best.snapshot.alias)

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
