"""Offline research-relay benchmark. No credentials, external models or scheduler."""
from __future__ import annotations

import json
from pathlib import Path
import random
from tempfile import TemporaryDirectory

import relay_hypotheses as experiments
import relay_manuscript as manuscript
import relay_research as relay


def _lane(root, kind):
    return dict(loop_type=kind, loop_id="benchmark_" + kind, current_round=1, status="running",
                wsl_project_root=str(root))


def _commit(root, state, *events):
    """Simulate a fresh host and a repeated delivery after every mutation."""
    view = relay.snapshot(root, state)
    packet = dict(digest=view["digest"], request_id=f'event_{view["applied"]}', events=list(events))
    if relay.apply(root, state, packet):
        raise RuntimeError("Unexpected duplicate")
    file = root / "workflow" / f'loop_state_{state["loop_type"]}.json'
    file.write_text(json.dumps(state, sort_keys=True))
    state.update(json.loads(file.read_text()))
    if not relay.apply(root, state, packet) or json.loads(file.read_text()) != state:
        raise RuntimeError("Redelivery changed the ledger")
    return relay.snapshot(root, state)


def _loss(design, sample, shifted):
    # Matched inputs and noise. A sign change in the held-out response
    # provides a case where promoting the development winner is wrong.
    rng = random.Random("relay-v1-" + sample)
    x = rng.uniform(0.5, 2)
    y = (-x if shifted and sample.startswith("h") else x) + rng.uniform(-0.01, 0.01)
    if design["method"] == "fixed":
        slope = -0.25 * (design["width"] - 1)
    else:
        slope = 0.9 if "width" not in design else 1 - 0.25 * (design["width"] - 1)
    return round((slope * x - y) ** 2, 10)


def _collect(root, state, shifted):
    view = relay.snapshot(root, state)
    jobs = view["pending"]
    # Simulate workers reporting out of submission order.
    for job in reversed(jobs):
        result = dict(batch=job["batch"], candidate=job["candidate"],
                      scores={u: _loss(job["design"], u, shifted) for u in job["units"]})
        path = root / (job["key"] + ".json")
        path.write_text(json.dumps(result, sort_keys=True))
        view = _commit(root, state, dict(type="result", artifact=path.name, **result))
    return view["studies"]["main"]


def _case(root, shifted):
    (root / "workflow").mkdir()
    code, paper = _lane(root, "code"), _lane(root, "paper")
    template = experiments.example_events()
    protocol = dict(template[0], budget=56, development=[f"d{i}" for i in range(8)],
                    confirmation=[f"h{i}" for i in range(8)], metric="squared_error")
    (root / "prior.txt").write_text("Synthetic prior trial. A change in slope may invalidate development gains.")
    _commit(root, code, dict(type="failure", source="prior.txt", finding="Possible sign reversal",
                             implication="Check transfer on the frozen split.", artifact="prior.txt"),
            protocol, template[1])
    screen = _collect(root, code, shifted)
    _commit(root, code, template[5])
    drop = _collect(root, code, shifted)
    # One remaining development slot. Select the proposed controlled swap.
    child, = drop["proposals"]
    _commit(root, code, dict(type="plan", batch="redesign", candidates=[child]))
    dev = _collect(root, code, shifted)
    precheck = relay.completion_ready(root, code)
    _commit(root, code, dict(type="confirm", batch="heldout"))
    done = _collect(root, code, shifted)
    checks = dict(eliminated=screen["winner"] == "adaptive" and screen["negative"][0]["candidate"] == "wide",
                  inherited=bool(relay.snapshot(root, code)["archived_failures"]),
                  ablation=drop["ablations"]["drop"]["component_effect"] < 0,
                  redesign=dev["winner"] == child["id"] and dev["lineage"][0]["gain"] > 0,
                  frozen=not precheck and not dev["confirmed"] and dev["ranking"] == done["ranking"],
                  budget=done["budget"]["spent"] == done["budget"]["allocated"] == 56,
                  confirmation=done["stage"] == ("confirmation_failed" if shifted else "confirmed"))
    if shifted:
        checks["negative_retained"] = (not done["confirmed"] and done["negative"][-1]["split"] == "confirmation"
                                       and not relay.snapshot(root, paper)["confirmed_candidates"])
    else:
        ids = [child["id"]]
        for name, data in manuscript.example_artifacts(ids).items():
            path = root / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(data)
        for event in manuscript.example_events(ids):
            event.pop("confirmed_candidates")
            view = _commit(root, paper, event)
        checks["selection"] = view["paper"]["selected"] == "v2" and not view["paper"]["open_issues"]
        checks["delivery"] = relay.completion_ready(root, paper) and relay.verify(root, paper) == 25
    tamper = root / "prior.txt"
    tamper.write_text("changed")
    try:
        relay.verify(root, code)
    except ValueError:
        checks["tamper_detected"] = True
    else:
        checks["tamper_detected"] = False
    return dict(checks=checks, spent=done["budget"]["spent"], paired_samples_per_split=8,
                evidence=done["stage"], development_gain=dev["ranking"][0]["gain"],
                confirmation_gain=done["confirmations"][0]["gain"],
                selected_draft=relay.snapshot(root, paper)["paper"].get("selected"),
                idempotent_replays=sum(relay.snapshot(root, lane)["applied"] for lane in (code, paper)))


def run():
    results = {}
    for name, shift in (("stable", False), ("distribution_shift", True)):
        with TemporaryDirectory(prefix="relay-benchmark-") as folder:
            results[name] = _case(Path(folder).resolve(), shift)
    checks = [v for case in results.values() for v in case["checks"].values()]
    return dict(benchmark="relay-v1", synthetic=True, passed=sum(checks), total=len(checks), ok=all(checks),
                cases=results, metric="Paired mean squared error reduction vs fixed control. Higher is better.",
                scope="Offline numeric trials and synthetic manuscript receipts. No model or human quality inference.")


if __name__ == "__main__":
    report = run()
    print(json.dumps(report, indent=2, allow_nan=False))
    raise SystemExit(0 if report["ok"] else 1)
