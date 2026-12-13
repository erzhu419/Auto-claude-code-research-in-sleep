"""Durable, lane-local Codex review decisions. A candidate is not permission to publish."""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
import re
import uuid

import client_lib
import daemon
import review_publish


KINDS = ("auto", "result", "design", "milestone", "recheck", "minor")
MAX_GAP = 3
JOB = re.compile(r"[a-f0-9]{16}")
MODEL = "6.3 Astra Pro"


def enabled(st):
    steps = st.get("steps") or {}
    key = "web_audit" if st["loop_type"] == "code" else "web_review"
    step = steps.get(key, {})
    return (step.get("enabled") is True and step.get("relay_mode", "auto_relay") == "auto_relay"
            and (steps.get("handoff_and_push") or {}).get("auto_push") is not False)


def needs_fix(row):
    # Earlier controllers wrote "reviewed" on both accept and fix.
    return row["status"] == "needs_fix" or (
        row["status"] == "reviewed" and (row.get("decision") or {}).get("outcome") == "fix")


def unresolved(st):
    return any(needs_fix(row) or row["status"] == "pending"
               or (row["status"] == "due" and enabled(st))
               for row in st.get("codex_reviews", []))


def _manual_pass(st, rec):
    passing = {str(v).lower() for v in (st.get("termination") or {}).get("stop_on_verdicts", [])}
    return str(rec.get("tier2_verdict") or "").strip().lower() in passing | {"pass", "approved"}


def route(st, rec, kind, stats):
    """Persist each completed decision once, including offline work. Never send raw ledger text."""
    if kind not in KINDS:
        raise ValueError("Unknown review kind")
    rec["review_kind"] = kind
    if _manual_pass(st, rec) and kind == "auto":
        # Existing manual review. Never use it to clear unrelated older decisions.
        return
    prev = max([0, *(r["round"] for r in st.get("codex_reviews", [])),
                *(r["round"] for r in st["rounds"] if _manual_pass(st, r))])
    lines = stats.get("changed_code_lines", 0)
    if rec.get("strategic_fork") or rec.get("new_direction_proposed") or rec.get("goal_achieved"):
        reason = "milestone"
    elif lines >= 300 or (lines >= 150 and stats.get("core_or_runner_touched")):
        reason = "major-build"
    elif kind not in ("auto", "minor"):
        reason = kind
    elif (rec.get("codex_plan") or {}).get("decision") == "pivot":
        reason = "direction-change"
    elif rec.get("tier2_verdict") and not _manual_pass(st, rec):
        reason = "recheck"
    elif re.search(r"result|finding|experiment|screen|pilot|strategic|hold_|theory|milestone|benchmark|实验|结果|理论|对照",
                   rec["verdict"], re.I) or re.search(
            r"\b(?:negative result|pilot results?|benchmark|ablation|theorem|counterexample|empirical finding)s?\b"
            r"|实验结果|消融|对照组|对照实验|反例|定理|负结果|理论结论|基准测试",
            rec.get("summary", ""), re.I):
        reason = "result"
    elif kind == "minor" and lines < 150 and not stats.get("core_or_runner_touched") and rec.get("tests_verified") and not stats.get("unavailable"):
        return
    elif stats.get("unavailable"):
        reason = "inspect-build"
    elif rec["round"] - prev >= MAX_GAP:
        reason = "checkpoint"
    else:
        return
    enqueue(st, rec["round"], reason)


def enqueue(st, number, reason):
    if type(number) is not int or not 1 <= number <= len(st["rounds"]):
        raise ValueError("Review must cover a recorded round")
    rows = st.setdefault("codex_reviews", [])
    if not any(r["round"] == number for r in rows):
        rows.append({"round": number, "reason": reason, "status": "due"})


def _scope(packet):
    scope = packet.get("scope")
    if packet.get("authorized") is not True or not isinstance(scope, str) or not 0 < len(scope.strip()) <= 600:
        raise ValueError("Document the user's actual authorization and scope")
    return scope.strip()


def update_policy(st, packet):
    """Correct configuration only. Do not resume a hold, change any budget or publish."""
    scope = _scope(packet)
    if st["status"] not in ("active", "running") or "codex_hold" in st or "codex_pause_review" in st:
        raise ValueError("Cannot change the review policy at a campaign boundary")
    steps = st["steps"]
    key = "web_audit" if st["loop_type"] == "code" else "web_review"
    step = steps[key]
    changes = {k: packet[k] for k in ("web", "auto_push") if k in packet}
    if not changes or any(type(flag) is not bool for flag in changes.values()):
        raise ValueError("Supply explicit web and/or auto_push booleans")
    prior = {"web": step.get("enabled"), "auto_push": (steps.get("handoff_and_push") or {}).get("auto_push")}
    if all(prior[k] == v for k, v in changes.items()):
        return
    if "web" in changes:
        step["enabled"] = changes["web"]
    if "auto_push" in changes:
        steps.setdefault("handoff_and_push", {})["auto_push"] = changes["auto_push"]
    st.setdefault("review_policy_history", []).append(
        {"scope": scope, "prior": prior, "changes": changes, "at_round": st["current_round"]})


