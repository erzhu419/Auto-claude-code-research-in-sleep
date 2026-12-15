"""Exercise the installed-style Codex guard without a provider or a live relay."""

import json
import os
from pathlib import Path
import subprocess
import sys
import uuid

import pytest


REPO = Path(__file__).resolve().parents[1]
GUARD = REPO / "skills/skills-codex/research-relay-workflow/scripts/continuation.py"
CONTROLLER = REPO / "mcp-servers/web-md-relay/loop_controller.py"


@pytest.fixture
def guard(tmp_path):
    session = str(uuid.uuid4())

    def call(*args, event=None, stdin=None, fail=False, **fields):
        if event:
            args = ("hook",)
            stdin = json.dumps(dict({"hook_event_name": event, "session_id": session,
                                    "cwd": str(tmp_path)}, **fields))
        proc = subprocess.run(
            [sys.executable, "-I", "-B", GUARD, *args], cwd=tmp_path,
            env=dict(os.environ, CODEX_SESSION_ID=session, CODEX_THREAD_ID=session),
            input=stdin, text=True, capture_output=True, timeout=10,
        )
        if fail:
            assert proc.returncode and not proc.stdout
            return
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    yield call
    call("off")


def ledger(root, status="active", n=1, kind="code", **changes):
    path = root / "workflow" / f"loop_state_{kind}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    state = dict(wsl_project_root=str(root), loop_type=kind, loop_id=f"test-{kind}",
                 current_round=n, status=status, termination={"max_rounds": 8},
                 rounds=[{"round": i + 1} for i in range(n)])
    path.write_text(json.dumps({**state, **changes}))
    return path


def test_two_real_controller_rounds_and_receipts(tmp_path, guard):
    root = tmp_path / "test worktree"
    root.mkdir()
    env = dict(os.environ, HOME=str(tmp_path), CODEX_ACCOUNTS_ROOT=str(tmp_path / "absent"),
               WEB_MD_RELAY_NO_AUTOSTART="1")

    def loop(command, *args):
        return subprocess.check_output(
            [sys.executable, "-B", CONTROLLER, command, root, "--loop-type", "code", *args],
            cwd=root, env=env, text=True, timeout=20,
        )

    loop("configure", "--max-rounds", "2", "--no-codex", "--no-web", "--no-auto-push",
         "--codex-account-mode", "off", "--no-backup-auto-redeem")
    assert guard("watch", "--code", root)["watching"] == 1
    for n in (1, 2):
        assert guard("status")["loops"][0]["action"] == "next-round"
        loop("next-round", "--skip-codex-probe")
        opened = guard("status")["loops"][0]
        assert opened["action"] == "resume-batch" and opened["round"] == n
        assert guard(event="Stop")["decision"] == "block"
        record = ["record-round", "--round", str(n), "--verdict", "needs_targeted_fix",
                  "--not-goal-achieved", "--summary", "x" * 5000]
        raw = loop(*record)
        decision = guard("receipt", stdin=raw)
        assert decision["round"] == n and decision["should_continue"] == (n == 1)
        assert decision["relay_action"] == ("assess" if n == 1 else "check_all_lanes_and_goal")
        assert guard("receipt", stdin=loop(*record))["idempotent_replay"]
        guard("receipt", stdin="\n".join(raw.splitlines()[:10]), fail=True)
        if decision["should_continue"]:
            assert guard(event="Stop", stop_hook_active=True)["decision"] == "block"
        else:
            assert decision["status"] == "budget_exhausted" and decision["stop_reasons"]
            assert guard(event="Stop") == {}
    assert guard("status") == {}
    assert not (tmp_path / "absent").exists()


@pytest.mark.parametrize("status", ["paused", "completed", "stopped_by_user", "disabled",
                                    "budget_exhausted", "unknown"])
def test_holds_override_previous_watch(tmp_path, guard, status):
    ledger(tmp_path, n=7)
    guard("watch", "--code", tmp_path)
    ledger(tmp_path, status, 8 if status == "budget_exhausted" else 7, last_stop_reasons=["decision"])
    assert guard(event="Stop") == {}
    assert guard("watch", "--code", tmp_path)["watching"] == 0


