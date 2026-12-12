"""Read relay receipts and guard early Codex stops for explicitly watched loops."""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time


READ_ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError)
BOUNDARIES = {"completed", "paused", "budget_exhausted"}


def read_loop(path):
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
    if (status == "budget_exhausted" and current != limit
            or status in {"budget_exhausted", "completed"} and (current != count or not 0 < current <= limit)
            or status == "paused" and (current not in (count, count + 1) or current > limit)):
        raise ValueError(f"Inconsistent terminal history in {path}")
    action = "hold"
    if status == "active" and current == count and current < limit:
        action = "next-round"
    elif status == "running" and current == count + 1 and current <= limit:
        batch = state.get("active_batch")
        if (batch and not Path(batch).is_absolute()
                and path.parent in (path.parent / batch).resolve().parents
                and (path.parent / batch).is_dir()):
            action = "resume-batch"
    return {
        "path": str(path), "loop_id": state["loop_id"], "status": status, "type": kind,
        "round": current, "limit": limit, "action": action,
        "reassess": action != "hold",
        "batch": state.get("active_batch"),
        "stop_reasons": state.get("last_stop_reasons", []) if action == "hold" else [],
    }


def receipt(result):
    """Consume the entire JSON before reducing it to control fields."""
    if (result["ok"] is not True or type(result["should_continue"]) is not bool
            or result["should_continue"] != (result["status"] == "active")
            or not isinstance(result["stop_reasons"], list)):
        raise ValueError("Inconsistent record-round result. Reconcile the ledger.")
    return {
        "round": result["round_record"]["round"],
        "status": result["status"], "should_continue": result["should_continue"],
        "stop_reasons": result["stop_reasons"],
        "idempotent_replay": result.get("idempotent_replay", False),
        "p0_escalation": (result.get("p0_escalation") or {}).get("stage"),
        "perf_detour": (result.get("perf_detour") or {}).get("stage"),
        "relay_action": "assess" if result["should_continue"] else "check_all_lanes_and_goal",
    }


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


def goal_identity(session):
    """Use only the host's immutable identity and objective, never its token counters."""
    payload = json.load(sys.stdin)
    goal = payload.get("goal", payload)
    if not goal or not goal.get("objective") or goal.get("threadId", session) != session:
        raise ValueError("Missing or unrelated Goal. Check get_goal before binding.")
    key = [session, goal.get("id"), goal.get("createdAt"), goal["objective"]]
    return hashlib.sha256(json.dumps(key).encode()).hexdigest(), goal["status"]


def goal_action(watch, loops, identity, args):
    """Return a tool decision to the owning Codex turn. Hooks never mutate Goals."""
    key, status = identity
    if key != watch.get("goal_key"):
        return {"action": "reconcile", "reason": "Goal changed or watch is unbound"}
    if status != "active":
        return {"action": "off", "status": status}
    if any(loop["action"] != "hold" for loop in loops):
        return {"action": "continue", "next": "assess"}
    if len(loops) != len(watch["targets"]) or not loops:
        return {"action": "reconcile", "reason": "Ledger missing, malformed or replaced"}
    states = {loop["status"] for loop in loops}
    if not states <= BOUNDARIES:
        return {"action": "hold", "reason": "User stop, disabled or inconsistent ledger"}
    if not args.reported:
        return {"action": "report", "converged": states == {"completed"}}
    if watch["mode"] == "bounded" or (states == {"completed"} and args.verified):
        return {"action": "update_goal", "status": "complete", "converged": states == {"completed"}}
    # Only the main agent can attest to three distinct consecutive Goal turns
    # with the same unavoidable blocker. Stop calls are not Goal turns.
    if args.blocked_turns >= 3:
        return {"action": "update_goal", "status": "blocked"}
    return {"action": "check_blocker", "minimum_consecutive_goal_turns": 3}


