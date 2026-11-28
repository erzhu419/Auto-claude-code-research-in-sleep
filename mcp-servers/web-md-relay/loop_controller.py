#!/usr/bin/env python3
"""Configurable 3-Tier Research Loop Controller (Code Loop & Paper Loop).

Hardened invariants (R1-03, R1-04, R1-05, R1-09, R1-11, R1-15, R1-17, R1-18):
  - Per-loop stable file lock (`.loop_state_<type>.lock`) + monotonic `state_version`
    prevents stale routing probes from reviving completed/paused/budget_exhausted loops.
  - Non-nested locking discipline: releases per-loop lock before acquiring router pool.lock.
  - Distinct non-success terminal status `budget_exhausted` at `max_rounds` (never false `completed`).
  - Ledger single-source-of-truth validation rejecting contradictory `p0_count`/`p1_count`,
    explicit `goal_achieved=True` requirement, `min_rounds_for_completion`, and idempotent
    `record-round` (identical replay succeeds; conflicting duplicate rejected).
  - Workspace-scoped authorization sync/revocation in `loop_contexts.json` on every configure,
    next-round, disable, pause, completion, or budget exhaustion.
  - Unified fail-closed `run-codex` with shared thread-event capture, pre-selection resume
    validation, quota reservation release, and process-group signal supervision.
  - Verifiable evidence ledger binding commit SHA, round ID, artifact/attachment SHA256
    hashes, and test verification status.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parent))
import codex_account_router as acct_router  # noqa: E402
import codex_routed_bin  # noqa: E402
import daemon  # noqa: E402
import workflow_init  # noqa: E402

TERMINAL_OR_PAUSED_STATUSES = {"completed", "paused", "budget_exhausted", "disabled"}

CODE_LOOP_DEFAULTS: dict[str, Any] = {
    "loop_type": "code",
    "steps": {
        "triage_and_plan": {"channel": "antigravity", "model": "Neon", "effort": "xhigh", "enabled": True},
        "implement_and_run": {"channel": "antigravity", "model": "Carbon", "effort": "high", "enabled": True},
        "codex_audit": {
            "channel": "codex",
            "model": "gpt-6.2-sol",
            "effort": "ultra",
            "sandbox": "read-only",
            "allow_scoped_numeric_write": False,
            "enabled": True,
            "account_routing": {
                "enabled": True,
                "mode": "auto",  # auto | pinned | off
                "pinned_alias": None,
                "voucher_mode": "manual_with_backup_auto_redeem",
                "backup_auto_redeem": {
                    "enabled": True,
                    "min_all_natural_reset_hours": 24.0,
                    "min_candidate_natural_reset_hours": 36.0,
                    "min_expected_demand_windows": 0.25,
                    "min_used_pct_for_redeem": 95.0,
                    "rescue_imminent_voucher_hours": 2.0,
                    "cooldown_hours": 6.0,
                },
            },
        },
        "handoff_and_push": {
            "channel": "antigravity",
            "model": "Neon",
            "effort": "xhigh",
            "auto_push": False,
            "enabled": True,
        },
        "web_audit": {
            "channel": "web_relay",
            "relay_mode": "auto_relay",
            "provider": "chatgpt_web",
            "alias": None,
            "expected_model": "6 Pro",
            "expected_effort": "max",
            "download_attachments": True,
            "auto_rollover": True,
            "enabled": True,
        },
    },
    "termination": {
        "max_rounds": 8,
        "min_rounds_for_completion": 1,
        "require_zero_p0_and_prev_resolved": True,
        "require_zero_p1": True,
        "require_no_new_direction": True,
        "require_zero_disagreement": True,
        "require_goal_achieved": True,
        "require_evidence_for_completion": False,
        "stop_on_verdicts": ["ready_for_paper", "milestone_passed", "code_stage_complete", "pass"],
        "pause_on_ping_pong": True,
        "pause_on_strategic_fork": True,
        "pause_before_large_experiment": True,
        "pause_each_round": False,
    },
    "principles": {
        "pi_final_authority": True,
        "roadmap_anchor": "workflow/ROADMAP.md",
        "note": (
            "Antigravity (Gemini) drives breakthroughs & owns final decisions; GPT (Codex Tier-1 + "
            "ChatGPT 6 Pro Tier-2) guards rigor against cheating, leakage, and shortcuts. Concrete P0 "
            "bugs/leaks/ledger mismatches MUST be fixed; overly conservative scope cuts may be overruled "
            "with written rationale. Every round cross-checks workflow/ROADMAP.md and may explicitly "
            "propose a ROADMAP_UPDATE if an initial framing proved too vague or flawed."
        ),
    },
}

PAPER_LOOP_DEFAULTS: dict[str, Any] = {
    "loop_type": "paper",
    "steps": {
        "draft_and_revise": {"channel": "antigravity", "model": "Neon", "effort": "xhigh", "enabled": True},
        "codex_audit": {
            "channel": "codex",
            "model": None,
            "effort": None,
            "sandbox": "read-only",
            "enabled": False,
        },
        "web_review": {
            "channel": "web_relay",
            "relay_mode": "auto_relay",
            "provider": "gemini_web",
            "alias": None,
            "expected_model": "Neon",
            "expected_effort": "max",
            "download_attachments": True,
            "auto_rollover": True,
            "enabled": True,
        },
        "self_polish": {
            "channel": "antigravity",
            "model": "Neon",
            "effort": "xhigh",
            "check_ai_tone": True,
            "check_symbols_and_terms": True,
            "check_references": True,
            "enabled": True,
        },
    },
    "termination": {
        "max_rounds": 8,
        "min_rounds_for_completion": 1,
        "require_zero_p0_and_prev_resolved": True,
        "require_zero_p1": False,
        "require_no_new_direction": True,
        "require_zero_disagreement": True,
        "require_goal_achieved": True,
        "require_evidence_for_completion": False,
        "stop_on_verdicts": ["accept", "minor_revision", "ready_to_submit", "paper_stage_complete"],
        "pause_on_ping_pong": True,
        "pause_on_strategic_fork": True,
        "pause_each_round": False,
    },
    "reference_anchors": [],
    "target_venue": "",
    "principles": {
        "no_codex_review": True,
        "roadmap_anchor": "workflow/ROADMAP.md",
        "preserve_human_academic_tone": True,
        "note": (
            "Never send manuscript prose/figures to Codex; interact with Gemini Web (Neon max effort) "
            "for external review. Cross-check reviewer critiques against primary local data/code so "
            "reviewer misunderstandings never erase valid results. Keep narrative cohesive and free of "
            "AI/code-agent artifacts."
        ),
    },
}


# ─── Per-Loop Locking & State Storage (R1-15) ───────────────────────────────

def state_path(root: Path, loop_type: str | None = None) -> Path:
    wf = root / "workflow"
    if loop_type in {"code", "paper"}:
        return wf / f"loop_state_{loop_type}.json"
    ptr = wf / "loop_active.json"
    if ptr.is_file():
        try:
            active_type = json.loads(ptr.read_text(encoding="utf-8")).get("active_loop_type")
            if active_type in {"code", "paper"}:
                cand = wf / f"loop_state_{active_type}.json"
                if cand.is_file():
                    return cand
        except (OSError, ValueError):
            pass
    for lt in ("code", "paper"):
        cand = wf / f"loop_state_{lt}.json"
        if cand.is_file():
            return cand
    return wf / "loop_state.json"


def _resolve_loop_type(root: Path, loop_type: str | None) -> str:
    if loop_type in {"code", "paper"}:
        return loop_type
    p = state_path(root, None)
    if p.name == "loop_state_paper.json":
        return "paper"
    return "code"


@contextlib.contextmanager
def loop_state_lock(root: Path, loop_type: str | None = None) -> Iterator[None]:
    lt = _resolve_loop_type(root, loop_type)
    lock_file = root / "workflow" / f".loop_state_{lt}.lock"
    with acct_router.file_lock(lock_file):
        yield


def load_state(root: Path, loop_type: str | None = None) -> dict[str, Any]:
    p = state_path(root, loop_type)
    if p.is_file():
        return json.loads(p.read_text(encoding="utf-8"))
    return {}


def save_state(root: Path, st: dict[str, Any]) -> Path:
    lt = st.get("loop_type") or "code"
    p = state_path(root, lt)
    p.parent.mkdir(parents=True, exist_ok=True)
    st["state_version"] = int(st.get("state_version") or 0) + 1
    st["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    daemon.atomic_write_text(p, json.dumps(st, ensure_ascii=False, indent=2) + "\n")
    daemon.atomic_write_text(
        root / "workflow" / "loop_active.json",
        json.dumps({"active_loop_type": lt, "state_file": p.name, "updated_at": st["updated_at"]}, indent=2) + "\n",
    )
    return p


def merge_codex_routing_state(
    root: Path,
    routing_result: dict[str, Any],
    *,
    expected_round: int | None = None,
) -> dict[str, Any]:
    """Merge routing metadata into latest loop_state_code.json under per-loop lock without reviving terminal states (R1-15)."""
    with loop_state_lock(root, "code"):
        latest = load_state(root, "code")
        if not latest:
            return {}
        if latest.get("status") in TERMINAL_OR_PAUSED_STATUSES:
            # Terminal/paused loop MUST NOT be revived by a stale probe completion!
            return latest
        if expected_round is not None and int(latest.get("current_round") or 0) != int(expected_round):
            return latest
        latest["codex_routing_last"] = routing_result
        auto_ev = routing_result.get("backup_auto_redeem_event")
        if auto_ev and not auto_ev.get("dry_run"):
            hist = list(latest.get("codex_auto_redeem_history") or [])
            hist.append(auto_ev)
            latest["codex_auto_redeem_history"] = hist[-50:]
        save_state(root, latest)
        return latest


# ─── Evidence & Git Helpers (R1-18) ─────────────────────────────────────────

def compute_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def detect_git_commit(root: Path) -> str | None:
    try:
        r = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5.0,
        )
        if r.returncode == 0:
            sha = r.stdout.strip()
            return sha or None
    except Exception:
        pass
    return None


def collect_and_verify_evidence(
    evidence_paths: list[str],
    verify_pairs: list[str],
) -> list[dict[str, Any]]:
    """Hash all referenced round artifacts/attachments and verify any expected SHA256 digests (R1-18)."""
    expected_map: dict[str, str] = {}
    for pair in verify_pairs:
        if "=" not in pair:
            raise ValueError(f"--verify-sha256 must be PATH=HEX, got {pair!r}")
        raw_p, raw_hex = pair.rsplit("=", 1)
        norm_p = str(daemon.normalize_local_path(raw_p))
        expected_map[norm_p] = raw_hex.strip().lower()

    all_paths: list[Path] = []
    seen: set[str] = set()
    for raw in evidence_paths:
        p = daemon.normalize_local_path(raw)
        key = str(p)
        if key not in seen:
            seen.add(key)
            all_paths.append(p)
    for norm_p in expected_map:
        if norm_p not in seen:
            seen.add(norm_p)
            all_paths.append(Path(norm_p))

    records: list[dict[str, Any]] = []
    for p in all_paths:
        if not p.is_file():
            raise FileNotFoundError(f"evidence file missing: {p}")
        size = p.stat().st_size
        if size <= 0:
            raise ValueError(f"evidence file is empty: {p}")
        digest = compute_file_sha256(p)
        exp = expected_map.get(str(p))
        if exp and digest.lower() != exp:
            raise ValueError(
                f"evidence SHA256 mismatch for {p}: expected={exp}, actual={digest}"
            )
        records.append({
            "path": str(p),
            "name": p.name,
            "size_bytes": size,
            "sha256": digest,
            "verified": True,
        })
    return records


# ─── Multi-Account Codex Routing Integration (R1-03/04/09/11/17) ────────────

def estimate_remaining_loop_demand(
    st: dict[str, Any],
    *,
    upcoming_round: int | None = None,
) -> float:
    if st.get("loop_type") != "code":
        return 0.0
    codex_step = (st.get("steps") or {}).get("codex_audit") or {}
    if not codex_step.get("enabled", True):
        return 0.0
    if st.get("status") in TERMINAL_OR_PAUSED_STATUSES:
        return 0.0

    max_rounds = int((st.get("termination") or {}).get("max_rounds") or 8)
    cur_round = int(upcoming_round if upcoming_round is not None else (st.get("current_round") or 0))
    rem_rounds = max(1, max_rounds - max(0, cur_round - 1))

    job_size = _codex_job_size_for_state(st)
    per_round_cost = acct_router.JOB_SIZE_COSTS.get(job_size, 0.06)
    return round(rem_rounds * per_round_cost * 1.5, 3)


def _codex_job_size_for_state(st: dict[str, Any]) -> str:
    codex_step = (st.get("steps") or {}).get("codex_audit") or {}
    effort = str(codex_step.get("effort") or "ultra").lower()
    return acct_router.effort_to_job_size(effort)


def sync_active_loop_router_context(
    st: dict[str, Any],
    *,
    upcoming_round: int | None = None,
    accounts_root: Path | None = None,
) -> dict[str, Any]:
    """Publish or revoke workspace-scoped authorization in loop_contexts.json (call OUTSIDE loop_state_lock)."""
    codex_step = (st.get("steps") or {}).get("codex_audit") or {}
    routing_cfg = codex_step.get("account_routing") or {}
    proj_root = st.get("wsl_project_root") or ""
    root = accounts_root or acct_router.get_accounts_root()

    routing_enabled = (
        st.get("loop_type") == "code"
        and bool(codex_step.get("enabled", True))
        and bool(routing_cfg.get("enabled", True))
        and routing_cfg.get("mode", "auto") != "off"
    )
    status = str(st.get("status") or "")
    expected_demand = estimate_remaining_loop_demand(st, upcoming_round=upcoming_round) if routing_enabled else 0.0

    ctx = {
        "loop_id": st.get("loop_id") or "",
        "project_name": st.get("project_name"),
        "wsl_project_root": proj_root,
        "loop_type": st.get("loop_type"),
        "status": status if routing_enabled else "disabled",
        "current_round": upcoming_round if upcoming_round is not None else st.get("current_round", 0),
        "max_rounds": int((st.get("termination") or {}).get("max_rounds") or 8),
        "job_size": _codex_job_size_for_state(st),
        "expected_demand_windows": expected_demand,
        "routing_mode": routing_cfg.get("mode", "auto") if routing_enabled else "off",
        "pinned_alias": routing_cfg.get("pinned_alias"),
        "backup_auto_redeem": (routing_cfg.get("backup_auto_redeem") or {}) if routing_enabled else {"enabled": False},
    }

    if root.is_dir() and proj_root:
        try:
            if (not routing_enabled) or (status in TERMINAL_OR_PAUSED_STATUSES):
                acct_router.revoke_loop_context(proj_root, accounts_root=root, reason=status or "disabled")
                ctx["authorized"] = False
            else:
                acct_router.write_active_loop_context(ctx, accounts_root=root)
                live_ctx = acct_router.read_active_loop_context(accounts_root=root, cwd=proj_root)
                if live_ctx:
                    ctx["auth_epoch"] = live_ctx.get("auth_epoch")
                    ctx["authorized"] = bool(live_ctx.get("authorized"))
        except OSError:
            pass
    return ctx


def resolve_loop_codex_routing(
    st: dict[str, Any],
    *,
    upcoming_round: int | None = None,
    use_cache: bool = True,
    dry_run_backup: bool = False,
    skip_probe: bool = False,
    reserve: bool = False,
    accounts_root: Path | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Select optimal Codex account for Code Loop with guarded backup auto-redeem & optional reservation."""
    if st.get("loop_type") != "code":
        return None, None
    codex_step = (st.get("steps") or {}).get("codex_audit") or {}
    if not codex_step.get("enabled", True):
        return None, None
    routing_cfg = codex_step.get("account_routing") or {}
    if not routing_cfg.get("enabled", True) or routing_cfg.get("mode") == "off":
        sync_active_loop_router_context(st, upcoming_round=upcoming_round, accounts_root=accounts_root)
        return None, None
    if os.environ.get("CODEX_ROUTER_DISABLED", "").strip().lower() in ("1", "true", "yes"):
        return None, None

    ctx = sync_active_loop_router_context(st, upcoming_round=upcoming_round, accounts_root=accounts_root)
    if skip_probe:
        return {"skipped": True, "loop_context": ctx}, None

    root = accounts_root or acct_router.get_accounts_root()
    if not acct_router.discover_accounts(root):
        return {"skipped": True, "reason": f"no isolated accounts under {root}", "loop_context": ctx}, None

    force_alias = routing_cfg.get("pinned_alias") if routing_cfg.get("mode") == "pinned" else None
    backup_policy = acct_router.BackupAutoRedeemPolicy.from_dict(routing_cfg.get("backup_auto_redeem"))
    proj_root = st.get("wsl_project_root")
    auth_epoch = ctx.get("auth_epoch")

    best, ranked, auto_ev, res_id = acct_router.pick_with_backup_auto_redeem(
        root,
        job_size=ctx["job_size"],
        force_alias=force_alias,
        use_cache=use_cache,
        backup_policy=backup_policy if backup_policy.enabled else None,
        expected_demand_windows=ctx["expected_demand_windows"],
        dry_run_backup=dry_run_backup,
        reserve=reserve,
        workspace_cwd=proj_root,
        expected_auth_epoch=int(auth_epoch) if auth_epoch is not None else None,
    )
    all_alerts = [{"alias": r.snapshot.alias, "alert": a} for r in ranked for a in r.alerts]
    result = {
        "selected": best.to_dict() if best else None,
        "ranked_summary": [
            {
                "alias": r.snapshot.alias,
                "email": r.snapshot.email,
                "used_pct": r.snapshot.primary_used_pct,
                "reserved_pct": round(r.reserved_pct, 1),
                "remaining_pct": round(r.remaining_eff * 100.0, 1),
                "tier_label": r.tier_label,
                "bucket_type": r.bucket_type,
                "effective_deadline_str": acct_router.fmt_ts(r.effective_deadline),
            }
            for r in ranked
        ],
        "expected_demand_windows": ctx["expected_demand_windows"],
        "auth_epoch": auth_epoch,
        "backup_auto_redeem_policy": backup_policy.to_dict(),
        "backup_auto_redeem_event": auto_ev,
        "advisory_alerts": all_alerts,
        "resolved_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    return result, res_id


# ─── Prompt Pack & Termination Gate (R1-05, R1-18) ──────────────────────────

def build_round_prompt_injection(
    root: Path,
    st: dict[str, Any],
    round_num: int,
    batch_info: dict[str, Any],
    codex_routing: dict[str, Any] | None = None,
) -> str:
    loop_type = st.get("loop_type", "code")
    prev_issues = [i for i in (st.get("open_issues") or []) if i.get("status", "open") != "resolved"]
    last_round = (st.get("rounds") or [])[-1] if st.get("rounds") else None
    roadmap_path = root / "workflow" / "ROADMAP.md"

    lines: list[str] = [
        f"# Round {round_num} — {'Code & Experiment Loop' if loop_type == 'code' else 'Paper Review & Revision Loop'} Prompt Pack",
        "",
        f"- **Batch**: `{batch_info['stage']}/{batch_info['batch_name']}`",
        f"- **Loop Type**: `{loop_type}`",
        f"- **Codex Audit Enabled**: `{bool((st.get('steps') or {}).get('codex_audit', {}).get('enabled'))}`",
        f"- **North-Star Roadmap Anchor**: `{roadmap_path}`",
    ]
    if loop_type == "code" and isinstance(codex_routing, dict) and codex_routing.get("selected"):
        sel = codex_routing["selected"]
        lines.append(
            f"- **Routed Codex Account**: `{sel.get('alias')}` (`{sel.get('email')}`, "
            f"used={sel.get('used_pct')}%, rem={sel.get('remaining_pct')}%, "
            f"CODEX_HOME=`{sel.get('codex_home')}`)"
        )
        if codex_routing.get("backup_auto_redeem_event"):
            lines.append(
                f"- **Backup Auto-Redeem Triggered**: `{json.dumps(codex_routing['backup_auto_redeem_event'].get('decision', {}), ensure_ascii=False)}`"
            )
        for al in codex_routing.get("advisory_alerts") or []:
            lines.append(f"- **Codex Quota Advisory (`{al['alias']}`)**: {al['alert']}")
    lines.extend([
        "",
        "## 0. Mandatory North-Star Roadmap Check (Prevent Drift & Allow Principled Pivots)",
        f"Always cross-check this round against `{roadmap_path}` (original architecture, core research thesis, and prior approved revisions):",
        "1. Does this round's work advance the core thesis and main-contribution ablations rather than drifting into local micro-fixes or shortcuts?",
        "2. If empirical results reveal that an early roadmap assumption was overly vague or flawed, explicitly propose a `ROADMAP_UPDATE` (with evidence) and update `workflow/ROADMAP.md` instead of silently drifting.",
        "",
    ])

    if loop_type == "code":
        lines.append("## 1. Mandatory Previous-Issue Resolution Check (Injected into Codex & Web Pro Prompts)")
        if prev_issues:
            lines.append(
                "Verify **each** open item from the previous round and mark it `RESOLVED`, `PARTIAL`, or `UNRESOLVED` "
                "(explicitly catch premature closure claims, cheating/shortcuts, or newly introduced regressions/leaks):"
            )
            lines.append("")
            for idx, item in enumerate(prev_issues, 1):
                iid = item.get("id") or f"P{idx}"
                sev = item.get("severity") or "P0"
                src = item.get("source") or "prev_audit"
                lines.append(f"- **[{iid} | {sev} | {src}]** {item.get('summary', '')}")
        elif last_round:
            lines.append(
                f"Previous round (`round {last_round.get('round')}`, verdict=`{last_round.get('verdict')}`) closed all tracked issues. "
                "Verify zero regression, zero leakage, and clean ablation validity."
            )
        else:
            lines.append(
                "Initial round of this code loop. Verify baseline implementation integrity, data/eval hygiene, and alignment with `workflow/ROADMAP.md`."
            )

        lines.extend([
            "",
            "## 2. Standard Code-Loop Audit Questions (Tier-1 Codex & Tier-2 ChatGPT 6 Pro)",
            "1. **Previous-Issue Closure**: Are all defects/counterexamples from the previous audit genuinely resolved in code and verified on fresh runs (no shortcuts or narrative-only patches)?",
            "2. **Convergence & Main-Contribution Ablation**: Do experimental metrics show convergence, and does the core mechanism's ablation beat bare baselines and previous milestones without alternative explanations or leakage?",
            "3. **Roadmap Alignment & Next Direction**: Relative to `workflow/ROADMAP.md`, is there any remaining high-leverage next direction or necessary experiment — OR can we declare the code stage complete?",
            "4. **Dual-Model Convergence Declaration**: Explicitly state at the end of your reply:",
            "   - Severity-tagged issues: `P0` (blocking bug/leak/ledger flaw), `P1` (important), `P2` (minor)",
            "   - `new_direction_proposed`: `yes` / `no`",
            "   - `disagreement_status`: `aligned` / `minor` / `ping_pong` (flag if asking to revert something the other model intentionally changed)",
            "   - `goal_achieved`: `yes` / `no` (whether code stage can be considered complete)",
            "   - `verdict`: `code_stage_complete` | `ready_for_paper` | `milestone_passed` | `needs_targeted_fix` | `strategic_fork`",
            "",
            "## 3. PI Triage Constitution (For Antigravity Neon)",
            "- **MUST FIX** all verified `P0` code bugs, data/eval leaks, cheating/shortcuts, numerical mismatches, and premature closures.",
            "- **PI FINAL AUTHORITY**: Antigravity (Gemini) owns breakthrough direction and final triage decisions; GPT's overly conservative scope-shrink suggestions may be overruled with written rationale in `04_triage_decision.md`.",
            "- Only escalate to Tier-2 ChatGPT Web Pro AFTER Tier-1 Codex clears local code/ledger defects.",
        ])
    else:
        anchors = st.get("reference_anchors") or []
        venue = st.get("target_venue") or "(unspecified target venue / degree thesis)"
        lines.extend([
            "## 1. Paper-Loop Constraints",
            f"- **Target Venue / Standard**: {venue}",
            "- **Codex Review**: **DISABLED** (manuscript review routes strictly to Gemini Web Neon Max / Antigravity Neon, never Codex).",
        ])
        if anchors:
            lines.append("- **Reference Anchors (style, structure & rigor benchmark)**:")
            for a in anchors:
                lines.append(f"  - `{a}`")
        lines.extend([
            "",
            "## 2. Mandatory Previous-Review Resolution Check (Injected into Gemini Web Neon Max Prompt)",
        ])
        if prev_issues:
            lines.append(
                "Verify item-by-item whether every previous review issue has been cleanly resolved WITHOUT introducing new typos, broken cross-references, or style inconsistency:"
            )
            lines.append("")
            for idx, item in enumerate(prev_issues, 1):
                iid = item.get("id") or f"R{idx}"
                sev = item.get("severity") or "P0"
                lines.append(f"- **[{iid} | {sev}]** {item.get('summary', '')}")
        else:
            lines.append("First review round in this paper loop. Perform a comprehensive top-venue / thesis-defense audit against `workflow/ROADMAP.md` and reference anchors.")

        lines.extend([
            "",
            "## 3. Standard Paper-Loop Review Checklist (Gemini Web Neon Max)",
            "1. **Substantive Logic & Claims**: Are all claims strictly supported by verified tables/figures and aligned with `workflow/ROADMAP.md`?",
            "2. **Cross-Section Consistency**: Verify symbols, terminology (domain/Wikipedia conventions), figure-text numbers, and cross-chapter cohesion ('牵一发动全身').",
            "3. **Human Academic Tone (Anti-AI-Artifact Check)**: Flag code-agent phrasing, templated transitions, formatting/layout defects, or figure readability issues.",
            "4. **References & Grounding**: Flag suspect citations or broken cross-references.",
            "5. **Dual-Model Convergence Declaration**: Explicitly state at the end of your reply:",
            "   - Severity-tagged findings: `P0` (blocking flaw), `P1` (important), `P2` (minor polish)",
            "   - `new_direction_proposed`: `yes` / `no`",
            "   - `disagreement_status`: `aligned` / `minor` / `ping_pong`",
            "   - `goal_achieved`: `yes` / `no` (whether manuscript is ready to submit / finalize)",
            "   - `verdict`: `paper_stage_complete` | `ready_to_submit` | `minor_revision` | `major_revision` | `strategic_fork`",
            "",
            "## 4. Author Triage Rule (For Antigravity Neon)",
            "- Cross-check reviewer critiques against primary local code/data; if the reviewer misread due to missing raw data, clarify text instead of deleting valid results.",
            "- Fix all valid `P0` and accepted `P1` items cohesively and log item-by-item closure in `04_revision_log.md`.",
        ])

    return "\n".join(lines).strip() + "\n"


def evaluate_termination(st: dict[str, Any], round_rec: dict[str, Any]) -> tuple[bool, list[str], str]:
    """Evaluate 4-condition dual-model convergence gate & trusted termination rules (R1-05, R1-18).

    Returns (should_continue, reasons, next_status).
    next_status in {'active', 'paused', 'completed', 'budget_exhausted'}.
    """
    term = st.get("termination") or {}
    reasons: list[str] = []
    status = "active"

    round_num = int(round_rec.get("round") or len(st.get("rounds") or []))
    max_rounds = int(term.get("max_rounds") or 8)
    min_rounds = int(term.get("min_rounds_for_completion") or 1)
    verdict = str(round_rec.get("verdict") or "").strip().lower()
    p0 = int(round_rec.get("p0_count") or 0)
    p1 = int(round_rec.get("p1_count") or 0)
    unresolved_prev = int(round_rec.get("unresolved_prev_count") or 0)
    new_dir = bool(round_rec.get("new_direction_proposed", False))
    disagreement = str(round_rec.get("disagreement_status") or "aligned").strip().lower()
    goal_achieved = round_rec.get("goal_achieved")
    strategic_fork = bool(round_rec.get("strategic_fork", False))
    tests_verified = round_rec.get("tests_verified")
    evidence_files = round_rec.get("evidence_files") or []

    stop_verdicts = {str(v).lower() for v in (term.get("stop_on_verdicts") or [])}
    # Require explicit goal_achieved=True (never silently infer completion from verdict alone, R1-05)
    explicit_goal_ok = (goal_achieved is True) and (not stop_verdicts or verdict in stop_verdicts)

    # 1. Safety brakes (PAUSE for human tie-break)
    if term.get("pause_on_ping_pong", True) and disagreement == "ping_pong":
        reasons.append("dual-model ping-pong disagreement detected (needs human tie-break)")
        status = "paused"

    if term.get("pause_on_strategic_fork", True) and (strategic_fork or verdict == "strategic_fork"):
        reasons.append("strategic fork requires human decision")
        status = "paused"

    # 2. Dual-Model Convergence Completion Gate (ALL required invariants must hold)
    if status != "paused":
        cond_min_rounds = round_num >= min_rounds
        cond_p0 = (not term.get("require_zero_p0_and_prev_resolved", True)) or (p0 == 0 and unresolved_prev == 0)
        cond_p1 = (not term.get("require_zero_p1", True)) or (p1 == 0)
        cond_no_new_dir = (not term.get("require_no_new_direction", True)) or (not new_dir)
        cond_aligned = (not term.get("require_zero_disagreement", True)) or (disagreement == "aligned")
        cond_goal = (not term.get("require_goal_achieved", True)) or explicit_goal_ok
        cond_tests = tests_verified is not False
        cond_evidence = (not term.get("require_evidence_for_completion", False)) or (
            bool(evidence_files) and tests_verified is True
        )

        if cond_min_rounds and cond_p0 and cond_p1 and cond_no_new_dir and cond_aligned and cond_goal and cond_tests and cond_evidence:
            reasons.append(
                f"dual-model convergence reached (round={round_num}/{max_rounds}, verdict='{verdict}', "
                "P0=0, P1=0, prev_resolved=all, no_new_direction=true, disagreement='aligned', goal_achieved=true)"
            )
            status = "completed"

    # 3. Hard round budget cap -> distinct NON-SUCCESS `budget_exhausted` (NEVER false `completed`, R1-05)
    if status == "active" and round_num >= max_rounds:
        reasons.append(
            f"budget_exhausted: reached max_rounds ({round_num}/{max_rounds}) without meeting convergence criteria"
        )
        status = "budget_exhausted"

    # 4. Optional per-round human checkpoint
    if status == "active" and term.get("pause_each_round"):
        reasons.append("pause_each_round enabled (awaiting user go-ahead for next round)")
        status = "paused"

    should_continue = status == "active"
    return should_continue, reasons, status


# ─── Commands ────────────────────────────────────────────────────────────────

def cmd_configure(args: argparse.Namespace) -> int:
    root = daemon.normalize_local_path(args.project_root)
    if not root.is_dir():
        raise FileNotFoundError(f"project root does not exist: {root}")

    default_alias = daemon.build_project_alias(
        root.name,
        "chatgpt" if args.loop_type == "code" else "gemini",
        task_type=args.loop_type,
    )
    chosen_alias = args.web_alias or default_alias

    wf_dir = root / "workflow"
    if not (wf_dir / "relay_config.json").is_file() or not (wf_dir / "ROADMAP.md").is_file():
        init_argv = ["init", str(root)]
        if args.loop_type == "code":
            init_argv += ["--web-alias", chosen_alias]
        else:
            init_argv += ["--paper-alias", chosen_alias]
        with contextlib.redirect_stdout(io.StringIO()):
            workflow_init.main(init_argv)

    base = json.loads(json.dumps(CODE_LOOP_DEFAULTS if args.loop_type == "code" else PAPER_LOOP_DEFAULTS))

    if args.loop_type == "code":
        if args.code_model:
            base["steps"]["implement_and_run"]["model"] = args.code_model
        if args.code_effort:
            base["steps"]["implement_and_run"]["effort"] = args.code_effort
        if args.analysis_model:
            base["steps"]["triage_and_plan"]["model"] = args.analysis_model
            base["steps"]["handoff_and_push"]["model"] = args.analysis_model
        if args.analysis_effort:
            base["steps"]["triage_and_plan"]["effort"] = args.analysis_effort
            base["steps"]["handoff_and_push"]["effort"] = args.analysis_effort
        if args.no_codex:
            base["steps"]["codex_audit"]["enabled"] = False
        if args.codex_model:
            base["steps"]["codex_audit"]["model"] = args.codex_model
        if args.codex_effort:
            base["steps"]["codex_audit"]["effort"] = args.codex_effort
        if args.codex_sandbox:
            base["steps"]["codex_audit"]["sandbox"] = args.codex_sandbox
        if args.allow_scoped_numeric_write:
            base["steps"]["codex_audit"]["allow_scoped_numeric_write"] = True
        routing_cfg = base["steps"]["codex_audit"]["account_routing"]
        if args.codex_account_mode:
            routing_cfg["mode"] = args.codex_account_mode
            routing_cfg["enabled"] = args.codex_account_mode != "off"
        if args.codex_account:
            routing_cfg["mode"] = "pinned"
            routing_cfg["pinned_alias"] = args.codex_account
            routing_cfg["enabled"] = True
        if args.no_backup_auto_redeem:
            routing_cfg["backup_auto_redeem"]["enabled"] = False
            routing_cfg["voucher_mode"] = "manual_only"
        if args.backup_min_reset_hours is not None:
            routing_cfg["backup_auto_redeem"]["min_all_natural_reset_hours"] = float(args.backup_min_reset_hours)
        if args.backup_min_demand is not None:
            routing_cfg["backup_auto_redeem"]["min_expected_demand_windows"] = float(args.backup_min_demand)
        if args.auto_push:
            base["steps"]["handoff_and_push"]["auto_push"] = True
        base["steps"]["web_audit"]["alias"] = chosen_alias
        if args.relay_mode:
            base["steps"]["web_audit"]["relay_mode"] = args.relay_mode
        if args.web_model:
            base["steps"]["web_audit"]["expected_model"] = args.web_model
        if args.web_effort:
            base["steps"]["web_audit"]["expected_effort"] = args.web_effort
        if args.no_web:
            base["steps"]["web_audit"]["enabled"] = False
    else:
        base["steps"]["codex_audit"]["enabled"] = False
        if args.analysis_model:
            base["steps"]["draft_and_revise"]["model"] = args.analysis_model
            base["steps"]["self_polish"]["model"] = args.analysis_model
        if args.analysis_effort:
            base["steps"]["draft_and_revise"]["effort"] = args.analysis_effort
            base["steps"]["self_polish"]["effort"] = args.analysis_effort
        base["steps"]["web_review"]["alias"] = chosen_alias
        if args.relay_mode:
            base["steps"]["web_review"]["relay_mode"] = args.relay_mode
        if args.web_model:
            base["steps"]["web_review"]["expected_model"] = args.web_model
        if args.web_effort:
            base["steps"]["web_review"]["expected_effort"] = args.web_effort
        if args.no_web:
            base["steps"]["web_review"]["enabled"] = False
        if args.target_venue:
            base["target_venue"] = args.target_venue
        if args.anchor:
            base["reference_anchors"] = list(args.anchor)

    if args.max_rounds is not None:
        base["termination"]["max_rounds"] = max(1, int(args.max_rounds))
    if args.min_rounds is not None:
        base["termination"]["min_rounds_for_completion"] = max(1, int(args.min_rounds))
    if args.stop_when_zero_p1:
        base["termination"]["require_zero_p1"] = True
    if args.require_evidence:
        base["termination"]["require_evidence_for_completion"] = True
    if args.pause_each_round:
        base["termination"]["pause_each_round"] = True
    if args.no_pause_on_fork:
        base["termination"]["pause_on_strategic_fork"] = False
    if args.stop_verdict:
        base["termination"]["stop_on_verdicts"] = list(args.stop_verdict)
    if args.final_standard:
        base["termination"]["custom_final_standard"] = args.final_standard

    with loop_state_lock(root, args.loop_type):
        existing = load_state(root, args.loop_type)
        keep_history = (existing.get("loop_type") == args.loop_type) and (not args.reset)
        state = {
            "schema_version": 3,
            "loop_id": existing.get("loop_id") if keep_history and existing.get("loop_id") else f"loop_{uuid.uuid4().hex[:10]}",
            "state_version": int(existing.get("state_version") or 0),
            "project_name": root.name,
            "wsl_project_root": str(root),
            "roadmap_md": str(wf_dir / "ROADMAP.md"),
            "status": "active",
            "current_round": existing.get("current_round", 0) if keep_history else 0,
            "open_issues": existing.get("open_issues", []) if keep_history else [],
            "rounds": existing.get("rounds", []) if keep_history else [],
            **base,
        }
        if args.initial_issue:
            for idx, txt in enumerate(args.initial_issue, 1):
                state["open_issues"].append(
                    {"id": f"INIT-{idx}", "severity": "P0", "source": "user_seed", "summary": txt, "status": "open"}
                )
        p = save_state(root, state)

    # Non-nested sync/revocation of workspace context in router registry (R1-03, R1-17)
    if args.loop_type == "code":
        sync_active_loop_router_context(state)

    print(json.dumps({"ok": True, "loop_state_path": str(p), "state": state}, ensure_ascii=False, indent=2))
    return 0


def cmd_next_round(args: argparse.Namespace) -> int:
    root = daemon.normalize_local_path(args.project_root)
    lt = _resolve_loop_type(root, args.loop_type)

    with loop_state_lock(root, lt):
        st = load_state(root, lt)
        if not st:
            raise RuntimeError(f"loop_state not initialized in {root}; run 'configure' first")
        if st.get("status") in {"completed", "budget_exhausted"} and not args.force:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "should_continue": False,
                        "status": st.get("status"),
                        "reason": f"loop is already in terminal status '{st.get('status')}'; reconfigure or pass --force",
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 1

        max_rounds = int((st.get("termination") or {}).get("max_rounds") or 8)
        next_num = int(st.get("current_round") or 0) + 1
        if next_num > max_rounds and not args.force:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "should_continue": False,
                        "reason": f"max_rounds ({max_rounds}) already reached; reconfigure or pass --force",
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 1

        stage_key = "diagnosis" if st["loop_type"] == "code" else "revise"
        slug = args.slug or f"r{next_num:02d}_{st['loop_type']}"
        wf = root / "workflow"
        stage = workflow_init.STAGE_MAP[stage_key]
        stage_dir = wf / stage
        stage_dir.mkdir(parents=True, exist_ok=True)
        max_b = 0
        for child in stage_dir.iterdir():
            if child.is_dir():
                m = re.match(r"^batch_(\d+)", child.name)
                if m:
                    max_b = max(max_b, int(m.group(1)))
        batch_name = f"batch_{max_b + 1:03d}_{workflow_init.sanitize_slug(slug)}"
        batch_dir = stage_dir / batch_name
        att_dir = batch_dir / "attachments"
        att_dir.mkdir(parents=True, exist_ok=True)
        paths = {k: str(batch_dir / fname) for k, fname in workflow_init.STAGE_FILES[stage].items()}
        paths["batch_dir"] = str(batch_dir)
        paths["attachments_dir"] = str(att_dir)
        batch_info = {"stage": stage, "batch_name": batch_name, "paths": paths}

        st["current_round"] = next_num
        st["status"] = "running"
        st["active_batch"] = f"{stage}/{batch_name}"
        save_state(root, st)
        st_snapshot = json.loads(json.dumps(st))

    # Probe Codex routing OUTSIDE per-loop lock, then merge safely under lock (R1-15, R1-17)
    codex_routing, _ = resolve_loop_codex_routing(
        st_snapshot,
        upcoming_round=next_num,
        use_cache=not getattr(args, "fresh_quota", False),
        dry_run_backup=bool(getattr(args, "dry_run_backup", False)),
        skip_probe=bool(getattr(args, "skip_codex_probe", False)),
        reserve=False,
    )
    if codex_routing is not None and not codex_routing.get("skipped"):
        st_latest = merge_codex_routing_state(root, codex_routing, expected_round=next_num)
    else:
        st_latest = st_snapshot

    prompt_pack = build_round_prompt_injection(root, st_latest, next_num, batch_info, codex_routing=codex_routing)
    prompt_file = Path(batch_info["paths"]["batch_dir"]) / "00_round_prompt_injection.md"
    daemon.atomic_write_text(prompt_file, prompt_pack)
    batch_info["paths"]["prompt_injection_md"] = str(prompt_file)

    print(
        json.dumps(
            {
                "ok": True,
                "round": next_num,
                "max_rounds": max_rounds,
                "loop_type": st_latest["loop_type"],
                "roadmap_md": str(root / "workflow" / "ROADMAP.md"),
                "steps": st_latest["steps"],
                "codex_routing": codex_routing,
                "open_issues_count": len([i for i in st_latest.get("open_issues", []) if i.get("status", "open") != "resolved"]),
                "batch": batch_info,
                "prompt_injection_md": str(prompt_file),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _canonical_round_signature(rec: dict[str, Any]) -> dict[str, Any]:
    return {
        "round": rec.get("round"),
        "verdict": rec.get("verdict"),
        "p0_count": rec.get("p0_count"),
        "p1_count": rec.get("p1_count"),
        "resolved_ids": rec.get("resolved_ids"),
        "new_issues_count": rec.get("new_issues_count"),
        "new_direction_proposed": rec.get("new_direction_proposed"),
        "disagreement_status": rec.get("disagreement_status"),
        "goal_achieved": rec.get("goal_achieved"),
        "roadmap_updated": rec.get("roadmap_updated"),
        "strategic_fork": rec.get("strategic_fork"),
        "commit_sha": rec.get("commit_sha"),
        "tests_verified": rec.get("tests_verified"),
        "evidence_hashes": [(e.get("path"), e.get("sha256")) for e in (rec.get("evidence_files") or [])],
    }


def cmd_record_round(args: argparse.Namespace) -> int:
    root = daemon.normalize_local_path(args.project_root)
    lt = _resolve_loop_type(root, args.loop_type)

    # Verify evidence files & SHA256 before taking lock
    evidence_records = collect_and_verify_evidence(
        list(args.evidence_file or []),
        list(args.verify_sha256 or []),
    )
    commit_sha = args.commit_sha or detect_git_commit(root)
    tests_verified: bool | None = None
    if args.tests_passed:
        tests_verified = True
    elif args.tests_failed:
        tests_verified = False

    with loop_state_lock(root, lt):
        st = load_state(root, lt)
        if not st:
            raise RuntimeError(f"loop_state not initialized in {root}")

        round_num = int(args.round or st.get("current_round") or 1)
        resolved_ids = set(args.resolved_id or [])

        # Parse newly added issues first (pure computation)
        added_issues: list[dict[str, Any]] = []
        if args.open_issues_json:
            raw_new = json.loads(args.open_issues_json)
            if not isinstance(raw_new, list):
                raise ValueError("--open-issues-json must be a JSON list")
            for idx, item in enumerate(raw_new, 1):
                if isinstance(item, str):
                    entry = {"id": f"R{round_num}-{idx}", "severity": "P0", "source": "audit", "summary": item, "status": "open", "opened_round": round_num}
                elif isinstance(item, dict):
                    entry = {
                        "id": str(item.get("id") or f"R{round_num}-{idx}"),
                        "severity": str(item.get("severity") or "P0"),
                        "source": str(item.get("source") or "audit"),
                        "summary": str(item.get("summary") or ""),
                        "status": "open",
                        "opened_round": round_num,
                    }
                else:
                    continue
                added_issues.append(entry)
        for idx, txt in enumerate(args.new_issue or [], len(added_issues) + 1):
            added_issues.append(
                {"id": f"R{round_num}-{idx}", "severity": "P0", "source": "audit", "summary": txt, "status": "open", "opened_round": round_num}
            )

        goal_flag: bool | None = None
        if args.goal_achieved:
            goal_flag = True
        elif args.not_goal_achieved:
            goal_flag = False

        # Idempotency check if round_num was already recorded (R1-15)
        existing_rounds = list(st.get("rounds") or [])
        prior_same = next((r for r in existing_rounds if int(r.get("round") or -1) == round_num), None)
        if prior_same is not None:
            candidate_sig = {
                "round": round_num,
                "verdict": args.verdict,
                "p0_count": args.p0_count if args.p0_count is not None else prior_same.get("p0_count"),
                "p1_count": args.p1_count if args.p1_count is not None else prior_same.get("p1_count"),
                "resolved_ids": sorted(resolved_ids),
                "new_issues_count": len(added_issues),
                "new_direction_proposed": bool(args.new_direction_proposed),
                "disagreement_status": args.disagreement,
                "goal_achieved": goal_flag,
                "roadmap_updated": bool(args.roadmap_updated),
                "strategic_fork": bool(args.strategic_fork),
                "commit_sha": commit_sha,
                "tests_verified": tests_verified,
                "evidence_hashes": [(e.get("path"), e.get("sha256")) for e in evidence_records],
            }
            if candidate_sig == _canonical_round_signature(prior_same):
                print(
                    json.dumps(
                        {
                            "ok": True,
                            "idempotent_replay": True,
                            "loop_type": st["loop_type"],
                            "round_record": prior_same,
                            "should_continue": st.get("status") == "active",
                            "stop_reasons": st.get("last_stop_reasons") or [],
                            "status": st.get("status"),
                            "remaining_open_issues": st.get("open_issues") or [],
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                return 0
            raise ValueError(
                f"conflicting duplicate record-round for round {round_num} (existing verdict={prior_same.get('verdict')!r})"
            )

        # Update open ledger (single source of truth, R1-05)
        new_open_list: list[dict[str, Any]] = []
        unresolved_prev = 0
        for item in st.get("open_issues") or []:
            if item.get("id") in resolved_ids:
                item["status"] = "resolved"
                item["resolved_round"] = round_num
            elif item.get("status", "open") != "resolved":
                unresolved_prev += 1
                new_open_list.append(item)

        merged_open = new_open_list + added_issues
        ledger_p0 = sum(1 for x in merged_open if str(x.get("severity", "")).upper() == "P0")
        ledger_p1 = sum(1 for x in merged_open if str(x.get("severity", "")).upper() == "P1")

        # Reject caller counts contradicting open ledger entries (R1-05)
        if args.p0_count is not None and int(args.p0_count) < ledger_p0:
            raise ValueError(
                f"p0_count={args.p0_count} contradicts open issue ledger (ledger has {ledger_p0} open P0 entries)"
            )
        if args.p1_count is not None and int(args.p1_count) < ledger_p1:
            raise ValueError(
                f"p1_count={args.p1_count} contradicts open issue ledger (ledger has {ledger_p1} open P1 entries)"
            )
        p0_count = int(args.p0_count) if args.p0_count is not None else ledger_p0
        p1_count = int(args.p1_count) if args.p1_count is not None else ledger_p1

        st["open_issues"] = merged_open
        rec = {
            "round": round_num,
            "batch": st.get("active_batch"),
            "verdict": args.verdict,
            "p0_count": p0_count,
            "p1_count": p1_count,
            "ledger_p0_count": ledger_p0,
            "ledger_p1_count": ledger_p1,
            "unresolved_prev_count": unresolved_prev,
            "resolved_ids": sorted(resolved_ids),
            "new_issues_count": len(added_issues),
            "new_direction_proposed": bool(args.new_direction_proposed),
            "disagreement_status": args.disagreement,
            "goal_achieved": goal_flag,
            "roadmap_updated": bool(args.roadmap_updated),
            "strategic_fork": bool(args.strategic_fork),
            "commit_sha": commit_sha,
            "tests_verified": tests_verified,
            "evidence_files": evidence_records,
            "summary": args.summary or "",
            "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }
        existing_rounds.append(rec)
        st["rounds"] = existing_rounds

        should_continue, stop_reasons, next_status = evaluate_termination(st, rec)
        st["status"] = next_status
        st["last_stop_reasons"] = stop_reasons
        save_state(root, st)
        st_after = json.loads(json.dumps(st))

    # Non-nested context sync/revocation outside loop_state_lock (R1-03, R1-17)
    if st_after.get("loop_type") == "code":
        sync_active_loop_router_context(st_after)

    print(
        json.dumps(
            {
                "ok": True,
                "loop_type": st_after["loop_type"],
                "round_record": rec,
                "should_continue": should_continue,
                "stop_reasons": stop_reasons,
                "status": st_after["status"],
                "remaining_open_issues": st_after["open_issues"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_codex_route(args: argparse.Namespace) -> int:
    root = daemon.normalize_local_path(args.project_root)
    with loop_state_lock(root, "code"):
        st = load_state(root, "code")
        if not st:
            raise RuntimeError(f"code loop_state not initialized in {root}; run 'configure --loop-type code' first")
        expected_round = int(st.get("current_round") or 0)
        st_snap = json.loads(json.dumps(st))

    routing, _ = resolve_loop_codex_routing(
        st_snap,
        use_cache=not bool(args.fresh),
        dry_run_backup=bool(args.dry_run_backup),
        reserve=False,
    )
    if routing is not None and not routing.get("skipped"):
        merge_codex_routing_state(root, routing, expected_round=expected_round)
    print(json.dumps({"ok": True, "codex_routing": routing}, ensure_ascii=False, indent=2))
    return 0


def cmd_run_codex(args: argparse.Namespace) -> int:
    """Run Tier-1 Codex audit fail-closed with shared thread capture, reservation & signal supervision (R1-04/09/11/12)."""
    root = daemon.normalize_local_path(args.project_root)
    with loop_state_lock(root, "code"):
        st = load_state(root, "code")
        if not st:
            raise RuntimeError(f"code loop_state not initialized in {root}; run 'configure --loop-type code' first")
        expected_round = int(st.get("current_round") or 0)
        st_snap = json.loads(json.dumps(st))

    codex_step = (st_snap.get("steps") or {}).get("codex_audit") or {}
    if not codex_step.get("enabled", True):
        raise RuntimeError("codex_audit is disabled for this code loop")

    prompt_text = args.prompt
    if args.prompt_file:
        prompt_text = daemon.normalize_local_path(args.prompt_file).read_text(encoding="utf-8")
    if not prompt_text:
        raise ValueError("either --prompt or --prompt-file is required")

    model = args.model or codex_step.get("model") or "gpt-6.2-sol"
    effort = args.effort or codex_step.get("effort") or "ultra"
    sandbox = args.sandbox or codex_step.get("sandbox") or "read-only"

    routing_cfg = codex_step.get("account_routing") or {}
    routing_enabled = (
        bool(routing_cfg.get("enabled", True))
        and routing_cfg.get("mode", "auto") != "off"
        and os.environ.get("CODEX_ROUTER_DISABLED", "").strip().lower() not in ("1", "true", "yes")
    )
    accounts_root = acct_router.get_accounts_root()
    has_pool = bool(acct_router.discover_accounts(accounts_root))

    chosen_alias: str | None = None
    chosen_home: str | None = None
    chosen_email: str | None = None
    res_id: str | None = None

    if routing_enabled and has_pool:
        # 1. Resume path: validate thread affinity BEFORE any account selection or redeem (R1-09)
        if args.resume:
            pinned = acct_router.lookup_thread_account(args.resume, accounts_root=accounts_root)
            if not pinned:
                raise acct_router.RoutingError(
                    f"Unknown thread_id '{args.resume}' in routed mode (refusing fresh account selection)"
                )
            home_path = Path(str(pinned.get("codex_home") or ""))
            if not home_path.is_dir() or not (home_path / "auth.json").is_file():
                raise acct_router.RoutingError(
                    f"Pinned codex_home '{home_path}' missing or lacks auth.json (fail-closed)"
                )
            chosen_alias = str(pinned.get("alias") or "")
            chosen_home = str(home_path)
            chosen_email = pinned.get("email")
        else:
            # 2. Fresh execution: fail-closed selection + atomic reservation (R1-04, R1-11)
            routing, res_id = resolve_loop_codex_routing(
                st_snap,
                use_cache=not bool(args.fresh),
                dry_run_backup=bool(args.dry_run_backup),
                reserve=True,
                accounts_root=accounts_root,
            )
            if routing is not None and not routing.get("skipped"):
                merge_codex_routing_state(root, routing, expected_round=expected_round)
            sel = (routing or {}).get("selected")
            if not sel or not sel.get("codex_home"):
                if res_id:
                    acct_router.release_reservation(accounts_root, res_id)
                raise acct_router.RoutingError("No available isolated Codex account (fail-closed)")
            home_path = Path(str(sel["codex_home"]))
            if not home_path.is_dir() or not (home_path / "auth.json").is_file():
                if res_id:
                    acct_router.release_reservation(accounts_root, res_id)
                raise acct_router.RoutingError(f"Selected codex_home '{home_path}' missing auth.json")
            chosen_alias = str(sel.get("alias") or "")
            chosen_home = str(home_path)
            chosen_email = sel.get("email")

    env = os.environ.copy()
    if chosen_home:
        env["CODEX_HOME"] = chosen_home

    real_codex = acct_router.resolve_real_codex_bin()
    cmd = [real_codex, "exec"]
    if args.resume:
        cmd += ["resume", args.resume]
    cmd += ["--skip-git-repo-check", "--json", "-m", str(model), "-c", f'model_reasoning_effort="{effort}"']
    if args.resume:
        cmd += ["-c", f'sandbox_mode="{sandbox}"']
    else:
        cmd += ["--cd", str(root), "-s", str(sandbox)]
    if args.out_md:
        cmd += ["-o", str(daemon.normalize_local_path(args.out_md))]
    cmd.append("-")

    capture_spec = (
        (chosen_alias, chosen_home, chosen_email, str(root), accounts_root)
        if (not args.resume and chosen_alias and chosen_home)
        else None
    )

    try:
        rc, captured_tid = codex_routed_bin.run_supervised_codex(
            cmd,
            env=env,
            capture_thread_for=capture_spec,
            cwd=str(root),
            input_bytes=prompt_text.encode("utf-8"),
        )
        if captured_tid and chosen_alias:
            print(
                f"[loop-codex] thread_id={captured_tid} pinned to alias={chosen_alias}",
                file=sys.stderr,
            )
        return rc
    finally:
        if res_id:
            acct_router.release_reservation(accounts_root, res_id)
        if chosen_alias:
            acct_router.invalidate_cache(accounts_root, chosen_alias)


def cmd_status(args: argparse.Namespace) -> int:
    root = daemon.normalize_local_path(args.project_root)
    st_code = load_state(root, "code")
    st_paper = load_state(root, "paper")
    st_active = load_state(root, args.loop_type)
    print(
        json.dumps(
            {
                "ok": True,
                "configured": bool(st_active),
                "roadmap_md": str(root / "workflow" / "ROADMAP.md"),
                "active_state": st_active or None,
                "code_loop_configured": bool(st_code),
                "paper_loop_configured": bool(st_paper),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="loop_controller.py", description="Configurable 3-Tier Research Loop Controller")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("configure", help="Configure code or paper loop, step models/efforts, and convergence criteria")
    sp.add_argument("project_root")
    sp.add_argument("--loop-type", choices=["code", "paper"], required=True)
    sp.add_argument("--code-model")
    sp.add_argument("--code-effort")
    sp.add_argument("--analysis-model")
    sp.add_argument("--analysis-effort")
    sp.add_argument("--codex-model")
    sp.add_argument("--codex-effort")
    sp.add_argument("--codex-sandbox", choices=["read-only", "workspace-write"])
    sp.add_argument("--allow-scoped-numeric-write", action="store_true")
    sp.add_argument("--no-codex", action="store_true")
    sp.add_argument("--codex-account-mode", choices=["auto", "pinned", "off"])
    sp.add_argument("--codex-account")
    sp.add_argument("--no-backup-auto-redeem", action="store_true")
    sp.add_argument("--backup-min-reset-hours", type=float)
    sp.add_argument("--backup-min-demand", type=float)
    sp.add_argument("--web-alias")
    sp.add_argument("--web-model")
    sp.add_argument("--web-effort")
    sp.add_argument("--relay-mode", choices=["auto_relay", "manual_review"])
    sp.add_argument("--no-web", action="store_true")
    sp.add_argument("--auto-push", action="store_true")
    sp.add_argument("--target-venue")
    sp.add_argument("--anchor", action="append")
    sp.add_argument("--max-rounds", type=int)
    sp.add_argument("--min-rounds", type=int, help="Minimum rounds before completion gate can pass (default 1)")
    sp.add_argument("--stop-verdict", action="append")
    sp.add_argument("--stop-when-zero-p1", action="store_true")
    sp.add_argument("--require-evidence", action="store_true", help="Require verified evidence files + passing tests for completion")
    sp.add_argument("--final-standard")
    sp.add_argument("--pause-each-round", action="store_true")
    sp.add_argument("--no-pause-on-fork", action="store_true")
    sp.add_argument("--initial-issue", action="append")
    sp.add_argument("--reset", action="store_true")
    sp.set_defaults(func=cmd_configure)

    sp = sub.add_parser("next-round", help="Open next loop batch and emit 00_round_prompt_injection.md")
    sp.add_argument("project_root")
    sp.add_argument("--loop-type", choices=["code", "paper"])
    sp.add_argument("--slug")
    sp.add_argument("--force", action="store_true")
    sp.add_argument("--fresh-quota", action="store_true")
    sp.add_argument("--dry-run-backup", action="store_true")
    sp.add_argument("--skip-codex-probe", action="store_true")
    sp.set_defaults(func=cmd_next_round)

    sp = sub.add_parser("codex-route", help="Resolve optimal Codex account & guarded backup auto-redeem for Code Loop")
    sp.add_argument("project_root")
    sp.add_argument("--fresh", action="store_true")
    sp.add_argument("--dry-run-backup", action="store_true")
    sp.set_defaults(func=cmd_codex_route)

    sp = sub.add_parser("run-codex", help="Run Tier-1 Codex audit via optimal routed account for Code Loop")
    sp.add_argument("project_root")
    sp.add_argument("--prompt")
    sp.add_argument("--prompt-file")
    sp.add_argument("-o", "--out-md")
    sp.add_argument("--resume")
    sp.add_argument("--model")
    sp.add_argument("--effort")
    sp.add_argument("--sandbox", choices=["read-only", "workspace-write"])
    sp.add_argument("--fresh", action="store_true")
    sp.add_argument("--dry-run-backup", action="store_true")
    sp.set_defaults(func=cmd_run_codex)

    sp = sub.add_parser("record-round", help="Record round verdict/convergence signals and evaluate termination gates")
    sp.add_argument("project_root")
    sp.add_argument("--loop-type", choices=["code", "paper"])
    sp.add_argument("--round", type=int)
    sp.add_argument("--verdict", required=True)
    sp.add_argument("--p0-count", type=int)
    sp.add_argument("--p1-count", type=int)
    sp.add_argument("--resolved-id", action="append")
    sp.add_argument("--new-issue", action="append")
    sp.add_argument("--open-issues-json")
    sp.add_argument("--new-direction-proposed", action="store_true")
    sp.add_argument("--disagreement", choices=["aligned", "minor", "ping_pong"], default="aligned")
    sp.add_argument("--goal-achieved", action="store_true")
    sp.add_argument("--not-goal-achieved", action="store_true")
    sp.add_argument("--roadmap-updated", action="store_true")
    sp.add_argument("--strategic-fork", action="store_true")
    sp.add_argument("--commit-sha", help="Git commit SHA bound to this round (defaults to HEAD)")
    sp.add_argument("--evidence-file", action="append", help="Artifact/attachment path to hash & bind into ledger")
    sp.add_argument("--verify-sha256", action="append", help="Expected PATH=SHA256 digest assertion")
    sp.add_argument("--tests-passed", action="store_true")
    sp.add_argument("--tests-failed", action="store_true")
    sp.add_argument("--summary")
    sp.set_defaults(func=cmd_record_round)

    sp = sub.add_parser("status", help="Show code & paper loop configurations, round counts, and open issues")
    sp.add_argument("project_root")
    sp.add_argument("--loop-type", choices=["code", "paper"])
    sp.set_defaults(func=cmd_status)

    args = p.parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
