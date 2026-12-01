"""Unit tests for mcp-servers/web-md-relay/subagent_watchdog.py."""
from __future__ import annotations

import datetime as dt
import json
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
RELAY_DIR = REPO_ROOT / "mcp-servers" / "web-md-relay"
sys.path.insert(0, str(RELAY_DIR))

import subagent_watchdog as wd  # noqa: E402


def _iso(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_conv(brain: Path, cid: str, steps: list[dict]) -> Path:
    tfile = brain / cid / ".system_generated" / "logs" / "transcript.jsonl"
    tfile.parent.mkdir(parents=True, exist_ok=True)
    tfile.write_text("\n".join(json.dumps(s) for s in steps) + "\n", encoding="utf-8")
    return brain / cid


def test_watchdog_classifies_hung_error_stall_waiting_and_claude_violation(tmp_path: Path) -> None:
    now = time.time()

    # 1. Hung shell command running for 14 minutes -> HUNG_TASK
    _write_conv(tmp_path, "conv-hung", [
        {"type": "PLANNER_RESPONSE", "status": "DONE", "created_at": _iso(now - 900), "model": "gemini-4-carbon-high",
         "tool_calls": [{"name": "run_command", "args": {}}]},
        {"type": "GENERIC", "status": "RUNNING", "created_at": _iso(now - 840),
         "content": "Tool is running as a background task Task Description: python run_u3.py"},
    ])

    # 2. Worker hit 429 error on Claude Opus -> ERROR_OR_429 + CLAUDE_MODEL_VIOLATION
    _write_conv(tmp_path, "conv-claude-429", [
        {"type": "PLANNER_RESPONSE", "status": "DONE", "created_at": _iso(now - 200), "model": "claude-opus-5-5-high",
         "tool_calls": [{"name": "read_file", "args": {}}]},
        {"type": "GENERIC", "status": "ERROR", "created_at": _iso(now - 180),
         "content": "HTTP 429 rate limit exceeded"},
    ])

    # 3. Worker cleanly parked in swarm_wait for 40 minutes -> WAITING_ON_BOARD (NO false alarm!)
    _write_conv(tmp_path, "conv-waiting", [
        {"type": "PLANNER_RESPONSE", "status": "DONE", "created_at": _iso(now - 2400), "model": "gemini-4-carbon-high",
         "tool_calls": [{"name": "post_message", "args": {}}, {"name": "swarm_wait", "args": {}}]},
        {"type": "GENERIC", "status": "DONE", "created_at": _iso(now - 2399),
         "content": "Waiting for a message that @mentions you"},
    ])

    # 4. Mid-work silent stall for 12 minutes (not waiting on board, not clean reply) -> SILENT_STALL
    _write_conv(tmp_path, "conv-stall", [
        {"type": "PLANNER_RESPONSE", "status": "DONE", "created_at": _iso(now - 740), "model": "gemini-4-carbon-high",
         "tool_calls": [{"name": "read_file", "args": {}}]},
        {"type": "GENERIC", "status": "DONE", "created_at": _iso(now - 720),
         "content": "Showing lines 1-50"},
    ])

    # 5. Healthy active worker (30s ago) with watchdog Timer running (Timer must NOT trigger HUNG_TASK!)
    _write_conv(tmp_path, "conv-healthy", [
        {"type": "PLANNER_RESPONSE", "status": "DONE", "created_at": _iso(now - 35), "model": "gemini-4-neon-xhigh",
         "tool_calls": [{"name": "schedule", "args": {"DurationSeconds": 300}}]},
        {"type": "GENERIC", "status": "RUNNING", "created_at": _iso(now - 30),
         "content": "Tool is running as a background task Task Description: Timer: 5m, Prompt: watchdog"},
    ])

    res = wd.scan_brain(tmp_path, now=now, stale_min=5.0, stall_min=10.0)
    assert res["ok"] is True
    assert res["scanned"] == 5
    by_id = {x["conv_id"]: x for x in res["items"]}

    assert by_id["conv-hung"]["verdict"] == "HUNG_TASK"
    assert len(by_id["conv-hung"]["open_running_tasks"]) == 1

    assert by_id["conv-claude-429"]["verdict"] == "ERROR_OR_429"
    assert "CLAUDE_MODEL_VIOLATION" in by_id["conv-claude-429"]["flags"]

    assert by_id["conv-waiting"]["verdict"] == "WAITING_ON_BOARD"
    assert by_id["conv-stall"]["verdict"] == "SILENT_STALL"
    assert by_id["conv-healthy"]["verdict"] == "ACTIVE_HEALTHY"
    assert by_id["conv-healthy"]["open_running_tasks"] == []

    alert_ids = {x["conv_id"] for x in res["alerts"]}
    assert alert_ids == {"conv-hung", "conv-claude-429", "conv-stall"}
