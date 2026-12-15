"""Exercise the installed guard with simulated hook events and a private watch."""

import importlib.util
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import uuid

import pytest


GUARD = (Path(__file__).resolve().parents[1]
         / "skills/skills-codex/research-relay-workflow/scripts/continuation.py")


@pytest.fixture
def relay(tmp_path, monkeypatch, capsys):
    session = str(uuid.uuid4())
    root = tmp_path / "registered worktree"
    path = root / "workflow" / "loop_state_code.json"
    path.parent.mkdir(parents=True)
    parent = dict(thread=session, root=str(root), cwd=str(tmp_path), kind="code", loop_id="project",
                  state="active", action="reassess", remaining=None, max_rounds=None, used=4,
                  digest="1" * 64, reason="private reason", brief="untrusted project note")
    stops = []

    def suspend(thread, reason):
        assert thread == session
        parent.update(state="suspended", action="stop")
        stops.append(reason)

    def ledger(status="active", n=4, limit=4, **extra):
        data = dict(loop_type="code", loop_id="project", wsl_project_root=str(root),
                    current_round=n, status=status, termination={"max_rounds": limit},
                    rounds=[{"round": i + 1} for i in range(n)])
        path.write_text(json.dumps({**data, **extra}))

    ledger()
    campaign = SimpleNamespace(
        for_thread=lambda thread: parent.copy() if thread == session else None,
        is_wake_prompt=lambda event, entry: event.get("prompt") == "wake " + entry["digest"],
        suspend=suspend,
    )
    monkeypatch.setitem(sys.modules, "relay_campaign", campaign)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_SESSION_ID", session)
    monkeypatch.setenv("CODEX_THREAD_ID", session)
    monkeypatch.chdir(tmp_path)
    spec = importlib.util.spec_from_file_location("isolated_relay_guard", GUARD)
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    guard.watch_path = lambda thread: tmp_path / "private-watch" / (thread + ".json")

    def call(*args, event=None, goal=None, fail=False, **fields):
        data = {}
        if event:
            args = ("hook",)
            data = {"session_id": session, "cwd": str(tmp_path), "hook_event_name": event, **fields}
        elif goal:
            data = {"goal": {"objective": "Parent objective", "status": goal,
                             "threadId": session, "createdAt": 15, **fields}}
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(data)))
        monkeypatch.setattr(sys, "argv", [str(GUARD), *map(str, args)])
        if fail:
            with pytest.raises(SystemExit):
                guard.main()
            assert not capsys.readouterr().out
            return
        guard.main()
        return json.loads(capsys.readouterr().out)

    return SimpleNamespace(call=call, parent=parent, root=root, ledger=ledger, campaign=campaign, guard=guard,
                           watch=guard.watch_path(session), stops=stops, session=session)


@pytest.mark.parametrize("stage", ["active", "paused", "completed", "budget_exhausted"])
@pytest.mark.parametrize("mode", ["bounded", "strict"])
def test_parent_survives_a_local_stage_boundary(relay, mode, stage):
    relay.ledger(stage)
    call = relay.call
    result = call("watch", "--goal", mode, "--code", relay.root, goal="active")
    assert result["campaign"]["max_rounds"] is None
    assert result["loops"][0]["limit"] == result["campaign"]["used"] == 4
    answer = call("goal", "--reported", "--verified", "--blocked-turns", 3, goal="active")
    assert (answer["action"], answer["next"]) == ("continue", "reassess")
    assert call("goal", goal="active", objective="Another task")["action"] == "reconcile"
    assert call(event="Stop")["decision"] == "block"
    call("off", fail=True)
    assert relay.watch.exists()
    assert call(event="Stop", stop_hook_active=True) == {}


def test_stop_restores_only_registered_scope_once_per_digest(relay):
    call = relay.call
    assert not relay.watch.exists()
    call("off", fail=True)
    assert call(event="Stop", cwd=str(relay.root)) == {}
    assert call(event="Stop", session_id=str(uuid.uuid4())) == {}
    assert call(event="Stop", agent_id="worker") == {}
    assert not relay.watch.exists()
    result = call(event="Stop")
    assert result["decision"] == "block"
    assert "parent" in result["reason"] and "status" in result["reason"]
    assert "$research-relay-workflow" in result["reason"] and "research-status" not in result["reason"]
    assert "untrusted project note" not in result["reason"] and "private reason" not in result["reason"]
    assert call("status")["campaign"] == relay.parent
    assert call("goal", goal="active")["action"] == "reconcile"
    assert call("watch", "--code", relay.root)["watching"] == 1
    assert call(event="Stop") == {}
    call("watch", "--goal", "bounded", "--code", relay.root, goal="active")
    assert call(event="Stop") == {}
    relay.parent.update(digest="2" * 64, action="continue")
    relay.ledger(n=4, limit=6)
    assert call(event="Stop")["decision"] == "block"
    assert call(event="Stop") == {}
    assert call("goal", goal="active")["next"] == "assess"


