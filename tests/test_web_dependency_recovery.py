"""Exercise review-only recovery against a private ledger, mock browser and mock Git."""

from copy import deepcopy
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-servers" / "web-md-relay"))
import loop_controller as controller  # noqa: E402


@pytest.fixture
def lane(tmp_path, monkeypatch):
    root = tmp_path / "project"
    (root / "workflow" / "batch_001").mkdir(parents=True)
    step = {"alias": "project-code-gpt", "enabled": True, "provider": "chatgpt_web",
            "relay_mode": "auto_relay", "expected_model": "6 Pro"}
    review = {
        "gate": "dependency", "proposal_digest": "a" * 64,
        "constraint": "Await the approved Web reviewer.", "evidence": "No selector.",
        "resume_when": "Reviewer is available.",
        "local_check": {"task": "Replay", "barrier": "exhausted", "why": "Already passed."},
        "pivot": {"task": "Different test", "barrier": "blocked", "why": "Needs Web sign-off."},
    }
    state = {
        "loop_id": "loop_1", "loop_type": "code", "wsl_project_root": str(root),
        "status": "paused", "current_round": 1, "active_batch": "batch_001",
        "termination": {"max_rounds": 3, "remind_after_rounds": 4},
        "rounds_since_human_ack": 1, "last_human_ack_at": "unchanged",
        "rounds": [{"round": 1, "batch": "batch_001", "p0_count": 0}],
        "steps": {"web_audit": step, "handoff_and_push": {"auto_push": True}},
        "codex_reviews": [{"round": 1, "status": "due", "reason": "milestone"}],
        "codex_hold": {"round": 2, "decision": "pause", "from": "active", "digest": "b" * 64,
                       "pause_review": review, "stop": "No reviewer", "rationale": "Cannot release."},
        "last_stop_reasons": ["No reviewer", "Cannot release.", review["constraint"], review["resume_when"]],
    }
    packet = {
        "loop_id": state["loop_id"], "authorized": True, "rounds": [1], "alias": step["alias"],
        "commit": "d" * 40, "branch": "scoped-review", "repo_dir": str(root),
        "question": "Check the frozen comparison.", "files": [],
        "recover_dependency": {"proposal_digest": review["proposal_digest"],
                               "authorization": "The user approved this private review and scoped push.",
                               "evidence": "Rechecked the dedicated alias and selector."},
    }
    binding = {"alias": step["alias"], "client_id": "profile", "tab_id": 45,
               "thread_url": "https://chatgpt.com/", "site": "chatgpt", "model_label": "6.3 Astra Pro"}
    profile = {"client_id": "profile", "astra_pro_guard": True, "chatgpt_cooldown": None}
    status = {"ok": True, "extension_connected": True, "connected_profiles": [profile],
              "bindings": {step["alias"]: binding}, "active_jobs": []}
    probe = {"ok": True, "site": "chatgpt", "url": binding["thread_url"],
             "modelLabel": "6.3 Astra Pro", "threadLimitReached": False,
             "composerFound": True, "composerText": "", "composerDebug": {"generating": {"active": False}},
             "turnTree": "private browser data"}
    case = SimpleNamespace(root=root, state=state, packet=packet, status=status, binding=binding, profile=profile,
                           probe=probe, calls=[], sent=[], failure=None, after_probe=None)
    path = controller.state_path(root, "code")
    case.path = path
    case.load = lambda: json.loads(path.read_text())

    def run():
        return controller._review_command(root, "code", "review-submit", packet)

    case.run = run
    case.store = lambda: controller.save_state(root, state)
    case.store()

    def request(method, endpoint, *, payload=None, **kwargs):
        case.calls.append((method, endpoint))
        if endpoint == "/api/status":
            assert method == "GET" and kwargs["auto_start"] is False
            return deepcopy(status)
        if endpoint == "/api/probe":
            assert method == "POST" and kwargs["auto_start"] is False
            assert payload == {k: binding[k] for k in ("alias", "site", "tab_id", "thread_url", "client_id")}
            if case.after_probe:
                case.after_probe()
            return {"ok": True, "tab_id": 45, "probe": probe}
        assert endpoint == "/api/pinned-review" and method == "POST"
        assert "recover_dependency" not in payload and "authorization" not in json.dumps(payload)
        assert payload["expected_model"] == "6.3 Astra Pro" and payload["select_effort"] == "max"
        assert payload["expected_commit"] == packet["commit"] and not payload["auto_failover"]
        case.sent.append(payload)
        saved = case.load()
        assert saved["status"] == "paused" and saved["codex_hold"] == state["codex_hold"]
        assert saved["codex_reviews"][0]["job_id"] == payload["review_id"]
        if case.failure:
            raise RuntimeError(case.failure)
        return {"job_id": payload["review_id"]}

    def git(project, cmd, *_args):
        assert project == root
        return {"remote": "https://github.com/example/fixture.git", "rev-parse": "d" * 40,
                "symbolic-ref": "scoped-review"}[cmd]

    monkeypatch.setattr(controller.client_lib, "api_request", request)
    monkeypatch.setattr(controller.relay_reviews.review_publish, "_git", git)
    monkeypatch.setattr(controller.daemon, "PROFILE_COOLDOWNS_FILE", tmp_path / "no_alerts")
    monkeypatch.setattr(controller.daemon, "JOBS_DIR", tmp_path / "no_jobs")
    return case


