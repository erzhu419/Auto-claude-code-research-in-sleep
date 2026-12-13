"""Quota recovery against a disposable desktop session and isolated accounts."""

from __future__ import annotations

import io
import json
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-servers" / "web-md-relay"))

from tests.test_codex_app_server_routing import _prepare_pool, _reservations
import codex_account_router as router
from codex_app_server_router import DesktopSession, _encode
from codex_desktop_recovery import arm_handoff
from codex_quota import is_quota_exhausted, reset_at

QUOTA = {"codexErrorInfo": "usageLimitExceeded", "message": "limit"}
THREAD = "original-thread"
REQUEST = {"threadId": THREAD, "model": "keep-model", "approvalPolicy": "on-request",
           "input": [{"type": "text", "text": "sensitive original instruction"}]}


class LocalSession(DesktopSession):
    def __init__(self, pool):
        super().__init__(pool, io.BytesIO(), io.BytesIO(), io.BytesIO())
        self.calls = []
        self.profile = None
        self.goal = None
        self.status = "idle"
        self.last = {"id": "failed", "status": "failed", "error": QUOTA}

    def _private_rpc(self, method, params):
        if method == "account/login/start":
            self.profile = params["chatgptAccountId"]
            return {"type": "chatgptAuthTokens"}
        self.calls.append((method, params))
        if method == "account/rateLimits/read":
            return {"accountId": self.profile}
        if method == "thread/read":
            return {"thread": {"id": params["threadId"], "status": {"type": self.status}}}
        if method == "thread/turns/list":
            return {"data": [self.last]}
        if method == "thread/goal/get":
            return {"goal": self.goal}
        if method == "thread/goal/set":
            assert params == {"threadId": THREAD, "status": "active", "origin": "automatic"}
            self.goal = {**self.goal, "status": "active"}
            return {"goal": self.goal}
        raise AssertionError(method)

    def start(self, thread=THREAD, tid="failed", req=1):
        self.client(_encode({"id": req, "method": "turn/start", "params": {**REQUEST, "threadId": thread}}))
        self.server(_encode({"id": req, "result": {"turn": {"id": tid, "status": "inProgress"}}}))

    def finish(self, thread=THREAD, tid="failed", error=QUOTA, status="failed"):
        self.server(_encode({"method": "turn/completed", "params": {
            "threadId": thread, "turn": {"id": tid, "status": status, "error": error},
        }}))

    def outgoing(self):
        return [json.loads(line) for line in self.child_in.getvalue().splitlines()]

    def visible(self):
        return [json.loads(line) for line in self.client_out.getvalue().splitlines()]


@pytest.fixture
def session(tmp_path, monkeypatch):
    pool = tmp_path / "pool"
    secrets = _prepare_pool(pool)
    snaps = list(router.load_cache(pool).values())
    monkeypatch.setattr(router, "_probe_all_with_generations", lambda *a, **kw: (snaps, {}))
    monkeypatch.setattr(router, "_app_server_rpc", Mock(side_effect=AssertionError("no real CLI")))
    session = LocalSession(pool)
    yield session
    session.close()
    assert not _reservations(pool)
    assert all(secret not in session.client_out.getvalue() for secret in secrets)


def test_quota_resumes_same_thread_from_checkpoint_once(session):
    session.start()
    assert session.alias == "blue"
    session.finish()
    session.finish()  # late duplicate
    session.recover_idle()
    assert session.alias == "red"
    first, follow = session.outgoing()
    assert first["params"] == REQUEST
    assert follow["method"] == "turn/start" and follow["params"]["threadId"] == THREAD
    assert follow["params"]["model"] == "keep-model"
    assert follow["params"]["approvalPolicy"] == "on-request"
    assert "sensitive" not in str(follow)
    session.server(_encode({"id": follow["id"], "result": {"turn": {"id": "retry"}}}))
    assert _reservations(session.root) == ["red"]
    session.finish(tid="retry")
    session.recover_idle()
    assert len(session.outgoing()) == 2 and not _reservations(session.root)
    assert all(m.get("id") != follow["id"] for m in session.visible())


def test_retry_rejected_start_with_original_id_and_exact_input(session):
    session.client(_encode({"id": 20, "method": "turn/start", "params": REQUEST}))
    session.server(_encode({"id": 20, "error": {"data": QUOTA}}))
    assert not session.visible()
    session.recover_idle()
    a, b = session.outgoing()
    assert a == b and session.alias == "red"
    session.server(_encode({"id": 20, "result": {"turn": {"id": "new"}}}))
    assert [m["id"] for m in session.visible()] == [20]


