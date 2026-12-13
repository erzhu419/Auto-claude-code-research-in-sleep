"""Exercise warm desktop handovers entirely with local, scripted RPCs."""

from __future__ import annotations

import io
import hashlib
import json
from types import SimpleNamespace

import pytest

from tests.test_codex_app_server_routing import _prepare_pool, _reservations
import codex_account_router as router
import codex_resume_policy as policy
import codex_thread_routes as routes
from codex_desktop_mux import Backend, DesktopMux, _encode

THREAD = "019d0000-0000-7000-8000-000000000101"
OTHER = "019d0000-0000-7000-8000-000000000102"


def proc():
    return SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO())


def frames(stream):
    return list(map(json.loads, stream.getvalue().splitlines()))


def send(mux, method="turn/start", req=20, **params):
    msg = {"id": req, "method": method, "params": {"threadId": THREAD, **params}}
    mux.client(_encode(msg))
    return msg


@pytest.fixture
def env(tmp_path, monkeypatch):
    # An unrelated WSL wall-clock correction between building this cache and
    # checking it would make the artificial snapshots appear to be from the future.
    monkeypatch.setattr(policy.time, "time", lambda: 1_800_000_000)
    monkeypatch.setenv("CODEX_ROUTER_CACHE_TTL", "60")
    pool = tmp_path / "accounts"
    secrets = _prepare_pool(pool)
    # AUTO mode: per-thread pins & resume_policy operate only when no manual_override is set;
    # give blue an earlier reset so AUTO naturally prefers blue when healthy.
    router.clear_manual_override(pool)
    # All real process/probe paths are forbidden, including accidental retries.
    def forbidden(*args, **kwargs):
        raise AssertionError("unexpected backend or probe")
    monkeypatch.setattr(router, "probe_account", forbidden)
    monkeypatch.setattr(router.subprocess, "Popen", forbidden)
    mux = DesktopMux(proc(), pool, io.BytesIO(), io.BytesIO())
    mux.client_ready = lambda: False
    old = mux.primary
    new = Backend(mux, proc(), "red")
    mux.workers[2] = new
    mux.initialize = {"clientInfo": {"name": "fake"}}
    old.alias = "blue"
    token = json.loads((pool / "blue" / "auth.json").read_text())["tokens"]["access_token"]
    old.login_digest = hashlib.sha256(token.encode()).digest()
    old.account_id = "account-blue"
    mux.remember(old, {"id": THREAD, "status": {"type": "idle"}})
    state = SimpleNamespace(loaded=True, goal=None, activity="idle", released=0)
    def rpc(method, params):
        if method == "thread/read":
            return {"thread": {"id": THREAD, "status": {"type": state.activity}}}
        if method == "thread/goal/get":
            return {"goal": state.goal}
        if method == "thread/unsubscribe":
            state.released += 1
            return {"status": "unsubscribed"}
        if method == "thread/loaded/list":
            return {"data": [THREAD] if state.loaded else []}
        if method == "account/login/start":
            state.login = params["chatgptAccountId"]
            assert state.login in {"account-red", "account-blue"}
            return {"type": "chatgptAuthTokens"}
        if method == "account/rateLimits/read":
            return {"accountId": state.login}
        raise AssertionError(method)
    old._private_rpc = new._private_rpc = rpc
    path = router.get_state_dir(pool) / "quota_cache.json"
    data = json.loads(path.read_text())
    data["entries"]["blue"]["primary_used_pct"] = 71
    data["entries"]["blue"]["primary_resets_at"] -= 86400
    path.write_text(json.dumps(data))
    policy.configure(pool, "blue", "red", 30)
    policy.record(pool, THREAD, "blue", "old-turn")
    yield mux, old, new, state
    old.close()
    new.close()
    assert not _reservations(pool)
    assert all(secret not in mux.output.getvalue() for secret in secrets)


def wait_for_release(env):
    mux, old, new, state = env
    msg = send(mux, input=[{"type": "text", "text": "continue"}])
    assert state.released == 1 and THREAD in mux.moves
    mux.moves[THREAD].check = 0
    mux.advance()
    assert not frames(new.child_in)
    state.loaded = False
    old.server(_encode({"method": "thread/closed", "params": {"threadId": THREAD}}))
    mux.advance()
    resume, = frames(new.child_in)
    assert resume["method"] == "thread/resume"
    assert resume["params"] == {"threadId": THREAD, "excludeTurns": True}
    return msg, resume["id"]