def test_independent_lanes_and_repeated_stop(tmp_path, guard):
    paper = tmp_path / "paper"
    code = ledger(tmp_path, n=7)
    ledger(paper, kind="paper")
    assert guard("watch", "--code", tmp_path, "--paper", paper)["watching"] == 2
    code.write_text("{")
    assert guard("status")["loops"][0]["loop_id"] == "test-paper"
    assert guard(event="Stop")["decision"] == "block"
    guard("watch", "--paper", paper)
    assert guard(event="Stop", stop_hook_active=True) == {}
    assert len(guard("status")["loops"]) == 1
    guard("watch", "--paper", paper)
    assert guard(event="Stop") == {}
    ledger(paper, kind="paper", n=2)
    reason = guard(event="Stop")["reason"]
    assert "paper 2/8" in reason and "$paper-writing-relay" in reason
    assert "research-status" not in reason


@pytest.mark.parametrize("event", ["Interrupt", "UserPromptSubmit"])
def test_scope_and_cancellation(tmp_path, guard, event):
    ledger(tmp_path)
    guard("watch", "--code", tmp_path)
    assert guard(event="Stop", session_id=str(uuid.uuid4())) == {}
    assert guard(event=event, agent_id="worker") == {}
    assert guard("status")["loops"]
    assert guard(event=event) == {}
    assert guard(event="Stop") == {}
    guard("watch", "--code", tmp_path)
    assert guard(event="Stop", cwd=str(tmp_path.parent)) == {}
    guard("watch", "--code", tmp_path)
    ledger(tmp_path, loop_id="replacement")
    assert guard(event="Stop") == {}


def test_inconsistent_history_and_missing_batch(tmp_path, guard):
    for kwargs in (dict(n=8), dict(current_round=2), dict(status="running", current_round=2),
                   dict(status="running", current_round=2, active_batch="..")):
        ledger(tmp_path, **kwargs)
        assert guard("watch", "--code", tmp_path)["watching"] == 0
    ledger(tmp_path, rounds=[{"round": 2}])
    guard("watch", "--code", tmp_path, fail=True)
    bad = dict(ok=True, should_continue=False, status="active", round_record={"round": 1},
               stop_reasons=[])
    guard("receipt", stdin=json.dumps(bad), fail=True)


def goal_input(status="active", objective="Run until the next decision or budget boundary"):
    return json.dumps({"goal": {"objective": objective, "status": status, "createdAt": 17}})


def pending_review(**changes):
    return {"round": 2, "digest": "a" * 64, "stop": "untrusted proposal", **changes}


def test_pending_pause_has_its_own_stop_position_and_resumes_in_place(tmp_path, guard):
    path = ledger(tmp_path)
    guard("watch", "--code", tmp_path)
    assert "next-round" in guard(event="Stop")["reason"]
    ledger(tmp_path, codex_pause_review=pending_review())
    review = guard("status")["loops"][0]
    assert review["action"] == "review-pause" and review["reassess"]
    assert review["round"] == 1 and review["review_round"] == 2
    assert review["review_digest"] == "a" * 64
    before = path.read_bytes()
    wake = guard(event="Stop", stop_hook_active=True)
    assert wake["decision"] == "block"
    for phrase in ("review-pause", "assess", "in-scope alternatives", "no permission"):
        assert phrase in wake["reason"]
    assert "untrusted proposal" not in wake["reason"]
    assert path.read_bytes() == before

    # Reassessment can change the snapshot without changing the decision.
    ledger(tmp_path, codex_pause_review=pending_review(digest="b" * 64))
    guard("watch", "--code", tmp_path)
    assert guard(event="Stop") == {}
    running = dict(status="running", current_round=2, active_batch="batch")
    (path.parent / "batch").mkdir()
    ledger(tmp_path, **running)
    assert "resume-batch" in guard(event="Stop")["reason"]
    ledger(tmp_path, **running, codex_pause_review=pending_review())
    assert "review-pause" in guard(event="Stop")["reason"]
    assert guard(event="Stop") == {}
    ledger(tmp_path, **running)
    assert "resume-batch" in guard(event="Stop")["reason"]
    assert guard(event="Stop") == {}