def test_parent_budget_applies_to_the_registered_lane_only(relay):
    call = relay.call
    result = call("status", "--code", relay.root)
    code = result["loops"][0]
    assert code["action"] == "next-round" and code["round"] == code["limit"]
    assert code["parent_max_rounds"] is None and code["parent_remaining"] is None
    relay.ledger("budget_exhausted", n=4, limit=20)
    relay.parent.update(action="budget", max_rounds=15, used=15, remaining=0)
    entry = call("status", "--code", relay.root)["loops"][0]
    assert entry["parent_remaining"] == 0 and entry["action"] == "hold"
    assert entry["round"] == 4 < entry["limit"] == 20
    relay.ledger("budget_exhausted", n=0, limit=20)
    assert call("status", "--code", relay.root)["loops"][0]["action"] == "hold"
    relay.ledger("budget_exhausted", n=4, limit=20, loop_id="other")
    call("status", "--code", relay.root, fail=True)


def test_expired_watch_cannot_recover_an_unverified_goal_identity(relay):
    call = relay.call
    call("watch", "--goal", "bounded", "--code", relay.root, goal="active")
    old = json.loads(relay.watch.read_text())
    old["updated"] = 0
    relay.watch.write_text(json.dumps(old))
    assert call(event="Stop")["decision"] == "block"
    assert call("goal", "--reported", goal="active")["action"] == "reconcile"
    assert "goal_key" not in json.loads(relay.watch.read_text())


def test_matching_native_pause_suppresses_reminders_until_reactivation(relay):
    relay.call("watch", "--goal", "strict", "--code", relay.root, goal="active")
    assert relay.call("goal", goal="paused")["action"] == "hold"
    assert relay.call(event="Stop") == {}
    assert relay.call("goal", goal="active")["action"] == "continue"
    assert relay.call(event="Stop")["decision"] == "block"


@pytest.mark.parametrize("watch", [False, True])
@pytest.mark.parametrize("event,reason", [("Interrupt", "interrupt"), ("UserPromptSubmit", "user_prompt")])
def test_new_intent_and_interrupt_suspend_even_without_watch(relay, watch, event, reason):
    if watch:
        relay.call("watch", "--code", relay.root)
    assert relay.call(event=event, agent_id="worker") == {}
    assert not relay.stops
    result = relay.call(event=event, prompt="Stop this campaign and do something else")
    if event == "UserPromptSubmit":
        context = result["hookSpecificOutput"]
        assert context["hookEventName"] == event
        assert "new instruction first" in context["additionalContext"]
        assert "Stop this campaign" not in context["additionalContext"]
    else:
        assert result == {}
    assert relay.stops == [reason] and not relay.watch.exists()
    assert relay.call(event="Stop") == {}
    assert relay.call("status")["campaign"]["state"] == "suspended"
    assert relay.call("off") == {}


def test_only_recognized_wake_preserves_watch_and_unchanged_position(relay):
    call = relay.call
    assert call(event="Stop")["decision"] == "block"
    before = relay.watch.read_bytes()
    wake = "wake " + relay.parent["digest"]
    assert call(event="UserPromptSubmit", prompt=wake) == {}
    assert relay.watch.read_bytes() == before and not relay.stops
    assert call(event="Stop") == {}
    call(event="UserPromptSubmit", prompt=wake + " but stop")
    assert relay.stops == ["user_prompt"]


def test_interrupt_survives_missing_ledger_and_suspended_context_can_be_reassessed(relay):
    relay.campaign.enrollment = relay.campaign.for_thread
    relay.campaign.for_thread = lambda _: pytest.fail("Input must not depend on a live ledger")
    assert relay.call(event="Interrupt") == {}
    assert relay.stops == ["interrupt"]
    turn = str(uuid.uuid4())
    answer = relay.call(event="UserPromptSubmit", prompt="continue", turn_id=turn)
    assert "--turn " + turn in answer["hookSpecificOutput"]["additionalContext"]
    assert relay.stops == ["interrupt"]


