"""Offline thread pin tests. Empty markers simulate discovery without credentials."""

from __future__ import annotations

import json
import stat
import sys
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from itertools import repeat
from pathlib import Path
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-servers" / "web-md-relay"))

import codex_account_router as router  # noqa: E402
import codex_thread_routes as routes  # noqa: E402


THREAD = "01234567-89ab-7cde-8123-456789abcd00"
OTHER = THREAD[:-1] + "1"


@pytest.fixture
def pool(tmp_path, monkeypatch):
    root = tmp_path / "isolated"
    monkeypatch.setenv("CODEX_ACCOUNTS_ROOT", str(root))
    for name in ("blue-1", "red.dev", "private@example.invalid"):
        home = root / name
        home.mkdir(parents=True)
        (home / "auth.json").touch()

    def unexpected(*args, **kwargs):
        pytest.fail("Thread pins must not probe profiles or read credentials")

    monkeypatch.setattr(router, "_app_server_rpc", unexpected)
    monkeypatch.setattr(router, "_decode_auth_email", unexpected)
    monkeypatch.setattr(router, "probe_account", unexpected)
    return root


def test_explicit_pin_rebind_and_unpin_are_independent_of_history(pool):
    state = router.get_state_dir(pool)
    assert routes.bindings(pool) == {}
    assert routes.lookup(pool, THREAD) is None
    assert not state.exists()
    state.mkdir()
    history = state / "thread_accounts.json"
    original = json.dumps({THREAD: {"alias": "red.dev"}})
    history.write_text(original)
    assert routes.lookup(pool, THREAD) is None
    routes.pin(pool, THREAD.upper(), "blue-1")
    assert routes.lookup(pool, THREAD) == "blue-1"
    assert routes.lookup(pool, OTHER) is None
    routes.pin(pool, OTHER, "blue-1")
    routes.pin(pool, THREAD, "red.dev")
    assert routes.bindings(pool) == {THREAD: "red.dev", OTHER: "blue-1"}
    assert routes.unpin(pool, THREAD.upper()) is True
    assert routes.unpin(pool, THREAD) is False
    assert routes.bindings(pool) == {OTHER: "blue-1"}
    assert history.read_text() == original
    assert not (state / "manual_override.json").exists()


@pytest.mark.parametrize("bad", [None, "", "*", THREAD[:8], THREAD.replace("-", ""), " " + THREAD,
                                 "{" + THREAD + "}", THREAD + "\n", "thread-name", "../" + THREAD])
def test_exact_uuid_only(pool, bad):
    routes.pin(pool, THREAD, "blue-1")
    assert routes.lookup(pool, bad) is None
    with pytest.raises(router.RoutingError):
        routes.pin(pool, bad, "red.dev")
    with pytest.raises(router.RoutingError):
        routes.unpin(pool, bad)
    assert routes.bindings(pool) == {THREAD: "blue-1"}


@pytest.mark.parametrize("bad", [None, "", 7, "..", "/blue-1", "blue-1/../red.dev", "_router_state",
                                 "private@example.invalid", "red.dev\n", "RED.DEV", "unknown"])
def test_alias_must_be_exact_safe_and_discovered(pool, bad):
    with pytest.raises(router.RoutingError):
        routes.pin(pool, THREAD, bad)
    assert not router.get_state_dir(pool).exists()


def test_disappearing_profile_blocks_only_its_thread_and_can_be_repaired(pool):
    routes.pin(pool, THREAD, "blue-1")
    routes.pin(pool, OTHER, "red.dev")
    (pool / "blue-1" / "auth.json").unlink()
    with pytest.raises(router.RoutingError, match="unavailable"):
        routes.lookup(pool, THREAD)
    with pytest.raises(router.RoutingError):
        routes.bindings(pool)
    assert routes.lookup(pool, OTHER) == "red.dev"
    assert routes.unpin(pool, THREAD)
    assert routes.bindings(pool) == {OTHER: "red.dev"}


