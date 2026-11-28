"""Comprehensive unit, concurrency (OS multi-process barrier), and integration tests for R1-01..R1-18."""

from __future__ import annotations

import hashlib
import json
import math
import multiprocessing as mp
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

RELAY_DIR = Path(__file__).resolve().parent.parent / "mcp-servers" / "web-md-relay"
if str(RELAY_DIR) not in sys.path:
    sys.path.insert(0, str(RELAY_DIR))

import codex_account_router as router  # noqa: E402
import codex_routed_bin as routed_bin  # noqa: E402
import codex_wsl_bridge as bridge  # noqa: E402
import loop_controller  # noqa: E402

DAY = 86400
HOUR = 3600
T0 = 1_800_000_000


def _snap(
    alias: str,
    *,
    used_pct: float = 0.0,
    resets_in_hours: float | None = 120.0,
    voucher_exp_hours: list[float] | None = None,
    credits_balance: float = 10000.0,
    ordinary_allowed: bool = True,
    secondary_used_pct: float | None = None,
    secondary_resets_in_hours: float | None = None,
    error: str | None = None,
    base_time: float = T0,
    home_root: str = "/tmp/fake-accounts",
) -> router.AccountSnapshot:
    vouchers = [
        router.ResetCredit(
            id=f"v_{alias}_{idx}",
            status="available",
            granted_at=int(base_time - 20 * DAY),
            expires_at=int(base_time + h * HOUR),
        )
        for idx, h in enumerate(voucher_exp_hours or [])
    ]
    return router.AccountSnapshot(
        alias=alias,
        codex_home=f"{home_root}/{alias}",
        email=f"{alias}@example.com",
        plan_type="pro",
        ordinary_usage_allowed=ordinary_allowed,
        primary_used_pct=used_pct if error is None else None,
        primary_window_mins=10080,
        primary_resets_at=int(base_time + resets_in_hours * HOUR) if resets_in_hours is not None else None,
        secondary_used_pct=secondary_used_pct,
        secondary_window_mins=300 if secondary_used_pct is not None else None,
        secondary_resets_at=(
            int(base_time + secondary_resets_in_hours * HOUR) if secondary_resets_in_hours is not None else None
        ),
        credits_has=credits_balance > 0,
        credits_unlimited=False,
        credits_balance=credits_balance,
        reset_credits=vouchers,
        fetched_at=float(base_time),
        error=error,
    )


def _make_fake_pool(root: Path, aliases: list[str]) -> None:
    for a in aliases:
        d = root / a
        d.mkdir(parents=True, exist_ok=True)
        (d / "auth.json").write_text("{}", encoding="utf-8")


# ─── Multiprocess Workers (top-level for pickle / spawn / fork safety) ──────

def _mp_thread_writer_worker(accounts_root_str: str, tid: str, alias: str, barrier: Any, err_q: Any) -> None:
    try:
        barrier.wait(timeout=10)
        router.remember_thread_account(
            tid,
            alias=alias,
            codex_home=f"{accounts_root_str}/{alias}",
            accounts_root=Path(accounts_root_str),
        )
    except Exception as exc:
        err_q.put(repr(exc))


def _mp_concurrent_auto_redeem_worker(
    accounts_root_str: str,
    counter_path_str: str,
    barrier: Any,
    out_q: Any,
) -> None:
    root = Path(accounts_root_str)
    counter_path = Path(counter_path_str)
    now = time.time()

    def fake_probe(alias: str, home: Path, timeout: float = 20.0) -> router.AccountSnapshot:
        # Once counter >= 1, account has been reset to 0%!
        cnt = int(counter_path.read_text(encoding="utf-8").strip() or "0") if counter_path.exists() else 0
        used = 0.0 if (alias == "a1" and cnt >= 1) else 99.0
        return _snap(
            alias,
            used_pct=used,
            resets_in_hours=120.0,
            voucher_exp_hours=[48.0] if cnt == 0 else [],
            base_time=now,
            home_root=accounts_root_str,
        )

    def fake_rpc(home: Path, reqs: Any, timeout: float = 20.0):
        # Increment consume call counter atomically via separate lock
        with router.file_lock(counter_path.with_suffix(".lock")):
            cnt = int(counter_path.read_text(encoding="utf-8").strip() or "0") if counter_path.exists() else 0
            counter_path.write_text(str(cnt + 1), encoding="utf-8")
        time.sleep(0.05)
        return (
            {1: {"id": 1, "result": {}}, 2: {"id": 2, "result": {"outcome": "reset"}}},
            "",
        )

    router.probe_account = fake_probe  # type: ignore[assignment]
    router._app_server_rpc = fake_rpc  # type: ignore[assignment]
    policy = router.BackupAutoRedeemPolicy(enabled=True)
    barrier.wait(timeout=10)
    best, _, ev, _ = router.pick_with_backup_auto_redeem(
        root,
        job_size="medium",
        use_cache=False,
        backup_policy=policy,
        expected_demand_windows=1.0,
    )
    out_q.put((best.snapshot.alias if best else None, bool(ev and ev.get("ok"))))


