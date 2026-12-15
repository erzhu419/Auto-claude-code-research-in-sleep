"""Guard explicitly watched loops and registered persistent research campaigns."""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time

# Hooks run under python -I. Only import the installed sibling, never the chat cwd.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import relay_campaign as campaign


READ_ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError)
BOUNDARIES = {"completed", "paused", "budget_exhausted"}


def relay_skill(kinds):
    """Keep mixed batches under the shared controller and route paper-only work directly."""
    return "$paper-writing-relay" if set(kinds) == {"paper"} else "$research-relay-workflow"


def receipt_hint(job_id):
    """Observe local completion only. The controller verifies the actual reply."""
    if not re.fullmatch(r"[a-f0-9]{16}", job_id):
        return "pending"
    base = Path(os.environ.get("WEB_MD_RELAY_STATE_DIR") or Path.home() / ".aris" / "web-md-relay")
    receipt = base / "jobs" / (job_id + ".json")
    try:
        if receipt.is_file() and not receipt.is_symlink() and receipt.stat().st_size <= 1048576:
            job = json.loads(receipt.read_text(encoding="utf-8"))
            if job.get("job_id") == job_id and job.get("state") in ("done", "error", "cancelled", "waiting_human"):
                return job["state"]
    except READ_ERRORS:
        pass
    return "pending"


def ledger_reviews(state, action, count):
    """Surface obligations only. Live job state belongs to controller review-status."""
    steps = state.get("steps") or {}
    step = steps.get("web_audit" if state["loop_type"] == "code" else "web_review") or {}
    entries = state.get("codex_reviews", [])
    final_wait = (state["status"] == "budget_exhausted" and isinstance(entries, list)
                  and any(isinstance(r, dict) and r.get("status") == "pending" for r in entries))
    eligible = (step.get("enabled") is True
                and step.get("relay_mode", "auto_relay") == "auto_relay"
                and (steps.get("handoff_and_push") or {}).get("auto_push") is not False
                and state.get("codex_hold") is None and "codex_pause_review" not in state
                and (action in ("next-round", "resume-batch") or state["status"] == "completed" or final_wait))
    invalid = not isinstance(entries, list)
    due, jobs, fixes = set(), {}, set()
    for entry in entries if isinstance(entries, list) else ():
        if not isinstance(entry, dict):
            invalid = True
            continue
        status, n = entry.get("status"), entry.get("round")
        decision = entry.get("decision")
        if status == "reviewed" and isinstance(decision, dict) and decision.get("outcome") == "fix":
            status = "needs_fix"
        # These rows have no open work. Only the controller can verify a
        # real Web verdict. A local disposition is never evidence of one.
        if status in ("reviewed", "excluded", "local", "superseded"):
            continue
        if type(n) is not int or not 1 <= n <= count:
            invalid = True
            continue
        if status == "needs_fix":
            fixes.add(n)
        elif status == "due":
            due.add(n)
        elif status == "pending" and isinstance(entry.get("job_id"), str) and re.fullmatch(
                r"[A-Za-z0-9_-]{1,128}", entry["job_id"]):
            jobs.setdefault(entry["job_id"], []).append(n)
        else:
            invalid = True
    review = {"action": "none", "due": sorted(due), "jobs": [
        {"job_id": job, "state": receipt_hint(job), "rounds": sorted(rounds)}
        for job, rounds in sorted(jobs.items())]}
    # review-status blocks new submissions on P0s. Do not repeatedly divert
    # a local repair into a blocked submission. Still track any live job.
    if (eligible and due and not jobs and action in ("next-round", "resume-batch")
            and (state["rounds"][-1].get("p0_count", 0)
                 or any(str(i.get("severity", "P0")).upper() == "P0" and i.get("status") != "resolved"
                        for i in state.get("open_issues") or [] if isinstance(i, dict)))):
        eligible = False
        review["blockers"] = ["resolve P0 first"]
    if invalid or due or jobs:
        review["action"] = "reconcile" if eligible else "blocked"
        if eligible and state["status"] == "completed" and not jobs:
            # Historical uncovered work should be reported once. A completed
            # campaign does not permit submitting it or opening a new round.
            review.update(action="blocked", report_only=True, blockers=["campaign boundary"])
    if fixes:
        review["needs_fix"] = sorted(fixes)
        if action in ("next-round", "resume-batch") and review["action"] != "reconcile":
            review["action"] = "fix"
        elif review["action"] == "none":
            review["action"] = "blocked"
    if invalid:
        review["invalid_ledger"] = True
    return review


