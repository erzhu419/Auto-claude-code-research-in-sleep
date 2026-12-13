"""Offline, no-demand systemd rescue checks. Every clock, account and RPC is synthetic."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-servers" / "web-md-relay"))
import codex_account_router as router  # noqa: E402


AT_0615 = int(dt.datetime.fromisoformat("2026-12-13T06:15:00+08:00").timestamp())
LEGACY = dict(enabled=True, last_chance_voucher_minutes=30,
              last_chance_min_used_pct=50, last_chance_min_natural_reset_hours=12)


def snapshot(alias, seconds, used, reset_hours, root):
    return router.AccountSnapshot(
        alias=alias, codex_home=str(root / alias), ordinary_usage_allowed=True,
        primary_used_pct=used, primary_resets_at=AT_0615 + int(reset_hours * 3600),
        primary_window_mins=10080, fetched_at=AT_0615,
        reset_credits=[router.ResetCredit(id=f"test-{alias}", status="available",
                                         granted_at=AT_0615 - 86400, expires_at=AT_0615 + seconds)],
    )


@pytest.mark.parametrize("seconds,used,reset_hours,eligible", [
    (-1, 100, 72, False), (0, 100, 72, False),
    (1, 0, 1, True), (180, 0, 1, True), (352, 6, 2, True), (600, 0, 1, True),
    (601, 49, 72, False), (601, 90, 11, False), (601, 50, 12, True),
    (1800, 50, 12, True), (1801, 99, 72, False),
])
def test_legacy_policy_has_a_last_ten_minute_fallback(tmp_path, seconds, used, reset_hours, eligible):
    snap = snapshot("test", seconds, used, reset_hours, tmp_path)
    decision, _ = router.evaluate_backup_auto_redeem(
        [snap], policy=router.BackupAutoRedeemPolicy.from_dict(LEGACY),
        expected_demand_windows=0.0, now=AT_0615, last_chance_only=True, tx_journal=[])
    assert (decision is not None) == eligible
    if decision:
        assert decision.voucher.id == "test-test"


@pytest.fixture
def timer(tmp_path, monkeypatch):
    pool = tmp_path / "pool"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "empty"))
    monkeypatch.setenv("CODEX_ACCOUNTS_ROOT", str(pool))
    monkeypatch.setattr(router, "resolve_real_codex_bin", lambda: pytest.fail("no CLI in this fixture"))
    clock = SimpleNamespace(now=AT_0615)
    clock.time = lambda: clock.now
    clock.strftime = lambda fmt: dt.datetime.fromtimestamp(clock.now).astimezone().strftime(fmt)
    monkeypatch.setattr(router, "time", clock)
    accounts = {s.alias: s for s in (
        snapshot("early", 180, 0, 1, pool),     # 06:18:00
        snapshot("later", 352, 6, 2, pool),     # 06:20:52
    )}
    for alias in accounts:
        (pool / alias).mkdir(parents=True)

    def discover(root):
        assert root == pool
        return [(name, pool / name) for name in accounts]

    def probe(alias, home, timeout=20.0):
        assert home == pool / alias
        if alias in offline:
            raise TimeoutError("simulated quota outage")
        fresh = router.AccountSnapshot.from_dict(accounts[alias].to_dict())
        fresh.fetched_at = clock.now
        return fresh

    def send(home, requests, timeout=20.0):
        method, params = requests[0]
        assert method == "account/rateLimitResetCredit/consume"
        assert home.parent == pool and params["idempotencyKey"]
        snap = accounts[home.name]
        credit, = snap.reset_credits
        assert credit.id == params["creditId"] and credit.status == "available"
        assert clock.now < credit.expires_at
        credit.status = "consumed"
        snap.primary_used_pct = 0
        return {1: {"id": 1, "result": {}}, 2: {"id": 2, "result": {"outcome": "reset"}}}, ""

    offline = set()
    probes, sends = Mock(side_effect=probe), Mock(side_effect=send)
    monkeypatch.setattr(router, "discover_accounts", discover)
    monkeypatch.setattr(router, "probe_account", probes)
    monkeypatch.setattr(router, "_app_server_rpc", sends)
    router.set_pool_auto_redeem_policy(pool, enabled=True)
    state = router.get_state_dir(pool)
    # Reproduce a pre-upgrade policy without any new deadline fields.
    path = state / "loop_contexts.json"
    doc = json.loads(path.read_text())
    doc["workspaces"]["*"]["backup_auto_redeem"] = LEGACY
    path.write_text(json.dumps(doc))
    cache = state / "quota_cache.json"
    cache.write_text(json.dumps({"generations": {}, "entries": {
        name: snap.to_dict() for name, snap in accounts.items()}}))
    return SimpleNamespace(pool=pool, clock=clock, accounts=accounts, cache=cache, offline=offline,
                           probes=probes, sends=sends, journal=state / "consume_tx.json")


def test_0615_timer_handles_both_deadlines_once_without_chats(timer, capsys):
    old_cache = timer.cache.read_bytes()
    assert router.main(["rescue-expiring"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] and result["probed_live"]
    assert [r["alias"] for r in result["rescued"]] == ["early", "later"]
    assert timer.sends.call_count == 2
    journal = json.loads(timer.journal.read_text())
    assert [(r["alias"], r["state"], r["before_used_pct"]) for r in journal] == [
        ("early", "CONFIRMED", 0), ("later", "CONFIRMED", 6)]
    # Simulate eventual consistency. Both the cache and the provider still list the
    # two spent credits as available, so the transaction journal must deduplicate.
    timer.clock.now += 60
    timer.cache.write_bytes(old_cache)
    for snap in timer.accounts.values():
        snap.reset_credits[0].status = "available"
    assert not router.rescue_expiring_vouchers()["rescued"]
    assert timer.sends.call_count == 2


@pytest.mark.parametrize("skip", ["revoked", "window_disabled", "expired", "dry_run"])
def test_timer_preserves_opt_out_expiry_and_dry_run(timer, skip):
    if skip == "revoked":
        router.set_pool_auto_redeem_policy(timer.pool, enabled=False)
    elif skip == "expired":
        timer.clock.now += 352
    result = router.rescue_expiring_vouchers(
        last_chance_minutes=0 if skip == "window_disabled" else None, dry_run=skip == "dry_run")
    if skip in ("revoked", "window_disabled"):
        timer.probes.assert_not_called()
    if skip == "dry_run":
        assert len(result["rescued"]) == 2 and all(event["dry_run"] for event in result["rescued"])
    else:
        assert not result["rescued"]
    timer.sends.assert_not_called()
    assert not timer.journal.exists()


def test_temporary_probe_failure_retries_on_next_idle_tick(timer):
    timer.offline.update(timer.accounts)
    first = router.rescue_expiring_vouchers()
    assert first["probed_live"] and not first["rescued"]
    timer.sends.assert_not_called()
    timer.offline.clear()
    timer.clock.now += 60
    second = router.rescue_expiring_vouchers()
    assert second["ok"] and {r["alias"] for r in second["rescued"]} == {"early", "later"}
    assert timer.sends.call_count == 2


def test_ambiguous_consume_does_not_retry_as_a_probe_outage(timer):
    timer.sends.side_effect = TimeoutError("simulated lost reply after send")
    first = router.rescue_expiring_vouchers()
    assert not first["ok"]
    assert [r["state"] for r in json.loads(timer.journal.read_text())] == ["UNKNOWN"]
    timer.clock.now += 60
    router.rescue_expiring_vouchers()
    assert timer.sends.call_count == 1


def test_timer_enforces_legacy_thresholds_until_final_window(timer):
    timer.clock.now -= 15 * 60  # 06:00. Both credits have 18–21 minutes left.
    timer.accounts["early"].primary_used_pct = 50
    timer.accounts["early"].primary_resets_at = timer.clock.now + 12 * 3600
    first = router.rescue_expiring_vouchers()
    assert [r["alias"] for r in first["rescued"]] == ["early"]
    timer.clock.now = AT_0615
    second = router.rescue_expiring_vouchers()
    assert [r["alias"] for r in second["rescued"]] == ["later"]
    assert timer.sends.call_count == 2


def test_installed_timer_cli_rechecks_fresh_cache_without_logging_account_info(timer, capsys):
    assert router.main(["--accounts-root", str(timer.pool), "rescue-expiring", "--timer-tick"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output == {"ok": True, "probed_live": True, "action": "rescued",
                      "outcomes": ["CONFIRMED", "CONFIRMED"]}
    assert timer.sends.call_count == 2