@pytest.mark.parametrize("mode", ["bounded", "strict"])
def test_pending_pause_keeps_goal_active_until_real_boundary(tmp_path, guard, mode):
    goal = goal_input()
    ledger(tmp_path, codex_pause_review=pending_review())
    guard("watch", "--goal", mode, "--code", tmp_path, stdin=goal)
    for status in ("active", "running"):
        if status == "running":
            (tmp_path / "workflow" / "batch").mkdir()
            ledger(tmp_path, status, current_round=2, active_batch="batch",
                   codex_pause_review=pending_review())
        decision = guard("goal", "--reported", "--verified", "--blocked-turns", "3", stdin=goal)
        assert decision["action"] == "continue" and decision["next"] == "assess"
        assert decision["loops"][0]["action"] == "review-pause"
        assert guard(event="Stop") == {}
    ledger(tmp_path, "paused", current_round=2, codex_hold={"from": "running"})
    assert guard("goal", stdin=goal)["action"] == "report"
    assert guard(event="Stop")["decision"] == "block"


def test_pending_pause_never_reopens_invalid_or_held_lanes(tmp_path, guard):
    for kwargs in (dict(status="paused"), dict(status="stopped_by_user"), dict(status="disabled"),
                   dict(n=8), dict(codex_hold={"from": "active"}), dict(current_round=2),
                   dict(status="running", current_round=2, active_batch="missing")):
        ledger(tmp_path, codex_pause_review=pending_review(), **kwargs)
        assert guard("status", "--code", tmp_path)["loops"][0]["action"] == "hold"
        assert guard("watch", "--code", tmp_path)["watching"] == 0
    for bad in (None, {}, pending_review(round=3), pending_review(digest="bad"), pending_review(stop=" ")):
        ledger(tmp_path, codex_pause_review=bad)
        assert guard("watch", "--code", tmp_path)["watching"] == 0
    ledger(tmp_path, codex_pause_review=pending_review())
    guard("watch", "--code", tmp_path)
    assert guard(event="Interrupt") == {}
    assert guard(event="Stop") == {}


def test_pause_review_does_not_consume_another_lanes_wake(tmp_path, guard):
    ledger(tmp_path, codex_pause_review=pending_review())
    ledger(tmp_path, kind="paper")
    guard("watch", "--code", tmp_path, "--paper", tmp_path)
    assert "in-scope alternatives" in guard(event="Stop")["reason"]
    assert "paper 1/8 next-round" in guard(event="Stop")["reason"]
    assert guard(event="Stop") == {}


def test_goal_joins_all_worktrees_and_reports_first(tmp_path, guard):
    other = tmp_path / "paper"
    ledger(tmp_path, "budget_exhausted", 8)
    ledger(other, kind="paper")
    goal = goal_input()
    guard("watch", "--goal", "bounded", "--code", tmp_path, "--paper", other, stdin=goal)
    assert guard(event="Stop") == {}
    assert guard("goal", "--reported", stdin=goal)["action"] == "continue"
    ledger(other, "paused", kind="paper", last_stop_reasons=["strategic fork"])
    assert guard(event="Stop")["decision"] == "block"
    assert guard(event="Stop") == {}
    assert guard("goal", stdin=goal)["action"] == "report"
    assert guard("goal", "--reported", stdin=goal_input(objective="Different"))["action"] == "reconcile"
    decision = guard("goal", "--reported", stdin=goal)
    assert decision["action"] == "check_blocker"
    assert guard("goal", "--reported", "--verified", stdin=goal)["action"] == "check_blocker"
    assert guard("goal", stdin=goal_input(status="complete"))["action"] == "off"


def test_goal_strict_requires_real_completion_or_repeated_blocker(tmp_path, guard):
    ledger(tmp_path)
    goal = goal_input(objective="Verify the scientific result")
    guard("watch", "--goal", "strict", "--code", tmp_path, stdin=goal)
    ledger(tmp_path, "budget_exhausted", 8)
    for n in [1, 2, 3]:
        advice = guard("goal", "--reported", "--blocked-turns", str(n), stdin=goal)
        if n < 3:
            assert advice["action"] == "check_blocker"
        else:
            assert advice["action"] == "update_goal" and advice["status"] == "blocked"
    ledger(tmp_path, "completed", 8)
    assert guard("goal", "--reported", stdin=goal)["action"] == "check_blocker"
    assert guard("goal", "--reported", "--verified", stdin=goal)["status"] == "complete"
    guard(event="Interrupt")
    assert guard("goal", "--reported", stdin=goal)["action"] == "reconcile"


