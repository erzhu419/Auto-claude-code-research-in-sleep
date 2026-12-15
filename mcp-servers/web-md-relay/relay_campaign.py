"""Persistent parent objectives for explicitly delegated research threads.

The private registry owns user limits. Project files supply measurements, never
an authorization, a new objective or a larger budget. Lock order is lane, registry.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile
import time
import uuid


def directory():
    return Path.home() / ".local" / "state" / "research-relay"


def _private(p):
    st = p.lstat()
    if st.st_uid != os.getuid() or st.st_mode & 0o077 or stat.S_ISLNK(st.st_mode):
        raise ValueError("Unsafe campaign state")
    if not (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode) and st.st_nlink == 1):
        raise ValueError("Expected private campaign file or directory")


def _read():
    folder = directory()
    if not folder.exists():
        return {}
    _private(folder)
    path = folder / "campaigns.json"
    try:
        _private(path)
    except FileNotFoundError:
        return {}
    data = json.loads(path.read_text())
    if data.get("version") != 1 or not isinstance(data.get("threads"), dict):
        raise ValueError("Invalid campaign registry")
    return data["threads"]


@contextlib.contextmanager
def lock():
    folder = directory()
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    _private(folder)
    with os.fdopen(os.open(folder / ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), "r+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def atomic(path, value):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            json.dump(value, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def _write(rows):
    atomic(directory() / "campaigns.json", {"version": 1, "threads": rows})


def _hash(o):
    return hashlib.sha256(json.dumps(o, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _id(value):
    if str(uuid.UUID(value)) != value:
        raise ValueError("Use a canonical UUID")
    return value


def _ledger(row):
    return Path(row["root"]) / "workflow" / ("loop_state_" + row["kind"] + ".json")


def _load(row):
    path = _ledger(row)
    if path.resolve() != path or not path.is_file():
        raise ValueError("Missing or redirected campaign ledger")
    return json.loads(path.read_text())


def _check(row, st):
    rounds = st["rounds"]
    n = st["current_round"]
    if (row["loop_id"] != st["loop_id"] or row["kind"] != st["loop_type"]
            or str(Path(st["wsl_project_root"]).resolve()) != row["root"]
            or type(n) is not int or n not in (len(rounds), len(rounds) + 1)
            or n < row.get("reserved", row["baseline"])
            or [r["round"] for r in rounds] != list(range(1, len(rounds) + 1))
            or len(rounds) < row["baseline"]
            or _hash(rounds[:row["baseline"]]) != row["baseline_hash"]):
        raise ValueError("Replaced ledger or lost campaign history. Reconcile before running.")
    limit = st["termination"]["max_rounds"]
    if type(limit) is not int or limit != max(row["ledger_limit"], n):
        raise ValueError("Do not change the registered round ceiling or shrink a campaign into a phase")
    return n


def ongoing(row):
    # Include existing registered wake-enabled objectives without rewriting
    # their exact Goal text, authorization, anchor or budget.
    return row.get("follow_through", row.get("wake_enabled")) is True


def _summary(rows, row, st):
    n = _check(row, st)
    total = row["offset"] + n
    for peer in rows.values():
        if peer["group"] == row["group"] and peer["thread"] != row["thread"]:
            if peer["max_rounds"] != row["max_rounds"] or peer["offset"] != row["offset"]:
                raise ValueError("Inconsistent shared campaign ceiling")
            total += _check(peer, _load(peer))
    cap = row["max_rounds"]
    rem = None if cap is None else max(0, cap - total)
    running = st["status"] == "running" and n == len(st["rounds"]) + 1
    status = st["status"]
    if row["state"] != "active" or status in ("stopped_by_user", "disabled") or st.get("stopped_at"):
        action, reason = "stop", row.get("suspended_by") or status
    elif st.get("human_hold") or st.get("stop_reason"):
        action, reason = "hold", "User hold or operator stop"
    elif status == "completed" and st.get("campaign_verified") == row["objective_id"]:
        action, reason = "complete", "Parent criteria verified against recorded artifacts"
    elif rem == 0 and not running:
        action, reason = "budget", "Shared user ceiling reached, including in-flight slots"
    elif status == "paused" or st.get("codex_hold") is not None:
        action, reason = "hold", "Review the recorded decision, safety, evidence or resource boundary"
    elif status in ("completed", "budget_exhausted"):
        action, reason = "reassess", "A stage boundary alone cannot close the parent objective"
    elif not (running or status == "active" and len(st["rounds"]) == n):
        action, reason = "hold", "Inconsistent state. Reconcile before dispatch."
    elif st.get("codex_pause_review") or st.get("codex_reassess") or n == row.get("initial_round", row["baseline"]):
        action, reason = "reassess", "Re-evaluate the objective and remaining in-scope alternatives"
    else:
        action, reason = "continue", "Resume the open batch" if running else "Plan from the latest evidence"
    digest = _hash([row["objective_id"], row["state"], row.get("revision", 0), n, status,
                    len(st["rounds"]), st.get("active_batch"), bool(st.get("codex_pause_review")),
                    st.get("campaign_verified"), action])
    if st.get("research_program"):
        digest = _hash([digest, st["research_program"].get("requests", {})])
    # Keep the progress key independent of another lane's changes and watch refreshes.
    brief = (f'{row["objective"]}\nScope: {row["scope"]}\nAcceptance: {row["criteria"]}\n'
             f'Fallback to evaluate: {row["pivot"]}\n{reason}. '
             f'Parent rounds used or reserved: {total}. User limit: {cap if cap else "no numeric round limit specified"}. '
             'Keep all other user limits. An intermediate milestone does not close the parent. '
             'Check existing jobs and evidence. Never start duplicate work.')
    if ongoing(row):
        brief += ("\nFollow through on the most informative feasible next direction now. "
                  "A proposed in-scope experiment is unfinished work. A milestone cannot close this campaign. "
                  "To close, attach frontier_review to campaign_completion.json with the current campaign digest, "
                  "feasible_next_steps=[] and alternatives with task, evidence and outcome for at least two paths. "
                  "Use the hold procedure for actual blockers and never invent work to exhaust a limit. "
                  + row.get("next_question", ""))
    return {**row, "follow_through": ongoing(row), "action": action, "reason": reason, "digest": digest, "brief": brief,
            "used": total, "remaining": rem, "round": n, "status": status,
            "ledger_limit": st["termination"]["max_rounds"]}


def for_thread(session):
    rows = _read()
    row = rows.get(session)
    return _summary(rows, row, _load(row)) if row else None


def registered():
    return list(_read())


def enrollment(session):
    # Interrupt must work even when a project or its peer cannot be read.
    return _read().get(session)


def wake_status(session):
    row = enrollment(session)
    if not row or not row.get("wake_enabled"):
        return None
    path = directory() / (_id(session) + ".wake.json")
    if path.exists():
        _private(path)
        info = json.loads(path.read_text())
        if (info.get("objective_id"), info.get("revision")) == (row["objective_id"], row["revision"]):
            return info
    return {"event": "awaiting_desktop", "anchor": row["anchor"]}


def lookup(root, kind, st):
    rows = _read()
    if not rows:
        return None
    root = str(Path(root).resolve())
    current = rows.get(os.environ.get("CODEX_THREAD_ID"))
    row = next((v for v in rows.values() if (v["root"], v["kind"]) == (root, kind)), None)
    if current and current["state"] == "active" and current["kind"] == kind and current != row:
        raise ValueError("Keep this thread on its registered ledger; a new checkout cannot reset the budget")
    if row is None:
        return None
    if not st:
        raise ValueError("Cannot replace a registered campaign ledger")
    return _summary(rows, row, st)


@contextlib.contextmanager
def admission(root, kind, st):
    if not lookup(root, kind, st):
        yield
        return
    # Every member already holds its own lane lock. Under the common lock
    # re-read all peer counters and publish the new running slot before release.
    with lock():
        entry = lookup(root, kind, st)
        if not entry or entry["action"] not in ("continue", "reassess") or entry["remaining"] == 0:
            raise ValueError("No authorized round remains for this campaign")
        yield
        rows = _read()
        row = rows[entry["thread"]]
        row["reserved"] = _check(row, _load(row))
        _write(rows)


def checkpoint(entry):
    """Seal the newly recorded round before releasing the controller's lane lock."""
    if not entry:
        return
    with lock():
        rows = _read()
        row = rows[entry["thread"]]
        st = _load(row)
        row["reserved"] = _check(row, st)
        row["baseline"] = len(st["rounds"])
        row["baseline_hash"] = _hash(st["rounds"])
        _write(rows)


