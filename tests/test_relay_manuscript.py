"""Synthetic paper evidence only. No model, reviewer or external service is used."""

import copy
import hashlib
import json
from pathlib import Path
import sys

import pytest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-servers" / "web-md-relay"))

import relay_manuscript as paper  # noqa: E402


def before(index):
    events = paper.example_events()
    state = {}
    for event in events[:index]:
        assert paper.apply_event(state, event) is None
    return state, events[index]


def reject(state, event, **changes):
    snapshot = copy.deepcopy(state)
    with pytest.raises(ValueError):
        paper.apply_event(state, dict(event, **changes))
    assert state == snapshot


def test_documented_examples_are_replayable_and_lock_the_best_eligible_draft(tmp_path):
    for path, data in paper.example_artifacts().items():
        destination = tmp_path / path
        assert tmp_path in destination.resolve().parents
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
    events = paper.example_events()
    assert set(e["type"] for e in events) == paper.EVENTS
    state = {}
    assert paper.summary(state)["next"] == "paper_version"
    for e in events:
        assert e["artifact_sha256"] == hashlib.sha256((tmp_path / e["artifact"]).read_bytes()).hexdigest()
        paper.verify_artifact(tmp_path / e["artifact"], e)
        assert e["confirmed_candidates"] == list(paper.EXAMPLE_CANDIDATES[:1 if e["version"] == "v1" else 2])
        assert not paper.summary(state)["ready"]
        paper.apply_event(state, e)
        state = json.loads(json.dumps(state))
    result = paper.summary(state)
    assert result["versions"] == 3
    assert result["ready"] and result["locked"] and result["next"] == "deliver"
    assert result["best"] == result["selected"] == "v2"
    assert not result["open_issues"]
    assert [(d["version"], d["score"], d["eligible"]) for d in result["ranking"]] == [
        ("v1", 10, False), ("v2", 9, True), ("v3", 8, True)]
    assert result["manuscript_sha256"] == events[4]["artifact_sha256"]
    assert result["package_sha256"] == events[-2]["artifact_sha256"]
    assert state["versions"]["v2"]["responses"]["ablate"]["candidate"] == "ablation"
    for e in events:
        reject(state, e, artifact_sha256="f" * 64)


def test_single_confirmed_candidate_example_uses_it_as_supplement(tmp_path):
    winners = ["compact"]
    receipts = paper.example_artifacts(winners)
    state = {}
    for event in paper.example_events(winners):
        path = tmp_path / "receipt"
        path.write_bytes(receipts[event.pop("artifact")])
        event["confirmed_candidates"] = winners
        paper.verify_artifact(path, event)
        paper.apply_event(state, event)
    assert state["versions"]["v1"]["candidates"] == []
    assert state["versions"]["v2"]["responses"]["ablate"]["candidate"] == "compact"
    assert paper.summary(state)["ready"]


@pytest.mark.parametrize("index,field,replacement", [
    (1, "scores", dict.fromkeys(paper.RUBRIC, 0)),
    (2, "checks", dict.fromkeys(paper.CHECKS, 1)),
    (3, "reviewer", "other"), (3, "source", "other"), (3, "issues", []), (3, "verdict", "pass"),
    (5, "candidate", "other"), (5, "response", "rewritten answer"),
    (8, "manuscript_sha256", "d" * 64), (8, "version", "wrong"),
    (-1, "package_sha256", "c" * 64),
])
def test_control_fields_must_match_the_actual_report(tmp_path, index, field, replacement):
    event = paper.example_events()[index]
    report = tmp_path / "review.json"
    report.write_bytes(paper.example_artifacts()[event["artifact"]])
    with pytest.raises(ValueError, match="mismatch"):
        paper.verify_artifact(report, {**event, field: replacement})


@pytest.mark.parametrize("raw", [b"", b"\xff", b"[]", b'{"verdict":"revise","verdict":"pass"}', b"{}"])
def test_no_unstructured_or_duplicate_key_review_receipt(tmp_path, raw):
    path = tmp_path / "receipt"
    path.write_bytes(raw)
    with pytest.raises(ValueError):
        paper.verify_artifact(path, paper.example_events()[8])
    for index in (0, -2):
        paper.verify_artifact(path, paper.example_events()[index])


@pytest.mark.parametrize("bad", [None, "xx", "a" * 63, "z" * 64, "a" * 65, 10])
def test_each_receipt_requires_a_digest(bad):
    reject({}, paper.example_events()[0], artifact_sha256=bad)


def test_immutable_version_registry_and_confirmed_research():
    s, first = before(0)
    reject(s, first, confirmed_candidates=[])
    reject(s, first, candidates="baseline")
    reject(s, first, candidates=["baseline", "baseline"])
    reject(s, first, parent="v0")
    paper.apply_event(s, first)
    reject(s, first, artifact_sha256="f" * 64)
    reject(s, first, version="v2")
    reject(s, first, type="not_an_event")


@pytest.mark.parametrize("i", [1, 2, 3, 5, 7, 8, 9, 15, 16])
def test_cross_version_review_and_relabelled_old_receipts_fail(i):
    s, event = before(i)
    reject(s, event, manuscript_sha256="e" * 64)
    reject(s, event, version="missing")
    reject(s, event, artifact_sha256=paper.example_events()[0]["artifact_sha256"])
    if i in (7, 8):
        reject(s, event, artifact_sha256=paper.example_events()[2 if i == 7 else 3]["artifact_sha256"])