def test_strict_pin_returns_original_error(session):
    router.set_manual_override("blue", mode="strict", accounts_root=session.root)
    session.client(_encode({"id": 30, "method": "turn/start", "params": REQUEST}))
    failure = {"id": 30, "error": {"message": "You’ve hit your usage limit."}}
    session.server(_encode(failure))
    session.recover_idle()
    assert session.visible() == [failure]
    assert len(session.outgoing()) == 1 and not _reservations(session.root)


def test_parallel_turn_holds_rotation_and_new_operator_priority_wins(session):
    session.start()
    session.start(thread="parallel", tid="busy", req=2)
    session.finish()
    session.recover_idle()
    assert session.alias == "blue" and len(session.outgoing()) == 2
    router.set_manual_override("red", accounts_root=session.root)
    session.finish(thread="parallel", tid="busy", status="completed", error=None)
    session.recover_idle()
    assert session.alias == "red" and len(session.outgoing()) == 3


@pytest.mark.parametrize("method", ["turn/interrupt", "thread/goal/clear", "thread/unsubscribe", "account/logout"])
def test_explicit_user_action_cancels_queued_work(session, method):
    session.start()
    session.finish()
    session.client(_encode({"id": 6, "method": method, "params": {"threadId": THREAD}}))
    session.recover_idle()
    assert not session.waiting
    assert [m["method"] for m in session.outgoing()] == ["turn/start", method]


@pytest.mark.parametrize("status", ["complete", "blocked", "paused", "budgetLimited", "active", "usageLimited"])
def test_goal_continuation_preserves_objective_and_budget(session, status):
    session.client(_encode({"id": 8, "method": "account/read"}))
    session.server(_encode({"method": "turn/started", "params": {"threadId": THREAD, "turn": {"id": "failed"}}}))
    original = {"status": status, "objective": "retain goal", "tokensUsed": 49, "tokenBudget": 50}
    session.goal = original
    session.finish()
    session.recover_idle()
    assert not any(m["method"] == "turn/start" for m in session.outgoing())
    updates = [p for m, p in session.calls if m == "thread/goal/set"]
    if status == "usageLimited":
        assert session.alias == "red" and len(updates) == 1
        assert session.goal == {**original, "status": "active"}
        session.server(_encode({"method": "turn/started", "params": {"threadId": THREAD, "turn": {"id": "next"}}}))
        assert _reservations(session.root) == ["red"]
        session.finish(tid="next", status="completed", error=None)
        session.recover_idle()
        assert not _reservations(session.root)
    else:
        assert session.goal == original and not updates


def test_goal_exhausted_budget_wins(session):
    session.start()
    session.goal = {"status": "usageLimited", "tokensUsed": 50, "tokenBudget": 50}
    session.finish()
    session.recover_idle()
    assert not any(m == "thread/goal/set" for m, _ in session.calls)


@pytest.mark.parametrize("status,error", [
    ("failed", {"codexErrorInfo": "unauthorized", "message": "You've hit your usage limit."}),
    ("failed", {"message": "429 too many requests"}), ("failed", {"codexErrorInfo": "cyberPolicy"}),
    ("failed", {"codexErrorInfo": "contextWindowExceeded"}), ("interrupted", QUOTA), ("completed", QUOTA),
])
def test_no_replay_for_unrelated_or_nonterminal_errors(session, status, error):
    session.start()
    session.server(_encode({"method": "error", "params": {
        "threadId": THREAD, "turnId": "failed", "willRetry": True, "error": QUOTA,
    }}))
    session.finish(status=status, error=error)
    session.recover_idle()
    assert not session.waiting and len(session.outgoing()) == 1


@pytest.mark.parametrize("goal,latest,expected", [
    (False, "failed", True), (False, "newer", False), (True, "newer", True), (True, "different-goal", False),
])
def test_legacy_reconnect_scoped_to_opted_in_current_task(session, goal, latest, expected):
    arm_handoff(session.root, {THREAD: {"turn": "failed", "goal": 10 if goal else None}}, "red")
    session.last["id"] = latest
    if goal:
        session.goal = {"status": "usageLimited", "createdAt": 20 if latest == "different-goal" else 10}
    for i in (90, 91):
        session.client(_encode({"method": "thread/resume", "params": {"threadId": THREAD}, "id": i}))
        session.server(_encode({"id": i, "result": {"thread": {"id": THREAD}}}))
        session.recover_idle()
    calls = [p for m, p in session.calls if m == "thread/goal/set"]
    starts = [m for m in session.outgoing() if m["method"] == "turn/start"]
    assert len(calls) + len(starts) == int(expected)


