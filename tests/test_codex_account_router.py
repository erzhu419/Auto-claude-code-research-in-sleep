"""Comprehensive unit, OS multi-process barrier, fault-injection, and integration tests for R1-01..R1-18 + while-loop."""

from __future__ import annotations

import hashlib
import json
import multiprocessing as mp
import os
import signal
import stat
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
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
VALID_SHA = "42fc7b5a1b2c3d4e5f60718293a4b5c6d7e8f901"


def _snap(
    alias: str,
    *,
    used_pct: float = 0.0,
    resets_in_hours: float | None = 120.0,
    voucher_exp_hours: list[float | None] | None = None,
    credits_balance: float = 10000.0,
    ordinary_allowed: bool = True,
    secondary_used_pct: float | None = None,
    secondary_resets_in_hours: float | None = None,
    error: str | None = None,
    base_time: float = T0,
    home_root: str = "/tmp/fake-accounts",
    voucher_prefix: str | None = None,
) -> router.AccountSnapshot:
    vouchers = [
        router.ResetCredit(
            id=f"{voucher_prefix or ('v_' + alias)}_{idx}",
            status="available",
            granted_at=int(base_time - 20 * DAY),
            expires_at=int(base_time + h * HOUR) if h is not None else None,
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


def _authorize_ws(root: Path, ws: Path, *, loop_id: str = "loop_test", state_version: int = 1) -> int:
    ws.mkdir(parents=True, exist_ok=True)
    _, applied, epoch = router.write_active_loop_context(
        {
            "loop_id": loop_id,
            "state_version": state_version,
            "wsl_project_root": str(ws),
            "status": "running",
            "routing_mode": "auto",
            "expected_demand_windows": 1.0,
            "backup_auto_redeem": {"enabled": True},
        },
        accounts_root=root,
    )
    assert applied is True
    return epoch


# ─── Multiprocess Workers (top-level for pickle / fork safety) ──────────────

def _mp_thread_writer_worker(accounts_root_str: str, tid: str, alias: str, barrier: Any, err_q: Any) -> None:
    try:
        barrier.wait(timeout=15)
        router.remember_thread_account(
            tid,
            alias=alias,
            codex_home=f"{accounts_root_str}/{alias}",
            accounts_root=Path(accounts_root_str),
        )
    except Exception as exc:
        err_q.put(repr(exc))


def _mp_concurrent_redeem_worker(
    mode: str,
    accounts_root_str: str,
    ws_str: str,
    auth_epoch: int,
    counter_path_str: str,
    barrier: Any,
    out_q: Any,
) -> None:
    root = Path(accounts_root_str)
    counter_path = Path(counter_path_str)
    now = time.time()

    def fake_probe(alias: str, home: Path, timeout: float = 20.0) -> router.AccountSnapshot:
        cnt = int(counter_path.read_text(encoding="utf-8").strip() or "0") if counter_path.exists() else 0
        used = 0.0 if (alias == "a1" and cnt >= 1) else 100.0
        return _snap(
            alias,
            used_pct=used,
            resets_in_hours=120.0,
            voucher_exp_hours=[48.0] if cnt == 0 else [],
            base_time=now,
            home_root=accounts_root_str,
        )

    def fake_rpc(home: Path, reqs: Any, timeout: float = 20.0):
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
    barrier.wait(timeout=15)
    if mode == "manual":
        res = router.redeem_voucher("a1", accounts_root=root)
        out_q.put(("manual", bool(res.get("ok"))))
    else:
        policy = router.BackupAutoRedeemPolicy(enabled=True)
        best, _, ev, _ = router.pick_with_backup_auto_redeem(
            root,
            job_size="medium",
            use_cache=False,
            backup_policy=policy,
            expected_demand_windows=1.0,
            workspace_cwd=ws_str,
            expected_auth_epoch=auth_epoch,
        )
        out_q.put(("auto", best.snapshot.alias if best else None, bool(ev and ev.get("ok"))))


def _mp_single_tight_admission_worker(
    accounts_root_str: str,
    barrier: Any,
    hold_sec: float,
    out_q: Any,
) -> None:
    root = Path(accounts_root_str)
    now = time.time()

    def fake_probe(alias: str, home: Path, timeout: float = 20.0):
        return _snap("tight", used_pct=90.0, resets_in_hours=72.0, voucher_exp_hours=[48.0], base_time=now, home_root=accounts_root_str)

    router.probe_account = fake_probe  # type: ignore[assignment]
    barrier.wait(timeout=15)
    best, _, _, res_id = router.pick_with_backup_auto_redeem(
        root,
        job_size="medium",  # 6% cost -> single tight account (10% rem, NO roomy fallback) admits AT MOST ONE!
        use_cache=False,
        reserve=True,
    )
    out_q.put((best.snapshot.alias if best else None, res_id))
    time.sleep(hold_sec)
    if res_id:
        router.release_reservation(root, res_id)


def _mp_revoke_before_sent_consumer(
    accounts_root_str: str,
    ws_str: str,
    auth_epoch: int,
    rpc_counter_str: str,
    b_enter: Any,
    b_revoked: Any,
    out_q: Any,
) -> None:
    root = Path(accounts_root_str)
    counter = Path(rpc_counter_str)
    now = time.time()
    router.probe_account = lambda alias, home, timeout=20.0: _snap(  # type: ignore[assignment]
        alias, used_pct=100.0, resets_in_hours=120.0, voucher_exp_hours=[48.0], base_time=now, home_root=accounts_root_str
    )

    def fake_rpc(home: Path, reqs: Any, timeout: float = 20.0):
        counter.write_text("1", encoding="utf-8")
        return ({1: {"id": 1, "result": {}}, 2: {"id": 2, "result": {"outcome": "reset"}}}, "")

    router._app_server_rpc = fake_rpc  # type: ignore[assignment]

    def hook() -> None:
        b_enter.wait(timeout=10)
        b_revoked.wait(timeout=10)

    _, _, ev, _ = router.pick_with_backup_auto_redeem(
        root,
        use_cache=False,
        backup_policy=router.BackupAutoRedeemPolicy(enabled=True),
        expected_demand_windows=1.0,
        workspace_cwd=ws_str,
        expected_auth_epoch=auth_epoch,
        before_consume_hook=hook,
    )
    out_q.put(ev)


def _mp_revoke_before_sent_revoker(
    accounts_root_str: str,
    ws_str: str,
    b_enter: Any,
    b_revoked: Any,
) -> None:
    b_enter.wait(timeout=10)
    router.revoke_loop_context(ws_str, accounts_root=Path(accounts_root_str), reason="completed")
    b_revoked.wait(timeout=10)


def _mp_delayed_running_publisher(
    st_json: str,
    accounts_root_str: str,
    b_paused: Any,
    b_release: Any,
    out_q: Any,
) -> None:
    st = json.loads(st_json)

    def hook() -> None:
        b_paused.wait(timeout=10)
        b_release.wait(timeout=10)

    ctx = loop_controller.sync_active_loop_router_context(
        st,
        accounts_root=Path(accounts_root_str),
        before_publish_hook=hook,
    )
    out_q.put(ctx)


# ─── Core Optimizer Tests + R1-13 + R1-14 ───────────────────────────────────

def test_real_world_three_account_wave_srpt_ordering():
    snaps = [
        _snap("acct-a", used_pct=5, resets_in_hours=167.5, voucher_exp_hours=[65.2, 91.7, 355.6]),
        _snap("acct-b", used_pct=25, resets_in_hours=156.4, voucher_exp_hours=[64.8, 91.3, 355.3]),
        _snap("acct-c", used_pct=84, resets_in_hours=79.0, voucher_exp_hours=[64.7, 91.3, 355.2]),
    ]
    ranked = router.score_accounts(snaps, now=T0, job_size="medium")
    assert [r.snapshot.alias for r in ranked] == ["acct-c", "acct-b", "acct-a"]


def test_r1_13_strict_lexicographic_srpt_beats_reset_compression():
    snaps = [
        _snap("u84_close_reset", used_pct=84, resets_in_hours=30.0, voucher_exp_hours=[24.0]),
        _snap("u85_far_reset", used_pct=85, resets_in_hours=160.0, voucher_exp_hours=[24.0]),
    ]
    assert [r.snapshot.alias for r in router.score_accounts(snaps, now=T0, job_size="medium")] == [
        "u85_far_reset", "u84_close_reset"
    ]

    snaps_tie = [
        _snap("tie_far", used_pct=85, resets_in_hours=160.0, voucher_exp_hours=[24.0]),
        _snap("tie_close", used_pct=85, resets_in_hours=30.0, voucher_exp_hours=[24.0]),
    ]
    assert [r.snapshot.alias for r in router.score_accounts(snaps_tie, now=T0, job_size="medium")] == [
        "tie_close", "tie_far"
    ]


def test_r1_14_milp_blocked_with_voucher_and_50pct_redeem_floor():
    """R1-14: Blocked account with voucher + in-horizon reset gets 0% free; unblocked <50% used cannot redeem."""
    snaps_blocked = [
        _snap(
            "blocked_with_voucher",
            used_pct=10.0,
            resets_in_hours=12.0,  # in-horizon reset!
            voucher_exp_hours=[18.0],  # available voucher!
            ordinary_allowed=False,
            secondary_used_pct=100.0,
            secondary_resets_in_hours=6.0,
        )
    ]
    plan = router.plan_schedule(snaps_blocked, now=T0, daily_load=0.5, horizon_days=2, slot_hours=6)
    assert "error" not in plan
    assert plan["free_served_pct"] == 0.0
    assert plan["planned_redemptions"] == []
    assert plan["credits_overflow_pct"] == pytest.approx(plan["total_demand_pct"], abs=0.2)

    # Unblocked account at 10% used with low demand (total 1-day load 20% -> max usage 30% < 50% floor!)
    snaps_low = [
        _snap("low_used", used_pct=10.0, resets_in_hours=120.0, voucher_exp_hours=[18.0]),
    ]
    plan_low = router.plan_schedule(snaps_low, now=T0, daily_load=0.2, horizon_days=1, slot_hours=6)
    assert "error" not in plan_low
    assert plan_low["planned_redemptions"] == []  # Cannot redeem below 50% executable manual floor!

    # Multi-account capacity conservation check
    snaps3 = [
        _snap("acct-c", used_pct=84, resets_in_hours=79.0, voucher_exp_hours=[64.7, 91.3, 355.2]),
        _snap("acct-b", used_pct=25, resets_in_hours=156.4, voucher_exp_hours=[64.8, 91.3, 355.3]),
        _snap("acct-a", used_pct=5, resets_in_hours=167.5, voucher_exp_hours=[65.2, 91.7, 355.6]),
    ]
    plan3 = router.plan_schedule(snaps3, now=T0, daily_load=1.0, horizon_days=7, slot_hours=6)
    assert plan3["credits_overflow_pct"] == 0.0
    assert plan3["free_served_pct"] + plan3["credits_overflow_pct"] == pytest.approx(plan3["total_demand_pct"], abs=0.2)
    for r in plan3["planned_redemptions"]:
        assert r["used_pct_at_redeem"] >= 49.9
        assert not r["voucher_id"].endswith("_2")


# ─── R1-01, R1-02, R1-06, R1-07, R1-16, R1-17 (Transactional Safety) ────────

def test_r1_02_r1_07_dual_window_recovery_unknown_voucher_and_independent_b(tmp_path: Path):
    policy = router.BackupAutoRedeemPolicy(enabled=True)

    # Peer probe error MUST block Trigger A (voucher > 120h so single-account Trigger B does not apply)
    dec, _ = router.evaluate_backup_auto_redeem(
        [_snap("a1", used_pct=99, resets_in_hours=120.0, voucher_exp_hours=[200.0]), _snap("a2", error="timeout")],
        policy=policy, expected_demand_windows=1.0, now=T0, accounts_root=tmp_path,
    )
    assert dec is None

    # R1-02: Peer blocked ONLY by secondary window resetting in 1h (primary 40%, 48h) -> earliest recovery = 1h < 24h -> BLOCK Trigger A!
    snaps_sec_1h = [
        _snap("a1", used_pct=99.0, resets_in_hours=120.0, voucher_exp_hours=[200.0]),
        _snap("peer_sec_1h", used_pct=40.0, resets_in_hours=48.0, secondary_used_pct=100.0, secondary_resets_in_hours=1.0),
    ]
    dec_sec, _ = router.evaluate_backup_auto_redeem(
        snaps_sec_1h, policy=policy, expected_demand_windows=1.0, now=T0, accounts_root=tmp_path,
    )
    assert dec_sec is None

    # R1-02: Unknown-expiry voucher (expires_at=None) and already-expired voucher MUST be rejected!
    snaps_unknown_v = [_snap("a1", used_pct=99.0, resets_in_hours=120.0, voucher_exp_hours=[None])]
    dec_uv, _ = router.evaluate_backup_auto_redeem(
        snaps_unknown_v, policy=policy, expected_demand_windows=1.0, now=T0, accounts_root=tmp_path,
    )
    assert dec_uv is None

    snaps_expired_v = [_snap("a1", used_pct=99.0, resets_in_hours=120.0, voucher_exp_hours=[-0.5])]
    dec_ev, _ = router.evaluate_backup_auto_redeem(
        snaps_expired_v, policy=policy, expected_demand_windows=1.0, now=T0, accounts_root=tmp_path,
    )
    assert dec_ev is None

    # NaN / Inf demand rejected
    snaps_valid = [_snap("a1", used_pct=99, resets_in_hours=120.0, voucher_exp_hours=[48.0])]
    for bad in (float("nan"), float("inf"), float("-inf")):
        d_bad, _ = router.evaluate_backup_auto_redeem(
            snaps_valid, policy=policy, expected_demand_windows=bad, now=T0, accounts_root=tmp_path,
        )
        assert d_bad is None

    # R1-07 preserved: Trigger A blocked by peer 8h reset MUST NOT suppress independent Trigger B (voucher 1h, cand 48h)
    dec_b, _ = router.evaluate_backup_auto_redeem(
        [
            _snap("peer_soon", used_pct=100, resets_in_hours=8.0, voucher_exp_hours=[60.0]),
            _snap("cand_imminent", used_pct=100, resets_in_hours=48.0, voucher_exp_hours=[1.0]),
        ],
        policy=policy, expected_demand_windows=1.0, now=T0, accounts_root=tmp_path,
    )
    assert dec_b is not None and dec_b.trigger == "IMMINENT_VOUCHER_DEATH_RESCUE" and dec_b.alias == "cand_imminent"


def test_r1_06_init_missing_result_sends_zero_consume_in_real_rpc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """R1-06: Actual _app_server_rpc receiving initialize without 'result' MUST NOT send consume (consume=0)."""
    pool = tmp_path / "pool"
    _make_fake_pool(pool, ["a1"])
    log_file = tmp_path / "rpc_methods.log"
    fake_codex = tmp_path / "fake_codex.py"
    fake_codex.write_text(
        f"""#!/usr/bin/env python3
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    m = msg.get("method")
    with open({str(log_file)!r}, "a", encoding="utf-8") as fh:
        fh.write(str(m) + "\\n")
    if m == "initialize":
        # Malformed initialize response: missing 'result'!
        sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "id": msg["id"]}}) + "\\n")
        sys.stdout.flush()
""",
        encoding="utf-8",
    )
    fake_codex.chmod(fake_codex.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("CODEX_REAL_BIN", str(fake_codex))

    resps, _ = router._app_server_rpc(
        pool / "a1",
        [("account/rateLimitResetCredit/consume", {"creditId": "v1", "idempotencyKey": "k1"})],
        timeout=5.0,
    )
    methods_seen = log_file.read_text(encoding="utf-8").splitlines()
    assert methods_seen == ["initialize"]
    assert "account/rateLimitResetCredit/consume" not in methods_seen
    state, ok, _ = router._classify_consume_rpc_outcome(resps)
    assert state == "FAILED" and ok is False


def test_r1_16_durable_cooldown_corrupt_freeze_unknown_retention_and_manual_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """R1-16: Crash before audit preserves cooldown; corrupt journal freezes; 210 txs keep UNKNOWN; manual blocked."""
    pool = tmp_path / "pool"
    _make_fake_pool(pool, ["a1"])
    ws = tmp_path / "ws"
    epoch = _authorize_ws(pool, ws)
    now = time.time()

    monkeypatch.setattr(
        router,
        "probe_account",
        lambda alias, home, timeout=20.0: _snap(
            alias, used_pct=100.0, resets_in_hours=120.0, voucher_exp_hours=[48.0], base_time=now, home_root=str(pool)
        ),
    )

    # 1. Crash after CONFIRMED before audit append -> NO auto_redeem_audit.jsonl exists, yet cooldown MUST hold!
    router._save_consume_tx_unlocked(
        pool,
        [{
            "tx_id": "tx_conf_1",
            "state": "CONFIRMED",
            "source": "auto",
            "alias": "a1",
            "confirmed_at": now - 60.0,
            "updated_at": now - 60.0,
        }],
        now=now,
    )
    assert not (router.get_state_dir(pool) / "auto_redeem_audit.jsonl").exists()
    dec_cool, note_cool = router.evaluate_backup_auto_redeem(
        [_snap("a1", used_pct=99.0, resets_in_hours=120.0, voucher_exp_hours=[48.0], base_time=now, home_root=str(pool))],
        policy=router.BackupAutoRedeemPolicy(enabled=True, cooldown_hours=6.0),
        expected_demand_windows=1.0,
        now=now,
        accounts_root=pool,
    )
    assert dec_cool is None and "cooldown" in note_cool

    # 2. Retention pruning with 210 manual FAILED rows MUST NOT prune an older UNKNOWN row!
    txs = [{"tx_id": "tx_unk_old", "state": "UNKNOWN", "source": "auto", "alias": "a1", "created_at": now - 100000, "updated_at": now - 100000}]
    for i in range(210):
        txs.append({"tx_id": f"tx_fail_{i}", "state": "FAILED", "source": "manual", "alias": "a1", "created_at": now + i, "updated_at": now + i})
    router._save_consume_tx_unlocked(pool, txs, now=now + 300)
    pending = router.list_pending_unknown_transactions(pool)
    assert [t["tx_id"] for t in pending] == ["tx_unk_old"]

    # 3. Non-forced manual redeem MUST be blocked by pending UNKNOWN tx; --force overrides!
    rpc_calls: list[Any] = []
    monkeypatch.setattr(
        router,
        "_app_server_rpc",
        lambda home, reqs, timeout=20.0: (rpc_calls.append(reqs) or {1: {"id": 1, "result": {}}, 2: {"id": 2, "result": {"outcome": "reset"}}}, ""),
    )
    res_man_blocked = router.redeem_voucher("a1", accounts_root=pool, force=False)
    assert res_man_blocked["ok"] is False and res_man_blocked["tx_state"] == "FROZEN"
    assert len(rpc_calls) == 0

    res_man_force = router.redeem_voucher("a1", accounts_root=pool, force=True)
    assert res_man_force["ok"] is True and len(rpc_calls) == 1

    # 4. Corrupt consume_tx.json MUST fail closed (FROZEN_CORRUPT_JOURNAL) for BOTH auto & manual!
    router._consume_tx_path(pool).write_text("{corrupt json!!!", encoding="utf-8")
    res_corrupt_man = router.redeem_voucher("a1", accounts_root=pool, force=True)
    assert res_corrupt_man["ok"] is False and res_corrupt_man["tx_state"] == "FROZEN_CORRUPT_JOURNAL"
    _, _, ev_corrupt_auto, _ = router.pick_with_backup_auto_redeem(
        pool,
        use_cache=False,
        backup_policy=router.BackupAutoRedeemPolicy(enabled=True),
        expected_demand_windows=1.0,
        workspace_cwd=ws,
        expected_auth_epoch=epoch,
    )
    assert ev_corrupt_auto is not None and ev_corrupt_auto["tx_state"] == "FROZEN_CORRUPT_JOURNAL"


def test_r1_01_voucher_binding_and_manual_vs_auto_barrier_race(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """R1-01: Voucher ID change aborts (rpc=0); manual vs auto OS barrier race consumes AT MOST ONCE."""
    pool_chg = tmp_path / "chg_pool"
    _make_fake_pool(pool_chg, ["a1"])
    ws = tmp_path / "ws_chg"
    epoch = _authorize_ws(pool_chg, ws)
    now = time.time()
    calls = {"probe": 0, "rpc": 0}

    def voucher_changing_probe(alias: str, home: Path, timeout: float = 20.0):
        calls["probe"] += 1
        # Initial probe + in-lock full probe see v_old_0; final candidate re-probe inside _execute_redeem_tx sees v_new_0!
        prefix = "v_old" if calls["probe"] <= 2 else "v_new"
        return _snap(
            alias, used_pct=100.0, resets_in_hours=120.0, voucher_exp_hours=[48.0],
            base_time=now, home_root=str(pool_chg), voucher_prefix=prefix,
        )

    monkeypatch.setattr(router, "probe_account", voucher_changing_probe)
    monkeypatch.setattr(
        router,
        "_app_server_rpc",
        lambda home, reqs, timeout=20.0: (calls.__setitem__("rpc", calls["rpc"] + 1) or {}, ""),
    )
    _, _, ev, _ = router.pick_with_backup_auto_redeem(
        pool_chg,
        use_cache=False,
        backup_policy=router.BackupAutoRedeemPolicy(enabled=True),
        expected_demand_windows=1.0,
        workspace_cwd=ws,
        expected_auth_epoch=epoch,
    )
    assert ev is not None and ev["ok"] is False and calls["rpc"] == 0

    # Manual vs Auto OS barrier race -> total consume calls MUST equal 1!
    pool_mp = tmp_path / "mp_manual_vs_auto"
    _make_fake_pool(pool_mp, ["a1"])
    ws_mp = tmp_path / "ws_mp"
    epoch_mp = _authorize_ws(pool_mp, ws_mp)
    counter = tmp_path / "consume_count.txt"
    counter.write_text("0", encoding="utf-8")

    ctx = mp.get_context("fork")
    barrier = ctx.Barrier(2)
    q = ctx.Queue()
    p_man = ctx.Process(target=_mp_concurrent_redeem_worker, args=("manual", str(pool_mp), str(ws_mp), epoch_mp, str(counter), barrier, q))
    p_auto = ctx.Process(target=_mp_concurrent_redeem_worker, args=("auto", str(pool_mp), str(ws_mp), epoch_mp, str(counter), barrier, q))
    p_man.start(); p_auto.start()
    p_man.join(timeout=15); p_auto.join(timeout=15)
    assert p_man.exitcode == 0 and p_auto.exitcode == 0
    assert int(counter.read_text(encoding="utf-8").strip()) == 1


def test_r1_17_unbound_rejected_and_real_cross_process_revoke_before_sent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """R1-17: Unbound call rejected (rpc=0); real 2nd OS process revoking before SENT -> ABORTED_AUTH_REVOKED, rpc=0."""
    pool = tmp_path / "pool"
    _make_fake_pool(pool, ["a1"])
    now = time.time()
    rpc_calls: list[Any] = []
    monkeypatch.setattr(
        router,
        "probe_account",
        lambda alias, home, timeout=20.0: _snap(
            alias, used_pct=100.0, resets_in_hours=120.0, voucher_exp_hours=[48.0], base_time=now, home_root=str(pool)
        ),
    )
    monkeypatch.setattr(router, "_app_server_rpc", lambda *a, **kw: (rpc_calls.append(a) or {}, ""))

    # 1. Unbound workspace_cwd=None / expected_auth_epoch=None MUST be rejected!
    _, _, ev_unbound, _ = router.pick_with_backup_auto_redeem(
        pool,
        use_cache=False,
        backup_policy=router.BackupAutoRedeemPolicy(enabled=True),
        expected_demand_windows=1.0,
        workspace_cwd=None,
        expected_auth_epoch=None,
    )
    assert ev_unbound is not None and ev_unbound["tx_state"] == "ABORTED_AUTH_REVOKED"
    assert len(rpc_calls) == 0

    # 2. Real second OS process calls router.revoke_loop_context while consumer is paused right before SENT!
    ws = tmp_path / "proj_live"
    epoch = _authorize_ws(pool, ws)
    rpc_counter = tmp_path / "rpc_cnt.txt"
    rpc_counter.write_text("0", encoding="utf-8")

    ctx = mp.get_context("fork")
    b_enter = ctx.Barrier(2)
    b_revoked = ctx.Barrier(2)
    q = ctx.Queue()
    p_cons = ctx.Process(
        target=_mp_revoke_before_sent_consumer,
        args=(str(pool), str(ws), epoch, str(rpc_counter), b_enter, b_revoked, q),
    )
    p_rev = ctx.Process(
        target=_mp_revoke_before_sent_revoker,
        args=(str(pool), str(ws), b_enter, b_revoked),
    )
    p_cons.start(); p_rev.start()
    p_cons.join(timeout=15); p_rev.join(timeout=15)
    assert p_cons.exitcode == 0 and p_rev.exitcode == 0
    ev_live = q.get(timeout=5)
    assert ev_live["ok"] is False and ev_live["tx_state"] == "ABORTED_AUTH_REVOKED"
    assert int(rpc_counter.read_text(encoding="utf-8").strip()) == 0


# ─── R1-03, R1-04, R1-08, R1-09, R1-10, R1-11, R1-12 ────────────────────────

def test_r1_03_workspace_isolation_delayed_running_barrier_and_legacy_mirror_removed(tmp_path: Path):
    """R1-03: Delayed 'running' publish after revoke MUST NOT resurrect auth; legacy mirror removed."""
    pool = tmp_path / "pool"
    _make_fake_pool(pool, ["a1"])
    legacy = router.get_state_dir(pool) / "active_loop_context.json"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text('{"stale": true}', encoding="utf-8")

    proj_a = tmp_path / "proj_a"
    proj_b = tmp_path / "proj_b"
    nested_sub = proj_a / "nested_other_repo"
    (proj_a / "subpkg").mkdir(parents=True)
    proj_b.mkdir()
    (nested_sub / ".git").mkdir(parents=True)
    symlink_a = tmp_path / "link_to_a"
    symlink_a.symlink_to(proj_a)

    _authorize_ws(pool, proj_a, loop_id="loop_A", state_version=2)
    assert not legacy.exists()  # Obsolete legacy mirror deleted!
    assert router.read_active_loop_context(accounts_root=pool, cwd=proj_a) is not None
    assert router.read_active_loop_context(accounts_root=pool, cwd=proj_a / "subpkg") is not None
    assert router.read_active_loop_context(accounts_root=pool, cwd=symlink_a) is not None
    assert router.read_active_loop_context(accounts_root=pool, cwd=proj_b) is None
    assert router.read_active_loop_context(accounts_root=pool, cwd=nested_sub) is None

    # Barrier race: stale running snapshot (state_version=2) pauses, loop revokes at state_version=3,
    # stale publisher resumes -> MUST return applied=False and MUST NOT resurrect auth!
    stale_running_st = {
        "loop_id": "loop_A",
        "state_version": 2,
        "loop_type": "code",
        "project_name": "proj_a",
        "wsl_project_root": str(proj_a),
        "status": "running",
        "current_round": 1,
        "termination": {"max_rounds": 4},
        "steps": {"codex_audit": {"enabled": True, "effort": "ultra", "account_routing": {"enabled": True, "mode": "auto", "backup_auto_redeem": {"enabled": True}}}},
    }
    ctx = mp.get_context("fork")
    b_paused = ctx.Barrier(2)
    b_release = ctx.Barrier(2)
    q = ctx.Queue()
    p_pub = ctx.Process(
        target=_mp_delayed_running_publisher,
        args=(json.dumps(stale_running_st), str(pool), b_paused, b_release, q),
    )
    p_pub.start()
    b_paused.wait(timeout=10)
    router.revoke_loop_context(proj_a, accounts_root=pool, reason="completed", loop_id="loop_A", state_version=3)
    b_release.wait(timeout=10)
    p_pub.join(timeout=10)
    assert p_pub.exitcode == 0
    pub_ctx = q.get(timeout=5)
    assert pub_ctx["applied"] is False
    assert router.read_active_loop_context(accounts_root=pool, cwd=proj_a) is None


def test_r1_04_empty_pool_and_vanished_auth_fail_closed_everywhere(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """R1-04: Empty pool or vanished final auth.json fails closed in routed_bin, loop_controller, and bridge."""
    empty_pool = tmp_path / "empty_pool"
    empty_pool.mkdir()
    monkeypatch.setenv("CODEX_ACCOUNTS_ROOT", str(empty_pool))
    monkeypatch.delenv("CODEX_ROUTER_DISABLED", raising=False)

    launched: list[Any] = []
    monkeypatch.setattr(routed_bin, "run_supervised_codex", lambda *a, **kw: (launched.append(a) or (0, None)))

    # 1. codex_routed_bin fails closed on empty pool
    assert routed_bin.main(["exec", "--json", "-"]) == 2
    assert len(launched) == 0

    # 2. loop_controller.cmd_run_codex fails closed on empty pool (NEVER falls back to ~/.codex!)
    proj = tmp_path / "proj"
    proj.mkdir()
    assert loop_controller.main(["configure", str(proj), "--loop-type", "code", "--max-rounds", "2"]) == 0
    assert loop_controller.main(["run-codex", str(proj), "--prompt", "audit"]) == 1
    assert len(launched) == 0

    # 3. Last auth.json disappears from a configured pool -> bridge STILL injects fail-closed routed_bin!
    pool2 = tmp_path / "vanished_pool"
    _make_fake_pool(pool2, ["only1"])
    router.get_state_dir(pool2).mkdir(parents=True, exist_ok=True)
    (pool2 / "only1" / "auth.json").unlink()
    env_vanished = bridge.build_upstream_env(base_env={}, accounts_root=pool2)
    assert env_vanished["CODEX_BIN"].endswith("codex_routed_bin.py")
    monkeypatch.setenv("CODEX_ACCOUNTS_ROOT", str(pool2))
    assert routed_bin.main(["exec", "--json", "-"]) == 2
    assert len(launched) == 0


def test_r1_08_r1_09_argv_parsing_ambiguous_last_standalone_run_and_cross_process_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """R1-08 & R1-09: exec help/fork, unknown subcmd, ambiguous --last, standalone router run, controller->routed_bin resume."""
    assert router.parse_codex_argv(["exec", "help"]).kind == "passthrough"
    assert router.parse_codex_argv(["exec", "--help"]).kind == "passthrough"
    pf1 = router.parse_codex_argv(["exec", "fork", "tid-fork-1", "--json"])
    assert pf1.kind == "fork" and pf1.thread_id == "tid-fork-1"
    pf2 = router.parse_codex_argv(["fork", "--last"])
    assert pf2.kind == "fork" and pf2.is_last is True
    pu = router.parse_codex_argv(["boguscmd", "arg1"])
    assert pu.kind == "unknown_subcmd" and pu.subcommand == "boguscmd"

    pool = tmp_path / "pool"
    _make_fake_pool(pool, ["a1", "a2"])
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("CODEX_ACCOUNTS_ROOT", str(pool))
    monkeypatch.delenv("CODEX_ROUTER_DISABLED", raising=False)

    # Unknown subcmd & unknown fork rejected fail-closed with 0 pick/consume/launches
    launched: list[Any] = []
    picks: list[Any] = []
    monkeypatch.setattr(routed_bin, "run_supervised_codex", lambda *a, **kw: (launched.append(a) or (0, None)))
    monkeypatch.setattr(router, "pick_with_backup_auto_redeem", lambda *a, **kw: (picks.append(a) or (None, [], None, None)))

    assert routed_bin.main(["boguscmd", "x"]) == 2
    assert routed_bin.main(["exec", "fork", "unknown-tid"]) == 2
    assert len(launched) == 0 and len(picks) == 0

    # Ambiguous --last (two threads in same workspace owned by different homes) MUST fail closed!
    router.remember_thread_account("t1", alias="a1", codex_home=str(pool / "a1"), accounts_root=pool, workspace=str(ws))
    router.remember_thread_account("t2", alias="a2", codex_home=str(pool / "a2"), accounts_root=pool, workspace=str(ws))
    assert router.lookup_last_thread_for_workspace(ws, accounts_root=pool) is None
    assert routed_bin.main(["-C", str(ws), "resume", "--last"]) == 2
    assert len(launched) == 0 and len(picks) == 0

    # Standalone `codex_account_router.py run` obeys resume affinity (unknown -> fail closed, 0 launches)
    assert router.main(["--accounts-root", str(pool), "run", "--", "exec", "resume", "unknown-standalone"]) == 2
    assert len(launched) == 0

    # Real cross-process E2E: controller create -> new-process codex_routed_bin resume uses exact pinned CODEX_HOME!
    monkeypatch.undo()
    monkeypatch.setenv("CODEX_ACCOUNTS_ROOT", str(pool))
    monkeypatch.delenv("CODEX_ROUTER_DISABLED", raising=False)
    homes_log = tmp_path / "homes.log"
    fake_codex = tmp_path / "fake_codex_exec.py"
    fake_codex.write_text(
        f"""#!/usr/bin/env python3
import json, os, sys
_ = sys.stdin.read() if not sys.stdin.isatty() else ""
with open({str(homes_log)!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"argv": sys.argv[1:], "home": os.environ.get("CODEX_HOME")}}) + "\\n")
if "resume" not in sys.argv:
    print(json.dumps({{"type": "thread.started", "thread_id": "thr-cross-99"}}), flush=True)
""",
        encoding="utf-8",
    )
    fake_codex.chmod(fake_codex.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("CODEX_REAL_BIN", str(fake_codex))
    monkeypatch.setattr(
        router,
        "probe_account",
        lambda alias, home, timeout=20.0: _snap(
            alias,
            used_pct=80.0 if alias == "a1" else 20.0,
            resets_in_hours=72.0,
            voucher_exp_hours=[48.0],
            base_time=time.time(),
            home_root=str(pool),
        ),
    )
    proj = tmp_path / "proj_e2e"
    proj.mkdir()
    assert loop_controller.main(["configure", str(proj), "--loop-type", "code", "--max-rounds", "2"]) == 0
    assert loop_controller.main(["run-codex", str(proj), "--prompt", "create thread"]) == 0
    # Now spawn an independent OS process running codex_routed_bin.py to resume thr-cross-99!
    env_sub = os.environ.copy()
    env_sub["CODEX_ACCOUNTS_ROOT"] = str(pool)
    env_sub["CODEX_REAL_BIN"] = str(fake_codex)
    r_sub = subprocess.run(
        [sys.executable, str(RELAY_DIR / "codex_routed_bin.py"), "exec", "resume", "thr-cross-99", "-"],
        input="follow-up\n",
        text=True,
        env=env_sub,
        capture_output=True,
    )
    assert r_sub.returncode == 0
    entries = [json.loads(line) for line in homes_log.read_text(encoding="utf-8").splitlines()]
    assert len(entries) == 2
    assert entries[0]["home"] == str(pool / "a1")
    assert entries[1]["home"] == str(pool / "a1")


def test_r1_10_100x_multiprocess_thread_affinity_and_conflict_rejection(tmp_path: Path):
    """R1-10: 100 OS-process barrier pairs preserve all 200 entries with valid JSON; conflicting alias raises."""
    ctx = mp.get_context("fork")
    for i in range(100):
        barrier = ctx.Barrier(2)
        err_q = ctx.Queue()
        p1 = ctx.Process(target=_mp_thread_writer_worker, args=(str(tmp_path), f"tid_a_{i}", "a1", barrier, err_q))
        p2 = ctx.Process(target=_mp_thread_writer_worker, args=(str(tmp_path), f"tid_b_{i}", "a2", barrier, err_q))
        p1.start(); p2.start()
        p1.join(timeout=15); p2.join(timeout=15)
        assert p1.exitcode == 0 and p2.exitcode == 0
        assert err_q.empty()

    raw_file = router.get_state_dir(tmp_path) / "thread_accounts.json"
    parsed = json.loads(raw_file.read_text(encoding="utf-8"))
    assert len(parsed) == 200
    for i in range(100):
        assert parsed[f"tid_a_{i}"]["alias"] == "a1"
        assert parsed[f"tid_b_{i}"]["alias"] == "a2"

    with pytest.raises(router.RoutingError):
        router.remember_thread_account("tid_a_0", alias="a2", codex_home=str(tmp_path / "a2"), accounts_root=tmp_path)


def test_r1_11_single_tight_admission_live_pid_ttl_gen_reprobe_and_resume_reservation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """R1-11: Single tight account admits <=1 of 2 6% jobs; live PID kept past TTL; resume reserves & releases."""
    # 1. Single tight account (10% rem, NO fallback!) racing 2 OS processes requesting 6% each -> at most ONE admitted!
    pool_single = tmp_path / "single_tight"
    _make_fake_pool(pool_single, ["tight"])
    ctx = mp.get_context("fork")
    barrier = ctx.Barrier(2)
    q = ctx.Queue()
    p1 = ctx.Process(target=_mp_single_tight_admission_worker, args=(str(pool_single), barrier, 0.3, q))
    p2 = ctx.Process(target=_mp_single_tight_admission_worker, args=(str(pool_single), barrier, 0.3, q))
    p1.start(); p2.start()
    p1.join(timeout=15); p2.join(timeout=15)
    picks = [q.get(timeout=5)[0], q.get(timeout=5)[0]]
    assert picks.count("tight") == 1
    assert picks.count(None) == 1

    # 2. Live PID reservation MUST NOT be dropped even when created_at is 10 hours past TTL! Dead PID IS dropped.
    now = time.time()
    kept, _ = router._prune_reservations_unlocked(
        {
            "live_old": {"alias": "a1", "cost": 0.06, "pid": os.getpid(), "created_at": now - 36000, "ttl_sec": 60.0},
            "dead_new": {"alias": "a1", "cost": 0.06, "pid": 999999, "created_at": now, "ttl_sec": 7200.0},
        },
        now,
    )
    assert "live_old" in kept
    assert "dead_new" not in kept

    # 3. Stale generation mid-probe MUST force fresh re-probe before admission!
    pool_gen = tmp_path / "gen_pool"
    _make_fake_pool(pool_gen, ["a1"])
    probe_cnt = {"n": 0}

    def gen_bumping_probe(alias: str, home: Path, timeout: float = 20.0):
        probe_cnt["n"] += 1
        if probe_cnt["n"] == 1:
            router.invalidate_cache(pool_gen, alias)
            return _snap(alias, used_pct=10.0, resets_in_hours=100.0, base_time=now, home_root=str(pool_gen))
        # Second (fresh in-lock) probe reveals account is actually 100% exhausted!
        return _snap(alias, used_pct=100.0, resets_in_hours=100.0, base_time=now, home_root=str(pool_gen))

    monkeypatch.setattr(router, "probe_account", gen_bumping_probe)
    best, _, _, res_id = router.pick_with_backup_auto_redeem(pool_gen, use_cache=False, reserve=True)
    assert probe_cnt["n"] == 2
    assert best is None and res_id is None

    # 4. Resume creates reservation during run and releases it on exit
    pool_res = tmp_path / "resume_res_pool"
    _make_fake_pool(pool_res, ["a1"])
    router.remember_thread_account("tid-res-1", alias="a1", codex_home=str(pool_res / "a1"), accounts_root=pool_res)
    monkeypatch.setenv("CODEX_ACCOUNTS_ROOT", str(pool_res))
    monkeypatch.delenv("CODEX_ROUTER_DISABLED", raising=False)
    seen_reserved: list[dict[str, float]] = []

    def check_res_inside_run(*a: Any, **kw: Any):
        with router.pool_lock(pool_res):
            seen_reserved.append(router._active_reserved_by_alias_unlocked(pool_res, time.time()))
        return 0, None

    monkeypatch.setattr(routed_bin, "run_supervised_codex", check_res_inside_run)
    assert routed_bin.main(["exec", "resume", "tid-res-1", "-"]) == 0
    assert seen_reserved and seen_reserved[0].get("a1", 0.0) > 0.0
    with router.pool_lock(pool_res):
        assert router._active_reserved_by_alias_unlocked(pool_res, time.time()) == {}


def test_r1_12_sigkill_escalation_and_bridge_process_group_cleanup(tmp_path: Path):
    """R1-12: Non-cooperative child trapping SIGTERM is killed via bounded SIGKILL; bridge cleans child tree on EOF."""
    # 1. codex_routed_bin bounded SIGKILL escalation against SIGTERM-ignoring child
    pid_file = tmp_path / "stubborn_child.pid"
    wrapper_code = f"""
import os, sys
sys.path.insert(0, {str(RELAY_DIR)!r})
import codex_routed_bin
child_src = "import os, signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); open({str(pid_file)!r}, 'w').write(str(os.getpid())); time.sleep(30)"
rc, _ = codex_routed_bin.run_supervised_codex([sys.executable, "-c", child_src], env=os.environ.copy(), term_grace_sec=0.25)
sys.exit(rc)
"""
    proc = subprocess.Popen([sys.executable, "-c", wrapper_code], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    deadline = time.time() + 5.0
    while not pid_file.exists() and time.time() < deadline:
        time.sleep(0.05)
    assert pid_file.exists()
    child_pid = int(pid_file.read_text(encoding="utf-8").strip())

    t0 = time.time()
    proc.send_signal(signal.SIGTERM)
    rc = proc.wait(timeout=5.0)
    elapsed = time.time() - t0
    assert elapsed < 3.0
    assert rc >= 128 or rc < 0
    time.sleep(0.1)
    assert not router._pid_is_alive(child_pid)

    # 2. codex_wsl_bridge bounded termination of stubborn child on stdin EOF
    bridge_pid_file = tmp_path / "bridge_child.pid"
    bridge_runner = f"""
import os, sys
sys.path.insert(0, {str(RELAY_DIR)!r})
import codex_wsl_bridge
child_src = "import os, signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); open({str(bridge_pid_file)!r}, 'w').write(str(os.getpid())); time.sleep(30)"
rc = codex_wsl_bridge.run_bridge([sys.executable, "-c", child_src], env=os.environ.copy(), term_grace_sec=0.2)
sys.exit(rc)
"""
    bproc = subprocess.Popen(
        [sys.executable, "-c", bridge_runner],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    deadline = time.time() + 5.0
    while not bridge_pid_file.exists() and time.time() < deadline:
        time.sleep(0.05)
    assert bridge_pid_file.exists()
    b_child_pid = int(bridge_pid_file.read_text(encoding="utf-8").strip())
    assert bproc.stdin is not None
    bproc.stdin.close()  # EOF!
    bproc.wait(timeout=5.0)
    time.sleep(0.1)
    assert not router._pid_is_alive(b_child_pid)


# ─── R1-05, R1-15, R1-18 + True While-Loop (Loop Controller Hardening) ──────

def test_r1_05_r1_15_r1_18_strict_controller_gates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    proj = tmp_path / "proj"
    proj.mkdir()
    fake_pool = tmp_path / "pool"
    _make_fake_pool(fake_pool, ["acct-c", "acct-b"])
    monkeypatch.setenv("CODEX_ACCOUNTS_ROOT", str(fake_pool))
    monkeypatch.setattr(
        router,
        "probe_all_accounts",
        lambda root=None, **kw: [
            _snap("acct-c", used_pct=85, resets_in_hours=79.0, voucher_exp_hours=[64.7], home_root=str(fake_pool)),
            _snap("acct-b", used_pct=25, resets_in_hours=156.0, voucher_exp_hours=[64.8], home_root=str(fake_pool)),
        ],
    )

    # Default Code Loop now has strict evidence & dual-verdict gate enabled WITHOUT needing extra flags!
    assert loop_controller.main([
        "configure", str(proj), "--loop-type", "code", "--max-rounds", "3", "--min-rounds", "2",
    ]) == 0
    cfg_st = json.loads(capsys.readouterr().out)["state"]
    assert cfg_st["termination"]["require_evidence_for_completion"] is True
    assert cfg_st["termination"]["require_dual_verdicts_for_completion"] is True

    # R1-05: Recording Round 2 directly without Round 1 MUST be rejected!
    assert loop_controller.main([
        "record-round", str(proj), "--loop-type", "code", "--round", "2",
        "--verdict", "code_stage_complete", "--goal-achieved",
    ]) == 1
    capsys.readouterr()

    # Open Round 1 cleanly
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "r1"]) == 0
    r1_info = json.loads(capsys.readouterr().out)
    r1_batch_dir = Path(r1_info["batch"]["paths"]["batch_dir"])
    ev1 = r1_batch_dir / "attachments" / "r1_ev.md"
    ev1.write_text("round 1 evidence", encoding="utf-8")

    assert loop_controller.main([
        "record-round", str(proj), "--loop-type", "code",
        "--verdict", "needs_targeted_fix",
        "--open-issues-json", json.dumps([
            {"id": "I-1", "severity": "P0", "summary": "bug 1"},
            {"id": "I-2", "severity": "P1", "summary": "bug 2"},
        ]),
        "--evidence-file", str(ev1),
    ]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "active"

    # R1-15: Identical replay succeeds; CHANGING issue summary (same count!) MUST be rejected!
    assert loop_controller.main([
        "record-round", str(proj), "--loop-type", "code", "--round", "1",
        "--verdict", "needs_targeted_fix",
        "--open-issues-json", json.dumps([
            {"id": "I-1", "severity": "P0", "summary": "bug 1"},
            {"id": "I-2", "severity": "P1", "summary": "bug 2"},
        ]),
        "--evidence-file", str(ev1),
    ]) == 0
    assert json.loads(capsys.readouterr().out).get("idempotent_replay") is True

    assert loop_controller.main([
        "record-round", str(proj), "--loop-type", "code", "--round", "1",
        "--verdict", "needs_targeted_fix",
        "--open-issues-json", json.dumps([
            {"id": "I-1", "severity": "P0", "summary": "DIFFERENT SUMMARY"},
            {"id": "I-2", "severity": "P1", "summary": "bug 2"},
        ]),
        "--evidence-file", str(ev1),
    ]) == 1
    capsys.readouterr()

    # Open Round 2
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "r2"]) == 0
    r2_info = json.loads(capsys.readouterr().out)
    r2_batch_dir = Path(r2_info["batch"]["paths"]["batch_dir"])
    ev2 = r2_batch_dir / "attachments" / "r2_verdict.md"
    ev2.write_text("round 2 verified verdict", encoding="utf-8")
    good_sha2 = hashlib.sha256(ev2.read_bytes()).hexdigest()

    # R1-18: Missing commit/tests/reviewers OR cross-batch evidence (ev1 during batch 2!) MUST NOT complete!
    st_r2 = loop_controller.load_state(proj, "code")
    cross_ev = loop_controller.collect_and_verify_evidence(
        [str(ev1)], [], active_batch_dir=r2_batch_dir, workflow_dir=proj / "workflow"
    )
    assert cross_ev[0]["cross_batch_violation"] is True
    # Check evaluate_termination directly against missing/invalid commit, missing dual verdict, cross-batch, failed tests:
    fake_rounds = list(st_r2["rounds"]) + [{"round": 2}]
    st_eval = {**st_r2, "rounds": fake_rounds}
    base_good_rec = {
        "round": 2,
        "batch": st_r2["active_batch"],
        "verdict": "code_stage_complete",
        "p0_count": 0,
        "p1_count": 0,
        "unresolved_prev_count": 0,
        "new_direction_proposed": False,
        "disagreement_status": "aligned",
        "goal_achieved": True,
        "commit_sha": VALID_SHA,
        "tests_verified": True,
        "tier1_verdict": "code_stage_complete",
        "tier2_verdict": "code_stage_complete",
        "evidence_files": loop_controller.collect_and_verify_evidence(
            [str(ev2)], [f"{ev2}={good_sha2}"], active_batch_dir=r2_batch_dir, workflow_dir=proj / "workflow"
        ),
    }
    assert loop_controller.evaluate_termination(st_eval, {**base_good_rec, "commit_sha": "not-a-sha"})[2] != "completed"
    assert loop_controller.evaluate_termination(st_eval, {**base_good_rec, "tests_verified": None})[2] != "completed"
    assert loop_controller.evaluate_termination(st_eval, {**base_good_rec, "tests_verified": False})[2] != "completed"
    assert loop_controller.evaluate_termination(st_eval, {**base_good_rec, "tier2_verdict": "needs_targeted_fix"})[2] != "completed"
    assert loop_controller.evaluate_termination(st_eval, {**base_good_rec, "tier1_verdict": None})[2] != "completed"
    assert loop_controller.evaluate_termination(st_eval, {**base_good_rec, "evidence_files": cross_ev})[2] != "completed"
    assert loop_controller.evaluate_termination(st_eval, base_good_rec)[2] == "completed"

    # Full valid CLI completion with active-batch SHA256 evidence + commit + passing tests + dual approval -> COMPLETED!
    assert loop_controller.main([
        "record-round", str(proj), "--loop-type", "code",
        "--verdict", "code_stage_complete",
        "--resolved-id", "I-1", "--resolved-id", "I-2",
        "--commit-sha", VALID_SHA,
        "--evidence-file", str(ev2), "--verify-sha256", f"{ev2}={good_sha2}",
        "--tests-passed",
        "--tier1-verdict", "code_stage_complete",
        "--tier2-verdict", "code_stage_complete",
        "--disagreement", "aligned", "--goal-achieved",
    ]) == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["status"] == "completed"
    assert router.read_active_loop_context(accounts_root=fake_pool, cwd=proj) is None

    # R1-15: Cross-loop reset rejects stale merge_codex_routing_state via loop_id CAS!
    old_loop_id = cfg_st["loop_id"]
    assert loop_controller.main(["configure", str(proj), "--loop-type", "code", "--reset", "--max-rounds", "3"]) == 0
    new_cfg = json.loads(capsys.readouterr().out)["state"]
    assert new_cfg["loop_id"] != old_loop_id
    merged = loop_controller.merge_codex_routing_state(
        proj, {"selected": {"alias": "stale"}}, expected_loop_id=old_loop_id, expected_round=0
    )
    assert merged.get("codex_routing_last") is None


def test_true_while_loop_continuous_and_full_round_pause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    """True while-loop runs continuously across rounds, pauses ONLY after a full round, then resumes to completion."""
    proj = tmp_path / "while_proj"
    proj.mkdir()
    fake_pool = tmp_path / "pool"
    _make_fake_pool(fake_pool, ["a1"])
    monkeypatch.setenv("CODEX_ACCOUNTS_ROOT", str(fake_pool))

    assert loop_controller.main([
        "configure", str(proj), "--loop-type", "code", "--max-rounds", "4", "--min-rounds", "2",
    ]) == 0
    capsys.readouterr()

    # Mock per-round worker script:
    # - Round 1: opens P0 -> should_continue=True (loop automatically advances to Round 2!)
    # - Round 2: triggers ping_pong -> finishes full Round 2, THEN pauses for human decision!
    # - Round 3 (after resume): resolves P0 with active-batch SHA256 evidence + commit + tests + dual approval -> completed!
    worker = tmp_path / "round_worker.py"
    worker.write_text(
        f"""#!/usr/bin/env python3
import hashlib, json, os
from pathlib import Path
r = int(os.environ["LOOP_ROUND"])
bdir = Path(os.environ["LOOP_BATCH_DIR"])
att = Path(os.environ["LOOP_ATTACHMENTS_DIR"]) / f"r{{r}}_verdict.md"
att.write_text(f"# Round {{r}} Verdict\\n", encoding="utf-8")
sha = hashlib.sha256(att.read_bytes()).hexdigest()
if r == 1:
    payload = {{
        "verdict": "needs_targeted_fix",
        "open_issues": [{{"id": "W-1", "severity": "P0", "summary": "fix edge case"}}],
        "disagreement": "aligned",
        "goal_achieved": False,
        "commit_sha": {VALID_SHA!r},
        "evidence_files": [str(att)],
        "verify_sha256": [f"{{att}}={{sha}}"],
        "tests_verified": False,
        "tier1_verdict": "needs_targeted_fix",
        "tier2_verdict": "needs_targeted_fix",
    }}
elif r == 2:
    payload = {{
        "verdict": "needs_targeted_fix",
        "disagreement": "ping_pong",
        "goal_achieved": False,
        "commit_sha": {VALID_SHA!r},
        "evidence_files": [str(att)],
        "verify_sha256": [f"{{att}}={{sha}}"],
        "tests_verified": True,
        "tier1_verdict": "needs_targeted_fix",
        "tier2_verdict": "needs_targeted_fix",
    }}
else:
    payload = {{
        "verdict": "code_stage_complete",
        "resolved_ids": ["W-1"],
        "disagreement": "aligned",
        "goal_achieved": True,
        "commit_sha": {VALID_SHA!r},
        "evidence_files": [str(att)],
        "verify_sha256": [f"{{att}}={{sha}}"],
        "tests_verified": True,
        "tier1_verdict": "code_stage_complete",
        "tier2_verdict": "code_stage_complete",
    }}
Path(os.environ["LOOP_VERDICT_JSON"]).write_text(json.dumps(payload), encoding="utf-8")
""",
        encoding="utf-8",
    )

    # First run: executes Round 1 + full Round 2, then pauses cleanly!
    assert loop_controller.main([
        "while-loop", str(proj), "--loop-type", "code", "--slug-prefix", "auto",
        "--skip-codex-probe",
        "--work-cmd", f"{sys.executable} {worker}",
    ]) == 0
    out_run1 = json.loads(capsys.readouterr().out)
    assert out_run1["rounds_executed"] == 2
    assert out_run1["final_status"] == "paused"
    assert [h["round"] for h in out_run1["history"]] == [1, 2]

    # Resume after human tie-break: runs Round 3 and completes automatically!
    assert loop_controller.main([
        "while-loop", str(proj), "--loop-type", "code", "--slug-prefix", "auto",
        "--skip-codex-probe",
        "--work-cmd", f"{sys.executable} {worker}",
    ]) == 0
    out_run2 = json.loads(capsys.readouterr().out)
    assert out_run2["rounds_executed"] == 1
    assert out_run2["final_status"] == "completed"
    assert router.read_active_loop_context(accounts_root=fake_pool, cwd=proj) is None


def test_while_loop_remind_after_4_rounds_and_manual_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    """While-loop exceeding 4 continuous rounds (round 5 > 4) finishes round 5, triggers human reminder & pauses; user can stop or resume."""
    proj = tmp_path / "remind_proj"
    proj.mkdir()
    fake_pool = tmp_path / "pool"
    _make_fake_pool(fake_pool, ["a1"])
    monkeypatch.setenv("CODEX_ACCOUNTS_ROOT", str(fake_pool))

    assert loop_controller.main([
        "configure", str(proj), "--loop-type", "code",
        "--max-rounds", "10", "--remind-after-rounds", "4",
    ]) == 0
    capsys.readouterr()

    non_converging_worker = tmp_path / "non_converging_worker.py"
    non_converging_worker.write_text(
        f"""#!/usr/bin/env python3
import hashlib, json, os
from pathlib import Path
r = int(os.environ["LOOP_ROUND"])
att = Path(os.environ["LOOP_ATTACHMENTS_DIR"]) / f"r{{r}}_audit.md"
att.write_text(f"# Round {{r}} audit\\n", encoding="utf-8")
sha = hashlib.sha256(att.read_bytes()).hexdigest()
payload = {{
    "verdict": "needs_targeted_fix",
    "open_issues": [{{"id": f"D-{{r}}", "severity": "P1", "summary": f"open item from round {{r}}"}}],
    "resolved_ids": [f"D-{{r - 1}}"] if r > 1 else [],
    "disagreement": "aligned",
    "goal_achieved": False,
    "commit_sha": {VALID_SHA!r},
    "evidence_files": [str(att)],
    "verify_sha256": [f"{{att}}={{sha}}"],
    "tests_verified": True,
    "tier1_verdict": "needs_targeted_fix",
    "tier2_verdict": "needs_targeted_fix",
}}
Path(os.environ["LOOP_VERDICT_JSON"]).write_text(json.dumps(payload), encoding="utf-8")
""",
        encoding="utf-8",
    )

    # Runs Rounds 1, 2, 3, 4 automatically, crosses >4 on Round 5, finishes Round 5, then pauses with human_reminder!
    assert loop_controller.main([
        "while-loop", str(proj), "--loop-type", "code", "--slug-prefix", "rem",
        "--skip-codex-probe",
        "--work-cmd", f"{sys.executable} {non_converging_worker}",
    ]) == 0
    out1 = json.loads(capsys.readouterr().out)
    assert out1["rounds_executed"] == 5
    assert [h["round"] for h in out1["history"]] == [1, 2, 3, 4, 5]
    assert out1["final_status"] == "paused"
    assert out1["reminder_triggered"] is True
    assert any("human_reminder:" in r for r in out1["stop_reasons"])
    assert router.read_active_loop_context(accounts_root=fake_pool, cwd=proj) is None

    # User manually intervenes to STOP -> marks stopped_by_user, keeps auth revoked, further while-loop does 0 rounds!
    assert loop_controller.main([
        "stop", str(proj), "--loop-type", "code", "--reason", "user manual stop after >4 rounds reminder",
    ]) == 0
    stop_out = json.loads(capsys.readouterr().out)
    assert stop_out["status"] == "stopped_by_user"
    assert router.read_active_loop_context(accounts_root=fake_pool, cwd=proj) is None

    assert loop_controller.main([
        "while-loop", str(proj), "--loop-type", "code", "--slug-prefix", "rem",
        "--skip-codex-probe",
        "--work-cmd", f"{sys.executable} {non_converging_worker}",
    ]) == 0
    out_after_stop = json.loads(capsys.readouterr().out)
    assert out_after_stop["rounds_executed"] == 0
    assert out_after_stop["final_status"] == "stopped_by_user"

    # Also verify resume path resets rounds_since_human_ack=0 and allows continuing cleanly
    proj2 = tmp_path / "resume_proj"
    proj2.mkdir()
    assert loop_controller.main([
        "configure", str(proj2), "--loop-type", "code",
        "--max-rounds", "10", "--remind-after-rounds", "4",
    ]) == 0
    capsys.readouterr()
    assert loop_controller.main([
        "while-loop", str(proj2), "--loop-type", "code", "--slug-prefix", "res",
        "--skip-codex-probe",
        "--work-cmd", f"{sys.executable} {non_converging_worker}",
    ]) == 0
    assert json.loads(capsys.readouterr().out)["rounds_executed"] == 5
    assert loop_controller.main(["resume", str(proj2), "--loop-type", "code", "--note", "keep going"]) == 0
    res_out = json.loads(capsys.readouterr().out)
    assert res_out["status"] == "active" and res_out["rounds_since_human_ack"] == 0
    assert router.read_active_loop_context(accounts_root=fake_pool, cwd=proj2) is not None


def test_sanitize_config_and_bridge_env(tmp_path: Path):
    raw = 'model = "gpt-6.1-terra"\nopenai_api_key = "sk-secret"\nnetwork_access = "enabled"\n'
    cleaned = router.sanitize_config_toml(raw)
    assert "sk-secret" not in cleaned
    assert 'model = "gpt-6.1-terra"' in cleaned

    env_empty = bridge.build_upstream_env(base_env={}, accounts_root=tmp_path)
    assert "CODEX_BIN" not in env_empty

    _make_fake_pool(tmp_path, ["acct-c"])
    env_routed = bridge.build_upstream_env(base_env={}, accounts_root=tmp_path)
    assert env_routed["CODEX_BIN"].endswith("codex_routed_bin.py")

    env_off = bridge.build_upstream_env(base_env={"CODEX_ROUTER_DISABLED": "1"}, accounts_root=tmp_path)
    assert "CODEX_BIN" not in env_off


def test_unified_wsl_shim_no_recursion_and_ephemeral_micro_cost(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Unified ~/.local/bin/codex shim must never recurse into itself, and --ephemeral uses micro reservation cost."""
    fake_home = tmp_path / "home"
    bin_dir = fake_home / ".local" / "bin"
    bin_dir.mkdir(parents=True)
    real_bin = bin_dir / "codex-real"
    real_bin.write_text("#!/bin/sh\necho real\n", encoding="utf-8")
    shim_bin = bin_dir / "codex"
    shim_bin.write_text("#!/bin/sh\nexec python3 /path/codex_routed_bin.py \"$@\"\n", encoding="utf-8")

    monkeypatch.delenv("CODEX_REAL_BIN", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    assert router._is_routed_wrapper_bin(shim_bin) is True
    assert router._is_routed_wrapper_bin(real_bin) is False
    assert router.resolve_real_codex_bin() == str(real_bin)

    p_eph = router.parse_codex_argv([
        "-a", "never", "exec", "--sandbox", "read-only", "--ephemeral", "--json",
        "-c", 'model_reasoning_effort="medium"', "--model", "gpt-6.2-sol", "-",
    ])
    assert p_eph.kind == "exec_new"
    assert p_eph.is_ephemeral is True
    assert p_eph.job_size == "micro"
    assert router.JOB_SIZE_COSTS["micro"] == 0.005


def test_pool_wide_5day_zero_pct_auto_redeem_and_workspace_revoke_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """5-day (120h) expiring voucher auto-redeems earliest voucher at 0% remaining across unified pool, while explicit workspace revokes stay blocked."""
    pool = tmp_path / "pool"
    _make_fake_pool(pool, ["a1", "a2"])
    policy = router.BackupAutoRedeemPolicy(enabled=True)  # default rescue_imminent_voucher_hours=120.0, min_used=100.0

    # 1. a1 at 100% (0% remaining) with vouchers expiring in 72h (<=5d) & 200h, natural reset 120h >= 36h,
    #    even while a2 still has 80% free -> MUST pick a1's EARLIEST expiring voucher (72h)!
    dec, _ = router.evaluate_backup_auto_redeem(
        [
            _snap("a1", used_pct=100.0, resets_in_hours=120.0, voucher_exp_hours=[72.0, 200.0]),
            _snap("a2", used_pct=20.0, resets_in_hours=150.0, voucher_exp_hours=[200.0]),
        ],
        policy=policy, expected_demand_windows=1.0, now=T0, accounts_root=pool,
    )
    assert dec is not None
    assert dec.trigger == "IMMINENT_VOUCHER_DEATH_RESCUE"
    assert dec.alias == "a1"
    assert dec.voucher.id == "v_a1_0"

    # 1b. ordinary_usage_allowed=False at 95% (< 100% nominal floor, >= 50% hard floor) must pass BOTH evaluator and tx floor
    snap_hard_blocked = _snap(
        "a1", used_pct=95.0, resets_in_hours=120.0, voucher_exp_hours=[48.0], ordinary_allowed=False,
    )
    dec_hb, _ = router.evaluate_backup_auto_redeem(
        [snap_hard_blocked, _snap("a2", used_pct=20.0, resets_in_hours=150.0)],
        policy=policy, expected_demand_windows=1.0, now=T0, accounts_root=pool,
    )
    assert dec_hb is not None and dec_hb.trigger == "IMMINENT_VOUCHER_DEATH_RESCUE"
    monkeypatch.setattr(router, "probe_account", lambda alias, home, timeout=20.0: snap_hard_blocked)
    with router.pool_lock(pool):
        tx_dry = router._execute_redeem_tx_unlocked(
            pool, alias="a1", home=pool / "a1", credit_id=dec_hb.voucher.id,
            min_used_pct=100.0, dry_run=True, force=False, source="manual",
        )
    assert tx_dry["ok"] is True and tx_dry["tx_state"] == "DRY_RUN"

    # 2. Not fully consumed (90% / 97% / 99% used with ordinary_usage_allowed=True), or voucher >5d (150h), or natural reset <36h (20h) -> MUST NOT trigger B!
    for snaps_no in (
        [_snap("a1", used_pct=90.0, resets_in_hours=120.0, voucher_exp_hours=[72.0]), _snap("a2", used_pct=20.0, resets_in_hours=150.0)],
        [_snap("a1", used_pct=97.0, resets_in_hours=120.0, voucher_exp_hours=[72.0]), _snap("a2", used_pct=20.0, resets_in_hours=150.0)],
        [_snap("a1", used_pct=99.0, resets_in_hours=120.0, voucher_exp_hours=[72.0]), _snap("a2", used_pct=20.0, resets_in_hours=150.0)],
        [_snap("a1", used_pct=100.0, resets_in_hours=120.0, voucher_exp_hours=[150.0]), _snap("a2", used_pct=20.0, resets_in_hours=150.0)],
        [_snap("a1", used_pct=100.0, resets_in_hours=20.0, voucher_exp_hours=[72.0]), _snap("a2", used_pct=20.0, resets_in_hours=150.0)],
    ):
        d_no, _ = router.evaluate_backup_auto_redeem(
            snaps_no, policy=policy, expected_demand_windows=1.0, now=T0, accounts_root=pool,
        )
        assert d_no is None

    # 3. Pool-wide persistent policy authorizes arbitrary workspace (e.g. Hegel) even >48h later,
    #    while an explicitly revoked workspace STILL stays blocked!
    hegel_ws = tmp_path / "hegel_project"
    stopped_ws = tmp_path / "stopped_project"
    hegel_ws.mkdir(); stopped_ws.mkdir()

    entry = router.set_pool_auto_redeem_policy(pool, enabled=True, rescue_imminent_voucher_hours=120.0)
    assert entry["authorized"] is True and entry["persistent"] is True
    router.revoke_loop_context(stopped_ws, accounts_root=pool, reason="stopped_by_user")

    ctx_hegel = router.read_active_loop_context(accounts_root=pool, cwd=hegel_ws, now=time.time() + 48 * HOUR)
    assert ctx_hegel is not None and ctx_hegel["authorized"] is True
    assert ctx_hegel["backup_auto_redeem"]["rescue_imminent_voucher_hours"] == 120.0
    assert router.read_active_loop_context(accounts_root=pool, cwd=stopped_ws) is None

    # Disabling pool-wide policy immediately revokes hegel_ws too
    router.set_pool_auto_redeem_policy(pool, enabled=False)
    assert router.read_active_loop_context(accounts_root=pool, cwd=hegel_ws) is None


def test_quiet_window_stickiness_prevents_mid_burst_account_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Router must NOT switch away from active account mid-burst (e.g. between two questions or after in-place auto-redeem); rotates cleanly only after quiet window or hard exhaustion."""
    pool = tmp_path / "pool"
    _make_fake_pool(pool, ["a1", "a2"])
    monkeypatch.setenv("CODEX_ROUTER_QUIET_SWITCH_SEC", "180")

    now_live = time.time()
    # Scenario 1: a1 just finished Q60 and was reset to 0% used (100% rem), while a2 has 11% used (89% rem).
    # Mathematically Wave-SRPT prefers a2 (89% < 100%), BUT Q61 arrives 5s later (mid-burst < 180s)!
    snaps_post_reset = [
        _snap("a1", used_pct=0.0, resets_in_hours=140.0, voucher_exp_hours=[51.0], base_time=now_live, home_root=str(pool)),
        _snap("a2", used_pct=11.0, resets_in_hours=150.0, voucher_exp_hours=[52.0], base_time=now_live, home_root=str(pool)),
    ]
    monkeypatch.setattr(router, "_probe_all_with_generations", lambda root, **kw: (snaps_post_reset, {"a1": 0, "a2": 0}))

    # Record a1 as the currently active account (last Codex CLI activity 5s ago)
    with router.pool_lock(pool):
        router._touch_active_account_unlocked(pool, "a1", now=now_live - 5.0)

    best_q61, _, _, rid_q61 = router.pick_with_backup_auto_redeem(pool, job_size="micro", reserve=True)
    assert best_q61 is not None and best_q61.snapshot.alias == "a1"
    assert rid_q61 is not None

    # Even while rid_q61 is still in-flight (another live Codex task running), a concurrent call stays on a1!
    best_conc, _, _, rid_conc = router.pick_with_backup_auto_redeem(pool, job_size="micro", reserve=True)
    assert best_conc is not None and best_conc.snapshot.alias == "a1"
    router.release_reservation(pool, rid_q61)
    router.release_reservation(pool, rid_conc)

    # Scenario 2: Quiet window reached (0 live reservations AND 240s idle > 180s, e.g. Web 6 Pro review ran) -> cleanly rotates to a2!
    with router.pool_lock(pool):
        router._touch_active_account_unlocked(pool, "a1", now=now_live - 240.0)
    best_quiet, _, _, rid_quiet = router.pick_with_backup_auto_redeem(pool, job_size="micro", reserve=True)
    assert best_quiet is not None and best_quiet.snapshot.alias == "a2"
    router.release_reservation(pool, rid_quiet)

    # Scenario 3: Hard exhaustion mid-burst (a2 at 100% used, cannot auto-redeem -> tier != 1) MUST still fail over to a1 immediately!
    snaps_a2_dead = [
        _snap("a1", used_pct=10.0, resets_in_hours=140.0, voucher_exp_hours=[51.0], base_time=now_live, home_root=str(pool)),
        _snap("a2", used_pct=100.0, resets_in_hours=150.0, voucher_exp_hours=[], base_time=now_live, home_root=str(pool)),
    ]
    monkeypatch.setattr(router, "_probe_all_with_generations", lambda root, **kw: (snaps_a2_dead, {"a1": 0, "a2": 0}))
    with router.pool_lock(pool):
        router._touch_active_account_unlocked(pool, "a2", now=now_live - 2.0)
    best_failover, _, _, rid_fo = router.pick_with_backup_auto_redeem(pool, job_size="micro", reserve=True)
    assert best_failover is not None and best_failover.snapshot.alias == "a1"
    router.release_reservation(pool, rid_fo)


def test_single_flight_voucher_tail_finish_and_e2e_me_then_gmail_sequence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Single-flight VOUCHER_TAIL_FINISH drains final 3%-14% cleanly without oversubscription,
    unlocks expiring vouchers in-place mid-burst, and finishes stranded 8% peer after quiet window."""
    pool = tmp_path / "pool"
    _make_fake_pool(pool, ["me", "gmail", "zl"])
    ws = tmp_path / "asumption_ws"
    ws.mkdir()
    router.set_pool_auto_redeem_policy(pool, enabled=True, rescue_imminent_voucher_hours=120.0)
    monkeypatch.setenv("CODEX_ROUTER_QUIET_SWITCH_SEC", "180")
    now_live = time.time()

    # 1. Classification boundaries in score_accounts (1% single-flight free admission floor):
    #    - gmail at 92% (8% rem < 15% heavy) WITH voucher -> Tier 1 VOUCHER_TAIL_FINISH when reserved == 0
    #    - nat at 92% (8% rem >= 1%) and nat_99 at 99% (1% rem >= 1%) WITHOUT voucher -> Tier 1 FREE_TAIL_FINISH when reserved == 0
    #    - nat_100 at 100% (0% rem < 1%) -> Tier 3 CREDITS_FALLBACK (blocked to protect paid credits)
    #    - sec_tight at primary=20%, secondary=92% (8% rem >= 1%) -> Tier 1 FREE_TAIL_FINISH when reserved == 0
    snaps_cls = [
        _snap("gmail", used_pct=92.0, resets_in_hours=130.0, voucher_exp_hours=[38.0, 62.0], base_time=now_live, home_root=str(pool)),
        _snap("nat", used_pct=92.0, resets_in_hours=130.0, voucher_exp_hours=[], base_time=now_live, home_root=str(pool)),
        _snap("nat_99", used_pct=99.0, resets_in_hours=130.0, voucher_exp_hours=[], base_time=now_live, home_root=str(pool)),
        _snap("nat_100", used_pct=100.0, resets_in_hours=130.0, voucher_exp_hours=[], base_time=now_live, home_root=str(pool)),
        _snap("sec_tight", used_pct=20.0, secondary_used_pct=92.0, secondary_resets_in_hours=3.0, resets_in_hours=130.0, voucher_exp_hours=[38.0], base_time=now_live, home_root=str(pool)),
    ]
    ranked_heavy = {r.snapshot.alias: r for r in router.score_accounts(snaps_cls, now=now_live, job_size="heavy")}
    assert ranked_heavy["gmail"].tier == 1 and ranked_heavy["gmail"].tier_label == "VOUCHER_TAIL_FINISH"
    assert ranked_heavy["nat"].tier == 1 and ranked_heavy["nat"].tier_label == "FREE_TAIL_FINISH"
    assert ranked_heavy["nat_99"].tier == 1 and ranked_heavy["nat_99"].tier_label == "FREE_TAIL_FINISH"
    assert ranked_heavy["nat_100"].tier == 3 and ranked_heavy["nat_100"].tier_label == "CREDITS_FALLBACK"
    assert ranked_heavy["sec_tight"].tier == 1 and ranked_heavy["sec_tight"].tier_label == "FREE_TAIL_FINISH"

    # Once any tight account has ANY live reservation (> 0), it must NOT be promoted (no concurrent oversubscription!)
    ranked_conc = {
        r.snapshot.alias: r
        for r in router.score_accounts(
            snaps_cls, now=now_live, job_size="heavy", reserved_by_alias={"gmail": 0.02, "nat": 0.02, "sec_tight": 0.02}
        )
    }
    assert ranked_conc["gmail"].tier == 2 and ranked_conc["gmail"].tier_label == "TIGHT_FREE_FINISH"
    assert ranked_conc["nat"].tier == 2 and ranked_conc["nat"].tier_label == "TIGHT_FREE_FINISH"
    assert ranked_conc["sec_tight"].tier == 2 and ranked_conc["sec_tight"].tier_label == "TIGHT_FREE_FINISH"

    # 2. E2E sequence: me in-burst hits 90% (10% rem < 15% heavy) -> stays sticky on me via VOUCHER_TAIL_FINISH!
    #    Concurrent 2nd heavy call spills to gmail/zl without hijacking sticky active_account from in-flight me.
    state: Dict[str, Any] = {
        "me_used": 90.0,
        "me_vouchers": [39.0, 63.0],
        "gmail_used": 92.0,
        "gmail_vouchers": [38.5, 62.5],
        "redeemed": [],
    }

    def live_snaps() -> list[router.AccountSnapshot]:
        return [
            _snap("me", used_pct=state["me_used"], resets_in_hours=140.0, voucher_exp_hours=state["me_vouchers"], base_time=now_live, home_root=str(pool)),
            _snap("gmail", used_pct=state["gmail_used"], resets_in_hours=130.0, voucher_exp_hours=state["gmail_vouchers"], base_time=now_live, home_root=str(pool)),
            _snap("zl", used_pct=17.0, resets_in_hours=146.0, voucher_exp_hours=[65.0], base_time=now_live, home_root=str(pool)),
        ]

    monkeypatch.setattr(router, "_probe_all_with_generations", lambda root, **kw: (live_snaps(), {"me": 0, "gmail": 0, "zl": 0}))
    monkeypatch.setattr(router, "probe_account", lambda alias, home, timeout=20.0: next(s for s in live_snaps() if s.alias == alias))

    def fake_consume_rpc(home: Path, reqs: Any, timeout: float = 20.0):
        alias = home.name
        state["redeemed"].append(alias)
        if alias == "me":
            state["me_used"] = 0.0
            state["me_vouchers"] = state["me_vouchers"][1:]
        elif alias == "gmail":
            state["gmail_used"] = 0.0
            state["gmail_vouchers"] = state["gmail_vouchers"][1:]
        return ({1: {"id": 1, "result": {}}, 2: {"id": 2, "result": {"outcome": "reset"}}}, "")

    monkeypatch.setattr(router, "_app_server_rpc", fake_consume_rpc)

    ctx = router.read_active_loop_context(accounts_root=pool, cwd=ws)
    assert ctx is not None
    policy = router.BackupAutoRedeemPolicy.from_dict(ctx["backup_auto_redeem"])
    auth_epoch = int(ctx["auth_epoch"])

    # Mark me active 5s ago (in-burst)
    with router.pool_lock(pool):
        router._touch_active_account_unlocked(pool, "me", now=now_live - 5.0)

    # Call A (heavy, 15%): me is 90% (10% rem < 15%), MUST stay on me via single-flight tail-finish!
    b1, _, ev1, rid1 = router.pick_with_backup_auto_redeem(
        pool, job_size="heavy", reserve=True, backup_policy=policy,
        expected_demand_windows=1.0, workspace_cwd=ws, expected_auth_epoch=auth_epoch,
    )
    assert b1 is not None and b1.snapshot.alias == "me" and b1.tier_label == "VOUCHER_TAIL_FINISH"
    assert ev1 is None and rid1 is not None

    # Concurrent Call B while Call A is in-flight on me: MUST NOT oversubscribe me, spills safely,
    # AND must NOT hijack sticky active_account away from in-flight me!
    b_spill, _, _, rid_spill = router.pick_with_backup_auto_redeem(
        pool, job_size="heavy", reserve=True, backup_policy=policy,
        expected_demand_windows=1.0, workspace_cwd=ws, expected_auth_epoch=auth_epoch,
    )
    assert b_spill is not None and b_spill.snapshot.alias != "me"
    with router.pool_lock(pool):
        assert router._read_active_account_unlocked(pool)["alias"] == "me"
    router.release_reservation(pool, rid_spill)
    router.release_reservation(pool, rid1)

    # At 98% (not yet 100%), MUST NOT redeem yet AND MUST stay admitted on me via VOUCHER_TAIL_FINISH!
    state["me_used"] = 98.0
    b_98, _, ev_98, rid_98 = router.pick_with_backup_auto_redeem(
        pool, job_size="heavy", reserve=True, backup_policy=policy,
        expected_demand_windows=1.0, workspace_cwd=ws, expected_auth_epoch=auth_epoch,
    )
    assert ev_98 is None and state["redeemed"] == []
    assert b_98 is not None and b_98.snapshot.alias == "me" and b_98.tier_label == "VOUCHER_TAIL_FINISH"
    router.release_reservation(pool, rid_98)

    # Once me reaches 100% -> Call C (still in-burst) auto-redeems me's 12-01 voucher and STAYS on me!
    state["me_used"] = 100.0
    b2, _, ev2, rid2 = router.pick_with_backup_auto_redeem(
        pool, job_size="heavy", reserve=True, backup_policy=policy,
        expected_demand_windows=1.0, workspace_cwd=ws, expected_auth_epoch=auth_epoch,
    )
    assert ev2 is not None and ev2["ok"] is True and ev2["alias"] == "me"
    assert state["redeemed"] == ["me"]
    assert b2 is not None and b2.snapshot.alias == "me" and b2.snapshot.primary_used_pct == 0.0
    router.release_reservation(pool, rid2)

    # Now me's burst finishes and enters quiet window (> 180s) -> router switches to gmail (92%, 8% rem, 12-01 voucher)!
    with router.pool_lock(pool):
        router._touch_active_account_unlocked(pool, "me", now=now_live - 240.0)
    b3, _, ev3, rid3 = router.pick_with_backup_auto_redeem(
        pool, job_size="heavy", reserve=True, backup_policy=policy,
        expected_demand_windows=1.0, workspace_cwd=ws, expected_auth_epoch=auth_epoch,
    )
    assert ev3 is None
    assert b3 is not None and b3.snapshot.alias == "gmail" and b3.tier_label == "VOUCHER_TAIL_FINISH"
    router.release_reservation(pool, rid3)

    # At 99% gmail still finishes single-flight without redeeming early; at 100% it auto-redeems gmail's 12-01 voucher!
    state["gmail_used"] = 99.0
    b3b, _, ev3b, rid3b = router.pick_with_backup_auto_redeem(
        pool, job_size="heavy", reserve=True, backup_policy=policy,
        expected_demand_windows=1.0, workspace_cwd=ws, expected_auth_epoch=auth_epoch,
    )
    assert ev3b is None and state["redeemed"] == ["me"]
    assert b3b is not None and b3b.snapshot.alias == "gmail" and b3b.tier_label == "VOUCHER_TAIL_FINISH"
    router.release_reservation(pool, rid3b)

    state["gmail_used"] = 100.0
    b4, _, ev4, rid4 = router.pick_with_backup_auto_redeem(
        pool, job_size="heavy", reserve=True, backup_policy=policy,
        expected_demand_windows=1.0, workspace_cwd=ws, expected_auth_epoch=auth_epoch,
    )
    assert ev4 is not None and ev4["ok"] is True and ev4["alias"] == "gmail"
    assert state["redeemed"] == ["me", "gmail"]
    assert b4 is not None and b4.snapshot.alias == "gmail" and b4.snapshot.primary_used_pct == 0.0
    router.release_reservation(pool, rid4)


def test_clear_workspace_loop_context_and_tail_zone_cache_guard(tmp_path: Path):
    """Clearing a revoked workspace restores pool-wide `*` inheritance, and tail-zone cache guard flags >=85%."""
    pool = tmp_path / "pool"
    _make_fake_pool(pool, ["a1"])
    ws = tmp_path / "revoked_ws"
    ws.mkdir()

    router.set_pool_auto_redeem_policy(pool, enabled=True, rescue_imminent_voucher_hours=120.0)
    router.revoke_loop_context(ws, accounts_root=pool, reason="stopped_by_user")
    assert router.read_active_loop_context(accounts_root=pool, cwd=ws) is None

    res = router.clear_workspace_loop_context(ws, accounts_root=pool)
    assert res["ok"] is True and res["removed"] is True and res["previous_status"] == "stopped_by_user"
    assert res["effective_scope"] == "pool_wide" and res["effective_authorized"] is True
    ctx_after = router.read_active_loop_context(accounts_root=pool, cwd=ws)
    assert ctx_after is not None and ctx_after["authorized"] is True and ctx_after["scope"] == "pool_wide"

    # Tail-zone cache guard: <85% returns False (fast cache kept), >=85% or missing returns True (fresh probe)
    with router.cache_lock(pool):
        doc = router._load_cache_doc_unlocked(pool)
        doc["entries"]["a1"] = _snap("a1", used_pct=56.0, resets_in_hours=120.0, home_root=str(pool)).to_dict()
        router._atomic_write_json(router.get_state_dir(pool) / "quota_cache.json", doc)
    assert router.is_cached_near_credits_guard(pool, "a1", threshold_pct=85.0) is False

    with router.cache_lock(pool):
        doc = router._load_cache_doc_unlocked(pool)
        doc["entries"]["a1"] = _snap("a1", used_pct=92.0, resets_in_hours=120.0, home_root=str(pool)).to_dict()
        router._atomic_write_json(router.get_state_dir(pool) / "quota_cache.json", doc)
    assert router.is_cached_near_credits_guard(pool, "a1", threshold_pct=85.0) is True


def test_pinned_alias_auto_redeems_self_only_and_paper_loop_demand_nonzero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Pinned/force_alias MUST auto-redeem its own drained voucher (preventing paid-credits bleed)
    while NEVER redeeming peer accounts' vouchers; paper loop with truth_audit computes >0 demand."""
    pool = tmp_path / "pool"
    _make_fake_pool(pool, ["me", "gmail"])
    ws = tmp_path / "paper_proj"
    ws.mkdir()
    router.set_pool_auto_redeem_policy(pool, enabled=True, rescue_imminent_voucher_hours=120.0)
    now_live = time.time()
    ctx = router.read_active_loop_context(accounts_root=pool, cwd=ws)
    assert ctx is not None
    policy = router.BackupAutoRedeemPolicy.from_dict(ctx["backup_auto_redeem"])
    auth_epoch = int(ctx["auth_epoch"])

    # 1. Pinned to 'me' (50% used), while peer 'gmail' is 100% drained with imminent voucher -> MUST NOT touch gmail!
    redeemed: list[str] = []
    state = {"me_used": 50.0, "me_ord": True, "gmail_used": 100.0, "gmail_ord": False}

    def live_snaps():
        return [
            _snap("me", used_pct=state["me_used"], ordinary_allowed=state["me_ord"], resets_in_hours=140.0, voucher_exp_hours=[39.0], base_time=now_live, home_root=str(pool)),
            _snap("gmail", used_pct=state["gmail_used"], ordinary_allowed=state["gmail_ord"], resets_in_hours=130.0, voucher_exp_hours=[38.0], base_time=now_live, home_root=str(pool)),
        ]

    monkeypatch.setattr(router, "_probe_all_with_generations", lambda root, **kw: (live_snaps(), {"me": 0, "gmail": 0}))
    monkeypatch.setattr(router, "probe_account", lambda alias, home, timeout=20.0: next(s for s in live_snaps() if s.alias == alias))

    def fake_rpc(home: Path, reqs: Any, timeout: float = 20.0):
        redeemed.append(home.name)
        if home.name == "me":
            state["me_used"] = 0.0
            state["me_ord"] = True
        return ({1: {"id": 1, "result": {}}, 2: {"id": 2, "result": {"outcome": "reset"}}}, "")

    monkeypatch.setattr(router, "_app_server_rpc", fake_rpc)

    b_safe, _, ev_safe, rid_safe = router.pick_with_backup_auto_redeem(
        pool, job_size="heavy", force_alias="me", reserve=True, backup_policy=policy,
        expected_demand_windows=1.0, workspace_cwd=ws, expected_auth_epoch=auth_epoch,
    )
    assert b_safe is not None and b_safe.snapshot.alias == "me"
    assert ev_safe is None and redeemed == []
    router.release_reservation(pool, rid_safe)

    # 2. Now pinned 'me' hits 100% (ordinary_usage_allowed=False) -> MUST auto-redeem 'me' before paid credits!
    state["me_used"] = 100.0
    state["me_ord"] = False
    b_rescued, _, ev_rescued, rid_rescued = router.pick_with_backup_auto_redeem(
        pool, job_size="heavy", force_alias="me", reserve=True, backup_policy=policy,
        expected_demand_windows=1.0, workspace_cwd=ws, expected_auth_epoch=auth_epoch,
    )
    assert ev_rescued is not None and ev_rescued["ok"] is True and ev_rescued["alias"] == "me"
    assert redeemed == ["me"]
    assert b_rescued is not None and b_rescued.snapshot.alias == "me" and b_rescued.snapshot.primary_used_pct == 0.0
    router.release_reservation(pool, rid_rescued)

    # 3. Paper loop with truth_audit enabled MUST report positive demand (> 0.25) so auto-redeem is not starved!
    paper_state = {
        "loop_type": "paper",
        "status": "running",
        "current_round": 10,
        "termination": {"max_rounds": 16},
        "steps": {"truth_audit": {"enabled": True, "effort": "xhigh"}},
    }
    assert loop_controller.estimate_remaining_loop_demand(paper_state) >= 0.25
    paper_disabled = {
        "loop_type": "paper",
        "status": "running",
        "current_round": 10,
        "termination": {"max_rounds": 16},
        "steps": {"truth_audit": {"enabled": False, "effort": "xhigh"}},
    }
    assert loop_controller.estimate_remaining_loop_demand(paper_disabled) == 0.0


def test_paused_completed_and_expired_workspace_inherit_pool_wide_while_explicit_stop_blocks(
    tmp_path: Path,
):
    """Paused/completed/expired (>12h) loop contexts fall back to pool-wide `*` (while still
    aborting stale in-flight auth_epoch per R1-17); explicit stopped_by_user/disabled still blocks `*`."""
    pool = tmp_path / "pool"
    _make_fake_pool(pool, ["a1"])
    ws_paused = tmp_path / "ws_paused"
    ws_done = tmp_path / "ws_done"
    ws_expired = tmp_path / "ws_expired"
    ws_stopped = tmp_path / "ws_stopped"
    for p in (ws_paused, ws_done, ws_expired, ws_stopped):
        p.mkdir()

    pool_entry = router.set_pool_auto_redeem_policy(pool, enabled=True, rescue_imminent_voucher_hours=120.0)
    pool_epoch = int(pool_entry["auth_epoch"])

    # Active loop gets its own auth_epoch; once paused, old loop epoch MUST still fail _verify_auth_epoch_unlocked!
    _, applied, old_loop_epoch = router.write_active_loop_context(
        {
            "loop_id": "lp1", "state_version": 1, "project_root": str(ws_paused),
            "status": "running", "routing_mode": "auto",
            "backup_auto_redeem": {"enabled": True, "rescue_imminent_voucher_hours": 120.0},
        },
        accounts_root=pool,
    )
    assert applied is True and old_loop_epoch != pool_epoch
    router.revoke_loop_context(ws_paused, accounts_root=pool, reason="paused", loop_id="lp1", state_version=2)
    router.revoke_loop_context(ws_done, accounts_root=pool, reason="completed", loop_id="lp2", state_version=2)
    router.revoke_loop_context(ws_stopped, accounts_root=pool, reason="stopped_by_user")

    # Paused & completed inherit `*` for fresh CLI calls
    ctx_p = router.read_active_loop_context(accounts_root=pool, cwd=ws_paused)
    ctx_d = router.read_active_loop_context(accounts_root=pool, cwd=ws_done)
    assert ctx_p is not None and ctx_p["scope"] == "pool_wide" and ctx_p["authorized"] is True
    assert ctx_d is not None and ctx_d["scope"] == "pool_wide" and ctx_d["authorized"] is True

    # Stale in-flight consumer carrying old_loop_epoch STILL fails closed (R1-17 preserved!)
    ok_old, msg_old = router._verify_auth_epoch_unlocked(
        pool, workspace_cwd=ws_paused, expected_auth_epoch=old_loop_epoch, now=time.time()
    )
    assert ok_old is False and "auth_epoch mismatch" in msg_old

    # Explicit stopped_by_user STILL blocks `*`
    assert router.read_active_loop_context(accounts_root=pool, cwd=ws_stopped) is None

    # Expired (>12h) active loop entry also falls back to `*` instead of stranding the workspace
    router.write_active_loop_context(
        {
            "loop_id": "lp_exp", "state_version": 1, "project_root": str(ws_expired),
            "status": "active", "routing_mode": "auto",
            "backup_auto_redeem": {"enabled": True, "rescue_imminent_voucher_hours": 2.0},
        },
        accounts_root=pool,
    )
    ctx_exp = router.read_active_loop_context(accounts_root=pool, cwd=ws_expired, now=time.time() + 24 * HOUR)
    assert ctx_exp is not None and ctx_exp["scope"] == "pool_wide"
    assert ctx_exp["backup_auto_redeem"]["rescue_imminent_voucher_hours"] == 120.0


def test_app_server_rpc_no_select_buffer_deadlock_on_coalesced_notifications(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Coalesced async notifications written in the SAME pipe chunk as the JSON-RPC response
    MUST NOT starve select.select() (regression test for TextIOWrapper buffered-readline deadlock)."""
    fake_codex = tmp_path / "fake_codex_coalesced.py"
    fake_codex.write_text(
        """#!/usr/bin/env python3
import json, sys, time
out = sys.stdout.buffer
for raw in sys.stdin.buffer:
    msg = json.loads(raw.decode("utf-8"))
    mid = msg.get("id")
    method = msg.get("method")
    if method == "initialize":
        # Emit async notification + response in ONE single write() call!
        blob = (
            json.dumps({"jsonrpc": "2.0", "method": "account/updated", "params": {}}) + "\\n"
            + json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"server": "ok"}}) + "\\n"
        ).encode("utf-8")
        out.write(blob)
        out.flush()
    elif method == "account/read":
        out.write((json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"account": {"email": "t@x.com"}}}) + "\\n").encode("utf-8"))
        out.flush()
    elif method == "account/rateLimits/read":
        # Emit 2 async notifications + response in ONE single write() call, then keep pipe open!
        blob = (
            json.dumps({"jsonrpc": "2.0", "method": "account/rateLimits/updated", "params": {"usedPercent": 92}}) + "\\n"
            + json.dumps({"jsonrpc": "2.0", "method": "account/rateLimits/updated", "params": {"usedPercent": 92}}) + "\\n"
            + json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"ordinaryUsageAllowed": True, "rateLimits": {"primary": {"usedPercent": 92}}}}) + "\\n"
        ).encode("utf-8")
        out.write(blob)
        out.flush()
        time.sleep(5.0)