@pytest.mark.parametrize("bad", [-0.1, 10.1, float("nan"), float("inf"), "9", False, None])
def test_scoring_requires_one_complete_finite_assessment(bad):
    s, e = before(1)
    reject(s, e, scores={"clarity": 9})
    reject(s, e, scores={**e["scores"], "clarity": bad})
    paper.apply_event(s, e)
    e["scores"]["evidence"] = 1
    assert s["versions"]["v1"]["score"]["scores"]["evidence"] == 10
    reject(s, e, artifact_sha256="d" * 64)


@pytest.mark.parametrize("i", [1, 2, 3, 8, 9])
def test_no_author_self_review_or_author_source(i):
    s, e = before(i)
    reject(s, e, reviewer=" FIXTURE-Writer ")
    reject(s, e, source="ＦＩＸＴＵＲＥ-desk")
    reject(s, e, source="")
    reject(s, e, reviewer=" ")


def test_audit_is_a_separate_mandatory_gate_and_preserves_adverse_findings():
    s, audit = before(2)
    review = paper.example_events()[3]
    reject(s, review)
    reject(s, audit, checks={"claims": True})
    reject(s, audit, checks={**audit["checks"], "numbers": False})
    reject(s, audit, checks={**audit["checks"], "claims": 1})
    reject(s, audit, issues=review["issues"])
    reject(s, audit, verdict="reject")
    fix = {"id": "bad-citation", "kind": "fix", "detail": "Citation did not support the claim"}
    reject(s, audit, verdict="revise", issues=[fix, fix])
    paper.apply_event(s, dict(audit, verdict="revise", issues=[fix],
                              checks={**audit["checks"], "citations": False}))
    reject(s, review)
    reject(s, audit, artifact_sha256="c" * 64)
    assert paper.summary(s)["next"] == "paper_version"
    revision, response = paper.example_events()[4:6]
    paper.apply_event(s, revision)
    paper.apply_event(s, dict(response, issue="bad-citation", response="Removed the claim"))
    assert paper.summary(s)["open_issues"] == ["bad-citation"]
    for e in paper.example_events()[6:10]:
        paper.apply_event(s, e)
    assert not paper.summary(s)["open_issues"]


def test_responses_require_fresh_evidence_and_repeat_review_on_the_revision():
    s, revision = before(4)
    response = paper.example_events()[5]
    reject(s, response, version="v1", manuscript_sha256=paper.example_events()[0]["artifact_sha256"])
    paper.apply_event(s, revision)
    assert paper.summary(s)["next"] == "paper_response"
    reject(s, paper.example_events()[7])
    reject(s, response, issue="unknown")
    reject(s, response, candidate="baseline")
    reject(s, response, candidate="other", confirmed_candidates=["baseline", "ablation", "other"])
    reject(s, response, confirmed_candidates=["baseline"])
    reject(s, response, response="")
    paper.apply_event(s, response)
    assert paper.summary(s)["open_issues"] == ["ablate"]
    reject(s, response, artifact_sha256="a" * 64)
    reject(s, paper.example_events()[8])


def test_two_independent_final_votes_cannot_come_from_one_reviewer_or_audit_source():
    s, review = before(9)
    assert paper.summary(s)["best"] is None
    assert paper.summary(s)["next"] == "paper_review"
    reject(s, review, reviewer="fixture-A")
    reject(s, review, source="fixture-source-a")
    reject(s, review, reviewer="FIXTURE-auditor")
    reject(s, review, source="fixture-audit")
    reject(s, paper.example_events()[-2])
    paper.apply_event(s, review)
    assert paper.summary(s)["best"] == "v2"
    assert paper.summary(s)["next"] == "paper_package"


def test_package_and_final_lock_cannot_skip_selection_or_evidence_recheck():
    s, package = before(15)
    lock = paper.example_events()[-1]
    reject(s, package, version="v3", manuscript_sha256=s["versions"]["v3"]["manuscript_sha256"])
    reject(s, package, reproduced=False)
    reject(s, package, reproduced=1)
    reject(s, package, report=" ")
    reject(s, lock)
    paper.apply_event(s, package)
    assert paper.summary(s)["next"] == "paper_lock"
    reject(s, lock, package_sha256="a" * 64)
    reject(s, lock, confirmed_candidates=["baseline"])
    reject(s, lock, version="v3", manuscript_sha256=s["versions"]["v3"]["manuscript_sha256"])
    paper.apply_event(s, lock)
    assert paper.summary(s)["selected"] == "v2"


def test_new_unresolved_finding_blocks_delivery_even_with_a_package():
    s, lock = before(16)
    extra = dict(paper.example_events()[9], reviewer="another", source="other-panel",
                 artifact_sha256="b" * 64, verdict="reject",
                 issues=[dict(id="new", kind="fix", detail="Missing negative result")])
    paper.apply_event(s, extra)
    assert paper.summary(s)["open_issues"] == ["new"]
    reject(s, lock)
    reject(s, paper.example_events()[-2], version="v3", artifact_sha256="a" * 64,
           manuscript_sha256=s["versions"]["v3"]["manuscript_sha256"])