def _mp_concurrent_admission_worker(
    accounts_root_str: str,
    barrier: Any,
    hold_sec: float,
    out_q: Any,
) -> None:
    root = Path(accounts_root_str)
    now = time.time()

    def fake_probe_all(r: Any = None, **kw: Any):
        return [
            _snap("tight", used_pct=90.0, resets_in_hours=72.0, voucher_exp_hours=[48.0], base_time=now, home_root=accounts_root_str),
            _snap("roomy", used_pct=20.0, resets_in_hours=150.0, voucher_exp_hours=[48.5], base_time=now, home_root=accounts_root_str),
        ]

    router.probe_all_accounts = fake_probe_all  # type: ignore[assignment]
    barrier.wait(timeout=10)
    best, _, _, res_id = router.pick_with_backup_auto_redeem(
        root,
        job_size="medium",  # 6% cost -> tight only has 10% left, so at most ONE worker may take tight!
        reserve=True,
    )
    out_q.put((best.snapshot.alias if best else None, res_id))
    time.sleep(hold_sec)
    if res_id:
        router.release_reservation(root, res_id)


# ─── Core Optimizer Tests + R1-13 + R1-14 ───────────────────────────────────

def test_real_world_three_account_wave_srpt_ordering():
    snaps = [
        _snap("erzhu419-me", used_pct=5, resets_in_hours=167.5, voucher_exp_hours=[65.2, 91.7, 355.6]),
        _snap("erzhu419-gmail", used_pct=25, resets_in_hours=156.4, voucher_exp_hours=[64.8, 91.3, 355.3]),
        _snap("zl701465", used_pct=84, resets_in_hours=79.0, voucher_exp_hours=[64.7, 91.3, 355.2]),
    ]
    ranked = router.score_accounts(snaps, now=T0, job_size="medium")
    assert [r.snapshot.alias for r in ranked] == ["zl701465", "erzhu419-gmail", "erzhu419-me"]


def test_r1_13_strict_lexicographic_srpt_beats_reset_compression():
    """R1-13: 85% used MUST rank ahead of 84% used in same voucher wave even if 84% resets sooner."""
    snaps = [
        _snap("u84_close_reset", used_pct=84, resets_in_hours=30.0, voucher_exp_hours=[24.0]),
        _snap("u85_far_reset", used_pct=85, resets_in_hours=160.0, voucher_exp_hours=[24.0]),
    ]
    ranked = router.score_accounts(snaps, now=T0, job_size="medium")
    assert [r.snapshot.alias for r in ranked] == ["u85_far_reset", "u84_close_reset"]

    # Equal gap -> closer natural reset compression breaks tie
    snaps_tie = [
        _snap("tie_far", used_pct=85, resets_in_hours=160.0, voucher_exp_hours=[24.0]),
        _snap("tie_close", used_pct=85, resets_in_hours=30.0, voucher_exp_hours=[24.0]),
    ]
    ranked_tie = router.score_accounts(snaps_tie, now=T0, job_size="medium")
    assert [r.snapshot.alias for r in ranked_tie] == ["tie_close", "tie_far"]


def test_wave_switchover_and_natural_expiry_and_cold_guard():
    snaps = [
        _snap("zl701465", used_pct=0, resets_in_hours=168.0, voucher_exp_hours=[91.3, 355.2]),
        _snap("erzhu419-gmail", used_pct=25, resets_in_hours=156.4, voucher_exp_hours=[64.8, 91.3]),
        _snap("erzhu419-me", used_pct=5, resets_in_hours=167.5, voucher_exp_hours=[65.2, 91.7]),
    ]
    ranked = router.score_accounts(snaps, now=T0, job_size="medium")
    assert [r.snapshot.alias for r in ranked] == ["erzhu419-gmail", "erzhu419-me", "zl701465"]

    nat = [
        _snap("small_rem", used_pct=80, resets_in_hours=48.0),
        _snap("big_rem", used_pct=40, resets_in_hours=48.0),
        _snap("far_reset", used_pct=10, resets_in_hours=160.0),
    ]
    assert [r.snapshot.alias for r in router.score_accounts(nat, now=T0)] == ["big_rem", "small_rem", "far_reset"]

    cold = [
        _snap("cold_idle", used_pct=0, resets_in_hours=-1.0),
        _snap("active_ticking", used_pct=30, resets_in_hours=120.0),
    ]
    ranked_cold = router.score_accounts(cold, now=T0)
    assert ranked_cold[0].snapshot.alias == "active_ticking"
    assert ranked_cold[1].is_cold is True


