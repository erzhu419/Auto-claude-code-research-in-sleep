#!/usr/bin/env python3
"""Multi-account Codex quota & reset-voucher optimizer and router.

Fully hardened zero-interference design (all R1-01..R1-18 invariants enforced):
  - Isolated CODEX_HOME profiles under ~/.codex-accounts/<alias>/.
  - NEVER writes to ~/.codex/ or %USERPROFILE%\\.codex\\.
  - Strict lock hierarchy using stable dedicated lock files (fcntl.flock):
      pool.lock -> cache.lock -> threads.lock
  - Single-source-of-truth durable transaction journal (`consume_tx.json`):
      PREPARED -> SENT -> CONFIRMED | FAILED | UNKNOWN
    * Fsynced before RPC send.
    * Cooldown derived directly from durable CONFIRMED records in `consume_tx.json`
      (survives crash between CONFIRMED and human audit append).
    * Corrupt/unreadable journal fails closed (freezes consumption).
    * Retention pruning NEVER drops unresolved SENT/UNKNOWN or active-cooldown CONFIRMED rows.
    * Pending SENT/UNKNOWN freezes BOTH automatic AND non-forced manual consumption.
  - Strict workspace-scoped authorization (`loop_contexts.json`) keyed by canonical realpath
    with monotonic `auth_epoch` + `(loop_id, state_version)` monotonicity (prevents stale
    delayed `"running"` publishes from resurrecting revoked authorization). Automatic consume
    ALWAYS requires a bound workspace + epoch (no unbound bypass).
  - Re-probes entire pool inside `pool.lock` before automatic consume and binds exact
    `(alias, trigger, voucher.id, auth_epoch)` across decision and commit.
  - Effective dual-window recovery timing + strict voucher expiry & finiteness checks.
  - Generation-tracked cache (re-probes invalidated aliases before admission) + live-PID-safe
    strict Tier-1 quota reservations (never oversubscribes single tight account; resumes also
    reserve; live PIDs are never dropped by TTL).
  - Strict lexicographic same-wave SRPT; dual-window + ordinary-eligibility + 50% manual
    redemption floor MILP planner.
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
POOL_WILDCARD_KEY = "*"
CACHE_TTL_DEFAULT_SEC = 60.0
# A usage-limit response can precede an updated quota snapshot. Give the
# provider time to converge without treating a transient limit as a week-long ban.
QUOTA_EXHAUSTED_TTL_SEC = 300.0
RESERVATION_TTL_DEFAULT_SEC = 7200.0
CREDITS_GUARD_USED_PCT = 99.0
FREE_SINGLE_FLIGHT_MIN_REMAINING = 0.01  # 1% remaining free-quota floor for single-flight admission
MANUAL_REDEEM_MIN_USED_PCT = 50.0
VOUCHER_FULL_ALERT_PCT = 95.0
VOUCHER_SOON_ALERT_HOURS = 6.0
VOUCHER_DRAIN_URGENT_HOURS = 72.0
WAVE_TIE_HOURS = 12.0
TAU_FLOOR_HOURS = 2.0
VOUCHER_HORIZON_DAYS = 14.0
VOUCHER_URGENCY_WEIGHT = 1.5

JOB_SIZE_COSTS: Dict[str, float] = {
    "micro": 0.005,
    "light": 0.02,
    "medium": 0.06,
    "heavy": 0.15,
}
ACCOUNT_SWITCH_QUIET_WINDOW_DEFAULT_SEC = 180.0  # 3 min zero-Codex quiet gap before rotating away from active account

SENSITIVE_CONFIG_RE = re.compile(
    r"^\s*[A-Za-z0-9_.-]*(?:api_key|token|secret|password|bearer)[A-Za-z0-9_.-]*\s*=",
    re.IGNORECASE,
)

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
    "app", "mcp", "plugin", "update", "sandbox",
    "apply", "archive", "delete", "unarchive", "queue",
    "agents", "exec-server",
    "migrate-rollouts", "migrate-nfs-db",
}
THREAD_BOUND_SUBCOMMANDS = {"resume", "fork"}


class RoutingError(RuntimeError):
    """Fail-closed routing error (must not silently fall back to default ~/.codex)."""


class JournalCorruptionError(RoutingError):
    """Raised when durable consume_tx.json is corrupt/unreadable (fail-closed freeze)."""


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


def _read_auth_account_id(auth_path: Path) -> Optional[str]:
    """Read local ChatGPT account_id from auth.json without any network I/O."""
    try:
        raw = json.loads(auth_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    tokens = raw.get("tokens")
    if isinstance(tokens, dict):
        acct_id = tokens.get("account_id")
        if isinstance(acct_id, str) and acct_id.strip():
            return acct_id.strip()
    return None


def resolve_effective_accounts_root(
    accounts_root: Path,
    *,
    default_root: Optional[Path] = None,
) -> Tuple[Path, bool]:
    """Redirect shadow/subset CODEX_ACCOUNTS_ROOT directories back to the real default pool.

    Prevents scripts from bypassing the operator's global manual_override.json (or AUTO
    pool routing) by constructing a temporary CODEX_ACCOUNTS_ROOT that symlinks or copies
    a single account from ~/.codex-accounts. Pure isolated test pools (e.g. pytest tmp_path
    with synthetic auth files) are untouched.
    """
    real_default = default_root if default_root is not None else (Path.home() / ".codex-accounts")
    if not real_default.is_dir():
        return accounts_root, False
    try:
        canon_root = os.path.realpath(str(accounts_root.expanduser()))
        canon_default = os.path.realpath(str(real_default.expanduser()))
    except OSError:
        return accounts_root, False
    if canon_root == canon_default or not accounts_root.is_dir():
        return accounts_root, False

    discovered = discover_accounts(accounts_root)
    if not discovered:
        return accounts_root, False

    for _, home in discovered:
        try:
            canon_home = os.path.realpath(str(home))
            if os.path.commonpath([canon_home, canon_default]) == canon_default and canon_home != canon_default:
                return real_default, True
        except (OSError, ValueError):
            continue

    shadow_ids = {
        aid for _, home in discovered
        if (aid := _read_auth_account_id(home / "auth.json"))
    }
    if shadow_ids:
        default_ids = {
            aid for _, home in discover_accounts(real_default)
            if (aid := _read_auth_account_id(home / "auth.json"))
        }
        if shadow_ids & default_ids:
            return real_default, True

    return accounts_root, False


def get_state_dir(accounts_root: Path) -> Path:
    return accounts_root / "_router_state"


def _locks_dir(accounts_root: Path) -> Path:
    return get_state_dir(accounts_root) / "locks"


@contextlib.contextmanager
def file_lock(lock_path: Path) -> Iterator[None]:
    """Acquire an exclusive advisory OS lock on a stable lock file (never a replaced JSON inode)."""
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


def contexts_lock(accounts_root: Path) -> contextlib.AbstractContextManager[None]:
    return file_lock(_locks_dir(accounts_root) / "contexts.lock")


def cache_lock(accounts_root: Path) -> contextlib.AbstractContextManager[None]:
    return file_lock(_locks_dir(accounts_root) / "cache.lock")


def threads_lock(accounts_root: Path) -> contextlib.AbstractContextManager[None]:
    return file_lock(_locks_dir(accounts_root) / "threads.lock")


def _is_routed_wrapper_bin(path: Path) -> bool:
    """Return True if path IS or wraps codex_routed_bin.py (prevents self-recursion when wrapping ~/.local/bin/codex)."""
    try:
        real = Path(os.path.realpath(str(path)))
        if real.name == "codex_routed_bin.py":
            return True
        if real.is_file() and real.stat().st_size <= 8192:
            head = real.read_text(encoding="utf-8", errors="ignore")
            if "codex_routed_bin.py" in head:
                return True
    except OSError:
        return False
    return False


def resolve_real_codex_bin() -> str:
    env_bin = os.environ.get("CODEX_REAL_BIN")
    if env_bin and os.path.isfile(env_bin) and not _is_routed_wrapper_bin(Path(env_bin)):
        return env_bin
    local_real = Path.home() / ".local" / "bin" / "codex-real"
    if local_real.is_file() and not _is_routed_wrapper_bin(local_real):
        return str(local_real)
    local_bin = Path.home() / ".local" / "bin" / "codex"
    if local_bin.is_file() and not _is_routed_wrapper_bin(local_bin):
        return str(local_bin)
    found = shutil.which("codex")
    if found and not _is_routed_wrapper_bin(Path(found)):
        return found
    nvm_root = Path.home() / ".nvm" / "versions" / "node"
    if nvm_root.is_dir():
        for cand in sorted(nvm_root.glob("*/bin/codex"), reverse=True):
            if cand.is_file() and not _is_routed_wrapper_bin(cand):
                return str(cand)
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


def _pid_status(pid: int) -> str:
    """Return 'alive', 'dead', or 'unknown' (conservative: 'unknown' is never prematurely pruned)."""
    if pid <= 0:
        return "unknown"
    try:
        os.kill(pid, 0)
        return "alive"
    except ProcessLookupError:
        return "dead"
    except PermissionError:
        return "alive"
    except OSError:
        return "unknown"


def _pid_is_alive(pid: int) -> bool:
    return _pid_status(pid) != "dead"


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
    tier: int
    tier_label: str
    remaining_eff: float
    is_cold: bool
    bucket_type: str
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
    kind: str  # passthrough | exec_new | resume | fork | interactive | app_server | mcp_server | service | unknown_subcmd
    thread_id: Optional[str] = None
    is_last: bool = False
    is_ephemeral: bool = False
    effective_cwd: Optional[str] = None
    reasoning_effort: Optional[str] = None
    job_size: str = "medium"
    subcommand: Optional[str] = None
    model: Optional[str] = None


@dataclasses.dataclass
class BackupAutoRedeemPolicy:
    enabled: bool = False
    min_all_natural_reset_hours: float = 24.0
    min_candidate_natural_reset_hours: float = 36.0
    min_expected_demand_windows: float = 0.25
    min_used_pct_for_redeem: float = 100.0
    rescue_imminent_voucher_hours: float = 120.0
    cooldown_hours: float = 6.0
    last_chance_voucher_minutes: float = 30.0
    last_chance_min_used_pct: float = 50.0
    last_chance_min_natural_reset_hours: float = 12.0

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "BackupAutoRedeemPolicy":
        if not isinstance(data, dict):
            return cls()
        return cls(
            enabled=bool(data.get("enabled", False)),
            min_all_natural_reset_hours=float(data.get("min_all_natural_reset_hours", 24.0)),
            min_candidate_natural_reset_hours=float(data.get("min_candidate_natural_reset_hours", 36.0)),
            min_expected_demand_windows=float(data.get("min_expected_demand_windows", 0.25)),
            min_used_pct_for_redeem=float(data.get("min_used_pct_for_redeem", 100.0)),
            rescue_imminent_voucher_hours=float(data.get("rescue_imminent_voucher_hours", 120.0)),
            cooldown_hours=float(data.get("cooldown_hours", 6.0)),
            last_chance_voucher_minutes=float(data.get("last_chance_voucher_minutes", 30.0)),
            last_chance_min_used_pct=float(data.get("last_chance_min_used_pct", 50.0)),
            last_chance_min_natural_reset_hours=float(data.get("last_chance_min_natural_reset_hours", 12.0)),
        )

    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)


@dataclasses.dataclass
class AutoRedeemDecision:
    trigger: str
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


# ─── Codex CLI Argv Parser (R1-08, R1-09) ───────────────────────────────────

def _extract_effort_from_config_arg(val: str) -> Optional[str]:
    m = re.match(r"^\s*model_reasoning_effort\s*=\s*['\"]?([A-Za-z0-9_-]+)['\"]?\s*$", val)
    return m.group(1).lower() if m else None


def _extract_model_from_config_arg(val: str) -> Optional[str]:
    m = re.match(r"^\s*model\s*=\s*['\"]?([A-Za-z0-9_.:/-]+)['\"]?\s*$", val)
    return m.group(1).strip() if m else None


_PAID_ONLY_MODEL_RE = re.compile(
    r"(?:^|[-_])(?:astra|pro|sol|terra|codex-max)(?:$|[-_0-9])|^gpt-6(?:\.\d+)?(?:$|[-_])",
    re.IGNORECASE,
)


def model_requires_paid_plan(model: Optional[str]) -> bool:
    """Return True when the requested Codex model is unsupported on ChatGPT free accounts."""
    clean = str(model or "").strip()
    if not clean:
        return False
    return bool(_PAID_ONLY_MODEL_RE.search(clean))


def is_plan_compatible_with_model(plan_type: Optional[str], model: Optional[str]) -> bool:
    """Check whether an account's ChatGPT plan_type can serve the requested model.

    Unknown/None plan_type fails open so synthetic profiles or unprobed auth are not
    falsely rejected; explicit ``plan_type == 'free'`` is rejected for paid-only models.
    """
    if not model_requires_paid_plan(model):
        return True
    if not plan_type:
        return True
    return str(plan_type).strip().lower() != "free"


def effort_to_job_size(effort: Optional[str]) -> str:
    if not effort:
        return "medium"
    e = effort.strip().lower()
    if e in ("ultra", "xhigh", "high"):
        return "heavy"
    if e == "low":
        return "light"
    return "medium"


def _parse_thread_bound_tail(
    args: Sequence[str],
    start: int,
    *,
    kind: str,
    effective_cwd: Optional[str],
    effort: Optional[str],
) -> ParsedCodexArgv:
    tid: Optional[str] = None
    is_last = False
    i = start
    while i < len(args):
        tok = args[i]
        if tok in ("-h", "--help"):
            return ParsedCodexArgv(kind="passthrough")
        if tok == "--last":
            is_last = True
            i += 1
            continue
        if tok == "--":
            if i + 1 < len(args) and tid is None and args[i + 1] != "-":
                tid = args[i + 1]
            break
        if tok.startswith("-") and tok != "-":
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
        if tid is None and tok != "-":
            tid = tok
        i += 1
    return ParsedCodexArgv(
        kind=kind,
        thread_id=tid,
        is_last=is_last,
        effective_cwd=effective_cwd,
        reasoning_effort=effort,
        job_size=effort_to_job_size(effort),
        subcommand=kind,
    )


def _classify_server_command(subcmd: str, tail: Sequence[str]) -> str:
    """Separate stdio hosts, other listeners and one-shot requests from management calls."""
    words: List[str] = []
    listen = "stdio://"
    tokens = iter(tail)
    for tok in tokens:
        if tok == "--":
            break
        if tok in ("-h", "--help", "-V", "--version"):
            return "passthrough"
        opt, eq, val = tok.partition("=")
        if opt == "--listen":
            listen = val if eq else next(tokens, "")
        elif opt in GLOBAL_VALUE_OPTS or opt == "--code-mode-host" or opt.startswith("--ws-"):
            if not eq:
                next(tokens, None)
        elif not tok.startswith("-") and len(words) < 2:
            words.append(tok)

    action = words[0] if words else ""
    nested = words[1] if len(words) > 1 else ""
    if action == "help":
        return "passthrough"
    if subcmd == "app-server":
        if action == "daemon":
            return "service" if nested in ("start", "run", "restart") else "passthrough"
        if action.startswith("generate-"):
            return "passthrough"
        return "app_server" if listen == "stdio://" else "service"
    if subcmd == "mcp-server":
        return "mcp_server"
    if subcmd == "remote-control":
        return "service" if action in ("", "start") else "passthrough"
    if subcmd == "debug" and action == "app-server" and nested.startswith("send-message"):
        return "exec_new"
    if subcmd == "cloud" and action == "exec":
        return "exec_new"
    return "passthrough"


def parse_codex_argv(argv: Sequence[str]) -> ParsedCodexArgv:
    """Parse Codex CLI argv cleanly (R1-08): handles global flags, exec help/resume/fork, unknown cmds."""
    args = list(argv)
    if not args:
        return ParsedCodexArgv(kind="interactive")

    effective_cwd: Optional[str] = None
    effort: Optional[str] = None
    model: Optional[str] = None
    i = 0
    subcmd: Optional[str] = None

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
                elif opt_name in ("-m", "--model") and val:
                    model = val.strip()
                elif opt_name in ("-c", "--config") and val:
                    eff = _extract_effort_from_config_arg(val)
                    if eff:
                        effort = eff
                    mdl = _extract_model_from_config_arg(val)
                    if mdl:
                        model = mdl
                i += 1 if has_eq else 2
                continue
            i += 1
            continue
        subcmd = tok
        i += 1
        break

    # A quoted sentence or non-ASCII prompt cannot be a Codex subcommand.
    # For ambiguous single-word ASCII prompts, `codex -- prompt` remains explicit.
    if subcmd is None or not subcmd.isascii() or any(c.isspace() for c in subcmd):
        return ParsedCodexArgv(
            kind="interactive",
            effective_cwd=effective_cwd,
            reasoning_effort=effort,
            job_size=effort_to_job_size(effort),
            model=model,
        )

    if subcmd in PASSTHROUGH_SUBCOMMANDS:
        return ParsedCodexArgv(kind="passthrough", subcommand=subcmd)

    if subcmd in ("app-server", "mcp-server", "remote-control", "cloud", "debug"):
        return ParsedCodexArgv(
            kind=_classify_server_command(subcmd, args[i:]),
            effective_cwd=effective_cwd,
            reasoning_effort=effort,
            job_size=effort_to_job_size(effort),
            subcommand=subcmd,
            model=model,
        )

    if subcmd in THREAD_BOUND_SUBCOMMANDS:
        parsed_tb = _parse_thread_bound_tail(
            args, i, kind=subcmd, effective_cwd=effective_cwd, effort=effort
        )
        if parsed_tb.model is None and model:
            parsed_tb.model = model
        return parsed_tb

    if subcmd in ("exec", "e", "review"):
        if subcmd == "review":
            j = i
            while j < len(args):
                tok = args[j]
                if tok == "--":
                    break
                if tok in ("-h", "--help"):
                    return ParsedCodexArgv(kind="passthrough", subcommand="review")
                if tok.startswith("-") and tok != "-":
                    opt_name = tok.split("=", 1)[0]
                    has_eq = "=" in tok
                    if opt_name in EXEC_VALUE_OPTS:
                        val = tok.split("=", 1)[1] if has_eq else (args[j + 1] if j + 1 < len(args) else "")
                        if opt_name in ("-m", "--model") and val:
                            model = val.strip()
                        elif opt_name in ("-c", "--config") and val:
                            eff = _extract_effort_from_config_arg(val)
                            if eff:
                                effort = eff
                            mdl = _extract_model_from_config_arg(val)
                            if mdl:
                                model = mdl
                        j += 1 if has_eq else 2
                        continue
                j += 1
            return ParsedCodexArgv(
                kind="exec_new",
                effective_cwd=effective_cwd,
                reasoning_effort=effort,
                job_size=effort_to_job_size(effort),
                subcommand="review",
                model=model,
            )
        after_ddash = False
        is_ephemeral = False
        while i < len(args):
            tok = args[i]
            if not after_ddash and tok in ("-h", "--help"):
                return ParsedCodexArgv(kind="passthrough", subcommand="exec_help")
            if not after_ddash and tok == "--ephemeral":
                is_ephemeral = True
                i += 1
                continue
            if not after_ddash and tok == "--":
                after_ddash = True
                i += 1
                continue
            if not after_ddash and tok.startswith("-") and tok != "-":
                opt_name = tok.split("=", 1)[0]
                has_eq = "=" in tok
                if opt_name in EXEC_VALUE_OPTS:
                    val = tok.split("=", 1)[1] if has_eq else (args[i + 1] if i + 1 < len(args) else "")
                    if opt_name in ("-C", "--cd") and val:
                        effective_cwd = val
                    elif opt_name in ("-m", "--model") and val:
                        model = val.strip()
                    elif opt_name in ("-c", "--config") and val:
                        eff = _extract_effort_from_config_arg(val)
                        if eff:
                            effort = eff
                        mdl = _extract_model_from_config_arg(val)
                        if mdl:
                            model = mdl
                    i += 1 if has_eq else 2
                    continue
                i += 1
                continue
            # First positional inside `exec`: check exec subcommands (help / resume / fork) (R1-08)
            if not after_ddash:
                if tok == "help":
                    return ParsedCodexArgv(kind="passthrough", subcommand="exec_help")
                if tok in THREAD_BOUND_SUBCOMMANDS:
                    parsed_tb = _parse_thread_bound_tail(
                        args, i + 1, kind=tok, effective_cwd=effective_cwd, effort=effort
                    )
                    if parsed_tb.model is None and model:
                        parsed_tb.model = model
                    return parsed_tb
            break

        # Scan remaining flags for -C / -m / -c effort / --ephemeral without scanning prompt text
        j = i
        while j < len(args):
            tok = args[j]
            if tok == "--":
                break
            if tok == "--ephemeral":
                is_ephemeral = True
                j += 1
                continue
            if tok.startswith("-") and tok != "-":
                opt_name = tok.split("=", 1)[0]
                has_eq = "=" in tok
                if opt_name in EXEC_VALUE_OPTS:
                    val = tok.split("=", 1)[1] if has_eq else (args[j + 1] if j + 1 < len(args) else "")
                    if opt_name in ("-C", "--cd") and val:
                        effective_cwd = val
                    elif opt_name in ("-m", "--model") and val:
                        model = val.strip()
                    elif opt_name in ("-c", "--config") and val:
                        eff = _extract_effort_from_config_arg(val)
                        if eff:
                            effort = eff
                        mdl = _extract_model_from_config_arg(val)
                        if mdl:
                            model = mdl
                    j += 1 if has_eq else 2
                    continue
            j += 1

        eff_job_size = "micro" if is_ephemeral else effort_to_job_size(effort)
        return ParsedCodexArgv(
            kind="exec_new",
            is_ephemeral=is_ephemeral,
            effective_cwd=effective_cwd,
            reasoning_effort=effort,
            job_size=eff_job_size,
            subcommand="exec",
            model=model,
        )

    # Unrecognized top-level token -> fail-closed unknown_subcmd in routed mode (R1-08)
    return ParsedCodexArgv(
        kind="unknown_subcmd",
        effective_cwd=effective_cwd,
        reasoning_effort=effort,
        job_size=effort_to_job_size(effort),
        subcommand=subcmd,
        model=model,
    )


def infer_job_size_from_codex_args(argv: Sequence[str]) -> str:
    return parse_codex_argv(argv).job_size


# ─── Discovery & Official App-Server Probe (R1-06 consistent handshake) ──────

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


def _is_valid_init_response(init_resp: Any) -> bool:
    """Single shared definition of initialize success used by BOTH sender and classifier (R1-06)."""
    return (
        isinstance(init_resp, dict)
        and "error" not in init_resp
        and isinstance(init_resp.get("result"), dict)
    )


def _app_server_rpc(
    codex_home: Path,
    requests: Sequence[Tuple[str, Dict[str, Any]]],
    timeout: float = 20.0,
) -> Tuple[Dict[int, Dict[str, Any]], str]:
    """Run one short-lived `codex app-server --stdio` session against isolated codex_home.

    Uses unbuffered binary pipes + raw `os.read` + explicit bytearray framing so coalesced
    async server notifications (e.g. `account/rateLimits/updated` arriving in the same pipe
    read as the JSON-RPC response) can NEVER starve `select.select()` behind Python's
    TextIOWrapper/BufferedReader user-space buffer, and drains stderr concurrently so child
    logs can never fill the pipe.
    """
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
            "-c",
            "features.plugins=false",
            "-c",
            "features.remote_plugin=false",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        bufsize=0,
    )
    assert proc.stdin and proc.stdout and proc.stderr
    stdout_fd = proc.stdout.fileno()
    stderr_fd = proc.stderr.fileno()
    stdout_buf = bytearray()
    stderr_buf = bytearray()
    stdout_eof = False
    stderr_eof = False

    def send(msg: Dict[str, Any]) -> None:
        payload = (json.dumps(msg, separators=(",", ":")) + "\n").encode("utf-8")
        proc.stdin.write(payload)
        proc.stdin.flush()

    def _pop_matching(target_id: int) -> Optional[Dict[str, Any]]:
        while True:
            nl = stdout_buf.find(b"\n")
            if nl < 0:
                return None
            raw_line = bytes(stdout_buf[:nl]).strip()
            del stdout_buf[: nl + 1]
            if not raw_line:
                continue
            try:
                obj = json.loads(raw_line.decode("utf-8", errors="replace"))
            except ValueError:
                continue
            if isinstance(obj, dict) and obj.get("id") == target_id:
                return obj

    def wait_id(target_id: int, deadline: float) -> Optional[Dict[str, Any]]:
        nonlocal stdout_eof, stderr_eof
        while True:
            hit = _pop_matching(target_id)
            if hit is not None:
                return hit
            if stdout_eof:
                if stdout_buf:
                    raw_tail = bytes(stdout_buf).strip()
                    stdout_buf.clear()
                    if raw_tail:
                        try:
                            obj = json.loads(raw_tail.decode("utf-8", errors="replace"))
                            if isinstance(obj, dict) and obj.get("id") == target_id:
                                return obj
                        except ValueError:
                            pass
                return None
            now_t = time.time()
            if now_t >= deadline:
                return None
            watch_fds: List[int] = [stdout_fd]
            if not stderr_eof:
                watch_fds.append(stderr_fd)
            rem = max(0.02, deadline - now_t)
            ready, _, _ = select.select(watch_fds, [], [], min(rem, 0.5))
            if not ready:
                if proc.poll() is not None:
                    ready, _, _ = select.select(watch_fds, [], [], 0.0)
                    if not ready:
                        stdout_eof = True
                        continue
            if stderr_fd in ready:
                try:
                    chunk_err = os.read(stderr_fd, 65536)
                except OSError:
                    chunk_err = b""
                if not chunk_err:
                    stderr_eof = True
                else:
                    stderr_buf.extend(chunk_err)
                    if len(stderr_buf) > 16384:
                        del stderr_buf[:-8192]
            if stdout_fd in ready:
                try:
                    chunk_out = os.read(stdout_fd, 65536)
                except OSError:
                    chunk_out = b""
                if not chunk_out:
                    stdout_eof = True
                else:
                    stdout_buf.extend(chunk_out)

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
                    "version": "1.2.0",
                },
                "capabilities": {"experimentalApi": True},
            },
        })
        init_resp = wait_id(1, deadline)
        responses[1] = init_resp or {"error": {"message": "initialize timeout", "timeout": True}}
        # Strict shared handshake gate: NEVER send follow-up RPCs unless initialize returned valid result (R1-06)
        if not _is_valid_init_response(init_resp):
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
        if not stderr_eof:
            try:
                while True:
                    ready_e, _, _ = select.select([stderr_fd], [], [], 0.05)
                    if not ready_e:
                        break
                    chunk_e = os.read(stderr_fd, 65536)
                    if not chunk_e:
                        break
                    stderr_buf.extend(chunk_e)
                    if len(stderr_buf) > 16384:
                        del stderr_buf[:-8192]
            except OSError:
                pass
        for fh in (proc.stdout, proc.stderr):
            try:
                fh.close()
            except OSError:
                pass
        stderr_tail = stderr_buf.decode("utf-8", errors="replace")[-800:].strip()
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
    resps: Dict[int, Dict[str, Any]] = {}
    stderr_tail = ""
    # Read-only idempotent probe: retry once on transient timeout so a brief network blip
    # never falsely marks the #1 account UNAVAILABLE and routes traffic elsewhere.
    for attempt in range(2):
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
        init_ok = _is_valid_init_response(resps.get(1))
        rl_err = (resps.get(3) or {}).get("error") if isinstance(resps.get(3), dict) else None
        is_timeout = (
            (not init_ok and isinstance((resps.get(1) or {}).get("error"), dict) and (resps.get(1) or {})["error"].get("timeout"))
            or (isinstance(rl_err, dict) and rl_err.get("timeout"))
        )
        if not is_timeout or attempt == 1:
            break
        time.sleep(0.3)

    if not _is_valid_init_response(resps.get(1)):
        snap.error = f"initialize error: {resps.get(1)}" + (f" | {stderr_tail}" if stderr_tail else "")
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


# ─── Generation-Tracked Cache & Live-PID-Safe Reservations (R1-11) ──────────

def _load_cache_doc_unlocked(accounts_root: Path) -> Dict[str, Any]:
    raw = _read_json(get_state_dir(accounts_root) / "quota_cache.json", {})
    if isinstance(raw, dict) and "entries" in raw and "generations" in raw:
        return {
            "generations": dict(raw.get("generations") or {}),
            "entries": dict(raw.get("entries") or {}),
        }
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


def _quota_holds_unlocked(root: Path, now: float) -> Dict[str, Dict[str, Any]]:
    """Return valid, unexpired holds. All readers and writers hold pool.lock."""
    raw = _read_json(get_state_dir(root) / "quota_exhausted.json", {})
    if not isinstance(raw, dict):
        return {}
    holds = {}
    for alias, entry in raw.items():
        until = entry.get("until") if isinstance(entry, dict) else None
        if (isinstance(until, (int, float)) and not isinstance(until, bool)
                and now < until <= now + QUOTA_EXHAUSTED_TTL_SEC):
            holds[alias] = entry
    return holds


def _profile_quota_id(home: Path) -> Optional[str]:
    """Check only the profile's account ID when a quota snapshot may be stale."""
    doc = _read_json(home / "auth.json", {})
    tokens = doc.get("tokens") if isinstance(doc, dict) else None
    identity = tokens.get("account_id") if isinstance(tokens, dict) else None
    return identity.strip() if isinstance(identity, str) and identity.strip() else None