def disposition(root, st, packet):
    """Account for one fully covered candidate without inventing a new Web pass."""
    scope = _scope(packet)
    number = packet.get("round")
    row = next((r for r in st.get("codex_reviews", []) if r["round"] == number), None)
    if type(number) is not int or not row or row["status"] != "due":
        raise ValueError("Only an outstanding candidate may be dispositioned")
    decision = packet.get("decision")
    evidence = Path(packet.get("evidence") or "")
    if not evidence.is_file() or root not in evidence.parents or evidence.resolve() != evidence or not evidence.stat().st_size:
        raise ValueError("Supply a local, nonempty evidence file in the worktree")
    record = {"outcome": decision, "summary": scope, "evidence": str(evidence),
              "sha256": hashlib.sha256(evidence.read_bytes()).hexdigest(), "resolved_ns": time.time_ns()}
    if decision == "local":
        if enabled(st):
            raise ValueError("Local-only accounting requires a local-only campaign")
    elif decision == "superseded":
        replacement = next((r for r in st["codex_reviews"] if r["round"] == packet.get("covered_by")), None)
        if (not replacement or replacement["round"] <= number or replacement["status"] != "reviewed"
                or (replacement.get("decision") or {}).get("outcome") != "accept"
                or job_status(replacement)["state"] != "done"):
            raise ValueError("A later, verified and accepted covering review is required")
        record.update(covered_by=replacement["round"], job_id=replacement["job_id"])
    else:
        raise ValueError("Use local or superseded")
    row.update(status=decision, decision=record)
    row.setdefault("history", []).append(record)


def read_job(job_id):
    if not isinstance(job_id, str) or not JOB.fullmatch(job_id):
        raise ValueError("Invalid Web Relay job ID")
    path = daemon.JOBS_DIR / (job_id + ".json")
    try:
        job = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    return job if isinstance(job, dict) and job.get("job_id") == job_id else {}


def job_status(row):
    """Use the durable job receipt, not mutable tab timestamps or the daemon's short recent list."""
    job = read_job(row["job_id"])
    state = job.get("state", "unknown")
    result = {k: row[k] for k in ("job_id", "commit", "alias", "output_md")}
    result["state"] = state
    if job.get("model_downgrade_severity") == "suspected_fast_reply":
        result["timing_warning"] = "Review this response independently. Timing alone does not block other authorized questions on the same profile."
    if state == "done":
        ctx = job.get("repo_context") or {}
        md = Path(row["output_md"])
        try:
            meta = json.loads(Path(str(md) + ".meta.json").read_text(encoding="utf-8"))
            valid = (isinstance(meta, dict) and meta.get("job_id") == row["job_id"]
                     and md.is_file() and md.stat().st_size > 0 and not md.is_symlink())
            if valid:
                for key in ("target", "model_label", "select_effort", "repo_context", "repo_context_injected",
                            "output_md", "site", "kind", "response_chars", "stream_stalled", "refusal_suspected",
                            "model_downgrade_suspected", "attachment_download_failed", "response_sha256"):
                    if key in meta and meta[key] != job.get(key):
                        valid = False
                body = md.read_bytes()
                if "response_sha256" in job or "response_sha256" in meta:
                    valid &= job.get("response_sha256") == meta.get("response_sha256") == hashlib.sha256(body).hexdigest()
                elif "response_chars" in job:
                    # Legacy pinned reviews were saved without frontmatter, with a final newline.
                    reply = body.decode("utf-8")
                    valid &= len(reply.rstrip("\n")) <= job["response_chars"] <= len(reply)
        except (ValueError, TypeError, OSError):
            valid = False
        if not (valid and job.get("kind") == "send" and job.get("site") == "chatgpt"
                and (job.get("target") or {}).get("alias") == row["alias"]
                and job.get("output_md") == row["output_md"]
                and ctx.get("push_verified") and job.get("repo_context_injected")
                and ctx.get("commit") == row["commit"] and ctx.get("repo_url") == row["repo_url"]
                and ctx.get("branch") == row["branch"] and job.get("model_label") == MODEL
                and job.get("select_effort") == "max" and not job.get("model_downgrade_suspected")
                and not job.get("refusal_suspected") and not job.get("stream_stalled")
                and not job.get("attachment_download_failed")):
            result["state"] = "unverified"
    return result