def test_r1_14_milp_ordinary_blocked_and_secondary_window():
    """R1-14: ordinary_usage_allowed=False and/or exhausted secondary window -> 0% pre-reset free supply."""
    snaps_blocked = [
        _snap(
            "blocked",
            used_pct=10.0,
            resets_in_hours=168.0,
            ordinary_allowed=False,
            secondary_used_pct=100.0,
            secondary_resets_in_hours=168.0,
        )
    ]
    plan = router.plan_schedule(snaps_blocked, now=T0, daily_load=0.1, horizon_days=2, slot_hours=6)
    assert "error" not in plan
    assert plan["free_served_pct"] == 0.0
    assert plan["credits_overflow_pct"] == plan["total_demand_pct"]

    # Normal 3-account MILP still rescues expiring vouchers & protects long-lived ones
    snaps = [
        _snap("zl701465", used_pct=84, resets_in_hours=79.0, voucher_exp_hours=[64.7, 91.3, 355.2]),
        _snap("erzhu419-gmail", used_pct=25, resets_in_hours=156.4, voucher_exp_hours=[64.8, 91.3, 355.3]),
        _snap("erzhu419-me", used_pct=5, resets_in_hours=167.5, voucher_exp_hours=[65.2, 91.7, 355.6]),
    ]
    plan2 = router.plan_schedule(snaps, now=T0, daily_load=1.0, horizon_days=7, slot_hours=6)
    assert plan2["credits_overflow_pct"] == 0.0
    for r in plan2["planned_redemptions"]:
        assert not r["voucher_id"].endswith("_2")


# ─── R1-01, R1-02, R1-06, R1-07, R1-16, R1-17 (Transactional Safety) ────────

def test_r1_02_r1_07_backup_guards_completeness_finiteness_and_independent_b(tmp_path: Path):
    policy = router.BackupAutoRedeemPolicy(enabled=True)

    # Peer probe error MUST block Trigger A (R1-02)
    snaps_peer_err = [
        _snap("a1", used_pct=99, resets_in_hours=120.0, voucher_exp_hours=[48.0]),
        _snap("a2", error="timeout"),
    ]
    dec, _ = router.evaluate_backup_auto_redeem(
        snaps_peer_err, policy=policy, expected_demand_windows=1.0, now=T0, accounts_root=tmp_path
    )
    assert dec is None

    # Missing or past candidate reset MUST block both A and B (R1-02)
    snaps_missing_reset = [
        _snap("a1", used_pct=99, resets_in_hours=None, voucher_exp_hours=[1.0]),
    ]
    dec, _ = router.evaluate_backup_auto_redeem(
        snaps_missing_reset, policy=policy, expected_demand_windows=1.0, now=T0, accounts_root=tmp_path
    )
    assert dec is None

    snaps_past_reset = [
        _snap("a1", used_pct=99, resets_in_hours=-2.0, voucher_exp_hours=[1.0]),
    ]
    dec, _ = router.evaluate_backup_auto_redeem(
        snaps_past_reset, policy=policy, expected_demand_windows=1.0, now=T0, accounts_root=tmp_path
    )
    assert dec is None

    # NaN / Inf demand MUST be rejected (R1-02)
    snaps_valid = [
        _snap("a1", used_pct=99, resets_in_hours=120.0, voucher_exp_hours=[48.0]),
    ]
    for bad_demand in (float("nan"), float("inf"), float("-inf")):
        dec, _ = router.evaluate_backup_auto_redeem(
            snaps_valid, policy=policy, expected_demand_windows=bad_demand, now=T0, accounts_root=tmp_path
        )
        assert dec is None

    # R1-07: Trigger A blocked by peer 8h reset MUST NOT suppress independent Trigger B (voucher 1h, cand reset 48h)!
    snaps_b_rescues = [
        _snap("peer_soon", used_pct=100, resets_in_hours=8.0, voucher_exp_hours=[60.0]),
        _snap("cand_imminent", used_pct=99, resets_in_hours=48.0, voucher_exp_hours=[1.0]),
    ]
    dec_b, _ = router.evaluate_backup_auto_redeem(
        snaps_b_rescues, policy=policy, expected_demand_windows=1.0, now=T0, accounts_root=tmp_path
    )
    assert dec_b is not None
    assert dec_b.trigger == "IMMINENT_VOUCHER_DEATH_RESCUE"
    assert dec_b.alias == "cand_imminent"

    # Candidate with 20h reset (< 36h floor) MUST NOT trigger B
    snaps_b_short_reset = [
        _snap("cand_short", used_pct=99, resets_in_hours=20.0, voucher_exp_hours=[1.0]),
    ]
    dec_short, _ = router.evaluate_backup_auto_redeem(
        snaps_b_short_reset, policy=policy, expected_demand_windows=1.0, now=T0, accounts_root=tmp_path
    )
    assert dec_short is None


