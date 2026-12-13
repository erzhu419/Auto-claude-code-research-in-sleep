"""Offline stdio integration for per-thread routing in one desktop connection."""

from __future__ import annotations

import json
from pathlib import Path
import select
import subprocess
import sys
import time

import pytest

from tests.test_codex_app_server_routing import RELAY, _prepare_pool, _reservations

import codex_account_router as router
import codex_thread_routes as routes


BLUE = "019d0000-0000-7000-8000-000000000001"
RED = "019d0000-0000-7000-8000-000000000002"
APPROVAL = "item/commandExecution/requestApproval"

# Each process owns its loaded threads, one temporary login and one approval
# with the same local ID. No file in this fixture contains a real credential.
FAKE_SERVER = r"""
import json, os, sys
from pathlib import Path

assert "app-server" in sys.argv
root = Path(os.environ["HOME"])
home = Path(os.environ["CODEX_HOME"])
pool = Path(os.environ["CODEX_ACCOUNTS_ROOT"])
assert home in (root / "desktop", pool / "blue", pool / "red")
alias = home.name
failure = os.environ["FAIL_RED"]
initialized = False
loaded = set()
turns = {}
pending = None

def send(**msg):
    print(json.dumps(msg), flush=True)

def record(event, **data):
    with (root / "events.jsonl").open("a") as log:
        log.write(json.dumps(dict(event=event, pid=os.getpid(), home=str(home), alias=alias, **data)) + "\n")

for line in sys.stdin:
    req = json.loads(line)
    method = req.get("method")
    p = req.get("params") or {}
    thread = p.get("threadId")
    result = {}
    if not method:
        assert pending and req["id"] == 7
        send(method="item/completed", params={
            "threadId": pending, "turnId": turns[pending]["id"],
            "item": {"type": "commandExecution", "id": "item-" + pending,
                     "status": "completed", "aggregatedOutput": req["result"]["decision"]}})
        pending = None
        continue
    if method == "initialize":
        result = {"userAgent": "offline/1", "codexHome": str(home)}
    elif method == "initialized":
        initialized = True
    elif method == "account/login/start":
        assert p["type"] == "chatgptAuthTokens"
        target = p["chatgptAccountId"].removeprefix("account-")
        assert target in ("red", "blue")
        tokens = json.loads((pool / target / "auth.json").read_text())["tokens"]
        assert p["accessToken"] == tokens["access_token"]
        if target == "red" and failure == "reject":
            record("reject")
            send(id=req["id"], error={"code": -32000, "message": p["accessToken"]})
            continue
        alias = target
        send(method="account/updated", params={"authMode": "chatgptAuthTokens",
                                               "planType": "pro", "source": alias})
        result = {"type": "chatgptAuthTokens"}
    elif method == "account/read":
        result = {"account": {"type": "chatgpt", "email": alias + "@example.test",
                              "planType": "pro"}, "requiresOpenaiAuth": True}
    elif method == "account/rateLimits/read":
        account = alias
        if alias == "red" and failure == "stale" and home == root / "desktop":
            record("stale")
            account = "blue"
        result = {"accountId": "account-" + account, "ordinaryUsageAllowed": True,
                  "rateLimits": {"primary": {"usedPercent": 2, "windowDurationMins": 10080}}}
    elif method == "thread/loaded/list":
        result = {"data": sorted(loaded), "nextCursor": None}
    elif method in ("thread/resume", "thread/read"):
        if method == "thread/resume":
            assert initialized
            loaded.add(thread)
        active = thread in turns
        result = {"thread": {"id": thread, "status": {"type": "active" if active else "idle"},
                             "turns": [turns[thread]] if active else []}}
    elif method == "thread/goal/get":
        result = {"goal": None}
    elif method == "turn/start":
        record("start", thread=thread)
        assert thread in loaded and pending is None
        turn = turns[thread] = {"id": "turn-" + thread, "status": "inProgress", "items": []}
        send(id=req["id"], result={"turn": turn})
        send(method="turn/started", params={"threadId": thread, "turn": turn})
        pending = thread
        send(id=7, method="item/commandExecution/requestApproval",
             params={"threadId": thread, "turnId": turn["id"], "itemId": "item-" + thread})
        continue
    elif method == "turn/interrupt":
        turn = turns.pop(thread)
        assert turn["id"] == p["turnId"]
        turn["status"] = "interrupted"
        send(method="turn/completed", params={"threadId": thread, "turn": turn})
    if "id" in req:
        send(id=req["id"], result=result)
    if method == "shutdown":
        break
"""


