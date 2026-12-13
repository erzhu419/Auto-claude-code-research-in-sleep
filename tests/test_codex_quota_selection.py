"""Quota failover admission with isolated state and simulated snapshots only."""

from __future__ import annotations

import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from itertools import repeat
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-servers" / "web-md-relay"))

import codex_account_router as router  # noqa: E402


@pytest.fixture
def pool(tmp_path, monkeypatch):
    root = tmp_path / "isolated"
    snaps = {}
    for alias, account in (("blue", "one"), ("copy", "one"), ("red", "two")):
        home = root / alias
        home.mkdir(parents=True)
        (home / "auth.json").write_text(json.dumps({"tokens": {"account_id": account}}))
        snaps[alias] = router.AccountSnapshot(
            alias=alias, account_id=account, codex_home=str(home), email=f"{alias}@example.test",
            primary_used_pct=15, primary_resets_at=int(time.time()) + 86400, fetched_at=time.time(),
        )

    def fake_pool(path, **options):
        assert path == root
        return list(snaps.values()), {}

    def unexpected(*args, **kwargs):
        pytest.fail("No external profile requests or voucher use in a quota retry")

    monkeypatch.setattr(router, "_probe_all_with_generations", fake_pool)
    monkeypatch.setattr(router, "_app_server_rpc", unexpected)
    monkeypatch.setattr(router, "_execute_redeem_tx_unlocked", unexpected)
    return root, snaps


def select(root, **kwargs):
    best, ranked, event, rid = router.pick_with_backup_auto_redeem(root, **kwargs)
    assert event is None
    if rid:
        assert router.release_reservation(root, rid)
    return best.snapshot.alias if best else None, {s.snapshot.alias for s in ranked}


@pytest.mark.parametrize("force", ["blue", "copy", "copy@example.test", None])
def test_retry_excludes_duplicate_even_with_stale_quota_and_pin(pool, monkeypatch, force):
    root, snaps = pool
    snaps["copy"].account_id = "stale"
    monkeypatch.setattr(router, "evaluate_backup_auto_redeem", lambda *a, **kw: pytest.fail("redeem"))
    alias, candidates = select(
        root, excluded_aliases={"blue"}, force_alias=force, reserve=True,
        backup_policy=router.BackupAutoRedeemPolicy(enabled=True),
    )
    assert (alias, candidates) == ("red", {"red"})
    assert select(root, excluded_aliases={"blue", "red"}, reserve=True) == (None, set())
    assert not (router.get_state_dir(root) / "quota_exhausted.json").exists()


def test_strict_stops_and_priority_falls_back_without_changing_pin(pool):
    root, _ = pool
    for mode, expected in (("strict", None), ("priority", "red")):
        router.set_manual_override("copy", accounts_root=root, mode=mode)
        assert select(root, excluded_aliases={"blue"}, reserve=True)[0] == expected
        assert router.get_manual_override(root)["alias"] == "copy"
    # The previous red fallback is still sticky, but a new next-gap request returns to copy.
    assert select(root, reserve=True)[0] == "copy"


def test_no_retry_on_paid_or_unavailable_fallback(pool):
    root, snaps = pool
    snaps["red"].primary_used_pct = 100
    snaps["red"].credits_has = True
    assert select(root, force_alias="red", excluded_aliases={"blue"})[0] is None
    snaps["red"].error = "missing limits"
    assert select(root, reserve=True, excluded_aliases={"blue"})[0] is None


def test_quarantine_survives_cache_invalidation_without_changing_display(pool, monkeypatch):
    root, _ = pool
    now = time.time()
    monkeypatch.setattr(router.time, "time", lambda: now)
    router.set_manual_override("blue", accounts_root=root, mode="priority")
    router.mark_quota_exhausted(root, "blue", reset_at=now + 12)
    router.invalidate_cache(root, "blue")
    assert select(root, reserve=True) == ("red", {"red"})
    assert select(root, require_free=True) == ("red", {"red"})
    assert select(root) == ("blue", {"blue", "copy", "red"})
    now += 12
    assert select(root, reserve=True)[0] == "blue"


def test_snapshot_identity_survives_removed_profile(pool):
    root, snaps = pool
    original = snaps.pop("blue")
    (root / "blue" / "auth.json").unlink()
    router._atomic_write_json(
        router.get_state_dir(root) / "quota_cache.json",
        {"entries": {"blue": original.to_dict()}, "generations": {}},
    )
    router.mark_quota_exhausted(root, "blue")
    router.invalidate_cache(root, "blue")
    assert select(root, force_alias="copy", require_free=True) == ("red", {"red"})


@pytest.mark.parametrize("reset", [None, True, "malformed", float("nan"), float("inf"), 10**20])
def test_cooldown_is_bounded(pool, monkeypatch, reset):
    root, _ = pool
    now = time.time()
    monkeypatch.setattr(router.time, "time", lambda: now)
    router.mark_quota_exhausted(root, "blue", reset_at=reset)
    assert select(root, require_free=True) == ("red", {"red"})
    now += router.QUOTA_EXHAUSTED_TTL_SEC
    assert select(root, require_free=True)[1] == {"blue", "copy", "red"}


def test_ignore_bad_or_expired_records_and_reject_invalid_aliases(pool):
    root, _ = pool
    now = time.time()
    router._atomic_write_json(router.get_state_dir(root) / "quota_exhausted.json", {
        "red": {"until": now + 30}, "blue": {"until": "bad"}, "copy": None,
    })
    router.mark_quota_exhausted(root, "blue", reset_at=now - 10)
    assert select(root, require_free=True)[1] == {"blue", "copy"}
    for alias in (None, "", "..", "../outside", "nested/alias", "a\0b"):
        with pytest.raises(ValueError):
            router.mark_quota_exhausted(root, alias)
    with pytest.raises(ValueError):
        select(root, excluded_aliases="blue")


@pytest.mark.parametrize("executor", [ThreadPoolExecutor, ProcessPoolExecutor])
def test_concurrent_quarantine_records_do_not_overwrite_each_other(tmp_path, executor):
    aliases = [f"profile-{i}" for i in range(16)]
    with executor(max_workers=4) as workers:
        list(workers.map(router.mark_quota_exhausted, repeat(tmp_path), aliases))
    with router.pool_lock(tmp_path):
        assert set(router._quota_holds_unlocked(tmp_path, time.time())) == set(aliases)