def test_r1_06_r1_16_consume_outcome_and_unknown_freeze(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _make_fake_pool(tmp_path, ["a1"])
    now = time.time()
    monkeypatch.setattr(
        router,
        "probe_account",
        lambda alias, home, timeout=20.0: _snap(
            alias, used_pct=99.0, resets_in_hours=120.0, voucher_exp_hours=[48.0], base_time=now, home_root=str(tmp_path)
        ),
    )

    # 1. Init failure -> FAILED (not ok, not SENT/UNKNOWN, does NOT freeze)
    monkeypatch.setattr(
        router,
        "_app_server_rpc",
        lambda home, reqs, timeout=20.0: ({1: {"id": 1, "error": {"message": "init boom"}}}, ""),
    )
    res_init = router.redeem_voucher("a1", accounts_root=tmp_path)
    assert res_init["ok"] is False
    assert res_init["tx_state"] == "FAILED"
    assert router.list_pending_unknown_transactions(tmp_path) == []

    # 2. Empty {} consume response -> UNKNOWN (NEVER ok=True!) AND freezes subsequent auto-redeem!
    monkeypatch.setattr(
        router,
        "_app_server_rpc",
        lambda home, reqs, timeout=20.0: ({1: {"id": 1, "result": {}}, 2: {}}, ""),
    )
    res_empty = router.redeem_voucher("a1", accounts_root=tmp_path)
    assert res_empty["ok"] is False
    assert res_empty["tx_state"] == "UNKNOWN"
    assert len(router.list_pending_unknown_transactions(tmp_path)) == 1

    # Subsequent auto-redeem MUST be frozen while UNKNOWN tx exists (R1-16)
    rpc_calls = []
    monkeypatch.setattr(
        router,
        "_app_server_rpc",
        lambda home, reqs, timeout=20.0: (rpc_calls.append(reqs) or {1: {"id": 1, "result": {}}, 2: {"id": 2, "result": {"outcome": "reset"}}}, ""),
    )
    policy = router.BackupAutoRedeemPolicy(enabled=True)
    _, _, ev, _ = router.pick_with_backup_auto_redeem(
        tmp_path,
        use_cache=False,
        backup_policy=policy,
        expected_demand_windows=1.0,
    )
    assert ev is None
    assert len(rpc_calls) == 0


def test_r1_01_auto_95_floor_recheck_and_multiprocess_consume_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """R1-01: Candidate drops 99% -> 94% on fresh probe -> consume=0; 2 OS processes at barrier -> consume=1."""
    pool_drop = tmp_path / "drop_pool"
    _make_fake_pool(pool_drop, ["a1"])
    now = time.time()
    calls = {"probe": 0, "rpc": 0}

    def dropping_probe(alias: str, home: Path, timeout: float = 20.0):
        calls["probe"] += 1
        # Initial probe 99%, fresh re-probe inside tx drops to 94% (< 95% auto floor)
        used = 99.0 if calls["probe"] == 1 else 94.0
        return _snap(alias, used_pct=used, resets_in_hours=120.0, voucher_exp_hours=[48.0], base_time=now, home_root=str(pool_drop))

    monkeypatch.setattr(router, "probe_account", dropping_probe)
    monkeypatch.setattr(
        router,
        "_app_server_rpc",
        lambda home, reqs, timeout=20.0: (calls.__setitem__("rpc", calls["rpc"] + 1) or {}, ""),
    )
    _, _, ev, _ = router.pick_with_backup_auto_redeem(
        pool_drop,
        use_cache=False,
        backup_policy=router.BackupAutoRedeemPolicy(enabled=True),
        expected_demand_windows=1.0,
    )
    assert ev is not None and ev["ok"] is False
    assert calls["rpc"] == 0

    # Two independent OS processes racing at a barrier -> total consume calls MUST equal 1!
    pool_mp = tmp_path / "mp_redeem"
    _make_fake_pool(pool_mp, ["a1"])
    counter = tmp_path / "consume_count.txt"
    counter.write_text("0", encoding="utf-8")

    ctx = mp.get_context("fork")
    barrier = ctx.Barrier(2)
    q = ctx.Queue()
    procs = [
        ctx.Process(target=_mp_concurrent_auto_redeem_worker, args=(str(pool_mp), str(counter), barrier, q))
        for _ in range(2)
    ]
    for p in procs:
        p.start()
    for p in procs:
        p.join(timeout=15)
        assert p.exitcode == 0
    assert int(counter.read_text(encoding="utf-8").strip()) == 1


def test_r1_17_toctou_revoke_before_consume_blocks_rpc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """R1-17: Revoking workspace authorization after decision but before consume commit -> consume=0."""
    _make_fake_pool(tmp_path, ["a1"])
    ws = tmp_path / "proj_a"
    ws.mkdir()
    router.write_active_loop_context(
        {
            "wsl_project_root": str(ws),
            "status": "running",
            "routing_mode": "auto",
            "backup_auto_redeem": {"enabled": True},
        },
        accounts_root=tmp_path,
    )
    ctx_live = router.read_active_loop_context(accounts_root=tmp_path, cwd=ws)
    assert ctx_live is not None
    epoch = int(ctx_live["auth_epoch"])
    now = time.time()

    monkeypatch.setattr(
        router,
        "probe_account",
        lambda alias, home, timeout=20.0: _snap(
            alias, used_pct=99.0, resets_in_hours=120.0, voucher_exp_hours=[48.0], base_time=now, home_root=str(tmp_path)
        ),
    )
    rpc_calls: list[Any] = []
    monkeypatch.setattr(
        router,
        "_app_server_rpc",
        lambda home, reqs, timeout=20.0: (rpc_calls.append(reqs) or {}, ""),
    )

    def revoke_in_flight() -> None:
        # Simulate external epoch bump / revocation right before SENT commit
        doc = router._load_loop_contexts_unlocked(tmp_path)
        doc["epoch"] = int(doc["epoch"]) + 1
        doc["workspaces"][router.canonical_workspace(ws)]["authorized"] = False
        doc["workspaces"][router.canonical_workspace(ws)]["auth_epoch"] = doc["epoch"]
        router._atomic_write_json(router._loop_contexts_path(tmp_path), doc)

    _, _, ev, _ = router.pick_with_backup_auto_redeem(
        tmp_path,
        use_cache=False,
        backup_policy=router.BackupAutoRedeemPolicy(enabled=True),
        expected_demand_windows=1.0,
        workspace_cwd=ws,
        expected_auth_epoch=epoch,
        before_consume_hook=revoke_in_flight,
    )
    assert ev is not None
    assert ev["ok"] is False
    assert ev["tx_state"] == "ABORTED_AUTH_REVOKED"
    assert len(rpc_calls) == 0


# ─── R1-03, R1-04, R1-08, R1-09, R1-10, R1-11, R1-12 ────────────────────────

def test_r1_03_workspace_scoped_context_isolation(tmp_path: Path):
    """R1-03: Project B (or nested git subproject or symlink) NEVER inherits Project A's pin/spend auth."""
    proj_a = tmp_path / "proj_a"
    proj_b = tmp_path / "proj_b"
    nested_sub = proj_a / "nested_other_repo"
    (proj_a / "subpkg").mkdir(parents=True)
    proj_b.mkdir()
    (nested_sub / ".git").mkdir(parents=True)
    symlink_a = tmp_path / "link_to_a"
    symlink_a.symlink_to(proj_a)

    router.write_active_loop_context(
        {
            "wsl_project_root": str(proj_a),
            "status": "running",
            "routing_mode": "auto",
            "pinned_alias": "zl701465",
            "expected_demand_windows": 1.5,
            "backup_auto_redeem": {"enabled": True},
        },
        accounts_root=tmp_path,
    )

    assert router.read_active_loop_context(accounts_root=tmp_path, cwd=proj_a) is not None
    assert router.read_active_loop_context(accounts_root=tmp_path, cwd=proj_a / "subpkg") is not None
    assert router.read_active_loop_context(accounts_root=tmp_path, cwd=symlink_a) is not None
    # Foreign project B and nested independent repo MUST NOT inherit A
    assert router.read_active_loop_context(accounts_root=tmp_path, cwd=proj_b) is None
    assert router.read_active_loop_context(accounts_root=tmp_path, cwd=nested_sub) is None

    # Revoking A immediately clears authorization
    router.revoke_loop_context(proj_a, accounts_root=tmp_path, reason="disabled")
    assert router.read_active_loop_context(accounts_root=tmp_path, cwd=proj_a) is None


def test_r1_08_codex_argv_parser_all_forms():
    """R1-08: Parse all resume forms, --version passthrough, -C override, and exact effort only."""
    assert router.parse_codex_argv(["--version"]).kind == "passthrough"
    assert router.parse_codex_argv(["-V"]).kind == "passthrough"
    assert router.parse_codex_argv(["login", "status"]).kind == "passthrough"

    p1 = router.parse_codex_argv(["exec", "resume", "tid-1", "--json", "-"])
    assert p1.kind == "resume" and p1.thread_id == "tid-1"

    p2 = router.parse_codex_argv(["exec", "--json", "resume", "tid-2", "-"])
    assert p2.kind == "resume" and p2.thread_id == "tid-2"

    p3 = router.parse_codex_argv(["exec", "resume", "--json", "tid-3", "-"])
    assert p3.kind == "resume" and p3.thread_id == "tid-3"

    p4 = router.parse_codex_argv(["-C", "/tmp/proj", "resume", "--last"])
    assert p4.kind == "resume" and p4.is_last is True and p4.effective_cwd == "/tmp/proj"

    # Path `/tmp/highlights` MUST NOT be mistaken for `high` reasoning effort!
    p5 = router.parse_codex_argv(["exec", "--cd", "/tmp/highlights", "-"])
    assert p5.kind == "exec_new" and p5.job_size == "medium" and p5.effective_cwd == "/tmp/highlights"

    p6 = router.parse_codex_argv(["exec", "-c", 'model_reasoning_effort="ultra"', "-"])
    assert p6.kind == "exec_new" and p6.job_size == "heavy"


def test_r1_04_r1_09_fail_closed_routed_mode_and_resume_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """R1-04 & R1-09: Empty/failed selection or unknown resume exits non-zero; real codex launches = 0."""
    _make_fake_pool(tmp_path, ["a1"])
    monkeypatch.setenv("CODEX_ACCOUNTS_ROOT", str(tmp_path))
    monkeypatch.delenv("CODEX_ROUTER_DISABLED", raising=False)

    launched = []
    monkeypatch.setattr(routed_bin, "run_supervised_codex", lambda *a, **kw: (launched.append(a) or (0, None)))

    # Unknown resume thread -> fail-closed (exit 2, zero launches, zero picker calls)
    pick_calls = []
    monkeypatch.setattr(router, "pick_with_backup_auto_redeem", lambda *a, **kw: (pick_calls.append(a) or (None, [], None, None)))
    rc_unknown_resume = routed_bin.main(["exec", "resume", "unknown-tid", "-"])
    assert rc_unknown_resume != 0
    assert len(launched) == 0
    assert len(pick_calls) == 0

    # Empty selection on new exec -> fail-closed (exit 2, never runs default ~/.codex!)
    rc_empty_pick = routed_bin.main(["exec", "--json", "-"])
    assert rc_empty_pick != 0
    assert len(launched) == 0


def test_r1_10_multiprocess_thread_affinity_and_no_silent_overwrite(tmp_path: Path):
    """R1-10: Two OS processes writing distinct tids concurrently keep both; conflicting alias raises."""
    ctx = mp.get_context("fork")
    for i in range(15):
        barrier = ctx.Barrier(2)
        err_q = ctx.Queue()
        p1 = ctx.Process(target=_mp_thread_writer_worker, args=(str(tmp_path), f"tid_a_{i}", "a1", barrier, err_q))
        p2 = ctx.Process(target=_mp_thread_writer_worker, args=(str(tmp_path), f"tid_b_{i}", "a2", barrier, err_q))
        p1.start(); p2.start()
        p1.join(timeout=10); p2.join(timeout=10)
        assert err_q.empty()
        assert router.lookup_thread_account(f"tid_a_{i}", accounts_root=tmp_path)["alias"] == "a1"
        assert router.lookup_thread_account(f"tid_b_{i}", accounts_root=tmp_path)["alias"] == "a2"

    # Conflicting alias on same tid MUST refuse silent overwrite
    with pytest.raises(router.RoutingError):
        router.remember_thread_account(
            "tid_a_0",
            alias="a2",
            codex_home=str(tmp_path / "a2"),
            accounts_root=tmp_path,
        )


def test_r1_11_cache_invalidation_generation_and_concurrent_admission(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """R1-11: Stale probe cannot resurrect invalidated cache; two OS processes cannot both take tight 10% headroom."""
    pool_c = tmp_path / "cache_pool"
    _make_fake_pool(pool_c, ["a1"])
    now = time.time()

    def slow_probe(alias: str, home: Path, timeout: float = 20.0):
        # Another process invalidates a1 while slow_probe is running!
        router.invalidate_cache(pool_c, alias)
        return _snap(alias, used_pct=10.0, resets_in_hours=100.0, base_time=now, home_root=str(pool_c))

    monkeypatch.setattr(router, "probe_account", slow_probe)
    router.probe_all_accounts(pool_c, use_cache=False)
    # Because generation advanced during probe, stale entry MUST NOT be written into cache!
    assert "a1" not in router.load_cache(pool_c)

    # Concurrent OS admission: tight has 10% rem, each medium job costs 6% -> at most ONE gets tight!
    pool_r = tmp_path / "reserve_pool"
    _make_fake_pool(pool_r, ["tight", "roomy"])
    ctx = mp.get_context("fork")
    barrier = ctx.Barrier(2)
    q = ctx.Queue()
    p1 = ctx.Process(target=_mp_concurrent_admission_worker, args=(str(pool_r), barrier, 0.3, q))
    p2 = ctx.Process(target=_mp_concurrent_admission_worker, args=(str(pool_r), barrier, 0.3, q))
    p1.start(); p2.start()
    p1.join(timeout=15); p2.join(timeout=15)
    picks = [q.get(timeout=5)[0], q.get(timeout=5)[0]]
    assert sorted(picks) == ["roomy", "tight"]
    # After exit, reservations are released cleanly
    with router.pool_lock(pool_r):
        assert router._active_reserved_by_alias_unlocked(pool_r, time.time()) == {}


def test_r1_12_supervised_signal_forwarding_terminates_child_tree(tmp_path: Path):
    """R1-12: SIGTERM to wrapper terminates supervised child process group cleanly without orphans."""
    pid_file = tmp_path / "child.pid"
    wrapper_code = f"""
import os, sys, time
sys.path.insert(0, {str(RELAY_DIR)!r})
import codex_routed_bin
child_cmd = [sys.executable, "-c", "import os, time; open({str(pid_file)!r}, 'w').write(str(os.getpid())); time.sleep(30)"]
rc, _ = codex_routed_bin.run_supervised_codex(child_cmd, env=os.environ.copy())
sys.exit(rc)
"""
    proc = subprocess.Popen([sys.executable, "-c", wrapper_code], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    deadline = time.time() + 5.0
    while not pid_file.exists() and time.time() < deadline:
        time.sleep(0.05)
    assert pid_file.exists()
    child_pid = int(pid_file.read_text(encoding="utf-8").strip())

    proc.send_signal(signal.SIGTERM)
    proc.wait(timeout=5.0)
    time.sleep(0.15)
    # Child process MUST be dead (zero orphan!)
    assert not router._pid_is_alive(child_pid)


# ─── R1-05, R1-15, R1-18 (Loop Controller Hardening) ────────────────────────

def test_r1_05_r1_15_r1_18_loop_controller_termination_idempotency_and_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    proj = tmp_path / "proj"
    proj.mkdir()
    fake_pool = tmp_path / "pool"
    _make_fake_pool(fake_pool, ["zl701465", "erzhu419-gmail"])
    monkeypatch.setenv("CODEX_ACCOUNTS_ROOT", str(fake_pool))
    monkeypatch.setattr(
        router,
        "probe_all_accounts",
        lambda root=None, **kw: [
            _snap("zl701465", used_pct=85, resets_in_hours=79.0, voucher_exp_hours=[64.7], home_root=str(fake_pool)),
            _snap("erzhu419-gmail", used_pct=25, resets_in_hours=156.0, voucher_exp_hours=[64.8], home_root=str(fake_pool)),
        ],
    )

    assert loop_controller.main([
        "configure", str(proj), "--loop-type", "code",
        "--max-rounds", "2", "--min-rounds", "2", "--require-evidence",
    ]) == 0
    capsys.readouterr()

    # Round 1: open a P0 + P1 issue
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "r1"]) == 0
    capsys.readouterr()

    # R1-05: Verdict `pass` without explicit --goal-achieved AND round < min_rounds MUST NOT complete!
    ev1 = proj / "r1_ev.md"
    ev1.write_text("round 1 evidence", encoding="utf-8")
    assert loop_controller.main([
        "record-round", str(proj), "--loop-type", "code",
        "--verdict", "pass",
        "--open-issues-json", json.dumps([
            {"id": "I-1", "severity": "P0", "summary": "bug 1"},
            {"id": "I-2", "severity": "P1", "summary": "bug 2"},
        ]),
        "--evidence-file", str(ev1),
    ]) == 0
    out1 = json.loads(capsys.readouterr().out)
    assert out1["status"] == "active"

    # R1-15: Exact idempotent replay succeeds; conflicting payload for same round is rejected!
    assert loop_controller.main([
        "record-round", str(proj), "--loop-type", "code",
        "--round", "1",
        "--verdict", "pass",
        "--open-issues-json", json.dumps([
            {"id": "I-1", "severity": "P0", "summary": "bug 1"},
            {"id": "I-2", "severity": "P1", "summary": "bug 2"},
        ]),
        "--evidence-file", str(ev1),
    ]) == 0
    replay_out = json.loads(capsys.readouterr().out)
    assert replay_out.get("idempotent_replay") is True

    assert loop_controller.main([
        "record-round", str(proj), "--loop-type", "code",
        "--round", "1", "--verdict", "code_stage_complete", "--goal-achieved",
    ]) == 1
    capsys.readouterr()

    # Round 2: forged --p0-count 0 while I-1 is still open MUST be rejected (R1-05)!
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "r2"]) == 0
    capsys.readouterr()
    assert loop_controller.main([
        "record-round", str(proj), "--loop-type", "code",
        "--verdict", "code_stage_complete", "--p0-count", "0", "--goal-achieved",
    ]) == 1
    capsys.readouterr()

    # R1-18: Tampered SHA256 MUST be rejected!
    ev2 = proj / "r2_ev.md"
    ev2.write_text("round 2 verified", encoding="utf-8")
    good_sha = hashlib.sha256(ev2.read_bytes()).hexdigest()
    assert loop_controller.main([
        "record-round", str(proj), "--loop-type", "code",
        "--verdict", "code_stage_complete", "--resolved-id", "I-1", "--resolved-id", "I-2",
        "--verify-sha256", f"{ev2}={'0' * 64}", "--tests-passed", "--goal-achieved",
    ]) == 1
    capsys.readouterr()

    # Valid Round 2 resolving I-1 & I-2 with verified evidence + passing tests -> COMPLETED!
    assert loop_controller.main([
        "record-round", str(proj), "--loop-type", "code",
        "--verdict", "code_stage_complete", "--resolved-id", "I-1", "--resolved-id", "I-2",
        "--evidence-file", str(ev2), "--verify-sha256", f"{ev2}={good_sha}",
        "--tests-passed", "--disagreement", "aligned", "--goal-achieved",
    ]) == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["status"] == "completed"
    assert out2["round_record"]["evidence_files"][0]["sha256"] == good_sha
    assert router.read_active_loop_context(accounts_root=fake_pool, cwd=proj) is None

    # R1-15: Stale routing merge after completion MUST NOT revive status back to running!
    merged = loop_controller.merge_codex_routing_state(proj, {"selected": {"alias": "zl701465"}}, expected_round=2)
    assert merged["status"] == "completed"

    # R1-05: Reaching max_rounds with unresolved P0 -> `budget_exhausted` (NEVER `completed`!)
    proj2 = tmp_path / "proj_exhaust"
    proj2.mkdir()
    assert loop_controller.main(["configure", str(proj2), "--loop-type", "code", "--max-rounds", "1", "--initial-issue", "still broken"]) == 0
    capsys.readouterr()
    assert loop_controller.main(["next-round", str(proj2), "--loop-type", "code", "--skip-codex-probe"]) == 0
    capsys.readouterr()
    assert loop_controller.main(["record-round", str(proj2), "--loop-type", "code", "--verdict", "needs_targeted_fix", "--not-goal-achieved"]) == 0
    out_ex = json.loads(capsys.readouterr().out)
    assert out_ex["status"] == "budget_exhausted"
    assert out_ex["should_continue"] is False


def test_sanitize_config_and_bridge_env(tmp_path: Path):
    raw = 'model = "gpt-6.1-terra"\nopenai_api_key = "sk-secret"\nnetwork_access = "enabled"\n'
    cleaned = router.sanitize_config_toml(raw)
    assert "sk-secret" not in cleaned
    assert 'model = "gpt-6.1-terra"' in cleaned

    env_empty = bridge.build_upstream_env(base_env={}, accounts_root=tmp_path)
    assert "CODEX_BIN" not in env_empty

    _make_fake_pool(tmp_path, ["zl701465"])
    env_routed = bridge.build_upstream_env(base_env={}, accounts_root=tmp_path)
    assert env_routed["CODEX_BIN"].endswith("codex_routed_bin.py")

    env_off = bridge.build_upstream_env(base_env={"CODEX_ROUTER_DISABLED": "1"}, accounts_root=tmp_path)
    assert "CODEX_BIN" not in env_off