def needs_review_notice(loop):
    web = loop["web_review"]
    return web["action"] == "reconcile" or web.get("report_only", False)


def new_review_notice(notified, loop):
    """Deduplicate each material transition, including retries, within a round."""
    key = loop["path"]
    position = [loop["loop_id"], loop["round"], loop["status"]]
    history = notified.get(key)
    if not isinstance(history, dict) or history.get("position") != position:
        history = notified[key] = {"position": position, "seen": []}
    # ledger_reviews keeps only sorted control fields. Never store job details
    # in the watch or wake on changed prose, timestamps or row ordering.
    digest = hashlib.sha256(json.dumps(loop["web_review"], sort_keys=True).encode()).hexdigest()
    if digest in history["seen"]:
        return False
    history["seen"].append(digest)
    return True


def read_loop(path, parent=None):
    if not path.is_file() or path.resolve() != path:
        raise ValueError(f"Expected a regular ledger in the authorized worktree: {path}")
    state = json.loads(path.read_text(encoding="utf-8"))
    kind = state["loop_type"]
    if kind not in ("code", "paper") or path.name != f"loop_state_{kind}.json":
        raise ValueError(f"Wrong loop type in {path}")
    if (not isinstance(state["loop_id"], str) or not state["loop_id"]
            or Path(state["wsl_project_root"]).resolve() != path.parent.parent):
        raise ValueError(f"Wrong worktree or missing loop identity in {path}")
    current = state["current_round"]
    rounds = state["rounds"]
    count = len(rounds)
    limit = state["termination"]["max_rounds"]
    if type(current) is not int or type(limit) is not int or current < 0 or limit < 1:
        raise ValueError(f"Invalid round or budget in {path}")
    if not isinstance(rounds, list) or [r["round"] for r in rounds] != list(range(1, count + 1)):
        raise ValueError(f"Non-contiguous round history in {path}")

    status = state["status"]
    registered = bool(parent and str(path) == parent_target(parent) and state["loop_id"] == parent["loop_id"])
    shared_limit = registered and parent["action"] == "budget" and parent["remaining"] == 0
    if (status == "budget_exhausted" and current != limit and not shared_limit
            or status in {"budget_exhausted", "completed"} and (
                current != count or current > limit or current == 0 and not shared_limit)
            or status == "paused" and (current not in (count, count + 1) or current > limit)):
        raise ValueError(f"Inconsistent terminal history in {path}")
    action = "hold"
    if state.get("codex_hold") is not None:
        action = "hold"
    elif registered and not live_parent(parent):
        action = "hold"
    elif status == "active" and current == count and (current < limit or registered and current == limit):
        action = "next-round"
    elif status == "running" and current == count + 1 and current <= limit:
        batch = state.get("active_batch")
        if isinstance(batch, str) and not Path(batch).is_absolute():
            directory = path.parent / batch
            if path.parent in directory.parents and directory.resolve() == directory and directory.is_dir():
                action = "resume-batch"
    # A tentative pause can narrow an eligible lane to review only. It must
    # never reopen an acknowledged hold, invalid batch or exhausted budget.
    review = state.get("codex_pause_review")
    if action != "hold" and "codex_pause_review" in state:
        if (isinstance(review, dict) and type(review.get("round")) is int
                and review["round"] == count + 1
                and isinstance(review.get("digest"), str)
                and re.fullmatch(r"[0-9a-f]{64}", review["digest"])
                and isinstance(review.get("stop"), str) and review["stop"].strip()):
            action = "review-pause"
        else:
            action = "hold"
    result = {
        "path": str(path), "loop_id": state["loop_id"], "status": status, "type": kind,
        "round": current, "limit": limit, "action": action,
        "reassess": action != "hold",
        "web_review": ledger_reviews(state, action, count),
        "batch": state.get("active_batch"),
        "stop_reasons": state.get("last_stop_reasons", []) if action == "hold" else [],
    }
    if action == "review-pause":
        result.update(review_round=review["round"], review_digest=review["digest"])
    if state.get("research_program"):
        requests = state["research_program"].get("requests", {})
        result["research_digest"] = hashlib.sha256(json.dumps(requests, sort_keys=True).encode()).hexdigest()
    if registered:
        result.update(parent_action=parent["action"], parent_used=parent["used"],
                      parent_max_rounds=parent["max_rounds"], parent_remaining=parent["remaining"])
    return result


