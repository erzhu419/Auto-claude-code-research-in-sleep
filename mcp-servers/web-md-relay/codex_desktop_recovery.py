"""Recovery records for the desktop stdio router. Never persist user input."""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

import codex_account_router as router
from codex_quota import is_quota_exhausted

# Keep the original turn's constraints. Do not replay tool outputs, attachments,
# client message IDs or a user instruction that may already have had effects.
_CONTEXT = {
    "model", "effort", "cwd", "approvalPolicy", "approvalsReviewer", "sandboxPolicy",
    "permissions", "serviceTier", "serviceTierForTurn", "collaborationMode", "summary",
    "outputSchema", "personality", "runtimeWorkspaceRoots", "disabledPluginIds",
    "environments", "multiAgentMode",
}
_CONTINUE = (
    "Automatic recovery after a Codex usage limit. Continue the interrupted task in this "
    "thread under the existing instructions, scope, approvals and budget. First inspect the "
    "latest results, files and running jobs. Never repeat completed actions or resubmit "
    "an existing job. If the request is already satisfied, report the verified result."
)


@dataclass
class Attempt:
    thread: str
    tried: set[str] = field(default_factory=set)
    # Only retained until turn/start is acknowledged.
    request: dict | None = None
    options: dict = field(default_factory=dict)
    failed_turn: str = ""
    rejected: bytes | None = None
    native: bool = False
    cancelled: bool = False
    recheck: float = 0
    checks: int = 0
    wait_for_idle: bool = False

    def accept(self) -> None:
        if self.request:
            params = self.request.get("params") or {}
            self.options = {k: v for k, v in params.items() if k in _CONTEXT}
            self.request = None
            self.rejected = None

    def continuation(self, request_id: str) -> dict:
        return {"id": request_id, "method": "turn/start", "params": {
            **self.options, "threadId": self.thread, "turnTrigger": "quotaRetry",
            "input": [{"type": "text", "text": _CONTINUE}],
        }}

    def defer(self) -> None:
        # A failed turn can be announced before its Goal or status is saved.
        # Bound the wait independently from the number of eligible accounts.
        self.checks += 1
        if self.checks <= 6:
            self.recheck = time.monotonic() + min(0.15 * 2 ** (self.checks - 1), 1.5)


def _record_path(root: Path) -> Path:
    return router.get_state_dir(root) / "desktop_quota_handoff.json"


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def arm_handoff(root: Path, threads: dict[str, dict], alias: str) -> None:
    """One-time opt-in for active tasks on a pre-router connection."""
    path = _record_path(root)
    with router.file_lock(path.with_suffix(".lock")):
        records = _read(path)
        for thread, state in threads.items():
            records[thread] = {"alias": alias, "turn": state["turn"], "goal": state.get("goal"),
                               "armed": int(time.time())}
        router._atomic_write_json(path, records)
        os.chmod(path, 0o600)


def take_handoff(root: Path, thread: str) -> dict | None:
    """Only a normal desktop resume can claim an opted-in thread, at most once."""
    path = _record_path(root)
    if not path.is_file():
        return None
    with router.file_lock(path.with_suffix(".lock")):
        records = _read(path)
        record = records.pop(thread, None)
        if not isinstance(record, dict):
            return None
        router._atomic_write_json(path, records)
        if time.time() - record.get("armed", 0) > 7 * 86400:
            return None
        return record


def handoff_attempt(thread: str, record: dict, last: dict, goal: dict | None) -> Attempt | None:
    """Never wake unrelated history, changed goals, or a successfully finished turn."""
    if last.get("status") != "failed" or not is_quota_exhausted(last.get("error")):
        return None
    turn_id = last.get("id")
    if not turn_id or not record.get("alias"):
        return None
    if record.get("goal") is not None:
        created = (goal or {}).get("createdAt")
        expected = record["goal"]
        if (not goal or goal.get("status") != "usageLimited" or
                created not in (expected, expected // 1000)):
            return None
    elif turn_id != record.get("turn") or goal:
        return None
    return Attempt(thread, tried={record["alias"]}, failed_turn=turn_id, native=bool(goal))
