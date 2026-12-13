"""Reconcile explicitly enrolled parent goals on Desktop startup and after idle.

Never synthesize a user message. Use the existing Desktop route for resume,
then the native goal RPC on that same connection. A per-thread lease prevents
a second Desktop connection from also driving this thread.
"""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import re
import time
import uuid

import relay_campaign as campaign
from codex_app_server_router import _TURNS, _encode


def native_gap(info, anchor, latest):
    """Only bridge a missed notification across a contiguous native Goal run.

    thread/turns/list omits the trigger. Check only local host metadata, never
    accept a user or tool message as proof of authorized continuation.
    """
    if not info.get("path") or not anchor or not latest:
        return False
    path = Path(info["path"])
    sessions = Path.home() / ".codex" / "sessions"
    filename = r"rollout-.*-" + re.escape(info["id"]) + r"(?:_[0-9a-f-]{36})?\.jsonl"
    if (sessions not in path.parents or not re.fullmatch(filename, path.name)
            or path.resolve() != path or not path.is_file() or path.stat().st_uid != os.getuid()):
        return False
    found, current, last = False, None, None
    with path.open("rb") as stream:
        meta = json.loads(stream.readline())
        if meta.get("type") != "session_meta" or meta["payload"].get("id") != info["id"]:
            return False
        for line in stream:
            if b'"event_msg"' not in line or not any(key in line for key in
                    (b'"task_started"', b'"task_complete"', b'"turn_aborted"', b'"user_message"')):
                continue
            item = json.loads(line)
            if item.get("type") != "event_msg":
                continue
            payload = item["payload"]
            kind, turn = payload.get("type"), payload.get("turn_id")
            if not found:
                found = kind == "task_complete" and turn == anchor
            elif kind == "task_started":
                if (current or not turn
                        or (payload.get("turn_attribution") or {}).get("turn_trigger") != "goal"):
                    return False
                current = turn
            elif kind == "task_complete":
                if not current or current != turn:
                    return False
                last, current = turn, None
            elif kind in ("turn_aborted", "user_message"):
                return False
    return found and current is None and last == latest


def renewed_after_block(entry, goal):
    """Only an acknowledged, newer continuation of this exact objective.

    Native Goal timestamps are Unix seconds in older schemas and milliseconds
    in newer ones. Ambiguous ordering cannot renew a blocked objective.
    """
    if (goal.get("status") != "blocked" or entry.get("state") != "active"
            or not entry.get("wake_enabled") or goal.get("objective") != entry.get("wake_prompt")):
        return False
    delegated = entry.get("delegations") or []
    turn = entry.get("anchor")
    if not turn or not (entry.get("explicit_resume_turn") == turn
                        or delegated and delegated[-1].get("turn") == turn):
        return False
    stamp = goal.get("updatedAt")
    if type(stamp) is not int or stamp <= 0:
        return False
    anchor = uuid.UUID(turn)
    # Take the upper bound of a seconds-resolution stamp.
    upper = stamp * 1000 + 999 if stamp < 10**11 else stamp
    return anchor.version == 7 and upper < (anchor.int >> 80) <= int(time.time() * 1000)


