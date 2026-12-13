"""Offline desktop protocol checks using the real router and a disposable JSONL child."""

from __future__ import annotations

import base64
import json
from pathlib import Path
import select
import subprocess
import sys
import time

import pytest

RELAY = Path(__file__).resolve().parents[1] / "mcp-servers" / "web-md-relay"
if str(RELAY) not in sys.path:
    sys.path.insert(0, str(RELAY))

import codex_account_router as router  # noqa: E402


# The test client explicitly signals completion, so it can inspect reservations while
# a turn is in flight. The child records only the account used for each actual turn.
FAKE_SERVER = r"""
import json, os, sys
from pathlib import Path

assert "app-server" in sys.argv
home = Path(os.environ["CODEX_HOME"])
pool = Path(os.environ["CODEX_ACCOUNTS_ROOT"])
alias = home.name
turn = None

def send(**msg):
    print(json.dumps(msg), flush=True)

for line in sys.stdin:
    request = json.loads(line)
    method = request["method"]
    params = request.get("params") or {}
    result = {}
    if method == "initialize":
        result = {"userAgent": "offline/1", "codexHome": str(home)}
    elif method == "account/login/start":
        assert params["type"] == "chatgptAuthTokens"
        target = params["chatgptAccountId"].removeprefix("account-")
        assert target in ("red", "blue")
        expected = json.loads((pool / target / "auth.json").read_text())["tokens"]
        assert params["accessToken"] == expected["access_token"]
        if target == os.environ.get("REJECT_ACCOUNT"):
            # Simulate a backend reflecting a sensitive value in a private error.
            send(id=request["id"], error={"code": -32000, "message": params["accessToken"]})
            continue
        alias = target
        send(method="account/updated", params={"authMode": "chatgptAuthTokens", "planType": "pro"})
        result = {"type": "chatgptAuthTokens"}
    elif method == "account/read":
        result = {"account": {"type": "chatgpt", "email": alias + "@example.test",
                              "planType": "pro"}, "requiresOpenaiAuth": True}
    elif method == "account/rateLimits/read":
        account = "blue" if alias == os.environ.get("STALE_ACCOUNT") else alias
        result = {"accountId": "account-" + account, "ordinaryUsageAllowed": True,
                  "rateLimits": {"primary": {"usedPercent": 2, "windowDurationMins": 10080}}}
    elif method == "turn/start":
        assert params["threadId"] == "existing-thread" and params["input"][0]["text"] == "hello"
        with open("turns.txt", "a") as log:
            print(alias, file=log)
        turn = {"id": "turn-" + str(request["id"]), "status": "inProgress", "items": []}
        result = {"turn": turn}
    elif method == "test/complete":
        turn["status"] = "completed"
        send(method="turn/completed", params={"threadId": "existing-thread", "turn": turn})
        turn = None
    if "id" in request:
        send(id=request["id"], result=result)
    if method == "shutdown":
        break
"""


def _jwt(claims):
    def encode(value):
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    return encode({"alg": "none"}) + "." + encode(claims) + ".synthetic-signature"


def _prepare_pool(pool: Path) -> list[bytes]:
    now = time.time()
    entries = {}
    secrets = []
    for alias in ("red", "blue"):
        home = pool / alias
        home.mkdir(parents=True)
        account_id = "account-" + alias
        email = alias + "@example.test"
        claims = {
            "exp": int(now + 86400),
            "email": email,
            "https://api.openai.com/auth": {"chatgpt_account_id": account_id, "chatgpt_plan_type": "pro"},
        }
        tokens = {
            "account_id": account_id,
            "access_token": _jwt({**claims, "purpose": "access"}),
            "id_token": _jwt(claims),
            "refresh_token": "synthetic-refresh-" + alias,
        }
        secrets.extend(v.encode() for k, v in tokens.items() if k.endswith("_token"))
        (home / "auth.json").write_text(json.dumps({"auth_mode": "chatgpt", "tokens": tokens}))
        entries[alias] = router.AccountSnapshot(
            alias=alias, codex_home=str(home), email=email, account_id=account_id, plan_type="pro",
            ordinary_usage_allowed=True, primary_used_pct=2.0, primary_window_mins=10080,
            primary_resets_at=int(now + 5 * 86400), fetched_at=now,
        ).to_dict()
    router.set_manual_override("blue", accounts_root=pool)
    (router.get_state_dir(pool) / "quota_cache.json").write_text(
        json.dumps({"entries": entries, "generations": {}})
    )
    return secrets


def _reservations(pool: Path) -> list[str]:
    path = router.get_state_dir(pool) / "reservations.json"
    return [r["alias"] for r in json.loads(path.read_text()).values()] if path.exists() else []