def assert_lane_unchanged(lane):
    ignore = {"codex_reviews", "updated_at", "state_version"}
    clean = lambda state: {k: v for k, v in state.items() if k not in ignore}
    assert clean(lane.load()) == clean(lane.state)
    assert "private browser data" not in lane.path.read_text()


@pytest.mark.parametrize("running", [False, True])
def test_only_reservation_changes_and_replay_never_resends(lane, running):
    if running:
        lane.state.update(current_round=2, active_batch="batch_002")
        (lane.root / "workflow" / "batch_002").mkdir()
        lane.state["codex_hold"]["from"] = "running"
        lane.store()
    lane.profile["chatgpt_cooldown"] = {"severity": "suspected_fast_reply"}
    pointer = lane.path.parent / "loop_active.json"
    pointer.write_text('{"active_loop_type": "paper"}')
    reply = lane.run()
    assert_lane_unchanged(lane)
    assert json.loads(pointer.read_text()) == {"active_loop_type": "paper"}
    row = lane.load()["codex_reviews"][0]
    assert row["status"] == "pending" and row["job_id"] == reply["job_id"]
    audit = row["dependency_recovery"]
    assert audit.items() >= lane.packet["recover_dependency"].items()
    assert audit["model"] == "6.3 Astra Pro" and audit["verified_ns"] > 0
    assert controller.relay_planning.assess(lane.root, lane.load(), "code")["action"] == "hold"
    with pytest.raises(ValueError):
        lane.run()
    assert len(lane.sent) == 1


@pytest.mark.parametrize("condition", [
    "no-packet", "no-authorization", "no-evidence", "old-evidence", "different-loop", "wrong-digest",
    "wrong-alias", "disabled-web", "disabled-push", "manual-relay", "other-provider", "not-due",
    "future", "job", "old-job", "budget", "user-stop", "completed", "active", "tentative-pause",
    "no-hold", "manual", "stale-hold", "missing-pivot", "altered-reasons", "human-reminder",
    "each-round", "not-authorized", "p0", "audit-p0", "human-hold", "manual-source",
])
def test_no_recovery_outside_original_authorization(lane, condition):
    st, packet = lane.state, lane.packet
    step = st["steps"]["web_audit"]
    hold, recovery = st["codex_hold"], packet["recover_dependency"]
    if condition == "no-packet":
        del packet["recover_dependency"]
    elif condition == "no-authorization":
        recovery["authorization"] = " "
    elif condition == "no-evidence":
        del recovery["evidence"]
    elif condition == "old-evidence":
        recovery["evidence"] = hold["pause_review"]["evidence"]
    elif condition == "different-loop":
        packet["loop_id"] = "other"
    elif condition == "wrong-digest":
        recovery["proposal_digest"] = "f" * 64
    elif condition == "wrong-alias":
        packet["alias"] = "unrelated"
    elif condition == "disabled-web":
        step["enabled"] = False
    elif condition == "disabled-push":
        st["steps"]["handoff_and_push"]["auto_push"] = False
    elif condition == "manual-relay":
        step["relay_mode"] = "manual"
    elif condition == "other-provider":
        step["provider"] = "gemini_web"
    elif condition == "not-due":
        st["codex_reviews"][0]["status"] = "local"
    elif condition == "future":
        packet["rounds"] = [2]
    elif condition == "job":
        st["codex_reviews"][0].update(status="pending", job_id="old")
    elif condition == "old-job":
        st["codex_reviews"][0]["job_id"] = "old"
    elif condition == "budget":
        st["termination"]["max_rounds"] = 1
    elif condition in ("user-stop", "completed", "active"):
        st["status"] = "stopped_by_user" if condition == "user-stop" else condition
    elif condition == "tentative-pause":
        st["codex_pause_review"] = {}
    elif condition == "no-hold":
        del st["codex_hold"]
    elif condition == "manual":
        hold["pause_review"]["gate"] = "permission"
    elif condition == "human-hold":
        st["human_hold"] = True
    elif condition == "manual-source":
        hold["source"] = "human"
    elif condition == "stale-hold":
        hold["round"] += 1
    elif condition == "missing-pivot":
        del hold["pause_review"]["pivot"]
    elif condition == "altered-reasons":
        st["last_stop_reasons"].append("manual pause")
    elif condition == "human-reminder":
        st["rounds_since_human_ack"] = 5
    elif condition == "each-round":
        st["termination"]["pause_each_round"] = True
    elif condition == "not-authorized":
        packet["authorized"] = False
    elif condition == "p0":
        st["open_issues"] = [{"severity": "P0", "status": "open"}]
    elif condition == "audit-p0":
        (lane.root / "workflow" / "batch_001" / "02_codex_audit.md").write_text("P0=1")
    lane.store()
    before = lane.path.read_bytes()
    with pytest.raises(ValueError):
        lane.run()
    assert not lane.calls and lane.path.read_bytes() == before