def resumed(new, req, tid=THREAD):
    new.server(_encode({"id": req, "result": {"thread": {"id": tid, "status": {"type": "idle"}}}}))


def finish_preferred_turn(env):
    mux, old, new, state = env
    path = router.get_state_dir(mux.root) / "quota_cache.json"
    snapshot = json.loads(path.read_text())["entries"]["red"]
    msg, req = wait_for_release(env)
    resumed(new, req)
    mux.advance()
    assert frames(new.child_in)[-1] == msg
    assert new.alias == "red" and not new.strict
    new.server(_encode({"id": msg["id"], "result": {"turn": {"id": "first", "status": "inProgress"}}}))
    new.server(_encode({"method": "turn/completed", "params": {
        "threadId": THREAD, "turn": {"id": "first", "status": "completed"}}}))
    assert policy.last_alias(mux.root, THREAD) == "red" and not _reservations(mux.root)
    # The completed turn invalidated only its own account's cached quota.
    data = json.loads(path.read_text())
    data["entries"]["red"] = snapshot
    data["entries"]["blue"]["primary_used_pct"] = 20
    path.write_text(json.dumps(data))


@pytest.mark.parametrize("exhausted", [False, True])
@pytest.mark.parametrize("method", ["turn/start", "thread/resume", "thread/goal/set"])
def test_soft_route_expires_after_one_accepted_turn(env, method, exhausted):
    mux, old, new, state = env
    finish_preferred_turn(env)
    if exhausted:
        router.mark_quota_exhausted(mux.root, "red")
    # Re-evaluate the global operator's blue priority in the same idle backend.
    message = send(mux, method, 80)
    assert frames(new.child_in)[-1] == message and new.alias == "blue"
    assert not any(row.get("id") == 80 for row in frames(mux.output))
    assert _reservations(mux.root) == (["blue"] if method == "turn/start" else [])
    assert policy.last_alias(mux.root, THREAD) == "red" and not routes.bindings(mux.root)


def test_strict_owner_never_leaks_an_exhausted_turn(env):
    mux, old, new, state = env
    finish_preferred_turn(env)
    routes.pin(mux.root, THREAD, "red")
    new.strict = True
    router.mark_quota_exhausted(mux.root, "red")
    before = frames(new.child_in)
    send(mux, req=81)
    assert "No eligible account" in frames(mux.output)[-1]["error"]["message"]
    assert frames(new.child_in) == before and not _reservations(mux.root)


def test_exhausted_soft_route_with_busy_sibling_moves_only_the_idle_thread(env):
    mux, old, new, state = env
    finish_preferred_turn(env)
    mux.remember(new, {"id": OTHER, "status": {"type": "active"}})
    new.turns["other-turn"] = router.reserve_for_alias(mux.root, alias="red")
    router.mark_quota_exhausted(mux.root, "red")
    state.loaded = True
    message = send(mux, req=82)
    assert mux.moves[THREAD].destination is old
    state.loaded = False
    new.server(_encode({"method": "thread/closed", "params": {"threadId": THREAD}}))
    mux.advance()
    resume, = frames(old.child_in)
    resumed(old, resume["id"])
    mux.advance()
    assert frames(old.child_in)[-1] == message and old.alias == "blue"
    assert mux.owners == {OTHER: new, THREAD: old}
    assert new.alias == "red" and "other-turn" in new.turns
    assert sorted(_reservations(mux.root)) == ["blue", "red"]


def test_exhausted_soft_route_respects_no_free_quota(env):
    mux, old, new, state = env
    finish_preferred_turn(env)
    for alias in ("red", "blue"):
        router.mark_quota_exhausted(mux.root, alias)
    before = frames(new.child_in)
    send(mux, req=83)
    assert "No eligible account" in frames(mux.output)[-1]["error"]["message"]
    assert frames(new.child_in) == before and not _reservations(mux.root)


