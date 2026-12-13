"""One desktop client, isolated stdio backends for explicitly routed threads.

Only the Desktop client and its explicitly registered campaigns can open a route. Never attach to another
connection, synthesize a user turn, copy a transcript, or retry a failed RPC
on a different backend.
"""
from __future__ import annotations

import json
import select
import subprocess
import sys
import time
import uuid
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

import codex_account_router as router
import codex_resume_policy as policy
import codex_thread_routes as routes
from codex_app_server_router import DESKTOP_TURN_SIZE, DesktopSession, _TURNS, _encode, _read_lines
from codex_campaign_wake import CampaignWake

_ROUTE = _TURNS | {"thread/resume", "resumeConversation", "thread/compact/start",
                   "thread/queue/add",
                   "thread/realtime/start", "thread/goal/set"}
_CANCEL = {"turn/interrupt", "thread/goal/clear", "thread/unsubscribe",
           "thread/archive", "thread/rollback", "thread/delete"}
_LOAD = {"thread/resume", "thread/start", "thread/fork"}
_ERRORS = (router.RoutingError, ValueError, OSError, TypeError, KeyError, EOFError)
_MOVE_TIMEOUT = 100.0


def _thread(params: dict) -> str:
    value = params.get("threadId") or params.get("conversationId") or ""
    return value.lower() if isinstance(value, str) else ""


class Backend(DesktopSession):
    def __init__(self, mux, proc, alias=None, *, strict=False):
        super().__init__(mux.root, proc.stdin, proc.stdout, mux.output, fixed_alias=alias)
        self.mux = mux
        self.proc = proc
        self.strict = strict
        self.requests = {}
        self.expired_wake_resumes = set()
        self.broken = False
        self.prefix = "desktop-rpc-" + uuid.uuid4().hex + "-"
        self.client_ready = mux.client_ready

    def approval_id(self, value):
        if self is self.mux.primary:
            return value
        return self.prefix + json.dumps(value)

    def _private_rpc(self, method, params):
        try:
            return super()._private_rpc(method, params)
        except (EOFError, OSError):
            self.broken = True
            raise

    def _send(self, raw):
        if self.broken:
            raise EOFError
        try:
            super()._send(raw)
        except OSError:
            self.broken = True
            raise

    def forward(self, msg, raw):
        if "id" in msg and msg.get("method"):
            self.requests[msg["id"]] = (msg["method"], _thread(msg.get("params") or {}))
        try:
            self.client(raw)
        except (EOFError, OSError):
            self.broken = True

    def _reply(self, raw):
        self.mux.from_backend(self, raw)

    def loaded(self, thread):
        cursor = None
        seen = set()
        while True:
            page = self._private_rpc("thread/loaded/list", {"cursor": cursor} if cursor else {})
            if not isinstance(page.get("data"), list):
                raise router.RoutingError("Cannot verify thread ownership")
            if thread in page["data"]:
                return True
            cursor = page.get("nextCursor")
            if not cursor:
                return False
            if cursor in seen:
                raise router.RoutingError("Invalid thread list cursor")
            seen.add(cursor)

    def busy(self, thread):
        return (thread in self.goal_starts or thread in self.waiting
                or any(t == thread for t, _ in self.pending.values())
                or any(j.thread == thread for j in self.running.values())
                or any(t == thread and method in _ROUTE for method, t in self.requests.values()))


@dataclass
class Transfer:
    source: Backend
    destination: Backend
    message: dict
    deadline: float
    check: float
    resume_id: str | None = None
    resumed: bool = False


