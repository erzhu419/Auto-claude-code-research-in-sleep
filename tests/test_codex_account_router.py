"""Unit tests for Codex multi-account quota & reset-voucher optimizer and bridge integration."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

RELAY_DIR = Path(__file__).resolve().parent.parent / "mcp-servers" / "web-md-relay"
if str(RELAY_DIR) not in sys.path:
    sys.path.insert(0, str(RELAY_DIR))

import codex_account_router as router  # noqa: E402
import codex_routed_bin as routed_bin  # noqa: E402
import codex_wsl_bridge as bridge  # noqa: E402

DAY = 86400
HOUR = 3600
T0 = 1_800_000_000  # deterministic reference epoch


def _snap(
    alias: str,
    *,
    used_pct: float,
    resets_in_hours: float | None,
    voucher_exp_hours: list[float] | None = None,
    credits_balance: float = 10000.0,
    ordinary_allowed: bool = True,
    error: str | None = None,
) -> router.AccountSnapshot:
    vouchers = [
        router.ResetCredit(
            id=f"v_{alias}_{idx}",
            status="available",
            granted_at=T0 - 20 * DAY,
            expires_at=int(T0 + h * HOUR),
        )
        for idx, h in enumerate(voucher_exp_hours or [])
    ]
    return router.AccountSnapshot(
        alias=alias,
        codex_home=f"/tmp/fake-accounts/{alias}",
        email=f"{alias}@example.com",
        plan_type="pro",
        ordinary_usage_allowed=ordinary_allowed,
        primary_used_pct=used_pct if error is None else None,
        primary_window_mins=10080,
        primary_resets_at=int(T0 + resets_in_hours * HOUR) if resets_in_hours is not None else None,
        credits_has=credits_balance > 0,
        credits_unlimited=False,
        credits_balance=credits_balance,
        reset_credits=vouchers,
        fetched_at=float(T0),
        error=error,
    )


def test_real_world_three_account_wave_srpt_ordering():
    """Mirrors live 2026-11-28 state: all 3 accounts share Wave 0 vouchers (12-01 03:47-04:17)."""
    snaps = [
        _snap("erzhu419-me", used_pct=5, resets_in_hours=167.5, voucher_exp_hours=[65.2, 91.7, 355.6]),
        _snap("erzhu419-gmail", used_pct=25, resets_in_hours=156.4, voucher_exp_hours=[64.8, 91.3, 355.3]),
        _snap("zl701465", used_pct=84, resets_in_hours=79.0, voucher_exp_hours=[64.7, 91.3, 355.2]),
    ]
    ranked = router.score_accounts(snaps, now=T0, job_size="medium")
    assert [r.snapshot.alias for r in ranked] == ["zl701465", "erzhu419-gmail", "erzhu419-me"]
    assert all(r.wave_index == 0 for r in ranked)
    assert all(r.bucket_type == "VOUCHER_UNLOCK" for r in ranked)


def test_wave_switchover_after_first_voucher_redeemed():
    """Once zl701465 redeems Wave 0 voucher and moves to Wave 1 (91h), Wave 0 accounts strictly win."""
    snaps = [
        _snap("zl701465", used_pct=0, resets_in_hours=168.0, voucher_exp_hours=[91.3, 355.2]),
        _snap("erzhu419-gmail", used_pct=25, resets_in_hours=156.4, voucher_exp_hours=[64.8, 91.3]),
        _snap("erzhu419-me", used_pct=5, resets_in_hours=167.5, voucher_exp_hours=[65.2, 91.7]),
    ]
    ranked = router.score_accounts(snaps, now=T0, job_size="medium")
    assert [r.snapshot.alias for r in ranked] == ["erzhu419-gmail", "erzhu419-me", "zl701465"]
    assert ranked[0].wave_index == 0
    assert ranked[1].wave_index == 0
    assert ranked[2].wave_index > 0


def test_natural_expiry_wave_prefers_higher_burn_rate():
    """Without vouchers, in the same natural-reset wave, drain the account with MORE expiring quota first."""
    snaps = [
        _snap("small_rem", used_pct=80, resets_in_hours=48.0),  # 20% rem / 2d = 10%/d
        _snap("big_rem", used_pct=40, resets_in_hours=48.0),    # 60% rem / 2d = 30%/d
        _snap("far_reset", used_pct=10, resets_in_hours=160.0), # 90% rem / 6.7d (later wave)
    ]
    ranked = router.score_accounts(snaps, now=T0, job_size="medium")
    assert [r.snapshot.alias for r in ranked] == ["big_rem", "small_rem", "far_reset"]
    assert ranked[0].bucket_type == "NATURAL_EXPIRY"


def test_credits_guard_and_job_size_headroom():
    """Never spill into paid credits; heavy jobs skip tight 10% account while medium jobs finish it."""
    snaps = [
        _snap("almost_full", used_pct=98, resets_in_hours=48.0, voucher_exp_hours=[24.0]),
        _snap("tight_10", used_pct=90, resets_in_hours=72.0, voucher_exp_hours=[48.0]),
        _snap("roomy", used_pct=20, resets_in_hours=150.0, voucher_exp_hours=[48.5]),
    ]
    # Medium job (6%): tight_10 has 10% >= 6% -> Tier 1 wins; almost_full is Tier 3 with REDEEM_NOW_FULL alert
    med_ranked = router.score_accounts(snaps, now=T0, job_size="medium")
    assert med_ranked[0].snapshot.alias == "tight_10"
    assert med_ranked[0].tier == 1
    af = next(r for r in med_ranked if r.snapshot.alias == "almost_full")
    assert af.tier == 3
    assert any("REDEEM_NOW_FULL" in a for a in af.alerts)
    assert any("FREE_EXHAUSTED_REDEEM_VOUCHER_BEFORE_CREDITS" in a for a in af.alerts)

    # Heavy job (15%): tight_10 drops to Tier 2 (10% < 15%), so roomy (80% >= 15%, Tier 1) wins safely!
    heavy_ranked = router.score_accounts(snaps, now=T0, job_size="heavy")
    assert heavy_ranked[0].snapshot.alias == "roomy"
    assert heavy_ranked[0].tier == 1
    assert heavy_ranked[1].snapshot.alias == "tight_10"
    assert heavy_ranked[1].tier == 2


def test_cold_account_deferred_while_active_expiring_exists():
    """Unstarted 0%-used idle clock should not be awakened while an active account is ticking down."""
    snaps = [
        _snap("cold_idle", used_pct=0, resets_in_hours=-1.0),  # already reset, clock not ticking yet
        _snap("active_ticking", used_pct=30, resets_in_hours=120.0),
    ]
    ranked = router.score_accounts(snaps, now=T0, job_size="medium")
    assert ranked[0].snapshot.alias == "active_ticking"
    assert ranked[1].is_cold is True


def test_all_free_exhausted_prefers_voucher_alert_then_highest_credits():
    snaps = [
        _snap("no_vch_low", used_pct=100, resets_in_hours=48.0, credits_balance=5000.0),
        _snap("no_vch_high", used_pct=100, resets_in_hours=48.0, credits_balance=30000.0),
        _snap("has_vch", used_pct=100, resets_in_hours=48.0, voucher_exp_hours=[24.0], credits_balance=2000.0),
    ]
    ranked = router.score_accounts(snaps, now=T0, job_size="medium")
    assert [r.snapshot.alias for r in ranked] == ["has_vch", "no_vch_high", "no_vch_low"]
    assert all(r.tier == 3 for r in ranked)


def test_milp_plan_rescues_expiring_vouchers_with_zero_overflow():
    snaps = [
        _snap("zl701465", used_pct=84, resets_in_hours=79.0, voucher_exp_hours=[64.7, 91.3, 355.2]),
        _snap("erzhu419-gmail", used_pct=25, resets_in_hours=156.4, voucher_exp_hours=[64.8, 91.3, 355.3]),
        _snap("erzhu419-me", used_pct=5, resets_in_hours=167.5, voucher_exp_hours=[65.2, 91.7, 355.6]),
    ]
    plan = router.plan_schedule(snaps, now=T0, daily_load=1.0, horizon_days=7, slot_hours=6)
    assert "error" not in plan
    assert plan["credits_overflow_pct"] == 0.0
    assert plan["vouchers_expiring_in_horizon"] == 6
    assert plan["vouchers_rescued_in_plan"] >= 3
    # Long-lived voucher (355h > 168h horizon) should NOT be wasted when free quota + expiring vouchers suffice
    for r in plan["planned_redemptions"]:
        assert not r["voucher_id"].endswith("_2")


def test_thread_affinity_and_routed_bin_resume_detection(tmp_path: Path):
    assert routed_bin.extract_resume_thread_id(["exec", "resume", "tid-123", "--json", "-"]) == "tid-123"
    assert routed_bin.extract_resume_thread_id(["exec", "--json", "-"]) is None

    router.remember_thread_account(
        "tid-123",
        alias="zl701465",
        codex_home=str(tmp_path / "zl701465"),
        email="zl701465@gmail.com",
        accounts_root=tmp_path,
    )
    found = router.lookup_thread_account("tid-123", accounts_root=tmp_path)
    assert found is not None
    assert found["alias"] == "zl701465"


def test_sanitize_config_and_bridge_env(tmp_path: Path):
    raw = 'model = "gpt-6.1-terra"\nopenai_api_key = "sk-secret"\nnetwork_access = "enabled"\n'
    cleaned = router.sanitize_config_toml(raw)
    assert "sk-secret" not in cleaned
    assert 'model = "gpt-6.1-terra"' in cleaned
    assert 'network_access = "enabled"' in cleaned

    # No accounts -> bridge leaves CODEX_BIN unset
    env_empty = bridge.build_upstream_env(base_env={}, accounts_root=tmp_path)
    assert "CODEX_BIN" not in env_empty

    # With an isolated account -> bridge injects codex_routed_bin.py & isolated state dir
    acct_dir = tmp_path / "zl701465"
    acct_dir.mkdir()
    (acct_dir / "auth.json").write_text("{}", encoding="utf-8")
    env_routed = bridge.build_upstream_env(base_env={}, accounts_root=tmp_path)
    assert env_routed["CODEX_BIN"].endswith("codex_routed_bin.py")
    assert "_router_state" in env_routed["CODEX_EXEC_STATE_DIR"]

    # Respects CODEX_ROUTER_DISABLED=1
    env_off = bridge.build_upstream_env(base_env={"CODEX_ROUTER_DISABLED": "1"}, accounts_root=tmp_path)
    assert "CODEX_BIN" not in env_off


def test_backup_auto_redeem_strict_four_condition_guards(tmp_path: Path):
    policy = router.BackupAutoRedeemPolicy(
        enabled=True,
        min_all_natural_reset_hours=24.0,
        min_candidate_natural_reset_hours=36.0,
        min_expected_demand_windows=0.25,
        min_used_pct_for_redeem=95.0,
        rescue_imminent_voucher_hours=2.0,
        cooldown_hours=6.0,
    )

    # Case 1: One account still has free quota -> NO auto-redeem (manual advisory only)
    snaps_free = [
        _snap("a1", used_pct=100, resets_in_hours=120.0, voucher_exp_hours=[48.0]),
        _snap("a2", used_pct=40, resets_in_hours=120.0, voucher_exp_hours=[48.0]),
    ]
    dec, _ = router.evaluate_backup_auto_redeem(
        snaps_free, policy=policy, expected_demand_windows=1.0, now=T0, accounts_root=tmp_path
    )
    assert dec is None

    # Case 2: All accounts at 0% free, BUT earliest natural reset is only 8h away -> NO auto-redeem!
    snaps_soon_reset = [
        _snap("a1", used_pct=100, resets_in_hours=8.0, voucher_exp_hours=[48.0]),
        _snap("a2", used_pct=99, resets_in_hours=100.0, voucher_exp_hours=[48.0]),
    ]
    dec, note = router.evaluate_backup_auto_redeem(
        snaps_soon_reset, policy=policy, expected_demand_windows=1.0, now=T0, accounts_root=tmp_path
    )
    assert dec is None
    assert "only 8.0h away" in note

    # Case 3: All accounts at 0% free + long wait, BUT upcoming demand is tiny (0.10 < 0.25) -> NO auto-redeem!
    snaps_all_empty_long_wait = [
        _snap("a1", used_pct=99, resets_in_hours=96.0, voucher_exp_hours=[60.0]),
        _snap("a2", used_pct=100, resets_in_hours=140.0, voucher_exp_hours=[40.0]),
        _snap("a3", used_pct=98, resets_in_hours=30.0, voucher_exp_hours=[20.0]),  # cand reset 30h < 36h guard
    ]
    dec, _ = router.evaluate_backup_auto_redeem(
        snaps_all_empty_long_wait, policy=policy, expected_demand_windows=0.10, now=T0, accounts_root=tmp_path
    )
    assert dec is None

    # Case 4: ALL 4 guards satisfied -> triggers ALL_ACCOUNTS_EXHAUSTED_BACKUP on a2 (earliest eligible voucher, reset >= 36h)
    dec, _ = router.evaluate_backup_auto_redeem(
        snaps_all_empty_long_wait, policy=policy, expected_demand_windows=1.2, now=T0, accounts_root=tmp_path
    )
    assert dec is not None
    assert dec.trigger == "ALL_ACCOUNTS_EXHAUSTED_BACKUP"
    assert dec.alias == "a2"
    assert dec.voucher.id == "v_a2_0"

    # Case 5: Cooldown prevents double-redeeming a2 within 6h -> falls over to a1 instead
    recent = [{"alias": "a2", "ok": True, "dry_run": False, "timestamp": T0 - 3600}]
    dec2, _ = router.evaluate_backup_auto_redeem(
        snaps_all_empty_long_wait,
        policy=policy,
        expected_demand_windows=1.2,
        now=T0,
        recent_audits=recent,
        accounts_root=tmp_path,
    )
    assert dec2 is not None
    assert dec2.alias == "a1"

    # Case 6: Trigger B (IMMINENT_VOUCHER_DEATH_RESCUE): a1 is 97% used with voucher dying in 1.2h while a2 has quota
    snaps_imminent = [
        _snap("a1", used_pct=97, resets_in_hours=110.0, voucher_exp_hours=[1.2]),
        _snap("a2", used_pct=20, resets_in_hours=150.0, voucher_exp_hours=[90.0]),
    ]
    dec3, _ = router.evaluate_backup_auto_redeem(
        snaps_imminent, policy=policy, expected_demand_windows=0.8, now=T0, accounts_root=tmp_path
    )
    assert dec3 is not None
    assert dec3.trigger == "IMMINENT_VOUCHER_DEATH_RESCUE"
    assert dec3.alias == "a1"


def test_loop_controller_code_loop_account_routing_integration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import loop_controller

    proj = tmp_path / "demo_proj"
    proj.mkdir()
    fake_accounts = tmp_path / "accounts"
    for name in ("zl701465", "erzhu419-gmail"):
        d = fake_accounts / name
        d.mkdir(parents=True)
        (d / "auth.json").write_text("{}", encoding="utf-8")

    monkeypatch.setenv("CODEX_ACCOUNTS_ROOT", str(fake_accounts))
    monkeypatch.setattr(
        router,
        "probe_all_accounts",
        lambda root=None, **kw: [
            _snap("zl701465", used_pct=85, resets_in_hours=79.0, voucher_exp_hours=[64.7]),
            _snap("erzhu419-gmail", used_pct=25, resets_in_hours=156.0, voucher_exp_hours=[64.8]),
        ],
    )

    rc = loop_controller.main(["configure", str(proj), "--loop-type", "code", "--max-rounds", "6"])
    assert rc == 0
    st = loop_controller.load_state(proj, "code")
    assert st["steps"]["codex_audit"]["account_routing"]["enabled"] is True
    assert st["steps"]["codex_audit"]["account_routing"]["backup_auto_redeem"]["enabled"] is True

    # Start round 1 -> routes to zl701465, publishes active_loop_context.json, injects into prompt pack
    rc = loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "r1"])
    assert rc == 0
    st = loop_controller.load_state(proj, "code")
    assert st["codex_routing_last"]["selected"]["alias"] == "zl701465"
    assert st["codex_routing_last"]["expected_demand_windows"] > 0.5

    ctx = router.read_active_loop_context(accounts_root=fake_accounts)
    assert ctx is not None
    assert ctx["status"] == "running"
    assert ctx["expected_demand_windows"] > 0.5
    assert ctx["backup_auto_redeem"]["enabled"] is True

    prompt_md = (proj / "workflow" / "03_diagnosis" / "batch_001_r1" / "00_round_prompt_injection.md").read_text(encoding="utf-8")
    assert "Routed Codex Account" in prompt_md
    assert "zl701465" in prompt_md

    # Record convergence -> loop completes and automatically disarms active_loop_context.json
    rc = loop_controller.main([
        "record-round",
        str(proj),
        "--loop-type",
        "code",
        "--verdict",
        "code_stage_complete",
        "--p0-count",
        "0",
        "--disagreement",
        "aligned",
        "--goal-achieved",
    ])
    assert rc == 0
    assert router.read_active_loop_context(accounts_root=fake_accounts) is None

