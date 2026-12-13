"""Exercise controller entry points against an isolated campaign registry."""

from contextlib import contextmanager, redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys

import pytest

from tests.test_relay_planning import CONTROLLER, Relay


class CampaignRelay(Relay):
    """Use the CLI parser and real ledgers. The registry is the only policy double."""

    def __init__(self, tmp_path, monkeypatch, *, kind="code", shared=4, limit=1):
        monkeypatch.syspath_prepend(str(CONTROLLER.parent))
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("CODEX_ACCOUNTS_ROOT", str(tmp_path / "absent"))
        monkeypatch.setenv("WEB_MD_RELAY_NO_AUTOSTART", "1")
        import loop_controller as controller

        self.controller = controller
        self.campaign = None
        self.denied = self.complete = False
        self.admissions = []
        monkeypatch.setattr(controller, "sync_active_loop_router_context", lambda *a, **kw: None)
        monkeypatch.setattr(controller.workflow_init, "lookup_codex_project", lambda root: None)
        policy = controller.relay_campaign
        monkeypatch.setattr(policy, "lookup", self.lookup)
        monkeypatch.setattr(policy, "admission", self.admit)
        monkeypatch.setattr(policy, "checkpoint", lambda entry: None)
        monkeypatch.setattr(policy, "can_complete", lambda c, st, rec: self.complete)
        monkeypatch.setattr(policy, "review_pause", self.review)
        super().__init__(tmp_path, kind, limit)
        self.campaign = dict(root=str(self.root), kind=kind, thread="offline", loop_id=self.state["loop_id"],
                             anchor="initial user turn",
                             state="active", action="reassess", brief="Test both parsers on all eligible inputs.",
                             max_rounds=shared, digest="a" * 64, reason="authorized work remains")

    def lookup(self, root, kind, st):
        if self.campaign is None:
            return None
        assert (root, kind, st["loop_id"]) == (self.root, self.kind, self.campaign["loop_id"])
        limit = self.campaign["max_rounds"]
        used = st["current_round"]  # Includes the slot already held by a running batch.
        remaining = None if limit is None else max(0, limit - used)
        current = dict(self.campaign, used=used, remaining=remaining, ledger_limit=st["termination"]["max_rounds"])
        if remaining == 0:
            current["action"] = "budget"
        elif st["status"] == "paused":
            current["action"] = "hold"
        return current

    @contextmanager
    def admit(self, root, kind, st):
        if self.denied:
            raise ValueError("Sibling consumed the last shared slot")
        before = st["current_round"]
        yield
        assert self.state["status"] == "running"
        assert self.state["current_round"] == before + 1
        self.admissions.append(before + 1)

    @staticmethod
    def review(campaign, plan):
        if plan["pause_review"]["gate"] == "safety":
            return None
        if (plan.get("campaign_review") or {}).get("digest") != campaign["digest"]:
            return "Check the second parser within the full objective."
        return None

    def call(self, command, *args, payload=None, reject=False):
        argv = [command, str(self.root), "--loop-type", self.kind, *map(str, args)]
        before = self.ledger.read_bytes() if reject else None
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr), pytest.MonkeyPatch.context() as patch:
            patch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
            code = self.controller.main(argv)
        if reject:
            assert code != 0
            assert self.ledger.read_bytes() == before
            return json.loads(stdout.getvalue()) if stdout.getvalue() else stderr.getvalue()
        assert code == 0, stderr.getvalue() or stdout.getvalue()
        return json.loads(stdout.getvalue())


@pytest.mark.parametrize("kind,verdict", [("code", "milestone_passed"), ("paper", "paper_stage_complete")])
def test_stage_pass_keeps_evidence_and_advances_until_objective_accepted(tmp_path, monkeypatch, kind, verdict):
    relay = CampaignRelay(tmp_path, monkeypatch, kind=kind)
    first = relay.call("plan-round", payload=relay.proposal())
    assert relay.campaign["brief"] in Path(first["prompt_injection_md"]).read_text()
    result = Path(first["prompt_injection_md"]).parent / "result.csv"
    result.write_text("input,output\n-7,-7\n")
    flags = ("--verdict", verdict, "--goal-achieved", "--tests-passed", "--commit-sha", "a" * 40,
             "--tier1-verdict", "pass", "--tier2-verdict", "pass")
    recorded = relay.call("record-round", *flags, "--evidence-file", result)
    assert recorded["should_continue"] and recorded["relay_action"] == "assess"
    assert recorded["round_record"]["evidence_files"][0]["verified"]
    assert recorded["round_record"]["campaign_checkpoint"]
    assert relay.call("record-round", *flags, "--evidence-file", result)["idempotent_replay"]
    assert relay.call("assess")["action"] == "plan"
    relay.complete = True
    second = relay.call("plan-round", payload=relay.proposal(task="Test the second parser."))
    assert second["round"] == relay.state["termination"]["max_rounds"] == 2
    assert relay.call("record-round", *flags, "--evidence-file", second["prompt_injection_md"])["status"] == "completed"
    assert relay.admissions == [1, 2]


