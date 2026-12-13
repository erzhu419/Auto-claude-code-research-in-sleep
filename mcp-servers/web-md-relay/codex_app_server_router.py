"""Route a local Codex Desktop stdio connection without changing its CODEX_HOME.

The desktop owns its threads, configuration, hooks and SQLite databases. Only
the child app-server gets a temporary ChatGPT login, over its private stdin.
OAuth refresh stays with the official CLI in the selected isolated profile.
"""

from __future__ import annotations

import hashlib
import json
import os
import select
import subprocess
import sys
import time
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any, BinaryIO, Dict, Iterator, Optional

import codex_account_router as router
import codex_resume_policy as resume_policy
from codex_desktop_recovery import Attempt, handoff_attempt, take_handoff
from codex_quota import is_quota_exhausted, reset_at

# Desktop RPCs that start work, including older app-server clients.
_TURNS = {"turn/start", "review/start", "thread/queue/start", "sendUserMessage", "sendUserTurn"}
_PREPARE = {
    "thread/start", "thread/resume", "thread/fork", "thread/compact/start",
    "thread/queue/add",
    "thread/goal/set", "thread/realtime/start", "turn/steer",
    "conversation/start", "newConversation", "resumeConversation",
    "account/read", "account/rateLimits/read", "account/usage/read",
    "getAuthStatus", "model/list",
}
_LOGIN_TIMEOUT = 15.0
# Desktop owns individual turns. The larger effort-based CLI reservations
# cover an entire command and would count the parent workload once per child.
DESKTOP_TURN_SIZE = "light"
DESKTOP_CHILD_SIZE = "micro"


class _WaitForIdle(Exception):
    """A concurrent turn still owns the desktop login."""