def receipt(result):
    """Consume the entire JSON before reducing it to control fields."""
    if (result["ok"] is not True or type(result["should_continue"]) is not bool
            or result["should_continue"] != (result["status"] == "active")
            or not isinstance(result["stop_reasons"], list)):
        raise ValueError("Inconsistent record-round result. Reconcile the ledger.")
    advice = {
        "round": result["round_record"]["round"],
        "status": result["status"], "should_continue": result["should_continue"],
        "stop_reasons": result["stop_reasons"],
        "idempotent_replay": result.get("idempotent_replay", False),
        "p0_escalation": (result.get("p0_escalation") or {}).get("stage"),
        "perf_detour": (result.get("perf_detour") or {}).get("stage"),
        "relay_action": "assess" if result["should_continue"] else "check_all_lanes_and_goal",
    }
    if "review_error" in result:
        advice["review_error"] = result["review_error"]
    review = result.get("web_review", {"action": "none", "due": [], "jobs": []})
    advice["web_review"] = review
    if ((result["status"] in ("active", "completed") or (result["status"] == "budget_exhausted" and review.get("jobs")))
            and (result.get("review_error") or review.get("action") not in ("none", "blocked", "fix"))):
        advice["relay_action"] = "review-status"
    return advice


def watch_path(session):
    # Both the sandboxed skill and the host hook use the same WSL temp location.
    if not session:
        raise ValueError("No Codex session ID")
    directory = Path("/tmp") / f"codex-research-relay-{os.getuid()}"
    return directory / (hashlib.sha256(session.encode()).hexdigest() + ".json")


def save_watch(path, watch):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as tmp:
        json.dump(watch, tmp)
    os.replace(tmp.name, path)


