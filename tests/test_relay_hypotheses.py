"""Paired candidate races, frozen confirmation and evidence-bound redesign."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp-servers" / "web-md-relay"))
import relay_hypotheses as policy  # noqa: E402


def measure(batch, candidate, scores):
    data = dict(batch=batch, candidate=candidate, scores=scores)
    digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    return dict(type="result", artifact_sha256=digest, **data)


def replay(events):
    state = {}
    for event in events:
        policy.apply_event(state, event)
        # Simulate a new process reading an atomically saved ledger.
        state = json.loads(json.dumps(state, sort_keys=True, allow_nan=False))
    return state


def rejected(state, event):
    before = deepcopy(state)
    with pytest.raises(ValueError):
        policy.apply_event(state, event)
    assert state == before


def test_example_runs_and_preserves_all_grades_of_evidence():
    events = policy.example_events()
    assert policy.summary({}) == {}
    for e in events:
        assert e["type"] in policy.EVENTS
        if e["type"] == "result":
            assert e == measure(e["batch"], e["candidate"], e["scores"])
    developing = policy.summary(replay(events[:-3]))
    assert developing["winner"] == "compact" and developing["confirmed"] is None
    assert developing["ablations"]["drop"]["component_effect"] == -1
    assert developing["lineage"][0]["parent"] == "adaptive"
    assert developing["lineage"][0]["gain"] == 2.5
    assert developing["lineage"][0]["ablation"] == "drop"
    assert (developing["lineage"][0]["before"], developing["lineage"][0]["after"]) == (2, 1)
    assert "h1" not in json.dumps(developing)
    final = policy.summary(replay(events))
    assert final["frozen"] and final["selection_frozen"] and final["finished"]
    assert final["stage"] == "confirmed" and final["confirmed"] == "compact"
    assert final["pending"] == [] and final["budget"] == {
        "limit": 24, "allocated": 14, "spent": 14, "remaining": 10, "reserved_for_confirmation": 0}
    assert final["ranking"] == developing["ranking"]
    assert final["negative"][0]["candidate"] == "wide"
    assert final["negative"][0]["status"] == "eliminated"
    assert final["confirmations"][0]["gain"] == 4
    assert final["confirmations"][0]["artifact_sha256"] == events[-1]["artifact_sha256"]
    for event in [events[0], events[1], events[-1], dict(type="reopen", confirmation=["n1", "n2"])]:
        rejected(replay(events), event)


@pytest.mark.parametrize("edit", [
    {"direction": "auto"}, {"budget": 9}, {"budget": True}, {"budget": 24.5}, {"protocol": " "},
    {"question": ""}, {"metric": ""}, {"development": []}, {"confirmation": []},
    {"development": ["d1", "D1"]}, {"confirmation": ["Ｄ1", "unused"]}, {"confirmation": ["h1", "h1"]},
])
def test_protocol_and_splits_are_fixed_before_work(edit):
    rejected({}, {**policy.example_events()[0], **edit})


def test_shared_baseline_parallel_slots_and_worker_order_do_not_affect_selection():
    events = policy.example_events()
    state = replay(events[:2])
    view = policy.summary(state)
    assert [job["candidate"] for job in view["pending"]] == ["base", "adaptive", "wide"]
    assert all(job["units"] == ["d1", "d2"] and job["cost"] == 2 for job in view["pending"])
    assert view["budget"]["allocated"] == 6 and view["budget"]["spent"] == 0
    view["pending"][0]["design"]["width"] = 700
    events[1]["candidates"][0]["design"]["width"] = 900
    assert state["designs"]["base"]["design"]["width"] == 1
    assert state["designs"]["adaptive"]["design"]["width"] == 2
    policy.apply_event(state, events[3])
    policy.apply_event(state, events[2])
    partial = policy.summary(state)
    assert partial["ranking"] == [] and partial["winner"] is None
    assert partial["budget"]["spent"] == 4 and partial["budget"]["allocated"] == 6
    for early in [events[1], events[5], events[9], events[3]]:
        rejected(state, early)
    policy.apply_event(state, events[4])
    assert policy.summary(state) == policy.summary(replay(policy.example_events()[:5]))
    assert [x["candidate"] for x in policy.summary(replay(policy.example_events()[:8]))["pending"]] == ["compact"]


@pytest.mark.parametrize("direction,scores,expected", [
    ("min", [(2, 4), (2, 4), (2, 5)], None),
    ("max", [(2, 4), (2, 4), (2, 5)], "wide"),
    ("max", [(2, 4), (4, 4), (3, 5)], "adaptive"),
    ("min", [(2, 4), (3, 1), (1, 3)], "adaptive"),
])
def test_direction_and_ties_are_preregistered(direction, scores, expected):
    start = policy.example_events()[:2]
    start[0]["direction"] = direction
    results = [measure("screen", name, dict(zip(("d1", "d2"), pair)))
               for name, pair in zip(("base", "adaptive", "wide"), scores)]
    for order in [results, results[::-1]]:
        state = replay(start + order)
        assert policy.summary(state)["winner"] == expected
        if expected is None:
            rejected(state, dict(type="confirm", batch="blind"))


@pytest.mark.parametrize("patch", [
    {"candidate": "unplanned"}, {"batch": "other"}, {"scores": {"d1": 1}},
    {"scores": {"d1": 4, "d2": 5, "h2": 1}}, {"scores": {"h1": 1, "h2": 1}},
    {"scores": {"d1": 0, "d2": True}}, {"scores": {"d1": float("nan"), "d2": 1}},
    {"scores": {"d1": 0, "d2": -float("inf")}}, {"artifact_sha256": "g" * 64},
    {"artifact_sha256": ""}, {"direction": "max"}, {"protocol": "easier cases"}, {"budget": 200},
])
def test_unallocated_unpaired_or_nonfinite_measurement_is_atomic(patch):
    events = policy.example_events()
    rejected(replay(events[:2]), {**events[2], **patch})


def test_no_duplicate_consumption_hash_replay_or_capacity_increase():
    events = policy.example_events()
    state = replay(events[:3])
    rejected(state, events[2])
    rejected(state, {**events[3], "artifact_sha256": events[2]["artifact_sha256"].upper()})
    rejected(state, {**events[0], "budget": 100})
    rejected(state, {"type": "increase", "budget": 100})
    events[0]["budget"] = 10  # Exact room for screening and a single independent pair.
    state = replay(events[:5])
    rejected(state, events[5])
    policy.apply_event(state, events[9])
    assert policy.summary(state)["budget"]["remaining"] == 0
    assert [job["candidate"] for job in policy.summary(state)["pending"]] == ["base", "adaptive"]
    policy.apply_event(state, events[-2])
    policy.apply_event(state, measure("holdout", "adaptive", {"h1": 7, "h2": 9}))
    assert not policy.summary(state)["can_reopen"]
    rejected(state, dict(type="reopen", confirmation=["n1", "n2"]))


def test_renaming_a_loser_or_changing_unmeasured_components_cannot_authorize_reruns():
    events = policy.example_events()
    state = replay(events[:7])
    child = events[7]["candidates"][0]
    for patch in [
        {"parent": "wide"}, {"ablation": "screen"}, {"ablation": "future"}, {"id": "WIDE"},
        {"design": {"method": "fixed", "width": 3}},
        {"design": {"method": "adaptive", "width": 1, "new_feature": 7}},
        {"design": {"method": " ADAPTIVE ", "width": 2.0}},
        {"design": {"width": 4, "method": "fixed"}, "hypothesis": "Just a new label"},
        {"design": {"method": "adaptive", "width": 2, "name": "again"}},
    ]:
        rejected(state, {**events[7], "candidates": [{**child, **patch}]})
    rejected(state, {**events[5], "batch": "repeat"})
    rejected(state, {**events[5], "batch": "fake", "component": "missing"})
    rejected(state, {**events[7], "candidates": [child, {**child, "id": "same"}]})
    rejected(state, {**events[7], "batch": "screen"})


def test_ablation_reuses_an_already_measured_identical_control_at_zero_cost():
    events = policy.example_events()
    events[0]["control"]["design"] = {"method": "adaptive"}
    events[0]["budget"] = 10
    view = policy.summary(replay(events[:6]))
    row = view["ablations"]["drop"]
    assert row["against"] == "base" and row["reused"] and row["component_effect"] == 2
    assert not view["pending"] and view["budget"]["allocated"] == 6


@pytest.mark.parametrize("reuse,expected", [(True, True), (False, False)])
def test_reopening_accounts_for_the_cost_of_a_missing_ablation(reuse, expected):
    events = policy.example_events()
    events[0]["budget"] = 16
    if reuse:
        events[0]["control"]["design"] = {"method": "adaptive"}
    state = replay(events[:5] + events[9:11] + [measure("holdout", "adaptive", {"h1": 9, "h2": 9})])
    assert policy.summary(state)["can_reopen"] is expected
    reopen = dict(type="reopen", confirmation=["n1", "n2"])
    if not reuse:
        rejected(state, reopen)
        return
    policy.apply_event(state, reopen)
    policy.apply_event(state, events[5])
    assert policy.summary(state)["ablations"]["drop"]["reused"]
    policy.apply_event(state, events[7])
    assert policy.summary(state)["budget"]["remaining"] == 4


def test_failed_confirmation_requires_a_redesign_and_new_unseen_data():
    events = policy.example_events()
    state = replay(events[:-1])
    assert policy.summary(state)["selection_frozen"] and not policy.summary(state)["finished"]
    for event in [events[5], events[7], events[9], dict(type="reopen", confirmation=["n1", "n2"])]:
        rejected(state, event)
    rejected(state, measure("holdout", "adaptive", {"h1": 2, "h2": 4}))
    rejected(state, measure("holdout", "compact", {"d1": 2, "d2": 4}))
    policy.apply_event(state, measure("holdout", "compact", {"h1": 9, "h2": 10}))
    failed = policy.summary(state)
    assert failed["stage"] == "confirmation_failed" and failed["can_reopen"]
    assert not failed["finished"] and not failed["confirmed"]
    assert failed["negative"][-1]["split"] == "confirmation"
    assert failed["negative"][-1]["gain"] == -2
    for units in [["n1"], ["h1", "n1"], ["H2", "n2"], ["D1", "n2"], ["n1", "n1"]]:
        rejected(state, dict(type="reopen", confirmation=units))
    policy.apply_event(state, dict(type="reopen", confirmation=["n1", "n2"]))
    assert policy.summary(state)["winner"] is None
    rejected(state, dict(type="confirm", batch="retry"))
    rejected(state, {**events[7], "batch": "copy"})
    redesign = {**events[7]["candidates"][0], "id": "balanced", "design": {"method": "adaptive", "width": 3}}
    policy.apply_event(state, dict(type="plan", batch="new", candidates=[redesign]))
    policy.apply_event(state, measure("new", "balanced", {"d1": 4, "d2": 5}))
    policy.apply_event(state, dict(type="confirm", batch="retry"))
    assert all(job["units"] == ["n1", "n2"] for job in policy.summary(state)["pending"])
    policy.apply_event(state, measure("retry", "balanced", {"n1": 2, "n2": 3}))
    policy.apply_event(state, measure("retry", "base", {"n1": 4, "n2": 6}))
    final = policy.summary(state)
    assert final["confirmed"] == "balanced" and final["finished"]
    assert final["budget"]["spent"] == 20 and len(final["confirmations"]) == 2
    assert failed["negative"][-1] in final["negative"]
