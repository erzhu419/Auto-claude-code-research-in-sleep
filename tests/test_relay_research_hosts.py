"""Both hosts use the same controller CLI. No account, scheduler or network."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import copy
import hashlib
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

import pytest

from tests.test_relay_planning import CONTROLLER, Relay

sys.path.insert(0, str(CONTROLLER.parent))

import relay_hypotheses as hypotheses  # noqa: E402


@pytest.fixture
def relay(tmp_path):
    # Each Relay.call starts a real, fresh controller interpreter with this
    # environment. Block outbound connections even if a disabled step regresses.
    (tmp_path / "sitecustomize.py").write_text("""
import os, sys
def offline(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo', 'os.system') or (
            event == 'subprocess.Popen' and args[0] != 'git'):
        with open(os.path.join(os.environ['HOME'], 'external-call'), 'a') as log:
            log.write(event + '\\n')
        raise RuntimeError('Unexpected external operation in offline CLI test')
sys.addaudithook(offline)
""")
    with patch.dict(os.environ, {
        "HOME": str(tmp_path), "PATH": str(tmp_path), "PYTHONPATH": str(tmp_path),
        "WEB_MD_RELAY_STATE_DIR": str(tmp_path / "empty-daemon"),
        "CODEX_HOME": str(tmp_path / "empty-codex"), "PYTHONNOUSERSITE": "1",
    }, clear=True):
        host = Relay(tmp_path)
    host.events = hypotheses.example_events()
    for event in host.events:
        if event["type"] != "result":
            continue
        file = host.root / f'{event["batch"]}-{event["candidate"]}.json'
        data = {field: event[field] for field in ("batch", "candidate", "scores")}
        file.write_text(json.dumps(data, sort_keys=True))
        assert hashlib.sha256(file.read_bytes()).hexdigest() == event["artifact_sha256"]
        event["artifact"] = file.name
    yield host
    assert not (tmp_path / "external-call").exists()
    assert not (tmp_path / "empty-codex").exists()


def packet(view, request, events):
    return dict(digest=view["digest"], request_id=request, events=events)


def start_study(relay):
    before = relay.call("research-status")
    initial = packet(before, "screen", relay.events[:2])
    running = relay.call("research-apply", payload=initial)
    assert not running["idempotent_replay"]
    assert running["dispatch_allowed"] is True
    assert running["next"] == "assign_unclaimed_candidates"
    assert running["studies"]["main"]["budget"]["allocated"] == 6
    assert running["studies"]["main"]["budget"]["spent"] == 0
    assert {p["candidate"] for p in running["pending"]} == {"base", "adaptive", "wide"}
    return running


def check_prompt(reply, view):
    text = Path(reply["prompt_injection_md"]).read_text()
    assert "research-status" in text and "research-apply" in text
    assert view["digest"] in text
    assert view["next"] in text
    assert f'"pending_count": {len(view["pending"])}' in text
    assert f'"allocated": {view["studies"]["main"]["budget"]["allocated"]}' in text
    return text


def test_codex_first_plan_uses_the_open_batch_research_digest(relay):
    study = start_study(relay)
    snapshot = relay.call("assess")
    assert snapshot["research"]["digest"] == study["digest"]
    proposal = relay.proposal(task="Reconcile the three paired screen assignments.")
    opened = relay.call("plan-round", payload=proposal)
    active = relay.call("research-status")
    assert active["digest"] == relay.call("assess")["research"]["digest"]
    assert opened["digest"] == snapshot["digest"]
    check_prompt(opened, active)


def test_gemini_to_codex_refresh_shares_assignments_and_frozen_results(relay):
    before = start_study(relay)
    opened = relay.call("next-round", "--skip-codex-probe")
    live = relay.call("research-status")
    assert opened["research"]["digest"] == live["digest"]
    assert before["pending"] == live["pending"]
    old = check_prompt(opened, live)
    batch = relay.state["active_batch"]
    stale = relay.proposal(task="Inspect any unclaimed paired-screen rows.")
    assignments = [dict(type="bind_job", key=p["key"], job_id=f"synthetic-{i}")
                   for i, p in enumerate(live["pending"])]
    claim = packet(live, "claim-screen", assignments)
    claimed = relay.call("research-apply", payload=claim)
    assert claimed["next"] == "collect_receipts"
    assert {p["receipt"] for p in claimed["pending"]} == {a["job_id"] for a in assignments}
    relay.call("plan-round", payload=stale, reject=True)
    relay.call("research-apply", payload=packet(claimed, "double-book", assignments[:1]), reject=True)
    retry = relay.call("research-apply", payload=claim)
    assert retry["idempotent_replay"] and retry["digest"] == claimed["digest"]
    assert retry["pending"] == claimed["pending"]
    view = relay.call("assess")
    assert view["action"] == "refresh" and view["research"]["pending"] == retry["pending"]
    assert view["digest"] != stale["digest"]
    plan = relay.proposal(findings="Three synthetic jobs have existing receipts.",
                          task="Collect the three receipts without resubmitting.")
    refreshed = relay.call("plan-round", payload=plan)
    assert check_prompt(refreshed, claimed) != old
    assert Path(opened["prompt_injection_md"]).read_text() == old
    assert relay.state["active_batch"] == batch and relay.state["current_round"] == 1
    assert relay.state["rounds"] == []
    relay.call("next-round", "--skip-codex-probe", reject=True)
    submitted = packet(claimed, "screen-and-ablate", relay.events[2:6])
    ablation = relay.call("research-apply", payload=submitted)
    assert ablation["studies"]["main"]["budget"]["spent"] == 6
    assert ablation["studies"]["main"]["budget"]["allocated"] == 8
    assert [job["candidate"] for job in ablation["pending"]] == ["ablate_drop"]
    assert relay.call("research-verify")["verified_files"] == 3
    assert relay.call("research-apply", payload=submitted)["idempotent_replay"]
    assert relay.call("research-status")["digest"] == ablation["digest"]
    plan = relay.proposal(findings="Adaptive won the fixed screen, wide lost.",
                          task="Check the missing width ablation receipt.")
    update = relay.call("plan-round", payload=plan)
    assert "adaptive" in check_prompt(update, ablation)
    receipt = relay.record(1, "Fixed screen measured. The width ablation is pending.")
    assert receipt["should_continue"]
    assert relay.state["rounds"][0]["research_checkpoint"]["revision"] == ablation["revision"]
    handoff = relay.call("next-round", "--skip-codex-probe", "--gemini-handoff")
    second = relay.call("research-status")
    assert second["pending"] == ablation["pending"]
    assert handoff["round"] == 2
    check_prompt(handoff, second)
    finished = relay.call("research-apply", payload=packet(second, "finish", relay.events[6:]))
    assert finished["confirmed_candidates"] == ["compact"] and finished["pending"] == []
    assert finished["studies"]["main"]["budget"]["spent"] == 14
    assert relay.call("research-verify")["verified_files"] == 7
    final = relay.call("assess")
    assert final["research"]["confirmed_candidates"] == ["compact"]
    assert final["research"]["digest"] == finished["digest"]


def test_receipt_replay_is_atomic_under_competing_hosts(relay):
    start = start_study(relay)
    packet1 = packet(start, "same-batch", relay.events[2:5])
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: relay.call("research-apply", payload=packet1), range(2)))
    assert sorted(r["idempotent_replay"] for r in results) == [False, True]
    assert results[0]["digest"] == results[1]["digest"]
    assert all(r["studies"]["main"]["budget"]["spent"] == 6 for r in results)
    relay.call("research-apply", payload=packet(start, "stale", relay.events[2:5]), reject=True)
    relay.call("research-apply", payload=packet(results[0], "same-batch", relay.events[5:6]), reject=True)
    assert relay.call("research-verify")["verified_files"] == 3
    original = relay.root / relay.events[2]["artifact"]
    original.write_text("{}")
    relay.call("research-verify", reject=True)
    assert relay.call("research-status")["digest"] == results[0]["digest"]


def test_paper_host_refreshes_after_code_confirmation_without_scheduling(relay):
    study = start_study(relay)
    paper = copy(relay)
    paper.kind = "paper"
    paper.ledger = paper.workflow / "loop_state_paper.json"
    paper.call("configure", "--no-codex", "--no-web", "--no-auto-push",
               "--codex-account-mode", "off", "--no-backup-auto-redeem")
    opened = paper.call("next-round", "--skip-codex-probe")
    before = paper.call("research-status")
    assert before["pending"] == study["pending"]
    assert before["confirmed_candidates"] == []
    check_prompt(opened, before)
    old = paper.proposal(task="Check whether any claims have confirmed evidence.")
    claim = dict(type="bind_job", key=before["pending"][0]["key"], job_id="cannot-dispatch")
    paper.call("research-apply", payload=packet(before, "no-paper-dispatch", [claim]), reject=True)
    done = relay.call("research-apply", payload=packet(study, "measure", relay.events[2:]))
    assert done["confirmed_candidates"] == ["compact"]
    after = paper.call("research-verify")
    assert after["verified_files"] == 7 and after["pending"] == []
    assert after["digest"] != before["digest"]
    assert after["confirmed_candidates"] == ["compact"]
    paper.call("plan-round", payload=old, reject=True)
    refreshed = paper.call("plan-round", payload=paper.proposal(
        findings="Compact won the held-out comparison.", task="Check the paper against the fixed result."))
    assert "compact" in check_prompt(refreshed, after)
    assert relay.call("research-status")["digest"] == done["digest"]


def test_bad_result_or_duplicate_scheduler_receipt_rolls_back_the_whole_packet(relay):
    start = start_study(relay)
    jobs = [dict(type="bind_job", key=p["key"], job_id="duplicate") for p in start["pending"]]
    relay.call("research-apply", payload=packet(start, "collision", jobs), reject=True)
    wrong = dict(relay.events[3], scores={"d1": -999, "d2": -999})
    relay.call("research-apply", payload=packet(start, "bad-results", [relay.events[2], wrong]), reject=True)
    assert relay.call("research-status")["pending"] == start["pending"]
    assert relay.call("research-verify")["verified_files"] == 0


def test_tentative_and_confirmed_pause_prevent_both_hosts_from_dispatching(relay):
    start = start_study(relay)
    pause = relay.proposal(decision="pause", stop="The next cohort is outside scope.")
    assert relay.call("plan-round", payload=pause)["action"] == "review-pause"
    for stage in ("tentative", "confirmed"):
        status = relay.call("research-status")
        assert status["dispatch_allowed"] is False
        assert status["next"] == ("review_pause" if stage == "tentative" else "hold")
        assert status["digest"] != start["digest"]
        assert status["pending"] == start["pending"]
        assert relay.call("research-verify")["verified_files"] == 0
        relay.call("next-round", "--skip-codex-probe", reject=True)
        claim = dict(type="bind_job", key=status["pending"][0]["key"], job_id="no-dispatch")
        relay.call("research-apply", payload=packet(status, stage, [claim]), reject=True)
        snap = relay.call("assess")
        if stage == "tentative":
            assert "pause_review" in snap
            assert snap["research"]["digest"] == status["digest"]
            assert snap["research"]["dispatch_allowed"] is False
            assert relay.call("plan-round", payload=relay.confirm_pause(pause))["status"] == "paused"
        else:
            assert snap["action"] == "hold"
    assert relay.state["current_round"] == 0 and relay.state["rounds"] == []
    relay.call("resume", "--note", "Inspect only the newly authorized archived pairs.")
    resumed = relay.call("research-status")
    assert resumed["dispatch_allowed"] and resumed["pending"] == start["pending"]
    assert resumed["digest"] != start["digest"]
    relay.call("research-apply", payload=packet(start, "pre-pause-contract", [claim]), reject=True)