def test_unrelated_or_stale_goal_cannot_be_completed(tmp_path, guard):
    ledger(tmp_path)
    goal = goal_input()
    guard("watch", "--goal", "bounded", "--code", tmp_path, stdin=goal)
    ledger(tmp_path, "budget_exhausted", 3)
    assert guard("goal", "--reported", stdin=goal)["action"] == "reconcile"
    ledger(tmp_path, "completed", loop_id="replacement")
    assert guard("goal", "--reported", stdin=goal)["action"] == "reconcile"
    guard("watch", "--goal", "bounded", "--code", tmp_path, stdin=goal, fail=True)
    guard(event="UserPromptSubmit")
    assert guard("goal", "--reported", stdin=goal)["action"] == "reconcile"


def web_ledger(root, *, kind="code", **changes):
    step = "web_audit" if kind == "code" else "web_review"
    changes.setdefault("steps", {step: {"enabled": True}})
    changes.setdefault("codex_reviews", [{"round": 1, "reason": "untrusted text", "status": "due"}])
    return ledger(root, kind=kind, **changes)


@pytest.mark.parametrize("action", ["none", "submit", "wait", "triage", "reconcile", "blocked", "fix"])
def test_receipt_preserves_controller_review_advice(guard, action):
    review = {"action": action, "due": [1], "jobs": [{"job_id": "abc", "state": "done"}]}
    result = dict(ok=True, status="active", should_continue=True, stop_reasons=[],
                  round_record={"round": 2, "summary": "omitted"}, web_review=review)
    advice = guard("receipt", stdin=json.dumps(result))
    assert advice["web_review"] == review and advice["should_continue"]
    assert "omitted" not in json.dumps(advice)
    assert advice["relay_action"] == ("assess" if action in ("none", "blocked", "fix") else "review-status")


def test_receipt_retains_review_error_and_stop_conditions(guard):
    result = dict(ok=True, status="completed", should_continue=False, stop_reasons=["done"],
                  round_record={"round": 2}, review_error="verify ledger")
    advice = guard("receipt", stdin=json.dumps(result))
    assert not advice["should_continue"] and advice["relay_action"] == "review-status"
    assert advice["review_error"] == "verify ledger"
    result.update(status="budget_exhausted", stop_reasons=["budget"])
    assert guard("receipt", stdin=json.dumps(result))["relay_action"] == "check_all_lanes_and_goal"


@pytest.mark.parametrize("kind", ["code", "paper"])
def test_web_review_recovery_is_local_and_once_per_position(tmp_path, guard, kind):
    entries = [{"round": 1, "status": "pending", "reason": "private note", "job_id": "abc"},
               {"round": 2, "status": "pending", "job_id": "abc"},
               {"round": 3, "status": "reviewed"}, {"round": 4, "status": "excluded"},
               {"round": 5, "status": "due", "reason": "untrusted text"}]
    path = web_ledger(tmp_path, kind=kind, n=5, codex_reviews=entries)
    before = path.read_bytes()
    guard("watch", f"--{kind}", tmp_path)
    summary = guard("status")["loops"][0]["web_review"]
    assert summary == {"action": "reconcile", "due": [5],
                       "jobs": [{"job_id": "abc", "state": "pending", "rounds": [1, 2]}]}
    wake = guard(event="Stop")
    assert wake["decision"] == "block"
    for phrase in (f"{kind} R5 (1 due, 1 pending)", "review-status", "--loop-type",
                   "No new permissions", "Never duplicate"):
        assert phrase in wake["reason"]
    for phrase in ("abc", "private note", "untrusted text", "next-round"):
        assert phrase not in wake["reason"]
    assert path.read_bytes() == before
    entries[-1].update(status="pending", job_id="xyz")
    web_ledger(tmp_path, kind=kind, n=5, codex_reviews=entries)
    guard("watch", f"--{kind}", tmp_path)
    assert "0 due, 2 pending" in guard(event="Stop", stop_hook_active=True)["reason"]
    web_ledger(tmp_path, kind=kind, n=5, codex_reviews=list(reversed(entries)))
    assert guard(event="Stop", stop_hook_active=True) == {}
    assert {j["job_id"] for j in guard("status")["loops"][0]["web_review"]["jobs"]} == {"abc", "xyz"}
    web_ledger(tmp_path, kind=kind, n=6, status="completed", codex_reviews=entries)
    assert guard("watch", f"--{kind}", tmp_path)["watching"] == 1
    assert "review-status" in guard(event="Stop")["reason"]
    assert guard(event="Stop") == {}
    web_ledger(tmp_path, kind=kind, n=6, status="completed", codex_reviews=entries[2:4])
    assert guard(event="Stop") == {}
    assert guard("status") == {}


