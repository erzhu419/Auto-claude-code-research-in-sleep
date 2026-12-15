"""Exercise private campaign state, real file locks and disposable project ledgers."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
from threading import Barrier
import time
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-servers" / "web-md-relay"))
import loop_controller as controller  # noqa: E402
import relay_campaign as campaign  # noqa: E402


@pytest.fixture(autouse=True)
def private_home(tmp_path, monkeypatch):
    home = tmp_path / "temporary home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    assert campaign.directory().is_relative_to(home)
    assert not campaign.registered()


def lane(tmp_path, name="primary", *, status="active", gate="scope", **updates):
    root = tmp_path / name
    batch = "03_diagnosis/batch_001_probe"
    (root / "workflow" / batch).mkdir(parents=True)
    st = dict(loop_id=f"loop_{name}", loop_type="code", wsl_project_root=str(root), status=status,
              termination={"max_rounds": 8}, current_round=1, active_batch=batch,
              rounds=[{"round": 1, "verdict": "milestone_passed", "summary": "Initial pair verified."}],
              open_issues=[], last_stop_reasons=["Initial check completed."])
    if status == "paused":
        st["codex_hold"] = {"from": "active", "decision": "pause", "pause_review": {"gate": gate}}
    st.update(updates)
    controller.save_state(root, st)
    return dict(root=str(root), kind="code", cwd=str(tmp_path), loop_id=st["loop_id"],
                thread=str(uuid4()), anchor=str(uuid4()), group="paired-checks",
                objective="Check both parsers.", scope="Archived examples only.",
                criteria="Both paired signs match.", pivot="Inspect the second parser.",
                authority="User authorized both offline checks.", max_rounds=6, offset=3)


def ledger(spec):
    return controller.state_path(Path(spec["root"]), spec["kind"])


@pytest.mark.parametrize("kind,skill", [("code", "$research-relay-workflow"), ("paper", "$paper-writing-relay")])
def test_wake_uses_lane_skill_without_rewriting_existing_goal(tmp_path, kind, skill):
    fresh = lane(tmp_path, loop_type=kind)
    prior = lane(tmp_path, "prior", loop_type=kind)
    fresh["kind"] = prior["kind"] = kind
    prior["existing_goal"] = "$research-relay-workflow keep the exact original Goal"
    campaign.register([fresh, prior])
    assert campaign.for_thread(fresh["thread"])["wake_prompt"].startswith(skill + " ")
    assert campaign.for_thread(prior["thread"])["wake_prompt"] == prior["existing_goal"]


@pytest.mark.parametrize("status,gate", [("completed", None), ("paused", "dependency"), ("paused", "scope")])
def test_activate_once_from_the_exact_registered_boundary(tmp_path, status, gate):
    spec = lane(tmp_path, status=status, gate=gate)
    path = ledger(spec)
    original = path.read_bytes()
    old = json.loads(original)
    pointer = path.parent / "loop_active.json"
    pointer.write_text('{"active_loop_type":"paper"}')
    campaign.register([spec])
    campaign.activate(spec["thread"])
    st = json.loads(path.read_bytes())
    assert st["status"] == "active" and st["codex_reassess"] and "codex_hold" not in st
    assert st["rounds"] == old["rounds"] and st["current_round"] == old["current_round"]
    prior = st["campaign_transitions"][-1]
    assert prior["status"] == status and prior["codex_hold"] == old.get("codex_hold")
    assert prior["authority"] == spec["authority"]
    assert prior["objective_id"] == campaign.for_thread(spec["thread"])["objective_id"]
    assert json.loads(pointer.read_bytes())["active_loop_type"] == "paper"
    with pytest.raises(ValueError):
        campaign.activate(spec["thread"])
    # A checkout restore must not restore the one-time migration permission.
    path.write_bytes(original)
    with pytest.raises(ValueError):
        campaign.activate(spec["thread"])
    assert path.read_bytes() == original


@pytest.mark.parametrize("patch", [
    {"status": "stopped_by_user"}, {"status": "disabled"}, {"stopped_at": "earlier"},
    {"human_hold": True}, {"stop_reason": "user stop"}, {"codex_pause_review": {"round": 2}},
    {"campaign_verified": "already accepted"}, {"status": "active"},
    {"current_round": 2}, {"campaign_pause_anchor": "newer authorization"},
    {"gate": "permission"}, {"gate": "safety"}, {"gate": "strategic_fork"},
    {"gate": "resources"}, {"gate": "no_viable_pivot"},
    {"codex_hold": {"from": "running", "decision": "pause", "pause_review": {"gate": "scope"}}},
    {"status": "completed", "rounds": [{"round": 1, "verdict": "code_stage_complete"}]},
])
def test_activation_preserves_other_stops(tmp_path, patch):
    spec = lane(tmp_path, **{"status": "paused", **patch})
    campaign.register([spec])
    before = ledger(spec).read_bytes()
    with pytest.raises(ValueError):
        campaign.activate(spec["thread"])
    assert ledger(spec).read_bytes() == before


@pytest.mark.parametrize("case", ["edited", "suspended", "exhausted"])
def test_activation_rechecks_snapshot_permission_and_remaining_allowance(tmp_path, case):
    spec = lane(tmp_path, status="completed")
    if case == "exhausted":
        spec["max_rounds"] = 4
    campaign.register([spec])
    if case == "edited":
        st = json.loads(ledger(spec).read_bytes())
        st["last_human_note"] = "Newer guidance arrived after registration."
        controller.save_state(Path(spec["root"]), st)
    if case == "suspended":
        campaign.suspend(spec["thread"], "interrupt")
    before = ledger(spec).read_bytes()
    with pytest.raises(ValueError):
        campaign.activate(spec["thread"])
    assert ledger(spec).read_bytes() == before


def open_round(spec, barrier=None):
    """Mirror controller lock order and publish the reservation before releasing either lock."""
    root = Path(spec["root"])
    with controller.loop_state_lock(root, "code"):
        st = controller.load_state(root, "code")
        if barrier is not None:
            assert campaign.lookup(root, "code", st)["remaining"] == 1
            barrier.wait(timeout=5)
        with campaign.admission(root, "code", st):
            if barrier is not None:
                time.sleep(0.05)  # Let the other contender reach admission before the write.
            controller._allocate_batch(root, st, st["current_round"] + 1, "comparison")
            controller.save_state(root, st)


def test_two_lanes_compete_for_one_slot(tmp_path):
    lanes = [lane(tmp_path, name) for name in ("alpha", "beta")]
    campaign.register(lanes)
    barrier = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [pool.submit(open_round, spec, barrier) for spec in lanes]
        failures = [job.exception(timeout=10) for job in attempts]
    assert failures.count(None) == 1 and sum(isinstance(e, ValueError) for e in failures) == 1
    for spec, error in zip(lanes, failures):
        row = campaign.for_thread(spec["thread"])
        assert (row["used"], row["remaining"]) == (6, 0)
        st = json.loads(ledger(spec).read_bytes())
        if error is None:
            assert (st["status"], st["current_round"]) == ("running", 2)
            assert row["action"] in {"continue", "reassess"}
        else:
            assert (st["status"], st["current_round"]) == ("active", 1)
            assert row["action"] == "budget"


@pytest.mark.parametrize("rollback", ["running", "recorded", "reopen_recorded", "rewrite_recorded"])
def test_restoring_a_lane_cannot_refund_its_shared_slot(tmp_path, rollback):
    owner, peer = lane(tmp_path, "owner"), lane(tmp_path, "peer")
    campaign.register([owner, peer])
    before = ledger(owner).read_bytes()
    open_round(owner)
    running = ledger(owner).read_bytes()
    if rollback != "running":
        root = Path(owner["root"])
        with controller.loop_state_lock(root, "code"):
            entry = campaign.for_thread(owner["thread"])
            st = json.loads(running)
            st["rounds"].append({"round": 2, "verdict": "needs_targeted_fix"})
            st["status"] = "budget_exhausted"
            controller.save_state(root, st)
            campaign.checkpoint(entry)
    assert campaign.for_thread(peer["thread"])["remaining"] == 0
    if rollback == "rewrite_recorded":
        st["rounds"][-1]["verdict"] = "milestone_passed"
        controller.save_state(root, st)
    else:
        ledger(owner).write_bytes(running if rollback == "reopen_recorded" else before)
    with pytest.raises(ValueError):
        campaign.for_thread(peer["thread"])
    with pytest.raises(ValueError):
        open_round(peer)
    assert json.loads(ledger(peer).read_bytes())["current_round"] == 1


@pytest.mark.parametrize("broken", ["local", "peer"])
def test_user_interrupt_survives_unreadable_ledger(tmp_path, broken):
    owner, peer = lane(tmp_path, "owner"), lane(tmp_path, "peer")
    campaign.register([owner, peer])
    path = ledger(owner if broken == "local" else peer)
    data = path.read_bytes()
    path.write_bytes(b"{")
    with pytest.raises(ValueError):
        campaign.for_thread(owner["thread"])
    campaign.suspend(owner["thread"], "interrupt")
    row = campaign.enrollment(owner["thread"])
    assert row["state"] == "suspended" and row["suspended_by"] == "interrupt"
    assert campaign.enrollment(peer["thread"])["state"] == "active"
    path.write_bytes(data)
    assert campaign.for_thread(owner["thread"])["action"] == "stop"
    with pytest.raises(ValueError):
        open_round(owner)


@pytest.mark.parametrize("case", [
    "verified", "missing", "corrupt", "modified", "unverified", "cross_batch",
    "wrong_objective", "wrong_round", "wrong_criteria", "unresolved", "no_support", "stage_only",
])
def test_parent_acceptance_binds_verified_evidence(tmp_path, case):
    spec = lane(tmp_path)
    campaign.register([spec])
    open_round(spec)
    entry = campaign.for_thread(spec["thread"])
    st = json.loads(ledger(spec).read_bytes())
    workflow = ledger(spec).parent
    batch = workflow / st["active_batch"]
    report = batch / "campaign_completion.json"
    evidence = batch / "paired.csv"
    evidence.write_text("input,output\n-7,-7\n7,7\n")
    proof = dict(objective_id=entry["objective_id"], criteria=spec["criteria"], round=2, parent_complete=True,
                 finding="Both signs are preserved.", unresolved=[], evidence_sha256=controller.compute_file_sha256(evidence))
    proof.update({"wrong_objective": {"objective_id": "another goal"}, "wrong_round": {"round": 1},
                  "wrong_criteria": {"criteria": "A weaker test."}, "unresolved": {"unresolved": ["missing input"]},
                  "stage_only": {"parent_complete": False}}.get(case, {}))
    report.write_text("{" if case == "corrupt" else json.dumps(proof))
    records = controller.collect_and_verify_evidence(
        [str(report), str(evidence)], [], active_batch_dir=batch, workflow_dir=workflow)
    if case == "missing":
        report.unlink()
    elif case == "modified":
        report.write_text(json.dumps({**proof, "finding": "Edited after hashing."}))
    elif case == "no_support":
        records.pop()
    elif case == "unverified":
        records[1]["verified"] = False
    elif case == "cross_batch":
        records[1]["cross_batch_violation"] = True
    result = campaign.can_complete(entry, st, dict(round=2, goal_achieved=True, evidence_files=records))
    assert result is (case == "verified")
    assert st.get("campaign_verified") == (entry["objective_id"] if result else None)


@pytest.mark.parametrize("case", ["milestone", "proposed", "unreviewed", "stale", "blocked",
                                  "direction", "duplicate", "nested_proposal", "case_milestone", "eligible"])
def test_continuous_goal_checks_for_remaining_actions(tmp_path, case):
    spec = dict(lane(tmp_path), wake_enabled=True)
    campaign.register([spec])
    open_round(spec)
    entry = campaign.for_thread(spec["thread"])
    st = campaign._load(entry)
    batch = ledger(spec).parent / st["active_batch"]
    report, evidence = batch / "campaign_completion.json", batch / "raw.csv"
    evidence.write_text("x,y\n3,4")
    alternative = dict(task="Run the exclusion check", outcome="tested", evidence="see table")
    frontier = dict(digest=entry["digest"], feasible_next_steps=[],
                    alternatives=[alternative, dict(alternative, task="Repeat on archived inputs")])
    if case == "proposed":
        frontier["feasible_next_steps"].append("Check missing cases")
    if case == "nested_proposal":
        frontier["proposed_next_steps"] = ["Check missing cases"]
    if case == "stale":
        frontier["digest"] = "abc"
    if case == "blocked":
        alternative["outcome"] = "blocked"
    if case == "duplicate":
        frontier["alternatives"][1] = alternative
    proof = dict(objective_id=entry["objective_id"], criteria=entry["criteria"], round=2,
                 parent_complete=True, finding="Finished the first check", unresolved=[],
                 evidence_sha256=controller.compute_file_sha256(evidence))
    if case != "unreviewed":
        proof["frontier_review"] = frontier
    report.write_text(json.dumps(proof))
    records = [dict(verified=True,sha256=controller.compute_file_sha256(f)) for f in (evidence, report)]
    ok = campaign.can_complete(entry, st, dict(round=2, goal_achieved=True, evidence_files=records,
        new_direction_proposed=case=="direction", verdict={"milestone": "milestone_passed",
            "case_milestone": " MILESTONE_PASSED "}.get(case, "pass")))
    assert ok == (case=="eligible")
    if ok:
        st.update(status="completed", rounds=st["rounds"]+[{"round":2}])
        controller.save_state(Path(entry["root"]), st)
        complete = campaign.for_thread(spec["thread"])
        kwargs = dict(digest=complete["digest"], question="Check missed cases", authority=spec["authority"],
                      existing_scope=True)
        campaign.follow_up(spec["thread"], **kwargs)
        new = campaign.for_thread(spec["thread"])
        assert new["action"] == "reassess" and new["wake_prompt"] == entry["wake_prompt"]
        assert new["remaining"] == complete["remaining"] and campaign._load(new)["rounds"] == st["rounds"]
        with pytest.raises(ValueError):
            campaign.follow_up(spec["thread"], **kwargs)


@pytest.mark.parametrize("gate", ["dependency", "scope", "no_viable_pivot"])
def test_missing_evidence_for_a_single_claim_cannot_end_an_entire_line(gate):
    entry=dict(wake_enabled=True,digest="reviewed")
    review=dict(boundary="external_dependency", digest="reviewed", question="Missing new inputs",
                alternatives=[dict(task=t, outcome="tested", evidence="table 1") for t in ("A","B")])
    plan=dict(pause_review=dict(gate=gate),campaign_review=review)
    assert campaign.review_pause(entry,plan)
    review.update(blocked_claim="Fresh transfer", why_all_paths_blocked="No untouched inputs",
                  feasible_next_steps=["Check a single fixed tree across all folds"])
    assert campaign.review_pause(entry,plan)
    review["feasible_next_steps"]=[]
    assert not campaign.review_pause(entry,plan)
    assert not campaign.review_pause(entry,dict(pause_review=dict(gate="safety")))


@pytest.mark.parametrize("variant", ["ok","wrong_sender","different_text","newer_turn","user_hold","exhausted","wrong_parent"])
def test_confirm_delegation_requires_exact_receipt_and_approved_coordinator(tmp_path, monkeypatch, variant):
    import hashlib
    source = str(uuid4())
    spec = dict(lane(tmp_path, status="paused", gate="dependency"), wake_enabled=True, coordinator=source)
    if variant=="exhausted":
        spec["max_rounds"]=4
    st=json.loads(ledger(spec).read_bytes())
    st["campaign_pause_anchor"]=spec["anchor"]
    st["codex_hold"]["campaign_review"]={"boundary":"external_dependency"}
    if variant=="user_hold":
        st["human_hold"]=True
    controller.save_state(Path(spec["root"]),st)
    campaign.register([spec])
    thread=spec["thread"]
    monkeypatch.setenv("CODEX_THREAD_ID",source)
    turn=str(uuid4())
    rollout=Path.home()/".codex"/"sessions"/"rollout.jsonl"
    rollout.parent.mkdir(parents=True)
    issuer=source if variant!="wrong_sender" else str(uuid4())
    records=[dict(type="session_meta",payload=dict(id=thread)),
             dict(type="event_msg",payload=dict(type="task_started",turn_id=turn,
                  turn_attribution=dict(turn_trigger="app_tool_send_message"))),
             dict(type="response_item",payload=dict(type="function_call_output",name="send_message_to_thread",
                  output=f"<codex_delegation><source_thread_id>{issuer}</source_thread_id>"
                         "<input>Check the offline control.</input></codex_delegation>"))]
    if variant=="newer_turn":
        records.append(dict(type="event_msg",payload=dict(type="task_started",turn_id=str(uuid4()))))
    rollout.write_text("".join(json.dumps(r)+"\n" for r in records))
    before=campaign.for_thread(thread)
    original_ledger=ledger(spec).read_bytes()
    message=b"changed" if variant=="different_text" else b"Check the offline control."
    args=(thread,turn,rollout,"not-current" if variant=="wrong_parent" else before["digest"],
          hashlib.sha256(message).hexdigest())
    if variant=="ok":
        campaign.acknowledge_delegation(*args)
        after=campaign.for_thread(thread)
        assert after["anchor"]==turn and after["action"]=="hold"
        assert after["revision"]==before["revision"]+1
        assert after["remaining"]==before["remaining"] and after["wake_prompt"]==before["wake_prompt"]
    with pytest.raises(ValueError):
        campaign.acknowledge_delegation(*args)
    assert ledger(spec).read_bytes()==original_ledger
    if variant!="ok":
        assert before==campaign.for_thread(thread)
