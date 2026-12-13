"""Idle reconciliation within one connection and across a lost notification."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests.test_codex_campaign_restart import BLUE, _fixture_specs, _stage
from codex_campaign_wake import CampaignWake
import relay_campaign as campaign


@pytest.fixture
def idle(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    _stage(tmp_path, _fixture_specs(tmp_path)[:1], {})
    row = campaign.for_thread(BLUE)
    server = Mock()
    server.busy.return_value = False
    server.loaded.return_value = True
    server._latest.return_value = {"id": row["anchor"], "status": "completed"}
    mux = SimpleNamespace(primary=server, owners={BLUE: server}, workers={}, status={},
                          client_ready=lambda: False, moves={}, parents={}, approvals={}, resumes={},
                          client=Mock(), initialize={"clientInfo": {"name": "Codex Desktop"}})
    owner = CampaignWake(mux)
    owner.client("initialized", "", None)
    env = SimpleNamespace(mux=mux, server=server, wake=owner, row=row, writes=[], goal=None)

    def rpc(method, params):
        if method == "thread/read":
            return {"thread": {"id": BLUE, "status": {"type": "idle"}, "cwd": row["cwd"]}}
        if method == "thread/goal/get":
            return {"goal": env.goal} if env.goal else {}
        assert method == "thread/goal/set"
        env.writes.append(params)
        env.goal = dict(params, status="active")
        return {"goal": env.goal}

    server._private_rpc.side_effect = rpc
    yield env
    owner.close()


def test_completed_turn_is_recovered_preserving_native_usage(idle):
    wake = idle.wake
    wake._check(idle.row)
    assert len(idle.writes) == 1
    turn = {"id": "native-2", "status": "inProgress"}
    wake.observe("turn/started", BLUE, {"turn": turn})
    idle.server.busy.return_value = True
    wake._check(idle.row)
    idle.mux.client.assert_not_called()
    idle.server.busy.return_value = False
    turn["status"] = "completed"
    idle.server._latest.return_value = turn
    idle.goal.update(status="complete", tokenBudget=9000, tokensUsed=3000)
    wake.observe("turn/completed", BLUE, {"turn": turn})
    assert campaign.wake_status(BLUE)["anchor"] == turn["id"]
    wake._check(idle.row)
    assert len(idle.writes) == 2
    assert idle.writes[-1] == dict(status="active", origin="automatic",
                                   objective=idle.row["wake_prompt"], threadId=BLUE)
    # Active native goals only receive a resume, without a new input or another set.
    wake._check(idle.row)
    wake._check(idle.row)
    msg = json.loads(idle.mux.client.call_args.args[0])
    assert msg["method"] == "thread/resume"
    assert msg["params"] == dict(threadId=BLUE, excludeTurns=True)
    assert idle.mux.client.call_count == 1 and len(idle.writes) == 2


def test_connection_lease_and_in_flight_notification_recovery(idle):
    idle.wake._check(idle.row)
    other = CampaignWake(idle.mux)
    other.client("initialized", "", None)
    try:
        other._check(idle.row)
        idle.mux.client.assert_not_called()
        turn = {"id": "recorded-native-turn"}
        idle.wake.observe("turn/started", BLUE, {"turn": turn})
        idle.wake.close()
        idle.server._latest.return_value = dict(turn, status="completed")
        other._check(idle.row)
        assert campaign.wake_status(BLUE)["anchor"] == turn["id"]
        assert idle.mux.client.call_count == 1 and len(idle.writes) == 1
    finally:
        other.close()


@pytest.mark.parametrize("state", ["blocked", "usageLimited", "budgetLimited", "paused", "complete", "active"])
def test_no_restart_when_native_budget_or_status_forbids_it(idle, state):
    idle.goal = dict(threadId=BLUE, objective=idle.row["wake_prompt"], status=state)
    if state in ("active", "complete"):
        idle.goal.update(tokenBudget=100, tokensUsed=100)
    idle.wake._check(idle.row)
    assert not idle.writes
    idle.mux.client.assert_not_called()


@pytest.mark.parametrize("stop", ["turn/interrupt", "thread/goal/clear", "thread/archive", "turn/start"])
def test_client_action_invalidates_recovery(idle, stop):
    idle.wake.client(stop, BLUE, 27)
    idle.wake._check(campaign.for_thread(BLUE))
    assert not idle.writes and campaign.enrollment(BLUE)["state"] == "suspended"


def test_approval_and_concurrent_change_block_write(idle):
    idle.mux.approvals[7] = (idle.server, 7, BLUE)
    idle.wake._check(idle.row)
    assert not idle.writes
    idle.mux.approvals.clear()
    idle.server._admit.side_effect = lambda msg: setattr(idle, "goal", {"objective": "new goal"})
    idle.wake._check(idle.row)
    assert not idle.writes


def test_only_desktop_can_wake(idle):
    idle.wake.close()
    idle.mux.initialize["clientInfo"]["name"] = "command-line"
    idle.wake.client("initialized", "", None)
    idle.wake.tick()
    assert not idle.writes and not idle.wake.enabled


def test_early_goal_turn_captured_before_first_poll(idle):
    idle.wake._check(idle.row)
    idle.wake.close()
    turn = {"id":"early-native"}
    other = CampaignWake(idle.mux)
    other.initialized()
    try:
        other.observe("turn/started", BLUE, {"turn":turn})
        other.observe("turn/completed", BLUE, {"turn":dict(turn, status="completed")})
        assert campaign.wake_status(BLUE)["anchor"] == "early-native"
        assert len(idle.writes) == 1
    finally:
        other.close()


@pytest.mark.parametrize("trigger,extra,accepted", [
    ("goal", None, True), ("composer", None, False), ("goal", "user_message", False),
    ("goal", "turn_aborted", False), ("app_tool_send_message", None, False)
])
@pytest.mark.parametrize("cold", [False, True])
def test_native_gap_requires_contiguous_authorized_turns(idle, tmp_path, trigger, extra, accepted, cold):
    if cold:
        idle.goal = dict(threadId=BLUE, objective=idle.row["wake_prompt"], status="active")
    else:
        idle.wake._check(idle.row)
    _missed_turn(idle, tmp_path, trigger, extra)
    idle.wake._check(idle.row)
    assert idle.mux.client.call_count == int(accepted)
    assert (campaign.wake_status(BLUE)["anchor"]=="missed") is accepted
    assert len(idle.writes) == int(not cold)


def _missed_turn(idle, tmp_path, trigger="goal", extra=None):
    path = tmp_path/".codex"/"sessions"/f"rollout-2026-12-12-{BLUE}.jsonl"
    path.parent.mkdir(parents=True)
    def event(typ, tid, **kw):
        return dict(type="event_msg", payload=dict(type=typ, turn_id=tid, **kw))
    events = [dict(type="session_meta", payload=dict(id=BLUE)),
              event("task_complete", idle.row["anchor"]),
              event("task_started", "missed", turn_attribution={"turn_trigger":trigger})]
    if extra:
        events.append(event(extra, "missed"))
    events.append(event("task_complete", "missed"))
    path.write_text("".join(json.dumps(e)+"\n" for e in events))
    rpc = idle.server._private_rpc.side_effect
    def with_path(method,params):
        result=rpc(method,params)
        if method=="thread/read":
            result["thread"]["path"]=str(path)
        return result
    idle.server._private_rpc.side_effect=with_path
    idle.server._latest.return_value={"id":"missed","status":"completed"}


@pytest.mark.parametrize("boundary", ["complete", "paused", "different", "cleared", "disarmed", "exhausted"])
def test_first_poll_reconciles_only_a_matching_authorized_native_goal(idle, tmp_path, boundary):
    _missed_turn(idle, tmp_path)
    idle.goal = dict(threadId=BLUE, objective=idle.row["wake_prompt"], status="complete")
    if boundary == "paused":
        idle.goal["status"] = "paused"
    elif boundary == "different":
        idle.goal["objective"] = "another project"
    elif boundary == "cleared":
        idle.goal = None
    elif boundary == "exhausted":
        idle.goal.update(tokenBudget=10, tokensUsed=10)
    elif boundary == "disarmed":
        idle.wake._claim(idle.row)
        idle.wake._note(BLUE, "respect_existing_goal", armed=False)
    idle.wake._check(idle.row)
    idle.mux.client.assert_not_called()
    assert len(idle.writes) == int(boundary == "complete")
    assert (campaign.wake_status(BLUE)["anchor"] == "missed") is (boundary == "complete")


@pytest.mark.parametrize("event", ["observed_in_desktop", "turn_completed"])
def test_legacy_observer_goal_cleared_before_reconnect_is_not_recreated(idle, event):
    anchor = idle.row["anchor"]
    campaign.atomic(campaign.directory() / (BLUE + ".wake.json"), dict(
        objective_id=idle.row["objective_id"], revision=idle.row["revision"],
        event=event, armed=True, anchor=anchor,
        running=anchor if event == "observed_in_desktop" else None))
    # A status update may overwrite the event before the first idle poll.
    idle.server.busy.return_value = True
    idle.wake._check(idle.row)
    idle.server.busy.return_value = False
    idle.wake._note(BLUE, "waiting_for_idle")
    idle.wake.close()
    idle.wake.initialized()
    idle.wake._check(idle.row)
    assert not idle.writes
    idle.mux.client.assert_not_called()
    assert campaign.wake_status(BLUE)["event"] == "respect_cleared_goal"


def test_confirmed_goal_cleared_elsewhere_is_not_recreated(idle):
    idle.wake._check(idle.row)
    idle.goal=None
    idle.wake._check(idle.row)
    assert len(idle.writes)==1
    assert campaign.wake_status(BLUE)["event"]=="respect_cleared_goal"


@pytest.mark.parametrize("boundary", ["completed", "budget_exhausted"])
def test_unverified_stage_wakes_only_for_parent_reassessment(idle, boundary):
    state=campaign._load(idle.row)
    state["status"]=boundary
    campaign.atomic(campaign._ledger(idle.row), state)
    row=campaign.for_thread(BLUE)
    assert row["action"]=="reassess" and row["remaining"]>0
    idle.wake._check(row)
    assert len(idle.writes)==1
    assert campaign._load(row)==state


@pytest.mark.parametrize("state,ts,authorized,expected", [
    ("blocked", 1700000001, True, True),
    ("blocked", 1700000001300, True, True),
    ("blocked", 1700000005000, True, False),
    ("blocked", 1700000006, True, False),
    ("blocked", None, True, False),
    ("blocked", 1700000001, False, False),
    ("paused", 1700000001, True, False),
    ("budgetLimited", 1700000001, True, False),
    ("usageLimited", 1700000001, True, False),
])
def test_only_an_explicit_later_renewal_can_resume_a_previous_block(idle, state, ts, authorized, expected):
    import uuid
    turn=str(uuid.UUID(int=(1700000005000 << 80) | (7 << 76) | (2 << 62)))
    with campaign.lock():
        rows=campaign._read()
        rows[BLUE].update(anchor=turn)
        if authorized:
            rows[BLUE]["delegations"]=[dict(turn=turn)]
        campaign._write(rows)
    entry=campaign.for_thread(BLUE)
    idle.goal=dict(threadId=BLUE,objective=entry["wake_prompt"],status=state,updatedAt=ts,tokensUsed=100)
    idle.server._latest.return_value={"id":turn,"status":"completed"}
    idle.wake._check(entry)
    assert bool(idle.writes)==expected
    if expected:
        assert idle.writes[0]==dict(threadId=BLUE, objective=entry["wake_prompt"], status="active",origin="automatic")