@pytest.mark.parametrize("failure", ["", "reject", "stale"], ids=["parallel", "reject", "stale"])
def test_desktop_pinned_thread_isolation(tmp_path: Path, failure: str):
    pool = tmp_path / "pool"
    secrets = _prepare_pool(pool)
    # AUTO mode: per-thread pins isolate RED while AUTO naturally picks blue for primary.
    router.clear_manual_override(pool)
    cache_path = router.get_state_dir(pool) / "quota_cache.json"
    cache_doc = json.loads(cache_path.read_text())
    cache_doc["entries"]["blue"]["primary_resets_at"] -= 86400
    cache_path.write_text(json.dumps(cache_doc))
    routes.pin(pool, RED, "red")
    desktop = tmp_path / "desktop"
    desktop.mkdir()
    auth = desktop / "auth.json"
    auth.write_text('{"original": true}')
    fake = tmp_path / "codex"
    fake.write_text(f"#!{sys.executable}\n" + FAKE_SERVER)
    fake.chmod(0o700)
    env = {
        "HOME": str(tmp_path), "PATH": str(tmp_path), "CODEX_HOME": str(desktop),
        "CODEX_ACCOUNTS_ROOT": str(pool), "CODEX_REAL_BIN": str(fake),
        "PYTHONDONTWRITEBYTECODE": "1", "FAIL_RED": failure,
    }
    stderr = tmp_path / "stderr"
    with stderr.open("wb") as err:
        child = subprocess.Popen(
            [sys.executable, str(RELAY / "codex_routed_bin.py"), "app-server", "--analytics-default-enabled"],
            cwd=tmp_path, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err, bufsize=0,
        )
    inbox = []
    visible = bytearray()

    def send(**msg):
        child.stdin.write(json.dumps(msg).encode() + b"\n")

    def receive(request_id=None, *, method=None, thread=None):
        # Preserve unrelated events and responses from the other child.
        deadline = time.monotonic() + 10
        while True:
            for i, msg in enumerate(inbox):
                if msg.get("method") != method:
                    continue
                if method and msg["params"].get("threadId") == thread:
                    return inbox.pop(i)
                if not method and msg.get("id") == request_id:
                    return inbox.pop(i)
            left = deadline - time.monotonic()
            assert left > 0 and select.select([child.stdout], [], [], left)[0], (request_id, method)
            line = child.stdout.readline()
            assert line, "desktop RPC ended early"
            visible.extend(line)
            inbox.append(json.loads(line))

    def start(request_id, thread):
        send(id=request_id, method="turn/start",
             params={"threadId": thread, "input": [{"type": "text", "text": "hello"}]})

    try:
        send(id=1, method="initialize", params={"clientInfo": {"name": "desktop", "version": "1"}})
        assert receive(1)["result"]["codexHome"] == str(desktop)
        send(method="initialized")
        send(id=2, method="account/read", params={"refreshToken": False})
        assert receive(2)["result"]["account"]["email"] == "blue@example.test"
        send(id=3, method="thread/resume", params={"threadId": BLUE})
        assert receive(3)["result"]["thread"]["id"] == BLUE
        send(id=4, method="thread/resume", params={"threadId": RED})
        resumed = receive(4)
        if failure:
            # A rejected resume must not detach the pin and let a later start
            # silently go to the healthy primary.
            assert "error" in resumed
            start(12, RED)
            assert "error" in receive(12)
            start(11, BLUE)
        else:
            assert resumed["result"]["thread"]["id"] == RED
            send(id=5, method="thread/loaded/list", params={})
            assert sorted(receive(5)["result"]["data"]) == [BLUE, RED]
            start(11, BLUE)
            start(12, RED)

        threads = [BLUE] if failure else [BLUE, RED]
        approvals = {}
        for i, thread in enumerate(threads, 11):
            turn = receive(i)["result"]["turn"]
            assert turn["id"] == "turn-" + thread and turn["status"] == "inProgress"
            assert receive(method="turn/started", thread=thread)["params"]["turn"] == turn
            approvals[thread] = receive(method=APPROVAL, thread=thread)["id"]
        assert sorted(_reservations(pool)) == (["blue"] if failure else ["blue", "red"])
        assert len(set(approvals.values())) == len(threads)
        for i, thread in enumerate(threads, 15):
            send(id=i, method="thread/read", params={"threadId": thread, "includeTurns": True})
            assert receive(i)["result"]["thread"]["turns"][0]["id"] == "turn-" + thread
        decisions = {BLUE: "accept", RED: "acceptForSession"}
        for thread in reversed(threads):
            send(id=approvals[thread], result={"decision": decisions[thread]})
        for thread in threads:
            item = receive(method="item/completed", thread=thread)["params"]["item"]
            assert item["aggregatedOutput"] == decisions[thread]
        for i, thread in enumerate(reversed(threads), 21):
            send(id=i, method="turn/interrupt", params={"threadId": thread, "turnId": "turn-" + thread})
            assert "result" in receive(i)
            assert receive(method="turn/completed", thread=thread)["params"]["turn"]["status"] == "interrupted"
            assert _reservations(pool) == (["blue"] if thread == RED else [])
        send(id=30, method="shutdown")
        assert "result" in receive(30)
        child.stdin.close()
        assert child.wait(timeout=10) == 0
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)
        child.stdin.close()
        visible.extend(child.stdout.read())
        child.stdout.close()
        errors = stderr.read_bytes()
        assert not any(secret in visible or secret in errors for secret in secrets)

    frames = [json.loads(line) for line in visible.splitlines()]
    assert not any("id" in msg for msg in inbox), "unexpected private response or duplicate request"
    assert {m["params"]["source"] for m in frames if m.get("method") == "account/updated"} == {"blue"}
    events = [json.loads(line) for line in (tmp_path / "events.jsonl").read_text().splitlines()]
    if failure:
        assert any(e["event"] == failure for e in events)
    starts = [e for e in events if e["event"] == "start"]
    assert sorted((e["thread"], e["alias"]) for e in starts) == (
        [(BLUE, "blue")] if failure else [(BLUE, "blue"), (RED, "red")]
    )
    assert len({e["pid"] for e in starts}) == len(threads)
    assert {e["home"] for e in starts} == {str(desktop)}
    assert auth.read_text() == '{"original": true}'
    assert _reservations(pool) == []