def test_shared_last_slot_checks_admission_and_allows_refresh_and_record(tmp_path, monkeypatch):
    relay = CampaignRelay(tmp_path, monkeypatch, shared=2, limit=8)
    saved = relay.proposal()
    relay.campaign["digest"] = "b" * 64
    relay.call("plan-round", payload=saved, reject=True)
    relay.denied = True
    relay.call("plan-round", payload=relay.proposal(), reject=True)
    relay.call("next-round", "--force", "--skip-codex-probe", reject=True)
    assert not list(relay.workflow.glob("*/batch_*"))
    relay.denied = False
    relay.call("next-round", "--skip-codex-probe")
    assert relay.record(1, "One trace verified.")["should_continue"]
    relay.call("plan-round", payload=relay.proposal())
    assert relay.call("assess")["action"] == "refresh"
    relay.call("plan-round", payload=relay.proposal(task="Verify final signed row."))
    assert relay.record(2, "Second trace verified.")["status"] == "budget_exhausted"
    assert relay.admissions == [1, 2]
    assert relay.call("assess")["action"] == "hold"
    relay.call("next-round", "--force", "--gemini-handoff", "--skip-codex-probe", reject=True)
    relay.call("resume", "--force", reject=True)


def test_unbounded_campaign_extends_only_at_open_and_keeps_safety_gate(tmp_path, monkeypatch):
    relay = CampaignRelay(tmp_path, monkeypatch, shared=None)
    for n in range(1, 7):
        snapshot = relay.call("assess")
        assert snapshot["action"] == "plan" and snapshot["budget"]["remaining"] is None
        assert relay.state["termination"]["max_rounds"] == max(1, n - 1)
        relay.call("plan-round", payload=relay.proposal(task=f"Inspect archived row {n}."))
        assert relay.state["termination"]["max_rounds"] == n
        flags = ("--disagreement", "ping_pong") if n == 6 else ()
        response = relay.record(n, f"Negative sign verified on row {n}.", *flags)
        assert response["status"] == ("paused" if n == 6 else "active")
    assert relay.call("assess")["action"] == "hold"
    relay.call("while-loop", "--work-cmd", "exit 1", reject=True)
    relay.call("next-round", "--force", "--gemini-handoff", "--skip-codex-probe", reject=True)


def test_registered_configure_preserves_pending_review_and_explicit_stop(tmp_path, monkeypatch):
    relay = CampaignRelay(tmp_path, monkeypatch, shared=2000, limit=2000)
    relay.call("plan-round", payload=relay.proposal())
    relay.record(1, "Pilot results available.", "--review-kind", "result")
    pause = relay.proposal(decision="pause", task="Hand off the finished pilot.")
    relay.call("plan-round", payload=pause)
    for args in (("--reset",), ("--max-rounds", "4"), ("--max-rounds", "2001"),
                 ("--remind-after-rounds", "4"), ("--pause-each-round",), ("--no-require-evidence",)):
        relay.call("configure", *args, reject=True)
    before = relay.state
    relay.call("configure", "--codex-effort", "high")
    for key in ("loop_id", "termination", "active_batch", "codex_reviews", "rounds", "codex_pause_review"):
        assert relay.state[key] == before[key]
    refused = relay.call("plan-round", payload=relay.confirm_pause(pause), reject=True)
    assert refused["should_continue"] and refused["relay_action"] == "assess"
    assert refused["pause_review"]["campaign_review"]["digest"] == relay.campaign["digest"]
    relay.call("plan-round", payload=relay.proposal(decision="pivot", task="Check the second parser."))
    relay.call("stop", "--reason", "User ended this run.")
    assert relay.state["status"] == "stopped_by_user"
    relay.call("resume", "--force", reject=True)
    relay.call("configure", reject=True)
    relay.call("next-round", "--force", "--skip-codex-probe", reject=True)
    assert relay.call("assess")["action"] == "hold"


@pytest.mark.parametrize("safety", [False, True])
def test_registered_pause_binds_review_and_suspended_work_cannot_resume(tmp_path, monkeypatch, safety):
    relay = CampaignRelay(tmp_path, monkeypatch)
    pause = relay.proposal(decision="pause")
    relay.call("plan-round", payload=pause)
    decision = relay.confirm_pause(pause)
    if safety:
        decision["pause_review"]["gate"] = "safety"
    else:
        decision["campaign_review"] = dict(
            digest=relay.campaign["digest"], boundary="external_dependency",
            alternatives=[dict(task=f"Inspect {name}", evidence="No file", outcome="blocked")
                          for name in ("primary", "secondary")],
            question="Which archived input covers the missing cases?",
        )
    assert relay.call("plan-round", payload=decision)["status"] == "paused"
    assert relay.state["codex_hold"].get("campaign_review") == decision.get("campaign_review")
    relay.call("resume", "--note", "I have decided to reopen.", "--force", reject=True)
    relay.campaign.update(state="suspended", action="hold")
    relay.call("resume", "--force", reject=True)
    assert relay.call("review-status")["ok"]
    relay.campaign.update(state="active", action="continue", anchor="next user turn")
    relay.call("resume", "--force", reject=True)
    assert relay.call("resume", "--note", "Both archives are now available.")["status"] == "active"
