"""Isolated turn history and synthetic quota windows. No Codex process."""

from __future__ import annotations

import json
import stat
import sys
from concurrent.futures import ThreadPoolExecutor
from itertools import repeat
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-servers" / "web-md-relay"))

import codex_account_router as router  # noqa: E402
import codex_resume_policy as policy  # noqa: E402


NOW = 1_800_000_000
THREAD = "01234567-89ab-7cde-8123-456789abcd00"
SOURCE, TARGET = "source-1", "target-2"


def save_cache(root, snapshots):
    router._atomic_write_json(router.get_state_dir(root) / "quota_cache.json", {
        "entries": {s.alias: s.to_dict() for s in snapshots.values()},
        "generations": {},
    })


@pytest.fixture
def pool(tmp_path, monkeypatch):
    root = tmp_path / "isolated"
    monkeypatch.setenv("CODEX_ACCOUNTS_ROOT", str(root))
    monkeypatch.setenv("CODEX_ROUTER_CACHE_TTL", "60")
    monkeypatch.setattr(policy.time, "time", lambda: NOW)

    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected profile probe or account access")

    for name in ("_app_server_rpc", "_probe_all_with_generations", "probe_account",
                 "_decode_auth_email", "_profile_quota_id", "_execute_redeem_tx_unlocked"):
        monkeypatch.setattr(router, name, forbidden)
    snaps = {}
    for alias in (SOURCE, TARGET):
        home = root / alias
        home.mkdir(parents=True)
        (home / "auth.json").touch()
        snaps[alias] = router.AccountSnapshot(
            alias=alias, codex_home=str(home), account_id="id-" + alias,
            email="hidden@example.invalid", fetched_at=NOW,
            primary_used_pct=40, primary_window_mins=300, primary_resets_at=NOW + 300,
            secondary_used_pct=71 if alias == SOURCE else 20,
            secondary_window_mins=10080, secondary_resets_at=NOW + 86400,
        )
    policy.configure(root, SOURCE, TARGET)
    policy.record(root, THREAD, SOURCE, "turn-1")
    save_cache(root, snaps)
    return root, snaps


def test_last_actual_turn_controls_one_thread_without_creating_a_pin(pool):
    root, _ = pool
    assert policy.last_alias(root, THREAD.upper()) == SOURCE
    assert policy.preferred(root, "unrelated") is None
    assert policy.preferred(root, THREAD) == TARGET
    assert policy.last_alias(root, THREAD) == SOURCE
    policy.record(root, THREAD, TARGET, "turn-2")
    assert policy.last_alias(root, THREAD) == TARGET
    assert policy.preferred(root, THREAD) is None
    policy.clear(root)
    assert policy.last_alias(root, THREAD) == TARGET
    policy.record(root, THREAD, SOURCE, "turn-3")
    assert policy.preferred(root, THREAD) is None
    policy.configure(root, SOURCE, TARGET, below=29)
    assert policy.preferred(root, THREAD) is None
    policy.configure(root, SOURCE, TARGET, below=29.001)
    assert policy.preferred(root, THREAD) == TARGET
    state = router.get_state_dir(root)
    assert not (state / "thread_routes.json").exists()
    assert not (state / "thread_accounts.json").exists()
    assert not (state / "manual_override.json").exists()


@pytest.mark.parametrize("window", ["primary", "secondary"])
@pytest.mark.parametrize("used,expected", [
    (69.999, None), (70, None), (70.001, TARGET), (100, TARGET),
    (None, None), (True, None), ("80", None), (101, None), (float("nan"), None),
])
def test_strict_threshold_only_applies_to_the_weekly_window(pool, window, used, expected):
    root, snaps = pool
    src = snaps[SOURCE]
    other = "secondary" if window == "primary" else "primary"
    setattr(src, window + "_window_mins", 10080)
    setattr(src, window + "_used_pct", used)
    setattr(src, other + "_window_mins", 300)
    setattr(src, other + "_used_pct", 100)
    save_cache(root, snaps)
    assert policy.preferred(root, THREAD) == expected


@pytest.mark.parametrize("who,field,value", [
    (SOURCE, "secondary_resets_at", NOW), (SOURCE, "secondary_resets_at", NOW - 1),
    (SOURCE, "secondary_resets_at", None), (SOURCE, "secondary_resets_at", float("inf")),
    (SOURCE, "secondary_window_mins", None), (SOURCE, "secondary_window_mins", 300),
    (SOURCE, "primary_window_mins", 10080), (SOURCE, "error", "offline"),
    (SOURCE, "account_id", None), (TARGET, "account_id", None),
    (TARGET, "account_id", "id-" + SOURCE), (TARGET, "ordinary_usage_allowed", False),
    (TARGET, "ordinary_usage_allowed", "false"),
    (TARGET, "error", "offline"), (TARGET, "primary_used_pct", 96),
    (TARGET, "secondary_used_pct", 99), (TARGET, "secondary_used_pct", None),
    (TARGET, "primary_resets_at", NOW), (TARGET, "primary_used_pct", None),
    (TARGET, "secondary_resets_at", NOW), (TARGET, "fetched_at", NOW + 99),
])
def test_ineligible_or_unknown_windows_do_not_trigger(pool, who, field, value):
    root, snaps = pool
    setattr(snaps[who], field, value)
    save_cache(root, snaps)
    assert policy.preferred(root, THREAD) is None