def test_manual_override_beats_thread_pin_in_desktop_mux(tmp_path: Path):
    """When manual_override is active, a per-thread pin in thread_routes.json MUST yield."""
    pool = tmp_path / "pool"
    secrets = _prepare_pool(pool)  # Sets manual_override -> blue
    routes.pin(pool, RED, "red")
    desktop = tmp_path / "desktop"
    desktop.mkdir()
    (desktop / "auth.json").write_text('{"original": true}')
    fake = tmp_path / "codex"
    fake.write_text(f"#!{sys.executable}\n" + FAKE_SERVER)
    fake.chmod(0o700)
    env = {
        "HOME": str(tmp_path), "PATH": str(tmp_path), "CODEX_HOME": str(desktop),
        "CODEX_ACCOUNTS_ROOT": str(pool), "CODEX_REAL_BIN": str(fake),
        "PYTHONDONTWRITEBYTECODE": "1", "FAIL_RED": "",
    }
    stderr = tmp_path / "stderr"
    with stderr.open("wb") as err:
        child = subprocess.Popen(
            [sys.executable, str(RELAY / "codex_routed_bin.py"), "app-server", "--analytics-default-enabled"],
            cwd=tmp_path, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err, bufsize=0,
        )
    inbox = []

    def send(**msg):
        child.stdin.write(json.dumps(msg).encode() + b"\n")

    def receive(request_id=None, *, method=None, thread=None):
        deadline = time.monotonic() + 10
        while True:
            for i, msg in enumerate(inbox):
                if msg.get("method") != method:
                    continue
                if method and msg["params"].get("threadId") == thread:
                    return inbox.pop(i)
                if not method and msg.get("id") == request_id:
                    return inbox.pop(i)
            left = deadline - time.monotonic()
            assert left > 0 and select.select([child.stdout], [], [], left)[0], (request_id, method)
            line = child.stdout.readline()
            assert line, "desktop RPC ended early"
            inbox.append(json.loads(line))

    try:
        send(id=1, method="initialize", params={"clientInfo": {"name": "desktop", "version": "1"}})
        assert receive(1)["result"]["codexHome"] == str(desktop)
        send(method="initialized")
        send(id=2, method="thread/resume", params={"threadId": RED})
        assert receive(2)["result"]["thread"]["id"] == RED
        send(id=3, method="turn/start", params={"threadId": RED, "input": [{"type": "text", "text": "hi"}]})
        assert receive(3)["result"]["turn"]["status"] == "inProgress"
        assert _reservations(pool) == ["blue"]
        send(id=4, method="turn/interrupt", params={"threadId": RED, "turnId": "turn-" + RED})
        assert "result" in receive(4)
        assert receive(method="turn/completed", thread=RED)["params"]["turn"]["status"] == "interrupted"
        send(id=5, method="shutdown")
        assert "result" in receive(5)
        child.stdin.close()
        assert child.wait(timeout=10) == 0
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)
        child.stdin.close()
        child.stdout.close()
        assert not any(secret in stderr.read_bytes() for secret in secrets)

    events = [json.loads(line) for line in (tmp_path / "events.jsonl").read_text().splitlines()]
    starts = [e for e in events if e["event"] == "start"]
    assert [(e["thread"], e["alias"]) for e in starts] == [(RED, "blue")]
    assert _reservations(pool) == []