def _encode(message: dict) -> bytes:
    return (json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n").encode()


def _read_lines(fd: int, buf: bytearray) -> Iterator[bytes]:
    chunk = os.read(fd, 65536)
    if not chunk:
        raise EOFError
    buf.extend(chunk)
    start = 0
    while (end := buf.find(b"\n", start)) >= 0:
        yield bytes(buf[start:end + 1])
        start = end + 1
    del buf[:start]


def _login_params(home: Path, *, refresh: bool = False) -> dict:
    if refresh:
        # Never implement OAuth here or move refresh credentials between homes.
        responses, _ = router._app_server_rpc(
            home, [("account/read", {"refreshToken": True})], timeout=7.0
        )
        if not (responses.get(2, {}).get("result") or {}).get("account"):
            raise router.RoutingError("Isolated account refresh failed")
    auth = json.loads((home / "auth.json").read_bytes())
    tokens = auth.get("tokens") or {}
    access = tokens.get("access_token")
    account = tokens.get("account_id")
    if not (isinstance(access, str) and access and isinstance(account, str) and account):
        raise router.RoutingError("Selected profile has no ChatGPT login")
    _, plan = router._decode_auth_email(home / "auth.json")
    return {"accessToken": access, "chatgptAccountId": account, "chatgptPlanType": plan}


class DesktopSession:
    """One app-server has one identity. Change it only between active turns."""

    def __init__(self, root: Path, child_in: BinaryIO, child_out: BinaryIO, client_out: BinaryIO,
                 *, fixed_alias: str | None = None):
        self.root = root
        self.child_in = child_in
        self.child_out = child_out
        self.client_out = client_out
        self.fixed_alias = fixed_alias
        self.strict = fixed_alias is not None
        self.server_buf = bytearray()
        self.alias: Optional[str] = None
        self.home: Optional[Path] = None
        self.account_id: Optional[str] = None
        self.login_digest = b""
        self.private_id: Optional[str] = None
        self.private_result: Optional[dict] = None
        # request ID -> (thread ID, reservation), then turn ID -> reservation
        self.pending: Dict[Any, tuple[str, str]] = {}
        self.turns: Dict[str, str] = {}
        # A turn event can precede the RPC response. Track the association
        # for every turn-producing RPC, separately from retryable turn/start.
        self.announced: dict[Any, str] = {}
        self.early_completions: set[str] = set()
        self.completed_events: dict[tuple[str, str], None] = {}
        self.starting: dict[Any, Attempt] = {}
        self.running: dict[str, Attempt] = {}
        self.failures: dict[str, dict] = {}
        self.waiting: dict[str, Attempt] = {}
        self.internal: set[str] = set()
        self.resuming: dict[Any, str] = {}
        self.handoffs: dict[str, dict] = {}
        self.goal_starts: dict[str, tuple[Attempt, float]] = {}
        self.closed = False
        self.client_ready = lambda: False

    def _send(self, raw: bytes) -> None:
        self.child_in.write(raw)
        self.child_in.flush()

    def _reply(self, raw: bytes) -> None:
        self.client_out.write(raw)
        self.client_out.flush()

    def _release(self, rid: Optional[str]) -> None:
        if rid:
            router.release_reservation(self.root, rid)
            if self.alias:
                router.invalidate_cache(self.root, self.alias)

    def close(self) -> None:
        self.closed = True
        for rid in {*self.turns.values(), *(rid for _, rid in self.pending.values())}:
            self._release(rid)
        self.turns.clear()
        self.pending.clear()
        self.announced.clear()
        self.completed_events.clear()

    def _private_rpc(self, method: str, params: dict) -> dict:
        self.private_id = "router-" + uuid.uuid4().hex
        self.private_result = None
        self._send(_encode({"id": self.private_id, "method": method, "params": params}))
        deadline = time.monotonic() + _LOGIN_TIMEOUT
        # Keep draining notifications while awaiting our private RPC. Never put
        # private replies, token strings, or backend error details on client stdout.
        while self.private_id is not None:
            wait = deadline - time.monotonic()
            if wait <= 0 or not select.select([self.child_out], [], [], wait)[0]:
                # Unknown login outcome: this connection can no longer be trusted.
                raise EOFError
            self.read_server()
        result, self.private_result = self.private_result, None
        if not isinstance(result, dict):
            raise router.RoutingError(f"Desktop refused {method}")
        return result

    def _login(self, alias: str, home: Path, expected_id: Optional[str]) -> None:
        params = _login_params(home)
        if expected_id and params["chatgptAccountId"] != expected_id:
            router.invalidate_cache(self.root, alias)
            raise router.RoutingError("Profile changed since quota lookup")
        digest = hashlib.sha256(params["accessToken"].encode()).digest()
        if self.alias == alias and self.login_digest == digest:
            return
        self.alias = self.home = self.account_id = None
        result = self._private_rpc("account/login/start", {"type": "chatgptAuthTokens", **params})
        if result.get("type") != "chatgptAuthTokens":
            raise router.RoutingError("Temporary login refused")
        # A login acknowledgement alone does not establish which quota the
        # backend will use. Verify the server's account on each identity change.
        limits = self._private_rpc("account/rateLimits/read", {"excludeResetCreditDetails": True})
        if limits.get("accountId") != params["chatgptAccountId"]:
            router.invalidate_cache(self.root, alias)
            raise router.RoutingError("Could not verify the selected quota account")
        self.alias, self.home, self.login_digest = alias, home, digest
        self.account_id = params["chatgptAccountId"]
        print(f"[codex-router] app-server: {alias}", file=sys.stderr, flush=True)

    def _admit(self, message: dict, attempt: Attempt | None = None) -> None:
        turn = message["method"] in _TURNS
        active = bool(self.turns or self.pending or self.goal_starts)
        if active and not turn and not attempt:
            if self.fixed_alias and (self.alias != self.fixed_alias or not self.login_digest):
                raise router.RoutingError("Thread login no longer verified")
            return
        params = message.get("params") or {}
        child = params.get("threadId") in getattr(getattr(self, "mux", None), "parents", {})
        size = DESKTOP_CHILD_SIZE if child else DESKTOP_TURN_SIZE
        # No automatic voucher consumption from an unbound desktop request.
        # Operator global manual_override strictly overrides any per-thread pin or resume preference.
        manual = router.get_manual_override(self.root)
        selected = None if manual is not None else (self.fixed_alias if self.strict or not attempt else None)
        thread = params.get("threadId") or params.get("conversationId") or ""
        if selected and not self.strict and not active and not child and thread:
            # A worker chosen for a low-quota handoff is not a permanent pin.
            # Recheck at each idle admission, including private Goal wakes and
            # a turn arriving after an operator change during thread/resume.
            selected = resume_policy.preferred(self.root, thread)
        best, ranked, _, rid = router.pick_with_backup_auto_redeem(
            self.root, use_cache=True, reserve=turn, job_size=size,
            require_free=not message["method"].startswith("account/"),
            excluded_aliases=attempt.tried if attempt else None,
            desktop_pin=selected,
            reservation_kind="desktop_child" if child else "desktop_turn",
        )
        try:
            if attempt and active and (not best or best.snapshot.alias != self.alias):
                raise _WaitForIdle
            if not best or (turn and not rid):
                reasons = sorted({item.tier_label for item in ranked})
                detail = ", ".join(reasons) or "check profile availability, quota holds and the thread pin"
                raise router.RoutingError("No eligible account (" + detail + ")")
            alias = best.snapshot.alias
            if selected and alias != selected:
                raise router.RoutingError("Thread account unavailable")
            if attempt and alias in attempt.tried:
                raise router.RoutingError("No unused quota account")
            home = dict(router.discover_accounts(self.root)).get(alias)
            if not home or home.resolve() != Path(best.snapshot.codex_home).resolve():
                raise router.RoutingError("Selected account changed")
            if active:
                if alias != self.alias or not self.login_digest:
                    raise router.RoutingError("Account change pending. Retry when the other turns finish")
            else:
                self._login(alias, home, best.snapshot.account_id)
                if self.fixed_alias and not self.strict:
                    self.fixed_alias = None if attempt else alias
            if rid:
                if message.get("id") is None or message["id"] in self.pending:
                    raise router.RoutingError("Missing or duplicated turn request id")
                self.pending[message["id"]] = (thread, rid)
                if message["method"] == "turn/start" and params.get("threadId"):
                    self.starting[message["id"]] = attempt or Attempt(params["threadId"], request=message)
                rid = None
        finally:
            if rid:
                router.release_reservation(self.root, rid)

    def client(self, raw: bytes) -> None:
        try:
            obj = json.loads(raw)
        except ValueError:
            return self._send(raw)
        if not isinstance(obj, dict):
            return self._send(raw)
        method = obj.get("method")
        params = obj.get("params") or {}
        thread = params.get("threadId")
        stopping_goal = method == "thread/goal/set" and params.get("status") in {
            "paused", "complete", "blocked", "budgetLimited", "usageLimited",
        }
        if method in ("account/login/start", "account/logout", "shutdown"):
            for job in list(self.waiting.values()) + list(self.starting.values()) + list(self.running.values()):
                self._cancel_retry(job.thread)
            self.handoffs.clear()
            self.resuming.clear()
            self.goal_starts.clear()
            self.closed = method == "shutdown"
        elif thread and method in _TURNS | {
            "turn/interrupt", "turn/steer", "thread/goal/clear", "thread/goal/set",
            "thread/unsubscribe", "thread/archive", "thread/rollback",
        }:
            self._cancel_retry(thread)
        if stopping_goal:
            return self._send(raw)
        if method == "initialize":
            params = obj.setdefault("params", {})
            params["capabilities"] = {**(params.get("capabilities") or {}), "experimentalApi": True}
            raw = _encode(obj)
        elif method in ("account/login/start", "account/logout"):
            # A desktop sign-in can also use chatgptAuthTokens. Its authMode
            # notification alone would not tell us the previous login changed.
            self.login_digest = b""
            self.home = self.account_id = None
        elif method in _TURNS or method in _PREPARE:
            try:
                self._admit(obj)
            except (router.RoutingError, ValueError, OSError, TypeError, KeyError) as exc:
                # Do not serialize exceptions from credential handling.
                reason = str(exc) if isinstance(exc, router.RoutingError) else "Account lookup failed"
                self._reply(_encode({"id": obj.get("id"), "error": {
                    "code": -32001, "message": f"tui-top: {reason}. No request sent."}}))
                return
            if method == "thread/resume" and thread and "id" in obj:
                self.resuming[obj["id"]] = thread
        self._send(raw)

    def _refresh(self, message: dict) -> None:
        response: Dict[str, Any] = {"id": message["id"]}
        try:
            if not self.home:
                raise router.RoutingError("No active account")
            params = _login_params(self.home, refresh=True)
            previous = (message.get("params") or {}).get("previousAccountId")
            if self.account_id != params["chatgptAccountId"] or (previous and previous != self.account_id):
                raise router.RoutingError("Account changed during refresh")
            response["result"] = params
            self.login_digest = hashlib.sha256(params["accessToken"].encode()).digest()
        except (router.RoutingError, ValueError, OSError, TypeError, KeyError):
            response["error"] = {"code": -32001, "message": "tui-top: refresh failed"}
        self._send(_encode(response))

    def _cancel_retry(self, thread: str, *, cancel_running: bool = True) -> None:
        self.handoffs.pop(thread, None)
        self.goal_starts.pop(thread, None)
        for key, value in list(self.resuming.items()):
            if value == thread:
                self.resuming.pop(key)
        retry = self.waiting.pop(thread, None)
        if retry and retry.rejected:
            self._reply(retry.rejected)
        if cancel_running:
            for job in (*self.running.values(), *self.starting.values()):
                if job.thread == thread:
                    job.cancelled = True

    def _failed(self, job: Attempt | None, error: object, turn_id: str = "") -> bool:
        if not job or job.cancelled or not self.alias or not is_quota_exhausted(error):
            return False
        if self.alias in job.tried or self.closed or job.thread in self.waiting:
            return False
        job.tried.add(self.alias)
        job.failed_turn = turn_id or job.failed_turn
        job.checks = 0
        try:
            router.mark_quota_exhausted(self.root, self.alias, reset_at=reset_at(error))
        except (OSError, ValueError):
            print("[codex-router] Could not persist quota hold", file=sys.stderr)
        if self.strict and router.get_manual_override(self.root) is None:
            # Never recover an explicitly pinned thread under a different account in AUTO mode.
            return False
        self.waiting[job.thread] = job
        return True

    def _goal(self, thread: str) -> dict | None:
        result = self._private_rpc("thread/goal/get", {"threadId": thread})
        return result.get("goal")

    def _latest(self, thread: str) -> dict:
        turns = self._private_rpc("thread/turns/list", {
            "threadId": thread, "limit": 1, "sortDirection": "desc",
        }).get("data") or []
        return turns[0] if turns else {}

    def _still_current(self, job: Attempt) -> bool:
        if self.waiting.get(job.thread) is not job or job.cancelled:
            return False
        if self.client_ready():
            job.defer()
            if not job.recheck and job.rejected:
                self._reply(job.rejected)
            return False
        return True

    def _recover(self, job: Attempt) -> None:
        thread = job.thread
        # A rejected start never entered the transcript. Otherwise continue from
        # the checkpoint, without repeating the original prompt or tool output.
        if not job.rejected:
            info = self._private_rpc("thread/read", {"threadId": thread, "includeTurns": False})
            snapshot = info.get("thread") or {}
            if snapshot.get("id") != thread:
                return
            if (snapshot.get("status") or {}).get("type") not in ("idle", "systemError"):
                job.defer()
                return
            last = self._latest(thread)
            if not last or last.get("status") == "inProgress":
                job.defer()
                return
            if last.get("id") != job.failed_turn or last.get("status") != "failed":
                return
            goal = self._goal(thread)
            if goal:
                if goal.get("status") == "active":
                    job.defer()
                    return
                if goal.get("status") != "usageLimited":
                    return
                budget = goal.get("tokenBudget")
                if budget is not None and goal.get("tokensUsed", 0) >= budget:
                    return
                # Reactivation itself starts native Goal continuation. Never send
                # a second turn/start or replace the objective or the counters.
                self._admit({"method": "thread/goal/set"}, job)
                if self._goal(thread) != goal or not self._still_current(job):
                    return
                # The child can announce *and finish* its native turn before
                # replying. Give that attempt its own identity in the queue.
                self.goal_starts[thread] = (replace(job, native=True), time.monotonic() + 30)
                try:
                    result = self._private_rpc("thread/goal/set", {
                        "threadId": thread, "status": "active", "origin": "automatic",
                    })
                    if (result.get("goal") or {}).get("status") != "active":
                        raise router.RoutingError("Goal resume declined")
                except Exception:
                    self.goal_starts.pop(thread, None)
                    raise
                return
            if job.native:
                return
        message = job.request if job.rejected else job.continuation("retry-" + uuid.uuid4().hex)
        if not message or thread not in self.waiting:
            return
        self._admit(message, job)
        req = message["id"]
        if not self._still_current(job):
            self.starting.pop(req, None)
            self._release(self.pending.pop(req)[1])
            return
        if not job.rejected:
            self.internal.add(req)
        self._send(_encode(message))

    def recover_idle(self) -> None:
        """Run only between complete JSONL batches. A private RPC can read more events."""
        if self.closed:
            return
        for thread, (_, deadline) in list(self.goal_starts.items()):
            if time.monotonic() >= deadline:
                self.goal_starts.pop(thread)
        for thread, record in list(self.handoffs.items()):
            self.handoffs.pop(thread, None)
            try:
                last = self._latest(thread)
                if last:
                    job = handoff_attempt(thread, record, last, self._goal(thread))
                    if job:
                        self.waiting.setdefault(thread, job)
            except (router.RoutingError, OSError, ValueError, TypeError):
                print("[codex-router] Unable to verify previous turn", file=sys.stderr)
        for thread, job in list(self.waiting.items()):
            if self.waiting.get(thread) is not job or job.recheck > time.monotonic():
                continue
            if self.turns or self.pending or self.goal_starts:
                # Do not log another conversation out while it is working.
                if job.wait_for_idle or self.alias in job.tried or not self.login_digest:
                    continue
            try:
                job.wait_for_idle = False
                job.recheck = 0
                self._recover(job)
            except _WaitForIdle:
                # Preserve the pending response without polling during a long turn.
                job.wait_for_idle = True
            except (router.RoutingError, ValueError, OSError, TypeError, KeyError):
                print("[codex-router] Quota recovery stopped. No verified retry.", file=sys.stderr)
                if job.rejected:
                    self._reply(job.rejected)
            finally:
                if self.waiting.get(thread) is job and not job.recheck and not job.wait_for_idle:
                    self.waiting.pop(thread)

    def _accepted(self, thread: str, turn: str) -> None:
        if not (thread and turn and self.alias and self.account_id and self.login_digest):
            return
        try:
            resume_policy.record(self.root, thread, self.alias, turn)
        except (OSError, ValueError, router.RoutingError):
            print("[codex-router] Could not record turn identity", file=sys.stderr)

    def _match_pending(self, thread: str, tid: str) -> Any:
        """Associate a notification with at most one outstanding request for this thread."""
        for req, announced in self.announced.items():
            if announced == tid:
                return req
        for req, (owner, _) in self.pending.items():
            if thread and owner == thread and req not in self.announced:
                self.announced[req] = tid
                return req
        return None

    def server(self, raw: bytes) -> None:
        try:
            msg = json.loads(raw)
        except ValueError:
            return self._reply(raw)
        if not isinstance(msg, dict):
            return self._reply(raw)
        req = msg.get("id")
        method = msg.get("method")
        if self.private_id is not None and req == self.private_id and not method:
            self.private_result = None if msg.get("error") else msg.get("result")
            self.private_id = None
            return
        if method == "account/chatgptAuthTokens/refresh" and req is not None:
            return self._refresh(msg)
        if method == "account/updated" and (msg.get("params") or {}).get("authMode") != "chatgptAuthTokens":
            self.login_digest = b""
        params = msg.get("params") or {}
        thread = params.get("threadId")
        event_turn = params.get("turn") or {}
        tid = event_turn.get("id") or params.get("turnId")
        if not method and req in self.resuming:
            resumed = self.resuming.pop(req)
            result = (msg.get("result") or {}).get("thread") or {}
            if result.get("id") == resumed:
                try:
                    record = take_handoff(self.root, resumed)
                    if record:
                        self.handoffs[resumed] = record
                except (OSError, ValueError, TypeError):
                    print("[codex-router] Could not claim previous turn", file=sys.stderr)
        if not method and req in self.pending:
            thread, rid = self.pending.pop(req)
            job = self.starting.pop(req, None)
            internal = req in self.internal
            self.internal.discard(req)
            result = msg.get("result") or {}
            turn = result.get("turn") or {}
            announced = self.announced.pop(req, None)
            thread = result.get("reviewThreadId") or thread
            tid = turn.get("id") or result.get("turnId") or announced or thread
            suppress = internal
            if msg.get("error"):
                if job and self._failed(job, msg["error"]):
                    if not internal and job.request:
                        job.rejected = raw
                        suppress = True
                self._release(rid)
            else:
                if turn.get("id") and not announced and tid not in self.running and tid not in self.early_completions:
                    self._accepted(thread, tid)
                if job:
                    job.accept()
                if turn.get("status") in ("completed", "failed", "interrupted") or tid in self.early_completions:
                    if turn.get("status") == "failed" and tid not in self.early_completions:
                        self._failed(job, turn.get("error"), tid)
                    if announced == tid:
                        self.running.pop(tid, None)
                        self.failures.pop(tid, None)
                    self._release(rid)
                elif not tid or tid in self.turns:
                    # A detached review can announce on a different thread
                    # first. Never overwrite the reservation already there.
                    self._release(rid)
                else:
                    self.turns[tid] = rid
                    if job:
                        self.running[tid] = job
            if not self.pending:
                self.early_completions.clear()
            if suppress:
                return
        if method == "turn/started" and self.alias and tid and thread:
            if (tid not in self.turns and tid not in self.running
                    and tid not in self.announced.values() and tid not in self.early_completions):
                self.completed_events.pop((thread, tid), None)
                self._accepted(thread, tid)
                if thread in self.turns:
                    # An earlier acknowledgement supplied only the thread.
                    # Move its reservation when the actual turn ID arrives.
                    self.turns[tid] = self.turns.pop(thread)
                    job = self.running.pop(thread, None)
                elif (request := self._match_pending(thread, tid)) is not None:
                    job = self.starting.get(request)
                else:
                    # A server-initiated Goal turn has no corresponding client RPC.
                    job, _ = self.goal_starts.pop(thread, (Attempt(thread, native=True), 0))
                    self._cancel_retry(thread, cancel_running=False)
                    child = thread in getattr(getattr(self, "mux", None), "parents", {})
                    self.turns[tid] = router.reserve_for_alias(
                        self.root, alias=self.alias, isolated=self.fixed_alias is not None,
                        kind="desktop_child" if child else "desktop_turn",
                        job_size=DESKTOP_CHILD_SIZE if child else DESKTOP_TURN_SIZE)
                if job:
                    job.accept()
                    self.running[tid] = job
        if method == "error" and tid and params.get("willRetry") is False:
            if tid in self.running and is_quota_exhausted(params.get("error")):
                self.failures[tid] = params["error"]
        if method == "turn/completed" and tid:
            # A late duplicate may arrive while the next request on the same
            # thread still lacks a turn ID. It must not claim that request.
            key = (thread, tid)
            if key in self.completed_events:
                return self._reply(raw)
            self.completed_events[key] = None
            if len(self.completed_events) > 256:
                self.completed_events.pop(next(iter(self.completed_events)))
            job = self.running.pop(tid, None)
            error = self.failures.pop(tid, None)
            rid = self.turns.pop(tid, None)
            if not rid and thread in self.turns:
                rid = self.turns.pop(thread)
                job = job or self.running.pop(thread, None)
            if self.pending:
                self.early_completions.add(tid)
                if not rid and not job:
                    job = self.starting.get(self._match_pending(thread, tid))
                    if job:
                        job.accept()
            if event_turn.get("status") == "failed" and job and job.thread == thread:
                self._failed(job, event_turn.get("error") or error, tid)
            self._release(rid)
        self._reply(raw)

    def read_server(self) -> None:
        for raw in _read_lines(self.child_out.fileno(), self.server_buf):
            self.server(raw)


def relay_stdio(proc: subprocess.Popen, root: Path) -> None:
    """Multiplex JSONL frames, including frames larger than a pipe buffer."""
    from codex_desktop_mux import DesktopMux

    DesktopMux(proc, root, sys.stdin.buffer, sys.stdout.buffer).run()