@pytest.mark.parametrize(
    "scenario,args",
    [("switch", ["--listen", "stdio://"]), ("reject", ["--stdio"]), ("disconnect", []),
     ("stale", ["--analytics-default-enabled"])],
)
def test_desktop_account_follows_tui_at_turn_boundaries(tmp_path: Path, scenario, args):
    pool = tmp_path / "pool"
    secrets = _prepare_pool(pool)
    desktop = tmp_path / "desktop"
    desktop.mkdir()
    auth = desktop / "auth.json"
    auth.write_text('{"original": true}')
    fake = tmp_path / "codex"
    fake.write_text(f"#!{sys.executable}\n" + FAKE_SERVER)
    fake.chmod(0o700)
    # No inherited credentials, real executables on PATH, or production homes.
    env = {
        "HOME": str(tmp_path), "PATH": str(tmp_path), "CODEX_HOME": str(desktop),
        "CODEX_ACCOUNTS_ROOT": str(pool), "CODEX_REAL_BIN": str(fake),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    if scenario == "reject":
        env["REJECT_ACCOUNT"] = "red"
    if scenario == "stale":
        env["STALE_ACCOUNT"] = "red"
    visible = bytearray()
    stderr = tmp_path / "stderr"
    with stderr.open("wb") as err:
        child = subprocess.Popen(
            [sys.executable, str(RELAY / "codex_routed_bin.py"), "app-server", *args],
            cwd=tmp_path, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err, bufsize=0,
        )

    def send(method, params=None, request_id=None):
        msg = {"method": method, "params": params or {}}
        if request_id is not None:
            msg["id"] = request_id
        child.stdin.write(json.dumps(msg).encode() + b"\n")

    def receive(*, request_id=None, method=None):
        deadline = time.monotonic() + 10
        while True:
            left = max(0, deadline - time.monotonic())
            assert select.select([child.stdout], [], [], left)[0], "no desktop RPC response"
            line = child.stdout.readline()
            assert line, "desktop RPC ended early"
            visible.extend(line)
            msg = json.loads(line)
            if "id" in msg:
                assert msg["id"] == request_id, "private response leaked to desktop"
                return msg
            if method and msg.get("method") == method:
                return msg

    turn = {"threadId": "existing-thread", "input": [{"type": "text", "text": "hello"}]}
    try:
        send("initialize", {"clientInfo": {"name": "desktop", "version": "1"}}, 1)
        assert receive(request_id=1)["result"]["codexHome"] == str(desktop)
        send("initialized")
        send("account/read", {"refreshToken": False}, 2)
        assert receive(request_id=2)["result"]["account"]["email"] == "blue@example.test"
        assert _reservations(pool) == []
        send("turn/start", turn, 3)
        started = receive(request_id=3)["result"]["turn"]
        assert started["status"] == "inProgress"
        assert _reservations(pool) == ["blue"]
        if scenario != "disconnect":
            router.set_manual_override("red", accounts_root=pool)
            # A second client cannot reauthenticate the first turn in flight.
            send("turn/start", turn, 8)
            assert "error" in receive(request_id=8)
            assert _reservations(pool) == ["blue"]
            send("test/complete", request_id=6)
            assert receive(method="turn/completed")["params"]["turn"]["id"] == started["id"]
            receive(request_id=6)
            assert _reservations(pool) == []
            send("turn/start", turn, 4)
            reply = receive(request_id=4)
            if scenario in ("reject", "stale"):
                assert "error" in reply
            else:
                assert reply["result"]["turn"]["status"] == "inProgress"
                assert _reservations(pool) == ["red"]
                send("test/complete")
                receive(method="turn/completed")
            send("shutdown", request_id=5)
            receive(request_id=5)
        child.stdin.close()
        assert child.wait(timeout=10) == 0
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)
        child.stdin.close()
        visible.extend(child.stdout.read())
        child.stdout.close()
        visible.extend(stderr.read_bytes())
        assert not any(secret in visible for secret in secrets)
    assert _reservations(pool) == []
    expected = ["blue", "red"] if scenario == "switch" else ["blue"]
    assert (tmp_path / "turns.txt").read_text().splitlines() == expected
    assert auth.read_text() == '{"original": true}'


def test_desktop_out_of_order_completion_goal_and_refresh(tmp_path, monkeypatch):
    import io
    from codex_app_server_router import DesktopSession

    pool = tmp_path / "pool"
    secrets = _prepare_pool(pool)
    parent, child = io.BytesIO(), io.BytesIO()
    session = DesktopSession(pool, child, io.BytesIO(), parent)
    session.alias, session.home = "blue", pool / "blue"
    session.account_id = "account-blue"
    session.pending[3] = ("thread", router.reserve_for_alias(pool, alias="blue"))
    event = {"threadId": "thread", "turn": {"id": "turn"}}
    session.server(json.dumps({"method": "turn/completed", "params": event}).encode())
    session.server(json.dumps({"id": 3, "result": event}).encode())
    assert _reservations(pool) == []
    session.server(json.dumps({"method": "turn/started", "params": event}).encode())
    assert _reservations(pool) == ["blue"]
    session.server(json.dumps({"method": "turn/completed", "params": event}).encode())
    assert _reservations(pool) == []

    def refresh(home, requests, **kw):
        assert home == pool / "blue"
        assert requests == [("account/read", {"refreshToken": True})]
        return {2: {"result": {"account": {"type": "chatgpt"}}}}, ""

    monkeypatch.setattr(router, "_app_server_rpc", refresh)
    for alias in ["blue", "red"]:
        child.seek(0)
        child.truncate()
        session.server(json.dumps({
            "method": "account/chatgptAuthTokens/refresh", "id": 99,
            "params": {"previousAccountId": "account-" + alias},
        }).encode())
        response = json.loads(child.getvalue())
        assert response["id"] == 99
        if alias == "blue":
            assert response["result"]["chatgptAccountId"] == "account-blue"
            assert "refreshToken" not in response["result"]
        else:
            assert "error" in response and "result" not in response
    assert not any(secret in parent.getvalue() for secret in secrets)


