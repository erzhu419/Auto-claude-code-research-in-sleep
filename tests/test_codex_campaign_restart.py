"""Offline desktop handshake against the real mux and an instrumented fake server."""

from __future__ import annotations

from collections import Counter
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from tests.test_codex_thread_mux import BLUE, RED, FAKE_SERVER, RELAY, _prepare_pool

import codex_account_router as router
import codex_campaign_wake as wake_module
import codex_thread_routes as routes
import relay_campaign as campaign


THIRD = "019d0000-0000-7000-8000-000000000003"
THREADS = (BLUE, RED, THIRD)


def _fake_server():
    setup = r'''
cases = json.loads((root / "cases.json").read_text())
goals = {}
for tid, case in cases.items():
    if case["scenario"] in ("different-goal", "paused"):
        paused = case["scenario"] == "paused"
        goals[tid] = {"threadId": tid, "status": "paused" if paused else "complete",
                      "objective": case["objective"] if paused else "a different user objective",
                      "createdAt": 100, "updatedAt": 101, "tokensUsed": 0, "timeUsedSeconds": 0}

def latest(tid):
    case = cases[tid]
    scenario = case["scenario"]
    newer = scenario == "new-input"
    return {"id": "019d1000-0000-7000-8000-000000000099" if newer else case["anchor"],
            "status": "interrupted" if scenario == "interrupted" else "completed",
            "items": [{"id": "user-1", "type": "userMessage",
                       "content": [{"type": "text", "text": "new request" if newer else "fixture"}]}]}
'''
    methods = r'''
        result["thread"]["cwd"] = cases[thread]["cwd"]
        record(method, thread=thread)
    elif method == "thread/turns/list":
        record(method, thread=thread)
        result = {"data": [turns.get(thread) or latest(thread)], "nextCursor": None}
    elif method == "thread/goal/get":
        record(method, thread=thread)
        result = {"goal": goals.get(thread)}
    elif method == "thread/goal/set":
        assert initialized and thread in loaded
        record(method, thread=thread, matches=p.get("objective") == cases[thread]["objective"],
               automatic=p.get("origin") == "automatic")
        goal = goals[thread] = {
            "threadId": thread, "status": p.get("status", "active"),
            "objective": p.get("objective"), "createdAt": 123, "updatedAt": 123,
            "tokensUsed": 0, "timeUsedSeconds": 0,
        }
        send(id=req["id"], result={"goal": goal})
        turn = turns[thread] = {"id": "native-" + thread, "status": "inProgress", "items": []}
        record("turn/started", thread=thread)
        send(method="turn/started", params={"threadId": thread, "turn": turn})
        continue
'''
    original = '    elif method == "thread/goal/get":\n        result = {"goal": None}'
    assert FAKE_SERVER.count(original) == 1
    # The WSL app-server serves requests immediately after its successful
    # initialize response, even if the client never sends "initialized".
    return (FAKE_SERVER.replace("initialized = False", "initialized = False\n" + setup)
            .replace('if method == "initialize":', 'if method == "initialize":\n        initialized = True')
            .replace(original, methods))


def _fixture_specs(home: Path):
    specs = []
    for i, thread in enumerate(THREADS, 1):
        root = home / f"worktree-{i}"
        name = f"loop-{i}"
        specs.append(dict(
            thread=thread, root=str(root), cwd=str(home if i < 3 else root),
            anchor=f"019d1000-0000-7000-8000-{i:012d}", loop_id=name,
            objective=f"Research objective {i}", criteria="Check frozen evidence", pivot="Test alternatives",
            authority="offline fixture", scope="isolated", wake_enabled=True,
            group="shared" if i < 3 else thread, max_rounds=12 if i < 3 else None,
            ledger=dict(loop_id=name, loop_type="code", current_round=i, status="active",
                        rounds=[{"round": n + 1} for n in range(i)], termination={"max_rounds": 8}),
        ))
    return specs