def mark_quota_exhausted(root: Path, alias: str, *, reset_at: Optional[float] = None) -> None:
    """Briefly suppress a definitively limited profile across workers and cache refreshes.

    reset_at is Unix time in seconds. A known imminent reset shortens the hold.
    A missing or malformed reset cannot cause an indefinite hold.
    """
    if (not isinstance(alias, str) or not alias.strip() or "\0" in alias
            or alias != Path(alias).name or alias == ".."):
        raise ValueError("Expected one isolated account alias")
    with pool_lock(root):
        now = time.time()
        until = now + QUOTA_EXHAUSTED_TTL_SEC
        if (isinstance(reset_at, (int, float)) and not isinstance(reset_at, bool)
                and 0 < reset_at < until):
            if reset_at <= now:
                return
            until = reset_at
        holds = _quota_holds_unlocked(root, now)
        # Preserve identity across cache invalidation or profile removal.
        cached = load_cache(root).get(alias)
        identity = cached.account_id if cached else None
        if not isinstance(identity, str) or not identity.strip():
            identity = _profile_quota_id(root / alias) or holds.get(alias, {}).get("account_id")
        holds[alias] = {"until": until, "account_id": identity}
        _atomic_write_json(get_state_dir(root) / "quota_exhausted.json", holds)