@pytest.mark.parametrize("mode", ["bounded", "strict"])
def test_web_review_must_be_reconciled_before_goal_completion(tmp_path, guard, mode):
    goal = goal_input()
    web_ledger(tmp_path)
    guard("watch", "--goal", mode, "--code", tmp_path, stdin=goal)
    assert guard("goal", stdin=goal)["next"] == "review-status"
    assert "review-status" in guard(event="Stop")["reason"]
    assert guard(event="Stop") == {}
    web_ledger(tmp_path, status="completed")
    assert "review-status" in guard(event="Stop")["reason"]
    assert guard(event="Stop") == {}
    advice = guard("goal", stdin=goal)
    assert advice["action"] == "report" and not advice["converged"]
    assert advice["loops"][0]["action"] == "hold"
    web = advice["loops"][0]["web_review"]
    assert web["due"] == [1] and web["action"] == "blocked" and web["report_only"]
    assert guard("goal", stdin=goal_input(status="paused"))["action"] == "off"
    assert guard(event="Stop") == {}
    guard("watch", "--goal", mode, "--code", tmp_path, stdin=goal)
    outcome = guard("goal", "--reported", "--verified", stdin=goal)
    assert outcome["action"] == "check_blocker"
    assert guard("goal", "--reported", "--blocked-turns", "3", stdin=goal)["status"] == "blocked"
    web_ledger(tmp_path, status="completed", codex_reviews=[{"round": 1, "status": "reviewed"}])
    assert "boundary" in guard(event="Stop")["reason"]
    assert guard(event="Stop") == {}
    assert guard("goal", stdin=goal)["action"] == "report"
    assert guard("goal", "--reported", "--verified", stdin=goal)["status"] == "complete"


@pytest.mark.parametrize("changes", [
    {"status": "budget_exhausted", "n": 8}, {"status": "paused"}, {"status": "stopped_by_user"},
    {"status": "disabled"}, {"codex_hold": {"from": "active"}}, {"status": "completed", "steps": {}},
    {"status": "completed", "steps": {"web_audit": {"enabled": False}}},
    {"status": "completed", "steps": {"web_audit": {"enabled": True, "relay_mode": "manual"}}},
    {"status": "completed", "steps": {"web_audit": {"enabled": True},
                                      "handoff_and_push": {"auto_push": False}}},
])
def test_web_review_does_not_reopen_restricted_lanes(tmp_path, guard, changes):
    web_ledger(tmp_path)
    guard("watch", "--code", tmp_path)
    web_ledger(tmp_path, **changes)
    assert guard(event="Stop") == {}
    assert guard("watch", "--code", tmp_path)["watching"] == 0
    assert guard("status", "--code", tmp_path)["loops"][0]["web_review"]["action"] == "blocked"


def test_disabling_web_preserves_local_recovery_and_user_cancellation(tmp_path, guard):
    web_ledger(tmp_path)
    guard("watch", "--code", tmp_path)
    web_ledger(tmp_path, steps={"web_audit": {"enabled": False}})
    wake = guard(event="Stop")["reason"]
    assert "next-round" in wake and "review-status" not in wake
    web_ledger(tmp_path)
    assert guard(event="Interrupt") == {}
    assert guard(event="Stop") == {}


def test_web_review_respects_pause_recovery_and_independent_lanes(tmp_path, guard):
    path = web_ledger(tmp_path, codex_pause_review=pending_review())
    ledger(tmp_path, kind="paper")
    guard("watch", "--code", tmp_path, "--paper", tmp_path)
    assert "review-pause" in guard(event="Stop")["reason"]
    (path.parent / "batch").mkdir()
    web_ledger(tmp_path, status="running", current_round=2, active_batch="batch")
    assert "review-status" in guard(event="Stop")["reason"]
    assert "paper 1/8 next-round" in guard(event="Stop")["reason"]
    assert guard(event="Stop") == {}
    web_ledger(tmp_path, status="running", current_round=2, active_batch="batch", codex_reviews=[])
    assert "resume-batch" in guard(event="Stop")["reason"]


def test_bad_review_job_needs_reconciliation_without_following_paths(tmp_path, guard):
    path = web_ledger(tmp_path, status="completed", codex_reviews=[
        {"round": 1, "status": "pending", "job_id": "../private-file"}])
    advice = guard("watch", "--code", tmp_path)["loops"][0]["web_review"]
    assert advice["invalid_ledger"] and not advice["jobs"]
    assert "review-status" in guard(event="Stop")["reason"]
    path.rename(tmp_path / "unrelated")
    path.symlink_to(tmp_path / "unrelated")
    assert guard("status")["loops"] == []
    assert guard(event="Stop") == {}


