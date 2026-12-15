"""Offline planner upgrades using a fresh controller process for each command."""

import hashlib
import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from tests.test_relay_planning import CONTROLLER, Relay


@pytest.fixture(params=["code", "paper"])
def lane(tmp_path, request):
    name = "paper-writing-relay" if request.param == "paper" else "research-relay-workflow"
    skill = tmp_path / ".agents" / "skills" / name / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("local skill v1")
    with patch.dict(os.environ, {
        "HOME": str(tmp_path), "PATH": str(tmp_path), "PYTHONNOUSERSITE": "1",
        "CODEX_HOME": str(tmp_path / "empty-codex"),
        "WEB_MD_RELAY_STATE_DIR": str(tmp_path / "empty-daemon"),
    }, clear=True):
        relay = Relay(tmp_path, kind=request.param)
    return relay, skill


def test_global_skill_refresh_and_reference_only_changes(lane):
    relay, skill = lane
    assert relay.call("assess")["skill_updated"] is None
    first = relay.call("plan-round", payload=relay.proposal())
    assert first["skill_updated"] is None
    original = hashlib.sha256(skill.read_bytes()).hexdigest()
    assert relay.state["last_seen_codex_skill_sha256"] == original
    skill.write_text("local skill v2")
    ref = skill.parent / "references" / "audit.md"
    ref.parent.mkdir()
    ref.write_text("local reference v1")
    change = relay.call("assess")["skill_updated"]
    assert change["changed"] and change["prev_sha"] == original
    assert change["skill_path"] == str(skill) and change["references"] == [str(ref)]
    relay.call("plan-round", payload=relay.proposal(task=""), reject=True)
    assert relay.state["last_seen_codex_skill_sha256"] == original
    refreshed = relay.call("plan-round", payload=relay.proposal())
    assert refreshed["skill_updated"] == change and refreshed["batch"] == first["batch"]
    assert relay.state["last_seen_codex_skill_sha256"] == change["curr_sha"]
    assert relay.call("assess")["skill_updated"] is None
    prompt = Path(refreshed["prompt_injection_md"]).read_text()
    assert str(skill) in prompt and "local reference v1" not in prompt

    relay.record(1, "Both parallel checks finished.")
    ref.write_text("local reference v2")
    change = relay.call("assess")["skill_updated"]
    assert change["curr_sha"] != change["prev_sha"]
    second = relay.call("plan-round", payload=relay.proposal(task="Check the archived control pair."))
    assert second["round"] == 2 and second["skill_updated"] == change
    assert relay.call("assess")["skill_updated"] is None


def test_only_linked_references_cross_skill_boundaries(lane):
    relay, skill = lane
    other = "research-relay-workflow" if relay.kind == "paper" else "paper-writing-relay"
    refs = skill.parent.parent / other / "references"
    refs.mkdir(parents=True)
    reviews, continuation = refs / "reviews.md", refs / "continuation.md"
    reviews.write_text("review v1")
    continuation.write_text("resume v1")
    relay.call("plan-round", payload=relay.proposal())
    (refs / "unrelated.md").write_text("unrelated")
    assert relay.call("assess")["skill_updated"] is None
    for ref in (reviews, continuation):
        ref.write_text("v2")
        change = relay.call("assess")["skill_updated"]
        if relay.kind == "code":
            assert change is None
        else:
            assert change["references"] == [str(continuation), str(reviews)]
            assert relay.call("plan-round", payload=relay.proposal())["skill_updated"] == change
            assert relay.call("assess")["skill_updated"] is None


def test_reconfigure_and_pending_pause_preserve_fingerprint(lane):
    relay, skill = lane
    relay.call("plan-round", payload=relay.proposal())
    original = relay.state["last_seen_codex_skill_sha256"]
    relay.record(1, "Both parallel checks finished.")
    relay.call("configure", "--max-rounds", "4", "--no-codex", "--no-web",
               "--no-auto-push", "--codex-account-mode", "off", "--no-backup-auto-redeem")
    assert relay.call("assess")["skill_updated"] is None
    skill.write_text("local skill v2")
    pause = relay.call("plan-round", payload=relay.proposal(decision="pause"))
    assert pause["action"] == "review-pause"
    assert relay.state["last_seen_codex_skill_sha256"] == original
    notice = relay.call("assess")["skill_updated"]
    assert notice["prev_sha"] == original
    assert relay.call("plan-round", payload=relay.proposal(task="Check controls."))["skill_updated"] == notice


@pytest.mark.parametrize("recorded", [False, True])
def test_legacy_upgrade_once_and_repo_fallback(lane, recorded):
    relay, skill = lane
    relay.call("plan-round", payload=relay.proposal())
    if recorded:
        relay.record(1, "Both parallel checks finished.")
    state = relay.state
    del state["last_seen_codex_skill_sha256"]
    state["last_seen_skill_sha256"] = "a" * 64
    relay.ledger.write_text(json.dumps(state))
    skill.unlink()
    expected = CONTROLLER.parents[2] / "skills" / "skills-codex" / skill.parent.name / "SKILL.md"
    assert expected.is_file()
    notice = relay.call("assess")["skill_updated"]
    assert notice["prev_sha"] == "" and notice["skill_path"] == str(expected)
    assert "last_seen_codex_skill_sha256" not in relay.state
    opened = relay.call("plan-round", payload=relay.proposal(task="Replay one remaining signed pair."))
    assert opened["skill_updated"] == notice
    assert relay.state["last_seen_skill_sha256"] == "a" * 64
    assert relay.state["last_seen_codex_skill_sha256"] == notice["curr_sha"]
    refreshed = relay.call("plan-round", payload=relay.proposal(task="Verify the remaining pair."))
    assert refreshed["skill_updated"] is None and refreshed["batch"] == opened["batch"]
    assert str(expected) not in Path(refreshed["prompt_injection_md"]).read_text()
