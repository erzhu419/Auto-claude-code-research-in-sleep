#!/usr/bin/env python3
"""Read-only Antigravity subagent / swarm worker health inspector.

Reads the documented transcript files under:
  <appDataDir>/brain/<conversation-id>/.system_generated/logs/transcript.jsonl

Detects within seconds during a coordinator's 5-minute watchdog tick:
  - HUNG_TASK: active `GENERIC/RUNNING` background command running past threshold
  - ERROR_OR_429: recent `ERROR` status, HTTP 429, or rate-limit/quota failure
  - SILENT_STALL: mid-work silence (>stale_min / >stall_min) while NOT parked in `swarm_wait`
  - CLAUDE_MODEL_VIOLATION: worker running on a Claude/Anthropic model (disallowed in Gemini-only swarms)
  - WAITING_ON_BOARD / IDLE_DONE: cleanly parked (no false alarm)
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ERROR_PATTERNS = re.compile(
    r"(?:\b429\b|rate[\s_-]?limit|quota[\s_-]?exceeded|resource[\s_-]?exhausted|timed\s+out|encountered error in (?:step|tool) execution)",
    re.IGNORECASE,
)


def _has_transcripts(brain_dir: Path) -> bool:
    if not brain_dir.is_dir():
        return False
    try:
        for child in brain_dir.iterdir():
            if child.is_dir() and (child / ".system_generated" / "logs" / "transcript.jsonl").is_file():
                return True
    except OSError:
        return False
    return False


def default_brain_dir() -> Path:
    env_dir = os.environ.get("ANTIGRAVITY_BRAIN_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    candidates: List[Path] = [
        Path.home() / ".gemini" / "antigravity" / "brain",
    ]
    # Under WSL2, Antigravity runs on Windows so live transcripts live under /mnt/c/Users/<user>/.gemini/antigravity/brain
    mnt_users = Path("/mnt/c/Users")
    if mnt_users.is_dir():
        try:
            for udir in sorted(mnt_users.iterdir()):
                cand = udir / ".gemini" / "antigravity" / "brain"
                if cand not in candidates:
                    candidates.append(cand)
        except OSError:
            pass
    win_default = Path(r"C:\Users\erzhu\.gemini\antigravity\brain")
    if win_default not in candidates:
        candidates.append(win_default)

    for cand in candidates:
        if _has_transcripts(cand):
            return cand
    for cand in candidates:
        if cand.is_dir():
            return cand
    return candidates[0]


def _parse_iso_ts(raw: Any) -> Optional[float]:
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        return dt.datetime.fromisoformat(s).timestamp()
    except ValueError:
        return None


def _tail_lines(path: Path, max_lines: int = 80, max_bytes: int = 262_144) -> List[str]:
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
                raw = fh.read()
                nl = raw.find(b"\n")
                if nl >= 0:
                    raw = raw[nl + 1 :]
            else:
                raw = fh.read()
        lines = raw.decode("utf-8", errors="replace").splitlines()
        return lines[-max_lines:]
    except OSError:
        return []


def inspect_conversation(
    conv_dir: Path,
    *,
    now: Optional[float] = None,
    stale_min: float = 5.0,
    stall_min: float = 10.0,
) -> Optional[Dict[str, Any]]:
    tfile = conv_dir / ".system_generated" / "logs" / "transcript.jsonl"
    if not tfile.is_file():
        return None
    t_now = time.time() if now is None else float(now)
    try:
        file_mtime = tfile.stat().st_mtime
    except OSError:
        return None

    tail = _tail_lines(tfile, max_lines=80)
    records: List[Dict[str, Any]] = []
    for ln in tail:
        ln = ln.strip()
        if not ln:
            continue
        try:
            obj = json.loads(ln)
        except ValueError:
            continue
        if isinstance(obj, dict):
            records.append(obj)
    if not records:
        return None

    last = records[-1]
    last_ts = _parse_iso_ts(last.get("created_at")) or file_mtime
    age_sec = max(0.0, t_now - last_ts)

    last_model = ""
    last_planner_tools: List[str] = []
    last_planner_has_text = False
    is_swarm_conv = False
    open_running_tasks: List[Dict[str, Any]] = []
    recent_errors: List[str] = []

    for rec in records:
        if rec.get("model"):
            last_model = str(rec["model"])
        tcs = rec.get("tool_calls") or []
        if isinstance(tcs, list) and tcs:
            names = [str(tc.get("name") or "") for tc in tcs if isinstance(tc, dict)]
            if any(n in ("swarm", "swarm_wait", "read_board", "post_message") for n in names):
                is_swarm_conv = True
            if rec.get("type") == "PLANNER_RESPONSE":
                last_planner_tools = names
                last_planner_has_text = bool(str(rec.get("content") or "").strip())
        elif rec.get("type") == "PLANNER_RESPONSE":
            last_planner_tools = []
            last_planner_has_text = bool(str(rec.get("content") or "").strip())

    # Inspect tail window (last 6 records) for live RUNNING tasks or unrecovered errors/429s
    tail_window = records[-6:]
    for rec in tail_window:
        tp = str(rec.get("type") or "")
        st = str(rec.get("status") or "")
        content = str(rec.get("content") or "")
        rec_ts = _parse_iso_ts(rec.get("created_at")) or last_ts
        rec_age = max(0.0, t_now - rec_ts)
        if tp == "GENERIC" and st == "RUNNING":
            # Exclude pure timer tasks (`Timer: 5m, ...`) — those are watchdogs, not hung commands!
            if "Task Description: Timer:" not in content:
                open_running_tasks.append({
                    "step_index": rec.get("step_index"),
                    "age_sec": round(rec_age, 1),
                    "preview": content.replace("\n", " ")[:140],
                })
        if st == "ERROR":
            recent_errors.append(f"{tp}/ERROR: {content.replace(chr(10), ' ')[:140]}")
        elif tp in ("GENERIC", "SYSTEM_MESSAGE", "ERROR") and ERROR_PATTERNS.search(content):
            # Only flag actual error/429 outputs, not prose replies discussing 429
            if "429" in content or "rate limit" in content.lower() or "quota" in content.lower() or "timed out" in content.lower():
                recent_errors.append(f"{tp}/{st}: {content.replace(chr(10), ' ')[:140]}")

    last_type = str(last.get("type") or "")
    last_status = str(last.get("status") or "")
    last_content = str(last.get("content") or "")

    # Determine whether conversation is cleanly parked vs mid-execution
    waiting_on_board = (
        "swarm_wait" in last_planner_tools
        or "Waiting for a message" in last_content
    )
    clean_turn_end = (
        last_type == "PLANNER_RESPONSE"
        and last_status == "DONE"
        and not last_planner_tools
        and last_planner_has_text
    )

    flags: List[str] = []
    if last_model and any(tok in last_model.lower() for tok in ("claude", "anthropic")):
        flags.append("CLAUDE_MODEL_VIOLATION")

    # Classify verdict cleanly with zero false alarms on parked/completed workers
    stale_sec = max(60.0, float(stale_min) * 60.0)
    stall_sec = max(stale_sec, float(stall_min) * 60.0)

    longest_running_sec = max((t["age_sec"] for t in open_running_tasks), default=0.0)

    if last_status == "ERROR" or (recent_errors and not clean_turn_end and not waiting_on_board):
        verdict = "ERROR_OR_429"
    elif open_running_tasks and longest_running_sec >= stall_sec:
        verdict = "HUNG_TASK"
    elif open_running_tasks and longest_running_sec >= stale_sec:
        verdict = "LONG_RUNNING_WARN"
    elif waiting_on_board:
        verdict = "WAITING_ON_BOARD"
    elif clean_turn_end:
        verdict = "IDLE_DONE"
    elif age_sec >= stall_sec:
        verdict = "SILENT_STALL"
    elif age_sec >= stale_sec:
        verdict = "STALE_WARN"
    else:
        verdict = "ACTIVE_HEALTHY"

    return {
        "conv_id": conv_dir.name,
        "model": last_model or "unknown",
        "is_swarm": is_swarm_conv,
        "verdict": verdict,
        "flags": flags,
        "age_sec": round(age_sec, 1),
        "last_type": last_type,
        "last_status": last_status,
        "last_tools": last_planner_tools,
        "open_running_tasks": open_running_tasks,
        "recent_errors": recent_errors[-3:],
    }


def scan_brain(
    brain_dir: Optional[Path] = None,
    *,
    conv_ids: Optional[Sequence[str]] = None,
    window_hours: float = 4.0,
    stale_min: float = 5.0,
    stall_min: float = 10.0,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    root = brain_dir or default_brain_dir()
    t_now = time.time() if now is None else float(now)
    if not root.is_dir():
        return {"ok": False, "brain_dir": str(root), "error": "brain directory not found", "items": []}

    targets: List[Path] = []
    if conv_ids:
        for cid in conv_ids:
            targets.append(root / cid)
    else:
        cutoff = t_now - float(window_hours) * 3600.0
        for child in root.iterdir():
            if not child.is_dir():
                continue
            tf = child / ".system_generated" / "logs" / "transcript.jsonl"
            try:
                if tf.is_file() and tf.stat().st_mtime >= cutoff:
                    targets.append(child)
            except OSError:
                continue

    items: List[Dict[str, Any]] = []
    for cdir in targets:
        info = inspect_conversation(cdir, now=t_now, stale_min=stale_min, stall_min=stall_min)
        if info is not None:
            items.append(info)

    severity_rank = {
        "ERROR_OR_429": 0,
        "HUNG_TASK": 1,
        "SILENT_STALL": 2,
        "LONG_RUNNING_WARN": 3,
        "STALE_WARN": 4,
        "ACTIVE_HEALTHY": 5,
        "WAITING_ON_BOARD": 6,
        "IDLE_DONE": 7,
    }
    items.sort(key=lambda x: (0 if x["flags"] else 1, severity_rank.get(x["verdict"], 9), x["age_sec"]))
    alerts = [
        x for x in items
        if x["verdict"] in ("ERROR_OR_429", "HUNG_TASK", "SILENT_STALL", "LONG_RUNNING_WARN", "STALE_WARN")
        or x["flags"]
    ]
    return {
        "ok": True,
        "brain_dir": str(root),
        "scanned": len(items),
        "alerts_count": len(alerts),
        "alerts": alerts,
        "items": items,
    }


def _fmt_age(sec: float) -> str:
    if sec < 60:
        return f"{int(sec)}s"
    if sec < 3600:
        return f"{sec / 60:.1f}m"
    return f"{sec / 3600:.1f}h"


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only Antigravity subagent/swarm stall & error watchdog")
    parser.add_argument("--brain-dir", default=None, help="Override Antigravity brain directory")
    parser.add_argument("--conv", action="append", default=None, help="Inspect specific conversation ID(s)")
    parser.add_argument("--window-hours", type=float, default=4.0, help="Lookback window for active conversations (default 4h)")
    parser.add_argument("--stale-min", type=float, default=5.0, help="Warn threshold in minutes (default 5)")
    parser.add_argument("--stall-min", type=float, default=10.0, help="Stall/hung threshold in minutes (default 10)")
    parser.add_argument("--alerts-only", action="store_true", help="Print only alerted conversations")
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)

    res = scan_brain(
        Path(args.brain_dir) if args.brain_dir else None,
        conv_ids=args.conv,
        window_hours=args.window_hours,
        stale_min=args.stale_min,
        stall_min=args.stall_min,
    )
    if args.as_json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("ok") else 1

    if not res.get("ok"):
        print(f"ERROR: {res.get('error')} ({res.get('brain_dir')})", file=sys.stderr)
        return 1

    rows = res["alerts"] if args.alerts_only else res["items"]
    print(f"Subagent Watchdog ({res['brain_dir']}) | scanned={res['scanned']} alerts={res['alerts_count']}")
    print("-" * 108)
    print(f"{'ConvID':<36} {'Verdict':<18} {'Age':>6} {'Model':<24} {'Flags / Detail'}")
    print("-" * 108)
    for item in rows:
        extra_parts: List[str] = list(item["flags"])
        if item["open_running_tasks"]:
            t0 = item["open_running_tasks"][0]
            extra_parts.append(f"running({len(item['open_running_tasks'])}, {_fmt_age(t0['age_sec'])})")
        if item["recent_errors"]:
            extra_parts.append(item["recent_errors"][-1][:48])
        print(
            f"{item['conv_id']:<36} {item['verdict']:<18} {_fmt_age(item['age_sec']):>6} "
            f"{item['model'][:24]:<24} {' | '.join(extra_parts)}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