class CampaignWake:
    def __init__(self, mux):
        self.mux = mux
        self.enabled = False
        self.next = None
        self.pending = {}
        self.deadlines = {}
        self.leases = {}
        self.records = {}
        self.delays = {}
        self.cancelled = set()

    def timeout(self, default):
        if self.next is None:
            return default
        wait = max(0.1, self.next - time.monotonic())
        return wait if default is None else min(wait, default)

    def close(self):
        self.enabled = False
        self.next = None
        for file in self.leases.values():
            file.close()
        self.leases.clear()
        self.records.clear()
        self.deadlines.clear()

    def initialized(self):
        if self.enabled:
            return
        info = (self.mux.initialize or {}).get("clientInfo") or {}
        name = str(info.get("name", "")).lower().replace("_", "").replace("-", "").replace(" ", "")
        if name in ("codexdesktop", "codexapp"):
            self.enabled = True
            self.next = time.monotonic() + 3

    def client(self, method, tid, req):
        if req in self.pending:
            return
        if method == "initialized":
            self.initialized()
        if not self.enabled:
            return
        if method in ("shutdown", "account/logout", "account/login/start", "accountSession/switch"):
            self.close()
        elif tid and method in _TURNS | {
                "turn/interrupt", "turn/steer", "thread/queue/add", "thread/goal/clear",
                "thread/goal/set", "thread/archive", "thread/delete", "thread/rollback"}:
            if campaign.enrollment(tid):
                self.cancelled.add(tid)
                campaign.suspend(tid, method)

    def _claim(self, entry):
        tid = entry["thread"]
        if tid not in self.leases:
            path = campaign.directory() / (tid + ".lease")
            file = os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), "r+")
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                file.close()
                return False
            self.leases[tid] = file
        path = campaign.directory() / (tid + ".wake.json")
        if tid not in self.records:
            if path.exists():
                campaign._private(path)
                self.records[tid] = json.loads(path.read_text())
            else:
                self.records[tid] = {}
        rec = self.records[tid]
        if (rec.get("objective_id"), rec.get("revision")) != (entry["objective_id"], entry["revision"]):
            self.records[tid] = dict(objective_id=entry["objective_id"], revision=entry["revision"],
                                     anchor=entry["anchor"])
            self.cancelled.discard(tid)
        elif (rec.get("armed") is True and "goal_confirmed" not in rec
              and rec.get("event") in ("observed_in_desktop", "turn_completed")):
            # The legacy observer only recorded these after seeing a matching
            # live Goal. Preserve that fact before any later event replaces it,
            # so a cleared Goal cannot look like a first-time enrollment.
            self._note(tid, rec["event"], goal_confirmed=True)
        return True

    def _note(self, tid, event, **changes):
        row = self.records[tid]
        if row.get("event") == event and all(row.get(k) == v for k, v in changes.items()):
            return
        row.update(event=event, time=int(time.time()), **changes)
        campaign.atomic(campaign.directory() / (tid + ".wake.json"), row)

    def consume(self, msg):
        if msg.get("method") or msg.get("id") not in self.pending:
            return False
        tid, active = self.pending.pop(msg["id"])
        self.deadlines.pop(msg["id"], None)
        if self.enabled and tid in self.records:
            info = (msg.get("result") or {}).get("thread") or {}
            loaded = info.get("id") == tid and tid in self.mux.owners
            self._note(tid, "resumed" if loaded else "resume_failed")
            self.delays[tid] = time.monotonic() + (0.25 if loaded and not active else 45)
            self.next = time.monotonic() + 0.25
        return True

    def _expire(self):
        """Retire a lost private response. The next check still requires an idle
        thread, an exact authorized anchor and a freshly verified native Goal.
        """
        now = time.monotonic()
        for req, deadline in list(self.deadlines.items()):
            if now < deadline or req not in self.pending:
                continue
            tid, _ = self.pending[req]
            if self.mux.expire_wake_resume(req, tid):
                del self.pending[req], self.deadlines[req]
                self.delays[tid] = now
                self._note(tid, "resume_timeout_recheck")

    def observe(self, method, tid, params):
        if self.enabled and tid not in self.records and method in ("turn/started", "turn/completed"):
            # A native Goal may begin before the initial three-second scan.
            entry = campaign.enrollment(tid)
            if (entry and entry.get("wake_enabled") and entry.get("state") == "active"
                    and tid not in self.cancelled):
                self._claim(entry)
        if tid not in self.records or tid in self.cancelled:
            return
        turn = params.get("turn") or {}
        rec = self.records[tid]
        if method == "turn/started" and rec.get("armed") and turn.get("id"):
            self._note(tid, "turn_started", running=turn["id"])
        elif method == "turn/completed" and rec.get("running") == turn.get("id") and turn.get("id"):
            if turn.get("status") == "completed":
                self._note(tid, "turn_completed", running=None, anchor=turn["id"])
                self.delays[tid] = time.monotonic() + 15
                self.next = min(self.next, self.delays[tid])
            else:
                # Failed turns belong to the quota-recovery path. An interrupt
                # must not be treated as a clean, recoverable idle boundary.
                self._note(tid, "turn_stopped", running=None)
                if turn.get("status") == "interrupted":
                    campaign.suspend(tid, "interrupt")

    def _busy(self, tid):
        mux = self.mux
        return (mux.client_ready() or tid in mux.moves or tid in self.cancelled or tid in mux.parents
                or tid in self.resuming or tid in mux.resumes.values()
                or mux.status.get(tid, {}).get("type") == "active"
                or any(t == tid for _, _, t in mux.approvals.values())
                or any(s.busy(tid) for s in (mux.primary, *mux.workers.values()))
                or any(parent == tid and (mux.status.get(child, {}).get("type") == "active"
                       or mux.owners.get(child, mux.primary).busy(child))
                       for child, parent in mux.parents.items()))

    @property
    def resuming(self):
        return {t for t, _ in self.pending.values()}

    @staticmethod
    def _goal(server, data):
        result = server._private_rpc("thread/goal/get", data)
        # The API permits both an absent optional field and an explicit null.
        # A different response shape must never authorize a mutation.
        if result == {}:
            return None
        return result["goal"]

    def _check(self, entry):
        tid = entry["thread"]
        stage = (entry["action"] == "reassess" and entry.get("follow_through")
                 and entry["status"] in ("completed", "budget_exhausted") and entry["remaining"] != 0)
        if (not entry.get("wake_enabled") or entry["action"] not in ("continue", "reassess")
                or not (stage or entry["status"] in ("active", "running"))
                or not self._claim(entry) or self._busy(tid)):
            return
        mux, rec = self.mux, self.records[tid]
        owner = mux.owners.get(tid)
        server = owner or mux.primary
        data = {"threadId": tid}
        info = server._private_rpc("thread/read", {**data, "includeTurns": False}).get("thread") or {}
        if (info.get("id") != tid or info.get("cwd") != entry["cwd"] or info.get("archived")
                or (info.get("status") or {}).get("type") not in ("idle", "notLoaded")
                or self._busy(tid)):
            return self._note(tid, "waiting_for_idle")
        last = server._latest(tid)
        # A crash may have fallen between the durable completion and its notification.
        if last.get("status") == "completed" and rec.get("running") and rec["running"] == last.get("id"):
            self._note(tid, "turn_completed", running=None, anchor=last["id"])
        if last.get("status") != "completed":
            return self._note(tid, "turn_changed")
        goal = self._goal(server, data)
        if goal is None and rec.get("goal_confirmed"):
            # An explicit deletion in a different client must survive restart.
            return self._note(tid, "respect_cleared_goal", armed=False)
        if goal is not None:
            if (goal.get("objective") != entry["wake_prompt"] or goal.get("threadId", tid) != tid
                    or (goal.get("status") not in ("active", "complete") and not renewed_after_block(entry, goal))
                    or (goal.get("tokenBudget") is not None
                        and goal.get("tokensUsed", 0) >= goal["tokenBudget"])):
                return self._note(tid, "respect_existing_goal", armed=False)
        if last.get("id") != rec["anchor"]:
            # A registered parent can already have advanced on its native Goal
            # before this connection's first poll. An explicit disarm is final
            # for this gap. Neither case relaxes the contiguous history check.
            first_poll = ("armed" not in rec and rec["anchor"] == entry["anchor"]
                          and goal is not None and goal.get("status") in ("active", "complete"))
            if (not goal or not (rec.get("armed") is True or first_poll)
                    or not native_gap(info, rec["anchor"], last.get("id"))):
                return self._note(tid, "turn_changed")
            self._note(tid, "native_history_reconciled", running=None, anchor=last["id"],
                       armed=True, goal_confirmed=True)
        if goal and not rec.get("goal_confirmed"):
            self._note(tid, "goal_verified", goal_confirmed=True)
        active = bool(goal and goal["status"] == "active")
        if self._busy(tid) or campaign.for_thread(tid)["digest"] != entry["digest"]:
            return
        if not owner or active:
            # Use the normal account policy and allow callbacks during resume.
            # An active goal is checked by Codex itself after thread/resume.
            req = "campaign-resume-" + uuid.uuid4().hex
            self.pending[req] = (tid, active)
            self.deadlines[req] = time.monotonic() + 180
            self._note(tid, "resuming", armed=active)
            mux.client(_encode({"method": "thread/resume", "id": req,
                                "params": {**data, "excludeTurns": True}}))
            return
        if (info["status"]["type"] != "idle" or not server.loaded(tid)
                or mux.owners.get(tid) is not server):
            return
        server._admit({"method": "thread/goal/set", "params": data})
        latest = server._latest(tid)
        if (self._busy(tid) or latest.get("id") != rec["anchor"] or latest.get("status") != "completed"
                or self._goal(server, data) != goal
                or self._busy(tid) or campaign.for_thread(tid)["digest"] != entry["digest"]):
            return
        params = {**data, "objective": entry["wake_prompt"], "origin": "automatic"}
        if goal:
            # Only this exact, prematurely completed parent. Preserve usage.
            params["status"] = "active"
        self._note(tid, "requesting_goal", armed=True)
        result = server._private_rpc("thread/goal/set", params).get("goal") or {}
        if result.get("objective") != entry["wake_prompt"] or result.get("status") != "active":
            self._note(tid, "goal_not_confirmed", armed=False)
        elif rec.get("event") == "requesting_goal":
            self._note(tid, "goal_active_awaiting_turn", goal_confirmed=True)
        else:
            self._note(tid, rec["event"], goal_confirmed=True)

    def tick(self):
        if not self.enabled or time.monotonic() < self.next:
            return
        self._expire()
        now = time.monotonic()
        self.next = now + 45
        for tid in campaign.registered():
            if self.delays.get(tid, 0) > now:
                self.next = min(self.next, self.delays[tid])
                continue
            if self.mux.client_ready():
                self.next = now + 1
                break
            self.delays[tid] = now + 45
            try:
                self._check(campaign.for_thread(tid))
            except Exception as exc:
                # Never leak raw server responses, block unrelated lanes, or
                # treat transport failures as evidence that a goal is absent.
                if tid in self.records:
                    self._note(tid, "check_failed", error_type=type(exc).__name__)