def is_alias_quota_exhausted(root: Path, alias: str, *, now: Optional[float] = None) -> bool:
    """Return True if alias currently holds an active quota-exhaustion suppression."""
    clean = str(alias or "").strip()
    if not clean:
        return False
    t_now = time.time() if now is None else float(now)
    with pool_lock(root):
        return clean in _quota_holds_unlocked(root, t_now)


def _excluded_quota_aliases_unlocked(
    root: Path, snaps: Sequence[AccountSnapshot], excluded: set[str]
) -> set[str]:
    holds = _quota_holds_unlocked(root, time.time())
    blocked = excluded.union(holds)
    if not blocked:
        return set()

    # One account can have multiple isolated aliases. Compare both observed
    # and current IDs so an out-of-date cache cannot hide a duplicate.
    identities: Dict[str, set[str]] = {}
    for alias, rec in holds.items():
        identity = rec.get("account_id")
        if isinstance(identity, str) and identity.strip():
            identities.setdefault(alias, set()).add(identity.strip())
    for snap in snaps:
        if isinstance(snap.account_id, str) and snap.account_id.strip():
            identities.setdefault(snap.alias, set()).add(snap.account_id.strip())
    for alias, home in discover_accounts(root):
        identity = _profile_quota_id(home)
        if identity:
            identities.setdefault(alias, set()).add(identity)
    rejected_ids = {i for alias in blocked for i in identities.get(alias, ())}
    blocked.update(alias for alias, ids in identities.items() if ids & rejected_ids)
    return blocked


def invalidate_cache(accounts_root: Path, alias: Optional[str] = None) -> None:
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


def is_cached_near_credits_guard(
    accounts_root: Path,
    alias: str,
    *,
    threshold_pct: float = 85.0,
) -> bool:
    """Return True if alias's cached snapshot is in the tail-finish zone (needs fresh post-call probe)."""
    with cache_lock(accounts_root):
        doc = _load_cache_doc_unlocked(accounts_root)
        raw = (doc.get("entries") or {}).get(alias)
    if not isinstance(raw, dict):
        return True
    if raw.get("ordinary_usage_allowed") is False:
        return True
    p_used = raw.get("primary_used_pct")
    if p_used is None or not _is_finite_number(p_used) or float(p_used) >= threshold_pct:
        return True
    s_used = raw.get("secondary_used_pct")
    if s_used is not None and _is_finite_number(s_used) and float(s_used) >= threshold_pct:
        return True
    return False


def _probe_all_with_generations(
    accounts_root: Path,
    *,
    use_cache: bool = True,
    cache_ttl: Optional[float] = None,
    timeout: float = 20.0,
) -> Tuple[List[AccountSnapshot], Dict[str, int]]:
    """Probe pool and return (snapshots, snapshot_generations).

    If any alias was invalidated mid-probe, its generation will differ from current cache gen,
    allowing callers (such as admission) to detect & reject stale snapshots (R1-11).
    """
    ttl = (
        cache_ttl
        if cache_ttl is not None
        else float(os.environ.get("CODEX_ROUTER_CACHE_TTL", str(CACHE_TTL_DEFAULT_SEC)))
    )
    discovered = discover_accounts(accounts_root)
    if not discovered:
        return [], {}

    now = time.time()
    results: Dict[str, AccountSnapshot] = {}
    snap_gens: Dict[str, int] = {}
    to_probe: List[Tuple[str, Path, int]] = []

    with cache_lock(accounts_root):
        doc = _load_cache_doc_unlocked(accounts_root)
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
                snap_gens[alias] = gen_now
            else:
                to_probe.append((alias, path, gen_now))

    if to_probe:
        probed: Dict[str, Tuple[AccountSnapshot, int]] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(to_probe))) as ex:
            futs = {
                ex.submit(probe_account, alias, path, timeout): (alias, gen_before)
                for alias, path, gen_before in to_probe
            }
            for fut in concurrent.futures.as_completed(futs):
                alias, gen_before = futs[fut]
                try:
                    snap = fut.result()
                except Exception as exc:
                    snap = AccountSnapshot(
                        alias=alias,
                        codex_home=str(accounts_root / alias),
                        fetched_at=time.time(),
                        error=str(exc),
                    )
                results[alias] = snap
                snap_gens[alias] = gen_before
                probed[alias] = (snap, gen_before)

        with cache_lock(accounts_root):
            doc = _load_cache_doc_unlocked(accounts_root)
            gens = doc["generations"]
            entries = doc["entries"]
            changed = False
            for alias, (snap, gen_before) in probed.items():
                if snap.error is None and int(gens.get(alias, 0)) == gen_before:
                    entries[alias] = snap.to_dict()
                    changed = True
            if changed:
                _atomic_write_json(get_state_dir(accounts_root) / "quota_cache.json", doc)

    return [results[alias] for alias, _ in discovered], snap_gens


def probe_all_accounts(
    accounts_root: Optional[Path] = None,
    *,
    use_cache: bool = True,
    cache_ttl: Optional[float] = None,
    timeout: float = 20.0,
) -> List[AccountSnapshot]:
    root = accounts_root or get_accounts_root()
    snaps, _ = _probe_all_with_generations(root, use_cache=use_cache, cache_ttl=cache_ttl, timeout=timeout)
    return snaps


def _reservations_path(accounts_root: Path) -> Path:
    return get_state_dir(accounts_root) / "reservations.json"


def _active_account_path(accounts_root: Path) -> Path:
    return get_state_dir(accounts_root) / "active_account.json"


def _get_quiet_switch_window_sec() -> float:
    raw = os.environ.get("CODEX_ROUTER_QUIET_SWITCH_SEC", "").strip()
    if raw:
        try:
            return max(0.0, float(raw))
        except ValueError:
            pass
    return ACCOUNT_SWITCH_QUIET_WINDOW_DEFAULT_SEC


def _read_active_account_unlocked(accounts_root: Path) -> Dict[str, Any]:
    raw = _read_json(_active_account_path(accounts_root), {})
    return raw if isinstance(raw, dict) else {}


def _touch_active_account_unlocked(
    accounts_root: Path,
    alias: str,
    *,
    now: Optional[float] = None,
    only_if_matches: bool = False,
) -> None:
    t_now = time.time() if now is None else float(now)
    cur = _read_active_account_unlocked(accounts_root)
    if only_if_matches and cur.get("alias") and cur.get("alias") != alias:
        return
    rec = {
        "alias": alias,
        "last_activity_at": t_now,
        "updated_at": t_now,
    }
    _atomic_write_json(_active_account_path(accounts_root), rec)


def _prune_reservations_unlocked(
    data: Dict[str, Any],
    now: float,
) -> Tuple[Dict[str, Any], bool]:
    """Prune ONLY confirmed-dead PIDs; NEVER drop live or unknown-status PIDs on TTL alone (R1-11)."""
    kept: Dict[str, Any] = {}
    changed = False
    for rid, rec in data.items():
        if not isinstance(rec, dict):
            changed = True
            continue
        pid = int(rec.get("pid") or 0)
        status = _pid_status(pid)
        if status == "dead":
            changed = True
            continue
        # For live or unknown PIDs, NEVER silently release active reservations!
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
    isolated: bool = False,
    kind: Optional[str] = None,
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
    if kind in {"cli", "desktop_turn", "desktop_child"}:
        kept[rid]["kind"] = kind
    if isolated:
        kept[rid]["isolated"] = True
    _atomic_write_json(p, kept)
    if isolated:
        # Account-specific desktop workers count against quota, but must never
        # choose a new sticky account for the rest of the pool.
        return rid
    # Preserve sticky primary account if a concurrent spill-over lands on a helper account
    # while the current sticky account still has active in-flight reservations.
    cur_active = _read_active_account_unlocked(accounts_root)
    cur_sticky = str(cur_active.get("alias") or "").strip()
    sticky_in_flight = bool(
        cur_sticky
        and cur_sticky != alias
        and any(str(rec.get("alias") or "") == cur_sticky for rec in kept.values())
    )
    if not sticky_in_flight:
        _touch_active_account_unlocked(accounts_root, alias, now=t_now, only_if_matches=False)
    return rid


def reserve_for_alias(
    accounts_root: Path,
    *,
    alias: str,
    job_size: str = "medium",
    isolated: bool = False,
    kind: Optional[str] = None,
) -> str:
    """Create a quota reservation for an explicit alias (e.g. pinned resume/fork, R1-11)."""
    cost = JOB_SIZE_COSTS.get(job_size, JOB_SIZE_COSTS["medium"])
    with pool_lock(accounts_root):
        return _create_reservation_unlocked(accounts_root, alias=alias, cost=cost, isolated=isolated, kind=kind)


def release_reservation(accounts_root: Path, reservation_id: Optional[str]) -> bool:
    if not reservation_id:
        return False
    with pool_lock(accounts_root):
        p = _reservations_path(accounts_root)
        raw = _read_json(p, {})
        if isinstance(raw, dict) and reservation_id in raw:
            rec = raw.pop(reservation_id)
            _atomic_write_json(p, raw)
            if isinstance(rec, dict) and rec.get("alias") and not rec.get("isolated"):
                _touch_active_account_unlocked(
                    accounts_root,
                    str(rec["alias"]),
                    now=time.time(),
                    only_if_matches=True,
                )
            return True
    return False


# ─── Thread Affinity Store (locked, unambiguous --last, R1-09/10) ───────────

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
    """Resolve `resume --last` ONLY when ALL workspace threads share ONE unambiguous owning home (R1-09)."""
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
    # Fail closed if multiple distinct homes own threads in this workspace (R1-09)
    distinct_homes = {canonical_workspace(str(m["codex_home"])) for m in matches}
    distinct_aliases = {str(m.get("alias") or "") for m in matches}
    if len(distinct_homes) != 1 or len(distinct_aliases) != 1:
        return None
    matches.sort(key=lambda r: float(r.get("updated_at") or 0.0), reverse=True)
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
) -> Tuple[Path, bool, int]:
    """Persist workspace-scoped loop context under contexts.lock with monotonic version guard (R1-03).

    Returns (path, applied, current_auth_epoch).
    Refuses delayed stale 'running' publications whose (loop_id, state_version) is older than
    an already-recorded newer or revoked entry!
    """
    root = accounts_root or get_accounts_root()
    raw_ws = context.get("wsl_project_root") or context.get("project_root")
    if not raw_ws:
        raise ValueError("loop context requires project_root or wsl_project_root")
    canon_ws = canonical_workspace(raw_ws)
    status = str(context.get("status") or "")
    routing_mode = str(context.get("routing_mode") or "auto")
    authorized = (status in ("active", "running")) and (routing_mode != "off")
    inc_loop_id = str(context.get("loop_id") or "")
    inc_ver = int(context.get("state_version") or 0)

    with contexts_lock(root):
        doc = _load_loop_contexts_unlocked(root)
        existing = doc["workspaces"].get(canon_ws)
        if isinstance(existing, dict):
            ex_loop_id = str(existing.get("loop_id") or "")
            ex_ver = int(existing.get("state_version") or 0)
            # If same loop_id and incoming snapshot is older (or equal to a revoked version), ignore stale publish!
            if inc_loop_id and ex_loop_id == inc_loop_id and inc_ver > 0 and ex_ver > 0:
                if inc_ver < ex_ver or (inc_ver == ex_ver and not existing.get("authorized") and authorized):
                    return _loop_contexts_path(root), False, int(existing.get("auth_epoch") or doc["epoch"])

        new_epoch = int(doc.get("epoch") or 0) + 1
        doc["epoch"] = new_epoch
        entry = dict(context)
        entry["project_root"] = canon_ws
        entry["wsl_project_root"] = canon_ws
        entry["auth_epoch"] = new_epoch
        entry["authorized"] = authorized
        entry["state_version"] = inc_ver
        entry["updated_at"] = time.time()
        doc["workspaces"][canon_ws] = entry
        p = _loop_contexts_path(root)
        _atomic_write_json(p, doc)
        # Remove obsolete legacy mirror if present so it can never be stale (R1-03)
        legacy = get_state_dir(root) / "active_loop_context.json"
        if legacy.exists():
            try:
                legacy.unlink()
            except OSError:
                pass
        return p, True, new_epoch


def revoke_loop_context(
    project_root: str | Path,
    accounts_root: Optional[Path] = None,
    *,
    reason: str = "revoked",
    loop_id: Optional[str] = None,
    state_version: Optional[int] = None,
) -> int:
    """Revoke workspace authorization atomically under contexts.lock and record monotonic version floor."""
    root = accounts_root or get_accounts_root()
    canon_ws = canonical_workspace(project_root)
    with contexts_lock(root):
        doc = _load_loop_contexts_unlocked(root)
        new_epoch = int(doc.get("epoch") or 0) + 1
        doc["epoch"] = new_epoch
        existing = dict(doc["workspaces"].get(canon_ws) or {})
        ex_ver = int(existing.get("state_version") or 0)
        eff_ver = max(ex_ver, int(state_version or 0))
        existing["project_root"] = canon_ws
        existing["wsl_project_root"] = canon_ws
        if loop_id:
            existing["loop_id"] = loop_id
        existing["state_version"] = eff_ver
        existing["authorized"] = False
        existing["status"] = reason
        existing["routing_mode"] = "off"
        existing["backup_auto_redeem"] = {"enabled": False}
        existing["auth_epoch"] = new_epoch
        existing["updated_at"] = time.time()
        doc["workspaces"][canon_ws] = existing
        _atomic_write_json(_loop_contexts_path(root), doc)
        legacy = get_state_dir(root) / "active_loop_context.json"
        if legacy.exists():
            try:
                legacy.unlink()
            except OSError:
                pass
        return new_epoch


def _has_closer_project_boundary(ancestor: Path, child: Path) -> bool:
    cur = child
    while cur != ancestor and cur != cur.parent:
        if (cur / ".git").exists() or (cur / "workflow").is_dir():
            return True
        cur = cur.parent
    return False


def set_pool_auto_redeem_policy(
    accounts_root: Optional[Path] = None,
    *,
    enabled: bool = True,
    rescue_imminent_voucher_hours: float = 120.0,
    min_used_pct_for_redeem: float = 100.0,
    min_candidate_natural_reset_hours: float = 36.0,
    min_all_natural_reset_hours: float = 24.0,
    min_expected_demand_windows: float = 0.25,
    expected_demand_windows: float = 1.0,
    cooldown_hours: float = 6.0,
    last_chance_voucher_minutes: float = 30.0,
    last_chance_min_used_pct: float = 50.0,
    last_chance_min_natural_reset_hours: float = 12.0,
) -> Dict[str, Any]:
    """Persist or revoke pool-wide bound auto-redeem authorization (`*`) under contexts.lock.

    Explicit per-workspace revocations (completed/paused/stopped_by_user/disabled) ALWAYS take
    precedence over the pool-wide default for that workspace.
    """
    root = accounts_root or get_accounts_root()
    with contexts_lock(root):
        doc = _load_loop_contexts_unlocked(root)
        new_epoch = int(doc.get("epoch") or 0) + 1
        doc["epoch"] = new_epoch
        entry: Dict[str, Any] = {
            "scope": "pool_wide",
            "project_root": POOL_WILDCARD_KEY,
            "wsl_project_root": POOL_WILDCARD_KEY,
            "persistent": True,
            "authorized": bool(enabled),
            "status": "active" if enabled else "disabled",
            "routing_mode": "auto" if enabled else "off",
            "expected_demand_windows": float(expected_demand_windows) if enabled else 0.0,
            "backup_auto_redeem": {
                "enabled": bool(enabled),
                "min_all_natural_reset_hours": float(min_all_natural_reset_hours),
                "min_candidate_natural_reset_hours": float(min_candidate_natural_reset_hours),
                "min_expected_demand_windows": float(min_expected_demand_windows),
                "min_used_pct_for_redeem": float(min_used_pct_for_redeem),
                "rescue_imminent_voucher_hours": float(rescue_imminent_voucher_hours),
                "cooldown_hours": float(cooldown_hours),
                "last_chance_voucher_minutes": float(last_chance_voucher_minutes),
                "last_chance_min_used_pct": float(last_chance_min_used_pct),
                "last_chance_min_natural_reset_hours": float(last_chance_min_natural_reset_hours),
            },
            "auth_epoch": new_epoch,
            "updated_at": time.time(),
        }
        doc["workspaces"][POOL_WILDCARD_KEY] = entry
        _atomic_write_json(_loop_contexts_path(root), doc)
        return entry