def test_exhaustion_parser():
    assert not is_quota_exhausted({"message": "request rate limit exceeded"})
    assert not is_quota_exhausted({"error": QUOTA, "willRetry": True})
    assert is_quota_exhausted({"error": {"type": "usage_limit_reached"}})
    assert reset_at({"error": {"resetsAt": 1800000000000}}) == 1800000000


@pytest.mark.parametrize("native", [True, False], ids=["server-goal", "desktop-turn"])
def test_stdio_recovery_with_private_login_and_out_of_order_notifications(tmp_path, native):
    """Exercise real pipe multiplexing, including announcements before RPC replies."""
    import select
    import subprocess
    import time

    pool = tmp_path / "pool"
    secrets = _prepare_pool(pool)
    desktop = tmp_path / "desktop"
    desktop.mkdir()
    fake = tmp_path / "offline-server"
    fake.write_text(f"#!{sys.executable}\n" + r'''
import json, os, sys
from pathlib import Path
home = Path(os.environ['CODEX_HOME'])
profile = home.name
native = os.environ['TEST_NATIVE'] == 'yes'
thread = 'original-thread'
goal = {'status':'usageLimited', 'tokenBudget':20, 'tokensUsed':9} if native else None
def send(**kw):
    print(json.dumps(kw),flush=True)
def notify(method, tid, state, error=None):
    send(method=method,params={'threadId':thread,'turn':{'id':tid,'status':state,'error':error}})
for raw in sys.stdin:
    msg=json.loads(raw)
    method=msg['method']
    params=msg.get('params',{})
    result={}
    if method=='initialize':
        result={'userAgent':'offline/1','codexHome':str(home)}
    elif method=='account/login/start':
        profile=params['chatgptAccountId'].split('-')[-1]
        result={'type':'chatgptAuthTokens'}
        with open('switched','a') as f: print(profile,file=f)
    elif method=='account/read':
        result={'account':{'type':'chatgpt','email':profile+'@example.test','planType':'pro'}}
    elif method=='account/rateLimits/read':
        result={'accountId':'account-'+profile,'ordinaryUsageAllowed':True,
          'rateLimits':{'primary':{'usedPercent':5,'windowDurationMins':10080}}}
    elif method=='thread/read':
        result={'thread':{'id':thread,'status':{'type':'idle'}}}
    elif method=='thread/turns/list':
        result={'data':[{'id':'failed','status':'failed'}]}
    elif method=='thread/goal/get':
        result={'goal':goal}
    elif method=='test/goal' or (method=='turn/start' and profile=='blue'):
        assert native == (method=='test/goal')
        notify('turn/started','failed','inProgress')
        if not native: result={'turn':{'id':'failed','status':'inProgress'}}
        notify('turn/completed','failed','failed',{'codexErrorInfo':'usageLimitExceeded','message':'limit'})
    elif method in ('thread/goal/set','turn/start'):
        assert profile=='red' and params['threadId']==thread
        if native:
            assert method=='thread/goal/set' and params=={'status':'active','threadId':thread,'origin':'automatic'}
            goal['status']='active'
            result={'goal':goal}
        else:
            assert method=='turn/start' and 'sensitive' not in str(params)
            result={'turn':{'id':'recovered','status':'inProgress'}}
        notify('turn/started','recovered','inProgress')
        notify('turn/completed','recovered','completed')
    if 'id' in msg:
        send(id=msg['id'],result=result)
''')
    fake.chmod(0o700)
    env = {"HOME": str(tmp_path), "PATH": str(tmp_path), "CODEX_HOME": str(desktop),
           "CODEX_REAL_BIN": str(fake), "CODEX_ACCOUNTS_ROOT": str(pool), "PYTHONDONTWRITEBYTECODE": "1",
           "TEST_NATIVE": "yes" if native else "no"}
    script = Path(router.__file__).with_name("codex_routed_bin.py")
    p = subprocess.Popen([sys.executable, "-B", str(script), "app-server"], env=env, cwd=tmp_path,
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
    received = []
    try:
        for data in [
            {"id": 1, "method": "initialize", "params": {}},
            {"id": 2, "method": "account/read"},
            {"method": "test/goal"} if native else {"id": 3, "method": "turn/start", "params": REQUEST},
        ]:
            p.stdin.write(_encode(data))
        deadline = time.monotonic() + 8
        while True:
            assert select.select([p.stdout], [], [], max(0, deadline - time.monotonic()))[0], received
            line = p.stdout.readline()
            assert line
            event = json.loads(line)
            received.append(event)
            if (event.get("params", {}).get("turn") or {}).get("status") == "completed":
                break
        p.stdin.close()
        assert p.wait(timeout=5) == 0
        assert (tmp_path / "switched").read_text().splitlines() == ["blue", "red"]
        assert not _reservations(pool)
        assert [e["id"] for e in received if "id" in e] == ([1, 2] if native else [1, 2, 3])
        visible = p.stdout.read() + p.stderr.read() + json.dumps(received).encode()
        assert not any(secret in visible for secret in secrets)
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()


def test_pause_goal_bypasses_admission_even_when_pool_empty(session, monkeypatch):
    session.start()
    request = {"id": 99, "method": "thread/goal/set", "params": {"threadId": THREAD, "status": "paused"}}
    monkeypatch.setattr(router, "pick_with_backup_auto_redeem", Mock(side_effect=AssertionError("must forward")))
    session.client(_encode(request))
    session.finish()
    session.recover_idle()
    assert session.outgoing()[-1] == request and not session.waiting


def test_new_request_supersedes_late_failure(session):
    session.start()
    session.start(tid="new", req=2)
    session.finish()
    session.finish(tid="new", status="completed", error=None)
    session.recover_idle()
    assert len(session.outgoing()) == 2 and not session.waiting


def test_latest_turn_advanced_elsewhere(session):
    session.start()
    session.finish()
    session.last = {"id": "later", "status": "completed"}
    session.recover_idle()
    assert len(session.outgoing()) == 1


def test_native_goal_account_stays_stable_until_started(session):
    session.start()
    session.goal = {"status": "usageLimited"}
    session.finish()
    session.recover_idle()
    assert session.goal_starts and session.alias == "red"
    session.client(_encode({"method": "account/read", "id": 4}))
    assert session.alias == "red"


@pytest.mark.parametrize("native", [False, True])
def test_queued_interrupt_during_private_login_wins(session, native):
    session.start()
    if native:
        session.goal = {"status": "usageLimited"}
    session.finish()
    session.client_ready = lambda: session.alias == "red"
    session.recover_idle()
    assert not _reservations(session.root)
    session.client(_encode({"method": "turn/interrupt", "id": 9, "params": {"threadId": THREAD}}))
    session.recover_idle()
    assert not session.waiting and not session.goal_starts
    assert not any(m == "thread/goal/set" for m, _ in session.calls)
    assert [m["method"] for m in session.outgoing()] == ["turn/start", "turn/interrupt"]


def test_goal_update_after_turn_completed(session):
    session.start()
    session.goal = {"status": "active"}
    session.finish()
    session.recover_idle()
    assert session.waiting[THREAD].recheck
    session.goal = {"status": "usageLimited"}
    session.waiting[THREAD].recheck = 0
    session.recover_idle()
    assert session.goal["status"] == "active" and session.alias == "red"


def test_conflicting_rotation_while_another_turn_is_busy_rechecks_later(session, monkeypatch):
    session.start()
    session.finish()
    # Simulate another successfully admitted task using the new account.
    session._login("red", session.root / "red", "account-red")
    session.turns["busy"] = router.reserve_for_alias(session.root, alias="red")
    with monkeypatch.context() as patch:
        patch.setattr(router, "pick_with_backup_auto_redeem", lambda *a, **kw: (None, [], None, None))
        session.recover_idle()
        assert session.waiting[THREAD].wait_for_idle
    session.finish(thread="other", tid="busy", status="completed", error=None)
    session.recover_idle()
    assert not session.waiting and session.alias == "red" and len(session.outgoing()) == 2


def test_new_goal_failure_before_resume_response_keeps_attempt(session, monkeypatch):
    session.start()
    session.goal = {"status": "usageLimited"}
    session.finish()
    rpc = session._private_rpc

    def immediate(method, params):
        result = rpc(method, params)
        if method == "thread/goal/set":
            session.server(_encode({"method": "turn/started", "params": {
                "threadId": THREAD, "turn": {"id": "failed-again"}}}))
            session.finish(tid="failed-again")
        return result

    monkeypatch.setattr(session, "_private_rpc", immediate)
    session.recover_idle()
    assert session.waiting[THREAD].tried == {"red", "blue"}
    assert session.waiting[THREAD].failed_turn == "failed-again"
    assert not _reservations(session.root)