def review_pause(entry, plan):
    if not entry or not plan.get("pause_review"):
        return None
    gate = plan["pause_review"].get("gate")
    if gate in ("permission", "safety", "strategic_fork"):
        return None
    review = plan.get("campaign_review") or {}
    alternatives = review.get("alternatives") or []
    if ongoing(entry) and review.get("boundary") == "external_dependency":
        if (review.get("feasible_next_steps") != []
                or not all(isinstance(review.get(k), str) and review[k].strip()
                           for k in ("blocked_claim", "why_all_paths_blocked"))):
            return ("Identify the blocked claim separately. Execute any useful in-scope counterexample, "
                    "alternative design, matched baseline or remaining audit. Only a dependency blocking "
                    "the entire objective can pause this campaign. Supply blocked_claim, "
                    "why_all_paths_blocked and feasible_next_steps=[] in campaign_review.")
    if (review.get("digest") != entry["digest"]
            or review.get("boundary") not in ("user_decision", "safety", "resource", "external_dependency")
            or not str(review.get("question") or "").strip()
            or not isinstance(alternatives, list) or len(alternatives) < 2
            or not all(isinstance(a, dict) and all(isinstance(a.get(k), str) and a[k].strip()
                       for k in ("task", "evidence", "outcome")) for a in alternatives)
            or len({a["task"].strip().casefold() for a in alternatives}) < 2
            or any(a["outcome"] not in ("tested", "blocked", "outside_scope") for a in alternatives)):
        return ("Reassess the parent objective. Execute an authorized alternative, or supply "
                "campaign_review with the current campaign digest, unavoidable boundary, question "
                "and at least two different alternatives with task, evidence and outcome "
                "(tested, blocked or outside_scope). Do not exceed scope.")
    return None