def get_pool_auto_redeem_policy(accounts_root: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    root = accounts_root or get_accounts_root()
    with contexts_lock(root):
        doc = _load_loop_contexts_unlocked(root)
        entry = (doc.get("workspaces") or {}).get(POOL_WILDCARD_KEY)
        return dict(entry) if isinstance(entry, dict) else None


def clear_workspace_loop_context(
    project_root: str | Path,
    accounts_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Remove an explicit per-workspace override/revocation so it inherits pool-wide (`*`) policy."""
    root = accounts_root or get_accounts_root()
    canon_ws = canonical_workspace(project_root)
    with contexts_lock(root):
        doc = _load_loop_contexts_unlocked(root)
        existed = canon_ws in doc["workspaces"]
        removed = doc["workspaces"].pop(canon_ws, None)
        new_epoch = int(doc.get("epoch") or 0) + 1
        doc["epoch"] = new_epoch
        _atomic_write_json(_loop_contexts_path(root), doc)
        effective = _match_workspace_context_unlocked(doc, canon_ws)
    return {
        "ok": True,
        "workspace": canon_ws,
        "removed": existed,
        "previous_status": removed.get("status") if isinstance(removed, dict) else None,
        "epoch": new_epoch,
        "effective_scope": effective.get("scope") if isinstance(effective, dict) else None,
        "effective_authorized": bool(effective and effective.get("authorized")),
    }


def _manual_override_path(accounts_root: Path) -> Path:
    return get_state_dir(accounts_root) / "manual_override.json"


def _resolve_account_identity(
    accounts_root: Path,
    alias_or_email: str,
) -> Tuple[str, Optional[str], Path]:
    target = str(alias_or_email or "").strip()
    if not target:
        raise ValueError("Account alias or email must be non-empty")
    target_lower = target.lower()
    discovered = discover_accounts(accounts_root)
    avail_desc: List[str] = []
    for alias, home in discovered:
        email, _ = _decode_auth_email(home / "auth.json")
        avail_desc.append(f"{alias} ({email})" if email else alias)
        if alias == target or (email and email.lower() == target_lower):
            return alias, email, home
    raise ValueError(f"Unknown account alias/email '{target}'. Available: {', '.join(avail_desc) or 'none'}")


def set_manual_override(
    alias_or_email: str,
    *,
    accounts_root: Optional[Path] = None,
    mode: str = "priority",
    transition: str = "next-gap",
    until_redeem: bool = False,
    expires_hours: Optional[float] = None,
    note: str = "",
) -> Dict[str, Any]:
    """Persist a global manual account pin (`priority` or `strict`) under contexts.lock.

    Smooth gear-shift design (never kills in-flight processes or breaks existing resume threads):
    - `mode="priority"` (default): routes every new call to the pinned account while it has
      Tier-1 free headroom (including single-flight VOUCHER_TAIL_FINISH and auto-redeem at 100%),
      and safely spills over to the next free account instead of burning paid credits.
    - `mode="strict"`: never spills over to any other account; fails closed if the pinned account
      has no Tier-1 free headroom left (still protects paid credits).
    - `transition="next-gap"` (default): never kills running tasks or breaks active `resume` threads;
      each service shifts smoothly to the pinned account on its next fresh call (per-service gap).
    - `transition="quiet-window"`: waits for a pool-wide quiet gap (0 live tasks + idle >= quiet_sec)
      or old-account exhaustion before shifting new calls onto the pinned account.
    - `until_redeem=True`: automatically clears this manual override once a voucher redemption
      is CONFIRMED on the pinned account.
    """
    norm_mode = str(mode or "priority").strip().lower()
    if norm_mode not in ("priority", "strict"):
        raise ValueError(f"Invalid manual override mode {mode!r}; expected 'priority' or 'strict'")
    norm_trans = str(transition or "next-gap").strip().lower()
    if norm_trans not in ("next-gap", "quiet-window"):
        raise ValueError(f"Invalid transition {transition!r}; expected 'next-gap' or 'quiet-window'")
    root = accounts_root or get_accounts_root()
    alias, email, home = _resolve_account_identity(root, alias_or_email)
    now = time.time()
    exp_at: Optional[float] = None
    if expires_hours is not None:
        eh = float(expires_hours)
        if eh <= 0.0:
            raise ValueError("expires_hours must be > 0")
        exp_at = now + eh * 3600.0
    rec: Dict[str, Any] = {
        "pin_id": uuid.uuid4().hex,
        "alias": alias,
        "email": email,
        "codex_home": str(home),
        "mode": norm_mode,
        "transition": norm_trans,
        "until_redeem": bool(until_redeem),
        "set_at": now,
        "expires_at": exp_at,
        "note": str(note or "").strip(),
    }
    with contexts_lock(root):
        _atomic_write_json(_manual_override_path(root), rec)
    return rec


def get_manual_override(
    accounts_root: Optional[Path] = None,
    *,
    now: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """Return active global manual override if configured and unexpired, else None."""
    root = accounts_root or get_accounts_root()
    with contexts_lock(root):
        return _read_manual_override_unlocked(root, time.time() if now is None else float(now))


def _read_manual_override_unlocked(root: Path, now: float) -> Optional[Dict[str, Any]]:
    path = _manual_override_path(root)
    raw = _read_json(path, None)
    if not isinstance(raw, dict) or not str(raw.get("alias") or "").strip():
        return None
    exp_at = raw.get("expires_at")
    if exp_at is not None:
        try:
            if now >= float(exp_at):
                with contextlib.suppress(OSError):
                    path.unlink()
                return None
        except (TypeError, ValueError):
            pass
    out = dict(raw)
    mode = str(out.get("mode") or "priority").strip().lower()
    out["mode"] = mode if mode in ("priority", "strict") else "priority"
    trans = str(out.get("transition") or "next-gap").strip().lower()
    out["transition"] = trans if trans in ("next-gap", "quiet-window") else "next-gap"
    out["until_redeem"] = bool(out.get("until_redeem", False))
    return out


def _clear_redeemed_override(root: Path, expected: Dict[str, Any]) -> bool:
    """Compare and remove under the same lock, including for legacy pins without a pin_id."""
    with contexts_lock(root):
        if _read_manual_override_unlocked(root, time.time()) != expected:
            return False
        try:
            _manual_override_path(root).unlink()
        except OSError:
            return False
        return True


def clear_manual_override(accounts_root: Optional[Path] = None) -> Dict[str, Any]:
    """Clear any active global manual account override, restoring pure automatic routing."""
    root = accounts_root or get_accounts_root()
    path = _manual_override_path(root)
    with contexts_lock(root):
        prev = _read_json(path, None) if path.exists() else None
        existed = path.exists()
        if existed:
            try:
                path.unlink()
            except OSError:
                pass
    return {
        "ok": True,
        "cleared": existed,
        "previous": prev if isinstance(prev, dict) else None,
    }


def _apply_manual_override_to_ranking(
    ranked: Sequence[ScoredAccount],
    override: Optional[Dict[str, Any]],
    *,
    strict_headroom: bool = False,
) -> Tuple[Optional[ScoredAccount], List[ScoredAccount]]:
    """Apply an active global manual override on top of scored accounts without risking paid credits."""
    ranked_list = list(ranked)
    if not ranked_list:
        return None, []
    if not override:
        best = ranked_list[0] if (ranked_list[0].tier == 1 if strict_headroom else ranked_list[0].tier < 4) else None
        return best, ranked_list

    pin_alias = str(override.get("alias") or "").strip()
    pin_email = str(override.get("email") or "").strip().lower()
    pin_mode = str(override.get("mode") or "priority").strip().lower()
    if pin_mode not in ("priority", "strict"):
        pin_mode = "priority"

    match_idx: Optional[int] = None
    for idx, item in enumerate(ranked_list):
        if item.snapshot.alias == pin_alias:
            match_idx = idx
            break
        if match_idx is None and pin_email and (item.snapshot.email or "").lower() == pin_email:
            match_idx = idx  # Fallback only when the exact alias no longer exists.

    if match_idx is not None:
        pin_item = ranked_list[match_idx]
        if strict_headroom:
            admissible = pin_item.tier == 1
        elif pin_mode == "priority":
            admissible = pin_item.tier in (1, 2)
        else:
            admissible = pin_item.tier < 4
        if admissible:
            pinned_scored = dataclasses.replace(
                pin_item,
                reason=f"[MANUAL_OVERRIDE:{pin_mode}] {pin_item.reason}",
            )
            reordered = [pinned_scored] + [s for i, s in enumerate(ranked_list) if i != match_idx]
            return pinned_scored, reordered

    if pin_mode == "strict":
        return None, ranked_list

    fallback = ranked_list[0] if (ranked_list[0].tier == 1 if strict_headroom else ranked_list[0].tier < 4) else None
    if fallback is None:
        return None, ranked_list
    pin_status = ranked_list[match_idx].tier_label if match_idx is not None else "MISSING"
    fb_scored = dataclasses.replace(
        fallback,
        reason=f"[MANUAL_OVERRIDE_FALLBACK:{pin_alias}={pin_status}] {fallback.reason}",
    )
    return fb_scored, [fb_scored] + ranked_list[1:]


def _match_workspace_context_unlocked(
    doc: Dict[str, Any],
    cwd: str | Path,
    *,
    max_age_hours: float = 12.0,
    now: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    t_now = time.time() if now is None else float(now)
    workspaces: Dict[str, Any] = doc.get("workspaces") or {}
    if str(cwd).strip() == POOL_WILDCARD_KEY:
        pool_entry = workspaces.get(POOL_WILDCARD_KEY)
        if isinstance(pool_entry, dict) and pool_entry.get("authorized") and pool_entry.get("status") == "active":
            return pool_entry
        return None
    canon_cwd = canonical_workspace(cwd)
    cwd_path = Path(canon_cwd)

    matched_key: Optional[str] = None
    matched_entry: Optional[Dict[str, Any]] = None
    for ws_key, entry in workspaces.items():
        if ws_key == POOL_WILDCARD_KEY or not isinstance(entry, dict):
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

    # Respect closer nested git/workflow boundary (never inherit parent project's context)
    if matched_key is not None and matched_key != canon_cwd and _has_closer_project_boundary(Path(matched_key), cwd_path):
        matched_key = None
        matched_entry = None

    if matched_key is not None and matched_entry is not None:
        ws_status = str(matched_entry.get("status") or "").strip()
        # Explicit opt-out / manual stop (`stopped_by_user`, `disabled`, `revoked`) ALWAYS
        # takes precedence and blocks pool-wide `*` fallback. Natural loop lifecycle pause /
        # completion (`paused`, `completed`) and stale (>max_age_hours) entries still invalidate
        # the old loop's `auth_epoch` (preserving R1-17 in-flight abort), while allowing fresh
        # standalone CLI invocations in that workspace to inherit pool-wide `*` policy.
        is_explicit_opt_out = (not matched_entry.get("authorized")) and (
            ws_status not in ("paused", "completed")
        )
        if is_explicit_opt_out:
            return None
        if matched_entry.get("authorized") and ws_status in ("active", "running"):
            if matched_entry.get("persistent"):
                return matched_entry
            updated = float(matched_entry.get("updated_at") or 0.0)
            if (t_now - updated) <= max_age_hours * 3600.0:
                return matched_entry
        # Fall through to pool-wide `*` for paused / completed / expired loop entries.

    # Fallback to explicit pool-wide policy (`*`) if enabled
    pool_entry = workspaces.get(POOL_WILDCARD_KEY)
    if isinstance(pool_entry, dict):
        if not pool_entry.get("authorized"):
            return None
        if pool_entry.get("status") not in ("active", "running"):
            return None
        if not pool_entry.get("persistent"):
            updated = float(pool_entry.get("updated_at") or 0.0)
            if (t_now - updated) > max_age_hours * 3600.0:
                return None
        return pool_entry

    return None


def read_active_loop_context(
    accounts_root: Optional[Path] = None,
    *,
    cwd: Optional[str | Path] = None,
    max_age_hours: float = 12.0,
    now: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    root = accounts_root or get_accounts_root()
    target_cwd = cwd if cwd is not None else os.getcwd()
    with contexts_lock(root):
        doc = _load_loop_contexts_unlocked(root)
        return _match_workspace_context_unlocked(doc, target_cwd, max_age_hours=max_age_hours, now=now)


def _verify_auth_epoch_unlocked(
    accounts_root: Path,
    *,
    workspace_cwd: Optional[str | Path],
    expected_auth_epoch: Optional[int],
    now: float,
) -> Tuple[bool, str]:
    """Strict bound authorization verification for automatic consume (NO unbound bypass, R1-17)."""
    if workspace_cwd is None or expected_auth_epoch is None:
        return False, "automatic consume requires bound workspace_cwd and auth_epoch"
    with contexts_lock(accounts_root):
        doc = _load_loop_contexts_unlocked(accounts_root)
        entry = _match_workspace_context_unlocked(doc, workspace_cwd, now=now)
    if entry is None:
        return False, f"workspace authorization missing or revoked for {workspace_cwd}"
    if int(entry.get("auth_epoch") or -1) != int(expected_auth_epoch):
        return (
            False,
            f"auth_epoch mismatch (expected={expected_auth_epoch}, current={entry.get('auth_epoch')})",
        )
    policy = BackupAutoRedeemPolicy.from_dict(entry.get("backup_auto_redeem"))
    if not policy.enabled:
        return False, "backup_auto_redeem disabled in current workspace context"
    return True, "authorized"


# ─── Durable Consume Transaction Journal (Single Source of Truth, R1-16) ────

def _audit_log_path(accounts_root: Path) -> Path:
    return get_state_dir(accounts_root) / "auto_redeem_audit.jsonl"


def _consume_tx_path(accounts_root: Path) -> Path:
    return get_state_dir(accounts_root) / "consume_tx.json"


def _load_consume_tx_strict_unlocked(accounts_root: Path) -> List[Dict[str, Any]]:
    """Load durable consume_tx.json; FAIL CLOSED (raise JournalCorruptionError) if corrupt (R1-16)."""
    p = _consume_tx_path(accounts_root)
    if not p.exists():
        return []
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception as exc:
        raise JournalCorruptionError(f"consume_tx.json is corrupt or unreadable: {exc}") from exc
    if not isinstance(raw, list) or not all(isinstance(x, dict) for x in raw):
        raise JournalCorruptionError("consume_tx.json has invalid schema (expected list of tx dicts)")
    return list(raw)


def _save_consume_tx_unlocked(accounts_root: Path, txs: List[Dict[str, Any]], now: Optional[float] = None) -> None:
    """Save durable consume_tx.json; NEVER prune SENT/UNKNOWN or recent CONFIRMED records (R1-16)."""
    t_now = time.time() if now is None else float(now)
    keep_recent_cut = t_now - 7 * 86400.0
    protected: List[Dict[str, Any]] = []
    prunable: List[Dict[str, Any]] = []
    for tx in txs:
        state = tx.get("state")
        ts = float(tx.get("updated_at") or tx.get("created_at") or 0.0)
        if state in ("PREPARED", "SENT", "UNKNOWN") or (state == "CONFIRMED" and ts >= keep_recent_cut):
            protected.append(tx)
        else:
            prunable.append(tx)
    merged = prunable[-200:] + protected
    merged.sort(key=lambda r: float(r.get("created_at") or 0.0))
    _atomic_write_json(_consume_tx_path(accounts_root), merged)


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


def list_pending_unknown_transactions(accounts_root: Optional[Path] = None) -> List[Dict[str, Any]]:
    root = accounts_root or get_accounts_root()
    with pool_lock(root):
        txs = _load_consume_tx_strict_unlocked(root)
    return [tx for tx in txs if tx.get("state") in ("SENT", "UNKNOWN")]


def _reconcile_prepared_txs_unlocked(txs: List[Dict[str, Any]]) -> bool:
    """Only dead-PID PREPARED rows (never sent RPC) are marked aborted_before_send."""
    changed = False
    for tx in txs:
        if tx.get("state") == "PREPARED":
            pid = int(tx.get("pid") or 0)
            if pid != os.getpid() and _pid_status(pid) == "dead":
                tx["state"] = "FAILED"
                tx["stage"] = "aborted_before_send"
                tx["updated_at"] = time.time()
                changed = True
    return changed


def _cooled_aliases_from_txs(
    txs: Sequence[Dict[str, Any]],
    *,
    now: float,
    cooldown_hours: float,
) -> set[str]:
    """Derive cooldown directly from durable CONFIRMED rows in consume_tx.json (R1-16)."""
    cutoff = now - cooldown_hours * 3600.0
    cooled: set[str] = set()
    for tx in txs:
        if tx.get("state") == "CONFIRMED":
            ts = float(tx.get("confirmed_at") or tx.get("updated_at") or tx.get("created_at") or 0.0)
            if ts >= cutoff and tx.get("alias"):
                cooled.add(str(tx["alias"]))
    return cooled


def _classify_consume_rpc_outcome(resps: Dict[int, Dict[str, Any]]) -> Tuple[str, bool, str]:
    """Classify consume RPC strictly using the same init-success check as sender (R1-06)."""
    if not _is_valid_init_response(resps.get(1)):
        return "FAILED", False, f"initialize failed before consume send: {resps.get(1)}"

    consume_resp = resps.get(2)
    if not isinstance(consume_resp, dict) or not consume_resp:
        return "UNKNOWN", False, "empty or missing consume response after send"

    if "error" in consume_resp:
        err = consume_resp["error"]
        err_str = str(err).lower()
        if (isinstance(err, dict) and err.get("timeout")) or "timeout" in err_str:
            return "UNKNOWN", False, f"consume RPC timeout (outcome unknown): {err}"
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


# ─── Guarded Backup Auto-Redeem Evaluator (R1-02, R1-07, R1-16) ─────────────

def _available_vouchers(snap: AccountSnapshot, now: float) -> List[ResetCredit]:
    avail = [
        c
        for c in snap.reset_credits
        if c.status == "available" and (c.expires_at is None or (_is_finite_number(c.expires_at) and c.expires_at > now))
    ]
    avail.sort(key=lambda c: (c.expires_at is None, c.expires_at or 0))
    return avail


def _auto_eligible_vouchers(snap: AccountSnapshot, now: float) -> List[ResetCredit]:
    """Automatic redemption requires vouchers with explicit finite future expires_at (R1-02)."""
    avail = [
        c
        for c in snap.reset_credits
        if c.status == "available"
        and c.expires_at is not None
        and _is_finite_number(c.expires_at)
        and float(c.expires_at) > now
    ]
    avail.sort(key=lambda c: float(c.expires_at or 0))
    return avail


def _effective_recovery_hours(
    snap: AccountSnapshot,
    t_now: float,
    credits_guard_pct: float = CREDITS_GUARD_USED_PCT,
) -> Optional[float]:
    """Compute true dual-window recovery hours until an exhausted peer regains free quota (R1-02)."""
    def _future_hrs(ts: Optional[int]) -> Optional[float]:
        if ts is None or not _is_finite_number(ts):
            return None
        diff = (float(ts) - t_now) / 3600.0
        return diff if diff > 0.0 else None

    p_hrs = _future_hrs(snap.primary_resets_at)
    if p_hrs is None:
        return None
    if snap.primary_used_pct is None or not _is_finite_number(snap.primary_used_pct):
        return None
    p_exhausted = float(snap.primary_used_pct) >= credits_guard_pct

    if snap.secondary_used_pct is not None and _is_finite_number(snap.secondary_used_pct):
        s_exhausted = float(snap.secondary_used_pct) >= credits_guard_pct
        s_hrs = _future_hrs(snap.secondary_resets_at)
        if s_exhausted and not p_exhausted:
            # Peer is ONLY blocked by secondary window -> recovers when secondary resets (e.g. 1h, R1-02)!
            return s_hrs
        if s_exhausted and p_exhausted:
            if s_hrs is None:
                return None
            return max(p_hrs, s_hrs)
    return p_hrs


# Inside the configured rescue window a final tick must also work on an
# idle account. The server may still decline a reset (nothingToReset).
FINAL_RESCUE_MINUTES = 10.0


def evaluate_backup_auto_redeem(
    snapshots: Sequence[AccountSnapshot],
    *,
    policy: BackupAutoRedeemPolicy,
    expected_demand_windows: float,
    now: Optional[float] = None,
    recent_audits: Optional[Sequence[Dict[str, Any]]] = None,
    tx_journal: Optional[Sequence[Dict[str, Any]]] = None,
    accounts_root: Optional[Path] = None,
    credits_guard_pct: float = CREDITS_GUARD_USED_PCT,
    allowed_aliases: Optional[Sequence[str]] = None,
    last_chance_only: bool = False,
) -> Tuple[Optional[AutoRedeemDecision], str]:
    """Evaluate strictly guarded Trigger A, Trigger B, and Trigger C (last-chance expiry rescue)."""
    t_now = time.time() if now is None else float(now)
    allowed_set = {str(a).strip() for a in allowed_aliases if str(a).strip()} if allowed_aliases is not None else None
    if not policy.enabled:
        return None, "backup_auto_redeem disabled"

    guard_vals = [
        expected_demand_windows,
        policy.min_all_natural_reset_hours,
        policy.min_candidate_natural_reset_hours,
        policy.min_expected_demand_windows,
        policy.min_used_pct_for_redeem,
        policy.rescue_imminent_voucher_hours,
        policy.cooldown_hours,
        policy.last_chance_voucher_minutes,
        policy.last_chance_min_used_pct,
        policy.last_chance_min_natural_reset_hours,
        credits_guard_pct,
    ]
    if not all(_is_finite_number(v) for v in guard_vals):
        return None, "non-finite guard parameter or demand rejected"

    demand_ok = float(expected_demand_windows) >= float(policy.min_expected_demand_windows)
    if not snapshots:
        return None, "no account snapshots"

    # Load durable tx journal strictly (fail-closed if corrupt, R1-16)
    try:
        if tx_journal is not None:
            txs = list(tx_journal)
        elif accounts_root is not None:
            txs = _load_consume_tx_strict_unlocked(accounts_root)
        else:
            txs = []
    except JournalCorruptionError as exc:
        return None, f"frozen_corrupt_journal: {exc}"

    if any(tx.get("state") in ("SENT", "UNKNOWN") for tx in txs):
        return None, "frozen_pending_unknown_tx: unresolved consume transaction requires reconciliation"

    # Cooldown derived directly from durable CONFIRMED rows in consume_tx.json (+ optional test recent_audits)
    cooled_aliases = _cooled_aliases_from_txs(txs, now=t_now, cooldown_hours=policy.cooldown_hours)
    if recent_audits:
        cooldown_cut = t_now - policy.cooldown_hours * 3600.0
        for a in recent_audits:
            if (
                a.get("tx_state") == "CONFIRMED"
                or (a.get("ok") and not a.get("dry_run") and a.get("tx_state") != "FAILED")
            ) and float(a.get("timestamp") or 0.0) >= cooldown_cut:
                cooled_aliases.add(str(a.get("alias")))

    def _valid_primary_reset_hours(snap: AccountSnapshot) -> Optional[float]:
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

    def _eligible_candidate_info(snap: AccountSnapshot) -> Optional[Tuple[float, float, ResetCredit]]:
        if snap.error is not None:
            return None
        if allowed_set is not None and snap.alias not in allowed_set and (snap.email or "") not in allowed_set:
            return None
        if snap.alias in cooled_aliases:
            return None
        if snap.primary_used_pct is None or not _is_finite_number(snap.primary_used_pct):
            return None
        used = float(snap.primary_used_pct)
        # Account must be genuinely drained (at/above min_used_pct_for_redeem, or ordinary_usage_allowed=False with >=50% used)
        is_drained = (used >= policy.min_used_pct_for_redeem) or (
            snap.ordinary_usage_allowed is False and used >= MANUAL_REDEEM_MIN_USED_PCT
        )
        if not is_drained:
            return None
        cand_reset_hrs = _valid_primary_reset_hours(snap)
        if cand_reset_hrs is None or cand_reset_hrs < policy.min_candidate_natural_reset_hours:
            return None
        # Strict explicit future voucher expiry required for automatic redemption (R1-02); sorted earliest-first!
        avail = _auto_eligible_vouchers(snap, t_now)
        if not avail:
            return None
        return used, cand_reset_hrs, avail[0]

    recovery_map: Dict[str, Optional[float]] = {
        s.alias: (_effective_recovery_hours(s, t_now, credits_guard_pct) if s.error is None else None)
        for s in snapshots
    }
    valid_resets = [float(v) for v in recovery_map.values() if v is not None]
    min_known_reset = min(valid_resets) if valid_resets else 0.0

    a_note = (
        "last_chance_only check: no voucher within final death rescue window"
        if last_chance_only
        else (
            f"expected demand {expected_demand_windows:.2f}w < threshold {policy.min_expected_demand_windows:.2f}w"
            if not demand_ok
            else "pool evidence incomplete for Trigger A"
        )
    )

    if (not last_chance_only) and demand_ok:
        # ── Trigger A: ALL_ACCOUNTS_EXHAUSTED_BACKUP (complete pool + true dual-window recovery, R1-02)
        pool_complete = all(
            s.error is None
            and s.primary_used_pct is not None
            and _is_finite_number(s.primary_used_pct)
            and recovery_map.get(s.alias) is not None
            for s in snapshots
        )
        if pool_complete:
            min_all_recovery_hrs = min(float(v) for v in recovery_map.values() if v is not None)
            all_exhausted = not any(_has_free_quota(s) for s in snapshots)
            if not all_exhausted:
                a_note = "free quota still available on at least one account"
            elif min_all_recovery_hrs < policy.min_all_natural_reset_hours:
                a_note = (
                    f"all accounts exhausted, but earliest window recovery is only "
                    f"{min_all_recovery_hrs:.1f}h away (< {policy.min_all_natural_reset_hours:.1f}h)"
                )
            else:
                candidates_a: List[Tuple[Tuple[Any, ...], AutoRedeemDecision]] = []
                for s in snapshots:
                    info = _eligible_candidate_info(s)
                    if info is None:
                        continue
                    used, cand_reset_hrs, v0 = info
                    exp_key = float(v0.expires_at or 0.0)
                    dec = AutoRedeemDecision(
                        trigger="ALL_ACCOUNTS_EXHAUSTED_BACKUP",
                        alias=s.alias,
                        email=s.email,
                        voucher=v0,
                        used_pct=used,
                        candidate_reset_hours=cand_reset_hrs,
                        min_all_reset_hours=min_all_recovery_hrs,
                        expected_demand_windows=float(expected_demand_windows),
                        reason=(
                            f"all {len(snapshots)} accounts exhausted free quota; earliest recovery in "
                            f"{min_all_recovery_hrs:.1f}h ({cand_reset_hrs:.1f}h for {s.alias}); "
                            f"expected demand={expected_demand_windows:.2f}w; "
                            f"auto-redeeming {s.alias} ({used:.0f}% used) voucher {v0.id} expiring {fmt_ts(v0.expires_at)}"
                        ),
                    )
                    candidates_a.append(((exp_key, -cand_reset_hrs, -used, s.alias), dec))
                if candidates_a:
                    candidates_a.sort(key=lambda item: item[0])
                    return candidates_a[0][1], "triggered_all_exhausted_backup"
                a_note = "all accounts exhausted, but no candidate passed reset/cooldown/voucher guards"

        # ── Trigger B: IMMINENT_VOUCHER_DEATH_RESCUE (independent of A, R1-07; requires full drain >= min_used_pct_for_redeem)
        if policy.rescue_imminent_voucher_hours > 0.0:
            candidates_b: List[Tuple[Tuple[Any, ...], AutoRedeemDecision]] = []
            for s in snapshots:
                info = _eligible_candidate_info(s)
                if info is None:
                    continue
                used, cand_reset_hrs, v0 = info
                hrs_to_exp = (float(v0.expires_at or 0.0) - t_now) / 3600.0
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
                        f"{s.alias} is {used:.0f}% used with voucher {v0.id} expiring in {hrs_to_exp:.2f}h "
                        f"(natural reset {cand_reset_hrs:.1f}h away, upcoming demand={expected_demand_windows:.2f}w)"
                    ),
                )
                candidates_b.append(((hrs_to_exp, -used, -cand_reset_hrs, s.alias), dec))
            if candidates_b:
                candidates_b.sort(key=lambda item: item[0])
                return candidates_b[0][1], "triggered_imminent_voucher_rescue"

    # Trigger C. Keep the ordinary savings thresholds until the final window.
    if policy.last_chance_voucher_minutes > 0.0:
        confirmed = {(tx.get("alias"), tx.get("voucher_id")) for tx in txs
                     if tx.get("state") == "CONFIRMED"}
        lc_min_used = max(1.0, float(policy.last_chance_min_used_pct))
        lc_min_reset = max(0.0, float(policy.last_chance_min_natural_reset_hours))
        candidates_c: List[Tuple[Tuple[Any, ...], AutoRedeemDecision]] = []
        for s in snapshots:
            if s.error is not None:
                continue
            if allowed_set is not None and s.alias not in allowed_set and (s.email or "") not in allowed_set:
                continue
            if s.primary_used_pct is None or not _is_finite_number(s.primary_used_pct):
                continue
            used = float(s.primary_used_pct)
            if used < 0:
                continue
            cand_reset_hrs = _valid_primary_reset_hours(s)
            avail = [v for v in _auto_eligible_vouchers(s, t_now)
                     if v.id and (s.alias, v.id) not in confirmed]
            if not avail:
                continue
            v0 = avail[0]
            mins_to_exp = (float(v0.expires_at or 0.0) - t_now) / 60.0
            if not (0.0 < mins_to_exp <= policy.last_chance_voucher_minutes):
                continue
            final = mins_to_exp <= FINAL_RESCUE_MINUTES
            if not final and (s.alias in cooled_aliases or used < lc_min_used
                              or cand_reset_hrs is None or cand_reset_hrs < lc_min_reset):
                continue
            # 0 means no future reset time available. The credit itself must
            # still have a finite, strictly future expiration.
            cand_reset_hrs = cand_reset_hrs or 0.0
            rule = "final deadline, no usage floor" if final else f"usage floor {lc_min_used:.0f}%"
            dec = AutoRedeemDecision(
                trigger="LAST_CHANCE_VOUCHER_RESCUE",
                alias=s.alias,
                email=s.email,
                voucher=v0,
                used_pct=used,
                candidate_reset_hours=cand_reset_hrs,
                min_all_reset_hours=min_known_reset,
                expected_demand_windows=float(expected_demand_windows),
                reason=(
                    f"LAST_CHANCE rescue: {s.alias} is {used:.0f}% used ({rule}) with voucher {v0.id} "
                    f"expiring in {mins_to_exp:.1f} min (<= {policy.last_chance_voucher_minutes:.0f}m; "
                    f"natural reset {cand_reset_hrs:.1f}h away) — redeeming to recover +{used:.0f}% free quota before expiry"
                ),
            )
            candidates_c.append(((mins_to_exp, -used, -cand_reset_hrs, s.alias), dec))
        if candidates_c:
            candidates_c.sort(key=lambda item: item[0])
            return candidates_c[0][1], "triggered_last_chance_voucher_rescue"

    return None, a_note


# ─── Online Optimization Algorithm (Bucket-EDF + Strict Wave-SRPT, R1-13) ───

def score_accounts(
    snapshots: Sequence[AccountSnapshot],
    *,
    now: Optional[float] = None,
    job_size: str = "medium",
    credits_guard_pct: float = CREDITS_GUARD_USED_PCT,
    voucher_tail_limit_pct: float = 100.0,
    wave_tie_hours: float = WAVE_TIE_HOURS,
    voucher_horizon_days: float = VOUCHER_HORIZON_DAYS,
    reserved_by_alias: Optional[Dict[str, float]] = None,
) -> List[ScoredAccount]:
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
        has_voucher_unlock = next_v_exp is not None and next_v_exp < t_reset
        # Single-flight voucher tail-finish: when an account holds an expiring reset voucher
        # (d0 = next_v_exp < t_reset), has already burned >= 50% primary quota, still sits
        # strictly below tail_limit (100% by default when min_used_pct_for_redeem=100%), and
        # has ZERO concurrent in-flight reservations (res_pct <= 0), admit ONE serial task to
        # finish the final remaining % all the way to 100% so it never stalls in [97%, 99%]
        # and immediately unlocks the 100% voucher reset once fully consumed. Concurrent 2nd
        # calls see res_pct > 0 and are strictly refused / spilled over (preserves R1-11).
        tail_limit = max(credits_guard_pct, voucher_tail_limit_pct)
        is_single_flight_voucher_tail = (
            ordinary_ok
            and effective_used_max < tail_limit
            and r_eff > 0.0
            and res_pct <= 0.0
            and has_voucher_unlock
            and raw_used_p >= MANUAL_REDEEM_MIN_USED_PCT
        )
        # Single-flight free tail-finish: when an account has ZERO concurrent live reservations
        # (res_pct <= 0) and at least 1% free headroom remaining (r_eff >= 0.01, i.e. used <= 99%),
        # admit ONE serial job of any size (including heavy/ultra) instead of stranding 1%–14%
        # free quota. Concurrent 2nd calls see res_pct > 0 and still require full job_cost headroom.
        is_single_flight_free_tail = (
            ordinary_ok
            and res_pct <= 0.0
            and (r_eff + 1e-9) >= FREE_SINGLE_FLIGHT_MIN_REMAINING
        )
        if ordinary_ok and effective_used_max < credits_guard_pct and (r_eff + 1e-9) >= job_cost:
            tier = 1
            tier_label = "OPTIMAL_FREE"
        elif is_single_flight_voucher_tail:
            tier = 1
            tier_label = "VOUCHER_TAIL_FINISH"
        elif is_single_flight_free_tail:
            tier = 1
            tier_label = "FREE_TAIL_FINISH"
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
            if p["tier_label"] in ("VOUCHER_TAIL_FINISH", "FREE_TAIL_FINISH"):
                reason += " [single-flight tail-finish]"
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
    strict_headroom: bool = False,
    voucher_tail_limit_pct: float = 100.0,
) -> Tuple[Optional[ScoredAccount], List[ScoredAccount]]:
    ranked = score_accounts(
        snapshots,
        now=now,
        job_size=job_size,
        reserved_by_alias=reserved_by_alias,
        voucher_tail_limit_pct=voucher_tail_limit_pct,
    )
    if not ranked:
        return None, []
    if force_alias:
        for s in ranked:
            if s.snapshot.alias == force_alias or s.snapshot.email == force_alias:
                return s, ranked
        raise ValueError(f"Unknown account alias/email: {force_alias}")
    if strict_headroom:
        # Strict admission for live reservations: refuse oversubscribing Tier-2 tight headroom (R1-11)
        best = ranked[0] if ranked[0].tier == 1 else None
        return best, ranked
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
    try:
        txs = _load_consume_tx_strict_unlocked(root)
    except JournalCorruptionError as exc:
        return {"ok": False, "tx_state": "FROZEN_CORRUPT_JOURNAL", "error": str(exc)}

    if _reconcile_prepared_txs_unlocked(txs):
        _save_consume_tx_unlocked(root, txs)

    # Pending SENT/UNKNOWN blocks auto ALWAYS, and blocks manual unless --force (R1-16)
    has_pending = any(tx.get("state") in ("SENT", "UNKNOWN") for tx in txs)
    if has_pending and (source == "auto" or not force):
        return {
            "ok": False,
            "tx_state": "FROZEN",
            "error": "frozen_pending_unknown_tx: unresolved consume tx blocks redemption until reconciled",
        }

    # Strict workspace authorization & epoch check for automatic consume (R1-17)
    if source == "auto":
        ok_auth, auth_msg = _verify_auth_epoch_unlocked(
            root,
            workspace_cwd=workspace_cwd,
            expected_auth_epoch=expected_auth_epoch,
            now=time.time(),
        )
        if not ok_auth:
            return {"ok": False, "tx_state": "ABORTED_AUTH_REVOKED", "error": auth_msg}

    before = probe_account(alias, home)
    if before.error or before.primary_used_pct is None:
        return {"ok": False, "tx_state": "FAILED", "error": before.error or "missing rate limits"}

    now = time.time()
    avail = _auto_eligible_vouchers(before, now) if source == "auto" else _available_vouchers(before, now)
    if not avail:
        return {"ok": False, "tx_state": "FAILED", "error": f"{alias} has no eligible reset credits"}

    target = avail[0]
    if credit_id:
        matches = [c for c in avail if c.id == credit_id]
        if not matches:
            return {
                "ok": False,
                "tx_state": "FAILED",
                "error": f"credit_id '{credit_id}' not found among eligible credits",
            }
        target = matches[0]

    used_pct = float(before.primary_used_pct)
    eff_min_used_pct = (
        min(min_used_pct, MANUAL_REDEEM_MIN_USED_PCT)
        if before.ordinary_usage_allowed is False
        else min_used_pct
    )
    if used_pct < eff_min_used_pct and not force:
        return {
            "ok": False,
            "tx_state": "FAILED",
            "error": (
                f"Refusing to redeem while usedPercent is {used_pct:.0f}% "
                f"(< required floor {eff_min_used_pct:.0f}%). Target voucher expires {fmt_ts(target.expires_at)}."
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
            return {"ok": False, "tx_state": "ABORTED_AUTH_REVOKED", "error": auth_msg}

    idem = str(uuid.uuid4())
    tx_id = f"tx_{uuid.uuid4().hex[:12]}"
    t_prep = time.time()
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
        "created_at": t_prep,
        "updated_at": t_prep,
    }
    txs.append(tx_rec)
    _save_consume_tx_unlocked(root, txs, now=t_prep)

    # Persist SENT with fsync BEFORE calling consume RPC (R1-16)
    t_sent = time.time()
    tx_rec["state"] = "SENT"
    tx_rec["sent_at"] = t_sent
    tx_rec["updated_at"] = t_sent
    _save_consume_tx_unlocked(root, txs, now=t_sent)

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

    t_done = time.time()
    tx_rec["state"] = tx_state
    tx_rec["detail"] = detail
    tx_rec["updated_at"] = t_done
    if tx_state == "CONFIRMED":
        tx_rec["confirmed_at"] = t_done
    # Durable fsync BEFORE audit append: cooldown is derived from consume_tx.json itself (R1-16)!
    _save_consume_tx_unlocked(root, txs, now=t_done)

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
    try:
        record_auto_redeem_audit(result, accounts_root=root)
    except OSError:
        pass
    return result


def redeem_voucher(
    alias: str,
    *,
    accounts_root: Optional[Path] = None,
    credit_id: Optional[str] = None,
    dry_run: bool = False,
    force: bool = False,
) -> Dict[str, Any]:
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
            min_used_pct=MANUAL_REDEEM_MIN_USED_PCT,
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
    respect_manual_override: bool = True,
    require_free: bool = False,
    excluded_aliases: Optional[set[str]] = None,
    desktop_pin: Optional[str] = None,
    reservation_kind: Optional[str] = None,
    requested_model: Optional[str] = None,
) -> Tuple[Optional[ScoredAccount], List[ScoredAccount], Optional[Dict[str, Any]], Optional[str]]:
    """Select an account. Retries exclude rejected identities and never consume vouchers."""
    if excluded_aliases is not None and (
        not isinstance(excluded_aliases, (set, frozenset))
        or any(not isinstance(a, str) or not a.strip() for a in excluded_aliases)
    ):
        raise ValueError("excluded_aliases must be a set of account aliases")
    excluded = set(excluded_aliases or ())
    if desktop_pin is not None:
        if not desktop_pin:
            return None, [], None, None
        require_free = True
        backup_policy = None
    if excluded:
        backup_policy = None
    strict_headroom = reserve or require_free or bool(excluded)
    root, _ = resolve_effective_accounts_root(accounts_root or get_accounts_root())
    snaps, snap_gens = _probe_all_with_generations(root, use_cache=use_cache)
    if not snaps:
        return None, [], None, None

    auto_redeem_event: Optional[Dict[str, Any]] = None

    with pool_lock(root):
        # Reject stale generation snapshots before admission (R1-11): re-probe invalidated aliases!
        with cache_lock(root):
            cur_gens = dict(_load_cache_doc_unlocked(root).get("generations") or {})
        stale_aliases = [
            s.alias for s in snaps if int(cur_gens.get(s.alias, 0)) != int(snap_gens.get(s.alias, 0))
        ]
        if stale_aliases:
            snaps, snap_gens = _probe_all_with_generations(root, use_cache=False)

        # Status reads should continue to show the actual quota for all profiles.
        blocked = _excluded_quota_aliases_unlocked(root, snaps, excluded) if strict_headroom else set()
        if requested_model and model_requires_paid_plan(requested_model):
            # Exclude ChatGPT free-plan profiles for paid-only models (e.g. gpt-6.3-astra)
            # unless the caller explicitly pinned that exact profile via force_alias.
            for s in snaps:
                if not is_plan_compatible_with_model(s.plan_type, requested_model):
                    if not force_alias or (force_alias != s.alias and force_alias != s.email):
                        blocked.add(s.alias)

        if backup_policy and backup_policy.enabled:
            redeem_override = get_manual_override(root) if respect_manual_override else None
            if redeem_override:
                if redeem_override.get("mode") == "strict" and redeem_override.get("alias") in blocked:
                    return None, [], None, None
                # Don't resurrect a stale inherited alias on this call after an automatic unpin.
                force_alias = None

            def _eval_redeem(
                cur_snaps: Sequence[AccountSnapshot],
                cur_txs: Sequence[Dict[str, Any]],
            ) -> Tuple[Optional[AutoRedeemDecision], str]:
                if blocked:
                    # Retain the full pool for the recovery and demand checks.
                    cur_snaps = [
                        dataclasses.replace(s, reset_credits=[]) if s.alias in blocked else s
                        for s in cur_snaps
                    ]
                if force_alias:
                    return evaluate_backup_auto_redeem(
                        cur_snaps,
                        policy=backup_policy,
                        expected_demand_windows=expected_demand_windows,
                        now=time.time(),
                        tx_journal=cur_txs,
                        allowed_aliases=[force_alias],
                    )
                if redeem_override:
                    pin_alias = str(redeem_override.get("alias") or "")
                    pin_mode = str(redeem_override.get("mode") or "priority")
                    dec_pin, note_pin = evaluate_backup_auto_redeem(
                        cur_snaps,
                        policy=backup_policy,
                        expected_demand_windows=expected_demand_windows,
                        now=time.time(),
                        tx_journal=cur_txs,
                        allowed_aliases=[pin_alias],
                    )
                    if dec_pin is not None:
                        return dec_pin, note_pin
                    # Even while pinned to another account, NEVER let any peer's voucher die in its final last-chance window!
                    dec_lc, note_lc = evaluate_backup_auto_redeem(
                        cur_snaps,
                        policy=backup_policy,
                        expected_demand_windows=expected_demand_windows,
                        now=time.time(),
                        tx_journal=cur_txs,
                        allowed_aliases=None,
                        last_chance_only=True,
                    )
                    if dec_lc is not None:
                        return dec_lc, note_lc
                    if pin_mode == "strict":
                        return None, note_pin
                    pin_has_free = any(
                        s.alias == pin_alias
                        and s.error is None
                        and s.ordinary_usage_allowed is not False
                        and s.primary_used_pct is not None
                        and _is_finite_number(s.primary_used_pct)
                        and float(s.primary_used_pct) <= (100.0 - FREE_SINGLE_FLIGHT_MIN_REMAINING * 100.0) + 1e-9
                        for s in cur_snaps
                    )
                    if pin_has_free:
                        return None, f"manual override '{pin_alias}' still has free headroom"
                return evaluate_backup_auto_redeem(
                    cur_snaps,
                    policy=backup_policy,
                    expected_demand_windows=expected_demand_windows,
                    now=time.time(),
                    tx_journal=cur_txs,
                    allowed_aliases=None,
                )

            # Always re-probe ENTIRE pool inside pool_lock before deciding automatic consume (R1-01)!
            try:
                txs = _load_consume_tx_strict_unlocked(root)
            except JournalCorruptionError as exc:
                txs = []
                auto_redeem_event = {
                    "ok": False,
                    "dry_run": dry_run_backup,
                    "tx_state": "FROZEN_CORRUPT_JOURNAL",
                    "error": str(exc),
                }
            else:
                if _reconcile_prepared_txs_unlocked(txs):
                    _save_consume_tx_unlocked(root, txs)

                # Quick pre-check before forcing full-pool live re-probe under lock
                pre_dec, _ = _eval_redeem(snaps, txs)
                if pre_dec is not None:
                    ok_auth_pre, auth_msg_pre = _verify_auth_epoch_unlocked(
                        root,
                        workspace_cwd=workspace_cwd,
                        expected_auth_epoch=expected_auth_epoch,
                        now=time.time(),
                    )
                    if not ok_auth_pre:
                        auto_redeem_event = {
                            "ok": False,
                            "dry_run": dry_run_backup,
                            "tx_state": "ABORTED_AUTH_REVOKED",
                            "error": auth_msg_pre,
                        }
                    else:
                        if not dry_run_backup:
                            # Fresh full-pool probe strictly INSIDE pool.lock (R1-01)
                            snaps, snap_gens = _probe_all_with_generations(root, use_cache=False)
                        txs = _load_consume_tx_strict_unlocked(root)
                        decision, _ = _eval_redeem(snaps, txs)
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
                                    def _exact_binding_recheck(fresh_snap: AccountSnapshot) -> Tuple[bool, str]:
                                        # Bind exact (alias, trigger, voucher.id) on fresh candidate + in-lock peers (R1-01)
                                        merged_snaps = [
                                            fresh_snap if s.alias == fresh_snap.alias else s for s in snaps
                                        ]
                                        dec2, note2 = _eval_redeem(
                                            merged_snaps,
                                            _load_consume_tx_strict_unlocked(root),
                                        )
                                        if dec2 is None:
                                            return False, f"fresh recheck invalidated auto-redeem: {note2}"
                                        if (
                                            dec2.alias != decision.alias
                                            or dec2.trigger != decision.trigger
                                            or dec2.voucher.id != decision.voucher.id
                                        ):
                                            return (
                                                False,
                                                f"decision changed under lock: expected=({decision.alias},{decision.trigger},{decision.voucher.id}) "
                                                f"vs actual=({dec2.alias},{dec2.trigger},{dec2.voucher.id})",
                                            )
                                        return True, "ok"

                                    # Trigger C rechecks both time windows with
                                    # the fresh snapshot under the same lock.
                                    eff_tx_min_used_pct = (
                                        0.0
                                        if decision.trigger == "LAST_CHANCE_VOUCHER_RESCUE"
                                        else backup_policy.min_used_pct_for_redeem
                                    )
                                    res = _execute_redeem_tx_unlocked(
                                        root,
                                        alias=decision.alias,
                                        home=home,
                                        credit_id=decision.voucher.id,
                                        min_used_pct=eff_tx_min_used_pct,
                                        dry_run=False,
                                        force=False,
                                        source="auto",
                                        trigger=decision.trigger,
                                        workspace_cwd=workspace_cwd,
                                        expected_auth_epoch=expected_auth_epoch,
                                        before_hook=before_consume_hook,
                                        policy_check_fn=_exact_binding_recheck,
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
                                        if (
                                            redeem_override
                                            and redeem_override.get("until_redeem")
                                            and decision.alias == redeem_override.get("alias")
                                            and _clear_redeemed_override(root, redeem_override)
                                        ):
                                            auto_redeem_event["manual_override_cleared"] = True
                                        snaps, snap_gens = _probe_all_with_generations(root, use_cache=False)

        now = time.time()
        reserved_map = _active_reserved_by_alias_unlocked(root, now)
        # Read the operator's choice after all slow probes and redemption RPCs. No
        # contexts.lock spans those calls. A new pin still wins this admission.
        manual_override = get_manual_override(root) if respect_manual_override else None
        effective_desktop_pin = None if manual_override is not None else desktop_pin
        if effective_desktop_pin is not None:
            if effective_desktop_pin in blocked:
                return None, [], None, None
            snaps = [s for s in snaps if s.alias == effective_desktop_pin and s.account_id]
            if not snaps:
                return None, [], None, None
        if (manual_override and manual_override.get("mode") == "strict"
                and manual_override.get("alias") in blocked):
            return None, [], auto_redeem_event, None
        admission_alias = None if manual_override else (effective_desktop_pin or force_alias)
        if blocked:
            if admission_alias and (admission_alias in blocked or any(
                s.alias in blocked and s.email == admission_alias for s in snaps
            )):
                admission_alias = None
            snaps = [s for s in snaps if s.alias not in blocked]
        tail_limit_pct = (
            max(CREDITS_GUARD_USED_PCT, float(backup_policy.min_used_pct_for_redeem))
            if (backup_policy and backup_policy.enabled)
            else 100.0
        )
        best, ranked = pick_best_account(
            snaps,
            now=now,
            job_size=job_size,
            force_alias=admission_alias,
            reserved_by_alias=reserved_map,
            strict_headroom=strict_headroom,
            voucher_tail_limit_pct=tail_limit_pct,
        )
        if (blocked or effective_desktop_pin is not None) and best and best.tier != 1:
            # An inherited force_alias must not bypass free-headroom admission.
            best = None
        if manual_override is not None:
            best, ranked = _apply_manual_override_to_ranking(
                ranked,
                manual_override,
                strict_headroom=strict_headroom,
            )
        # Quiet-Window Account Stickiness: never switch away from the currently active account mid-burst
        # (e.g. between two consecutive benchmark questions or while another Codex CLI task is in flight)
        # as long as the active account still has Tier-1 free headroom (including right after an in-place auto-redeem!).
        # Account rotation happens cleanly only during a quiet window (0 live tasks + idle >= quiet_sec,
        # e.g. during Web 6 Pro review), OR if the active account is genuinely out of Tier-1 free headroom.
        # For manual override:
        #   - transition="next-gap" (default): smooth per-call gear-shift (never kills running jobs or
        #     breaks active resume threads; each new fresh call shifts cleanly onto the pinned account).
        #   - transition="quiet-window": waits for a pool-wide quiet gap (0 in-flight + idle >= quiet_sec)
        #     or old-account exhaustion before shifting new calls onto the pinned account.
        allow_quiet_stickiness = (
            strict_headroom
            and not admission_alias
            and best is not None
            and (
                manual_override is None
                or str(manual_override.get("transition") or "next-gap") == "quiet-window"
            )
        )
        if allow_quiet_stickiness:
            quiet_sec = _get_quiet_switch_window_sec()
            active_rec = _read_active_account_unlocked(root)
            sticky_alias = str(active_rec.get("alias") or "").strip()
            last_act = float(active_rec.get("last_activity_at") or 0.0)
            any_in_flight = any(v > 0.0 for v in reserved_map.values())
            in_burst = any_in_flight or (quiet_sec > 0.0 and last_act > 0.0 and (now - last_act) < quiet_sec)
            if sticky_alias and in_burst and best.snapshot.alias != sticky_alias:
                sticky_scored = next((r for r in ranked if r.snapshot.alias == sticky_alias), None)
                if sticky_scored is not None and sticky_scored.tier == 1:
                    best = sticky_scored

        reservation_id: Optional[str] = None
        if reserve and best is not None and best.tier == 1:
            job_cost = JOB_SIZE_COSTS.get(job_size, JOB_SIZE_COSTS["medium"])
            reservation_id = _create_reservation_unlocked(
                root,
                alias=best.snapshot.alias,
                cost=job_cost,
                now=now,
                isolated=effective_desktop_pin is not None,
                kind=reservation_kind,
            )

    return best, ranked, auto_redeem_event, reservation_id


def rescue_expiring_vouchers(
    accounts_root: Optional[Path] = None,
    *,
    dry_run: bool = False,
    last_chance_minutes: Optional[float] = None,
    min_used_pct: Optional[float] = None,
    min_reset_hours: Optional[float] = None,
    force_probe: bool = False,
    timer_tick: bool = False,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Zero-overhead proactive last-chance rescue for vouchers about to expire (Trigger C).

    Checks local quota_cache.json first; if every discovered account's cached earliest voucher
    expires beyond `max(120, 2 * last_chance_minutes)` minutes (and cache is <= 60 min old),
    exits immediately with 0 network probes. Otherwise acquires pool_lock, probes fresh, and
    rescues eligible accounts. The final 10 minutes within the enabled window
    require no minimum demand, usage or natural reset distance.
    """
    root = accounts_root or get_accounts_root()
    t_now = time.time() if now is None else float(now)
    discovered = dict(discover_accounts(root))
    if not discovered:
        return {"ok": True, "action": "noop_no_accounts", "probed_live": False, "rescued": []}

    pool_ctx = get_pool_auto_redeem_policy(root)
    if not pool_ctx or not pool_ctx.get("authorized"):
        return {
            "ok": True,
            "action": "noop_pool_policy_disabled",
            "probed_live": False,
            "rescued": [],
        }

    policy = BackupAutoRedeemPolicy.from_dict(pool_ctx.get("backup_auto_redeem"))
    if not policy.enabled:
        return {
            "ok": True,
            "action": "noop_pool_policy_disabled",
            "probed_live": False,
            "rescued": [],
        }
    if last_chance_minutes is not None:
        policy.last_chance_voucher_minutes = max(0.0, float(last_chance_minutes))
    if min_used_pct is not None:
        policy.last_chance_min_used_pct = max(1.0, float(min_used_pct))
    if min_reset_hours is not None:
        policy.last_chance_min_natural_reset_hours = max(0.0, float(min_reset_hours))

    if policy.last_chance_voucher_minutes <= 0.0:
        return {"ok": True, "action": "noop_last_chance_disabled", "probed_live": False, "rescued": []}

    lookahead_min = max(120.0, policy.last_chance_voucher_minutes * 2.0)

    # Fast zero-network cache check so periodic timer runs cost 0 probes when no voucher is close to dying
    if not force_probe:
        with cache_lock(root):
            doc = _load_cache_doc_unlocked(root)
            entries = doc.get("entries") or {}
        cache_complete = True
        oldest_age = 0.0
        earliest_exp_min: Optional[float] = None
        for alias in discovered:
            raw = entries.get(alias)
            if not isinstance(raw, dict):
                cache_complete = False
                break
            fetched_at = float(raw.get("fetched_at") or 0.0)
            oldest_age = max(oldest_age, t_now - fetched_at)
            if t_now - fetched_at > 3600.0:
                cache_complete = False
                break
            if raw.get("error"):
                cache_complete = False
                break
            for v in (raw.get("reset_credits") or raw.get("vouchers") or []):
                if not isinstance(v, dict):
                    continue
                if str(v.get("status") or "").lower() != "available":
                    continue
                exp = v.get("expires_at")
                if exp is not None and _is_finite_number(exp):
                    mins = (float(exp) - t_now) / 60.0
                    if mins > 0.0:
                        earliest_exp_min = mins if earliest_exp_min is None else min(earliest_exp_min, mins)
        # A calendar tick every minute gives multiple retries near expiry.
        # Outside the deadline keep the previous ten-minute probe cadence.
        if (timer_tick and oldest_age < 600 and int(t_now // 60) % 10 and earliest_exp_min is not None
                and earliest_exp_min > FINAL_RESCUE_MINUTES):
            lookahead_min = FINAL_RESCUE_MINUTES
        if cache_complete and (earliest_exp_min is None or earliest_exp_min > lookahead_min):
            return {
                "ok": True,
                "action": "noop_no_imminent_voucher",
                "probed_live": False,
                "earliest_voucher_minutes": round(earliest_exp_min, 1) if earliest_exp_min is not None else None,
                "lookahead_minutes": lookahead_min,
                "rescued": [],
            }

    auth_epoch = int(pool_ctx["auth_epoch"]) if pool_ctx.get("auth_epoch") is not None else None
    rescued: List[Dict[str, Any]] = []
    skipped_reasons: List[str] = []

    with pool_lock(root):
        try:
            txs = _load_consume_tx_strict_unlocked(root)
        except JournalCorruptionError as exc:
            return {
                "ok": False,
                "action": "frozen_corrupt_journal",
                "probed_live": False,
                "error": str(exc),
                "rescued": [],
            }
        if _reconcile_prepared_txs_unlocked(txs):
            _save_consume_tx_unlocked(root, txs)

        ok_auth, auth_msg = _verify_auth_epoch_unlocked(
            root,
            workspace_cwd=POOL_WILDCARD_KEY,
            expected_auth_epoch=auth_epoch,
            now=t_now,
        )
        if not ok_auth:
            return {
                "ok": False,
                "action": "aborted_auth_revoked",
                "probed_live": False,
                "error": auth_msg,
                "rescued": [],
            }

        snaps, _ = _probe_all_with_generations(root, use_cache=False)
        attempted_aliases: set[str] = set()
        for _ in range(len(snaps)):
            cur_t = time.time() if now is None else float(now)
            txs = _load_consume_tx_strict_unlocked(root)
            remaining_aliases = [s.alias for s in snaps if s.alias not in attempted_aliases]
            if not remaining_aliases:
                break
            decision, note = evaluate_backup_auto_redeem(
                snaps,
                policy=policy,
                expected_demand_windows=0.0,
                now=cur_t,
                tx_journal=txs,
                allowed_aliases=remaining_aliases,
                last_chance_only=True,
            )
            if decision is None:
                skipped_reasons.append(note)
                break
            attempted_aliases.add(decision.alias)
            home = discovered.get(decision.alias)
            if home is None:
                continue
            if dry_run:
                rescued.append({"ok": True, "dry_run": True, "decision": decision.to_dict()})
                continue

            def _recheck_lc(fresh_snap: AccountSnapshot, _dec: AutoRedeemDecision = decision) -> Tuple[bool, str]:
                merged = [fresh_snap if s.alias == fresh_snap.alias else s for s in snaps]
                d2, n2 = evaluate_backup_auto_redeem(
                    merged,
                    policy=policy,
                    expected_demand_windows=0.0,
                    now=time.time() if now is None else float(now),
                    tx_journal=_load_consume_tx_strict_unlocked(root),
                    allowed_aliases=[_dec.alias],
                    last_chance_only=True,
                )
                if d2 is None or d2.voucher.id != _dec.voucher.id or d2.trigger != _dec.trigger:
                    return False, f"fresh recheck invalidated last-chance rescue: {n2}"
                return True, "ok"

            res = _execute_redeem_tx_unlocked(
                root,
                alias=decision.alias,
                home=home,
                credit_id=decision.voucher.id,
                min_used_pct=0.0,  # _recheck_lc enforces the fresh time-dependent floor
                dry_run=False,
                force=False,
                source="auto",
                trigger=decision.trigger,
                workspace_cwd=POOL_WILDCARD_KEY,
                expected_auth_epoch=auth_epoch,
                policy_check_fn=_recheck_lc,
            )
            rescued.append(
                {
                    "ok": bool(res.get("ok")),
                    "dry_run": False,
                    "alias": decision.alias,
                    "decision": decision.to_dict(),
                    "redeem_result": res,
                }
            )
            if res.get("ok"):
                snaps, _ = _probe_all_with_generations(root, use_cache=False)

    return {
        "ok": all(bool(r.get("ok")) for r in rescued) if rescued else True,
        "action": "rescued" if rescued else "checked_none_eligible",
        "probed_live": True,
        "rescued": rescued,
        "notes": skipped_reasons,
    }


# ─── Multi-Day Global MILP Planner (R1-14: Dual-Window + 50% Redeem Floor) ──

def plan_schedule(
    snapshots: Sequence[AccountSnapshot],
    *,
    now: Optional[float] = None,
    daily_load: float = 0.8,
    horizon_days: int = 7,
    slot_hours: int = 6,
) -> Dict[str, Any]:
    """Solve exact discrete-time MILP enforcing ordinary eligibility, dual windows, & 50% redeem floor."""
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
    min_redeem_used = MANUAL_REDEEM_MIN_USED_PCT / 100.0  # 0.50 executable manual floor (R1-14)

    # Blocked accounts (`ordinary_usage_allowed is False`) have 0 free capacity across horizon (conservative, R1-14)
    acc_vouchers: List[List[ResetCredit]] = [
        ([] if s.ordinary_usage_allowed is False else _available_vouchers(s, t_now))
        for s in valid
    ]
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
        if snap.ordinary_usage_allowed is False:
            continue  # Do not assume resets clear unknown ordinary_usage_allowed=False blocks (R1-14)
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

    for i, snap in enumerate(valid):
        c[idx_u[(i, n_slots - 1)]] = 0.25
        for s in range(n_slots):
            c[idx_x_pre[(i, s)]] = 1e-4 * i
            c[idx_x_post[(i, s)]] = 1e-4 * i + 1e-5
            if snap.ordinary_usage_allowed is False:
                ub[idx_x_pre[(i, s)]] = 0.0
                ub[idx_x_post[(i, s)]] = 0.0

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
                # Executable manual voucher floor: u_prev + x_pre >= 0.50 * sum(y) (R1-14)
                floor_terms: Dict[int, float] = {idx_x_pre[(i, s)]: 1.0}
                for yv in y_in_slot:
                    floor_terms[yv] = -min_redeem_used
                if s == 0:
                    add_row(floor_terms, -u0, np.inf)
                else:
                    floor_terms[idx_u[(i, s - 1)]] = 1.0
                    add_row(floor_terms, 0.0, np.inf)

            if s == 0:
                add_row({idx_x_pre[(i, s)]: 1.0}, 0.0, max(0.0, 1.0 - u0))
            else:
                add_row({idx_u[(i, s - 1)]: 1.0, idx_x_pre[(i, s)]: 1.0}, -np.inf, 1.0)

            if has_secondary[i]:
                if s == 0:
                    add_row({idx_x_pre[(i, s)]: 1.0}, 0.0, max(0.0, 1.0 - u2_0))
                else:
                    add_row({idx_u2[(i, s - 1)]: 1.0, idx_x_pre[(i, s)]: 1.0}, -np.inf, 1.0)

            if not (is_nat or is_sec_nat):
                post_terms: Dict[int, float] = {idx_x_post[(i, s)]: 1.0}
                for yv in y_in_slot:
                    post_terms[yv] = -1.0
                add_row(post_terms, -np.inf, 0.0)

            add_row({idx_u[(i, s)]: 1.0, idx_x_post[(i, s)]: -1.0}, 0.0, np.inf)
            if is_nat:
                # Exact reset equality: u[i, s] == x_post[i, s] (no phantom usage inflation, R1-14)
                add_row({idx_u[(i, s)]: 1.0, idx_x_post[(i, s)]: -1.0}, -np.inf, 0.0)
            else:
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

                # Tight upper bounds preventing solver from inflating phantom u to bypass 50% redeem floor (R1-14)
                ub_no_redeem: Dict[int, float] = {
                    idx_u[(i, s)]: 1.0,
                    idx_x_pre[(i, s)]: -1.0,
                    idx_x_post[(i, s)]: -1.0,
                }
                if s == 0:
                    add_row(ub_no_redeem, -np.inf, u0)
                else:
                    ub_no_redeem[idx_u[(i, s - 1)]] = -1.0
                    add_row(ub_no_redeem, -np.inf, 0.0)

                if y_in_slot:
                    ub_on_redeem: Dict[int, float] = {
                        idx_u[(i, s)]: 1.0,
                        idx_x_post[(i, s)]: -1.0,
                    }
                    for yv in y_in_slot:
                        ub_on_redeem[yv] = 1.0
                    add_row(ub_on_redeem, -np.inf, 1.0)

            if has_secondary[i]:
                add_row({idx_u2[(i, s)]: 1.0, idx_x_post[(i, s)]: -1.0}, 0.0, np.inf)
                if is_sec_nat:
                    add_row({idx_u2[(i, s)]: 1.0, idx_x_post[(i, s)]: -1.0}, -np.inf, 0.0)
                else:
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

                    ub2_no_redeem: Dict[int, float] = {
                        idx_u2[(i, s)]: 1.0,
                        idx_x_pre[(i, s)]: -1.0,
                        idx_x_post[(i, s)]: -1.0,
                    }
                    if s == 0:
                        add_row(ub2_no_redeem, -np.inf, u2_0)
                    else:
                        ub2_no_redeem[idx_u2[(i, s - 1)]] = -1.0
                        add_row(ub2_no_redeem, -np.inf, 0.0)

                    if y_in_slot:
                        ub2_on_redeem: Dict[int, float] = {
                            idx_u2[(i, s)]: 1.0,
                            idx_x_post[(i, s)]: -1.0,
                        }
                        for yv in y_in_slot:
                            ub2_on_redeem[yv] = 1.0
                        add_row(ub2_on_redeem, -np.inf, 1.0)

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

def _print_status_table(
    ranked: Sequence[ScoredAccount],
    job_size: str,
    now: float,
    *,
    manual_override: Optional[Dict[str, Any]] = None,
) -> None:
    print(f"Codex Multi-Account Quota & Voucher Optimizer  [job_size={job_size}, now={fmt_ts(now)}]")
    if manual_override:
        exp_part = (
            f", expires={fmt_ts(manual_override.get('expires_at'))}"
            if manual_override.get("expires_at")
            else ""
        )
        print(
            f"MANUAL OVERRIDE ACTIVE: {manual_override.get('alias')} ({manual_override.get('email') or '-'}) "
            f"[mode={manual_override.get('mode', 'priority')}, transition={manual_override.get('transition', 'next-gap')}, "
            f"until_redeem={bool(manual_override.get('until_redeem'))}{exp_part}]"
            f"  (run 'unpin' to restore auto)"
        )
    print("-" * 118)
    print(
        f"{'#':<2} {'Alias':<15} {'Email':<22} {'Used':>5} {'Rem':>5} "
        f"{'NatReset':<11} {'Vch':>3} {'NextVchExp':<12} {'Credits':>9} {'Status':<19}"
    )
    print("-" * 118)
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
            f"{fmt_ts(snap.primary_resets_at):<11} {len(avail):>3} {v_exp:<12} {cred_s:>9} {s.tier_label:<19}"
        )
    print("-" * 118)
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
    p_status.add_argument("--fresh", action="store_true")
    p_status.add_argument("--json", action="store_true", dest="as_json")

    p_pick = sub.add_parser("pick", help="Pick the single best account for the next job")
    p_pick.add_argument("--size", choices=list(JOB_SIZE_COSTS), default="medium")
    p_pick.add_argument("--account", default=None)
    p_pick.add_argument("--fresh", action="store_true")
    p_pick.add_argument("--workspace", default=None, help="Authorized workspace directory for --backup-auto-redeem")
    p_pick.add_argument("--backup-auto-redeem", action="store_true")
    p_pick.add_argument("--dry-run-backup", action="store_true")
    p_pick.add_argument("--expected-demand", type=float, default=0.5)
    p_pick.add_argument("--min-reset-hours", type=float, default=24.0)
    p_pick.add_argument("--min-candidate-reset-hours", type=float, default=36.0)
    p_pick.add_argument("--rescue-imminent-hours", type=float, default=120.0)
    p_pick.add_argument("--json", action="store_true", dest="as_json")

    p_pin = sub.add_parser("pin", help="Force-pin global Codex routing to a specific account alias or email (or inspect current pin)")
    p_pin.add_argument("alias", nargs="?", default=None, help="Account alias or email (e.g. acct-a or alice@example.com). Omit to inspect current pin.")
    p_pin.add_argument("--mode", choices=["priority", "strict"], default="priority", help="priority: force while Tier-1 free, safely spill over instead of burning paid credits; strict: never spill to another account (fail-closed if no Tier-1 free)")
    p_pin.add_argument("--transition", choices=["next-gap", "quiet-window"], default="next-gap", help="next-gap (default): smooth per-service gear-shift on each next fresh call (never kills running jobs or breaks resume threads); quiet-window: wait for pool-wide idle gap before shifting waves")
    p_pin.add_argument("--until-redeem", action="store_true", help="Automatically unpin once a voucher redemption is CONFIRMED on the pinned account")
    p_pin.add_argument("--expires-hours", type=float, default=None, help="Optional auto-expiry duration in hours")
    p_pin.add_argument("--note", default="", help="Optional human note recorded in manual_override.json")

    sub.add_parser("unpin", help="Clear global manual account pin and restore automatic optimization")

    p_pp = sub.add_parser("pool-policy", help="Enable, disable, inspect pool-wide auto-redeem policy, or clear a workspace override")
    p_pp.add_argument("action", choices=["enable", "disable", "status", "clear-workspace"])
    p_pp.add_argument("--workspace", default=None, help="Workspace path to clear when action=clear-workspace (defaults to cwd)")
    p_pp.add_argument("--rescue-hours", type=float, default=120.0, help="Auto-redeem earliest voucher expiring within N hours when account reaches 0%% free (default 120h = 5 days)")
    p_pp.add_argument("--min-used-pct", type=float, default=100.0, help="Minimum usedPercent before auto-redeem (default 100%% = fully consumed)")
    p_pp.add_argument("--min-candidate-reset-hours", type=float, default=36.0)
    p_pp.add_argument("--min-all-reset-hours", type=float, default=24.0)
    p_pp.add_argument("--cooldown-hours", type=float, default=6.0)
    p_pp.add_argument("--expected-demand", type=float, default=1.0)

    p_run = sub.add_parser("run", help="Run codex via unified fail-closed routed wrapper")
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

    p_rescue = sub.add_parser(
        "rescue-expiring",
        help="Rescue expiring vouchers. Final 10 minutes within the enabled window have no usage or reset-time floor.",
    )
    p_rescue.add_argument("--minutes", type=float, default=None, help="Last-chance expiry window in minutes (default 30)")
    p_rescue.add_argument("--min-used-pct", type=float, default=None, help="Usage floor before the final 10 minutes (default 50)")
    p_rescue.add_argument("--min-reset-hours", type=float, default=None, help="Reset distance floor before the final 10 minutes (default 12h)")
    p_rescue.add_argument("--timer-tick", action="store_true", help="Minute timer with compact, non-identifying journal output")
    p_rescue.add_argument("--dry-run", action="store_true")
    p_rescue.add_argument("--force-probe", action="store_true", help="Bypass local cache lookahead and force live probe")

    p_sync = sub.add_parser("sync-config", help="Copy non-secret ~/.codex/config.toml settings into isolated homes")
    p_sync.add_argument("--source", default=None)
    p_sync.add_argument("--force", action="store_true")

    args = parser.parse_args(argv)
    root = get_accounts_root(args.accounts_root)

    if args.cmd == "pin":
        if not args.alias:
            cur = get_manual_override(root)
            print(json.dumps({"ok": True, "manual_override": cur}, indent=2, ensure_ascii=False))
            return 0
        rec = set_manual_override(
            args.alias,
            accounts_root=root,
            mode=args.mode,
            transition=args.transition,
            until_redeem=bool(args.until_redeem),
            expires_hours=args.expires_hours,
            note=args.note,
        )
        print(json.dumps({"ok": True, "manual_override": rec}, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "unpin":
        res = clear_manual_override(root)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "pool-policy":
        if args.action == "status":
            cur = get_pool_auto_redeem_policy(root)
            print(json.dumps({"ok": True, "pool_policy": cur}, indent=2, ensure_ascii=False))
            return 0
        if args.action == "clear-workspace":
            res = clear_workspace_loop_context(args.workspace or os.getcwd(), accounts_root=root)
            print(json.dumps(res, indent=2, ensure_ascii=False))
            return 0
        if args.action == "disable":
            res = set_pool_auto_redeem_policy(root, enabled=False)
            print(json.dumps({"ok": True, "pool_policy": res}, indent=2, ensure_ascii=False))
            return 0
        res = set_pool_auto_redeem_policy(
            root,
            enabled=True,
            rescue_imminent_voucher_hours=float(args.rescue_hours),
            min_used_pct_for_redeem=float(args.min_used_pct),
            min_candidate_natural_reset_hours=float(args.min_candidate_reset_hours),
            min_all_natural_reset_hours=float(args.min_all_reset_hours),
            cooldown_hours=float(args.cooldown_hours),
            expected_demand_windows=float(args.expected_demand),
        )
        print(json.dumps({"ok": True, "pool_policy": res}, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "sync-config":
        res = sync_configs(
            accounts_root=root,
            source_config=Path(args.source) if args.source else None,
            force=args.force,
        )
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("ok") else 1

    if args.cmd == "rescue-expiring":
        res = rescue_expiring_vouchers(
            accounts_root=root,
            dry_run=bool(args.dry_run),
            last_chance_minutes=args.minutes,
            min_used_pct=args.min_used_pct,
            min_reset_hours=args.min_reset_hours,
            force_probe=bool(args.force_probe),
            timer_tick=args.timer_tick,
        )
        if args.timer_tick:
            print(json.dumps(dict(ok=res["ok"], action=res["action"], probed_live=res["probed_live"],
                                  outcomes=[v.get("redeem_result", {}).get("tx_state", "DRY_RUN")
                                            for v in res["rescued"]])))
            return 0 if res["ok"] else 1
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
        override = get_manual_override(root, now=now)
        if override:
            _, ranked = _apply_manual_override_to_ranking(ranked, override, strict_headroom=False)
        if args.as_json:
            print(
                json.dumps(
                    {
                        "now": now,
                        "job_size": args.size,
                        "manual_override": override,
                        "accounts": [r.to_dict() for r in ranked],
                    },
                    indent=2,
                    ensure_ascii=False,
                )
            )
        else:
            _print_status_table(ranked, args.size, now, manual_override=override)
        return 0

    if args.cmd == "pick":
        policy = BackupAutoRedeemPolicy(
            enabled=bool(args.backup_auto_redeem),
            min_all_natural_reset_hours=float(args.min_reset_hours),
            min_candidate_natural_reset_hours=float(args.min_candidate_reset_hours),
            rescue_imminent_voucher_hours=float(args.rescue_imminent_hours),
        )
        ws_cwd = args.workspace or os.getcwd()
        live_ctx = read_active_loop_context(accounts_root=root, cwd=ws_cwd) if args.backup_auto_redeem else None
        auth_epoch = int(live_ctx["auth_epoch"]) if (live_ctx and live_ctx.get("auth_epoch") is not None) else None
        best, ranked, auto_ev, _ = pick_with_backup_auto_redeem(
            root,
            job_size=args.size,
            force_alias=args.account,
            use_cache=not getattr(args, "fresh", False),
            backup_policy=policy if args.backup_auto_redeem else None,
            expected_demand_windows=float(args.expected_demand),
            dry_run_backup=bool(args.dry_run_backup),
            reserve=False,
            workspace_cwd=ws_cwd if live_ctx else None,
            expected_auth_epoch=auth_epoch,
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
        # Delegate to unified fail-closed routed wrapper so resume/fork/reservations/signals are identical (R1-09)!
        import codex_routed_bin  # local import to avoid circularity at module load

        codex_args = list(args.codex_args)
        if codex_args and codex_args[0] == "--":
            codex_args = codex_args[1:]
        prev_env = {
            k: os.environ.get(k)
            for k in ("CODEX_ACCOUNTS_ROOT", "CODEX_ROUTER_ACCOUNT", "CODEX_ROUTER_JOB_SIZE", "CODEX_ROUTER_BACKUP_AUTO_REDEEM", "CODEX_ROUTER_EXPECTED_DEMAND")
        }
        try:
            os.environ["CODEX_ACCOUNTS_ROOT"] = str(root)
            if args.account:
                os.environ["CODEX_ROUTER_ACCOUNT"] = args.account
            if args.size:
                os.environ["CODEX_ROUTER_JOB_SIZE"] = args.size
            if args.backup_auto_redeem:
                os.environ["CODEX_ROUTER_BACKUP_AUTO_REDEEM"] = "1"
                os.environ["CODEX_ROUTER_EXPECTED_DEMAND"] = str(args.expected_demand)
            return codex_routed_bin.main(codex_args)
        finally:
            for k, v in prev_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
