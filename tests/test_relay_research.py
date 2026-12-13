"""Shared evidence integration with actual files under a private offline root."""
from copy import deepcopy
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-servers" / "web-md-relay"))
import relay_benchmark as bench
import relay_hypotheses as hypotheses
import relay_manuscript as paper
import relay_research as research


@pytest.fixture
def project(tmp_path):
    (tmp_path / "workflow").mkdir()
    code, manuscript = (bench._lane(tmp_path, kind) for kind in ("code", "paper"))
    events = hypotheses.example_events()
    for event in events:
        if event["type"] == "result":
            name = event['batch'] + '-' + event['candidate'] + '.json'
            event["artifact"] = name
            (tmp_path / name).write_text(json.dumps({k:event[k] for k in ("batch", "candidate", "scores")},
                                                     sort_keys=True))
    for name, contents in paper.example_artifacts(["compact"]).items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents)
    drafts = paper.example_events(["compact"])
    for event in drafts:
        event.pop("confirmed_candidates")
    return tmp_path, code, manuscript, events, drafts


def test_relay_benchmark_is_deterministic():
    a = bench.run()
    assert a == bench.run()
    assert a["ok"] and a["total"] == 19
    assert a["cases"]["stable"]["selected_draft"] == "v2"
    assert a["cases"]["distribution_shift"]["confirmation_gain"] < 0
    assert a["cases"]["stable"]["spent"] == a["cases"]["distribution_shift"]["spent"] == 56


def test_only_frozen_confirmations_can_support_papers(project):
    root, st, ms, events, drafts = project
    bench._commit(root, st, *events[:7])
    proposals = research.snapshot(root, st)["studies"]["main"]["proposals"]
    assert proposals[0]["design"] == {"width":1,"method":"adaptive"}
    assert proposals[0]["ablation"] == "drop"
    bench._commit(root, st, *events[7:9])
    assert not research.completion_ready(root, st)
    with pytest.raises(ValueError, match="unconfirmed"):
        bench._commit(root, ms, *drafts)
    assert "research_program" not in ms
    bench._commit(root, st, *events[9:])
    assert research.completion_ready(root, st)
    bench._commit(root, ms, *drafts[:-1])
    assert not research.completion_ready(root, ms)
    bench._commit(root, ms, drafts[-1])
    assert research.completion_ready(root, ms)
    assert research.verify(root, ms) == 24
    # An unrelated study cannot make a locked manuscript forever unfinishable.
    other = dict(events[0], study="extra", question="Another question?", protocol="Another protocol",
                 independent_budget_basis="Second funded project")
    bench._commit(root, st, other)
    assert research.completion_ready(root, ms)
    with pytest.raises(ValueError, match="already used"):
        bench._commit(root, st, dict(events[1], study="extra"), dict(events[2], study="extra"))
    st["research_program"]["studies"]["main"]["study"]["protocol"] = "changed"
    (root / "workflow/loop_state_code.json").write_text(json.dumps(st))
    with pytest.raises(ValueError, match="Referenced study changed"):
        research.verify(root, ms)


@pytest.mark.parametrize("kind", ["paper_score","paper_review","paper_response","paper_audit","paper_lock"])
def test_mutated_review_json_cannot_be_resigned_as_original(project, kind):
    root, st, ms, events, drafts = project
    bench._commit(root, st, *events)
    record = next(e for e in drafts if e["type"] == kind)
    report = root / record["artifact"]
    report.write_text(json.dumps({**json.loads(report.read_text()), "version": "v99"}))
    record.pop("artifact_sha256")
    with pytest.raises(ValueError, match="mismatch for version"):
        bench._commit(root, ms, *drafts)
    assert "research_program" not in ms


def test_score_cannot_be_swapped_or_misrepresented(project):
    root, st, _, events, _ = project
    bench._commit(root, st, *events[:2])
    event = events[2]
    real = root / event["artifact"]
    original = deepcopy(st)
    for data in ['{}', '{"batch":"screen","batch":"screen"}']:
        real.write_text(data)
        event.pop("artifact_sha256",None)
        with pytest.raises(ValueError):
            bench._commit(root, st, event)
        assert original == st
    real.unlink()
    real.symlink_to(root / events[3]["artifact"])
    with pytest.raises(ValueError, match="redirected"):
        bench._commit(root, st, event)


def test_scheduler_bindings_and_stale_receipts_cannot_be_reassigned(project):
    root, st, _, events, _ = project
    view = bench._commit(root, st, *events[:2])
    left, right, _ = view["pending"]
    first = dict(type="bind_job", key=left["key"], job_id="job-1")
    other = dict(first, key=right["key"])
    bench._commit(root, st, first)
    with pytest.raises(ValueError, match="two assignments"):
        bench._commit(root, st, other)
    with pytest.raises(ValueError, match="Stale"):
        research.apply(root, st, dict(request_id="late", digest=view["digest"], events=[other]))
    assert len(st["research_program"]["jobs"]) == 1


@pytest.mark.parametrize("kind", ["code", "paper"])
def test_perpetual_storage_does_not_grant_or_truncate_a_budget(tmp_path, monkeypatch, kind):
    import loop_controller as lc
    import relay_planning as planning
    import contextlib
    from io import StringIO
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.setenv("CODEX_ACCOUNTS_ROOT", str(tmp_path / "empty"))
    monkeypatch.setenv("WEB_MD_RELAY_NO_AUTOSTART", "1")
    root = tmp_path / "new"
    root.mkdir()
    config = ["configure",str(root),"--loop-type",kind,"--no-web","--no-codex","--no-auto-push",
              "--codex-account-mode","off","--no-backup-auto-redeem"]
    with contextlib.redirect_stdout(StringIO()):
        assert lc.main(config+["--continuous"]) == 0
    st = lc.load_state(root,kind)
    term = st["termination"]
    assert term["remind_after_rounds"] == 0 and term["continuous"]
    assert planning.assess(root, st, kind)["budget"]["remaining"] is None
    for n in range(1, 51):
        st.update(current_round=n, rounds_since_human_ack=n)
        rec=dict(round=n, verdict="needs_targeted_fix", goal_achieved=False)
        st["rounds"].append(rec)
        assert lc.evaluate_termination(st,rec)[2]=="active"
        assert term["max_rounds"] > n
    assert lc.evaluate_termination(st,rec,campaign={"remaining":0})[2]=="budget_exhausted"
    term.pop("continuous")
    term["max_rounds"]=50
    assert lc.evaluate_termination(st,rec)[2]=="budget_exhausted"
    term.update(max_rounds=51,remind_after_rounds=4)
    assert lc.evaluate_termination(st,rec)[2]=="paused"