@contextmanager
def watch_lock(path):
    private = path.parent.lstat()
    if private.st_uid != os.getuid() or private.st_mode & 0o077 or path.parent.is_symlink():
        raise ValueError("Relay watch directory must be private")
    with (path.parent / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def goal_identity(session):
    """Use only the host's immutable identity and objective, never its token counters."""
    payload = json.load(sys.stdin)
    goal = payload.get("goal", payload)
    if not goal or not goal.get("objective") or goal.get("threadId", session) != session:
        raise ValueError("Missing or unrelated Goal. Check get_goal before binding.")
    key = [session, goal.get("id"), goal.get("createdAt"), goal["objective"]]
    return hashlib.sha256(json.dumps(key).encode()).hexdigest(), goal["status"]


def live_parent(parent):
    return bool(parent and parent["state"] == "active" and parent["action"] in ("continue", "reassess"))


def parent_target(parent):
    return str(Path(parent["root"]) / "workflow" / f"loop_state_{parent['kind']}.json")


def goal_action(watch, loops, identity, args, parent=None):
    """Return a tool decision to the owning Codex turn. Hooks never mutate Goals."""
    key, status = identity
    if key != watch.get("goal_key"):
        return {"action": "reconcile", "reason": "Goal changed or watch is unbound"}
    if status != "active":
        if live_parent(parent):
            return {"action": "hold", "status": status, "reason": "Check the inactive Goal and user intent"}
        return {"action": "off", "status": status}
    if parent:
        if parent["state"] == "suspended" or parent["action"] == "stop":
            return {"action": "hold", "reason": "Respect the suspended parent campaign"}
        if live_parent(parent):
            # Stage boundaries, including locally chosen round limits, cannot
            # attest completion or a three-turn blocker for a persistent goal.
            if any(loop["web_review"]["action"] == "reconcile" for loop in loops):
                return {"action": "continue", "next": "review-status",
                        "also_assess": [loop["path"] for loop in loops
                                        if loop["action"] != "hold" and not needs_review_notice(loop)]}
            runnable = any(loop["path"] == parent_target(parent) and loop["loop_id"] == parent["loop_id"]
                           and loop["action"] != "hold" for loop in loops)
            return {"action": "continue", "next": (
                "assess" if runnable and parent["action"] == "continue" else "reassess")}
        if parent["action"] not in ("hold", "budget", "complete"):
            return {"action": "reconcile", "reason": "Check the parent campaign state"}
        if any(loop["web_review"]["jobs"] for loop in loops):
            if args.reported and args.blocked_turns >= 3:
                return {"action": "update_goal", "status": "blocked"}
            return {"action": "continue", "next": "review-status"}
        converged = parent["action"] == "complete"
        if not args.reported:
            return {"action": "report", "converged": converged}
        if converged and args.verified:
            return {"action": "update_goal", "status": "complete", "converged": converged}
        if args.blocked_turns >= 3:
            return {"action": "update_goal", "status": "blocked"}
        return {"action": "check_blocker", "minimum_consecutive_goal_turns": 3}
    if any(loop["web_review"]["action"] == "reconcile" for loop in loops):
        if (args.reported and args.blocked_turns >= 3 and len(loops) == len(watch["targets"])
                and all(loop["status"] in BOUNDARIES for loop in loops)):
            return {"action": "update_goal", "status": "blocked"}
        return {"action": "continue", "next": "review-status",
                "also_assess": [loop["path"] for loop in loops
                                if loop["action"] != "hold" and not needs_review_notice(loop)]}
    if any(loop["action"] != "hold" for loop in loops):
        return {"action": "continue", "next": "assess"}
    if len(loops) != len(watch["targets"]) or not loops:
        return {"action": "reconcile", "reason": "Ledger missing, malformed or replaced"}
    states = {loop["status"] for loop in loops}
    if not states <= BOUNDARIES:
        return {"action": "hold", "reason": "User stop, disabled or inconsistent ledger"}
    converged = states == {"completed"} and not any(
        loop["web_review"].get("needs_fix") or loop["web_review"]["jobs"]
        or loop["web_review"].get("invalid_ledger") or loop["web_review"].get("report_only")
        for loop in loops)
    if not args.reported:
        return {"action": "report", "converged": converged}
    # Old persisted watches can still say bounded. A status report alone
    # cannot prove completion, even if the last local batch passed.
    if converged and args.verified:
        return {"action": "update_goal", "status": "complete", "converged": converged}
    # Only the main agent can attest to three distinct consecutive Goal turns
    # with the same unavoidable blocker. Stop calls are not Goal turns.
    if args.blocked_turns >= 3:
        return {"action": "update_goal", "status": "blocked"}
    return {"action": "check_blocker", "minimum_consecutive_goal_turns": 3}


def update_watch(path, command, cwd, paths, args, identity, parent=None, *, stop_turn=None):
    if command == "off":
        if live_parent(parent):
            raise ValueError("The registered parent is still active. Reassess it before closing the watch.")
        path.unlink(missing_ok=True)
        return {}
    live = live_parent(parent)
    watch = {}
    if path.exists():
        watch = json.loads(path.read_text(encoding="utf-8"))
    if live and (not watch or watch.get("cwd") != cwd or time.time() - watch.get("updated", 0) > 86400):
        # Restore only the registered lane. Never infer a Goal identity or
        # reopen additional worktrees from an expired temporary watch.
        watch = {"cwd": cwd, "updated": time.time(), "campaign_digest": watch.get("campaign_digest"),
                 "targets": {parent_target(parent): parent["loop_id"]}}
    if command == "watch":
        loops = [read_loop(p, parent) for p in paths]
        targets = {loop["path"]: loop["loop_id"] for loop in loops
                   if identity or loop["action"] != "hold" or needs_review_notice(loop)
                   or (live and loop["path"] == parent_target(parent))}
        if live and targets.get(parent_target(parent)) != parent["loop_id"]:
            raise ValueError("Check the registered parent worktree and loop before binding a watch.")
        if watch.get("cwd") != cwd or time.time() - watch["updated"] > 86400:
            watch = {}
        if not identity and watch.get("goal_key"):
            raise ValueError("A Goal is already bound. Check its status first.")
        if targets:
            if identity:
                if identity[1] != "active":
                    raise ValueError("Only an active matching Goal may be bound")
                if (watch and (not live or watch.get("goal_key"))
                        and (watch.get("goal_key") != identity[0] or watch.get("targets") != targets
                             or watch.get("mode") != args.goal)):
                    raise ValueError("Relay scope changed. Reconcile before rebinding.")
                watch.update(goal_key=identity[0], mode=args.goal)
                watch.pop("goal_paused", None)
            watch.update(cwd=cwd, targets=targets, updated=time.time())
            save_watch(path, watch)
        else:
            path.unlink(missing_ok=True)
        return {"watching": len(targets), "loops": loops, "mode": args.goal or "ordinary"}

    if not watch or watch["cwd"] != cwd or time.time() - watch["updated"] > 86400:
        if command == "hook":
            path.unlink(missing_ok=True)
        if command == "goal":
            return {"action": "reconcile", "reason": "Expired or unrelated watch"}
        return {}
    loops = []
    unavailable = False
    for filename, loop_id in watch["targets"].items():
        try:
            loop = read_loop(Path(filename), parent)
        except READ_ERRORS:
            # One unavailable lane must not suppress recovery for the others.
            unavailable = True
            continue
        if loop["loop_id"] == loop_id and (
                command == "status" or watch.get("goal_key") or loop["action"] != "hold"
                or needs_review_notice(loop)):
            loops.append(loop)
    if command == "goal":
        advice = goal_action(watch, loops, identity, args, parent)
        if live and watch.get("goal_key") == identity[0] and identity[1] in ("active", "paused"):
            paused = identity[1] == "paused"
            if paused != bool(watch.get("goal_paused")):
                watch["goal_paused"] = paused
                save_watch(path, watch)
        if advice["action"] == "off":
            # A matching inactive Goal cannot receive another recovery prompt
            # between this check and a subsequent explicit off command.
            path.unlink(missing_ok=True)
        return {**advice, "loops": loops}
    if command == "status":
        return {"loops": loops}

    if parent and (not live or watch.get("goal_paused")):
        # Never continue a child lane after an explicit pause or parent limit.
        return {}

    # One notice per material review state, including Goal turns. No remote
    # polls, reading answer files or interpolating project text in the Stop prompt.
    web_lanes = [loop for loop in loops if needs_review_notice(loop)]
    notified = watch.setdefault("web_notified", {})
    changed = [loop for loop in web_lanes if new_review_notice(notified, loop)]
    if live:
        # An open batch can span many native Goal turns. Suppress duplicate
        # Stops in the same turn without silencing the next independent wake.
        lane = next((loop for loop in loops if loop["path"] == parent_target(parent)
                     and loop["loop_id"] == parent["loop_id"]), None)
        bound_turn = (parent.get("wake_enabled") is True and parent.get("follow_through") is True
                      and watch.get("mode") == "strict" and watch.get("goal_key")
                      and lane and lane["action"] != "hold"
                      and isinstance(stop_turn, str)
                      and re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", stop_turn))
        fresh_turn = bound_turn and watch.get("campaign_turn") != stop_turn
        if not changed and not fresh_turn and watch.get("campaign_digest") == parent["digest"]:
            return {}
        if bound_turn:
            watch["campaign_turn"] = stop_turn
        watch["campaign_digest"] = parent["digest"]
        watch["updated"] = time.time()
        save_watch(path, watch)
        review = "Check review-status first for unresolved receipts. " if web_lanes else ""
        position = f'Current ledger R{lane["round"]} ({lane["action"]}). ' if lane else ""
        return {"decision": "block", "reason": (
            f"Reassess the registered {relay_skill([parent['kind']])} parent campaign. "
            f"{position}"
            "Run research-relay-workflow/scripts/continuation.py status and check the Goal and latest user direction. "
            "A child pause, local round limit or stage report cannot close an active parent. "
            f"{review}Check the authorized parent budget, evidence and blockers. "
            "Use assess and plan-round for the next eligible step. "
            "Reconcile existing jobs and collect ready results. Execute or dispatch the next authorized task "
            "in this conversation without waiting for another chat. Keep an unfinished Goal active. "
            "Respect user stops, human holds "
            "and existing permissions. Never reopen a held lane or duplicate a job blindly."
        )}
    if changed:
        save_watch(path, watch)
        summary = ", ".join(
            f"{loop['type']} R{loop['round']} ({len(loop['web_review']['due'])} due, "
            f"{len(loop['web_review']['jobs'])} pending"
            + (", invalid record)" if loop["web_review"].get("invalid_ledger") else ")")
            for loop in changed[:8])
        return {"decision": "block", "reason": (
            f"Check unresolved {relay_skill(l['type'] for l in changed)} web reviews for {summary}. "
            'Run research-relay-workflow/scripts/continuation.py status, then run python3 "$LOOP" review-status "$ROOT" '
            '--loop-type "$TYPE" first for each affected lane. Check the current Goal and '
            "scope. Check receipts for completed replies, verify findings, and handle local fixes. "
            "Verify due rounds and existing jobs before progressing or closing a Goal. "
            "Never duplicate a job or take over another owner's submission. No new permissions "
            "to push, send or reopen work. Preserve local-only limits, holds and budgets. "
            "At a boundary reconcile existing jobs only and report remaining work. "
            "Report blockers and continue independent authorized work."
        )}
    if web_lanes:
        # A repeated Stop with unchanged review debt must yield. Preserve
        # the position across watch refreshes and let other lanes recover.
        if watch.get("goal_key"):
            return {}
        loops = [loop for loop in loops if not needs_review_notice(loop)]

    if watch.get("goal_key"):
        # Let the native host start the next turn while there is authorized work.
        # On a boundary give the model one chance to reconcile before it exits.
        if any(loop["action"] != "hold" for loop in loops):
            return {}
        if loops and all(loop["status"] in ("disabled", "stopped_by_user") for loop in loops):
            return {}
        position = [[loop["status"], loop["round"]] for loop in loops]
        if watch.get("notified") == position:
            return {}
        watch["notified"] = position
        save_watch(path, watch)
        return {"decision": "block", "reason": (
            "$research-relay-workflow reached a boundary. Do not open another round. "
            "Call get_goal and feed its result to scripts/continuation.py goal. "
            "Reconcile all ledgers, report the actual outcome, then run goal --reported. "
            "Apply update_goal only if the original objective and lifecycle rules allow "
            "it. Verify with get_goal, then disarm with off. Never claim false convergence."
        )}

    # Each distinct round boundary gets one recovery prompt. Repeated Stop
    # events without progress must yield, even if the skill re-ran watch.
    progress = {loop["path"]: [loop["loop_id"], loop["round"], loop["action"],
                               loop["web_review"].get("needs_fix", [])] for loop in loops}
    for loop in loops:
        if "research_digest" in loop:
            progress[loop["path"]].append(loop["research_digest"])
    last = watch.setdefault("last_wake", {})
    changed = [loop for loop in loops if last.get(loop["path"]) != progress[loop["path"]]]
    if not changed:
        # An unchanged position must yield, but later progress is still in
        # scope. Retain live positions across repeated Stop and watch calls.
        if not web_lanes and not loops and not unavailable:
            path.unlink(missing_ok=True)
        return {}
    reviews = [loop for loop in changed if loop["action"] == "review-pause"]
    # Only mark the positions actually covered by this reminder. Other lanes
    # can still request their own recovery after the pause assessment.
    last.update({loop["path"]: progress[loop["path"]] for loop in reviews or changed})
    save_watch(path, watch)
    if reviews:
        return {"decision": "block", "reason": (
            f"Review the tentative pause in {relay_skill(l['type'] for l in reviews)}. "
            "Run research-relay-workflow/scripts/continuation.py "
            "status and assess each review-pause lane with fresh evidence. Compare in-scope "
            "alternatives before submitting a new plan-round decision. This reminder grants "
            "no permission to launch or resume work. Preserve human holds, user limits and "
            "budgets. If blocked, report the blocker and check independent lanes."
        )}
    positions = ", ".join(f"{l['type']} {l['round']}/{l['limit']} {l['action']}" for l in changed[:8])
    fixes = ("Verify and address outstanding local fixes within scope before rechecking the new revision. "
             if any(loop["web_review"].get("needs_fix") for loop in changed) else "")
    return {"decision": "block", "reason": (
        f"Continue {relay_skill(l['type'] for l in changed)} ({positions}). "
        "Run research-relay-workflow/scripts/continuation.py status. "
        f"{fixes}"
        "Recheck scope, then run assess and plan-round with fresh evidence before executing "
        "the updated prompt. Resume eligible batches in place. Leave unresolved review-pause "
        "lanes on hold. Respect human gates and budgets. "
        "Report blockers and continue other eligible lanes. Use off only when all lanes stop. No new permissions."
    )}


def proposal_review(path, event, parent):
    """Reassess a proposed next step once, even after the Goal watch was disarmed.

    Text is a signal only. Never run it, quote it back into a prompt, grant
    authority, modify a project ledger or re-enable a stopped task here.
    """
    if (not parent or not parent.get("follow_through") or not parent.get("wake_enabled")
            or parent["state"] != "active" or parent["action"] not in ("continue", "reassess", "complete")
            or parent["remaining"] == 0 or parent.get("status") not in ("active", "running", "completed")):
        return None
    message = event.get("last_assistant_message")
    if not isinstance(message, str) or not re.search(
            r"下一步(?:建议|可以|应|是|做|用|要|值得|优先)|值得继续|后续(?:方向|建议|可|应|研究)|"
            r"接下来.{0,18}(?:建议|可以|值得|研究|检验)|建议(?:下一|继续|做|检验|验证|增加|补)|"
            r"\b(?:next steps?|i recommend|worth pursuing|future work|we (?:could|should) next)\b",
            message[-12000:], flags=re.I):
        return None
    if path.exists() and json.loads(path.read_text()).get("goal_paused"):
        return None
    marker = path.with_suffix(".proposal")
    if marker.exists() and marker.read_text() == parent["digest"]:
        return None
    marker.write_text(parent["digest"])
    return {"decision": "block", "reason": (
        f"Your proposed next direction may be unfinished work in this continuing {relay_skill([parent['kind']])}. "
        "Recheck the original scope, evidence, pending jobs, limits and user direction. If feasible, execute "
        "the best in-scope proposal now. If the parent was closed in error, use relay_campaign.py "
        "continue-proposal with your --thread, current campaign --digest and --question for that same scope. "
        "Restore the matching Goal and strict watch. A proposal alone is not a delivery. "
        "Respect stops, decisions and budgets. Do not invent new work or expand authorization."
    )}


def handle_input(path, event, parent):
    """A genuine interruption or new prompt always wins, even without a watch."""
    prompt = event["hook_event_name"] == "UserPromptSubmit"
    if prompt and parent and campaign.is_wake_prompt(event, parent):
        return {}
    turn = event.get("turn_id")
    if not isinstance(turn, str) or not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", turn):
        turn = None
    if parent and parent["state"] in ("active", "suspended"):
        if prompt and turn and (parent["state"] == "active" or parent.get("suspended_by") in
                               {"turn/start", "sendUserMessage", "sendUserTurn", "user_prompt"}):
            campaign.suspend(event["session_id"], "user_prompt", prompt_turn=turn)
        elif parent["state"] == "active" or not prompt:
            campaign.suspend(event["session_id"], "user_prompt" if prompt else "interrupt")
    if path.exists():
        with watch_lock(path):
            path.unlink(missing_ok=True)
    if prompt and parent and parent["state"] in ("active", "suspended"):
        turn = turn or "CURRENT_USER_TURN_UUID"
        return {"hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": (
                "The registered $research-relay-workflow campaign is suspended. "
                "Handle the new instruction first and reassess the parent with scripts/continuation.py status. "
                "Only if the user explicitly requests continuing that campaign, verify the authorized "
                'scope, run python3 ~/.aris/relay-dir/relay_campaign.py resume --thread "$CODEX_THREAD_ID" '
                f"--turn {turn} using the current user turn UUID, and bind the matching watch again. "
                "Preserve stops and holds."
            ),
        }}
    return {}


def run(args):
    if args.command == "receipt":
        return receipt(json.load(sys.stdin))
    session = os.environ.get("CODEX_SESSION_ID") or os.environ.get("CODEX_THREAD_ID")
    cwd = Path.cwd()
    command = args.command
    event = None
    paths = [Path(root).resolve() / "workflow" / f"loop_state_{kind}.json"
             for kind in ("code", "paper") for root in getattr(args, kind)]
    if command == "status" and paths:
        parent = campaign.for_thread(session) if session and os.environ.get("CODEX_THREAD_ID", session) == session else None
        return {"loops": [read_loop(p, parent) for p in paths], **({"campaign": parent} if parent else {})}
    if command == "hook":
        event = json.load(sys.stdin)
        if event.get("agent_id"):
            return {}
        session = event["session_id"]
        if event["hook_event_name"] not in ("UserPromptSubmit", "Interrupt", "Stop"):
            return {}
        if event["hook_event_name"] == "Stop":
            cwd = Path(event["cwd"])
    elif os.environ.get("CODEX_THREAD_ID", session) != session:
        raise ValueError("Only the main chat can manage a relay watch")

    path = watch_path(session)
    # A broken temporary watch or unavailable ledger must not prevent a real
    # user interruption from suspending the durable parent.
    if event and event["hook_event_name"] != "Stop":
        lookup = getattr(campaign, "enrollment", campaign.for_thread)
        return handle_input(path, event, lookup(session))
    identity = None
    if command == "goal" or (command == "watch" and args.goal):
        identity = goal_identity(session)
    if command == "watch" and not paths:
        raise ValueError("Specify --code or --paper with the authorized worktree")
    if command == "watch" or (not path.exists() and campaign.for_thread(session)):
        path.parent.mkdir(mode=0o700, exist_ok=True)
    elif not path.exists():
        if command == "goal":
            return {"action": "reconcile", "reason": "No Goal watch in this conversation"}
        return {}
    with watch_lock(path):
        parent = campaign.for_thread(session)
        if parent and parent["thread"] != session:
            raise ValueError("Campaign belongs to a different chat")
        cwd = str(cwd.resolve())
        if parent and parent["cwd"] != cwd:
            raise ValueError("Check the original chat working directory for the registered campaign")
        if event and event["hook_event_name"] == "Stop":
            review = proposal_review(path, event, parent)
            if review:
                return review
        result = update_watch(path, command, cwd, paths, args, identity, parent,
                              stop_turn=event.get("turn_id") if event else None)
        if parent and command in ("watch", "status", "goal"):
            result["campaign"] = parent
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("watch", "goal", "status", "off", "receipt", "hook"))
    parser.add_argument("--goal", choices=("bounded", "strict"))
    parser.add_argument("--reported", action="store_true")
    parser.add_argument("--verified", action="store_true")
    parser.add_argument("--blocked-turns", type=int, default=0)
    for kind in ("code", "paper"):
        parser.add_argument(f"--{kind}", action="append", default=[], metavar="WORKTREE")
    args = parser.parse_args()
    try:
        result = run(args)
    except READ_ERRORS as exc:
        if args.command != "hook":
            parser.error(str(exc))
        # A broken or unrelated watch must never trap a chat in a retry loop.
        result = {}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