def test_resume_then_operator_change_before_first_turn_rechecks_priority(env):
    mux, old, new, state = env
    finish_preferred_turn(env)
    send(mux, "thread/resume", req=84)
    resumed(new, 84)
    assert new.alias == "blue" and policy.last_alias(mux.root, THREAD) == "red"
    router.set_manual_override("red", accounts_root=mux.root)
    message = send(mux, req=85)
    assert frames(new.child_in)[-1] == message and new.alias == "red"
    assert _reservations(mux.root) == ["red"]


def test_repeated_low_quota_handoffs_reuse_idle_soft_worker(env):
    mux, old, new, state = env
    finish_preferred_turn(env)
    path = router.get_state_dir(mux.root) / "quota_cache.json"
    snapshot = json.loads(path.read_text())["entries"]["blue"]
    send(mux, req=86)
    assert new.alias == "blue"
    new.server(_encode({"id": 86, "result": {"turn": {"id": "second", "status": "inProgress"}}}))
    new.server(_encode({"method": "turn/completed", "params": {
        "threadId": THREAD, "turn": {"id": "second", "status": "completed"}}}))
    data = json.loads(path.read_text())
    data["entries"]["blue"] = dict(snapshot, primary_used_pct=74)
    path.write_text(json.dumps(data))
    message = send(mux, req=87)
    assert frames(new.child_in)[-1] == message and new.alias == "red"
    assert list(mux.workers.values()) == [new] and not mux.moves


def test_idle_threshold_waits_for_release_and_only_moves_one_thread(env):
    mux, old, new, state = env
    old.turns["other-turn"] = router.reserve_for_alias(mux.root, alias="blue")
    mux.remember(old, {"id": OTHER, "status": {"type": "active"}})
    msg, req = wait_for_release(env)
    assert old.turns and not old.closed
    send(mux, "thread/queue/start", req=33)
    assert "error" in frames(mux.output)[-1]
    # A private resume is allowed to call back to the client while in flight.
    new.server(_encode({"method": "client/config/read", "id": 7, "params": {"threadId": THREAD}}))
    public = frames(mux.output)[-1]["id"]
    mux.client(_encode({"id": public, "result": {}}))
    assert frames(new.child_in)[-1] == {"id": 7, "result": {}}
    send(mux, "turn/interrupt", 22, threadId=OTHER)
    assert frames(old.child_in)[-1]["params"]["threadId"] == OTHER
    resumed(new, req)
    mux.advance()
    assert frames(new.child_in)[-1] == msg
    assert len(frames(new.child_in)) == 3
    assert policy.last_alias(mux.root, THREAD) == "blue"
    new.server(_encode({"id": msg["id"], "result": {"turn": {"id": "new-turn", "status": "inProgress"}}}))
    assert policy.last_alias(mux.root, THREAD) == "red"
    assert sorted(_reservations(mux.root)) == ["blue", "red"]
    assert mux.owners[OTHER] is old and mux.owners[THREAD] is new
    assert routes.bindings(mux.root) == {}


@pytest.mark.parametrize("reason", ["interrupt", "wrong-thread", "pin-change", "timeout", "active"])
def test_stop_or_race_never_replays_held_input(env, reason):
    mux, old, new, state = env
    _, req = wait_for_release(env)
    if reason == "interrupt":
        send(mux, "turn/interrupt", 31)
    elif reason == "pin-change":
        routes.pin(mux.root, THREAD, "blue")
    elif reason == "timeout":
        mux.moves[THREAD].deadline = 0
    elif reason == "active":
        state.goal = {"status": "active"}
    resumed(new, req, OTHER if reason == "wrong-thread" else THREAD)
    mux.advance()
    assert THREAD not in mux.moves
    assert not any(x["method"] == "turn/start" for x in frames(new.child_in) + frames(old.child_in))
    assert sum(m.get("id") == 20 and "error" in m for m in frames(mux.output)) == 1