""",
        encoding="utf-8",
    )
    fake_codex.chmod(0o755)
    monkeypatch.setenv("CODEX_REAL_BIN", str(fake_codex))

    t0 = time.time()
    resps, _ = router._app_server_rpc(
        tmp_path,
        [
            ("account/read", {"refreshToken": False}),
            ("account/rateLimits/read", {"excludeResetCreditDetails": False}),
        ],
        timeout=3.0,
    )
    elapsed = time.time() - t0
    assert elapsed < 2.5, f"coalesced notifications stalled RPC for {elapsed:.2f}s"
    assert resps[1].get("result") == {"server": "ok"}
    assert resps[2].get("result", {}).get("account", {}).get("email") == "t@x.com"
    assert resps[3].get("result", {}).get("rateLimits", {}).get("primary", {}).get("usedPercent") == 92


def test_manual_override_prefers_exact_alias_over_shared_email():
    first = _snap("first", used_pct=50)
    chosen = _snap("chosen", used_pct=10)
    chosen.email = first.email
    override = {"alias": "chosen", "email": first.email, "mode": "strict"}
    ranked = [router.score_accounts([snap], now=T0)[0] for snap in (first, chosen)]
    best, reordered = router._apply_manual_override_to_ranking(ranked, override, strict_headroom=True)
    assert best is reordered[0] and best.snapshot.alias == "chosen"

    chosen.primary_used_pct = 100
    ranked[1] = router.score_accounts([chosen], now=T0)[0]
    best, _ = router._apply_manual_override_to_ranking(ranked, override, strict_headroom=True)
    assert best is None
    best, _ = router._apply_manual_override_to_ranking(ranked[:1], override, strict_headroom=True)
    assert best is not None and best.snapshot.alias == "first"


@pytest.mark.parametrize("when, new_alias", [
    ("redeem", "acct-c"),
    ("redeem", "acct-b"),
    ("reprobe", "acct-c"),
])
def test_manual_override_repin_during_redeem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, when: str, new_alias: str
):
    """A concurrent next-gap pin survives even an identical re-pin in the same clock tick."""
    pool, ws = tmp_path / "pool", tmp_path / "ws"
    _make_fake_pool(pool, ["acct-a", "acct-b", "acct-c"])
    monkeypatch.setattr(router.time, "time", lambda: T0)
    epoch = _authorize_ws(pool, ws)
    live = router.reserve_for_alias(pool, alias="acct-a", kind="cli")
    old = router.set_manual_override("acct-b", accounts_root=pool, until_redeem=True)
    redeemed = False
    replacement = None

    def repin():
        nonlocal replacement
        # A separate writer must be able to finish while the RPC or probe is in flight.
        replacement = writer.submit(
            router.set_manual_override, new_alias, accounts_root=pool, until_redeem=True
        ).result(timeout=5)

    def fake_probe(root, **kwargs):
        if redeemed and when == "reprobe":
            repin()
        return [
            _snap("acct-a", used_pct=55, home_root=str(root)),
            _snap("acct-b", used_pct=0 if redeemed else 100, home_root=str(root),
                  voucher_exp_hours=[] if redeemed else [19]),
            _snap("acct-c", used_pct=2, home_root=str(root)),
        ], {}

    def fake_redeem(root, *, alias, **kwargs):
        nonlocal redeemed
        assert alias == "acct-b" and not redeemed
        if when == "redeem":
            repin()
        redeemed = True
        return {"ok": True, "tx_state": "CONFIRMED", "alias": alias}

    monkeypatch.setattr(router, "_probe_all_with_generations", fake_probe)
    monkeypatch.setattr(router, "_execute_redeem_tx_unlocked", fake_redeem)
    with ThreadPoolExecutor(max_workers=1) as writer:
        best, _, event, rid = router.pick_with_backup_auto_redeem(
            pool, force_alias="acct-a", reserve=True, reservation_kind="cli",
            backup_policy=router.BackupAutoRedeemPolicy(enabled=True),
            expected_demand_windows=1.0, workspace_cwd=ws, expected_auth_epoch=epoch,
        )
    assert redeemed and event["ok"]
    assert bool(event.get("manual_override_cleared")) == (when == "reprobe")
    assert replacement and replacement != old and router.get_manual_override(pool) == replacement
    assert best is not None and best.snapshot.alias == new_alias
    reservations = json.loads(router._reservations_path(pool).read_text())
    assert {key: (rec["alias"], rec["kind"]) for key, rec in reservations.items()} == {
        live: ("acct-a", "cli"), rid: (new_alias, "cli"),
    }
    assert router.release_reservation(pool, rid)
    assert router.release_reservation(pool, live)


def test_global_manual_override_pin_priority_strict_and_until_redeem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    """Global `pin` / `unpin` forces chosen account (by alias or email), beats quiet-window stickiness,
    protects paid credits in both priority & strict modes, and supports `--until-redeem` auto-clear."""
    import base64

    pool = tmp_path / "pool"
    _make_fake_pool(pool, ["acct-a", "acct-c", "acct-b"])
    # Embed realistic JWT id_tokens with distinct emails so email lookup is tested end-to-end
    for alias, email in [
        ("acct-a", "alice@example.com"),
        ("acct-c", "carol@example.com"),
        ("acct-b", "bob@example.com"),
    ]:
        hdr = base64.urlsafe_b64encode(b'{"alg":"none"}').decode().rstrip("=")
        pay = base64.urlsafe_b64encode(json.dumps({"email": email}).encode()).decode().rstrip("=")
        (pool / alias / "auth.json").write_text(
            json.dumps({"auth_mode": "chatgpt", "tokens": {"id_token": f"{hdr}.{pay}.sig"}}),
            encoding="utf-8",
        )

    ws = tmp_path / "ws"
    ws.mkdir()
    router.set_pool_auto_redeem_policy(pool, enabled=True, rescue_imminent_voucher_hours=120.0)
    monkeypatch.setenv("CODEX_ROUTER_QUIET_SWITCH_SEC", "180")
    now_live = time.time()

    # Baseline: acct-a=55% (sunk highest, recommended #1), acct-c=34%, acct-b=2%
    state: Dict[str, Any] = {
        "a_used": 55.0,
        "c_used": 34.0,
        "b_used": 2.0,
        "b_vouchers": [19.0, 90.0],
    }

    def live_snaps() -> list[router.AccountSnapshot]:
        return [
            _snap("acct-a", used_pct=state["a_used"], resets_in_hours=126.0, voucher_exp_hours=[19.5], base_time=now_live, home_root=str(pool)),
            _snap("acct-c", used_pct=state["c_used"], resets_in_hours=101.0, voucher_exp_hours=[19.2], base_time=now_live, home_root=str(pool)),
            _snap("acct-b", used_pct=state["b_used"], resets_in_hours=163.0, voucher_exp_hours=state["b_vouchers"], base_time=now_live, home_root=str(pool)),
        ]

    monkeypatch.setattr(router, "_probe_all_with_generations", lambda root, **kw: (live_snaps(), {"acct-a": 0, "acct-c": 0, "acct-b": 0}))
    monkeypatch.setattr(router, "probe_all_accounts", lambda root, **kw: live_snaps())

    # Without pin, quiet-window stickiness + Wave-SRPT pick `acct-a`
    with router.pool_lock(pool):
        router._touch_active_account_unlocked(pool, "acct-a", now=now_live - 3.0)
    best_auto, _, _, rid_auto = router.pick_with_backup_auto_redeem(pool, job_size="medium", reserve=True)
    assert best_auto is not None and best_auto.snapshot.alias == "acct-a"
    router.release_reservation(pool, rid_auto)

    # 1. Pin by EMAIL via CLI (`pin bob@example.com`) -> immediately overrides BOTH Wave-SRPT & quiet-window stickiness!
    assert router.main(["--accounts-root", str(pool), "pin", "bob@example.com"]) == 0
    pin_out = json.loads(capsys.readouterr().out)
    assert pin_out["ok"] is True
    assert pin_out["manual_override"]["alias"] == "acct-b"
    assert pin_out["manual_override"]["email"] == "bob@example.com"
    assert pin_out["manual_override"]["mode"] == "priority"

    best_pin, _, _, rid_pin = router.pick_with_backup_auto_redeem(pool, job_size="medium", reserve=True)
    assert best_pin is not None and best_pin.snapshot.alias == "acct-b"
    assert "[MANUAL_OVERRIDE:priority]" in best_pin.reason
    router.release_reservation(pool, rid_pin)

    # status --json reflects manual_override and ranks `acct-b` #1
    assert router.main(["--accounts-root", str(pool), "status", "--json"]) == 0
    st_json = json.loads(capsys.readouterr().out)
    assert st_json["manual_override"]["alias"] == "acct-b"
    assert st_json["accounts"][0]["alias"] == "acct-b"

    # 2. Priority mode credits-protection spillover: if `acct-b` hits 100% with NO vouchers left,
    #    it MUST NOT burn paid credits -> spills over cleanly to `acct-a` (Tier-1 free)!
    state["b_used"] = 100.0
    state["b_vouchers"] = []
    best_fb, _, _, rid_fb = router.pick_with_backup_auto_redeem(pool, job_size="medium", reserve=True)
    assert best_fb is not None and best_fb.snapshot.alias == "acct-a" and best_fb.tier == 1
    assert "[MANUAL_OVERRIDE_FALLBACK:acct-b=CREDITS_FALLBACK]" in best_fb.reason
    router.release_reservation(pool, rid_fb)

    # 3. Strict mode: when `acct-b` has NO Tier-1 free headroom and no redeemable voucher,
    #    MUST fail closed (best is None; codex_routed_bin raises clear RoutingError) — NEVER burns credits or switches!
    router.set_manual_override("acct-b", accounts_root=pool, mode="strict")
    best_strict, _, _, rid_strict = router.pick_with_backup_auto_redeem(pool, job_size="medium", reserve=True)
    assert best_strict is None and rid_strict is None
    with pytest.raises(router.RoutingError, match="Strict manual override pinned to 'acct-b'"):
        routed_bin.resolve_routing_target(["exec", "hi"], accounts_root=pool, cwd=str(ws), reserve=True)

    # 4. Auto-redeem with `--until-redeem`: when `acct-b` hits 100% WITH an imminent voucher,
    #    it auto-redeems `acct-b`, resets `acct-b` to 0%, auto-clears the manual override, and hands off to `acct-a` (55% sunk)!
    state["b_used"] = 100.0
    state["b_vouchers"] = [19.0]
    router.set_manual_override("acct-b", accounts_root=pool, mode="priority", until_redeem=True)
    ctx = router.read_active_loop_context(accounts_root=pool, cwd=ws)
    assert ctx is not None

    def fake_redeem_tx(root_arg, *, alias, home, credit_id, **kw):
        assert alias == "acct-b"
        state["b_used"] = 0.0
        state["b_vouchers"] = []
        return {"ok": True, "tx_state": "CONFIRMED", "alias": alias}

    monkeypatch.setattr(router, "_execute_redeem_tx_unlocked", fake_redeem_tx)
    best_after_redeem, _, auto_ev, rid_ar = router.pick_with_backup_auto_redeem(
        pool,
        job_size="medium",
        backup_policy=router.BackupAutoRedeemPolicy.from_dict(ctx["backup_auto_redeem"]),
        expected_demand_windows=1.0,
        reserve=True,
        workspace_cwd=ws,
        expected_auth_epoch=int(ctx["auth_epoch"]),
    )
    assert auto_ev is not None and auto_ev["ok"] is True and auto_ev.get("manual_override_cleared") is True
    assert router.get_manual_override(pool) is None
    assert best_after_redeem is not None and best_after_redeem.snapshot.alias == "acct-a"
    router.release_reservation(pool, rid_ar)

    # 5. Smooth gear-shift invariants:
    #    (a) Active multi-turn `resume` thread on `acct-a` stays seamlessly on `acct-a` even while `acct-b` is pinned
    #    (b) `--transition quiet-window` finishes an active burst on `acct-a` and shifts cleanly to `acct-b` at quiet gap
    state["b_used"] = 2.0
    state["b_vouchers"] = [19.0]
    tid_a = "01a22f60-d64a-7913-b2cc-818e37952e55"
    router.remember_thread_account(
        tid_a, alias="acct-a", codex_home=str(pool / "acct-a"), email="alice@example.com", workspace=str(ws), accounts_root=pool
    )
    router.set_manual_override("acct-b", accounts_root=pool, mode="priority", transition="next-gap")
    mode_r, alias_r, _, _, rid_r, _ = routed_bin.resolve_routing_target(
        ["exec", "resume", tid_a, "continue"], accounts_root=pool, cwd=str(ws), reserve=True
    )
    assert mode_r == "routed" and alias_r == "acct-a"
    if rid_r:
        router.release_reservation(pool, rid_r)

    router.set_manual_override("acct-b", accounts_root=pool, mode="priority", transition="quiet-window")
    with router.pool_lock(pool):
        router._touch_active_account_unlocked(pool, "acct-a", now=now_live - 5.0)
    best_burst, _, _, rid_burst = router.pick_with_backup_auto_redeem(pool, job_size="medium", reserve=True)
    assert best_burst is not None and best_burst.snapshot.alias == "acct-a"
    router.release_reservation(pool, rid_burst)

    with router.pool_lock(pool):
        router._touch_active_account_unlocked(pool, "acct-a", now=now_live - 240.0)
    best_gap, _, _, rid_gap = router.pick_with_backup_auto_redeem(pool, job_size="medium", reserve=True)
    assert best_gap is not None and best_gap.snapshot.alias == "acct-b"
    router.release_reservation(pool, rid_gap)

    # 6. CLI `unpin` clears active override cleanly
    router.set_manual_override("acct-b", accounts_root=pool, mode="priority")
    assert router.get_manual_override(pool) is not None
    assert router.main(["--accounts-root", str(pool), "unpin"]) == 0
    unpin_out = json.loads(capsys.readouterr().out)
    assert unpin_out["ok"] is True and unpin_out["cleared"] is True
    assert router.get_manual_override(pool) is None


def test_global_anti_plugin_traffic_leak_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify automated Codex runs disable features.plugins & features.remote_plugin globally (preventing 38 MB/call oaiusercontent leaks) while honoring explicit opt-in and passthrough commands."""
    monkeypatch.delenv("CODEX_ROUTER_ALLOW_REMOTE_PLUGINS", raising=False)

    # 1. Automated execution forms get global `-c features.plugins=false -c features.remote_plugin=false`
    for sample in (
        ["exec", "--ephemeral", "-m", "gpt-6.2-sol", "-"],
        ["exec", "resume", "tid-123", "-"],
        ["exec", "fork", "tid-123"],
        ["review", "--uncommitted"],
        ["resume", "--last"],
    ):
        out = routed_bin.inject_anti_plugin_leak_flags(sample)
        assert out[:4] == ["-c", "features.plugins=false", "-c", "features.remote_plugin=false"]
        assert out[4:] == sample

    # 2. Passthrough & bare interactive CLI forms are NEVER mutated
    for passthrough in (
        ["--version"],
        ["--help"],
        ["exec", "--help"],
        ["plugin", "list"],
        ["login"],
        ["app-server", "--stdio"],
        [],
    ):
        assert routed_bin.inject_anti_plugin_leak_flags(passthrough) == passthrough

    # 3. Respect explicit caller feature flags & never scan past `--` prompt text
    explicit_one = routed_bin.inject_anti_plugin_leak_flags(["exec", "-c", "features.plugins=true", "prompt"])
    assert explicit_one == ["-c", "features.remote_plugin=false", "exec", "-c", "features.plugins=true", "prompt"]

    explicit_both = routed_bin.inject_anti_plugin_leak_flags(
        ["exec", "--enable", "plugins", "--config=features.remote_plugin=true", "prompt"]
    )
    assert explicit_both == ["exec", "--enable", "plugins", "--config=features.remote_plugin=true", "prompt"]

    # Flags appearing inside prompt text AFTER `--` must NOT suppress the guard
    after_ddash = routed_bin.inject_anti_plugin_leak_flags(
        ["exec", "--", "-c", "features.plugins=true", "-c", "features.remote_plugin=true"]
    )
    assert after_ddash[:4] == ["-c", "features.plugins=false", "-c", "features.remote_plugin=false"]

    # 4. Env escape hatch CODEX_ROUTER_ALLOW_REMOTE_PLUGINS=1 disables injection cleanly
    monkeypatch.setenv("CODEX_ROUTER_ALLOW_REMOTE_PLUGINS", "1")
    assert routed_bin.inject_anti_plugin_leak_flags(["exec", "--ephemeral", "hi"]) == ["exec", "--ephemeral", "hi"]
    monkeypatch.delenv("CODEX_ROUTER_ALLOW_REMOTE_PLUGINS", raising=False)

    # 5. End-to-end fake-codex execution check for BOTH routed mode AND CODEX_ROUTER_DISABLED=1 (isolated temp CODEX_HOME)
    argv_log = tmp_path / "captured_argv.jsonl"
    fake_codex = tmp_path / "fake_codex.py"
    fake_codex.write_text(
        f"""#!/usr/bin/env python3
import json, sys
with open({str(argv_log)!r}, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\\n")
print(json.dumps({{"type": "thread.started", "thread_id": "thr-plugin-guard-1"}}))
""",
        encoding="utf-8",
    )
    fake_codex.chmod(0o755)
    monkeypatch.setenv("CODEX_REAL_BIN", str(fake_codex))

    # Even with CODEX_ROUTER_DISABLED=1 (e.g. standalone bwrap temp CODEX_HOME), exec still blocks remote_plugin leak!
    sub_env = os.environ.copy()
    sub_env["CODEX_REAL_BIN"] = str(fake_codex)
    sub_env["CODEX_ROUTER_DISABLED"] = "1"
    cp_sub = subprocess.run(
        [sys.executable, str(RELAY_DIR / "codex_routed_bin.py"), "exec", "--ephemeral", "-c", "plugins={}", "hello"],
        env=sub_env,
        capture_output=True,
        text=True,
    )
    assert cp_sub.returncode == 0, cp_sub.stderr

    # Also verify loop_controller run-codex injects both flags
    proj = tmp_path / "proj_guard"
    proj.mkdir()
    pool = tmp_path / "pool_guard"
    _make_fake_pool(pool, ["acct-a"])
    monkeypatch.setenv("CODEX_ACCOUNTS_ROOT", str(pool))
    monkeypatch.setattr(
        router,
        "probe_account",
        lambda alias, codex_home, timeout=20.0: _snap(
            alias,
            used_pct=10.0,
            resets_in_hours=96.0,
            base_time=time.time(),
            home_root=str(pool),
        ),
    )
    assert loop_controller.main(["configure", str(proj), "--loop-type", "code"]) == 0
    assert loop_controller.main(["run-codex", str(proj), "--prompt", "audit cleanly"]) == 0

    logged = [json.loads(line) for line in argv_log.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(logged) == 2
    for cmd_argv in logged:
        assert "features.plugins=false" in cmd_argv
        assert "features.remote_plugin=false" in cmd_argv

    # 6. Verify app-server quota probe also disables plugins & remote_plugin
    router_src = (RELAY_DIR / "codex_account_router.py").read_text(encoding="utf-8")
    assert '"features.plugins=false"' in router_src
    assert '"features.remote_plugin=false"' in router_src


def test_last_chance_expiring_voucher_rescue_and_pin_bypass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Reproduce exact 06:47 incident: account at 89% used with voucher expiring in 18m while another account is pinned at 2% MUST auto-rescue via Trigger C, while >30m still enforces 100% floor."""
    now_live = time.time()
    pool = tmp_path / "pool_lc"
    _make_fake_pool(pool, ["acct-gmail", "acct-me"])

    # 1. Pure evaluator tests:
    #    (a) 89% used, voucher expires in 45 min (> 30m) -> STILL blocked by 100% floor (never wastes quota early!)
    policy = router.BackupAutoRedeemPolicy(
        enabled=True,
        min_used_pct_for_redeem=100.0,
        rescue_imminent_voucher_hours=120.0,
        last_chance_voucher_minutes=30.0,
        last_chance_min_used_pct=50.0,
        last_chance_min_natural_reset_hours=12.0,
    )
    snap_45m = _snap("acct-me", used_pct=89.0, resets_in_hours=108.0, voucher_exp_hours=[0.75], base_time=now_live, home_root=str(pool))
    snap_gm = _snap("acct-gmail", used_pct=2.0, resets_in_hours=168.0, voucher_exp_hours=[240.0], base_time=now_live, home_root=str(pool))
    dec_45m, _ = router.evaluate_backup_auto_redeem([snap_gm, snap_45m], policy=policy, expected_demand_windows=1.0, now=now_live)
    assert dec_45m is None

    #    (b) 89% used, voucher expires in 18 min (<= 30m), EVEN with expected_demand=0.0 -> Trigger C FIRES!
    snap_18m = _snap("acct-me", used_pct=89.0, resets_in_hours=108.0, voucher_exp_hours=[0.30], base_time=now_live, home_root=str(pool))
    dec_18m, note_18m = router.evaluate_backup_auto_redeem([snap_gm, snap_18m], policy=policy, expected_demand_windows=0.0, now=now_live)
    assert dec_18m is not None
    assert dec_18m.trigger == "LAST_CHANCE_VOUCHER_RESCUE"
    assert dec_18m.alias == "acct-me"
    assert note_18m == "triggered_last_chance_voucher_rescue"

    #    (c) 35% used (< 50% floor) or natural reset in 6h (< 12h) -> does NOT trigger Trigger C
    snap_low_used = _snap("acct-me", used_pct=35.0, resets_in_hours=108.0, voucher_exp_hours=[0.25], base_time=now_live, home_root=str(pool))
    assert router.evaluate_backup_auto_redeem([snap_gm, snap_low_used], policy=policy, expected_demand_windows=1.0, now=now_live)[0] is None
    snap_soon_reset = _snap("acct-me", used_pct=89.0, resets_in_hours=6.0, voucher_exp_hours=[0.25], base_time=now_live, home_root=str(pool))
    assert router.evaluate_backup_auto_redeem([snap_gm, snap_soon_reset], policy=policy, expected_demand_windows=1.0, now=now_live)[0] is None

    # 2. Exact incident reproduction: acct-gmail is PINNED (`priority`, 2% used) while acct-me is 89% used with 18m left!
    #    pick_with_backup_auto_redeem MUST rescue acct-me via Trigger C AND preserve the pin on acct-gmail!
    ws = tmp_path / "ws_lc"
    ws.mkdir()
    ctx = router.set_pool_auto_redeem_policy(pool, enabled=True)
    router.set_manual_override("acct-gmail", accounts_root=pool, mode="priority", until_redeem=False)

    state = {"me_used": 89.0, "me_vouchers": [0.30], "consumed": []}

    def _fake_probe(alias: str, codex_home: Path, timeout: float = 20.0) -> router.AccountSnapshot:
        if alias == "acct-gmail":
            return _snap("acct-gmail", used_pct=2.0, resets_in_hours=168.0, voucher_exp_hours=[240.0], base_time=time.time(), home_root=str(pool))
        return _snap("acct-me", used_pct=state["me_used"], resets_in_hours=108.0, voucher_exp_hours=state["me_vouchers"], base_time=time.time(), home_root=str(pool))

    def _fake_rpc(codex_home: Path, requests, timeout: float = 20.0):
        alias = codex_home.name
        _method, params = requests[0]
        cid = params["creditId"]
        state["consumed"].append((alias, cid))
        if alias == "acct-me":
            state["me_used"] = 0.0
            state["me_vouchers"] = [240.0]
        return {1: {"id": 1, "result": {}}, 2: {"id": 2, "result": {"outcome": "reset"}}}, ""

    monkeypatch.setattr(router, "probe_account", _fake_probe)
    monkeypatch.setattr(router, "_app_server_rpc", _fake_rpc)

    best, _, auto_ev, rid = router.pick_with_backup_auto_redeem(
        pool,
        job_size="medium",
        backup_policy=router.BackupAutoRedeemPolicy.from_dict(ctx["backup_auto_redeem"]),
        expected_demand_windows=1.0,
        reserve=True,
        workspace_cwd=ws,
        expected_auth_epoch=int(ctx["auth_epoch"]),
    )
    assert rid is not None
    router.release_reservation(pool, rid)
    assert auto_ev is not None and auto_ev["ok"] is True
    assert auto_ev["alias"] == "acct-me"
    assert auto_ev["decision"]["trigger"] == "LAST_CHANCE_VOUCHER_RESCUE"
    assert len(state["consumed"]) == 1 and state["consumed"][0][0] == "acct-me"
    assert state["me_used"] == 0.0
    # Pinned routing stays cleanly on acct-gmail without unpinning
    assert best is not None and best.snapshot.alias == "acct-gmail"
    assert router.get_manual_override(pool)["alias"] == "acct-gmail"

    # 3. Standalone zero-overhead `rescue-expiring` CLI:
    #    (a) After rescue, all vouchers are 240h away in cache -> 0 live probes (noop_no_imminent_voucher)!
    probe_calls = {"n": 0}

    def _counting_probe(alias: str, codex_home: Path, timeout: float = 20.0) -> router.AccountSnapshot:
        probe_calls["n"] += 1
        return _fake_probe(alias, codex_home, timeout=timeout)

    monkeypatch.setattr(router, "probe_account", _counting_probe)
    assert router.main(["--accounts-root", str(pool), "rescue-expiring"]) == 0
    noop_out = json.loads(capsys.readouterr().out)
    assert noop_out["ok"] is True
    assert noop_out["action"] == "noop_no_imminent_voucher"
    assert noop_out["probed_live"] is False
    assert noop_out["earliest_voucher_minutes"] is not None and noop_out["earliest_voucher_minutes"] > 120.0
    assert probe_calls["n"] == 0

    #    (b) Fresh pool where acct-gmail has 80% used & voucher expiring in 15m -> `rescue-expiring` probes & rescues!
    pool2 = tmp_path / "pool_lc_cli"
    _make_fake_pool(pool2, ["acct-gmail", "acct-me"])
    router.set_pool_auto_redeem_policy(pool2, enabled=True)
    state2 = {"gm_used": 80.0, "gm_vouchers": [0.25], "consumed": []}

    def _fake_probe2(alias: str, codex_home: Path, timeout: float = 20.0) -> router.AccountSnapshot:
        if alias == "acct-gmail":
            return _snap("acct-gmail", used_pct=state2["gm_used"], resets_in_hours=120.0, voucher_exp_hours=state2["gm_vouchers"], base_time=time.time(), home_root=str(pool2))
        return _snap("acct-me", used_pct=20.0, resets_in_hours=120.0, voucher_exp_hours=[240.0], base_time=time.time(), home_root=str(pool2))

    def _fake_rpc2(codex_home: Path, requests, timeout: float = 20.0):
        state2["consumed"].append(codex_home.name)
        state2["gm_used"] = 0.0
        state2["gm_vouchers"] = [240.0]
        return {1: {"id": 1, "result": {}}, 2: {"id": 2, "result": {"outcome": "reset"}}}, ""

    monkeypatch.setattr(router, "probe_account", _fake_probe2)
    monkeypatch.setattr(router, "_app_server_rpc", _fake_rpc2)

    assert router.main(["--accounts-root", str(pool2), "rescue-expiring"]) == 0
    resc_out = json.loads(capsys.readouterr().out)
    assert resc_out["ok"] is True
    assert resc_out["action"] == "rescued"
    assert resc_out["probed_live"] is True
    assert len(resc_out["rescued"]) == 1
    assert resc_out["rescued"][0]["alias"] == "acct-gmail"
    assert resc_out["rescued"][0]["decision"]["trigger"] == "LAST_CHANCE_VOUCHER_RESCUE"
    assert state2["consumed"] == ["acct-gmail"]


def test_manual_override_beats_shadow_accounts_root_and_stale_force_alias(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Operator manual_override in real ~/.codex-accounts strictly defeats:
    1) shadow CODEX_ACCOUNTS_ROOT symlinking a single profile from ~/.codex-accounts,
    2) shadow CODEX_ACCOUNTS_ROOT copying auth.json (same account_id) from ~/.codex-accounts,
    3) stale CODEX_ROUTER_ACCOUNT / force_alias (without stripping auto-redeem backup_policy),
    4) desktop_pin,
    while leaving pure isolated synthetic test pools untouched.
    """
    fake_home = tmp_path / "home"
    real_pool = fake_home / ".codex-accounts"
    real_pool.mkdir(parents=True)
    for alias, aid in (("acct-a", "uuid-real-acct-a"), ("acct-b", "uuid-real-acct-b")):
        d = real_pool / alias
        d.mkdir()
        (d / "auth.json").write_text(
            json.dumps({"auth_mode": "chatgpt", "tokens": {"account_id": aid}}),
            encoding="utf-8",
        )

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.delenv("CODEX_ROUTER_DISABLED", raising=False)
    now_live = time.time()
    router.set_manual_override("acct-b", accounts_root=real_pool, mode="priority")
    router.set_pool_auto_redeem_policy(real_pool, enabled=True, rescue_imminent_voucher_hours=120.0)

    state: Dict[str, Any] = {"a_used": 20.0, "b_used": 30.0, "b_vouchers": [18.0]}

    def _snaps_for(root: Path) -> list[router.AccountSnapshot]:
        out: list[router.AccountSnapshot] = []
        for alias, home in router.discover_accounts(root):
            used = state["a_used"] if alias == "acct-a" else state["b_used"]
            vch = [] if alias == "acct-a" else state["b_vouchers"]
            out.append(
                _snap(
                    alias,
                    used_pct=used,
                    resets_in_hours=120.0,
                    voucher_exp_hours=vch,
                    base_time=now_live,
                    home_root=str(root),
                )
            )
        return out

    monkeypatch.setattr(
        router,
        "_probe_all_with_generations",
        lambda root, **kw: (_snaps_for(root), {a: 0 for a, _ in router.discover_accounts(root)}),
    )

    # 1. Symlink shadow pool containing ONLY acct-a + CODEX_ROUTER_ACCOUNT=acct-a -> redirected to real_pool -> acct-b!
    shadow_sym = tmp_path / "shadow_sym"
    shadow_sym.mkdir()
    (shadow_sym / "acct-a").symlink_to(real_pool / "acct-a", target_is_directory=True)
    monkeypatch.setenv("CODEX_ACCOUNTS_ROOT", str(shadow_sym))
    monkeypatch.setenv("CODEX_ROUTER_ACCOUNT", "acct-a")

    eff_root, redirected = router.resolve_effective_accounts_root(shadow_sym)
    assert redirected is True and eff_root == real_pool

    action, alias, codex_home, _, res_id, _ = routed_bin.resolve_routing_target(["exec", "hi"], reserve=True)
    assert action == "routed"
    assert alias == "acct-b"
    assert Path(codex_home) == real_pool / "acct-b"
    assert res_id is not None
    assert (router.get_state_dir(real_pool) / "reservations.json").is_file()
    router.release_reservation(real_pool, res_id)

    # 2. Copied auth.json shadow pool (same live account_id) -> also redirected to real_pool -> acct-b!
    shadow_copy = tmp_path / "shadow_copy"
    (shadow_copy / "acct-a").mkdir(parents=True)
    (shadow_copy / "acct-a" / "auth.json").write_text(
        (real_pool / "acct-a" / "auth.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    monkeypatch.setenv("CODEX_ACCOUNTS_ROOT", str(shadow_copy))
    eff_root2, redirected2 = router.resolve_effective_accounts_root(shadow_copy)
    assert redirected2 is True and eff_root2 == real_pool
    action2, alias2, _, _, res_id2, _ = routed_bin.resolve_routing_target(["exec", "hi"], reserve=True)
    assert (action2, alias2) == ("routed", "acct-b")
    router.release_reservation(real_pool, res_id2)

    # 3. Pure isolated synthetic pool (distinct account_id, not symlinking real_pool) -> untouched!
    iso_pool = tmp_path / "iso_pool"
    (iso_pool / "acct-a").mkdir(parents=True)
    (iso_pool / "acct-a" / "auth.json").write_text(
        json.dumps({"auth_mode": "chatgpt", "tokens": {"account_id": "synthetic-unrelated"}}),
        encoding="utf-8",
    )
    eff_root3, redirected3 = router.resolve_effective_accounts_root(iso_pool)
    assert redirected3 is False and eff_root3 == iso_pool

    # 4. Stale force_alias does NOT strip backup_policy auto-redeem for the manually chosen account!
    state["b_used"] = 100.0
    redeemed: list[str] = []

    def _fake_redeem(root_arg, *, alias, home, credit_id, **kw):
        redeemed.append(alias)
        state["b_used"] = 0.0
        state["b_vouchers"] = []
        return {"ok": True, "tx_state": "CONFIRMED", "alias": alias}

    monkeypatch.setattr(router, "_execute_redeem_tx_unlocked", _fake_redeem)
    ws = tmp_path / "ws"
    ws.mkdir()
    ctx = router.read_active_loop_context(accounts_root=real_pool, cwd=ws)
    assert ctx is not None
    policy = router.BackupAutoRedeemPolicy.from_dict(ctx.get("backup_auto_redeem"))
    best, _, auto_ev, rid_r = router.pick_with_backup_auto_redeem(
        real_pool,
        job_size="heavy",
        force_alias="acct-a",
        backup_policy=policy,
        expected_demand_windows=1.0,
        reserve=True,
        workspace_cwd=ws,
        expected_auth_epoch=int(ctx["auth_epoch"]),
    )
    assert redeemed == ["acct-b"]
    assert auto_ev is not None and auto_ev["ok"] is True
    assert best is not None and best.snapshot.alias == "acct-b"
    router.release_reservation(real_pool, rid_r)

    # 5. desktop_pin yields to active manual_override
    best_dp, _, _, rid_dp = router.pick_with_backup_auto_redeem(
        real_pool, job_size="light", desktop_pin="acct-a", reserve=True
    )
    assert best_dp is not None and best_dp.snapshot.alias == "acct-b"
    router.release_reservation(real_pool, rid_dp)









