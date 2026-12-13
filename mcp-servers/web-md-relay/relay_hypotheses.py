"""Deterministic, paired experiments for one registered research objective.

One unit buys one score on one frozen sample. A batch reserves all of its
jobs before any result is visible. The caller verifies artifact files, locks
the ledger, deduplicates event IDs and commits the resulting JSON atomically.
This module schedules work, never runs an experiment or grants authorization.
"""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
import re
import unicodedata


EVENTS = {"study", "plan", "result", "ablation", "confirm", "reopen"}
_FIELDS = {
    "study": "question metric direction budget protocol development confirmation control",
    "plan": "batch candidates",
    "result": "batch candidate scores artifact_sha256",
    "ablation": "batch parent component",
    "confirm": "batch",
    "reopen": "confirmation",
}
_METADATA = set("name id tag label alias hypothesis seed split dataset protocol metric direction budget cost".split())


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _text(value):
    _require(isinstance(value, str) and 0 < len(value.strip()) <= 2400, "Expected nonempty text")
    return value.strip()


def _key(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _identifier(value):
    _require(isinstance(value, str) and re.fullmatch(r"[\w][\w.:-]{0,95}", value), "Invalid identifier")
    return value


def _number(value):
    _require(type(value) in (float, int) and abs(value) <= 1e100, "Expected a finite numeric measurement")
    return value


def _units(values, excluded=()):
    _require(isinstance(values, list) and values, "Supply a nonempty sample list")
    keys = [_key(_identifier(x)) for x in values]
    _require(len(set(keys)) == len(keys) and not set(keys).intersection(map(_key, excluded)),
             "Repeated sample or overlap with a frozen split")
    return values


def _fingerprint(design):
    """Compare interventions by their components, excluding display IDs and prose."""
    _require(isinstance(design, dict), "Expected a component map")
    parts = {}
    for name, value in design.items():
        key = _key(_identifier(name))
        _require(key not in _METADATA and key not in parts, "Use only distinct intervention components")
        if isinstance(value, str):
            value = _key(_text(value))
        elif type(value) is not bool:
            value = _number(value)
            if isinstance(value, float) and value.is_integer():
                value = int(value)
        parts[key] = value
    return json.dumps(parts, sort_keys=True)


def _candidate(item, child=False):
    expected = {"id", "hypothesis", "design"} | ({"parent", "ablation"} if child else set())
    _require(isinstance(item, dict) and set(item) == expected, "Supply the candidate and its required provenance")
    name = _identifier(item["id"])
    _require(not _key(name).startswith("ablate_"), "Reserved ablation ID")
    _text(item["hypothesis"])
    _fingerprint(item["design"])
    return name


def _study(event):
    _text(event["question"])
    _text(event["protocol"])
    _text(event["metric"])
    _require(event["direction"] in ("min", "max"), "Unknown metric direction")
    dev = _units(event["development"])
    holdout = _units(event["confirmation"], dev)
    budget = event["budget"]
    _require(type(budget) is int and budget >= 3 * len(dev) + 2 * len(holdout),
             "Insufficient budget for a control, two candidates and independent confirmation")
    base = _candidate(event["control"])
    return {"study": event, "frozen": True, "stage": "development", "finished": False,
            "confirmation_sets": [holdout], "batches": {}, "order": [],
            "designs": {base: event["control"]}}


def _generation(st):
    return len(st["confirmation_sets"]) - 1


def _units_for(st, batch):
    if batch["kind"] == "confirm":
        return st["confirmation_sets"][batch["generation"]]
    return st["study"]["development"]


def _budget(st):
    allocated = spent = 0
    for batch in st["batches"].values():
        size = len(_units_for(st, batch))
        allocated += size * len(batch["jobs"])
        spent += size * len(batch["results"])
    limit = st["study"]["budget"]
    reserved = 2 * len(st["confirmation_sets"][-1]) if st["stage"] == "development" else 0
    return {"limit": limit, "allocated": allocated, "spent": spent, "remaining": limit - allocated,
            "reserved_for_confirmation": reserved}


def _measurements(st):
    """Do not rank a partial race, including when a fast worker reports first."""
    measured = {}
    for name in st["order"]:
        batch = st["batches"][name]
        if batch["kind"] != "confirm" and len(batch["results"]) == len(batch["jobs"]):
            measured.update(batch["results"])
    return measured


def _comparison(st, results, candidate, against):
    scores = results[candidate]["scores"]
    control = results[against]["scores"]
    sign = 1 if st["study"]["direction"] == "max" else -1
    gain = sign * math.fsum(scores[u] - control[u] for u in control) / len(scores)
    return {"candidate": candidate, "mean": math.fsum(scores.values()) / len(scores),
            "gain": gain, "against": against, "artifact_sha256": results[candidate]["artifact_sha256"],
            "reference_sha256": results[against]["artifact_sha256"]}


def _ranking(st, measured):
    base = st["study"]["control"]["id"]
    rows = []
    for name in st["order"]:
        batch = st["batches"][name]
        if batch["kind"] != "plan":
            continue
        for candidate in batch["jobs"]:
            if candidate != base and candidate in measured:
                item = st["designs"][candidate]
                rows.append(dict(_comparison(st, measured, candidate, base), batch=name,
                                 hypothesis=item["hypothesis"], design=item["design"],
                                 generation=batch["generation"], split="development"))
    # A tie with the control keeps the control. Ties between improvements
    # retain the preregistered candidate order, independent of worker timing.
    rows.sort(key=lambda row: -row["gain"])
    winner = None
    for row in rows:
        if row["generation"] != _generation(st):
            row["status"] = "retired"
        elif winner is None and row["gain"] > 0:
            winner = row["candidate"]
            row["status"] = "selected"
        else:
            row["status"] = "eliminated"
    return rows, winner


def _children(st, event):
    items = event["candidates"]
    first = not st["order"]
    _require(isinstance(items, list) and len(items) >= (2 if first else 1),
             "Plan a parallel initial race or a nonempty redesign batch")
    designs = {_fingerprint(item["design"]) for item in st["designs"].values()}
    names = set(map(_key, st["designs"]))
    new = {}
    for item in items:
        name = _candidate(item, child=not first)
        fingerprint = _fingerprint(item["design"])
        _require(_key(name) not in names and fingerprint not in designs, "Repeated candidate or renamed intervention")
        if not first:
            parent = _identifier(item["parent"])
            study = st["batches"].get(_identifier(item["ablation"]))
            _require(study and study["kind"] == "ablation" and study["parent"] == parent,
                     "Redesign must cite a measured ablation of this parent")
            component = study["component"]
            original = st["designs"][parent]["design"]
            revised = item["design"]
            _require(component in revised and set(revised) == set(original)
                     and all(type(revised[k]) is type(v) and revised[k] == v
                             for k, v in original.items() if k != component),
                     "Change only the experimentally ablated component")
        names.add(_key(name))
        designs.add(fingerprint)
        new[name] = item
    return new


def _ablation(st, event):
    parent = _identifier(event["parent"])
    component = _identifier(event["component"])
    _require(parent in st["designs"] and parent != st["study"]["control"]["id"]
             and not parent.startswith("ablate_"), "Ablate a measured development candidate")
    reduced = dict(st["designs"][parent]["design"])
    _require(component in reduced, "Missing component")
    del reduced[component]
    _require(not any(b.get("parent") == parent and b.get("component") == component
                     for b in st["batches"].values()), "Ablation already tested")
    # Reuse a matched development control instead of charging for a rerun.
    fingerprint = _fingerprint(reduced)
    for name, item in st["designs"].items():
        if _fingerprint(item["design"]) == fingerprint:
            return name, {}
    name = "ablate_" + event["batch"]
    if len(name) > 96:
        name = "ablate_" + hashlib.sha256(name.encode()).hexdigest()
    _require(name not in st["designs"], "Duplicate ablation ID")
    return name, {name: {"id": name, "hypothesis": f"Remove {component} from {parent}", "design": reduced}}


def _schedule(st, event):
    name = _identifier(event["batch"])
    _require(_key(name) not in map(_key, st["order"]), "Batch already scheduled")
    kind = event["type"]
    base = st["study"]["control"]["id"]
    batch = {"kind": kind, "generation": _generation(st), "results": {}}
    new = {}
    if kind == "plan":
        new = _children(st, event)
        batch["jobs"] = ([] if st["order"] else [base]) + list(new)
    elif kind == "ablation":
        candidate, new = _ablation(st, event)
        batch.update(candidate=candidate, parent=event["parent"], component=event["component"], jobs=list(new))
    else:
        _, winner = _ranking(st, _measurements(st))
        _require(winner, "No newly measured candidate beats the development control")
        batch["jobs"] = [base, winner]
    budget = _budget(st)
    available = budget["remaining"] - (0 if kind == "confirm" else budget["reserved_for_confirmation"])
    _require(len(batch["jobs"]) * len(_units_for(st, batch)) <= available,
             "Insufficient budget for the complete paired batch and frozen confirmation")
    st["designs"].update(new)
    st["batches"][name] = batch
    st["order"].append(name)
    if kind == "confirm":
        st["stage"] = "confirmation"


def _result(st, event):
    name = _identifier(event["batch"])
    _require(st["order"] and st["order"][-1] == name, "No matching active batch")
    batch = st["batches"][name]
    candidate = _identifier(event["candidate"])
    _require(candidate in batch["jobs"] and candidate not in batch["results"], "Unallocated or repeated result")
    digest = event["artifact_sha256"]
    _require(isinstance(digest, str) and re.fullmatch("[0-9a-fA-F]{64}", digest), "Missing evidence digest")
    digest = digest.lower()
    _require(not any(r["artifact_sha256"] == digest for b in st["batches"].values()
                     for r in b["results"].values()), "Evidence already consumed")
    units = _units_for(st, batch)
    scores = event["scores"]
    _require(isinstance(scores, dict) and set(scores) == set(units), "Use exactly the allocated sample IDs")
    batch["results"][candidate] = {"scores": {u: _number(scores[u]) for u in units}, "artifact_sha256": digest}
    if batch["kind"] == "confirm" and len(batch["results"]) == 2:
        base, winner = batch["jobs"]
        paired = _comparison(st, batch["results"], winner, base)
        st["finished"] = paired["gain"] > 0
        st["stage"] = "confirmed" if st["finished"] else "confirmation_failed"


def _can_reopen(st):
    if st["stage"] != "confirmation_failed":
        return False
    study = st["study"]
    # Include the cost of generating the first ablation if no paired,
    # already-measured intervention can serve as the reduced design.
    dev_cost = len(study["development"])
    available = _budget(st)["remaining"] - 2 * len(study["confirmation"])
    if available < dev_cost:
        return False
    if available >= 2 * dev_cost or any(b["kind"] == "ablation" for b in st["batches"].values()):
        return True
    known = {_fingerprint(item["design"]) for item in st["designs"].values()}
    return any(_fingerprint({k: v for k, v in item["design"].items() if k != removed}) in known
               for name, item in st["designs"].items() if name != study["control"]["id"]
               for removed in item["design"])


def apply_event(state: dict, event: dict) -> None:
    """Validate one event before changing the caller's in-memory state."""
    _require(isinstance(event, dict) and isinstance(event.get("type"), str) and event["type"] in EVENTS,
             "Unknown research event")
    kind = event["type"]
    _require(set(event) == {"type", *_FIELDS[kind].split()}, f"Unexpected or missing {kind} fields")
    event = deepcopy(event)
    if kind == "study":
        _require(not state, "Study protocol and budget are frozen")
        state.update(_study(event))
        return
    _require(state and not state["finished"], "Open a study before recording work. Confirmed studies are closed.")
    if kind == "result":
        _result(state, event)
        return
    if kind == "reopen":
        _require(state["stage"] == "confirmation_failed", "Only failed confirmation permits a fresh holdout")
        used = state["study"]["development"] + [u for group in state["confirmation_sets"] for u in group]
        fresh = _units(event["confirmation"], used)
        _require(len(fresh) == len(state["study"]["confirmation"]), "Keep the frozen confirmation size")
        _require(_can_reopen(state), "Insufficient remaining budget for ablation, redesign and confirmation")
        state["confirmation_sets"].append(fresh)
        state["stage"] = "development"
        return
    _require(state["stage"] == "development", "Selection frozen for independent confirmation")
    if state["order"]:
        batch = state["batches"][state["order"][-1]]
        _require(len(batch["jobs"]) == len(batch["results"]), "Finish every allocated comparison first")
    _schedule(state, event)


def _suggest_children(state, ablations, pending):
    """Generate unmeasured single-component variants from observed alternatives.

    A harmful component motivates a swap. Other changes require a new
    hypothesis from the research owner. Proposals never reserve a job.
    """
    if pending or state["stage"] != "development":
        return []
    budget = _budget(state)
    capacity = (budget["remaining"] - budget["reserved_for_confirmation"]) // len(state["study"]["development"])
    if capacity <= 0:
        return []
    designs = {k: d["design"] for k, d in state["designs"].items()}
    known = {_fingerprint(d) for d in designs.values()}
    proposals = []
    for batch, result in sorted(ablations.items(), key=lambda row: (row[1]["component_effect"], row[0])):
        if result["component_effect"] >= 0:
            continue
        parent, field = result["parent"], result["component"]
        for ref, other in sorted(designs.items()):
            if field not in other or type(other[field]) is not type(designs[parent][field]):
                continue
            variant = {**designs[parent], field:other[field]}
            key = _fingerprint(variant)
            if key in known:
                continue
            name = "variant_" + hashlib.sha256(key.encode()).hexdigest()[:12]
            if name in designs:
                continue
            known.add(key)
            proposals.append(dict(id=name, parent=parent, ablation=batch, design=variant,
                                  hypothesis=f"Test {field} from {ref} on {parent} after removal improved the metric."))
            if len(proposals) >= capacity:
                return proposals
    return proposals


def summary(state: dict) -> dict:
    if not state:
        return {}
    study = state["study"]
    measured = _measurements(state)
    ranking, winner = _ranking(state, measured)
    negative = [r for r in ranking if r["gain"] <= 0]
    pending, ablations, confirmations, lineage = [], {}, [], []
    for name in state["order"]:
        batch = state["batches"][name]
        units = _units_for(state, batch)
        split = "confirmation" if batch["kind"] == "confirm" else "development"
        for candidate in batch["jobs"]:
            if candidate not in batch["results"]:
                item = state["designs"][candidate]
                pending.append(dict(batch=name, candidate=candidate, split=split, units=units,
                                    cost=len(units), design=item["design"], hypothesis=item["hypothesis"]))
        if len(batch["results"]) != len(batch["jobs"]):
            continue
        if batch["kind"] == "ablation":
            parent = batch["parent"]
            effect = _comparison(state, measured, parent, batch["candidate"])
            ablations[name] = dict(effect, component=batch["component"], parent=parent, reused=not batch["jobs"],
                                   component_effect=effect["gain"], split=split)
        elif batch["kind"] == "confirm":
            base, selected = batch["jobs"]
            result = dict(_comparison(state, batch["results"], selected, base), batch=name, split=split)
            confirmations.append(result)
            if result["gain"] <= 0:
                negative.append(result)
        else:
            for child in batch["jobs"]:
                item = state["designs"][child]
                if "parent" in item:
                    parent = item["parent"]
                    component = ablations[item["ablation"]]["component"]
                    lineage.append(dict(_comparison(state, measured, child, parent), batch=name, parent=parent,
                                        ablation=item["ablation"], component=component,
                                        before=state["designs"][parent]["design"][component],
                                        after=item["design"][component]))
    return deepcopy({**{k: study[k] for k in ("question", "metric", "direction", "protocol")},
                     "stage": state["stage"], "frozen": state["frozen"], "finished": state["finished"],
                     "selection_frozen": state["stage"] != "development", "can_reopen": _can_reopen(state),
                     "budget": _budget(state), "pending": pending, "ranking": ranking, "winner": winner,
                     "confirmed": winner if state["finished"] else None, "confirmations": confirmations,
                     "negative": negative, "ablations": ablations, "lineage": lineage,
                     "proposals": _suggest_children(state, ablations, pending)})


def example_events() -> list[dict]:
    """Synthetic paired-loss example. The four batches cost 6 + 2 + 2 + 4 units."""
    def result(batch, candidate, a, b):
        units = ("h1", "h2") if batch == "holdout" else ("d1", "d2")
        record = dict(batch=batch, candidate=candidate, scores=dict(zip(units, (a, b))))
        digest = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()
        return dict(type="result", artifact_sha256=digest, **record)

    return [
        dict(type="study", question="Does adaptation reduce paired loss?", metric="loss", direction="min",
             budget=24, protocol="Paired mean loss, fixed inputs and one evaluation per unit.",
             development=["d1", "d2"], confirmation=["h1", "h2"],
             control=dict(id="base", hypothesis="Fixed rule", design={"method": "fixed", "width": 1})),
        dict(type="plan", batch="screen", candidates=[
            dict(id="adaptive", hypothesis="Adapt the rule", design={"method": "adaptive", "width": 2}),
            dict(id="wide", hypothesis="Increase width", design={"method": "fixed", "width": 4})]),
        result("screen", "base", 6, 8), result("screen", "adaptive", 4, 6), result("screen", "wide", 8, 9),
        dict(type="ablation", batch="drop", parent="adaptive", component="width"),
        result("drop", "ablate_drop", 3, 5),
        dict(type="plan", batch="revise", candidates=[
            dict(id="compact", parent="adaptive", ablation="drop", hypothesis="Reduce excess width",
                 design={"method": "adaptive", "width": 1})]),
        result("revise", "compact", 2, 3),
        dict(type="confirm", batch="holdout"),
        result("holdout", "base", 7, 8), result("holdout", "compact", 3, 4),
    ]
