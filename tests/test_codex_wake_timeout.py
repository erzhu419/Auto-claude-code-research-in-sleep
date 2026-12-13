"""Exercise private resume timeouts through the real mux, using only memory streams."""
import io
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests.test_codex_campaign_restart import BLUE, RED, _fixture_specs, _stage
import codex_app_server_router as app
import codex_campaign_wake as wake_module
import codex_desktop_mux as desktop
import relay_campaign as campaign


def frames(stream):
    return list(map(json.loads, stream.getvalue().splitlines()))


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    _stage(tmp_path, _fixture_specs(tmp_path)[:1], {})
    row = campaign.for_thread(BLUE)
    clock = SimpleNamespace(now=0)
    monkeypatch.setattr(wake_module, "time", SimpleNamespace(
        monotonic=lambda: clock.now, time=lambda: 1800000000 + clock.now))
    monkeypatch.setattr(desktop.routes, "lookup", lambda *_: None)
    monkeypatch.setattr(desktop.policy, "preferred", lambda *_: None)
    monkeypatch.setattr(app, "take_handoff", Mock(return_value=None))
    monkeypatch.setattr(desktop.Backend, "_admit", lambda *_: None)

    def proc():
        return SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO())

    mux = desktop.DesktopMux(proc(), tmp_path / "pool", io.BytesIO(), io.BytesIO())
    mux.client_ready = lambda: False
    mux.initialize = {"clientInfo": {"name": "Codex Desktop"}}
    server = mux.workers[1] = desktop.Backend(mux, proc(), "blue")
    mux.remember(server, {"id": BLUE, "status": {"type": "idle"}})
    state = SimpleNamespace(mux=mux, server=server, wake=mux.wake, activity="idle",
                            turn=row["anchor"], goal=row["wake_prompt"], reads=[])

    def rpc(method, params):
        state.reads.append(method)
        assert params["threadId"] == BLUE
        if method == "thread/read":
            return {"thread": {"id": BLUE, "cwd": row["cwd"], "status": {"type": state.activity}}}
        if method == "thread/turns/list":
            return {"data": [{"id": state.turn, "status": "completed"}]}
        if method == "thread/goal/get":
            return {"goal": {"objective": state.goal, "threadId": BLUE, "status": "active"}}
        pytest.fail(f"Unexpected RPC {method}")

    def advance(seconds):
        clock.now += seconds
        mux.wake.tick()

    server._private_rpc = rpc
    state.advance = advance
    mux.wake.initialized()
    try:
        advance(3)
        request, = frames(server.child_in)
        assert request["method"] == "thread/resume"
        state.req = request["id"]
        assert mux.wake.deadlines[state.req] == 183
        state.reads.clear()
        yield state
    finally:
        mux.wake.close()
        server.close()
        mux.primary.close()


def test_timeout_rechecks_before_retry_and_filters_late_reply(env):
    server, wake, req = env.server, env.wake, env.req
    env.advance(90)
    assert server.busy(BLUE) and req in wake.pending
    assert len(frames(server.child_in)) == 1 and not env.reads
    env.advance(90)
    assert env.reads == ["thread/read", "thread/turns/list", "thread/goal/get"]
    assert req not in server.requests and req not in server.resuming
    assert req not in wake.pending and req not in wake.deadlines
    first, retry = frames(server.child_in)
    assert retry["method"] == "thread/resume" and first["params"] == retry["params"]
    assert req != retry["id"] and retry["id"] in wake.pending
    # A stale response must not modify the current owner, consume a recovery
    # handoff, complete the new request or reach the desktop.
    stale = {"id": BLUE, "status": {"type": "active"}}
    server.server(desktop._encode({"id": req, "result": {"thread": stale}}))
    app.take_handoff.assert_not_called()
    assert env.mux.status[BLUE]["type"] == "idle"
    assert retry["id"] in wake.pending and server.busy(BLUE)
    server.server(desktop._encode({"id": retry["id"], "result": {"thread": {"id": BLUE}}}))
    assert not wake.pending and not wake.deadlines and not server.busy(BLUE)
    assert not frames(env.mux.output)


@pytest.mark.parametrize("field,value", [("activity", "active"), ("goal", "changed"), ("turn", "new")])
def test_timeout_does_not_replay_over_activity_or_changes(env, field, value):
    setattr(env, field, value)
    env.advance(180)
    assert env.reads[0] == "thread/read"
    assert not env.wake.pending and not env.wake.deadlines and not env.server.busy(BLUE)
    assert len(frames(env.server.child_in)) == 1
    env.server.server(desktop._encode({"id": env.req, "error": {"code": -1, "message": "late"}}))
    assert not frames(env.mux.output)


def test_expiration_preserves_client_requests_and_refuses_ambiguous_matches(env):
    mux, server, req = env.mux, env.server, env.req
    assert not mux.expire_wake_resume(req, RED)
    mux.primary.requests[req] = ("thread/resume", BLUE)
    assert not mux.expire_wake_resume(req, BLUE)
    del mux.primary.requests[req]
    assert req in server.requests and req in server.resuming
    # A user may use the same kind of string ID for another resume.
    user = "campaign-resume-" + "e" * 32
    mux.client(desktop._encode({"id": user, "method": "thread/resume", "params": {"threadId": BLUE}}))
    assert not mux.expire_wake_resume(user, BLUE)
    env.advance(180)
    assert req not in server.requests and req not in server.resuming
    assert user in server.requests and user in server.resuming and server.busy(BLUE)
    assert not env.reads
    reply = {"id": user, "result": {"thread": {"id": BLUE}}}
    server.server(desktop._encode(reply))
    assert frames(mux.output) == [reply]
    assert not server.busy(BLUE)


def test_retired_id_is_private_only_on_original_backend(env):
    env.activity = "active"
    env.advance(180)
    assert env.req not in env.wake.pending
    # Ownership may change while the original reply is delayed. A client
    # request with an identical ID on another backend still gets its reply.
    env.mux.drop(BLUE)
    env.mux.remember(env.mux.primary, {"id": BLUE, "status": {"type": "active"}})
    env.mux.client(desktop._encode({"id": env.req, "method": "thread/read", "params": {"threadId": BLUE}}))
    current = {"id": env.req, "result": {"thread": {"id": BLUE, "status": {"type": "active"}}}}
    env.mux.primary.server(desktop._encode(current))
    env.server.server(desktop._encode({"id": env.req, "result": {"thread": {"id": BLUE}}}))
    assert frames(env.mux.output) == [current]
    assert env.mux.owners[BLUE] is env.mux.primary
    assert env.mux.status[BLUE]["type"] == "active"