def can_complete(entry, st, round_rec):
    """Require an explicit parent-level acceptance record in the verified batch."""
    if not entry:
        return True
    verdict = str(round_rec.get("verdict") or "").strip().casefold()
    if ongoing(entry) and (verdict == "milestone_passed" or round_rec.get("new_direction_proposed")):
        return False
    if round_rec.get("goal_achieved") is not True or not st.get("active_batch"):
        return False
    root = Path(entry["root"]) / "workflow"
    path = root / st["active_batch"] / "campaign_completion.json"
    if (not path.is_file() or path.resolve() != path or root not in path.parents
            or path.stat().st_size > 65536):
        return False
    try:
        raw = path.read_bytes()
        data = json.loads(raw)
        if ongoing(entry) and not frontier_exhausted(entry, data):
            return False
        evidence = round_rec.get("evidence_files") or []
        digest = hashlib.sha256(raw).hexdigest()
        verified = {item["sha256"] for item in evidence if isinstance(item, dict)
                    and item.get("sha256") and item.get("verified")
                    and not item.get("cross_batch_violation")}
        ok = (data.get("objective_id") == entry["objective_id"]
              and data.get("criteria") == entry["criteria"]
              and data.get("round") == round_rec["round"]
              and data.get("unresolved") == []
              and data.get("parent_complete") is True
              and isinstance(data.get("finding"), str) and data["finding"].strip()
              and digest in verified and data.get("evidence_sha256") in verified - {digest})
        if ok:
            st["campaign_verified"] = entry["objective_id"]
        return bool(ok)
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        return False