def _stage(home, specs, scenarios):
    """Mirror supplied metadata and ledger copies entirely inside a fresh HOME."""
    rows = []
    for i, original in enumerate(specs):
        row = dict(original)
        kind = row.get("kind", "code")
        assert kind in ("code", "paper")
        root = Path(row["root"]).resolve()
        if "ledger" in row:
            ledger = dict(row.pop("ledger"))
            # An original path in supplied metadata must never be a write target.
            mirror = home / f"worktree-{i + 1}"
            row["cwd"] = str(mirror if Path(row["cwd"]).resolve() == root else home)
            row["root"] = str(mirror)
            ledger["wsl_project_root"] = str(mirror)
            directory = mirror / "workflow"
            directory.mkdir(parents=True)
            (directory / f"loop_state_{kind}.json").write_text(json.dumps(ledger))
        elif home not in root.parents:
            raise ValueError("Supply a ledger copy or a worktree under the isolated HOME")
        rows.append(row)
    campaign.register(rows)
    cases = {}
    for row in rows:
        tid = row["thread"]
        state = campaign.for_thread(tid)
        scenario = scenarios.get(tid, "")
        cases[tid] = dict(anchor=state["anchor"], cwd=state["cwd"], objective=state["wake_prompt"],
                          scenario=scenario)
        if scenario == "suspended":
            campaign.suspend(tid, "interrupt")
    (home / "cases.json").write_text(json.dumps(cases))
    return rows


def run_fake_restart(tmp_path: Path, specs=None, *, scenarios=None, client="Codex Desktop", expected=None,
                     notify_initialized=False):
    """Exercise a synthetic desktop. Pass three register() specs with copied ledger dicts."""
    home = tmp_path.resolve()
    scenarios = scenarios or {}
    assert not any(home.iterdir()), "Use a fresh isolated directory"
    with patch.dict(os.environ, HOME=str(home)):
        assert home in campaign.directory().parents
        rows = _stage(home, specs or _fixture_specs(home), scenarios)
        states = [campaign.for_thread(row["thread"]) for row in rows]
    ids = [row["thread"] for row in rows]
    if expected is None:
        expected = [tid for tid in ids if tid not in scenarios]
    pool, desktop = home / "pool", home / "desktop"
    secrets = _prepare_pool(pool)
    # AUTO mode so per-thread campaign pins isolate onto separate backends.
    router.clear_manual_override(pool)
    cache_path = router.get_state_dir(pool) / "quota_cache.json"
    cache_doc = json.loads(cache_path.read_text())
    cache_doc["entries"]["blue"]["primary_resets_at"] -= 86400
    cache_path.write_text(json.dumps(cache_doc))
    routes.pin(pool, ids[0], "blue")
    routes.pin(pool, ids[1], "red")
    desktop.mkdir()
    fake = home / "codex"
    fake.write_text(f"#!{sys.executable}\n" + _fake_server())
    fake.chmod(0o700)
    env = dict(HOME=str(home), PATH=str(home), CODEX_HOME=str(desktop),
               CODEX_ACCOUNTS_ROOT=str(pool), CODEX_REAL_BIN=str(fake),
               PYTHONDONTWRITEBYTECODE="1", FAIL_RED="")
    err_path = home / "stderr"
    with err_path.open("wb") as err:
        proc = subprocess.Popen(
            [sys.executable, str(RELAY / "codex_routed_bin.py"), "app-server", "--analytics-default-enabled"],
            cwd=home, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err, bufsize=0,
        )
    frames = []

    def send(**msg):
        proc.stdin.write(json.dumps(msg).encode() + b"\n")

    def events():
        log = home / "events.jsonl"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def until(condition, timeout=10):
        deadline = time.monotonic() + timeout
        while not condition():
            left = deadline - time.monotonic()
            assert left > 0, [e["event"] for e in events()]
            if select.select([proc.stdout], [], [], min(0.05, left))[0]:
                raw = proc.stdout.readline()
                assert raw, "Desktop RPC ended early"
                frames.append(json.loads(raw))

    def response(req):
        until(lambda: any(msg.get("id") == req for msg in frames))
        return next(msg["result"] for msg in frames if msg.get("id") == req)

    try:
        init_id = 1 if notify_initialized else "__codex_initialize__"
        send(id=init_id, method="initialize", params={"clientInfo": {
            "name": client, "title": "Codex Desktop", "version": "26.1209.2770.0"}})
        assert response(init_id)["codexHome"] == str(desktop)
        assert not events()
        if notify_initialized:
            send(method="initialized")
        # No UI thread selection, resume, Goal or turn request is sent by this client.
        until(lambda: set(expected) <= {
            msg["params"]["threadId"] for msg in frames if msg.get("method") == "turn/started"
        })
        for request_id in (2, 3):
            send(id=request_id, method="thread/loaded/list", params={})
            response(request_id)
        send(id=4, method="shutdown")
        response(4)
        proc.stdin.close()
        assert proc.wait(timeout=10) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        proc.stdin.close()
        frames.extend(json.loads(line) for line in proc.stdout)
        proc.stdout.close()
        visible = json.dumps(frames).encode()
        assert not any(s in visible or s in err_path.read_bytes() for s in secrets)
    assert [m["id"] for m in frames if "id" in m] == [init_id, 2, 3, 4]
    log = events()
    assert not any(e["event"] == "start" for e in log), "Unexpected direct turn/start"
    for name in ("thread/goal/set", "turn/started"):
        assert Counter(e["thread"] for e in log if e["event"] == name) == Counter(expected)
    assert all(e["matches"] and e["automatic"] for e in log if e["event"] == "thread/goal/set")
    assert Counter(m["params"]["threadId"] for m in frames if m.get("method") == "turn/started") == Counter(expected)
    return states, log