def test_manual_choice_precedes_stale_job_pins_and_inherited_mcp_bin(tmp_path, monkeypatch):
    import codex_routed_bin as routed
    import codex_wsl_bridge as bridge

    pool = tmp_path / "pool"
    _prepare_pool(pool)
    monkeypatch.delenv("CODEX_ROUTER_DISABLED", raising=False)
    monkeypatch.setenv("CODEX_ROUTER_ACCOUNT", "red")
    monkeypatch.setattr(router, "_app_server_rpc",
                        lambda *a, **kw: pytest.fail("no consumption/probe expected"))
    for args in (["exec", "hello"], [], ["debug", "app-server", "send-message-v2", "hello"],
                 ["app-server", "--listen", "unix://"], ["remote-control"]):
        action, alias, home, _, rid, parsed = routed.resolve_routing_target(args, accounts_root=pool)
        assert (action, alias, home) == ("routed", "blue", str(pool / "blue"))
        assert bool(rid) == (parsed.kind != "service")
        router.release_reservation(pool, rid)
    assert _reservations(pool) == []
    env = bridge.build_upstream_env(base_env={"CODEX_BIN": "codex-real"}, accounts_root=pool)
    assert env["CODEX_BIN"] == str(RELAY / "codex_routed_bin.py")
    monkeypatch.setenv("CODEX_ACCOUNTS_ROOT", str(pool))
    monkeypatch.setenv("CODEX_BIN", "codex-real")
    monkeypatch.setattr(bridge, "run_bridge", lambda *, env: 0 if env["CODEX_BIN"] == str(bridge.ROUTED_BIN) else 3)
    assert routed.main(["mcp-server"]) == 0
    router.clear_manual_override(pool)
    assert routed.resolve_routing_target(["exec", "hello"], accounts_root=pool, reserve=False)[1] == "red"


@pytest.mark.parametrize("legacy_cli", [False, True], ids=["gemini-bridge", "claude-mcp-server"])
def test_mcp_call_uses_selected_account(tmp_path, legacy_cli):
    pool = tmp_path / "pool"
    _prepare_pool(pool)
    binary = tmp_path / "fake-codex"
    binary.write_text(f"#!{sys.executable}\n" + r"""
import json, os, sys
from pathlib import Path
assert "exec" in sys.argv
alias = Path(os.environ["CODEX_HOME"]).name
print(json.dumps({"type": "thread.started", "thread_id": "fake-thread"}))
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": alias}}))
print(json.dumps({"type": "turn.completed", "usage": {}}))
""")
    binary.chmod(0o700)
    env = {
        "HOME": str(tmp_path), "PATH": str(Path(sys.executable).parent),
        "CODEX_BIN": str(binary), "CODEX_REAL_BIN": str(binary),
        "CODEX_ACCOUNTS_ROOT": str(pool), "PYTHONDONTWRITEBYTECODE": "1",
    }
    entry = ([str(RELAY / "codex_routed_bin.py"), "mcp-server"] if legacy_cli
             else [str(RELAY / "codex_wsl_bridge.py")])
    cmd = [sys.executable, *entry]
    request = {"jsonrpc": "2.0", "method": "tools/call", "id": 7, "params": {
        "name": "codex", "arguments": {"prompt": "fake", "cwd": str(tmp_path)}}}
    with subprocess.Popen(cmd, cwd=tmp_path, env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, bufsize=0) as proc:
        try:
            proc.stdin.write(json.dumps(request).encode() + b"\n")
            deadline = time.monotonic() + 8
            while True:
                assert select.select([proc.stdout], [], [], max(0, deadline - time.monotonic()))[0]
                response = json.loads(proc.stdout.readline())
                if response.get("id") == 7:
                    break
            assert "result" in response, response
            assert response["result"]["structuredContent"]["content"] == "blue"
        finally:
            proc.stdin.close()
            proc.wait(timeout=5)
    assert router.lookup_thread_account("fake-thread", accounts_root=pool)["alias"] == "blue"
    assert _reservations(pool) == []
