"""Evidence ledger for a single manuscript, from candidate drafts to delivery.

The caller verifies files, injects artifact_sha256 and confirmed_candidates and
persists the mutated dict. Scores and judgments are supplied observations. This
module never generates a review or asserts that a person's identity was verified.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import re
import unicodedata


EVENTS = {"paper_version", "paper_score", "paper_audit", "paper_review",
          "paper_response", "paper_package", "paper_lock"}
RUBRIC = ("soundness", "evidence", "clarity", "reproducibility")
CHECKS = ("claims", "numbers", "citations")
MIN_REVIEWS = 2


def _unique_keys(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError("Duplicate fields in manuscript report")
    return record


def verify_artifact(path: Path, event: dict) -> None:
    """Check a verified file's contents before accepting a reported judgment.

    A draft and a replay bundle may be binary. The other events cite a UTF-8
    JSON receipt containing all submitted fields except transport metadata.
    Additional fields can hold detailed reasoning and references to raw reviews.
    """
    kind = event.get("type")
    if not isinstance(kind, str) or kind not in EVENTS:
        raise ValueError("Unknown manuscript event")
    if kind in ("paper_version", "paper_package"):
        return
    if path.stat().st_size > 16 * 1024 * 1024:
        raise ValueError("Use a compact, version-specific manuscript report")
    report = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_keys)
    if not isinstance(report, dict):
        raise ValueError("Expected a JSON manuscript report")
    for field, value in event.items():
        if field in ("artifact", "artifact_sha256", "confirmed_candidates"):
            continue
        if (field not in report or json.dumps(report[field], sort_keys=True, allow_nan=False)
                != json.dumps(value, sort_keys=True, allow_nan=False)):
            raise ValueError(f"Manuscript report mismatch for {field}")


def _text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Expected a nonempty {name}")
    return value.strip()


def _identity(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _ids(values, name):
    if not isinstance(values, list) or any(_text(v, name) != v for v in values) or len(set(values)) != len(values):
        raise ValueError(f"Expected a list of distinct {name} IDs")
    return set(values)


def _reviewer(event, draft, previous=()):
    who = _text(event.get("reviewer"), "reviewer")
    source = _text(event.get("source"), "review source")
    if any(_identity(who) == _identity(person) for person in draft["authors"]):
        raise ValueError("The author cannot review the manuscript")
    if any(_identity(source) == _identity(origin) for origin in draft["sources"]):
        raise ValueError("An author source cannot act as an independent review source")
    for other in previous:
        if (_identity(who) == _identity(other["reviewer"])
                or _identity(source) == _identity(other["source"])):
            raise ValueError("Use independent reviewers and independent sources")
    return {"reviewer": who, "source": source, "artifact_sha256": event["artifact_sha256"]}


def _issues(drafts):
    return {k: issue for d in drafts.values() for k, issue in d["issues"].items()}


def _pending(draft):
    return sorted(set(draft["inherited"]) - draft["responses"].keys())


def _passed(draft):
    return (draft.get("audit", {}).get("verdict") == "pass"
            and len(draft["reviews"]) >= MIN_REVIEWS and not draft["issues"]
            and all(r["verdict"] == "pass" for r in draft["reviews"]) and not _pending(draft))


def summary(state: dict) -> dict:
    """Rank comparable scored drafts, excluding failed and unreviewed ones from selection."""
    drafts = state.get("versions", {})
    issues = _issues(drafts)
    resolved = {key for draft in drafts.values() for key in draft.get("verified_responses", [])}
    pending = sorted(issues.keys() - resolved)
    ranking = []
    for key, d in drafts.items():
        score = d.get("score", {}).get("mean")
        ranking.append(dict(version=key, score=score, eligible=score is not None and _passed(d),
                            audit=d.get("audit", {}).get("verdict"), reviews=len(d["reviews"]),
                            packaged=bool(d.get("package")), open_issues=sorted(d["issues"]) + _pending(d)))
    ranking.sort(key=lambda r: (r["score"] is None, -(r["score"] or 0), r["version"]))
    best = next((r["version"] for r in ranking if r["eligible"]), None)
    selected = state.get("lock", {}).get("version")
    candidate = drafts.get(best, {})
    current = drafts.get(state.get("latest"), {})
    if selected:
        step = "deliver"
    elif not current or current["issues"] or (pending and not _pending(current)
                                             and not set(pending) <= current["responses"].keys()):
        step = "paper_version"
    elif _pending(current):
        step = "paper_response"
    elif "score" not in current:
        step = "paper_score"
    elif pending or not best or (current["score"]["mean"] >= candidate["score"]["mean"] and not _passed(current)):
        if "audit" not in current:
            step = "paper_audit"
        else:
            step = "paper_review"
    else:
        step = "paper_lock" if candidate.get("package") else "paper_package"
    return dict(versions=len(drafts), ranking=ranking, best=best, selected=selected,
                locked=selected is not None, ready=selected is not None, open_issues=pending,
                next=step, manuscript_sha256=candidate.get("manuscript_sha256"),
                package_sha256=candidate.get("package", {}).get("artifact_sha256"))


def _apply(state, event):
    kind = event.get("type")
    if not isinstance(kind, str) or kind not in EVENTS or state.get("lock"):
        raise ValueError("Unknown manuscript event or manuscript already locked")
    version = _text(event.get("version"), "version")
    digest = event.get("artifact_sha256")
    if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("Expected a verified artifact SHA-256")
    if digest in state.setdefault("receipts", {}):
        raise ValueError("Evidence already used. Supply a fresh version-specific artifact")
    drafts = state.setdefault("versions", {})
    issues = _issues(drafts)
    if kind == "paper_version":
        if version in drafts or event.get("manuscript_sha256", digest) != digest:
            raise ValueError("Each manuscript must have a unique immutable version and matching hash")
        parent = event.get("parent")
        if parent is not None and (not isinstance(parent, str) or parent not in drafts):
            raise ValueError("Unknown parent manuscript")
        base = drafts.get(parent, {})
        author = _text(event.get("author"), "author")
        origin = _text(event.get("source"), "author source")
        candidates = _ids(event.get("candidates"), "candidate")
        if not candidates <= _ids(event.get("confirmed_candidates", []), "confirmed candidate"):
            raise ValueError("Manuscript cites an unconfirmed candidate")
        drafts[version] = dict(manuscript_sha256=digest, parent=parent, author=author, source=origin,
                               authors=sorted(set(base.get("authors", [])) | {author}),
                               sources=sorted(set(base.get("sources", [])) | {origin}),
                               candidates=sorted(candidates), inherited=summary(state)["open_issues"],
                               responses={}, issues={}, reviews=[])
        state["latest"] = version
    else:
        d = drafts.get(version)
        if not d or event.get("manuscript_sha256") != d["manuscript_sha256"]:
            raise ValueError("Expected this version's exact manuscript SHA-256")
        if kind == "paper_response":
            issue = _text(event.get("issue"), "issue ID")
            if issue not in _pending(d) or d.get("audit"):
                raise ValueError("Address a prior open issue on a new, unaudited manuscript")
            response = dict(response=_text(event.get("response"), "response to the issue"),
                            artifact_sha256=digest)
            source = issues[issue]
            if source["kind"] == "experiment":
                name = _text(event.get("candidate"), "supplementary candidate")
                if (name not in _ids(event.get("confirmed_candidates", []), "confirmed candidate")
                        or name not in d["candidates"] or name in drafts[source["version"]]["candidates"]):
                    raise ValueError("A new confirmed experiment must be cited in the revised manuscript")
                response["candidate"] = name
            d["responses"][issue] = response
        elif kind == "paper_score":
            scores = event.get("scores")
            if "score" in d or not isinstance(scores, dict) or set(scores) != set(RUBRIC) or any(
                    type(v) not in (int, float) or not 0 <= v <= 10 for v in scores.values()):
                raise ValueError("One score per version using all four rubric dimensions in [0, 10]")
            d["score"] = dict(_reviewer(event, d), scores=scores,
                              mean=sum(scores[k] for k in RUBRIC) / len(RUBRIC))
        elif kind in ("paper_audit", "paper_review"):
            audit = kind == "paper_audit"
            if _pending(d) or d["issues"] or (audit and d.get("audit")):
                raise ValueError("Resolve open issues on a new version before further review")
            if not audit and d.get("audit", {}).get("verdict") != "pass":
                raise ValueError("A passing truth audit must precede independent final review")
            review = _reviewer(event, d, [] if audit else [d["audit"], *d["reviews"]])
            verdict, findings = event.get("verdict"), event.get("issues")
            if (verdict not in ("pass", "revise", "reject") or not isinstance(findings, list)
                    or (verdict == "pass") != (not findings)):
                raise ValueError("Pass requires no findings. Revision or rejection requires stated issues")
            if audit:
                checks = event.get("checks")
                if (not isinstance(checks, dict) or set(checks) != set(CHECKS)
                        or any(type(v) is not bool for v in checks.values())
                        or verdict == "pass" and not all(checks.values())):
                    raise ValueError("Explicitly audit claims, numbers and citations")
                review["checks"] = checks
            for item in findings:
                if not isinstance(item, dict) or item.get("kind") not in ("fix", "experiment"):
                    raise ValueError("Expected a fix or experiment issue")
                key = _text(item.get("id"), "issue ID")
                if key in issues or key in d["issues"]:
                    raise ValueError("Duplicate manuscript issue ID")
                d["issues"][key] = dict(kind=item["kind"], detail=_text(item.get("detail"), "finding"),
                                        version=version, artifact_sha256=digest)
            review.update(verdict=verdict, issues=sorted(d["issues"]))
            if audit:
                d["audit"] = review
            else:
                d["reviews"].append(review)
                # Later adverse reviews open their own issues without erasing
                # evidence that the independent panel verified earlier fixes.
                if _passed(d):
                    d["verified_responses"] = sorted(d["responses"])
        else:
            selection = summary(state)
            if selection["open_issues"] or selection["best"] != version:
                raise ValueError("Resolve all issues and select the highest-scoring eligible manuscript")
            if kind == "paper_package":
                if event.get("reproduced") is not True or "package" in d:
                    raise ValueError("Expected a successfully reproduced package")
                d["package"] = dict(artifact_sha256=digest, report=_text(event.get("report"), "replay report"))
            else:
                if not d.get("package") or event.get("package_sha256") != selection["package_sha256"]:
                    raise ValueError("Lock the verified reproduction package by hash")
                if not set(d["candidates"]) <= _ids(event.get("confirmed_candidates", []), "confirmed candidate"):
                    raise ValueError("Recheck the manuscript's confirmed candidates before delivery")
                state["lock"] = dict(version=version, manuscript_sha256=d["manuscript_sha256"],
                                     package_sha256=selection["package_sha256"], artifact_sha256=digest)
    state["receipts"][digest] = {"type": kind, "version": version}


def apply_event(state: dict, event: dict) -> None:
    """Validate before mutating state. Failed events leave no partial findings or votes."""
    proposed = copy.deepcopy(state)
    _apply(proposed, copy.deepcopy(event))
    state.update(proposed)


EXAMPLE_CANDIDATES = ("baseline", "ablation")


def _example(confirmed):
    """Synthetic offline protocol fixture. No real manuscript, evaluation or sign-off."""
    if not isinstance(confirmed, (list, tuple)) or not _ids(list(confirmed), "fixture candidate"):
        raise ValueError("Supply at least the supplementary confirmed candidate")
    artifacts, events = {}, []
    previous = None
    for version, value in (("v1", 10), ("v2", 9), ("v3", 8)):
        candidates = list(confirmed[:-1] if version == "v1" else confirmed)
        manuscript = None

        def add(kind, **fields):
            event = dict(type="paper_" + kind, version=version, **fields)
            if manuscript is not None:
                event["manuscript_sha256"] = manuscript
            path = f"example/{len(events):02d}-{version}-{kind}.json"
            data = json.dumps(dict(synthetic=True, **event), sort_keys=True).encode()
            artifacts[path] = data
            digest = hashlib.sha256(data).hexdigest()
            events.append(dict(event, artifact=path, artifact_sha256=digest, confirmed_candidates=candidates.copy()))
            return digest

        manuscript = add("version", author="fixture-writer", source="fixture-desk",
                         candidates=candidates, parent=previous)
        if version == "v2":
            add("response", issue="ablate", response="Included the requested control.", candidate=confirmed[-1])
        add("score", reviewer="fixture-scorer", source="fixture-panel", scores=dict.fromkeys(RUBRIC, value))
        add("audit", reviewer="fixture-auditor", source="fixture-audit", verdict="pass",
            checks=dict.fromkeys(CHECKS, True), issues=[])
        if version == "v1":
            add("review", reviewer="fixture-a", source="fixture-source-a", verdict="revise",
                issues=[dict(id="ablate", kind="experiment", detail="Add the missing control.")])
        else:
            for name in ("a", "b"):
                add("review", reviewer="fixture-" + name, source="fixture-source-" + name,
                    verdict="pass", issues=[])
        previous = version
    # Choose the strongest qualified variant even if a later draft scored lower.
    version = "v2"
    manuscript = next(e["artifact_sha256"] for e in events
                      if e["type"] == "paper_version" and e["version"] == version)
    package = add("package", reproduced=True, report="Offline fixture only. Simulated clean extraction and replay.")
    add("lock", package_sha256=package)
    return events, artifacts


def example_events(confirmed=EXAMPLE_CANDIDATES) -> list[dict]:
    """The host injects confirmed_candidates from its research ledger for each event."""
    return _example(confirmed)[0]


def example_artifacts(confirmed=EXAMPLE_CANDIDATES) -> dict[str, bytes]:
    """Relative paths and deterministic synthetic bytes for isolated integration tests."""
    return _example(confirmed)[1]