@pytest.mark.parametrize("notify", [False, True])
def test_desktop_starts_three_independent_campaigns_after_initialize_reply(tmp_path, notify):
    states, events = run_fake_restart(tmp_path, notify_initialized=notify)
    assert [s["remaining"] for s in states] == [9, 9, None]
    starts = [e for e in events if e["event"] == "turn/started"]
    assert len({e["pid"] for e in starts}) == 3
    assert {e["thread"]: e["alias"] for e in starts} == {BLUE: "blue", RED: "red", THIRD: "blue"}
    assert {e["home"] for e in starts} == {str(tmp_path / "desktop")}


@pytest.mark.parametrize("scenario", ["different-goal", "new-input", "interrupted", "suspended"])
def test_desktop_preserves_other_goals_and_user_actions(tmp_path, scenario):
    _, events = run_fake_restart(tmp_path, scenarios={BLUE: scenario})
    methods = {event["event"] for event in events if event.get("thread") == BLUE}
    if scenario == "different-goal":
        assert "thread/goal/get" in methods
    elif scenario != "suspended":
        assert "thread/turns/list" in methods


def test_same_goal_paused_and_wake_not_authorized_stay_idle(tmp_path):
    specs = _fixture_specs(tmp_path)
    specs[1].pop("wake_enabled")
    _, events = run_fake_restart(tmp_path, specs, scenarios={BLUE: "paused"}, expected=[THIRD])
    assert any(e["event"] == "thread/goal/get" and e["thread"] == BLUE for e in events)
    assert not any(e["thread"] == RED for e in events)
    assert {e["thread"] for e in events if e["event"] == "thread/resume"} == {THIRD}