def _success_after_warning():
    """Counter stale blanket deferrals without exposing another project's job or prompt."""
    try:
        alerts = json.loads(daemon.PROFILE_COOLDOWNS_FILE.read_text(encoding="utf-8"))
        since = {a["client_id"]: a["marked_at"] for a in alerts.values()
                 if a.get("site") == "chatgpt" and a.get("severity") == "suspected_fast_reply"
                 and a["expires_at"] > time.time()}
        if not since:
            return False
        paths = sorted(daemon.JOBS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for path in paths[:32]:
            if not JOB.fullmatch(path.stem):
                continue
            job = read_job(path.stem)
            client = job.get("client_id")
            if (client in since and job.get("state") == "done" and job.get("kind") == "send"
                    and job.get("site") == "chatgpt" and job.get("created_at", 0) > since[client]
                    and job.get("model_label") == MODEL and job.get("select_effort") == "max"
                    and not any(job.get(k) for k in ("model_downgrade_suspected", "refusal_suspected",
                                                    "attachment_download_failed", "stream_stalled"))):
                return True
    except (OSError, KeyError, AttributeError, TypeError, ValueError):
        pass
    return False


def status(st):
    rows = st.get("codex_reviews", [])
    due = [r["round"] for r in rows if r["status"] == "due"]
    fixes = [r for r in rows if needs_fix(r)]
    pending = {r["job_id"]: r for r in rows if r["status"] == "pending"}
    jobs = [job_status(r) for r in pending.values()]
    blockers = []
    if not enabled(st):
        blockers.append("web, auto relay or push disabled")
    if st["status"] not in ("active", "running") or "codex_hold" in st or "codex_pause_review" in st:
        blockers.append("campaign boundary")
    if ((st.get("rounds") and st["rounds"][-1].get("p0_count", 0))
            or any(i.get("severity", "P0").upper() == "P0" and i.get("status") != "resolved"
                   for i in st.get("open_issues", []))):
        blockers.append("resolve P0 first")
    states = {j["state"] for j in jobs}
    if "done" in states:
        action = "triage"
    elif states & {"error", "cancelled", "unknown", "unverified", "waiting_human"}:
        action = "reconcile"
    elif fixes and "campaign boundary" not in blockers:
        action = "fix"
    elif jobs:
        action = "wait"
    elif due or fixes:
        action = "blocked" if blockers else "submit"
    else:
        action = "none"
    next_step = {
        "none": "Classify results/design/milestones at record-round. Use --review-kind and --review-packet for authorized evidence.",
        "blocked": "Keep holds. Check actual user scope against disabled settings. Correct assistant-added restrictions via review-policy only within that scope. Use review-disposition for documented local or superseded coverage.",
        "submit": "Submit the authorized, scoped evidence now. In plan-round include review_packet with loop_id, rounds, authorized=true, alias, repo_dir, branch, commit, question and files, or use review-submit with that JSON. Read the installed skill for the packet contract.",
        "wait": "Do not resend. Submit independent due groups on distinct aliases if authorized. Poll the saved job ID before any dependent decision.",
        "fix": "Verify and repair outstanding findings locally within scope. Include recheck_of=<original job ID> and the covered rounds in a fresh authorized packet on the corrected commit. Preserve other due groups and job IDs.",
        "triage": "Read the reply, verify its findings and use review-resolve with loop_id, job_id, decision=accept|fix, summary.",
        "reconcile": "Reconcile by job ID, never blindly resubmit. After verified failure use review-resolve with decision=retry.",
    }
    if due and (st.get("codex_hold") or {}).get("pause_review", {}).get("gate") == "dependency":
        next_step[action] += (" For an agent pause solely due to reviewer availability, recheck the original user "
                              "scope and live configured alias. Use review-submit with recover_dependency for "
                              "already authorized due work only. Preserve the pause and all experiment gates.")
    if (due or fixes) and _success_after_warning():
        next_step[action] += (" A profile with a suspected fast reply subsequently completed a 6.3 Astra Pro "
                              "max request. Recheck current bindings before deferring. Verify each new receipt independently.")
    decisions = [r["decision"] for r in reversed(rows) if r.get("decision")]
    # A prior scope is evidence to check against the user's instructions.
    # Never use its presence as permission to dispatch a new packet.
    history = st.get("review_policy_history") or []
    scope = history[-1].get("scope") if history else None
    if scope:
        next_step[action] += (" Compare this revision against the original user-approved scope. "
                              "Reuse it where applicable. A recorded scope alone cannot grant permission.")
    return {"action": action, "due": due, "jobs": jobs, "blockers": blockers, "next": next_step[action],
            "prior_scope": scope,
            "needs_fix": [r["round"] for r in fixes],
            "accounted_locally": {str(r["round"]): r["status"] for r in rows if r["status"] in ("local", "superseded")},
            "fixes": {r["job_id"]: r["decision"] for r in fixes},
            "reasons": {str(r["round"]): r["reason"] for r in rows if r["status"] == "due"},
            "latest_decision": max(decisions, key=lambda d: d.get("resolved_ns", 0), default=None)}


def validate_packet(root, st, packet, *, final_packet=False):
    """A reviewed packet comes only from the invoking agent, never from repository discovery."""
    if packet.get("loop_id") != st["loop_id"] or not packet.get("rounds"):
        raise ValueError("Supply the matching loop_id and explicit rounds")
    numbers = packet["rounds"]
    if not isinstance(numbers, list) or any(type(n) is not int for n in numbers) or len(set(numbers)) != len(numbers):
        raise ValueError("Supply unique round numbers")
    rows = [r for r in st.get("codex_reviews", []) if r["round"] in numbers]
    if len(rows) != len(numbers):
        raise ValueError("Unknown review candidate. Check review-status.")
    if any(r["status"] in {"local", "superseded"} for r in rows):
        raise ValueError("Covered locally or superseded. No Web submission was made for these rounds.")
    identity = {key: packet.get(key) for key in ("alias", "branch", "commit", "question", "recheck_of")}
    identity.update(rounds=sorted(numbers), files=packet.get("files", []),
                    repo_dir=str(Path(packet.get("repo_dir") or root).resolve()))
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    if all(r["status"] != "due" for r in rows) and not (
            packet.get("recheck_of") and any(needs_fix(r) for r in rows)):
        if any(r.get("commit") != packet.get("commit") or r.get("alias") != packet.get("alias")
               or r.get("branch") != packet.get("branch") or r.get("packet_sha256", digest) != digest for r in rows):
            raise ValueError("Round already submitted with different review scope")
        return rows, None
    corrections = [r for r in rows if needs_fix(r)]
    if corrections or packet.get("recheck_of"):
        if not corrections or any(r["job_id"] != packet.get("recheck_of") or r["alias"] != packet.get("alias")
                                  or r["commit"] == packet.get("commit") for r in corrections):
            raise ValueError("A correction requires recheck_of, the original alias and a revised commit")
    if any(r["status"] != "due" and not needs_fix(r) for r in rows):
        raise ValueError("Overlapping review. Select only outstanding rounds.")
    # Only the inline packet from the final record can be dispatched here.
    # The actual ledger remains budget_exhausted, including across failures.
    view = status({**st, "status": "active"} if final_packet else st)
    if view["blockers"] or view["action"] not in {"submit", "wait", "fix"}:
        raise ValueError(f"Cannot submit: {view['action']} {view['blockers']}. Preserve prior jobs.")
    if packet.get("authorized") is not True:
        raise ValueError("Only a scoped, authorized packet may be published")
    scope = _scope(packet) if "scope" in packet else None
    alias = packet.get("alias")
    if not isinstance(alias, str) or not alias.strip():
        raise ValueError("Give this lane its own ChatGPT alias")
    if any(job["alias"] == alias for job in view["jobs"]):
        raise ValueError("Review already in flight on this alias. Wait for that job.")
    question = packet.get("question")
    if not isinstance(question, str) or not question.strip():
        raise ValueError("Supply the fresh, scoped review question")
    repo = Path(packet.get("repo_dir") or root).resolve()
    def url(base):
        return review_publish._github_url(review_publish._git(base, "remote", "get-url", "--all", "origin"))
    origin = url(root)
    if origin.lower() != url(repo).lower():
        raise ValueError("Review worktree belongs to a different GitHub project")
    sha = review_publish._git(repo, "rev-parse", "--verify", "HEAD")
    branch = review_publish._git(repo, "symbolic-ref", "--short", "HEAD")
    if (packet.get("commit") != sha or packet.get("branch") != branch
            or not re.fullmatch("[a-f0-9]{40}", sha)):
        raise ValueError("Packet no longer matches the reviewed commit and branch")
    files = packet.get("files", [])
    if not isinstance(files, list) or len(files) > 3:
        raise ValueError("Use up to three curated, approved files")
    paths = []
    for item in files:
        f = Path(item)
        if (not f.is_absolute() or not f.is_file() or f.resolve() != f or repo not in f.parents
                or ".git" in f.parts or f.suffix.lower() not in {".md", ".pdf", ".txt", ".csv", ".tex"}
                or "prompt_injection" in f.name or f.name.startswith("00_codex_round_")):
            raise ValueError("Use only scoped documents from the review worktree")
        paths.append(str(f))
    job_id = uuid.uuid4().hex[:16]
    batch = root / "workflow" / st["rounds"][max(numbers)-1]["batch"]
    if root / "workflow" not in batch.parents or batch.resolve() != batch or not batch.is_dir():
        raise ValueError("Unsafe review output directory")
    if repo != root:
        # A separate publication branch must not pick up the active project's
        # ledger or accidentally disambiguate a different repository.
        batch = repo / "workflow" / "web_reviews"
        if batch.resolve() != batch:
            raise ValueError("Unsafe review output directory")
    out = str(batch / f"web_review_{job_id}.md")
    step = st["steps"]["web_audit" if st["loop_type"] == "code" else "web_review"]
    attachments = batch / f"web_review_{job_id}_attachments"
    values = {"status": "pending", "job_id": job_id, "alias": alias, "commit": sha,
              "branch": branch, "repo_url": origin, "output_md": out, "packet_sha256": digest}
    for row in rows:
        if needs_fix(row):
            row["repair_source"] = {k: v for k, v in row.items() if k not in ("history", "repair_source")}
        row.update(values)
    if scope:
        st.setdefault("review_policy_history", []).append(
            {"scope": scope, "at_round": st["current_round"], "job_id": job_id,
             "branch": branch, "commit": sha, "repo_url": origin})
    return rows, {"review_id": job_id, "expected_commit": sha, "expected_branch": branch,
                  "expected_repo": origin, "repo_dir": str(repo), "alias": alias,
                  "prompt": question, "md_files": paths, "output_md": out,
                  "download_attachments": step.get("download_attachments") is True,
                  "attachments_dir": str(attachments),
                  "expected_model": MODEL, "select_effort": "max", "codex_review": True,
                  "wait_seconds": 0, "auto_failover": False}


def submit(root, st, packet, save, *, final_packet=False):
    before = {row["round"]: dict(row) for row in st.get("codex_reviews", [])}
    rows, request = validate_packet(root, st, packet, final_packet=final_packet)
    if not request:
        return {"idempotent_replay": True, "job_ids": sorted({r["job_id"] for r in rows})}
    # Persist BEFORE the request. A lost response must not cause a second push or send.
    save(root, st)
    try:
        job = client_lib.api_request("POST", "/api/pinned-review", payload=request, timeout=45)
    except RuntimeError as e:
        if str(e).startswith(("HTTP 400:", "HTTP 404:", "HTTP 503:")) and not read_job(request["review_id"]):
            # Explicit rejection before a job was enqueued. Keep the candidates due.
            for r in rows:
                original = before[r["round"]]
                r.clear()
                r.update(original)
            if (st.get("review_policy_history") or [{}])[-1].get("job_id") == request["review_id"]:
                st["review_policy_history"].pop()
            save(root, st)
        raise
    if job.get("job_id") != request["review_id"]:
        raise ValueError("Uncertain send. Reconcile the reserved job before retrying.")
    return {"job_id": job["job_id"], "output_md": request["output_md"]}


def resolve(st, job_id, decision, summary):
    rows = [r for r in st.get("codex_reviews", []) if r.get("job_id") == job_id]
    if not rows or not summary.strip() or len(summary) > 1200:
        raise ValueError("Give a known job ID and a concise local triage summary")
    if any(r["status"] != "pending" for r in rows):
        raise ValueError("Job is no longer pending")
    current = job_status(rows[0])["state"]
    if decision == "retry":
        if current not in {"cancelled", "error", "unverified", "unknown"}:
            raise ValueError("Never replay a live or successful job")
    elif current != "done":
        raise ValueError("Only verified Web receipts can be triaged")
    resolved_ns = time.time_ns()
    for row in rows:
        record = {"job_id": job_id, "outcome": decision, "summary": summary.strip(),
                  "commit": row["commit"], "resolved_ns": resolved_ns}
        row.setdefault("history", []).append(record)
        source = row.pop("repair_source", None)
        if decision == "retry" and source:
            row.update(source)
            continue
        row["decision"] = record
        row["status"] = {"retry": "due", "fix": "needs_fix", "accept": "reviewed"}[decision]