def update_watch(path, command, cwd, paths, args, identity):
    if command == "off":
        path.unlink(missing_ok=True)
        return {}
    watch = {}
    if path.exists():
        watch = json.loads(path.read_text(encoding="utf-8"))
    if command == "watch":
        loops = [read_loop(p) for p in paths]
        targets = {loop["path"]: loop["loop_id"] for loop in loops
                   if identity or loop["action"] != "hold"}
        if targets:
            if watch.get("cwd") != cwd or time.time() - watch["updated"] > 86400:
                watch = {}
            if identity:
                if identity[1] != "active":
                    raise ValueError("Only an active matching Goal may be bound")
                if watch and (watch.get("goal_key") != identity[0] or watch.get("targets") != targets
                              or watch.get("mode") != args.goal):
                    raise ValueError("Relay scope changed. Reconcile before rebinding.")
                watch.update(goal_key=identity[0], mode=args.goal)
            elif watch.get("goal_key"):
                raise ValueError("A Goal is already bound. Check its status first.")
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
    for filename, loop_id in watch["targets"].items():
        try:
            loop = read_loop(Path(filename))
        except READ_ERRORS:
            # One unavailable lane must not suppress recovery for the others.
            continue
        if loop["loop_id"] == loop_id and (watch.get("goal_key") or loop["action"] != "hold"):
            loops.append(loop)
    if command == "goal":
        return {**goal_action(watch, loops, identity, args), "loops": loops}
    if command == "status":
        return {"loops": loops}

    if watch.get("goal_key"):
        # Let the native host start the next turn while there is authorized work.
        # On a boundary give the model one chance to reconcile before it exits.
        if any(loop["action"] != "hold" for loop in loops):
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
    progress = {loop["path"]: [loop["loop_id"], loop["round"], loop["action"]] for loop in loops}
    last = watch.setdefault("last_wake", {})
    if all(last.get(k) == v for k, v in progress.items()):
        path.unlink(missing_ok=True)
        return {}
    last.update(progress)
    save_watch(path, watch)
    positions = ", ".join(f"{l['type']} {l['round']}/{l['limit']} {l['action']}" for l in loops[:8])
    return {"decision": "block", "reason": (
        f"Continue $research-relay-workflow ({positions}). Run scripts/continuation.py status. "
        "Recheck scope, then run assess and plan-round with fresh evidence before executing "
        "the updated prompt. Resume running batches in place. Respect human gates and budgets. "
        "If blocked, disarm with off and report the blocker. No new permissions."
    )}


def run(args):
    if args.command == "receipt":
        return receipt(json.load(sys.stdin))
    session = os.environ.get("CODEX_SESSION_ID") or os.environ.get("CODEX_THREAD_ID")
    cwd = Path.cwd()
    command = args.command
    paths = [Path(root).resolve() / "workflow" / f"loop_state_{kind}.json"
             for kind in ("code", "paper") for root in getattr(args, kind)]
    if command == "status" and paths:
        return {"loops": [read_loop(p) for p in paths]}
    if command == "hook":
        event = json.load(sys.stdin)
        if event.get("agent_id"):
            return {}
        session = event["session_id"]
        cwd = Path(event["cwd"])
        if event["hook_event_name"] in ("UserPromptSubmit", "Interrupt"):
            command = "off"
        elif event["hook_event_name"] != "Stop":
            return {}
    elif os.environ.get("CODEX_THREAD_ID", session) != session:
        raise ValueError("Only the main chat can manage a relay watch")

    path = watch_path(session)
    identity = None
    if command == "goal" or (command == "watch" and args.goal):
        identity = goal_identity(session)
    if command == "watch":
        if not paths:
            raise ValueError("Specify --code or --paper with the authorized worktree")
        path.parent.mkdir(mode=0o700, exist_ok=True)
    elif not path.exists():
        if command == "goal":
            return {"action": "reconcile", "reason": "No Goal watch in this conversation"}
        return {}
    private = path.parent.lstat()
    if private.st_uid != os.getuid() or private.st_mode & 0o077 or path.parent.is_symlink():
        raise ValueError("Relay watch directory must be private")
    with (path.parent / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return update_watch(path, command, str(cwd.resolve()), paths, args, identity)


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