class DesktopMux:
    def __init__(self, proc, root: Path, input_stream, output):
        self.root, self.input, self.output = root, input_stream, output
        self.buffer = bytearray()
        self.initialize = None
        self.primary = Backend(self, proc)
        self.workers = {}
        self.owners = {}
        self.status = {}
        self.parents = {}
        self.moves = {}
        self.resumes = {}
        self.approvals = {}
        self.wake = CampaignWake(self)

    def client_ready(self):
        return bool(self.buffer or select.select([self.input], [], [], 0)[0])

    def emit(self, msg):
        if not msg.get("method") and msg.get("id") in self.wake.pending:
            with suppress(Exception):
                self.wake.consume(msg)
            return
        self.output.write(_encode(msg))
        self.output.flush()

    def reject(self, msg, reason):
        if "id" in msg:
            self.emit({"id": msg["id"], "error": {"code": -32001, "message": "tui-top: " + reason}})

    def expire_wake_resume(self, req, tid):
        """Retire only the exact private resume, keeping its late reply private."""
        pending = self.wake.pending.get(req)
        if (not pending or pending[0] != tid or not isinstance(req, str)
                or not req.startswith("campaign-resume-")):
            return False
        matches = [srv for srv in (self.primary, *self.workers.values()) if req in srv.requests]
        if len(matches) != 1:
            return False
        srv = matches[0]
        if (srv.requests[req] != ("thread/resume", tid)
                or srv.resuming.get(req, tid) != tid or req in srv.pending):
            return False
        # A delayed reply must neither claim a recovery handoff in DesktopSession
        # nor overwrite an owner or thread status learned after the timeout.
        srv.expired_wake_resumes.add(req)
        srv.resuming.pop(req, None)
        del srv.requests[req]
        return True

    def backend(self, alias, strict):
        if not alias:
            return self.primary
        for worker in self.workers.values():
            if worker.fixed_alias == alias and worker.strict == strict and not worker.broken:
                return worker
        if not self.initialize:
            raise router.RoutingError("Desktop initialization is required")
        # Only the original Desktop executable and startup arguments. No CLI
        # resume, extra prompt, copied credentials, or alternative CODEX_HOME.
        cmd = list(self.primary.proc.args)
        cmd[1:1] = ["-c", 'cli_auth_credentials_store="ephemeral"']
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                start_new_session=True)
        worker = Backend(self, proc, alias, strict=strict)
        try:
            worker._private_rpc("initialize", self.initialize)
            worker._send(_encode({"method": "initialized"}))
            # Verify identity before even loading a thread from shared storage.
            worker._admit({"method": "thread/resume"})
        except BaseException:
            self.stop(worker)
            raise
        self.workers[proc.pid] = worker
        return worker

    def stop(self, worker):
        worker.broken = True
        with suppress(OSError):
            worker.close()
        proc = worker.proc
        for stream in (proc.stdin, proc.stdout):
            with suppress(OSError):
                stream.close()
        if proc is not self.primary.proc:
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()

    def lost(self, worker):
        # Do not reissue anything. Only a subsequent client resume can reload it.
        for key, value in list(self.workers.items()):
            if value is worker:
                del self.workers[key]
        for key, (srv, _, _) in list(self.approvals.items()):
            if srv is worker:
                del self.approvals[key]
        for key in list(self.resumes):
            if key[0] is worker:
                del self.resumes[key]
        for req in worker.requests:
            self.reject({"id": req}, "Thread backend disconnected. Check thread state before retrying.")
        for tid, move in list(self.moves.items()):
            if worker in (move.source, move.destination):
                self.reject(move.message, "Thread transfer stopped. No turn sent.")
                del self.moves[tid]
        for tid, owner in list(self.owners.items()):
            if owner is worker:
                self.drop(tid)
                self.emit({"method": "thread/closed", "params": {"threadId": tid}})
        self.stop(worker)

    def drop(self, thread):
        self.owners.pop(thread, None)
        self.status.pop(thread, None)
        self.parents.pop(thread, None)

    def remember(self, worker, info):
        thread = info.get("id")
        if not thread:
            return
        if self.owners.get(thread, worker) is not worker:
            return
        self.owners[thread] = worker
        if info.get("status"):
            self.status[thread] = info["status"]
        parent = info.get("parentThreadId") or info.get("parent_thread_id")
        source = info.get("source")
        if not parent and isinstance(source, dict):
            child = source.get("subAgent") or source.get("subagent")
            if isinstance(child, dict):
                spawn = child.get("thread_spawn") or child.get("threadSpawn")
                if isinstance(spawn, dict):
                    parent = spawn.get("parent_thread_id") or spawn.get("parentThreadId")
        if isinstance(parent, str) and parent and parent != thread:
            self.parents[thread] = parent

    def from_backend(self, worker, raw):
        msg = json.loads(raw)
        method, req = msg.get("method"), msg.get("id")
        params = msg.get("params") or {}
        tid = _thread(params)
        if not method:
            if req in worker.expired_wake_resumes:
                worker.expired_wake_resumes.remove(req)
                return
            target = self.resumes.pop((worker, req), None)
            if target:
                move = self.moves.get(target)
                info = (msg.get("result") or {}).get("thread") or {}
                if info.get("id") == target:
                    self.remember(worker, info)
                if move and move.resume_id == req:
                    if info.get("id") != target:
                        del self.moves[target]
                        self.reject(move.message, "Cannot resume the original thread. No turn sent.")
                    else:
                        move.resumed = True
                        move.check = 0
                return
            name, expected = worker.requests.pop(req, (None, None))
            result = msg.get("result")
            if isinstance(result, dict):
                if name == "initialize" and worker is self.primary and "error" not in msg:
                    # Desktop 26.1209 resolves initialization on this response.
                    # Its WSL connection does not send the optional notification.
                    self.wake.initialized()
                elif name in _LOAD:
                    info = result.get("thread") or {}
                    if name == "thread/resume" and expected and info.get("id") != expected:
                        return self.reject(msg, "Unexpected thread returned by backend.")
                    self.remember(worker, info)
                elif name == "thread/loaded/list" and not result.get("nextCursor"):
                    data = result.get("data", [])
                    data.extend(t for t, srv in self.owners.items() if srv is not self.primary and t not in data)
                elif name == "thread/list":
                    for entry in result.get("data") or []:
                        t = entry.get("id")
                        if t in self.status and self.owners.get(t) is not self.primary:
                            entry["status"] = self.status[t]
        elif req is not None:
            # Backend request numbers are local. Route even simultaneous approval
            # replies with the same original integer ID to their own connection.
            key = worker.approval_id(req)
            self.approvals[key] = (worker, req, tid)
            msg["id"] = key
        elif method == "serverRequest/resolved":
            key = worker.approval_id(params.get("requestId"))
            params["requestId"] = key
            self.approvals.pop(key, None)
        elif method == "thread/started":
            self.remember(worker, params.get("thread") or {})
        elif method == "thread/closed" and tid:
            if self.owners.get(tid, worker) is not worker:
                return
            if self.owners.get(tid) is worker:
                self.drop(tid)
            if tid in self.moves:
                self.moves[tid].check = 0
                return
        elif method == "thread/status/changed" and tid:
            if tid in self.moves and (params.get("status") or {}).get("type") == "notLoaded":
                return
            if self.owners.get(tid) is worker:
                self.status[tid] = params.get("status") or {}
        elif method in ("turn/started", "turn/completed") and tid:
            if self.owners.get(tid, worker) is not worker:
                return
            self.owners[tid] = worker
            self.status[tid] = {"type": "active" if method == "turn/started" else "idle"}
            with suppress(Exception):
                self.wake.observe(method, tid, params)
        elif worker is not self.primary and method.startswith(("account/", "accountSession/")):
            # A worker login must not change Desktop's primary account UI.
            return
        self.emit(msg)

    def idle(self, srv, tid):
        if (srv.busy(tid) or any(t == tid for _, _, t in self.approvals.values())
                or any(parent == tid and (srv.busy(child) or
                       self.status.get(child, {}).get("type") == "active")
                       for child, parent in self.parents.items())):
            return False
        info = srv._private_rpc("thread/read", {"threadId": tid, "includeTurns": False}).get("thread") or {}
        if info.get("id") != tid or (info.get("status") or {}).get("type") != "idle":
            return False
        return ((srv._goal(tid) or {}).get("status") != "active" and not srv.busy(tid)
                and not any(t == tid for _, _, t in self.approvals.values()))

    def transfer(self, tid, old, new, msg):
        # Wait asynchronously. Unsubscribe acknowledges the subscription, not
        # release of the single-writer lock. The server may keep it for 60s+.
        now = time.monotonic()
        self.moves[tid] = Transfer(old, new, msg, now + _MOVE_TIMEOUT, now + 1)
        try:
            result = old._private_rpc("thread/unsubscribe", {"threadId": tid})
            if result.get("status") not in {"unsubscribed", "notSubscribed", "notLoaded"}:
                raise router.RoutingError("Cannot release thread")
            if result["status"] == "notLoaded":
                self.moves[tid].check = 0
        except BaseException:
            self.moves.pop(tid, None)
            raise

    def _effective_pin(self, tid: str) -> str | None:
        """Per-thread pins apply only in AUTO mode; global manual_override always wins."""
        if router.get_manual_override(self.root) is not None:
            return None
        return routes.lookup(self.root, tid)

    def advance(self):
        for tid, move in list(self.moves.items()):
            now = time.monotonic()
            if move.check > now or self.client_ready():
                continue
            try:
                if now >= move.deadline:
                    raise router.RoutingError("Thread still loaded")
                dst = move.destination
                msg = move.message
                if self._effective_pin(tid) != (dst.fixed_alias if dst.strict else None):
                    raise router.RoutingError("Thread pin changed")
                if move.resume_id:
                    if not move.resumed:
                        continue
                    if self.owners.get(tid) is not dst or not self.idle(dst, tid):
                        raise router.RoutingError("Thread resumed with pending work")
                    if self.client_ready():
                        continue
                    del self.moves[tid]
                    dst.forward(msg, _encode(msg))
                    continue
                if move.source.loaded(tid):
                    move.check = now + 3
                    continue
                if (move.source.busy(tid) or any(t == tid for _, _, t in self.approvals.values())
                        or (self.owners.get(tid) not in (None, move.source))):
                    raise router.RoutingError("Concurrent thread activity")
                if self.client_ready():
                    continue
                self.drop(tid)
                if msg["method"] not in {"thread/resume", "resumeConversation"}:
                    # Resume may itself ask Desktop for settings. Keep routing
                    # client callbacks, interrupts and unrelated threads.
                    dst._admit({"method": "thread/resume"})
                    move.resume_id = "desktop-resume-" + uuid.uuid4().hex
                    self.resumes[dst, move.resume_id] = tid
                    dst._send(_encode({"method": "thread/resume", "id": move.resume_id,
                                       "params": {"threadId": tid, "excludeTurns": True}}))
                    continue
                del self.moves[tid]
                dst.forward(msg, _encode(msg))
            except _ERRORS:
                self.moves.pop(tid, None)
                self.reject(move.message, "Cannot verify thread transfer. No automatic replay.")

    def client(self, raw):
        msg = json.loads(raw)
        method, req = msg.get("method"), msg.get("id")
        if not method:
            reply = self.approvals.pop(req, None)
            if reply:
                srv, msg["id"], _ = reply
                return srv.forward(msg, _encode(msg))
            if isinstance(req, str) and req.startswith("desktop-rpc-"):
                return
            return self.primary._send(raw)
        params = msg.get("params") or {}
        tid = _thread(params)
        if method in {"thread/resume", "resumeConversation"} and (
                params.get("path") is not None or params.get("history") is not None):
            # These two fields take precedence over threadId in the protocol.
            # A routed reload must have one unambiguous thread identity.
            if not routes._UUID.fullmatch(tid) or params.get("history") is not None:
                return self.reject(msg, "Resume by original thread ID, without alternate history.")
            params.pop("path", None)
            raw = _encode(msg)
        if method == "initialize":
            self.initialize = {**params, "capabilities": {**(params.get("capabilities") or {}),
                                                          "experimentalApi": True}}
        with suppress(Exception):
            self.wake.client(method, tid, req)
        if method in {"shutdown", "account/logout", "account/login/start", "accountSession/switch"}:
            for move in self.moves.values():
                self.reject(move.message, "Transfer cancelled by client.")
            self.moves.clear()
            for worker in list(self.workers.values()):
                self.lost(worker)
        owner = self.owners.get(tid)
        if tid and tid in self.moves:
            if method in _CANCEL or method == "thread/goal/set" and params.get("status") != "active":
                move = self.moves.pop(tid)
                self.reject(move.message, "Transfer cancelled by client.")
                srv = move.destination if move.resume_id else move.source
                return srv.forward(msg, raw)
            if method in _ROUTE or method == "turn/steer":
                return self.reject(msg, "Thread transfer in progress. No duplicate sent.")
        if not tid or method not in _ROUTE or (method == "thread/goal/set" and params.get("status") in
                {"paused", "complete", "blocked", "budgetLimited", "usageLimited"}):
            return (owner or self.primary).forward(msg, raw)
        if tid in self.parents:
            return owner.forward(msg, raw)
        try:
            if tid in self.resumes.values():
                return self.reject(msg, "Waiting for an earlier resume. No duplicate sent.")
            pin = self._effective_pin(tid)
            if owner and (owner.busy(tid) or self.status.get(tid, {}).get("type") == "active"):
                if pin and pin != owner.alias and method not in {"thread/resume", "resumeConversation"}:
                    return self.reject(msg, "Account change requires an idle thread.")
                return owner.forward(msg, raw)
            prefer = None if pin else policy.preferred(self.root, tid)
            if prefer and owner and not owner.strict and owner.alias == prefer and owner.login_digest:
                return owner.forward(msg, raw)
            if not pin and not prefer and not (owner and owner.strict):
                # A shared worker cannot rotate its login under a running sibling.
                # Recheck the pool without reserving, then use the normal idle
                # transfer. The destination rechecks capacity on actual admission.
                if owner and owner.fixed_alias and (owner.turns or owner.pending or owner.goal_starts):
                    best, _, _, _ = router.pick_with_backup_auto_redeem(
                        self.root, require_free=True, job_size=DESKTOP_TURN_SIZE)
                    if not best:
                        return self.reject(msg, "No eligible account. No request sent.")
                    target = best.snapshot.alias
                    if target != owner.alias and self.idle(owner, tid):
                        dst = self.primary if self.primary.alias == target else self.backend(target, False)
                        return self.transfer(tid, owner, dst, msg)
                return (owner or self.primary).forward(msg, raw)
            if not owner:
                for srv in (self.primary, *self.workers.values()):
                    if srv.loaded(tid):
                        owner = self.owners[tid] = srv
                        break
            if owner and owner.fixed_alias == (pin or prefer) and owner.strict == bool(pin):
                return owner.forward(msg, raw)
            if owner and not self.idle(owner, tid):
                if pin:
                    return self.reject(msg, "Account change requires an idle thread and inactive Goal.")
                return owner.forward(msg, raw)
            if (prefer and owner and owner.fixed_alias and not owner.strict
                    and not (owner.turns or owner.pending or owner.goal_starts)
                    and not any(move.destination is owner for move in self.moves.values())):
                # Reuse this idle worker when the preference changes again.
                # Its admission re-evaluates the current preference before login.
                return owner.forward(msg, raw)
            selected = self.backend(pin or prefer, bool(pin))
            if owner and selected is not owner:
                return self.transfer(tid, owner, selected, msg)
            return selected.forward(msg, raw)
        except _ERRORS:
            self.reject(msg, "Thread account unavailable or ownership could not be verified. No replay.")

    def run(self):
        try:
            while True:
                if self.primary.broken:
                    return
                for worker in list(self.workers.values()):
                    if worker.broken:
                        self.lost(worker)
                servers = [self.primary, *self.workers.values()]
                timeout = 0.25 if self.moves or any(s.goal_starts or any(
                    j.recheck for j in s.waiting.values()) for s in servers) else None
                streams = [self.input, *(s.child_out for s in servers)]
                ready, _, _ = select.select(streams, [], [], self.wake.timeout(timeout))
                for srv in servers:
                    if srv.child_out in ready:
                        try:
                            srv.read_server()
                        except (EOFError, BrokenPipeError):
                            if srv is self.primary:
                                return
                            self.lost(srv)
                if self.input in ready:
                    for raw in _read_lines(self.input.fileno(), self.buffer):
                        self.client(raw)
                if not self.client_ready():
                    self.advance()
                    with suppress(Exception):
                        self.wake.tick()
                    for srv in [self.primary, *self.workers.values()]:
                        if not srv.broken and not select.select([srv.child_out], [], [], 0)[0]:
                            try:
                                srv.recover_idle()
                            except (EOFError, OSError):
                                srv.broken = True
        except (EOFError, BrokenPipeError):
            pass
        finally:
            self.wake.close()
            for worker in list(self.workers.values()):
                self.stop(worker)
            self.stop(self.primary)