def frontier_exhausted(entry, data):
    """A stage finding cannot silently close a continuing line of research."""
    review = data.get("frontier_review") or {}
    paths = review.get("alternatives") or []
    return (not any(source.get(k) for source in (data, review) for k in
                    ("next_steps", "proposed_next_steps", "feasible_next_steps", "new_direction_proposed"))
            and review.get("digest") == entry["digest"] and review.get("feasible_next_steps") == []
            and isinstance(paths, list) and len(paths) >= 2
            and all(isinstance(p, dict) and p.get("outcome") in ("tested", "outside_scope")
                    and all(isinstance(p.get(k), str) and p[k].strip() for k in ("task", "evidence"))
                    for p in paths)
            and len({p["task"].casefold().strip() for p in paths}) == len(paths))


def is_wake_prompt(event, entry):
    # Exact match only. A free-form message mentioning the workflow is new input.
    return bool(entry and entry.get("wake_prompt") and event.get("prompt") == entry["wake_prompt"])


_PROMPT_RPCS = {"turn/start", "sendUserMessage", "sendUserTurn"}


def suspend(session, reason, *, prompt_turn=None):
    if not enrollment(session):
        return
    with lock():
        rows = _read()
        row = rows.get(session)
        if not row:
            return
        if row["state"] == "active":
            row.update(state="suspended", suspended_by=reason, revision=row.get("revision", 0) + 1)
        elif row["state"] != "suspended":
            return
        elif reason == "user_prompt" and row.get("suspended_by") in _PROMPT_RPCS | {"user_prompt"}:
            # Desktop suspends on the incoming RPC before UserPromptSubmit.
            # Only the hook can attest which user turn actually reached the host.
            if not prompt_turn:
                return
        elif reason not in {"interrupt", "turn/interrupt", "thread/goal/clear",
                            "thread/archive", "thread/delete", "thread/rollback"}:
            return
        else:
            row.update(suspended_by=reason, revision=row.get("revision", 0) + 1)
        row.pop("pending_prompt_turn", None)
        if reason == "user_prompt" and prompt_turn:
            row["pending_prompt_turn"] = _id(prompt_turn)
        _write(rows)


def resume(session, turn=None):
    with lock():
        rows = _read()
        row = rows[session]
        if row["state"] != "suspended":
            raise ValueError("Only a user-suspended campaign can be rearmed")
        if not turn:
            raise ValueError("Supply the current user-authorized turn ID")
        pending = row.pop("pending_prompt_turn", None)
        if pending and pending != turn:
            raise ValueError("Resume requires the most recent user turn")
        row.update(state="active", revision=row.get("revision", 0) + 1, anchor=_id(turn))
        row.pop("explicit_resume_turn", None)
        if row.get("suspended_by") == "user_prompt" or (
                row.get("suspended_by") in _PROMPT_RPCS and pending == turn):
            row["explicit_resume_turn"] = row["anchor"]
        row.pop("suspended_by", None)
        _write(rows)