@pytest.mark.parametrize("condition", [
    "disconnected", "wrong-profile", "legacy-extension", "confirmed", "manual", "missing-binding",
    "shared", "wrong-model", "wrong-site", "wrong-live-model", "busy", "draft", "limit", "login",
    "downgrade", "missing-composer", "navigated", "same-alias", "same-tab", "same-commit",
    "late-job", "late-cooldown", "rebound", "sha-drift", "existing-reply",
])
def test_probe_or_existing_work_blocks_publication(lane, condition):
    status, profile, probe = lane.status, lane.profile, lane.probe
    if condition == "disconnected":
        status["extension_connected"] = False
    elif condition == "wrong-profile":
        profile["client_id"] = "disconnected"
    elif condition == "legacy-extension":
        profile["astra_pro_guard"] = False
    elif condition in ("confirmed", "manual"):
        profile["chatgpt_cooldown"] = {"severity": condition}
    elif condition == "missing-binding":
        status["bindings"] = {}
    elif condition == "shared":
        status["bindings"]["other"] = dict(lane.binding)
    elif condition == "wrong-model":
        lane.binding["model_label"] = "6.2 Astra Pro"
    elif condition == "wrong-site":
        lane.binding["site"] = "gemini"
    elif condition == "wrong-live-model":
        probe["modelLabel"] = "6.2 Astra Pro"
    elif condition == "busy":
        probe["composerDebug"]["generating"]["active"] = True
    elif condition == "draft":
        probe["composerText"] = "not sent yet"
    elif condition == "limit":
        probe["threadLimitReached"] = True
    elif condition == "login":
        probe["waitingHuman"] = "sign in"
    elif condition == "downgrade":
        probe["downgradeNotice"] = "usage limit"
    elif condition == "missing-composer":
        probe["composerFound"] = False
    elif condition == "navigated":
        probe["url"] = "https://chatgpt.com/c/unrelated"
    elif condition == "same-alias":
        status["active_jobs"] = [{"target": {"alias": lane.packet["alias"]}}]
    elif condition == "same-tab":
        status["active_jobs"] = [{"client_id": "profile", "tab_id": 45}]
    elif condition == "same-commit":
        status["active_jobs"] = [{"repo_context": {"commit": lane.packet["commit"]}}]
    elif condition == "existing-reply":
        status["recent_jobs"] = [{"kind": "send", "target": {"alias": lane.packet["alias"]},
                                  "repo_context": {"commit": lane.packet["commit"]}, "state": "done"}]
    elif condition == "late-job":
        lane.after_probe = lambda: status.update(active_jobs=[{"target": {"alias": lane.packet["alias"]}}])
    elif condition == "late-cooldown":
        lane.after_probe = lambda: profile.update(chatgpt_cooldown={"severity": "confirmed"})
    elif condition == "rebound":
        lane.after_probe = lambda: lane.binding.update(tab_id=46)
    elif condition == "sha-drift":
        lane.packet["commit"] = "f" * 40
    before = lane.path.read_bytes()
    with pytest.raises(ValueError):
        lane.run()
    assert not lane.sent and lane.path.read_bytes() == before


@pytest.mark.parametrize("rejected", [True, False])
def test_rejected_or_uncertain_request_keeps_hold(lane, rejected):
    lane.failure = "HTTP 503: refused" if rejected else "lost response"
    with pytest.raises(RuntimeError):
        lane.run()
    assert_lane_unchanged(lane)
    if rejected:
        assert lane.load()["codex_reviews"] == lane.state["codex_reviews"]
    else:
        assert lane.load()["codex_reviews"][0]["status"] == "pending"
        with pytest.raises(ValueError):
            lane.run()
    assert len(lane.sent) == 1