def test_campaign_wake_144_hours_of_native_turns_restarts_and_pauses(tmp_path, monkeypatch):
    """Six synthetic days, one real temporary registry, no backend or sleeping."""
    monkeypatch.setenv("HOME", str(tmp_path))
    assert tmp_path in campaign.directory().parents
    _stage(tmp_path, _fixture_specs(tmp_path)[:1], {})
    row = campaign.for_thread(BLUE)
    now = 0
    clock = SimpleNamespace(monotonic=lambda: now, time=lambda: 1_800_000_000 + now)
    monkeypatch.setattr(wake_module, "time", clock)
    server = Mock()
    server.busy.return_value = False
    server.loaded.return_value = True
    server._latest.return_value = {"id": row["anchor"], "status": "completed"}
    mux = SimpleNamespace(primary=server, owners={BLUE: server}, workers={}, status={},
                          client_ready=lambda: False, moves={}, parents={}, approvals={}, resumes={},
                          client=Mock(), initialize={"clientInfo": {"name": "Codex Desktop"}})
    goal = {}
    writes = []

    def rpc(method, params):
        if method == "thread/read":
            return {"thread": {"id": BLUE, "cwd": row["cwd"], "status": {"type": "idle"}}}
        if method == "thread/goal/get":
            return {"goal": goal.copy() or None}
        writes.append((method, params))
        goal.update(params, status="active")
        return {"goal": goal.copy()}

    server._private_rpc.side_effect = rpc

    def reconnect():
        instance = wake_module.CampaignWake(mux)
        instance.initialized()
        return instance

    def advance(seconds):
        nonlocal now
        now += seconds
        wake.tick()

    def check_single_resume():
        previous = mux.client.call_count
        advance(15)
        assert mux.client.call_count == previous + 1
        req = json.loads(mux.client.call_args.args[0])
        assert req["method"] == "thread/resume"
        assert req["params"] == {"threadId": BLUE, "excludeTurns": True}
        advance(90)  # No duplicate while the first resume is still in flight.
        assert mux.client.call_count == previous + 1
        assert wake.consume({"id": req["id"], "result": {"thread": {"id": BLUE}}})

    wake = reconnect()
    try:
        advance(3)
        assert len(writes) == 1
        for day in range(6):
            for phase in range(4):
                turn = {"id": f"native-{day}-{phase}", "status": "inProgress"}
                server._latest.return_value = turn
                server.busy.return_value = True
                wake.observe("turn/started", BLUE, {"turn": turn})
                assert campaign.wake_status(BLUE)["running"] == turn["id"]
                before = (len(writes), mux.client.call_count)
                deadline = (day * 4 + phase + 1) * 6 * 3600
                for _ in range(20):
                    advance(900)  # Sample every 15 min during uninterrupted work.
                advance(deadline - now)
                assert (len(writes), mux.client.call_count) == before
                turn["status"] = "completed"
                server.busy.return_value = False
                if phase == 0:
                    # Desktop exited after persistence but before turn/completed.
                    wake.close()
                    wake = reconnect()
                    check_single_resume()
                else:
                    wake.observe("turn/completed", BLUE, {"turn": turn})
                assert campaign.wake_status(BLUE)["anchor"] == turn["id"]
                if phase == 1:
                    # A local milestone closed the Goal prematurely.
                    goal.update(status="complete", tokensUsed=100 + day, tokenBudget=10000)
                    advance(15)
                    assert len(writes) == before[0] + 1 and goal["status"] == "active"
                    assert goal["tokensUsed"] == 100 + day
                elif phase == 2:
                    # Normal native continuation arrives before the idle check.
                    advance(5)
                    assert (len(writes), mux.client.call_count) == before
                elif phase == 3 and day < 5:
                    # An active Goal became idle without starting its next turn.
                    check_single_resume()

        assert now == 144 * 3600
        assert mux.client.call_count == 11 and len(writes) == 7
        for i, (method, params) in enumerate(writes):
            assert method == "thread/goal/set"
            assert params == {"threadId": BLUE, "origin": "automatic",
                              "objective": row["wake_prompt"], **({"status": "active"} if i else {})}
        assert campaign.for_thread(BLUE)["remaining"] == row["remaining"]
        goal["status"] = "paused"
        advance(60)
        assert campaign.wake_status(BLUE)["event"] == "respect_existing_goal"
        wake.client("turn/interrupt", BLUE, 123)
        wake.close()
        wake = reconnect()
        goal.clear()
        advance(3600)
        assert campaign.for_thread(BLUE)["state"] == "suspended"
        assert mux.client.call_count == 11 and len(writes) == 7
    finally:
        wake.close()