def acknowledge_delegation(thread, turn, rollout, digest, prompt_hash):
    """Bind an already delivered continuation when Desktop omitted UserPromptSubmit.

    The issuing coordinator verifies its own receipt. This never sends input,
    releases a hold, changes a Goal or grants permission to acquire new data.
    """
    import xml.etree.ElementTree as ET
    import loop_controller as lc
    source = _id(os.environ["CODEX_THREAD_ID"])
    row = enrollment(_id(thread))
    _id(turn)
    path = Path(rollout)
    if (source == thread or Path.home() / ".codex" / "sessions" not in path.parents
            or path.resolve() != path or not path.is_file() or path.stat().st_uid != os.getuid()):
        raise ValueError("Expected the original Desktop rollout")
    matched = False
    current = None
    with path.open("rb") as stream:
        meta = json.loads(stream.readline())
        if meta.get("type") != "session_meta" or meta["payload"]["id"] != thread:
            raise ValueError("Unexpected session")
        for line in stream:
            if b'"event_msg"' not in line and b'codex_delegation' not in line:
                continue
            item = json.loads(line)
            data = item.get("payload") or {}
            if item["type"] == "event_msg":
                if data.get("type") == "task_started":
                    current = data.get("turn_id")
                    if current == turn and (data.get("turn_attribution") or {}).get("turn_trigger") != "app_tool_send_message":
                        raise ValueError("Expected a Desktop delegation")
                elif current == turn and data.get("type") in ("turn_aborted", "user_message"):
                    raise ValueError("The delegated turn changed")
            if (current == turn and item["type"] == "response_item" and data.get("type") == "function_call_output"
                    and data.get("name") == "send_message_to_thread"):
                doc = ET.fromstring(data["output"])
                if (matched or doc.tag != "codex_delegation" or doc.findtext("source_thread_id") != source
                        or hashlib.sha256(doc.findtext("input").encode()).hexdigest() != prompt_hash):
                    raise ValueError("Mismatched delegation receipt")
                matched = True
    if current != turn or not matched:
        raise ValueError("Missing or stale delegation")
    with lc.loop_state_lock(Path(row["root"]), row["kind"]), lock():
        rows = _read()
        row = rows[thread]
        st = _load(row)
        entry = _summary(rows, row, st)
        hold = st.get("codex_hold") or {}
        prior = row.get("delegations") or []
        coordinator = row.get("coordinator") or (prior and prior[-1]["source"])
        if (coordinator != source or not ongoing(row) or row["state"] != "active"
                or entry["digest"] != digest or entry["remaining"] == 0 or st["status"] != "paused"
                or st.get("campaign_pause_anchor") != row["anchor"] or row["anchor"] == turn
                or st.get("human_hold") or st.get("stopped_at") or st.get("stop_reason")
                or (hold.get("pause_review") or {}).get("gate") != "dependency"
                or (hold.get("campaign_review") or {}).get("boundary") != "external_dependency"):
            raise ValueError("Delegation cannot acknowledge this boundary")
        row.setdefault("delegations", []).append(dict(source=source, turn=turn, sha256=prompt_hash,
                                                     previous_anchor=row["anchor"], gate="dependency"))
        row.update(anchor=turn, revision=row["revision"] + 1)
        _write(rows)


def register(specs):
    """Register an explicitly approved scope. No project data is read as a command."""
    with lock():
        rows = _read()
        for spec in specs:
            thread = _id(spec["thread"])
            kind = spec.get("kind", "code")
            cap = spec.get("max_rounds")
            offset = spec.get("offset", 0)
            root = str(Path(spec["root"]).resolve(strict=True))
            cwd = str(Path(spec["cwd"]).resolve(strict=True))
            if (kind not in ("code", "paper") or (cap is not None and (type(cap) is not int or cap <= 0))
                    or type(offset) is not int or offset < 0):
                raise ValueError("Expected a positive user ceiling or null and a nonnegative offset")
            if thread in rows or any((r["root"], r["kind"]) == (root, kind) for r in rows.values()):
                raise ValueError("Already enrolled. Never reset a parent campaign.")
            row = {k: spec[k] for k in ("objective", "scope", "criteria", "pivot", "authority")}
            if any(not isinstance(v, str) or not 0 < len(v.strip()) <= 2400 for v in row.values()):
                raise ValueError("Supply the original objective, constraints, acceptance test, pivot and authority")
            row.update(thread=thread, cwd=cwd, root=root, kind=kind, state="active",
                       group=spec.get("group", thread), max_rounds=cap, offset=offset,
                       anchor=_id(spec["anchor"]), revision=1,
                       wake_enabled=spec.get("wake_enabled") is True)
            if "follow_through" in spec:
                row["follow_through"] = spec["follow_through"] is True
            if spec.get("coordinator"):
                row["coordinator"] = _id(spec["coordinator"])
            st = _load(row)
            if st["loop_id"] != spec["loop_id"]:
                raise ValueError("Stale enrollment")
            row.update(loop_id=st["loop_id"], ledger_limit=st["termination"]["max_rounds"],
                       baseline=len(st["rounds"]), baseline_hash=_hash(st["rounds"]),
                       reserved=st["current_round"], initial_round=len(st["rounds"]), original_state=_hash(st))
            row["objective_id"] = _hash(row)
            row["wake_prompt"] = spec.get("existing_goal") or goal_text(row)
            if not isinstance(row["wake_prompt"], str) or not 0 < len(row["wake_prompt"].strip()) <= 4000:
                raise ValueError("Expected the exact approved Goal text")
            rows[thread] = row
        for row in rows.values():
            if row["thread"] in [s["thread"] for s in specs]:
                _summary(rows, row, _load(row))
        _write(rows)