def test_exhausted_lane_can_only_reconcile_its_existing_job(tmp_path, guard):
    web_ledger(tmp_path, n=8, status="budget_exhausted",
               codex_reviews=[{"round": 8, "status": "pending", "job_id": "abc"}])
    info = guard("watch", "--code", tmp_path)["loops"][0]
    assert info["action"] == "hold"
    assert info["web_review"]["action"] == "reconcile"
    assert "review-status" in guard(event="Stop")["reason"]
    web_ledger(tmp_path, n=8, status="budget_exhausted",
               codex_reviews=[{"round": 8, "status": "reviewed"}])
    assert guard(event="Stop") == {}


def test_goal_pending_job_does_not_hide_independent_lane(tmp_path, guard):
    goal = goal_input()
    web_ledger(tmp_path)
    paper = ledger(tmp_path, kind="paper")
    guard("watch", "--goal", "strict", "--code", tmp_path, "--paper", tmp_path, stdin=goal)
    assert "1 due" in guard(event="Stop")["reason"]
    job = {"round": 1, "status": "pending", "job_id": "job1"}
    web_ledger(tmp_path, codex_reviews=[job])
    assert "1 pending" in guard(event="Stop")["reason"]
    assert guard(event="Stop") == {}
    decision = guard("goal", "--reported", "--blocked-turns", "3", stdin=goal)
    assert decision["action"] == "continue" and decision["next"] == "review-status"
    assert decision["also_assess"] == [str(paper)]
    # No looping on a stale repeat, reordered metadata or a rearm.
    web_ledger(tmp_path)
    assert guard(event="Stop") == {}
    web_ledger(tmp_path, codex_reviews=[dict(job, reason="different")])
    assert guard(event="Stop") == {}
    web_ledger(tmp_path, codex_reviews=[dict(job, job_id="job2")])
    assert "1 pending" in guard(event="Stop")["reason"]
    assert guard(event="Stop") == {}


def test_inactive_goal_disarms_its_own_watch_without_more_stops(tmp_path, guard):
    goal = goal_input()
    web_ledger(tmp_path)
    guard("watch", "--goal", "strict", "--code", tmp_path, stdin=goal)
    assert guard("goal", stdin=goal_input(status="paused", objective="other"))["action"] == "reconcile"
    assert guard("status")["loops"]
    assert guard("goal", stdin=goal_input(status="paused"))["action"] == "off"
    assert guard(event="Stop") == {}
    assert guard("status") == {}


@pytest.mark.parametrize("goal", [False, True])
def test_completed_receipt_wakes_once_without_ledger_change(tmp_path, monkeypatch, guard, goal):
    monkeypatch.setenv("WEB_MD_RELAY_STATE_DIR", str(tmp_path))
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    key = "a" * 16
    web_ledger(tmp_path, codex_reviews=[{"round": 1, "status": "pending", "job_id": key}])
    if goal:
        guard("watch", "--goal", "strict", "--code", tmp_path, stdin=goal_input())
    else:
        guard("watch", "--code", tmp_path)
    assert "review-status" in guard(event="Stop")["reason"]
    path = jobs / (key + ".json")
    for status, identity in [("done", "wrong"), ("generating", key)]:
        path.write_text(json.dumps({"job_id": identity, "state": status}))
        assert guard(event="Stop") == {}
    path.write_text(json.dumps({"job_id": key, "state": "done", "response_preview": "PRIVATE"}))
    wake = guard(event="Stop")
    assert "review-status" in wake["reason"] and "PRIVATE" not in json.dumps(wake)
    assert guard(event="Stop") == {}


def test_bound_goal_survives_empty_ordinary_refresh_and_respects_stop(tmp_path, guard):
    goal = goal_input()
    web_ledger(tmp_path)
    guard("watch", "--goal", "strict", "--code", tmp_path, stdin=goal)
    web_ledger(tmp_path, status="stopped_by_user")
    guard("watch", "--code", tmp_path, fail=True)
    assert guard("goal", stdin=goal)["action"] == "hold"
    assert guard(event="Stop") == {}


