"""Exercise real quota reservations using synthetic profiles and in-memory stdio."""

from __future__ import annotations

import io
import json

import pytest

from tests.test_codex_app_server_routing import _prepare_pool, router
from codex_app_server_router import DesktopSession, _encode


@pytest.fixture
def session(tmp_path, monkeypatch):
    pool = tmp_path / "pool"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "desktop"))
    monkeypatch.setenv("CODEX_ACCOUNTS_ROOT", str(pool))
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.delenv("CODEX_REAL_BIN", raising=False)
    secrets = _prepare_pool(pool)
    snaps = list(router.load_cache(pool).values())
    monkeypatch.setattr(router, "_probe_all_with_generations", lambda *a, **kw: (snaps, {}))
    monkeypatch.setattr(router, "_app_server_rpc", lambda *a, **kw: pytest.fail("unexpected CLI"))
    desktop = DesktopSession(pool, io.BytesIO(), io.BytesIO(), io.BytesIO())

    def login(alias, home, account):
        desktop.alias, desktop.home, desktop.account_id = alias, home, account
        desktop.login_digest = b"offline"

    monkeypatch.setattr(desktop, "_login", login)
    yield desktop
    desktop.close()
    assert not reservations(desktop)
    assert all(secret not in desktop.client_out.getvalue() for secret in secrets)


def reservations(desktop):
    path = router.get_state_dir(desktop.root) / "reservations.json"
    return set(json.loads(path.read_bytes())) if path.exists() else set()


def request(desktop, method, thread="first", req=1):
    key = "conversationId" if method.startswith("sendUser") else "threadId"
    desktop.client(_encode({"id": req, "method": method, "params": {key: thread}}))
    assert req in desktop.pending
    return desktop.pending[req][1]


def event(desktop, name, thread="first", tid="turn-a"):
    turn = {"id": tid, "status": "inProgress" if name == "started" else "completed"}
    desktop.server(_encode({"method": "turn/" + name, "params": {"threadId": thread, "turn": turn}}))


@pytest.mark.parametrize("method", ["turn/start", "review/start", "thread/queue/start", "sendUserMessage", "sendUserTurn"])
@pytest.mark.parametrize("result", [{"turn": {"id": "turn-a", "status": "inProgress"}}, {"turnId": "turn-a"}, {}])
@pytest.mark.parametrize("order", ["reply-first", "event-first", "completed-before-reply"])
def test_each_start_retains_exactly_one_reservation(session, method, result, order):
    rid = request(session, method)
    reply = _encode({"id": 1, "result": result})
    if order == "reply-first":
        session.server(reply)
    event(session, "started")
    event(session, "started")  # Duplicate notifications cannot spend extra quota.
    assert reservations(session) == {rid}
    if order == "event-first":
        session.server(reply)
        assert reservations(session) == {rid}
    event(session, "completed")
    if order == "completed-before-reply":
        session.server(reply)
    assert not reservations(session)
    assert not session.pending and not session.turns and not session.announced
    assert not session.running and not session.starting and not session.waiting


def test_parallel_review_queue_and_unrelated_goal_keep_independent_slots(session):
    first = request(session, "review/start")
    second = request(session, "thread/queue/start", "second", 2)
    event(session, "started", "second", "turn-b")
    event(session, "started")
    event(session, "started", "goal", "turn-c")
    native = session.turns["turn-c"]
    assert len({first, second, native}) == 3
    assert reservations(session) == {first, second, native}
    session.server(_encode({"id": 2, "result": {}}))
    session.server(_encode({"id": 1, "result": {}}))
    assert session.turns == {"turn-a": first, "turn-b": second, "turn-c": native}
    event(session, "completed", "second", "turn-b")
    assert reservations(session) == {first, native}
    event(session, "completed")
    assert reservations(session) == {native}
    event(session, "completed", "goal", "turn-c")
    assert not reservations(session)


@pytest.mark.parametrize("early", [False, True])
def test_detached_review_ack_cannot_overwrite_existing_turn(session, early):
    request(session, "review/start")
    event(session, "started", "detached")
    if early:
        event(session, "completed", "detached")
    session.server(_encode({"id": 1, "result": {"turn": {"id": "turn-a"}, "reviewThreadId": "detached"}}))
    if not early:
        assert len(reservations(session)) == 1
        event(session, "completed", "detached")
    assert not reservations(session)


def test_connection_close_releases_announced_pending_and_running_slots(session):
    request(session, "review/start")
    event(session, "started")
    request(session, "thread/queue/start", "second", 2)
    session.server(_encode({"id": 2, "result": {"turn": {"id": "turn-b"}}}))
    assert len(reservations(session)) == 2
    session.close()
    assert not reservations(session)
    assert not session.pending and not session.turns and not session.announced


def test_review_rejection_does_not_enable_automatic_turn_replay(session):
    request(session, "review/start")
    session.server(_encode({"id": 1, "error": {"message": "You've hit your usage limit."}}))
    assert not reservations(session)
    assert not session.waiting
    assert len(session.child_in.getvalue().splitlines()) == 1


def test_terminal_response_after_start_releases_turn_without_later_event(session):
    request(session, "turn/start")
    event(session, "started")
    session.server(_encode({"id": 1, "result": {"turn": {"id": "turn-a", "status": "completed"}}}))
    assert not reservations(session) and not session.running


@pytest.mark.parametrize("after_ack", [False, True])
def test_late_duplicate_completion_cannot_claim_following_queue_item(session, after_ack):
    request(session, "thread/queue/start")
    session.server(_encode({"id": 1, "result": {"turnId": "turn-a"}}))
    event(session, "completed")
    following = request(session, "thread/queue/start", req=2)
    ack = _encode({"id": 2, "result": {}})
    if after_ack:
        session.server(ack)
    event(session, "completed")  # A second copy of the previous completion.
    if not after_ack:
        session.server(ack)
    event(session, "started", tid="turn-b")
    assert reservations(session) == {following}
    event(session, "completed", tid="turn-b")
    assert not reservations(session)


def test_parallel_requests_returning_same_turn_id_do_not_overwrite_reservation(session):
    first = request(session, "thread/queue/start")
    request(session, "thread/queue/start", req=2)
    event(session, "started")
    for req in (1, 2):
        session.server(_encode({"id": req, "result": {"turn": {"id": "turn-a"}}}))
    assert reservations(session) == {first}
    event(session, "completed")
    assert not reservations(session)