def activate(thread):
    """Explicit one-time migration of a pinned, already reviewed stage boundary."""
    import loop_controller as lc
    row = enrollment(thread)
    root, kind = Path(row["root"]), row["kind"]
    with lc.loop_state_lock(root, kind), lock():
        row = enrollment(thread)
        entry = for_thread(thread)
        st = _load(row)
        if (row["state"] != "active" or entry["remaining"] == 0 or row.get("activated")
                or st.get("campaign_verified") or st.get("human_hold")
                or st.get("stopped_at") or st.get("stop_reason")
                or st["current_round"] != len(st["rounds"]) or st.get("campaign_pause_anchor")
                or st.get("codex_pause_review") or _hash(st) != row["original_state"]):
            raise ValueError("Not the exact delegated stage boundary")
        hold = st.get("codex_hold") or {}
        if st["status"] == "paused":
            if (hold.get("decision") != "pause" or hold.get("from") != "active"
                    or (hold.get("pause_review") or {}).get("gate") not in ("scope", "dependency")):
                raise ValueError("Preserve user, permission and safety holds")
        elif (st["status"] != "completed" or hold or not st["rounds"]
              or st["rounds"][-1].get("verdict") != "milestone_passed"):
            raise ValueError("Not a completed milestone")
        prior = {k: st.get(k) for k in ("status", "last_stop_reasons", "state_version", "current_round")}
        prior.update(codex_hold=st.pop("codex_hold", None), at=time.time(),
                     authority=row["authority"], objective_id=row["objective_id"],
                     ledger_limit=row["ledger_limit"], original_state=row["original_state"])
        st.setdefault("campaign_transitions", []).append(prior)
        st.update(status="active", last_stop_reasons=[], codex_reassess=True)
        lc.save_state(root, st, set_active=False)
        rows = _read()
        rows[thread]["activated"] = prior["at"]
        _write(rows)