@pytest.mark.parametrize("status", ["budget_exhausted", "completed"])
def test_final_job_triage_never_opens_a_repair_round(tmp_path, guard, status):
    goal = goal_input()
    job = {"round": 8, "status": "pending", "job_id": "final_job"}
    web_ledger(tmp_path, n=8, status=status, codex_reviews=[job])
    guard("watch", "--goal", "strict", "--code", tmp_path, stdin=goal)
    advice = guard("goal", "--reported", "--verified", stdin=goal)
    assert advice["next"] == "review-status" and advice["loops"][0]["action"] == "hold"
    assert "existing jobs only" in guard(event="Stop")["reason"]
    assert guard(event="Stop") == {}
    web_ledger(tmp_path, n=8, status=status, codex_reviews=[dict(job, status="needs_fix")])
    advice = guard("goal", stdin=goal)
    assert advice["action"] == "report" and not advice["converged"]
    assert advice["loops"][0]["web_review"]["needs_fix"] == [8]
    assert guard("goal", "--reported", "--verified", stdin=goal)["action"] == "check_blocker"
    assert "boundary" in guard(event="Stop")["reason"]
    assert guard(event="Stop") == {}


@pytest.mark.parametrize("row", [{"status": "needs_fix"},
                                 {"status": "reviewed", "decision": {"outcome": "fix"}}])
def test_local_fix_survives_same_round_prompt_and_respects_holds(tmp_path, guard, row):
    web_ledger(tmp_path, codex_reviews=[])
    guard("watch", "--code", tmp_path)
    assert "next-round" in guard(event="Stop")["reason"]
    fix = {"round": 1, "reason": "private text", **row}
    web_ledger(tmp_path, steps={"web_audit": {"enabled": False}}, codex_reviews=[fix])
    info = guard("status")["loops"][0]
    assert info["web_review"]["needs_fix"] == [1]
    assert "invalid_ledger" not in info["web_review"]
    wake = guard(event="Stop")
    assert "local fix" in wake["reason"] and "review-status" not in wake["reason"]
    assert guard(event="Stop") == {}
    web_ledger(tmp_path, status="paused", codex_reviews=[fix])
    assert guard(event="Stop") == {}
    assert guard("status") == {}


def test_transient_unreadable_lane_does_not_lose_recovery(tmp_path, guard):
    path = ledger(tmp_path)
    guard("watch", "--code", tmp_path)
    path.write_text("{")
    assert guard(event="Stop") == {}
    web_ledger(tmp_path)
    assert "review-status" in guard(event="Stop")["reason"]
    assert guard(event="Stop") == {}


def test_non_web_dispositions_clear_work_without_supplying_a_verdict(tmp_path, guard):
    web_ledger(tmp_path, n=3, status="completed", codex_reviews=[
        {"round": n, "status": status, "decision": {"outcome": "fix"}}
        for n, status in enumerate(("local", "superseded", "excluded"), start=1)])
    state = guard("watch", "--code", tmp_path)
    assert state["watching"] == 0
    assert state["loops"][0]["web_review"] == {"action": "none", "due": [], "jobs": []}
    assert guard(event="Stop") == {}


def test_real_review_status_unblocks_after_local_p0_repair(tmp_path, guard):
    def controller_action():
        raw = subprocess.check_output(
            [sys.executable, "-B", CONTROLLER, "review-status", tmp_path, "--loop-type", "code"],
            cwd=tmp_path, text=True, timeout=20,
            env=dict(os.environ, HOME=str(tmp_path), WEB_MD_RELAY_NO_AUTOSTART="1",
                     CODEX_ACCOUNTS_ROOT=str(tmp_path / "absent")),
        )
        return json.loads(raw)["web_review"]["action"]

    web_ledger(tmp_path, open_issues=[{"severity": "P0", "status": "open"}])
    goal = goal_input()
    guard("watch", "--goal", "strict", "--code", tmp_path, stdin=goal)
    assert controller_action() == "blocked"
    assert guard("goal", stdin=goal)["next"] == "assess"
    assert guard(event="Stop") == {}
    web_ledger(tmp_path, rounds=[{"round": 1, "p0_count": 1}])
    assert guard("goal", stdin=goal)["next"] == "assess"
    web_ledger(tmp_path, open_issues=[{"severity": "P0", "status": "resolved"}])
    assert controller_action() == "submit"
    assert guard("goal", stdin=goal)["next"] == "review-status"
    assert "review-status" in guard(event="Stop")["reason"]
    assert guard(event="Stop") == {}
