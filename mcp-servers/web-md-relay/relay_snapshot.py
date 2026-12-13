"""Capture bounded, local observations for one research decision.

All excerpts are untrusted data. Credentials, account routing and Git diffs
do not belong in a prompt. The digest binds the full relevant ledger even
when only an excerpt is shown to the planner.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile


MAX_BYTES = 4 * 1024 * 1024
MAX_EVIDENCE = 12
MAX_EDITS = 48
TEXT = {".md", ".txt", ".tex", ".json", ".jsonl", ".csv", ".tsv", ".log"}
PRIVATE_NAME = re.compile(
    r"(?:^|[._-])(?:credentials?|password|secret[s]?|api[_-]?key|access_token|auth|"
    r"local_config|relay_config|id_rsa|id_ed25519|pem|p12|key)(?:[._-]|$)", re.I
)
PRIVATE_TEXT = re.compile(
    r"private key|bearer\s+|(?:password|passwd|token|secret|api[_-]?key|authorization)"
    r"""["']?\s*[:=]|sk-[\w-]{16,}|gh[pousr]_\w{16,}|://[^/:\s]+:[^/\s]+@""", re.I
)


def _digest(value) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _excerpt(value, limit: int) -> str:
    text = str(value or "")
    if PRIVATE_TEXT.search(text) or "\0" in text:
        return "[sensitive or binary content omitted]"
    if len(text) > limit:
        text = text[:limit // 2] + "\n[…]\n" + text[-limit // 2:]
    return text


def _local(root: Path, path: Path) -> bool:
    if not path.is_relative_to(root) or path == root:
        return False
    current = root
    for name in path.relative_to(root).parts:
        current /= name
        if (name.startswith(".") or "\0" in name or PRIVATE_NAME.search(name) or current.is_symlink()
                or name.endswith(".lock") or name == "00_round_prompt_injection.md"
                or (name.startswith("00_") and "codex" in name.lower())):
            return False
    return True


def _file(root: Path, path: Path, limit: int) -> dict:
    entry = {"path": "[excluded]", "status": "skipped", "sha256": None, "text": ""}
    if not _local(root, path):
        return entry
    entry["path"] = str(path.relative_to(root))
    try:
        meta = path.stat()
        if not stat.S_ISREG(meta.st_mode):
            return entry
        entry["bytes"] = meta.st_size
        if meta.st_size > MAX_BYTES:
            entry["mtime_ns"] = meta.st_mtime_ns
            return entry
        with path.open("rb") as fh:
            if not os.path.samestat(meta, os.fstat(fh.fileno())):
                return entry
            data = fh.read(MAX_BYTES + 1)
        if len(data) == meta.st_size:
            entry.update(status="read", sha256=hashlib.sha256(data).hexdigest())
            if limit and path.suffix.lower() in TEXT and b"\0" not in data:
                entry["text"] = _excerpt(data.decode("utf-8", errors="replace"), limit)
    except FileNotFoundError:
        entry["status"] = "missing"
    except OSError:
        entry["status"] = "unreadable"
    return entry


def _artifacts(root: Path, batch: str, known: set[str], warnings: list[str]) -> list[dict]:
    directory = root / "workflow" / batch
    if root / "workflow" not in directory.parents or not _local(root, directory):
        return []
    candidates = []
    for folder in (directory, directory / "attachments"):
        if folder.is_symlink() or not folder.is_dir():
            continue
        try:
            with os.scandir(folder) as entries:
                for n, item in enumerate(entries):
                    if n >= 256:
                        warnings.append("Batch directory scan truncated")
                        break
                    path = Path(item.path)
                    if (path.suffix.lower() in TEXT and _local(root, path)
                            and str(path.relative_to(root)) not in known and item.is_file()):
                        candidates.append((item.stat().st_mtime_ns, path))
        except OSError:
            warnings.append("Cannot fully inspect batch files")
    # Use recency to select files, then stable path ordering to avoid invalidating
    # an unchanged snapshot when an editor touches a file without changing it.
    selected = sorted(p for _, p in sorted(candidates, reverse=True)[:4])
    return [_file(root, p, 500) for p in selected]


def _git(root: Path, args: list[str]) -> bytes:
    # Disable optional index writes, filesystem monitor hooks and lazy fetches.
    command = ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", *args]
    env = dict(PATH=os.defpath, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="")
    with tempfile.TemporaryFile() as out:
        result = subprocess.run(command, cwd=root, env=env, timeout=3, stdout=out,
                                stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if result.returncode not in (0, 1):
            raise ValueError("Git metadata unavailable")
        out.seek(0)
        return out.read(1024 * 1024)


def _worktree(root: Path, warnings: list[str]) -> dict:
    result = {"head": None, "paths": [], "digest": None}
    if not (root / ".git").exists() or (root / ".git").is_symlink():
        return result
    try:
        head = _git(root, ["rev-parse", "--verify", "-q", "HEAD"])
        result["head"] = head.decode().strip() or None
        # A configured external clean filter can execute even during git status.
        if _git(root, ["config", "--name-only", "--get-regexp", r"^filter\..*\.(clean|process)$"]):
            warnings.append("Git clean filters configured. Check file edits separately.")
            return result
        raw = _git(root, ["status", "--porcelain=v2", "-z", "--no-renames", "-uall",
                          "--ignore-submodules=all", "--", ".", ":(exclude)workflow"])
        edits = []
        index = hashlib.sha256()
        if raw and not raw.endswith(b"\0"):
            warnings.append("Git paths truncated")
        for row in raw.split(b"\0")[:-1]:
            fields = row.split(b" ", {b"?": 1, b"1": 8, b"u": 10}[row[:1]])
            path = root / os.fsdecode(fields[-1])
            if not _local(root, path):
                continue
            index.update(row + b"\0")
            if len(edits) == MAX_EDITS:
                if not warnings or warnings[-1] != "Git edit previews truncated":
                    warnings.append("Git edit previews truncated")
                continue
            file = _file(root, path, 0)
            edits.append(file)
            result["paths"].append(file["path"])
        result["digest"] = _digest([result["head"], index.hexdigest(), edits])
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        warnings.append("Git status unavailable. Check file edits separately.")
    return result


def _fields(record: dict, keys: str, limit: int = 120) -> dict:
    return {k: _excerpt(v, limit) if isinstance(v, str) else v
            for k in keys.split() if isinstance((v := record.get(k)), (str, int, float))}


def _recent(record: dict) -> dict:
    row = _fields(record, "round verdict p0_count p1_count tests_verified tier1_verdict tier2_verdict "
                          "disagreement_status goal_achieved p0_escalation_stage perf_detour_stage")
    row["summary"] = _excerpt(record.get("summary"), 800)
    row["added_issues"] = [_fields(i, "id severity summary", 180)
                           for i in (record.get("added_issues") or [])[:5]]
    row["resolved_ids"] = [_excerpt(i, 80) for i in (record.get("resolved_ids") or [])[:8]]
    return row


def capture(root: Path, st: dict) -> dict:
    """Read the worktree and controller ledger without opening or advancing a round."""
    root = root.resolve()
    rounds = st.get("rounds") or []
    last = rounds[-1] if rounds else {}
    term = st.get("termination") or {}
    warnings = []
    roadmap = _file(root, root / "workflow/ROADMAP.md", 1800)
    if roadmap["status"] != "read":
        warnings.append("Roadmap " + roadmap["status"])
    evidence = []
    files = last.get("evidence_files") or []
    if len(files) > MAX_EVIDENCE:
        warnings.append("Evidence list truncated. Verify remaining files separately.")
    for item in files[:MAX_EVIDENCE]:
        if isinstance(item, str):
            item = {"path": item}
        entry = _file(root, root / item["path"], 400)
        expected = str(item.get("sha256") or "").lower()
        if not re.fullmatch("[0-9a-f]{64}", expected):
            expected = None
        entry["recorded_sha256"] = expected
        if entry["status"] == "read":
            entry["status"] = ("unverified" if not expected else
                               "verified" if entry["sha256"] == expected else "mismatch")
        if entry["status"] != "verified":
            warnings.append(f"Evidence {entry['status']} ({entry['path']})")
        evidence.append(entry)
    known = {e["path"] for e in evidence}
    batches = [last.get("batch")]
    if st.get("status") == "running":
        batches.append(st.get("active_batch"))
    artifacts = [f for batch in dict.fromkeys(batches) if batch
                 for f in _artifacts(root, batch, known, warnings)]
    issues = [i for i in st.get("open_issues") or [] if i.get("status") != "resolved"]
    if len(issues) > 12:
        warnings.append("Open issues truncated. Read the full ledger.")
    budget = _fields(term, "max_rounds remind_after_rounds pause_each_round custom_final_standard")
    budget.update(remaining=max(0, int(term.get("max_rounds") or 0) - len(rounds)),
                  rounds_since_human_ack=st.get("rounds_since_human_ack", 0))
    report = {
        **_fields(st, "loop_type loop_id state_version current_round status last_human_note"),
        "roadmap": roadmap, "recent_rounds": [_recent(r) for r in rounds[-3:]],
        "history": [{**_fields(r, "round verdict summary", 200),
                     "issue_ids": [_excerpt(i.get("id"), 80) for i in (r.get("added_issues") or [])[:5]]}
                    for r in rounds[-8:]],
        "evidence": evidence, "artifacts": artifacts,
        "issues": [_fields(i, "id severity source summary opened_round", 250) for i in issues[:12]],
        "worktree": _worktree(root, warnings), "budget": budget, "warnings": warnings,
    }
    ledger = {k: st.get(k) for k in ("rounds", "open_issues", "termination", "active_batch",
                                     "last_stop_reasons", "last_human_note", "perf_detour",
                                     "p0_escalation", "steps", "codex_plan", "codex_reassess")}
    if "codex_pause_review" in st:
        ledger["codex_pause_review"] = st["codex_pause_review"]
    report["digest"] = _digest([str(root), report, ledger])
    return report
