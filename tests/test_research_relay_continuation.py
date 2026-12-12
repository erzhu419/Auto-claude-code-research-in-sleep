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
    assert guard("status") == {}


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
    assert decision["action"] == "update_goal" and decision["status"] == "complete"
    assert not decision["converged"]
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
