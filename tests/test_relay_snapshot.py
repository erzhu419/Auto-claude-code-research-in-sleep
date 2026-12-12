"""Behavioral coverage for local research snapshots. No external services."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-servers/web-md-relay"))
from relay_snapshot import MAX_BYTES, MAX_EVIDENCE, capture  # noqa: E402


@pytest.fixture
def campaign(tmp_path):
    wf = tmp_path / "workflow"
    previous = wf / "03_diagnosis/batch_001_control"
    active = wf / "03_diagnosis/batch_002_repeat"
    previous.mkdir(parents=True)
    active.mkdir()
    (wf / "ROADMAP.md").write_text("Compare on the paired budget.")
    evidence = previous / "measurements.csv"
    evidence.write_text("seed,score\n1,38\n")
    record = dict(path=str(evidence), sha256=hashlib.sha256(evidence.read_bytes()).hexdigest())
    state = dict(loop_type="code", loop_id="alpha", current_round=2, status="running", state_version=3,
                 termination={"max_rounds": 8, "remind_after_rounds": 4},
                 active_batch=str(active.relative_to(wf)), rounds_since_human_ack=1,
                 rounds=[dict(round=1, batch=str(previous.relative_to(wf)), summary="38/60",
                              verdict="needs_targeted_fix", tests_verified=False,
                              tier1_verdict="reject", evidence_files=[record])],
                 open_issues=[dict(id="held", summary="require matched baseline", severity="P1"),
                              dict(id="done", status="resolved")])
    return state, previous, active, evidence


def test_snapshot_observes_latest_inputs_and_stays_stable(tmp_path, campaign):
    state, previous, active, evidence = campaign
    wf = tmp_path / "workflow"
    before = capture(tmp_path, state)
    assert before == capture(tmp_path, state)
    assert before["issues"] == [state["open_issues"][0]]
    assert before["budget"]["remaining"] == 7
    assert before["recent_rounds"][0]["tier1_verdict"] == "reject"
    assert before["recent_rounds"][0]["tests_verified"] is False
    assert before["evidence"][0]["status"] == "verified"
    assert "1,38" in before["evidence"][0]["text"]
    (wf / "ROADMAP.md").write_text("A" * 5000 + "Re-evaluate the shifted baseline.")
    updated = capture(tmp_path, state)
    assert updated["digest"] != before["digest"]
    assert updated["roadmap"]["text"].endswith("shifted baseline.")
    state["rounds"][0]["summary"] = "40/60"
    summarized = capture(tmp_path, state)
    assert summarized["digest"] != updated["digest"]
    assert summarized["recent_rounds"][0]["summary"] == "40/60"
    evidence.write_text("seed,score\n1,40\n")
    changed = capture(tmp_path, state)
    assert changed["digest"] != summarized["digest"]
    assert changed["evidence"][0]["status"] == "mismatch"
    assert changed["warnings"] and "1,40" in changed["evidence"][0]["text"]
    evidence.unlink()
    missing = capture(tmp_path, state)
    assert missing["digest"] != changed["digest"]
    assert missing["evidence"][0]["status"] == "missing"
    (active / "attachments").mkdir()
    (active / "attachments/review.json").write_text('{"score": 17}')
    (previous / "03_web_review.md").write_text("first follow-up")
    reviews = capture(tmp_path, state)
    assert reviews["digest"] != missing["digest"]
    assert {d["text"] for d in reviews["artifacts"]} == {"first follow-up", '{"score": 17}'}
    for directory in (wf, previous, active):
        for name in ("00_round_prompt_injection.md", "00_codex_round.md", "00_next_codex_plan.json",
                     "00_codex_plan.json", "relay.lock"):
            (directory / name).write_text("must not invalidate a decision")
    assert capture(tmp_path, state) == reviews


def test_include_only_latest_and_unfinished_batch_context(tmp_path, campaign):
    state, previous, active, _ = campaign
    (previous / "04_triage_decision.md").write_text("previous")
    (active / "03_web_review.md").write_text("new review")
    unrelated = previous.parent / "batch_003_unrelated"
    unrelated.mkdir()
    (unrelated / "04_triage_decision.md").write_text("unrelated")
    assert {f["text"] for f in capture(tmp_path, state)["artifacts"]} == {"previous", "new review"}
    state["status"] = "paused"
    assert [f["text"] for f in capture(tmp_path, state)["artifacts"]] == ["previous"]
    (tmp_path / "workflow/ROADMAP.md").unlink()
    snap = capture(tmp_path, state)
    assert snap["roadmap"]["status"] == "missing" and snap["warnings"]


@pytest.mark.parametrize("key,value", [
    ("loop_type", "paper"), ("loop_id", "other"), ("state_version", 4), ("current_round", 3),
    ("status", "paused"), ("termination", {"max_rounds": 6}), ("rounds_since_human_ack", 3),
    ("open_issues", []), ("active_batch", "03_diagnosis/batch_003_other"),
])
def test_snapshot_binds_scope_and_budget(tmp_path, campaign, key, value):
    state = campaign[0]
    assert capture(tmp_path, state)["digest"] != capture(tmp_path, {**state, key: value})["digest"]


def test_bounded_files_redaction_and_unsafe_locations(tmp_path, campaign):
    state, previous, active, evidence = campaign
    private = tmp_path / ".env"
    private.write_text("private-abc123")
    (active / "sensitive.md").write_text("api_key=private-abc123")
    (active / "link.md").symlink_to(private)
    (active / "attachments").symlink_to(tmp_path, target_is_directory=True)
    (tmp_path / "review.md").write_text("private-abc123")
    records = state["rounds"][0]["evidence_files"]
    state["rounds"][0]["summary"] = 'api_key: "private-abc123"'
    records.extend({"path": str(p)} for p in [
        tmp_path / "../outside.txt", private, active / "link.md", active / "attachments/review.md",
    ])
    with evidence.open("wb") as f:
        f.truncate(MAX_BYTES + 1)
    records.extend([{"path": str(previous / "missing.txt")}] * 100)
    snap = capture(tmp_path, state)
    assert "private-abc123" not in json.dumps(snap)
    assert all(x["status"] == "skipped" for x in snap["evidence"][:5])
    assert len(snap["evidence"]) == MAX_EVIDENCE
    assert any("truncated" in w for w in snap["warnings"])
    assert snap["evidence"][0]["sha256"] is None


def test_local_git_tracks_pending_edits_without_running_filters(tmp_path, campaign):
    state, _, active, _ = campaign

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True,
                       env=dict(PATH=os.defpath, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull),
                       capture_output=True)

    git("init", "-q")
    code = tmp_path / "analysis snapshot.py"
    code.write_text("print(1)")
    git("add", code.name)
    git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "baseline")
    clean = capture(tmp_path, state)
    assert clean["worktree"]["head"] and clean["worktree"]["paths"] == []
    code.write_text("print(2)")
    changed = capture(tmp_path, state)
    assert changed["worktree"]["paths"] == [code.name]
    assert changed["digest"] != clean["digest"]
    code.write_text("print(3)")
    changed_again = capture(tmp_path, state)
    assert changed_again["digest"] != changed["digest"]
    assert "print(3)" not in json.dumps(changed_again)
    (active / "00_codex_plan.json").write_text("{}")
    (tmp_path / "workflow/00_codex_round.md").write_text("new plan")
    (tmp_path / "refresh.lock").write_text("new lock")
    assert capture(tmp_path, state) == changed_again
    (tmp_path / ".gitattributes").write_text("*.py filter=trap")
    git("config", "filter.trap.clean", "touch filter-was-run")
    snap = capture(tmp_path, state)
    assert any("filter" in w for w in snap["warnings"])
    assert not (tmp_path / "filter-was-run").exists()
