"""Regression for the seven Desktop threads and nine subagent turns seen on WSL."""
from collections import Counter
import json
from types import SimpleNamespace

import pytest

from tests.test_codex_reservation_lifecycle import session, router, _encode
from codex_desktop_mux import DesktopMux


@pytest.mark.parametrize("source", [
    {"subAgent": {"thread_spawn": {"parent_thread_id": "parent"}}},
    {"subAgent": {"threadSpawn": {"parentThreadId": "parent"}}},
    {"subagent": {"thread_spawn": {"parent_thread_id": "parent"}}},
])
def test_parent_from_desktop_and_saved_thread_metadata(source):
    mux = SimpleNamespace(owners={}, parents={}, status={})
    DesktopMux.remember(mux, object(), {"id": "child", "source": source})
    assert mux.parents == {"child": "parent"}


def run_parent(s, n):
    thread, turn = f"parent-{n}", f"p-{n}"
    s.client(_encode({"id": n, "method": "turn/start", "params": {
        "threadId": thread, "effort": "ultra", "input": [{"type": "text", "text": "continue"}]}}))
    assert n in s.pending
    s.server(_encode({"id": n, "result": {"turn": {"id": turn, "status": "inProgress"}}}))
    return thread, turn


def test_eight_desktop_chats_while_nine_children_are_running(session, monkeypatch):
    snaps = list(router.load_cache(session.root).values())
    for snap in snaps:
        snap.primary_window_mins = 10080
        snap.primary_used_pct = 2
        snap.secondary_used_pct = None
    monkeypatch.setattr(router, "_probe_all_with_generations", lambda *a, **kw: (snaps, {}))
    session.fixed_alias = "blue"
    session.mux = SimpleNamespace(parents={f"child-{n}": f"parent-{n%7}" for n in range(9)})
    turns = [run_parent(session, i) for i in range(7)]
    for n in range(9):
        thread, turn = f"child-{n}", f"c-{n}"
        session.server(_encode({"method": "turn/started", "params": {
            "threadId": thread, "turn": {"id": turn}}}))
        turns.append((thread, turn))
    path = router.get_state_dir(session.root) / "reservations.json"
    records = list(json.loads(path.read_bytes()).values())
    assert Counter(item["kind"] for item in records) == {"desktop_turn": 7, "desktop_child": 9}
    assert sum(item["cost"] for item in records) == pytest.approx(0.185)
    turns.append(run_parent(session, 8))
    assert len(json.loads(path.read_bytes())) == 17
    for thread, turn in reversed(turns):
        session.server(_encode({"method": "turn/completed", "params": {
            "threadId": thread, "turn": {"id": turn, "status": "completed"}}}))
    assert json.loads(path.read_bytes()) == {}


@pytest.mark.parametrize("used,allowed", [(100, True), (2, False)])
def test_full_or_disabled_account_stays_ineligible(session, monkeypatch, used, allowed):
    snaps = list(router.load_cache(session.root).values())
    for snap in snaps:
        snap.ordinary_usage_allowed = allowed
        snap.primary_used_pct = used
    monkeypatch.setattr(router, "_probe_all_with_generations", lambda *a, **kw: (snaps, {}))
    session.fixed_alias = "blue"
    session.client(_encode({"id": 42, "method": "turn/start", "params": {"threadId": "busy"}}))
    assert not session.pending
    assert "No eligible account" in json.loads(session.client_out.getvalue())["error"]["message"]
