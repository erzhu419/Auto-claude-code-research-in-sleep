#!/usr/bin/env python3
"""Multi-account Codex quota & reset-voucher optimizer and router.

Zero-interference design:
  - Uses isolated CODEX_HOME directories under ~/.codex-accounts/<alias>/.
  - NEVER writes to ~/.codex/ or C:\\Users\\erzhu\\.codex/.
  - Reads live quota, reset timestamps, reset vouchers (expiresAt), and credits
    through the official `codex app-server --stdio` JSON-RPC protocol
    (`account/read` + `account/rateLimits/read`), consuming zero LLM tokens.
  - Reset voucher redemption (`account/rateLimitResetCredit/consume`) is
    strictly manual via the `redeem` subcommand (never auto-redeemed).

Scheduling algorithms:
  1. Online selection (`pick`):
     - Tier 0: Hard feasibility & paid-credits guard (never overflow into paid
       credits while another account has free included quota).
     - Bucket-EDF across expiry waves: models each account's active window as
       an expiring quota bucket with effective deadline
       d0 = min(resetsAt, next_voucher_expiresAt). Earlier-wave buckets strictly
       precede later-wave buckets.
     - Within the same expiry wave (e.g. multiple accounts sharing a voucher
       expiry wave within 12h):
         * VOUCHER_UNLOCK wave -> SRPT (finish highest usedPercent / smallest
           remaining distance first to lock in full 100% voucher redemption and
           maximize post-reset digestion time), tie-broken by earlier natural
           reset and multi-voucher chain pressure.
         * NATURAL_EXPIRY wave -> highest natural burn-rate r_i / dt_i (drain
           the most expiring quota per unit time first).
     - Cold-account guard: avoids starting an idle unstarted 7d rolling clock
       while already-active windows have expiring quota.
  2. Multi-day global lookahead (`plan`):
     - Exact MILP (via scipy.optimize.milp when available) over discrete time
       slots with pre/post-voucher split variables to maximize free quota +
       expiring voucher utilization and minimize paid-credits overflow.
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import dataclasses
import datetime as dt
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
from typing import Any, Dict, List, Optional, Sequence, Tuple

ACCOUNTS_ROOT_DEFAULT = Path.home() / ".codex-accounts"
CACHE_TTL_DEFAULT_SEC = 60.0
CREDITS_GUARD_USED_PCT = 97.0  # Stop routing normal work to avoid paid credits spill
VOUCHER_FULL_ALERT_PCT = 95.0  # Advise manual redemption once >= 95% used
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


def get_accounts_root(override: Optional[str] = None) -> Path:
    raw = override or os.environ.get("CODEX_ACCOUNTS_ROOT")
    return Path(raw).expanduser() if raw else ACCOUNTS_ROOT_DEFAULT


def get_state_dir(accounts_root: Path) -> Path:
    return accounts_root / "_router_state"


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

    def to_dict(self) -> Dict[str, Any]:
        return {
            "alias": self.snapshot.alias,
            "email": self.snapshot.email,
            "codex_home": self.snapshot.codex_home,
            "tier": self.tier,
            "tier_label": self.tier_label,
            "used_pct": self.snapshot.primary_used_pct,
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
                    "version": "1.0.0",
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
            responses[idx] = resp or {"error": {"message": f"{method} timeout"}}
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


# ─── Cache & Thread Affinity Store ──────────────────────────────────────────

def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}.{uuid.uuid4().hex[:6]}")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def load_cache(accounts_root: Path) -> Dict[str, AccountSnapshot]:
    raw = _read_json(get_state_dir(accounts_root) / "quota_cache.json", {})
    out: Dict[str, AccountSnapshot] = {}
    if isinstance(raw, dict):
        for alias, item in raw.items():
            if isinstance(item, dict):
                try:
                    out[alias] = AccountSnapshot.from_dict(item)
                except Exception:
                    pass
    return out


def save_cache(accounts_root: Path, snapshots: Dict[str, AccountSnapshot]) -> None:
    payload = {alias: snap.to_dict() for alias, snap in snapshots.items()}
    _atomic_write_json(get_state_dir(accounts_root) / "quota_cache.json", payload)


def invalidate_cache(accounts_root: Path, alias: Optional[str] = None) -> None:
    cache_path = get_state_dir(accounts_root) / "quota_cache.json"
    if alias is None:
        try:
            cache_path.unlink()
        except FileNotFoundError:
            pass
        return
    cached = load_cache(accounts_root)
    if alias in cached:
        del cached[alias]
        save_cache(accounts_root, cached)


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
    cached = load_cache(root) if use_cache else {}
    results: Dict[str, AccountSnapshot] = {}
    to_probe: List[Tuple[str, Path]] = []

    for alias, path in discovered:
        c = cached.get(alias)
        if (
            use_cache
            and c is not None
            and c.error is None
            and c.codex_home == str(path)
            and (now - c.fetched_at) <= ttl
        ):
            results[alias] = c
        else:
            to_probe.append((alias, path))

    if to_probe:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(to_probe))) as ex:
            futs = {ex.submit(probe_account, alias, path, timeout): alias for alias, path in to_probe}
            for fut in concurrent.futures.as_completed(futs):
                alias = futs[fut]
                try:
                    results[alias] = fut.result()
                except Exception as exc:
                    results[alias] = AccountSnapshot(
                        alias=alias,
                        codex_home=str(root / alias),
                        fetched_at=time.time(),
                        error=str(exc),
                    )
        merged_cache = dict(cached)
        for alias, snap in results.items():
            if snap.error is None:
                merged_cache[alias] = snap
        save_cache(root, merged_cache)

    return [results[alias] for alias, _ in discovered]


def remember_thread_account(
    thread_id: str,
    alias: str,
    codex_home: str,
    email: Optional[str] = None,
    accounts_root: Optional[Path] = None,
) -> None:
    root = accounts_root or get_accounts_root()
    path = get_state_dir(root) / "thread_accounts.json"
    data = _read_json(path, {})
    if not isinstance(data, dict):
        data = {}
    data[thread_id] = {
        "alias": alias,
        "codex_home": codex_home,
        "email": email,
        "updated_at": time.time(),
    }
    # Cap map size to most recent 2000 threads
    if len(data) > 2000:
        ordered = sorted(data.items(), key=lambda kv: kv[1].get("updated_at", 0.0), reverse=True)[:2000]
        data = dict(ordered)
    _atomic_write_json(path, data)


def lookup_thread_account(
    thread_id: str,
    accounts_root: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    root = accounts_root or get_accounts_root()
    data = _read_json(get_state_dir(root) / "thread_accounts.json", {})
    if isinstance(data, dict):
        entry = data.get(thread_id)
        if isinstance(entry, dict) and entry.get("codex_home"):
            return entry
    return None


# ─── Active Research Loop Context & Backup Auto-Redeem Audit ────────────────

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


def write_active_loop_context(
    context: Dict[str, Any],
    accounts_root: Optional[Path] = None,
) -> Path:
    root = accounts_root or get_accounts_root()
    path = get_state_dir(root) / "active_loop_context.json"
    payload = dict(context)
    payload["updated_at"] = time.time()
    _atomic_write_json(path, payload)
    return path


def read_active_loop_context(
    accounts_root: Optional[Path] = None,
    *,
    max_age_hours: float = 12.0,
    now: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    root = accounts_root or get_accounts_root()
    data = _read_json(get_state_dir(root) / "active_loop_context.json", None)
    if not isinstance(data, dict):
        return None
    t_now = time.time() if now is None else float(now)
    updated = float(data.get("updated_at") or 0.0)
    if (t_now - updated) > max_age_hours * 3600.0:
        return None
    if data.get("status") not in ("active", "running"):
        return None
    return data


def _audit_log_path(accounts_root: Path) -> Path:
    return get_state_dir(accounts_root) / "auto_redeem_audit.jsonl"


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
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return p


def evaluate_backup_auto_redeem(
    snapshots: Sequence[AccountSnapshot],
    *,
    policy: BackupAutoRedeemPolicy,
    expected_demand_windows: float,
    now: Optional[float] = None,
    recent_audits: Optional[Sequence[Dict[str, Any]]] = None,
    accounts_root: Optional[Path] = None,
    credits_guard_pct: float = CREDITS_GUARD_USED_PCT,
) -> Tuple[Optional[AutoRedeemDecision], str]:
    """Evaluate strictly guarded unattended backup auto-redeem conditions.

    Manual reminder remains primary. Automatic redemption triggers ONLY when:
      Trigger A (ALL_ACCOUNTS_EXHAUSTED_BACKUP):
        1. ALL valid accounts have exhausted free included quota (remaining ~0% / used >= 97%
           or ordinary_usage_allowed is False), meaning no human redeemed yet;
        2. Earliest natural reset across ALL accounts is still far away
           (>= policy.min_all_natural_reset_hours) AND candidate's own natural reset
           is >= policy.min_candidate_natural_reset_hours;
        3. Substantial upcoming token demand remains
           (expected_demand_windows >= policy.min_expected_demand_windows);
        4. Candidate has usedPercent >= policy.min_used_pct_for_redeem, holds an available
           voucher, and is not inside anti-runaway cooldown.
      Trigger B (IMMINENT_VOUCHER_DEATH_RESCUE, optional when rescue_imminent_voucher_hours > 0):
        - An account is already drained (used >= 95%), its voucher expires within <= 2h,
          its own natural reset is still >= min_candidate_natural_reset_hours, substantial
          upcoming demand remains, and it is not in cooldown.
    """
    t_now = time.time() if now is None else float(now)
    if not policy.enabled:
        return None, "backup_auto_redeem disabled"
    if expected_demand_windows < policy.min_expected_demand_windows:
        return (
            None,
            f"expected demand {expected_demand_windows:.2f}w < threshold {policy.min_expected_demand_windows:.2f}w",
        )

    valid = [s for s in snapshots if s.error is None and s.primary_used_pct is not None]
    if not valid:
        return None, "no valid account snapshots"

    audits = (
        list(recent_audits)
        if recent_audits is not None
        else load_recent_auto_redeems(accounts_root, now=t_now, within_hours=max(policy.cooldown_hours, 1.0))
    )
    cooldown_cut = t_now - policy.cooldown_hours * 3600.0
    cooled_aliases = {
        str(a.get("alias"))
        for a in audits
        if a.get("ok") and not a.get("dry_run") and float(a.get("timestamp") or 0.0) >= cooldown_cut
    }

    def _reset_hours(snap: AccountSnapshot) -> float:
        if snap.primary_resets_at and snap.primary_resets_at > t_now:
            return (float(snap.primary_resets_at) - t_now) / 3600.0
        return float((snap.primary_window_mins or 10080) / 60.0)

    def _has_free_quota(snap: AccountSnapshot) -> bool:
        if snap.ordinary_usage_allowed is False:
            return False
        return float(snap.primary_used_pct or 0.0) < credits_guard_pct

    min_all_reset_hrs = min(_reset_hours(s) for s in valid)
    all_exhausted = not any(_has_free_quota(s) for s in valid)

    # Trigger A: All accounts at 0% free quota + long natural reset wait + large upcoming workload
    if all_exhausted:
        if min_all_reset_hrs < policy.min_all_natural_reset_hours:
            return (
                None,
                f"all accounts exhausted, but earliest natural reset is only {min_all_reset_hrs:.1f}h away (< {policy.min_all_natural_reset_hours:.1f}h)",
            )
        candidates: List[Tuple[Tuple[Any, ...], AutoRedeemDecision]] = []
        for s in valid:
            if s.alias in cooled_aliases:
                continue
            used = float(s.primary_used_pct or 0.0)
            if used < policy.min_used_pct_for_redeem:
                continue
            avail = _available_vouchers(s, t_now)
            if not avail:
                continue
            cand_reset_hrs = _reset_hours(s)
            if cand_reset_hrs < policy.min_candidate_natural_reset_hours:
                continue
            v0 = avail[0]
            exp_key = float(v0.expires_at) if v0.expires_at is not None else 1e18
            dec = AutoRedeemDecision(
                trigger="ALL_ACCOUNTS_EXHAUSTED_BACKUP",
                alias=s.alias,
                email=s.email,
                voucher=v0,
                used_pct=used,
                candidate_reset_hours=cand_reset_hrs,
                min_all_reset_hours=min_all_reset_hrs,
                expected_demand_windows=expected_demand_windows,
                reason=(
                    f"all {len(valid)} accounts exhausted free quota; earliest natural reset in "
                    f"{min_all_reset_hrs:.1f}h ({cand_reset_hrs:.1f}h for {s.alias}); "
                    f"expected upcoming demand={expected_demand_windows:.2f}w; "
                    f"auto-redeeming {s.alias} ({used:.0f}% used) voucher expiring {fmt_ts(v0.expires_at)}"
                ),
            )
            # Prefer earliest-expiring voucher first, then longest remaining natural reset window
            candidates.append(((exp_key, -cand_reset_hrs, -used, s.alias), dec))
        if candidates:
            candidates.sort(key=lambda item: item[0])
            return candidates[0][1], "triggered_all_exhausted_backup"
        return None, "all accounts exhausted, but no eligible voucher candidate passed reset/cooldown guards"

    # Trigger B: Imminent voucher expiry rescue on an already-drained (>= 95%) account
    if policy.rescue_imminent_voucher_hours > 0.0:
        imminent_candidates: List[Tuple[Tuple[Any, ...], AutoRedeemDecision]] = []
        for s in valid:
            if s.alias in cooled_aliases:
                continue
            used = float(s.primary_used_pct or 0.0)
            if used < policy.min_used_pct_for_redeem:
                continue
            avail = _available_vouchers(s, t_now)
            if not avail or avail[0].expires_at is None:
                continue
            v0 = avail[0]
            hrs_to_exp = (float(v0.expires_at) - t_now) / 3600.0
            if hrs_to_exp > policy.rescue_imminent_voucher_hours:
                continue
            cand_reset_hrs = _reset_hours(s)
            if cand_reset_hrs < policy.min_candidate_natural_reset_hours:
                continue
            dec = AutoRedeemDecision(
                trigger="IMMINENT_VOUCHER_DEATH_RESCUE",
                alias=s.alias,
                email=s.email,
                voucher=v0,
                used_pct=used,
                candidate_reset_hours=cand_reset_hrs,
                min_all_reset_hours=min_all_reset_hrs,
                expected_demand_windows=expected_demand_windows,
                reason=(
                    f"{s.alias} is {used:.0f}% used with voucher expiring in {hrs_to_exp:.2f}h "
                    f"(natural reset {cand_reset_hrs:.1f}h away, upcoming demand={expected_demand_windows:.2f}w)"
                ),
            )
            imminent_candidates.append(((hrs_to_exp, -used, s.alias), dec))
        if imminent_candidates:
            imminent_candidates.sort(key=lambda item: item[0])
            return imminent_candidates[0][1], "triggered_imminent_voucher_rescue"

    return None, "free quota still available on at least one account; manual voucher advisory only"


def pick_with_backup_auto_redeem(
    accounts_root: Optional[Path] = None,
    *,
    job_size: str = "medium",
    force_alias: Optional[str] = None,
    use_cache: bool = True,
    backup_policy: Optional[BackupAutoRedeemPolicy] = None,
    expected_demand_windows: float = 0.0,
    dry_run_backup: bool = False,
) -> Tuple[Optional[ScoredAccount], List[ScoredAccount], Optional[Dict[str, Any]]]:
    """Pick optimal account, optionally running guarded unattended backup auto-redeem."""
    root = accounts_root or get_accounts_root()
    snaps = probe_all_accounts(root, use_cache=use_cache)
    if not snaps:
        return None, [], None

    auto_redeem_event: Optional[Dict[str, Any]] = None
    if backup_policy and backup_policy.enabled and not force_alias:
        now = time.time()
        decision, eval_note = evaluate_backup_auto_redeem(
            snaps,
            policy=backup_policy,
            expected_demand_windows=expected_demand_windows,
            now=now,
            accounts_root=root,
        )
        if decision is not None:
            # Before actually spending a voucher, force a fresh non-cached probe to avoid stale decisions!
            if use_cache and not dry_run_backup:
                snaps = probe_all_accounts(root, use_cache=False)
                now = time.time()
                decision, eval_note = evaluate_backup_auto_redeem(
                    snaps,
                    policy=backup_policy,
                    expected_demand_windows=expected_demand_windows,
                    now=now,
                    accounts_root=root,
                )
        if decision is not None:
            if dry_run_backup:
                auto_redeem_event = {
                    "ok": True,
                    "dry_run": True,
                    "decision": decision.to_dict(),
                }
            else:
                res = redeem_voucher(
                    decision.alias,
                    accounts_root=root,
                    credit_id=decision.voucher.id,
                    dry_run=False,
                    force=False,
                )
                auto_redeem_event = {
                    "ok": bool(res.get("ok")),
                    "dry_run": False,
                    "alias": decision.alias,
                    "decision": decision.to_dict(),
                    "redeem_result": res,
                }
                record_auto_redeem_audit(auto_redeem_event, accounts_root=root)
                if res.get("ok"):
                    snaps = probe_all_accounts(root, use_cache=False)

    best, ranked = pick_best_account(snaps, now=time.time(), job_size=job_size, force_alias=force_alias)
    return best, ranked, auto_redeem_event


# ─── Online Optimization Algorithm (Bucket-EDF + Wave-SRPT + Chain) ─────────

def _available_vouchers(snap: AccountSnapshot, now: float) -> List[ResetCredit]:
    avail = [
        c
        for c in snap.reset_credits
        if c.status == "available" and (c.expires_at is None or c.expires_at > now)
    ]
    avail.sort(key=lambda c: (c.expires_at is None, c.expires_at or 0))
    return avail


def score_accounts(
    snapshots: Sequence[AccountSnapshot],
    *,
    now: Optional[float] = None,
    job_size: str = "medium",
    credits_guard_pct: float = CREDITS_GUARD_USED_PCT,
    wave_tie_hours: float = WAVE_TIE_HOURS,
    voucher_horizon_days: float = VOUCHER_HORIZON_DAYS,
) -> List[ScoredAccount]:
    """Score and rank accounts using Bucket-EDF + Same-Wave SRPT + Voucher Chain."""
    t_now = time.time() if now is None else float(now)
    job_cost = JOB_SIZE_COSTS.get(job_size, JOB_SIZE_COSTS["medium"])
    tau_floor_days = TAU_FLOOR_HOURS / 24.0

    # First pass: extract per-account bucket attributes
    prelim: List[Dict[str, Any]] = []
    for snap in snapshots:
        alerts: List[str] = []
        if snap.error or snap.primary_used_pct is None:
            prelim.append({
                "snap": snap,
                "tier": 4,
                "tier_label": "UNAVAILABLE",
                "r_eff": 0.0,
                "used_pct": 100.0,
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

        used_p = max(0.0, min(100.0, float(snap.primary_used_pct)))
        r_p = max(0.0, 1.0 - used_p / 100.0)
        if snap.secondary_used_pct is not None:
            used_s = max(0.0, min(100.0, float(snap.secondary_used_pct)))
            r_s = max(0.0, 1.0 - used_s / 100.0)
            r_eff = min(r_p, r_s)
        else:
            r_eff = r_p

        window_sec = float((snap.primary_window_mins or 10080) * 60)
        is_cold = (used_p <= 0.0) and (
            snap.primary_resets_at is None or snap.primary_resets_at <= t_now
        )
        t_reset = (
            float(snap.primary_resets_at)
            if (snap.primary_resets_at is not None and snap.primary_resets_at > t_now)
            else (t_now + window_sec)
        )

        avail_v = _available_vouchers(snap, t_now)
        next_v_exp = float(avail_v[0].expires_at) if (avail_v and avail_v[0].expires_at) else None

        # Advisory voucher alerts (NEVER auto-redeemed)
        if avail_v:
            v0 = avail_v[0]
            hrs_v0 = ((v0.expires_at - t_now) / 3600.0) if v0.expires_at else 1e9
            if used_p >= VOUCHER_FULL_ALERT_PCT:
                alerts.append(
                    f"REDEEM_NOW_FULL: {used_p:.0f}% used, voucher expires {fmt_ts(v0.expires_at)} ({fmt_delta((v0.expires_at - t_now) if v0.expires_at else None)})"
                )
            elif hrs_v0 <= VOUCHER_SOON_ALERT_HOURS and used_p >= 50.0:
                alerts.append(
                    f"REDEEM_SOON_EXPIRING: {used_p:.0f}% used, voucher expires in {fmt_delta(v0.expires_at - t_now)}"
                )
            elif hrs_v0 <= VOUCHER_DRAIN_URGENT_HOURS:
                alerts.append(
                    f"DRAIN_URGENT_VOUCHER: {len([c for c in avail_v if c.expires_at and (c.expires_at - t_now) <= 96*3600])} voucher(s) expiring within 4d (earliest {fmt_ts(v0.expires_at)})"
                )

        # Tier 0 feasibility
        ordinary_ok = snap.ordinary_usage_allowed is not False
        has_credits = snap.credits_unlimited or ((snap.credits_balance or 0.0) > 0.0)
        if ordinary_ok and used_p < credits_guard_pct and (r_eff + 1e-9) >= job_cost:
            tier = 1
            tier_label = "OPTIMAL_FREE"
        elif ordinary_ok and used_p < credits_guard_pct and r_eff > 0.01:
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

        # Active bucket deadline & type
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

        # Burn-rate metrics (windows / day)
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

        # Secondary window urgency (if a 5h short window also exists and resets soon)
        if snap.secondary_used_pct is not None and snap.secondary_resets_at and snap.secondary_resets_at > t_now:
            r_s = max(0.0, 1.0 - float(snap.secondary_used_pct) / 100.0)
            dt_s_days = max((snap.secondary_resets_at - t_now) / 86400.0, tau_floor_days)
            rho_nat = max(rho_nat, 0.5 * (r_s / dt_s_days))

        # Tight post-voucher natural reset compression:
        # e.g. voucher expires 12-01 03:47 and natural reset is 12-01 18:02 -> huge bonus to unlock early
        rho_post_reset = 0.0
        if bucket_type == "VOUCHER_UNLOCK" and t_reset > t_now:
            rho_post_reset = (r_eff + 1.0) / dt_reset_days

        prelim.append({
            "snap": snap,
            "tier": tier,
            "tier_label": tier_label,
            "r_eff": r_eff,
            "used_pct": used_p,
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

    # Determine earliest active-bucket deadline across feasible free accounts (Tier 1 & 2)
    free_items = [p for p in prelim if p["tier"] in (1, 2) and p["d0"] is not None]
    min_d0 = min((p["d0"] for p in free_items), default=None)
    has_active_expiring = any(
        (not p["is_cold"]) and (p["rho_nat"] >= 0.05 or p["rho_voucher"] > 0.0)
        for p in free_items
    )

    scored: List[ScoredAccount] = []
    for p in prelim:
        snap: AccountSnapshot = p["snap"]
        tier: int = p["tier"]
        d0: Optional[float] = p["d0"]
        bucket_type: str = p["bucket_type"]

        if tier in (1, 2) and min_d0 is not None and d0 is not None:
            wave_idx = int(max(0.0, d0 - min_d0) // (wave_tie_hours * 3600.0))
            cold_defer = 1 if (p["is_cold"] and has_active_expiring) else 0

            # Scalar display score (higher is more urgent)
            base_urgency = max(p["rho_nat"], VOUCHER_URGENCY_WEIGHT * p["rho_voucher"])
            if bucket_type == "VOUCHER_UNLOCK":
                # Within same wave: SRPT finish bonus (higher used_pct -> unlock full voucher fastest)
                # plus earlier natural reset compression
                intra_wave_priority = (
                    (p["used_pct"] / 100.0) * 10.0
                    + 0.35 * p["rho_post_reset"]
                    + 0.25 * p["rho_voucher"]
                )
                reason = (
                    f"wave {wave_idx} VOUCHER_UNLOCK ({fmt_ts(d0)}), "
                    f"sunk={p['used_pct']:.0f}% (rem {p['r_eff']*100:.0f}% to unlock 100% reset), "
                    f"chain={p['rho_voucher']*100:.1f}%/d, reset={fmt_ts(p['t_reset'])}"
                )
            else:
                # Within same natural-expiry wave: drain largest expiring rate first
                intra_wave_priority = p["rho_nat"] * 10.0 + 0.1 * p["r_eff"]
                reason = (
                    f"wave {wave_idx} NATURAL_EXPIRY ({fmt_ts(d0)}), "
                    f"burn_rate={p['rho_nat']*100:.1f}%/d (rem {p['r_eff']*100:.0f}%)"
                )

            if cold_defer:
                reason = f"cold clock deferred while active windows expire; {reason}"

            display_score = (
                (100.0 if tier == 1 else 50.0)
                - wave_idx * 20.0
                - cold_defer * 30.0
                + base_urgency * 10.0
                + intra_wave_priority
            )
            # Strict deterministic sort key (smaller tuple = better)
            sort_key: Tuple[Any, ...] = (
                tier,
                cold_defer,
                wave_idx,
                0 if bucket_type == "VOUCHER_UNLOCK" else 1,
                -round(intra_wave_priority, 6),
                d0,
                p["t_reset"],
                snap.alias,
            )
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
) -> Tuple[Optional[ScoredAccount], List[ScoredAccount]]:
    ranked = score_accounts(snapshots, now=now, job_size=job_size)
    if not ranked:
        return None, []
    if force_alias:
        for s in ranked:
            if s.snapshot.alias == force_alias or s.snapshot.email == force_alias:
                return s, ranked
        raise ValueError(f"Unknown account alias/email: {force_alias}")
    best = ranked[0] if ranked[0].tier < 4 else None
    return best, ranked


# ─── Multi-Day Global MILP Planner ──────────────────────────────────────────

def plan_schedule(
    snapshots: Sequence[AccountSnapshot],
    *,
    now: Optional[float] = None,
    daily_load: float = 0.8,
    horizon_days: int = 7,
    slot_hours: int = 6,
) -> Dict[str, Any]:
    """Solve exact discrete-time MILP for optimal multi-day quota + voucher schedule."""
    t_now = time.time() if now is None else float(now)
    valid = [s for s in snapshots if s.error is None and s.primary_used_pct is not None]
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

    # Collect vouchers expiring or usable within horizon (include all available vouchers)
    acc_vouchers: List[List[ResetCredit]] = []
    for s in valid:
        acc_vouchers.append(_available_vouchers(s, t_now))

    # Variable indexing:
    # For each i in [0..n_acc-1], s in [0..n_slots-1]:
    #   x_pre[i,s]  (quota used before any redemption/reset in slot s)
    #   x_post[i,s] (quota used after redemption/reset in slot s)
    #   u[i,s]      (cumulative used fraction at end of slot s, in [0, 1])
    # For each i, voucher m, slot s where slot_start < expires_at:
    #   y[i,m,s] in {0, 1}
    # For each s in [0..n_slots-1]:
    #   ovf[s] >= 0 (unmet demand / credits overflow in slot s)
    idx_x_pre: Dict[Tuple[int, int], int] = {}
    idx_x_post: Dict[Tuple[int, int], int] = {}
    idx_u: Dict[Tuple[int, int], int] = {}
    idx_y: Dict[Tuple[int, int, int], int] = {}
    idx_ovf: Dict[int, int] = {}

    n_vars = 0
    for i in range(n_acc):
        for s in range(n_slots):
            idx_x_pre[(i, s)] = n_vars; n_vars += 1
            idx_x_post[(i, s)] = n_vars; n_vars += 1
            idx_u[(i, s)] = n_vars; n_vars += 1
    for i in range(n_acc):
        for m, v in enumerate(acc_vouchers[i]):
            for s in range(n_slots):
                slot_start = t_now + s * slot_sec
                if v.expires_at is None or slot_start < v.expires_at:
                    idx_y[(i, m, s)] = n_vars; n_vars += 1
    for s in range(n_slots):
        idx_ovf[s] = n_vars; n_vars += 1

    # Identify natural reset slots for each account
    nat_reset_slots: List[set[int]] = [set() for _ in range(n_acc)]
    for i, snap in enumerate(valid):
        win_sec = float((snap.primary_window_mins or 10080) * 60)
        if snap.primary_resets_at and snap.primary_resets_at > t_now:
            t_r = float(snap.primary_resets_at)
            while t_r <= t_end:
                slot_idx = int((t_r - t_now) // slot_sec)
                if 0 <= slot_idx < n_slots:
                    nat_reset_slots[i].add(slot_idx)
                t_r += win_sec

    c = np.zeros(n_vars, dtype=float)
    lb = np.zeros(n_vars, dtype=float)
    ub = np.ones(n_vars, dtype=float)
    integrality = np.zeros(n_vars, dtype=int)

    for s in range(n_slots):
        c[idx_ovf[s]] = 1000.0
        ub[idx_ovf[s]] = max(demand_per_slot * 2.0, 1.0)

    # Voucher salvage costs:
    # - Voucher expiring WITHIN horizon -> tiny cost (0.02) so MILP rescues it enthusiastically
    # - Voucher surviving PAST horizon -> salvage value (0.85) so MILP preserves it unless needed
    for (i, m, s), var_i in idx_y.items():
        integrality[var_i] = 1
        v = acc_vouchers[i][m]
        expires_in_horizon = v.expires_at is not None and v.expires_at <= t_end
        base_cost = 0.02 if expires_in_horizon else 0.85
        # Tiny tie-break preferring redeeming slightly later within window (more full) unless tight
        c[var_i] = base_cost + 1e-4 * (n_slots - s) / max(1, n_slots)

    # Reward retaining headroom at end of horizon (small penalty on end usage u[i, last])
    for i in range(n_acc):
        c[idx_u[(i, n_slots - 1)]] = 0.25
        # Tiny preference to complete earlier slots cleanly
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

    # 1. Demand satisfaction per slot
    for s in range(n_slots):
        terms: Dict[int, float] = {idx_ovf[s]: 1.0}
        for i in range(n_acc):
            terms[idx_x_pre[(i, s)]] = 1.0
            terms[idx_x_post[(i, s)]] = 1.0
        add_row(terms, demand_per_slot, demand_per_slot)

    # 2. Each voucher used at most once
    for i in range(n_acc):
        for m in range(len(acc_vouchers[i])):
            v_vars = [idx_y[(i, m, s)] for s in range(n_slots) if (i, m, s) in idx_y]
            if v_vars:
                add_row({v_i: 1.0 for v_i in v_vars}, 0.0, 1.0)

    # 3. Account usage state transitions
    for i, snap in enumerate(valid):
        u0 = max(0.0, min(1.0, float(snap.primary_used_pct or 0.0) / 100.0))
        for s in range(n_slots):
            is_nat = s in nat_reset_slots[i]
            y_in_slot = [idx_y[(i, m, s)] for m in range(len(acc_vouchers[i])) if (i, m, s) in idx_y]
            # At most 1 voucher redeemed per account per slot
            if y_in_slot:
                add_row({yv: 1.0 for yv in y_in_slot}, 0.0, 1.0)

            # Pre-reset usage cannot exceed remaining capacity before reset:
            # u_{s-1} + x_pre <= 1
            if s == 0:
                add_row({idx_x_pre[(i, s)]: 1.0}, 0.0, max(0.0, 1.0 - u0))
            else:
                add_row({idx_u[(i, s - 1)]: 1.0, idx_x_pre[(i, s)]: 1.0}, -np.inf, 1.0)

            # Post-reset usage only allowed if natural reset or a voucher redeemed in slot s
            if not is_nat:
                post_terms: Dict[int, float] = {idx_x_post[(i, s)]: 1.0}
                for yv in y_in_slot:
                    post_terms[yv] = -1.0
                add_row(post_terms, -np.inf, 0.0)

            # End-of-slot state u[i, s]:
            # Always u[i, s] >= x_post[i, s]
            add_row({idx_u[(i, s)]: 1.0, idx_x_post[(i, s)]: -1.0}, 0.0, np.inf)

            if not is_nat:
                # u[i, s] >= u[i, s-1] + x_pre[i, s] + x_post[i, s] - sum(y)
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

    # Aggregate daily schedule + exact voucher redemption events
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


# ─── Manual Voucher Redemption & Non-Secret Config Sync ─────────────────────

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

    before = probe_account(alias, home)
    if before.error:
        return {"ok": False, "error": before.error}

    now = time.time()
    avail = _available_vouchers(before, now)
    if not avail:
        return {"ok": False, "error": f"{alias} has no available reset credits"}

    target = avail[0]
    if credit_id:
        matches = [c for c in avail if c.id == credit_id]
        if not matches:
            return {"ok": False, "error": f"credit_id '{credit_id}' not found among available credits"}
        target = matches[0]

    used_pct = before.primary_used_pct or 0.0
    if used_pct < 50.0 and not force:
        return {
            "ok": False,
            "error": (
                f"Refusing to redeem while usedPercent is only {used_pct:.0f}% "
                f"(pass --force to override). Target voucher expires {fmt_ts(target.expires_at)}."
            ),
            "before": before.to_dict(),
            "target_voucher": target.to_dict(),
        }

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "alias": alias,
            "email": before.email,
            "used_pct": used_pct,
            "resets_at_str": fmt_ts(before.primary_resets_at),
            "target_voucher": target.to_dict(),
            "target_expires_str": fmt_ts(target.expires_at),
        }

    idem = str(uuid.uuid4())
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
    consume_resp = resps.get(2) or {}
    invalidate_cache(root, alias)
    after = probe_account(alias, home)
    return {
        "ok": "error" not in consume_resp,
        "alias": alias,
        "email": before.email,
        "idempotency_key": idem,
        "target_voucher": target.to_dict(),
        "consume_response": consume_resp,
        "before_used_pct": before.primary_used_pct,
        "before_resets_at": fmt_ts(before.primary_resets_at),
        "after_used_pct": after.primary_used_pct,
        "after_resets_at": fmt_ts(after.primary_resets_at),
        "stderr_tail": stderr_tail,
    }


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
    """Copy non-secret config.toml from ~/.codex/config.toml (READ-ONLY) into isolated homes."""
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


def infer_job_size_from_codex_args(argv: Sequence[str]) -> str:
    joined = " ".join(argv).lower()
    if any(k in joined for k in ("ultra", "xhigh", "high")):
        return "heavy"
    if "low" in joined:
        return "light"
    return "medium"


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
    p_pick.add_argument("--backup-auto-redeem", action="store_true", help="Enable guarded unattended backup auto-redeem")
    p_pick.add_argument("--dry-run-backup", action="store_true", help="Evaluate backup auto-redeem without actually redeeming")
    p_pick.add_argument("--expected-demand", type=float, default=0.5, help="Estimated upcoming workload in weekly windows (default 0.5)")
    p_pick.add_argument("--min-reset-hours", type=float, default=24.0)
    p_pick.add_argument("--min-candidate-reset-hours", type=float, default=36.0)
    p_pick.add_argument("--rescue-imminent-hours", type=float, default=2.0)
    p_pick.add_argument("--json", action="store_true", dest="as_json")

    p_run = sub.add_parser("run", help="Run codex with optimal CODEX_HOME injected")
    p_run.add_argument("--size", choices=list(JOB_SIZE_COSTS), default=None)
    p_run.add_argument("--account", default=None, help="Optional explicit alias/email override")
    p_run.add_argument("--fresh", action="store_true")
    p_run.add_argument("--backup-auto-redeem", action="store_true", help="Enable guarded unattended backup auto-redeem")
    p_run.add_argument("--expected-demand", type=float, default=0.5)
    p_run.add_argument("codex_args", nargs=argparse.REMAINDER)

    p_plan = sub.add_parser("plan", help="Solve multi-day MILP optimal quota & voucher schedule")
    p_plan.add_argument("--daily-load", type=float, default=0.8, help="Expected total windows consumed per day across all accounts (default 0.8)")
    p_plan.add_argument("--days", type=int, default=7, help="Planning horizon in days (default 7)")
    p_plan.add_argument("--slot-hours", type=int, default=6, help="Discrete time slot length in hours (default 6)")
    p_plan.add_argument("--fresh", action="store_true")
    p_plan.add_argument("--json", action="store_true", dest="as_json")

    p_redeem = sub.add_parser("redeem", help="Manually redeem earliest available reset voucher on an account")
    p_redeem.add_argument("alias", help="Account alias (e.g. zl701465)")
    p_redeem.add_argument("--credit-id", default=None)
    p_redeem.add_argument("--dry-run", action="store_true")
    p_redeem.add_argument("--force", action="store_true", help="Allow redeeming even when usedPercent < 50%%")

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
        ranked = score_accounts(snaps, now=now, job_size=args.size)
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
        best, ranked, auto_ev = pick_with_backup_auto_redeem(
            root,
            job_size=args.size,
            force_alias=args.account,
            use_cache=not getattr(args, "fresh", False),
            backup_policy=policy if args.backup_auto_redeem else None,
            expected_demand_windows=float(args.expected_demand),
            dry_run_backup=bool(args.dry_run_backup),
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
        job_size = args.size or infer_job_size_from_codex_args(codex_args)
        policy = BackupAutoRedeemPolicy(enabled=bool(args.backup_auto_redeem))
        best, _, auto_ev = pick_with_backup_auto_redeem(
            root,
            job_size=job_size,
            force_alias=args.account,
            use_cache=not getattr(args, "fresh", False),
            backup_policy=policy if args.backup_auto_redeem else None,
            expected_demand_windows=float(args.expected_demand),
        )
        if best is None:
            print("No available Codex account", file=sys.stderr)
            return 1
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
        rc = subprocess.call([resolve_real_codex_bin(), *codex_args], env=env)
        invalidate_cache(root, best.snapshot.alias)
        return rc

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