@pytest.mark.parametrize("action", ["hold", "stop", "budget", "complete"])
def test_parent_boundary_overrides_a_child_still_marked_runnable(relay, action):
    relay.ledger(limit=9)
    call = relay.call
    call("watch", "--goal", "bounded", "--code", relay.root, goal="active")
    relay.parent.update(action=action)
    assert call(event="Stop") == {}
    answer = call("goal", "--reported", "--verified", goal="active")
    if action == "complete":
        assert answer["status"] == "complete" and answer["converged"]
    elif action in ("hold", "budget"):
        assert answer["action"] == "check_blocker"
        assert call("goal", "--reported", "--blocked-turns", 3, goal="active")["status"] == "blocked"
    else:
        assert answer["action"] == "hold"
    assert call("off") == {}
    assert not relay.watch.exists()


@pytest.mark.parametrize("action", ["continue", "reassess"])
def test_each_native_goal_turn_gets_a_fresh_check_on_the_same_batch(relay, action):
    relay.parent.update(wake_enabled=True, follow_through=True, action=action)
    batch = "03_diagnosis/batch_005_check"
    (relay.root / "workflow" / batch).mkdir(parents=True)
    relay.ledger("running", limit=9, active_batch=batch)
    ledger = relay.root / "workflow" / "loop_state_code.json"
    st = json.loads(ledger.read_text())
    st["current_round"] = 5
    ledger.write_text(json.dumps(st))
    original = ledger.read_bytes()
    relay.call("watch", "--goal", "strict", "--code", relay.root, goal="active")
    for _ in range(3):
        turn = str(uuid.uuid4())
        first = relay.call(event="Stop", turn_id=turn)
        assert first.get("decision") == "block"
        assert "untrusted project note" not in first["reason"]
        relay.call("watch", "--goal", "strict", "--code", relay.root, goal="active")
        assert relay.call(event="Stop", turn_id=turn, stop_hook_active=True) == {}
        assert relay.call(event="Stop", turn_id=turn) == {}
        assert relay.call(event="Stop") == {}
    assert "resume-batch" in first["reason"] and "R5" in first["reason"]
    relay.parent["digest"] = "2" * 64
    assert relay.call(event="Stop", turn_id=turn)["decision"] == "block"
    assert relay.call(event="Stop", turn_id=turn) == {}
    assert ledger.read_bytes() == original


@pytest.mark.parametrize("case", ["paused", "hold", "budget", "complete", "stop",
                                  "disabled", "bounded", "missing_id", "child", "wrong_id"])
def test_turn_change_does_not_authorize_more_work(relay, case):
    relay.parent.update(wake_enabled=case != "disabled", follow_through=True, action="continue")
    relay.call("watch", "--goal", "bounded" if case == "bounded" else "strict",
               "--code", relay.root, goal="active")
    assert relay.call(event="Stop", turn_id=str(uuid.uuid4()))["decision"] == "block"
    if case == "paused":
        relay.call("goal", goal="paused")
    elif case in ("hold", "budget", "complete", "stop"):
        relay.parent.update(action=case, digest="3" * 64)
    event = dict(event="Stop", turn_id=str(uuid.uuid4()))
    if case == "child":
        event["agent_id"] = "worker"
    if case == "missing_id":
        del event["turn_id"]
    if case == "wrong_id":
        event["turn_id"] = "untrusted prose"
    assert relay.call(**event) == {}


def test_registered_pending_review_retains_receipt_change_detection(relay):
    def pending(job):
        relay.ledger(limit=9, steps={"web_audit": {"enabled": True}},
                     codex_reviews=[{"round": 4, "status": "pending", "job_id": job}])

    pending("job-1")
    relay.call("watch", "--goal", "bounded", "--code", relay.root, goal="active")
    assert "review-status" in relay.call(event="Stop")["reason"]
    assert relay.call(event="Stop") == {}
    pending("job-2")
    assert "review-status" in relay.call(event="Stop")["reason"]
    assert relay.call("goal", "--reported", goal="active")["next"] == "review-status"
    assert relay.call(event="Stop") == {}
    relay.parent.update(action="budget", remaining=0)
    assert relay.call("goal", "--reported", goal="active")["next"] == "review-status"


def test_unregistered_one_shot_watch_retains_original_behavior(relay):
    relay.campaign.for_thread = lambda _thread: None
    relay.ledger(limit=9)
    call = relay.call
    assert call(event="Stop") == {}
    assert call("watch", "--code", relay.root)["watching"] == 1
    assert call(event="Stop")["decision"] == "block"
    assert call(event="UserPromptSubmit") == {}
    assert not relay.watch.exists() and not relay.stops
    call("watch", "--goal", "bounded", "--code", relay.root, goal="active")
    relay.ledger("paused")
    assert call("goal", "--reported", goal="active")["action"] == "check_blocker"
    assert call("off") == {}