@pytest.mark.parametrize("bad", [
    b"{", b"\xff", b"{}", b"[]", b'{"version":1,"bindings":[]}',
    b'{"version":true,"bindings":{}}', b'{"version":2,"bindings":{}}',
    b'{"version":1,"bindings":{},"additional":false}',
    b'{"version":1,"bindings":{},"bindings":{}}',
    b'{"version":1,"bindings":{"*":"blue-1"}}',
    ('{"version":1,"bindings":{"%s":"blue-1","%s":"red.dev"}}' % (THREAD, THREAD)).encode(),
    json.dumps({"version": 1, "bindings": {THREAD: "private@example.invalid"}}).encode(),
    json.dumps({"version": 1, "bindings": {THREAD: None}}).encode(),
])
def test_bad_store_never_becomes_empty_or_gets_replaced(pool, bad):
    routes.pin(pool, THREAD, "blue-1")
    path = router.get_state_dir(pool) / "thread_routes.json"
    path.write_bytes(bad)
    for action in (lambda: routes.lookup(pool, OTHER), lambda: routes.bindings(pool),
                   lambda: routes.pin(pool, OTHER, "red.dev"), lambda: routes.unpin(pool, THREAD)):
        with pytest.raises(router.RoutingError):
            action()
    assert path.read_bytes() == bad


def test_private_permissions_and_atomic_write_failure(pool, monkeypatch):
    routes.pin(pool, THREAD, "blue-1")
    state = router.get_state_dir(pool)
    path = state / "thread_routes.json"
    assert stat.S_IMODE(state.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.with_suffix(".lock").stat().st_mode) == 0o600
    assert json.loads(path.read_text()) == {"version": 1, "bindings": {THREAD: "blue-1"}}

    def broken_replace(source, destination):
        assert stat.S_IMODE(Path(source).stat().st_mode) == 0o600
        assert destination == path
        raise OSError("simulated error")

    monkeypatch.setattr(routes.os, "replace", broken_replace)
    with pytest.raises(OSError):
        routes.pin(pool, THREAD, "red.dev")
    assert routes.lookup(pool, THREAD) == "blue-1"
    assert not list(state.glob(".thread_routes.*"))


def test_public_or_redirected_config_is_rejected(pool):
    routes.pin(pool, THREAD, "blue-1")
    path = router.get_state_dir(pool) / "thread_routes.json"
    path.chmod(0o644)
    with pytest.raises(router.RoutingError):
        routes.lookup(pool, THREAD)
    path.unlink()
    path.symlink_to(pool / "missing")
    with pytest.raises(router.RoutingError):
        routes.lookup(pool, THREAD)
    with pytest.raises(router.RoutingError):
        routes.pin(pool, THREAD, "red.dev")
    assert path.is_symlink()


@pytest.mark.parametrize("executor", [ThreadPoolExecutor, ProcessPoolExecutor])
def test_independent_writers_keep_all_bindings(pool, executor):
    keys = [str(uuid4()) for _ in range(16)]
    with executor(max_workers=4) as workers:
        list(workers.map(routes.pin, repeat(pool), keys, repeat("blue-1")))
        assert routes.bindings(pool) == dict.fromkeys(keys, "blue-1")
        assert all(workers.map(routes.unpin, repeat(pool), keys[::2]))
    assert routes.bindings(pool) == dict.fromkeys(keys[1::2], "blue-1")


def test_cli_json_and_failure_privacy(pool, capsys):
    def call(*args):
        assert routes.main(list(args)) == 0
        output = capsys.readouterr()
        assert not output.err
        return json.loads(output.out)

    assert call("--accounts-root", str(pool), "pin", THREAD, "blue-1")["alias"] == "blue-1"
    assert call("list") == {THREAD: "blue-1"}
    assert call("get", THREAD) == {"thread_id": THREAD, "alias": "blue-1"}
    assert call("unpin", THREAD)["removed"] is True
    assert call("get", THREAD)["alias"] is None
    sensitive = "private@example.invalid"
    for args in (["pin", THREAD, sensitive], ["get", sensitive]):
        assert routes.main(args) != 0
        output = capsys.readouterr()
        assert not output.out and output.err and sensitive not in output.err
    with pytest.raises(SystemExit):
        routes.main(["list", sensitive])
    assert sensitive not in capsys.readouterr().err