def follow_up(thread, *, digest, authority, question, existing_scope=False):
    """Accept explicit user continuation of a verified finding, without resetting history."""
    import loop_controller as lc
    row = enrollment(thread)
    root, kind = Path(row["root"]), row["kind"]
    with lc.loop_state_lock(root, kind), lock():
        rows = _read()
        row = rows[thread]
        st = _load(row)
        entry = _summary(rows, row, st)
        if existing_scope and (not ongoing(row) or not row.get("wake_enabled")):
            raise ValueError("An in-scope proposal requires continuing delegation")
        stage = (existing_scope and entry["action"] == "reassess"
                 and st["status"] in ("completed", "budget_exhausted") and not st.get("campaign_verified"))
        if ((entry["action"] != "complete" and not stage) or entry["digest"] != digest or entry["remaining"] == 0
                or st.get("codex_hold") is not None or "codex_pause_review" in st
                or st.get("campaign_pause_anchor") or len(st["rounds"]) != st["current_round"]
                or not all(isinstance(v, str) and 0 < len(v.strip()) <= 1200 for v in (authority, question))):
            raise ValueError("Expected explicit follow-up to the exact verified finding with budget left")
        prior = dict(status=st["status"], current_round=st["current_round"], authority=authority,
                     at=time.time(), previous_goal_sha256=_hash(row["wake_prompt"]), original_state=_hash(st),
                     objective_id=st.pop("campaign_verified", row["objective_id"]),
                     last_stop_reasons=st.get("last_stop_reasons"))
        st.setdefault("campaign_transitions", []).append(prior)
        st.update(status="active", last_stop_reasons=[], codex_reassess=True)
        prior["question"] = question
        if not existing_scope:
            row.update(revision=row["revision"] + 1, follow_through=True, next_question=question)
            row["wake_prompt"] = goal_text(row) + "\n用户明确要求继续执行已有建议。 " + question
            if len(row["wake_prompt"]) > 4000:
                raise ValueError("Keep the original Goal within the supported length")
            _write(rows)
        lc.save_state(root, st, set_active=False)


def goal_text(row):
    skill = "$paper-writing-relay" if row["kind"] == "paper" else "$research-relay-workflow"
    limit = (f'用户授权的组内总上限是 {row["max_rounds"]} 轮，所有分支共用。'
             if row["max_rounds"] else '用户未指定总轮数。严格保留原实验预算。')
    return (f'{skill} 按用户明确授权持续推进原研究，编号 {row["objective_id"][:16]}。'
            f'\n目标 {row["objective"]}\n范围 {row["scope"]}\n验收 {row["criteria"]}\n'
            f'工作目录 {row["root"]}，原账本 {row["loop_id"]}。'
            f'\n先核查原任务、最新证据和未决审查。可检验方向 {row["pivot"]}。'
            '\n先运行 python3 ~/.aris/relay-dir/relay_campaign.py status --thread "$CODEX_THREAD_ID"。'
            f'绑定原账本 watch --goal strict。{limit}'
            '每轮重读账本并重写下一轮提示。子阶段完成、缺单项数据或阶段轮数用完都应先在授权内换方向。'
            '只有原目标达成、需要用户真实决定、用户预算耗尽或不可绕开的边界才能停。'
            '不要重复运行已有实验，不新增授权，不提前完成 Goal。')


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("register", help="Read authorized registrations as a JSON array on stdin")
    for name in ("status", "resume", "activate", "continue-proposal", "acknowledge-delegation"):
        arg = sub.add_parser(name)
        arg.add_argument("--thread", required=True)
        if name == "continue-proposal":
            arg.add_argument("--digest", required=True)
            arg.add_argument("--question", required=True)
        if name == "resume":
            arg.add_argument("--turn", required=True)
        if name == "acknowledge-delegation":
            for field in ("turn", "rollout", "digest", "prompt-hash"):
                arg.add_argument("--" + field, required=True)
    args = ap.parse_args()
    if args.command == "register":
        import sys
        register(json.load(sys.stdin))
        return
    if args.command == "resume":
        resume(args.thread, args.turn)
    if args.command == "activate":
        activate(args.thread)
    if args.command == "acknowledge-delegation":
        acknowledge_delegation(args.thread, args.turn, args.rollout, args.digest, args.prompt_hash)
    if args.command == "continue-proposal":
        if os.environ.get("CODEX_THREAD_ID") != args.thread:
            raise ValueError("Use the authorized owner thread")
        follow_up(args.thread, digest=args.digest, authority=enrollment(args.thread)["authority"],
                  question=args.question, existing_scope=True)
    row = for_thread(args.thread)
    if row:
        row["wake"] = wake_status(args.thread)
    print(json.dumps(row, ensure_ascii=False))


if __name__ == "__main__":
    main()