@pytest.mark.parametrize("rpc", ["turn/start", "sendUserTurn", "sendUserMessage"])
def test_desktop_suspends_before_prompt_and_resume_requires_the_actual_turn(relay, tmp_path, rpc):
    spec = importlib.util.spec_from_file_location("isolated_campaign", GUARD.with_name("relay_campaign.py"))
    registry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(registry)
    relay.guard.campaign = registry
    registry.register([dict(thread=relay.session, root=str(relay.root), cwd=str(tmp_path),
                            loop_id="project", anchor=str(uuid.uuid4()), objective="original objective",
                            criteria="original acceptance", pivot="evaluate alternatives",
                            scope="offline fixtures", authority="test only", wake_enabled=True)])
    turn = str(uuid.uuid4())
    registry.suspend(relay.session, rpc)
    relay.call(event="UserPromptSubmit", prompt="Continue the original task", turn_id=turn)
    assert registry.enrollment(relay.session)["state"] == "suspended"
    with pytest.raises(ValueError, match="most recent"):
        registry.resume(relay.session, str(uuid.uuid4()))
    registry.resume(relay.session, turn)
    assert registry.enrollment(relay.session)["explicit_resume_turn"] == turn
    registry.suspend(relay.session, rpc)
    later = str(uuid.uuid4())
    relay.call(event="UserPromptSubmit", prompt="Continue", turn_id=later)
    relay.call(event="Interrupt")
    row = registry.enrollment(relay.session)
    assert row["suspended_by"] == "interrupt" and "pending_prompt_turn" not in row
    registry.resume(relay.session, later)
    assert "explicit_resume_turn" not in registry.enrollment(relay.session)


def test_actual_registry_roundtrip_with_an_isolated_home(relay, tmp_path):
    spec = importlib.util.spec_from_file_location("isolated_campaign", GUARD.with_name("relay_campaign.py"))
    registry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(registry)
    assert tmp_path in registry.directory().parents
    relay.guard.campaign = registry
    registry.register([dict(thread=relay.session, root=str(relay.root), cwd=str(tmp_path),
                            loop_id="project", anchor=str(uuid.uuid4()), objective="original objective",
                            criteria="original acceptance", pivot="evaluate alternatives",
                            scope="offline fixtures", authority="test only")])
    call = relay.call
    entry = call("status")["campaign"]
    assert entry["action"] == "reassess" and entry["max_rounds"] is None
    assert call(event="Stop")["decision"] == "block"
    call("watch", "--goal", "bounded", "--code", relay.root, goal="active")
    assert call(event="UserPromptSubmit", prompt=entry["wake_prompt"]) == {}
    assert call(event="Stop") == {}
    relay.ledger("completed")
    decision = call("goal", "--reported", "--verified", goal="active")
    assert decision["action"] == "continue" and decision["next"] == "reassess"
    assert call(event="Stop")["decision"] == "block"
    call("off", fail=True)
    turn = str(uuid.uuid4())
    call(event="UserPromptSubmit", prompt="A different instruction", turn_id=turn)
    assert registry.for_thread(relay.session)["state"] == "suspended"
    assert call(event="Stop") == {}
    registry.resume(relay.session, turn)
    assert call(event="Stop")["decision"] == "block"
    (relay.root / "workflow" / "loop_state_code.json").unlink()
    assert call(event="Interrupt") == {}
    assert registry.enrollment(relay.session)["state"] == "suspended"


@pytest.mark.parametrize("stage", ["completed", "running"])
def test_suggestion_after_off_triggers_one_reassessment_without_executing_prose(relay, stage):
    relay.parent.update(status=stage, action="complete" if stage=="completed" else "continue",
                        follow_through=True, wake_enabled=True)
    notice = dict(event="Stop", last_assistant_message="真正值得继续研究的方向\n检测共同失效。BAD_RAW_INPUT")
    answer = relay.call(**notice)
    assert answer["decision"] == "block" and "continue-proposal" in answer["reason"]
    assert "BAD_RAW_INPUT" not in answer["reason"]
    if stage == "completed":
        assert relay.call(**notice) == {}
        assert not relay.watch.exists()
    relay.parent["digest"] = "a"*64
    assert relay.call(**notice)["decision"] == "block"


@pytest.mark.parametrize("overrides", [
    {"action":"hold"}, {"action":"stop"}, {"action":"budget"}, {"remaining":0},
    {"state":"suspended"}, {"follow_through":False}, {"wake_enabled":False},
])
def test_suggestions_cannot_override_a_boundary(relay, overrides):
    relay.parent.update(status="completed", action="complete", follow_through=True, wake_enabled=True)
    relay.parent.update(overrides)
    assert not relay.call(event="Stop",last_assistant_message="下一步建议检查漏判")
