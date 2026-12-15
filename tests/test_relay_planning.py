"""Black-box checks for the Codex planner, including restart between every command."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


CONTROLLER = Path(__file__).resolve().parents[1] / "mcp-servers/web-md-relay/loop_controller.py"


class Relay:
    def __init__(self, tmp_path, kind="code", limit=4):
        self.root = tmp_path / "offline worktree"
        self.root.mkdir()
        self.kind = kind
        self.env = dict(os.environ, HOME=str(tmp_path), CODEX_ACCOUNTS_ROOT=str(tmp_path / "absent"),
                        WEB_MD_RELAY_NO_AUTOSTART="1")
        self.workflow = self.root / "workflow"
        self.ledger = self.workflow / f"loop_state_{kind}.json"
        self.call("configure", "--max-rounds", str(limit), "--no-codex", "--no-web",
                  "--no-auto-push", "--codex-account-mode", "off", "--no-backup-auto-redeem")

    def call(self, command, *args, payload=None, reject=False):
        before = self.ledger.read_bytes() if reject else None
        result = subprocess.run(
            [sys.executable, "-B", CONTROLLER, command, self.root, "--loop-type", self.kind, *args],
            cwd=self.root, env=self.env, input=json.dumps(payload) if payload else "",
            text=True, capture_output=True, timeout=20,
        )
        if reject:
            assert self.ledger.read_bytes() == before
            if result.returncode == 0:
                reply = json.loads(result.stdout)
                assert reply.get("action") == "hold" or reply.get("ok") is False
            else:
                assert "Traceback" not in result.stderr and "usage:" not in result.stderr
            return
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    @property
    def state(self):
        return json.loads(self.ledger.read_bytes())

    def proposal(self, **edits):
        snapshot = self.call("assess")
        fields = dict(
            digest=snapshot["digest"], decision="continue", hypothesis="uncertain",
            gain="new" if self.state["rounds"] else "initial",
            findings="A negative input lost its sign in the archived pair.",
            plan_review="The old check only exercised positive inputs.",
            question="Which conversion dropped the sign?",
            approach="signed-input-replay", task="Trace -7 and +7 through conversion.",
            rationale="The pair isolates sign handling.", avoid="Do not collect new data.",
            acceptance="Both traces retain the original sign.", stop="Stop at the first mismatch.",
            budget="Two archived rows, no new calls.",
        )
        return {**fields, **edits}

    def record(self, n, summary, *args):
        return self.call("record-round", "--round", str(n), "--verdict", "needs_targeted_fix",
                         "--not-goal-achieved", "--summary", summary, *args)

    def confirm_pause(self, proposal):
        snap = self.call("assess")
        return {**proposal, "digest": snap["digest"], "pause_review": {
            "proposal_digest": snap["pause_review"]["proposal_digest"],
            "gate": "scope",
            "constraint": "The user authorized archived rows from the primary parser only.",
            "evidence": "Both authorized sign traces passed. Row 4 belongs to a different parser.",
            "resume_when": "The user includes the secondary parser in the comparison.",
            "local_check": {"task": "Replay the primary pair", "barrier": "exhausted",
                            "why": "Both signs were verified against the archive."},
            "pivot": {"task": "Compare the secondary parser", "barrier": "outside_scope",
                      "why": "Row 4 is excluded by the frozen cohort."},
        }}


@pytest.mark.parametrize("kind", ["code", "paper"])
def test_fresh_assessment_then_refresh_same_batch(tmp_path, kind):
    relay = Relay(tmp_path, kind)
    assert relay.call("assess")["action"] == "plan"
    old = relay.proposal()
    (relay.workflow / "ROADMAP.md").write_text("Only archived signed rows may be used.")
    relay.call("plan-round", payload=old, reject=True)
    plan = relay.proposal()
    assert plan["digest"] != old["digest"]
    relay.call("plan-round", payload={**plan, "acceptance": " "}, reject=True)
    opened = relay.call("plan-round", payload=plan)
    assert (opened["status"], opened["round"]) == ("running", 1)
    relay.call("plan-round", payload=plan, reject=True)
    path = Path(opened["prompt_injection_md"])
    first = path.read_text()
    skill = "paper-writing-relay" if kind == "paper" else "research-relay-workflow"
    assert f"${skill}" in first
    assert "research-status" not in first and "research-apply" not in first
    assert "Independent Web review" not in first and "review-submit" not in first
    for key in ("findings", "question", "task", "acceptance", "avoid", "budget", "stop"):
        assert plan[key] in first
    batch = relay.state["active_batch"]
    running = relay.call("assess")
    assert running["action"] == "refresh"
    (path.parent / "review.md").write_text("Rows 4 and 5 use a different parser.")
    relay.call("plan-round", payload={**plan, "digest": running["digest"]}, reject=True)
    update = relay.proposal(findings="The reviewer identified a second parser.",
                            task="Check archived rows 4 and 5 in the second parser.")
    refreshed = relay.call("plan-round", payload=update)
    assert refreshed["round"] == 1 and relay.state["active_batch"] == batch
    assert relay.state["rounds"] == []
    current = Path(refreshed["prompt_injection_md"]).read_text()
    assert f"${skill}" in current and "research-apply" not in current
    assert current != first and update["task"] in current and update["findings"] in current


def test_recorded_evidence_binds_next_prompt_and_budget(tmp_path):
    relay = Relay(tmp_path, limit=2)
    first = relay.call("plan-round", payload=relay.proposal())
    evidence = Path(first["prompt_injection_md"]).parent / "control.csv"
    original = "input,output\n-7,7\n"
    evidence.write_text(original)
    digest = hashlib.sha256(evidence.read_bytes()).hexdigest()
    summary = "Archived controls failed 1 of 2 sign checks."
    args = (1, summary, "--evidence-file", evidence, "--verify-sha256", f"{evidence}={digest}")
    assert relay.record(*args)["should_continue"] is True
    assert relay.record(*args)["idempotent_replay"] is True
    relay.call("plan-round", payload=relay.proposal(), reject=True)
    next_plan = relay.proposal(approach="inspect-parser", task="Locate the absolute value operation.",
                               findings="The paired negatives alone failed on replay.")
    evidence.write_text("input,output\n-7,-7\n")
    relay.call("plan-round", payload=next_plan, reject=True)
    evidence.write_text(original)
    second = relay.call("plan-round", payload=next_plan)
    text = Path(second["prompt_injection_md"]).read_text()
    assert summary in text and next_plan["findings"] in text and next_plan["task"] in text
    assert relay.record(2, "Found a sign-stripping conversion.")["status"] == "budget_exhausted"
    assert relay.call("assess")["action"] == "hold"
    relay.call("plan-round", payload=next_plan, reject=True)
    assert len(relay.state["rounds"]) == 2


def test_refutation_requires_pivot_or_pause_without_spending_round(tmp_path):
    relay = Relay(tmp_path)
    relay.call("plan-round", payload=relay.proposal())
    relay.record(1, "Both sign traces passed. The conversion hypothesis is refuted.")
    plan = relay.proposal(hypothesis="refuted", findings="The conversion preserved both signs.",
                          approach="check-input-source")
    relay.call("plan-round", payload=plan, reject=True)
    pause = {**plan, "decision": "pause"}
    proposed = relay.call("plan-round", payload=pause)
    assert proposed["should_continue"] and proposed["action"] == "review-pause"
    assert proposed["relay_action"] == "assess"
    paused = relay.call("plan-round", payload=relay.confirm_pause(pause))
    assert paused["status"] == "paused"
    assert not paused["should_continue"] and paused["pause_review"]["gate"] == "scope"
    assert relay.call("assess")["action"] == "hold"
    assert relay.state["current_round"] == len(relay.state["rounds"]) == 1


def test_running_pause_requires_refresh_after_explicit_resume(tmp_path):
    relay = Relay(tmp_path)
    relay.call("plan-round", payload=relay.proposal())
    batch = relay.state["active_batch"]
    pause = relay.proposal(decision="pause", rationale="The second parser needs a scope decision.")
    assert relay.call("plan-round", payload=pause)["action"] == "review-pause"
    relay.call("run-cycle", "--skip-codex", "--skip-web", reject=True)
    relay.call("record-round", "--round", "1", "--verdict", "needs_targeted_fix", reject=True)
    assert relay.call("plan-round", payload=relay.confirm_pause(pause))["status"] == "paused"
    relay.call("run-cycle", "--skip-codex", "--skip-web", reject=True)
    assert "codex_pause_review" not in relay.state
    assert relay.call("assess")["action"] == "hold"
    relay.call("resume", "--note", "Inspect both parsers offline.")
    assert relay.state["status"] == "running" and relay.state["active_batch"] == batch
    relay.call("record-round", "--round", "1", "--verdict", "needs_targeted_fix",
               "--not-goal-achieved", reject=True)
    assert relay.call("assess")["action"] == "refresh"
    revision = relay.proposal(task="Compare both parsers offline on the archived pair.")
    assert relay.call("plan-round", payload=revision)["round"] == 1
    result = relay.record(1, "Only the secondary parser lost the sign.")
    assert result["round_record"]["batch"] == batch and len(relay.state["rounds"]) == 1


@pytest.mark.parametrize("kind", ["code", "paper"])
def test_milestone_does_not_stop_campaign_or_spend_round(tmp_path, kind):
    relay = Relay(tmp_path, kind=kind)
    relay.call("plan-round", payload=relay.proposal())
    assert relay.record(1, "Both parallel checks finished.")["should_continue"]
    pause = relay.proposal(decision="pause", stop="Both offline studies are done. Hand back.",
                           task="Summarize the two studies.", approach="handover")
    reply = relay.call("plan-round", payload=pause)
    assert reply["status"] == "active" and reply["should_continue"]
    assert reply["action"] == "review-pause" and "prompt_injection_md" not in reply
    assert relay.state["current_round"] == len(relay.state["rounds"]) == 1
    assert relay.call("assess")["pending_pause"] == relay.state["codex_pause_review"]
    relay.call("plan-round", payload=pause, reject=True)
    relay.call("plan-round", payload=relay.proposal(decision="pause"), reject=True)
    relay.call("next-round", "--gemini-handoff", "--skip-codex-probe", reject=True)
    relay.call("resume", "--note", "skip review", reject=True)
    followup = relay.proposal(decision="pivot", approach="signed-residual",
                              task="Check remaining unmatched residuals on the authorized rows.")
    opened = relay.call("plan-round", payload=followup)
    assert opened["round"] == 2 and opened["status"] == "running"
    assert followup["task"] in Path(opened["prompt_injection_md"]).read_text()
    assert "codex_pause_review" not in relay.state
    assert relay.state["codex_plan"]["reconsidered_pause"] == pause["stop"]


def test_review_binds_proposal_evidence_and_tests_alternatives(tmp_path):
    relay = Relay(tmp_path)
    opened = relay.call("plan-round", payload=relay.proposal())
    batch = relay.state["active_batch"]
    pause = relay.proposal(decision="pause")
    relay.call("plan-round", payload={**pause, "pause_review": {}}, reject=True)
    relay.call("plan-round", payload=pause)
    for patch in ({"gate": "elapsed_time"}, {"gate": "batch_complete"}, {"proposal_digest": "stale"},
                  {"constraint": ""}, {"local_check": None}, {"evidence": " "},
                  {"pivot": {"task": "Check archived input", "barrier": "available", "why": "local"}}):
        review = relay.confirm_pause(pause)
        review["pause_review"].update(patch)
        relay.call("plan-round", payload=review, reject=True)
    review = relay.confirm_pause(pause)
    (relay.workflow / "ROADMAP.md").write_text("New allowed rows from the second parser.")
    relay.call("plan-round", payload=review, reject=True)
    refreshed = relay.call("plan-round", payload=relay.proposal(task="Check the newly authorized rows."))
    assert refreshed["round"] == opened["round"] and relay.state["active_batch"] == batch
    assert relay.state["rounds"] == [] and "codex_pause_review" not in relay.state


def test_user_stop_takes_priority_during_review(tmp_path):
    relay = Relay(tmp_path)
    relay.call("plan-round", payload=relay.proposal(decision="pause"))
    relay.call("stop", "--reason", "Stop at the user's request")
    assert relay.state["status"] == "stopped_by_user"
    assert "codex_pause_review" not in relay.state
    assert relay.call("assess")["action"] == "hold"


def test_plan_tamper_blocks_record_and_refresh_updates_audit_trail(tmp_path):
    relay = Relay(tmp_path)
    opened = relay.call("plan-round", payload=relay.proposal())
    path = Path(opened["prompt_injection_md"])
    path.write_text("Unexpected replacement.")
    relay.call("record-round", "--round", "1", "--verdict", "needs_targeted_fix",
               "--not-goal-achieved", reject=True)
    review = relay.proposal(plan_review="The first brief was replaced. Recheck the pair from disk.")
    updated = relay.call("plan-round", payload=review)
    assert updated["round"] == 1
    assert path.read_text() == "Unexpected replacement."
    prompt = Path(updated["prompt_injection_md"]).read_bytes()
    relay.record(1, "Verified against both archived rows.")
    committed = relay.state["rounds"][0]["codex_plan"]
    assert committed["digest"] == review["digest"]
    assert committed["prompt_sha256"] == hashlib.sha256(prompt).hexdigest()
    assert committed["plan_review"] == review["plan_review"]


def test_takeover_preserves_open_legacy_handoff(tmp_path):
    relay = Relay(tmp_path)
    old = relay.call("next-round", "--skip-codex-probe")
    handoff = Path(old["prompt_injection_md"])
    original = handoff.read_bytes()
    assert relay.call("assess")["action"] == "refresh"
    plan = relay.proposal()
    takeover = relay.call("plan-round", payload=plan)
    assert takeover["round"] == old["round"]
    assert handoff.read_bytes() == original
    prompt = Path(takeover["prompt_injection_md"])
    assert prompt.parent == handoff.parent and prompt != handoff
    assert plan["task"] in prompt.read_text()


def test_codex_planning_cannot_fall_back_to_template_by_accident(tmp_path):
    relay = Relay(tmp_path)
    relay.call("plan-round", payload=relay.proposal())
    relay.record(1, "A sign was lost in the parser.")
    relay.call("next-round", "--skip-codex-probe", reject=True)
    assert relay.call("assess")["action"] == "plan"
    handback = relay.call("next-round", "--skip-codex-probe", "--gemini-handoff")
    assert handback["round"] == 2
    assert "A sign was lost in the parser." in Path(handback["prompt_injection_md"]).read_text()


def test_fresh_prompts_reflect_changed_inputs(tmp_path):
    relay = Relay(tmp_path)
    plan = relay.proposal()
    old = Path(relay.call("plan-round", payload=plan)["prompt_injection_md"])
    original = old.read_bytes()
    roadmap = relay.workflow / "ROADMAP.md"
    roadmap.write_text("Freeze the latest matched comparison at 12 paired controls.")
    update = relay.proposal(budget="Run the 12 fixed pairs only.")
    new = Path(relay.call("plan-round", payload=update)["prompt_injection_md"])
    assert new.read_bytes() != original and roadmap.read_text() in new.read_text()
    assert relay.state["current_round"] == 1


def test_repeated_failed_route_and_two_rounds_without_information(tmp_path):
    relay = Relay(tmp_path)
    relay.call("plan-round", payload=relay.proposal())
    relay.record(1, "The replay gave no new information.")
    repeat = relay.proposal(gain="none")
    relay.call("plan-round", payload=repeat, reject=True)
    relay.call("plan-round", payload={**repeat, "decision": "pivot"}, reject=True)
    alternate = relay.proposal(gain="none", approach="trace-casts",
                               task="Trace the intermediate integer casts.")
    assert relay.call("plan-round", payload=alternate)["round"] == 2
    relay.record(2, "The casts were inconclusive too.")
    third = relay.proposal(gain="none", approach="compare-serializers",
                           task="Compare the two offline serializers on the archived pair.")
    relay.call("plan-round", payload=third, reject=True)
    pivot = relay.call("plan-round", payload={**third, "decision": "pivot"})
    assert pivot["round"] == 3 and relay.state["status"] == "running"