def test_target_capacity_and_quarantine_are_respected(pool):
    root, snaps = pool
    with router.pool_lock(root):
        rid = router._create_reservation_unlocked(root, alias=TARGET, cost=0.59)
    assert policy.preferred(root, THREAD) is None
    router.release_reservation(root, rid)
    assert policy.preferred(root, THREAD) == TARGET
    router._atomic_write_json(router.get_state_dir(root) / "quota_exhausted.json",
                              {"copy": {"until": NOW + 30, "account_id": snaps[TARGET].account_id}})
    assert policy.preferred(root, THREAD) is None


def test_missing_profile_is_not_routed(pool):
    root, _ = pool
    (root / TARGET / "auth.json").unlink()
    assert policy.preferred(root, THREAD) is None


@pytest.mark.parametrize("reason", ["missing", "old", "timeout", "error", "invalidated", "cleared", "changed"])
def test_refresh_only_when_needed_and_discard_racing_results(pool, reason, monkeypatch):
    root, snaps = pool
    if reason == "old":
        snaps[SOURCE].fetched_at -= 61
        save_cache(root, snaps)
        snaps[SOURCE].fetched_at = NOW
    else:
        save_cache(root, {TARGET: snaps[TARGET]})
    calls = []

    def refresh(path, *, use_cache):
        calls.append((path, use_cache))
        if reason == "timeout":
            raise TimeoutError
        if reason == "error":
            snaps[SOURCE].error = "temporary error"
        if reason == "invalidated":
            router.invalidate_cache(root, SOURCE)
        if reason == "cleared":
            policy.clear(root)
        if reason == "changed":
            policy.record(root, THREAD, TARGET, "turn-2")
        return list(snaps.values()), {}

    monkeypatch.setattr(router, "_probe_all_with_generations", refresh)
    expected = TARGET if reason in {"missing", "old"} else None
    assert policy.preferred(root, THREAD) == expected
    assert calls == [(root, True)]


def test_fresh_source_above_threshold_needs_no_target_probe(pool):
    root, snaps = pool
    snaps[SOURCE].secondary_used_pct = 70
    save_cache(root, {SOURCE: snaps[SOURCE]})
    assert policy.preferred(root, THREAD) is None


def test_json_cli_is_local_and_state_contains_only_identifiers_and_time(pool, capsys):
    root, _ = pool
    path = router.get_state_dir(root) / "resume_policy.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.with_suffix(".lock").stat().st_mode) == 0o600
    assert json.loads(path.read_text()) == {
        "version": 1, "rule": {"source": SOURCE, "target": TARGET, "below": 30},
        "threads": {THREAD: {"alias": SOURCE, "turn": "turn-1", "at": NOW}},
    }
    assert policy.main(["--accounts-root", str(root), "status", THREAD]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["last"]["alias"] == SOURCE
    assert result["last"]["turn"] == "turn-1" and result["last"]["local_time"]
    assert policy.main(["clear"]) == 0
    assert json.loads(capsys.readouterr().out)["rule"] is None
    assert policy.main(["configure", SOURCE, TARGET, "--below", "19.5"]) == 0
    assert json.loads(capsys.readouterr().out)["rule"]["below"] == 19.5
    assert policy.main(["configure", SOURCE, "hidden@example.invalid"]) != 0
    assert "hidden@" not in capsys.readouterr().err


@pytest.mark.parametrize("below", [None, False, 0, -1, 101, float("nan"), float("inf")])
def test_reject_invalid_configuration(pool, below):
    root, _ = pool
    with pytest.raises(router.RoutingError):
        policy.configure(root, SOURCE, TARGET, below)
    with pytest.raises(router.RoutingError):
        policy.configure(root, SOURCE, SOURCE)
    with pytest.raises(router.RoutingError):
        policy.configure(root, SOURCE, "unknown")
    assert policy.preferred(root, THREAD) == TARGET


def test_bad_history_does_not_route_or_overwrite(pool):
    root, _ = pool
    path = router.get_state_dir(root) / "resume_policy.json"
    path.write_text("{")
    assert policy.preferred(root, THREAD) is None
    assert policy.last_alias(root, THREAD) is None
    with pytest.raises(ValueError):
        policy.record(root, THREAD, TARGET, "turn-2")
    assert path.read_text() == "{"


def test_concurrent_records_do_not_drop_other_threads(pool):
    root, _ = pool
    keys = [f"thread-{i}" for i in range(12)]
    with ThreadPoolExecutor(max_workers=4) as workers:
        list(workers.map(policy.record, repeat(root), keys, repeat(TARGET), repeat("turn-2")))
    assert all(policy.last_alias(root, k) == TARGET for k in keys)
    assert policy.preferred(root, THREAD) == TARGET