@pytest.mark.parametrize("reason", ["busy", "active-goal", "approval", "child", "exactly-30", "unknown"])
def test_do_not_transfer_active_or_ineligible(env, reason):
    mux, old, new, state = env
    if reason == "busy":
        state.activity = "active"
    elif reason == "active-goal":
        state.goal = {"status": "active"}
    elif reason == "approval":
        mux.approvals["foo"] = (old, 1, THREAD)
    elif reason == "child":
        mux.remember(old, {"id": OTHER, "parentThreadId": THREAD, "status": {"type": "active"}})
    elif reason == "exactly-30":
        path = router.get_state_dir(mux.root) / "quota_cache.json"
        data = json.loads(path.read_text())
        data["entries"]["blue"]["primary_used_pct"] = 70
        path.write_text(json.dumps(data))
    else:
        policy.record(mux.root, THREAD, "red", "newer-turn")
    send(mux, "thread/resume")
    assert not mux.moves and state.released == 0
    assert not frames(new.child_in)


def test_pin_wins_over_policy_and_ignores_changed_path(env):
    mux, old, new, state = env
    routes.pin(mux.root, THREAD, "blue")
    old.strict = True
    old.fixed_alias = "blue"
    send(mux, "thread/resume", path="/another/rollout")
    assert "path" not in frames(old.child_in)[-1]["params"]
    send(mux, "thread/resume", 21, history=[])
    assert "error" in frames(mux.output)[-1]
    assert state.released == 0


def test_explicit_pin_never_uses_exhausted_or_unavailable_identity(env):
    mux, old, new, state = env
    router.mark_quota_exhausted(mux.root, "red")
    best, _, _, rid = router.pick_with_backup_auto_redeem(
        mux.root, reserve=True, desktop_pin="red")
    assert best is None and rid is None and _reservations(mux.root) == []


def test_manual_override_beats_resume_policy_and_thread_routes(env):
    mux, old, new, state = env
    path = router.get_state_dir(mux.root) / "quota_cache.json"
    blue_snap = json.loads(path.read_text())["entries"]["blue"]
    # Even when blue is below the 30% weekly threshold (71% used) AND THREAD is
    # explicitly pinned to red in thread_routes.json, an operator manual_override
    # to blue is strictly supreme: neither resume_policy nor thread_routes may override it.
    routes.pin(mux.root, THREAD, "red")
    router.set_manual_override("blue", accounts_root=mux.root)
    assert policy.preferred(mux.root, THREAD) is None

    msg = send(mux, req=90)
    assert not mux.moves
    assert frames(old.child_in)[-1] == msg and old.alias == "blue"
    assert not frames(new.child_in)
    assert _reservations(mux.root) == ["blue"]
    old.server(_encode({"id": 90, "result": {"turn": {"id": "t-manual", "status": "inProgress"}}}))
    old.server(_encode({"method": "turn/completed", "params": {
        "threadId": THREAD, "turn": {"id": "t-manual", "status": "completed"}}}))
    assert _reservations(mux.root) == []

    # Restore blue's cached snapshot after turn-completion cache invalidation (fixture blocks live probe).
    cache_doc = json.loads(path.read_text())
    cache_doc["entries"]["blue"] = blue_snap
    path.write_text(json.dumps(cache_doc))

    # Direct router call with desktop_pin also yields to active manual_override.
    best, _, _, rid = router.pick_with_backup_auto_redeem(
        mux.root, reserve=True, desktop_pin="red"
    )
    assert best is not None and best.snapshot.alias == "blue"
    router.release_reservation(mux.root, rid)

    # If a thread was already loaded on a strict red worker before manual_override,
    # switching manual_override to blue transfers the idle thread off the strict worker.
    new.strict = True
    new.alias = "red"
    mux.owners[THREAD] = new
    state.loaded = True
    msg2 = send(mux, req=91)
    assert THREAD in mux.moves and mux.moves[THREAD].destination is old
    state.loaded = False
    new.server(_encode({"method": "thread/closed", "params": {"threadId": THREAD}}))
    mux.advance()
    resume = frames(old.child_in)[-1]
    assert resume["method"] == "thread/resume"
    resumed(old, resume["id"])
    mux.advance()
    assert frames(old.child_in)[-1] == msg2 and old.alias == "blue"
    assert _reservations(mux.root) == ["blue"]
    old.server(_encode({"id": 91, "result": {"turn": {"id": "t-manual-2", "status": "inProgress"}}}))
    old.server(_encode({"method": "turn/completed", "params": {
        "threadId": THREAD, "turn": {"id": "t-manual-2", "status": "completed"}}}))
