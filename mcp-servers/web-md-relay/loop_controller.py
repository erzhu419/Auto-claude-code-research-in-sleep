#!/usr/bin/env python3
"""Configurable 3-Tier Research Loop Controller (Code Loop & Paper Loop) with True While-Loop Engine.

Hardened invariants (R1-03, R1-04, R1-05, R1-09, R1-11, R1-15, R1-17, R1-18):
  - Per-loop stable file lock (`.loop_state_<type>.lock`) + monotonic `(loop_id, state_version)`
    CAS prevents stale probes or delayed `"running"` publishes from reviving revoked/terminal loops.
  - Non-nested locking discipline: releases per-loop lock before acquiring router locks.
  - Strict contiguous round sequence (must open and record 1, 2, ... sequentially; never skip Round 1).
  - Distinct non-success terminal status `budget_exhausted` at `max_rounds` (never false `completed`).
  - Ledger single-source-of-truth validation rejecting contradictory `p0_count`/`p1_count`,
    explicit `goal_achieved=True` requirement, `min_rounds_for_completion`, and full-payload
    idempotent `record-round` (identical replay succeeds; ANY field/issue change rejected).
  - Strictly fail-closed `run-codex` even when discovered pool is empty (NEVER falls back to `~/.codex`),
    pre-selection resume affinity verification, quota reservations for BOTH fresh and resume runs,
    and process-group signal supervision.
  - Mandatory verifiable evidence & dual-model approval by default for Code Loop completion:
    valid hex `commit_sha`, active-batch non-empty evidence files with SHA256 verification
    (rejecting cross-round/tampered artifacts), `tests_verified=True`, and approved Tier-1/Tier-2 verdicts.
  - True `while-loop` & `run-cycle` execution: loops until `should_continue == False`, pausing for
    human decisions ONLY after completing a full round.
"""

from __future__ import annotations

import argparse
import contextlib
from copy import deepcopy
import hashlib
import io
import json
import os
import pstats
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parent))
import client_lib  # noqa: E402
import codex_account_router as acct_router  # noqa: E402
import codex_routed_bin  # noqa: E402
import daemon  # noqa: E402
import relay_campaign  # noqa: E402
import relay_research  # noqa: E402
import relay_planning  # noqa: E402
import relay_reviews  # noqa: E402
import relay_snapshot  # noqa: E402
import workflow_init  # noqa: E402

TERMINAL_OR_PAUSED_STATUSES = {"completed", "paused", "budget_exhausted", "disabled", "stopped_by_user"}
TERMINAL_STATUSES = {"completed", "budget_exhausted", "stopped_by_user"}
COMMIT_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
BATCH_DIR_RE = re.compile(r"^batch_\d+")
EMPTY_GIT_TREE_SHA = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
PRE_EXPERIMENT_CODE_LINE_THRESHOLD = 300
PRE_EXPERIMENT_CORE_TOUCH_LINE_THRESHOLD = 150
SCALE_SAFETY_MIN_FREE_GB = 15.0
SCALE_SAFETY_MAX_USED_PCT = 92.0
SCALE_SAFETY_BLOAT_WARN_MB = 500.0
CODE_FILE_SUFFIXES = {
    ".py", ".js", ".ts", ".tsx", ".jsx", ".sh", ".bash",
    ".c", ".cc", ".cpp", ".h", ".hpp", ".cu", ".cuh",
    ".rs", ".go", ".java", ".jl", ".r", ".lean", ".sql",
    ".yaml", ".yml", ".toml",
}
NON_CODE_PATH_SEGMENTS = ("workflow/", "docs/evidence/", ".git/")
CORE_OR_RUNNER_HINTS = (
    "/src/", "src/", "/scripts/", "scripts/", "runner", "benchmark",
    "eval", "engine", "policy", "contract", "train", "experiment",
)
FIDELITY_SENSITIVE_HINTS = (
    "/src/", "src/", "prompt", "llm", "arena", "env", "benchmark",
    "eval", "metric", "engine", "policy", "contract", "verifier",
    "reward", "core", "model", "agent", "method", "algo",
)
FIDELITY_MINOR_NONCORE_LINE_CAP = 50
PRE_EXPERIMENT_PASSING_VERDICTS = {
    "pass", "ok", "approved", "clean", "minor", "minor_revision",
    "milestone_passed", "code_stage_complete", "ready_for_paper",
    "pilot_ready", "pre_experiment_ok",
}
DEFAULT_CARBON_P0_ESCALATION_ATTEMPTS = 2
DEFAULT_ASTRA_P0_ESCALATION_ATTEMPTS = 2
DEFAULT_MAX_TIER_L_AUDITS_PER_MILESTONE = 3
DEFAULT_CODE_MODEL = "gpt-6.3-astra"
DEFAULT_CODE_EFFORT = "ultra"
DEFAULT_CODEX_MODEL = "gpt-6.3-astra"
DEFAULT_ESCALATION_CODEX_MODEL = "gpt-6.3-astra"
DEFAULT_ESCALATION_CODEX_EFFORT = "ultra"
DEFAULT_PERF_DETOUR_THRESHOLD_SECONDS = 1200.0  # 20 min local code test/op wall-clock cap (excluding AI/web review time)
DEFAULT_PERF_WARNING_SECONDS = 600.0            # 10 min + >=3x baseline early bloat warning
DEFAULT_PERF_BLOAT_RATIO = 3.0
DEFAULT_MAX_PERF_DETOUR_ATTEMPTS = 2
_P0_FAMILY_STOPWORDS = {
    "fix", "bug", "bugs", "error", "errors", "issue", "issues", "fail", "failed",
    "failing", "failure", "broken", "check", "checks", "test", "tests", "round",
    "audit", "still", "not", "the", "and", "for", "with", "from", "that", "this",
    "into", "when", "after", "before", "under", "still", "open", "p0", "p1", "p2",
    "修复", "问题", "缺陷", "报错", "失败", "异常", "仍然", "未解", "还是", "导致",
}

CODE_LOOP_DEFAULTS: dict[str, Any] = {
    "loop_type": "code",
    "steps": {
        "triage_and_plan": {"channel": "antigravity", "model": "Neon", "effort": "xhigh", "enabled": True},
        "implement_and_run": {
            "channel": "codex",
            "harness": "Neon",
            "model": DEFAULT_CODE_MODEL,
            "effort": DEFAULT_CODE_EFFORT,
            "sandbox": "workspace-write",
            "enabled": True,
        },
        "codex_audit": {
            "channel": "codex",
            "model": DEFAULT_CODEX_MODEL,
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
                    "min_used_pct_for_redeem": 100.0,
                    "rescue_imminent_voucher_hours": 120.0,
                    "cooldown_hours": 6.0,
                    "last_chance_voucher_minutes": 30.0,
                    "last_chance_min_used_pct": 50.0,
                    "last_chance_min_natural_reset_hours": 12.0,
                },
            },
        },
        "handoff_and_push": {
            "channel": "antigravity",
            "model": "Neon",
            "effort": "xhigh",
            "auto_push": True,
            "enabled": True,
        },
        "web_audit": {
            "channel": "web_relay",
            "relay_mode": "auto_relay",
            "provider": "chatgpt_web",
            "alias": None,
            "expected_model": "6.3 Astra Pro",
            "expected_effort": "max",
            "download_attachments": True,
            "auto_rollover": True,
            "enabled": True,
        },
    },
    "termination": {
        "max_rounds": 8,
        "min_rounds_for_completion": 1,
        "remind_after_rounds": 0,
        "require_zero_p0_and_prev_resolved": True,
        "require_zero_p1": True,
        "require_no_new_direction": True,
        "require_zero_disagreement": True,
        "require_goal_achieved": True,
        "require_evidence_for_completion": True,
        "require_dual_verdicts_for_completion": True,
        "stop_on_verdicts": ["ready_for_paper", "milestone_passed", "code_stage_complete", "pass"],
        "pause_on_ping_pong": True,
        "pause_on_strategic_fork": True,
        "pause_before_large_experiment": True,
        "pause_each_round": False,
        "carbon_p0_escalation_attempts": DEFAULT_CARBON_P0_ESCALATION_ATTEMPTS,
        "astra_p0_escalation_attempts": DEFAULT_ASTRA_P0_ESCALATION_ATTEMPTS,
        "max_tier_l_audits_per_milestone": DEFAULT_MAX_TIER_L_AUDITS_PER_MILESTONE,
        "escalation_codex_model": DEFAULT_ESCALATION_CODEX_MODEL,
        "escalation_codex_effort": DEFAULT_ESCALATION_CODEX_EFFORT,
        "perf_detour_threshold_seconds": DEFAULT_PERF_DETOUR_THRESHOLD_SECONDS,
        "perf_warning_seconds": DEFAULT_PERF_WARNING_SECONDS,
        "perf_bloat_ratio": DEFAULT_PERF_BLOAT_RATIO,
        "max_perf_detour_attempts": DEFAULT_MAX_PERF_DETOUR_ATTEMPTS,
    },
    "principles": {
        "pi_final_authority": True,
        "roadmap_anchor": "workflow/ROADMAP.md",
        "note": (
            "Antigravity (Gemini) drives breakthroughs & owns final decisions; GPT (Codex Tier-1 + "
            "ChatGPT 6.3 Astra Pro Tier-2) guards rigor against cheating, leakage, and shortcuts. Concrete P0 "
            "bugs/leaks/ledger mismatches MUST be fixed; overly conservative scope cuts may be overruled "
            "with written rationale. Every round cross-checks workflow/ROADMAP.md and may explicitly "
            "propose a ROADMAP_UPDATE if an initial framing proved too vague or flawed."
        ),
    },
}

PAPER_LOOP_DEFAULTS: dict[str, Any] = {
    "loop_type": "paper",
    "venue_tier": "tier_s",  # tier_s | tier_a | standard | thesis_cn
    "manuscript_format": "latex",  # latex | docx | markdown
    "steps": {
        "draft_and_revise": {"channel": "antigravity", "model": "Neon", "effort": "xhigh", "enabled": True},
        "codex_audit": {
            "channel": "codex",
            "model": None,
            "effort": None,
            "sandbox": "read-only",
            "enabled": False,
            "note": "Prose and manuscript style review by Codex is strictly DISABLED.",
        },
        "truth_audit": {
            "channel": "codex",
            "model": DEFAULT_CODEX_MODEL,
            "effort": "ultra",
            "sandbox": "read-only",
            "scope": "zero_context_numeric_citation_repro_only",
            "forbid_prose_edits": True,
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
                    "min_used_pct_for_redeem": 100.0,
                    "rescue_imminent_voucher_hours": 120.0,
                    "cooldown_hours": 6.0,
                    "last_chance_voucher_minutes": 30.0,
                    "last_chance_min_used_pct": 50.0,
                    "last_chance_min_natural_reset_hours": 12.0,
                },
            },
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
        "kill_argument_web": {
            "channel": "web_relay",
            "relay_mode": "auto_relay",
            "provider": "chatgpt_web",
            "alias": None,
            "expected_model": "6.3 Astra Pro",
            "expected_effort": "max",
            "download_attachments": True,
            "auto_rollover": True,
            "enabled": False,
        },
        "self_polish": {
            "channel": "antigravity",
            "model": "Neon",
            "effort": "xhigh",
            "check_ai_tone": True,
            "check_symbols_and_terms": True,
            "check_references": True,
            "check_rendered_pdf_visuals": True,
            "enabled": True,
        },
    },
    "termination": {
        "max_rounds": 16,
        "min_rounds_for_completion": 1,
        "remind_after_rounds": 0,
        "require_zero_p0_and_prev_resolved": True,
        "require_zero_p1": False,
        "require_no_new_direction": True,
        "require_zero_disagreement": True,
        "require_goal_achieved": True,
        "require_evidence_for_completion": False,
        "require_dual_verdicts_for_completion": False,
        "stop_on_verdicts": ["accept", "minor_revision", "ready_to_submit", "paper_stage_complete"],
        "pause_on_ping_pong": True,
        "pause_on_strategic_fork": True,
        "pause_each_round": False,
    },
    "expert_anchors": [],
    "offline_anchors": [],
    "reference_anchors": [],
    "target_venue": "",
    "principles": {
        "no_codex_review": True,
        "codex_read_only_truth_audit": True,
        "anti_ningba_cohesion": True,
        "rendered_pdf_visual_scan": True,
        "roadmap_anchor": "workflow/ROADMAP.md",
        "preserve_human_academic_tone": True,
        "note": (
            "Prose vs. Truth division of labor: Antigravity Neon owns all prose edits, cross-section "
            "cohesion ('不拧巴/牵一发动全身'), and misjudgment triage; Gemini Web (Neon max) audits "
            "narrative, 3-referee panel, de-AI/code-agent scars, and rendered PDF page visuals; "
            "Codex (read-only ONLY, never prose edits) audits raw-ledger numbers, 3-layer DBLP "
            "citations, and reproducibility packages; ChatGPT Web 6.3 Astra Pro Max runs optional Tier-S "
            "Kill-Argument stress-tests."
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


def save_state(root: Path, st: dict[str, Any], *, set_active: bool = True) -> Path:
    lt = st.get("loop_type") or "code"
    p = state_path(root, lt)
    p.parent.mkdir(parents=True, exist_ok=True)
    st["state_version"] = int(st.get("state_version") or 0) + 1
    st["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    daemon.atomic_write_text(p, json.dumps(st, ensure_ascii=False, indent=2) + "\n")
    if not set_active:
        return p
    daemon.atomic_write_text(
        root / "workflow" / "loop_active.json",
        json.dumps({"active_loop_type": lt, "state_file": p.name, "updated_at": st["updated_at"]}, indent=2) + "\n",
    )
    return p


def merge_codex_routing_state(
    root: Path,
    routing_result: dict[str, Any],
    *,
    loop_type: str = "code",
    expected_round: int | None = None,
    expected_loop_id: str | None = None,
    expected_state_version: int | None = None,
) -> dict[str, Any]:
    """CAS-guarded merge of routing metadata into loop_state_<type>.json without reviving terminal/reset loops (R1-15)."""
    lt = "paper" if loop_type == "paper" else "code"
    with loop_state_lock(root, lt):
        latest = load_state(root, lt)
        if not latest:
            return {}
        if latest.get("status") in TERMINAL_OR_PAUSED_STATUSES:
            return latest
        if expected_loop_id is not None and str(latest.get("loop_id") or "") != str(expected_loop_id):
            return latest
        if expected_round is not None and int(latest.get("current_round") or 0) != int(expected_round):
            return latest
        if expected_state_version is not None and int(latest.get("state_version") or 0) != int(expected_state_version):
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

def is_valid_commit_sha(sha: str | None) -> bool:
    return isinstance(sha, str) and bool(COMMIT_SHA_RE.fullmatch(sha.strip()))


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
            return sha if is_valid_commit_sha(sha) else None
    except Exception:
        pass
    return None


def _is_within_dir(path: Path, parent: Path) -> bool:
    try:
        p_real = os.path.realpath(str(path))
        par_real = os.path.realpath(str(parent))
        return os.path.commonpath([p_real, par_real]) == par_real
    except ValueError:
        return False


def _detect_other_batch_violation(path: Path, workflow_dir: Path | None, active_batch_dir: Path | None) -> bool:
    if workflow_dir is None or active_batch_dir is None:
        return False
    if _is_within_dir(path, active_batch_dir):
        return False
    if not _is_within_dir(path, workflow_dir):
        return False
    try:
        rel = Path(os.path.realpath(str(path))).relative_to(Path(os.path.realpath(str(workflow_dir))))
    except ValueError:
        return False
    return any(BATCH_DIR_RE.match(part) for part in rel.parts)


def collect_and_verify_evidence(
    evidence_paths: list[str],
    verify_pairs: list[str],
    *,
    active_batch_dir: Path | None = None,
    workflow_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Hash all referenced round artifacts/attachments, verify SHA256 digests, and bind batch locality (R1-18)."""
    expected_map: dict[str, str] = {}
    for pair in verify_pairs:
        if "=" not in pair:
            raise ValueError(f"--verify-sha256 must be PATH=HEX, got {pair!r}")
        raw_p, raw_hex = pair.rsplit("=", 1)
        norm_p = str(daemon.normalize_local_path(raw_p))
        hex_clean = raw_hex.strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", hex_clean):
            raise ValueError(f"--verify-sha256 expected 64-char hex digest, got {raw_hex!r}")
        expected_map[norm_p] = hex_clean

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
        in_active = _is_within_dir(p, active_batch_dir) if active_batch_dir is not None else True
        cross_batch = _detect_other_batch_violation(p, workflow_dir, active_batch_dir)
        records.append({
            "path": str(p),
            "name": p.name,
            "size_bytes": size,
            "sha256": digest,
            "sha256_asserted": exp is not None,
            "in_active_batch": in_active,
            "cross_batch_violation": cross_batch,
            "verified": True,
        })
    return records


# ─── Multi-Account Codex Routing Integration (R1-03/04/09/11/17) ────────────

def estimate_remaining_loop_demand(
    st: dict[str, Any],
    *,
    upcoming_round: int | None = None,
) -> float:
    lt = st.get("loop_type")
    if lt not in ("code", "paper"):
        return 0.0
    codex_step = _codex_step_for_state(st)
    if not codex_step.get("enabled", lt == "code"):
        return 0.0
    if st.get("status") in TERMINAL_OR_PAUSED_STATUSES:
        return 0.0

    max_rounds = int((st.get("termination") or {}).get("max_rounds") or 8)
    cur_round = int(upcoming_round if upcoming_round is not None else (st.get("current_round") or 0))
    rem_rounds = max(1, max_rounds - max(0, cur_round - 1))

    job_size = _codex_job_size_for_state(st)
    per_round_cost = acct_router.JOB_SIZE_COSTS.get(job_size, 0.06)
    return round(rem_rounds * per_round_cost * 1.5, 3)


def _codex_step_for_state(st: dict[str, Any]) -> dict[str, Any]:
    steps = st.get("steps") or {}
    if st.get("loop_type") == "paper":
        return steps.get("truth_audit") or {}
    return steps.get("codex_audit") or {}


def _codex_job_size_for_state(st: dict[str, Any]) -> str:
    codex_step = _codex_step_for_state(st)
    effort = str(codex_step.get("effort") or ("xhigh" if st.get("loop_type") == "paper" else "ultra")).lower()
    return acct_router.effort_to_job_size(effort)


def sync_active_loop_router_context(
    st: dict[str, Any],
    *,
    upcoming_round: int | None = None,
    accounts_root: Path | None = None,
    before_publish_hook: Callable[[], None] | None = None,
    allow_paper_truth_audit: bool = False,
) -> dict[str, Any]:
    """Publish or revoke workspace-scoped authorization in loop_contexts.json with version guard (R1-03, R1-17)."""
    lt = st.get("loop_type")
    codex_step = _codex_step_for_state(st)
    routing_cfg = codex_step.get("account_routing") or {}
    proj_root = st.get("wsl_project_root") or ""
    root = accounts_root or acct_router.get_accounts_root()

    loop_eligible = (lt == "code") or (allow_paper_truth_audit and lt == "paper")
    routing_enabled = (
        loop_eligible
        and bool(codex_step.get("enabled", lt == "code"))
        and bool(routing_cfg.get("enabled", True))
        and routing_cfg.get("mode", "auto") != "off"
    )
    status = str(st.get("status") or "")
    loop_id = str(st.get("loop_id") or "")
    state_ver = int(st.get("state_version") or 0)
    expected_demand = estimate_remaining_loop_demand(st, upcoming_round=upcoming_round) if routing_enabled else 0.0

    ctx = {
        "loop_id": loop_id,
        "state_version": state_ver,
        "project_name": st.get("project_name"),
        "wsl_project_root": proj_root,
        "loop_type": lt,
        "status": status if routing_enabled else "disabled",
        "current_round": upcoming_round if upcoming_round is not None else st.get("current_round", 0),
        "max_rounds": int((st.get("termination") or {}).get("max_rounds") or 8),
        "job_size": _codex_job_size_for_state(st),
        "expected_demand_windows": expected_demand,
        "routing_mode": routing_cfg.get("mode", "auto") if routing_enabled else "off",
        "pinned_alias": (
            routing_cfg.get("pinned_alias")
            if (routing_enabled and routing_cfg.get("mode") == "pinned")
            else None
        ),
        "backup_auto_redeem": (routing_cfg.get("backup_auto_redeem") or {}) if routing_enabled else {"enabled": False},
    }

    if root.is_dir() and proj_root:
        if before_publish_hook is not None:
            before_publish_hook()
        try:
            if (not routing_enabled) or (status in TERMINAL_OR_PAUSED_STATUSES):
                epoch = acct_router.revoke_loop_context(
                    proj_root,
                    accounts_root=root,
                    reason=status or "disabled",
                    loop_id=loop_id or None,
                    state_version=state_ver,
                )
                ctx["authorized"] = False
                ctx["applied"] = True
                ctx["auth_epoch"] = epoch
            else:
                _p, applied, epoch = acct_router.write_active_loop_context(ctx, accounts_root=root)
                ctx["applied"] = bool(applied)
                ctx["auth_epoch"] = epoch
                ctx["authorized"] = bool(applied)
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
    allow_paper_truth_audit: bool = False,
    excluded_aliases: set[str] | None = None,
    requested_model: str | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Select optimal Codex account for Code Loop (or explicit read-only Paper Truth Audit) with guarded auto-redeem."""
    lt = st.get("loop_type")
    if lt != "code" and not (allow_paper_truth_audit and lt == "paper"):
        return None, None
    codex_step = _codex_step_for_state(st)
    if not codex_step.get("enabled", lt == "code"):
        return None, None
    routing_cfg = codex_step.get("account_routing") or {}
    if not routing_cfg.get("enabled", True) or routing_cfg.get("mode") == "off":
        sync_active_loop_router_context(
            st,
            upcoming_round=upcoming_round,
            accounts_root=accounts_root,
            allow_paper_truth_audit=allow_paper_truth_audit,
        )
        return None, None
    if os.environ.get("CODEX_ROUTER_DISABLED", "").strip().lower() in ("1", "true", "yes"):
        return None, None

    ctx = sync_active_loop_router_context(
        st,
        upcoming_round=upcoming_round,
        accounts_root=accounts_root,
        allow_paper_truth_audit=allow_paper_truth_audit,
    )
    if skip_probe:
        return {"skipped": True, "loop_context": ctx}, None

    root = accounts_root or acct_router.get_accounts_root()
    if not acct_router.discover_accounts(root):
        return {"skipped": True, "reason": f"no isolated accounts under {root}", "loop_context": ctx}, None

    force_alias = routing_cfg.get("pinned_alias") if routing_cfg.get("mode") == "pinned" else None
    backup_policy = acct_router.BackupAutoRedeemPolicy.from_dict(routing_cfg.get("backup_auto_redeem"))
    proj_root = st.get("wsl_project_root")
    auth_epoch = ctx.get("auth_epoch")

    eff_model = requested_model or codex_step.get("model") or DEFAULT_CODEX_MODEL
    best, ranked, auto_ev, res_id = acct_router.pick_with_backup_auto_redeem(
        root,
        job_size=ctx["job_size"],
        force_alias=force_alias,
        use_cache=use_cache,
        backup_policy=backup_policy if (backup_policy.enabled and ctx.get("authorized") and not excluded_aliases) else None,
        expected_demand_windows=ctx["expected_demand_windows"],
        dry_run_backup=dry_run_backup,
        reserve=reserve,
        workspace_cwd=proj_root,
        expected_auth_epoch=int(auth_epoch) if auth_epoch is not None else None,
        require_free=bool(excluded_aliases),
        excluded_aliases=excluded_aliases,
        requested_model=str(eff_model) if eff_model else None,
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

def _current_skill_snapshot(loop_type: str) -> dict[str, Any] | None:
    """Return active global SKILL.md metadata + SHA-256 so running loops detect skill updates."""
    skill_name = "paper-writing-relay" if loop_type == "paper" else "research-relay-workflow"
    repo_root = Path(__file__).resolve().parents[2]
    skill_path = repo_root / "skills" / skill_name / "SKILL.md"
    if not skill_path.is_file():
        return None
    raw = skill_path.read_bytes()
    return {
        "skill_name": skill_name,
        "skill_path": str(skill_path),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "size_bytes": len(raw),
    }


def build_round_prompt_injection(
    root: Path,
    st: dict[str, Any],
    round_num: int,
    batch_info: dict[str, Any],
    codex_routing: dict[str, Any] | None = None,
    campaign: dict | None = None,
    skill_updated: dict[str, Any] | None = None,
) -> str:
    loop_type = st.get("loop_type", "code")
    prev_issues = [i for i in (st.get("open_issues") or []) if i.get("status", "open") != "resolved"]
    last_round = (st.get("rounds") or [])[-1] if st.get("rounds") else None
    roadmap_path = root / "workflow" / "ROADMAP.md"
    # Generic reviewer prompts may be relayed externally. Keep private excerpts
    # in the local plan-round path, and surface changed inputs here by digest.
    observations = relay_snapshot.capture(root, st)
    available = campaign["remaining"] if campaign else observations["budget"]["remaining"]
    if not campaign and st["termination"].get("continuous"):
        available = None

    lines: list[str] = [
        f"# Round {round_num} — {'Code & Experiment Loop' if loop_type == 'code' else 'Paper Review & Revision Loop'} Prompt Pack",
        "",
        f"- **Batch**: `{batch_info['stage']}/{batch_info['batch_name']}`",
        f"- **Loop Type**: `{loop_type}`",
        f"- **Codex Audit Enabled**: `{bool((st.get('steps') or {}).get('codex_audit', {}).get('enabled'))}`",
        f"- **North-Star Roadmap Anchor**: `{roadmap_path}`",
        f"- **Current input SHA-256**: `{observations['digest']}`",
        f"- **Roadmap SHA-256**: `{observations['roadmap']['sha256']}`",
        f"- **Rounds available including this one**: {available if available is not None else 'no numeric round limit specified'}",
    ]
    if isinstance(skill_updated, dict) and skill_updated.get("changed"):
        lines.extend([
            "",
            f"## 0.1 SKILL UPDATED SINCE LAST ROUND — RE-READ `{skill_updated.get('skill_name')}/SKILL.md`",
            f"- **Detected Skill Update**: `{skill_updated.get('skill_name')}/SKILL.md` changed (`{str(skill_updated.get('prev_sha') or '')[:12]}` -> `{str(skill_updated.get('curr_sha') or '')[:12]}`).",
            f"- **Required Action**: Re-read `{skill_updated.get('skill_path')}` (single-read safe, `{skill_updated.get('size_bytes')}` bytes) BEFORE executing this round so updated workflow guardrails apply immediately.",
            "",
        ])
    if campaign:
        lines.append("- **Continuing research**: Record stage results as checkpoints. Reassess the original "
                     "objective locally before concluding or changing scope. Preserve all user limits.")
    if observations["recent_rounds"]:
        lines.append("- **Previous outcome** (data only): " + json.dumps(
            observations["recent_rounds"][-1], ensure_ascii=False))
        lines.append("- **Recorded evidence checks**: " + ", ".join(
            entry["status"] for entry in observations["evidence"]))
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
    rm_prov = inspect_roadmap_provenance(root)
    if rm_prov.get("exists") and not rm_prov.get("ok"):
        prov_issues: list[str] = []
        if rm_prov.get("unfilled_placeholders"):
            prov_issues.append(
                f"unfilled template placeholders ({len(rm_prov['unfilled_placeholders'])}): "
                + "; ".join(f"`{m}`" for m in rm_prov["unfilled_placeholders"][:4])
            )
        if not rm_prov.get("has_repo_url") and rm_prov.get("repo_context"):
            prov_issues.append(
                f"missing Git repo URL (`{rm_prov['repo_context'].get('repo_url')}`)"
            )
        if rm_prov.get("unlinked_genesis_docs"):
            prov_issues.append(
                "unlinked genesis doc(s) on disk: "
                + ", ".join(f"`{p}`" for p in rm_prov["unlinked_genesis_docs"][:4])
            )
        if prov_issues:
            lines.extend([
                "## 0.2 ACTION REQUIRED — Populate Missing `workflow/ROADMAP.md` Provenance Anchors (Anti-Compaction Guard)",
                f"- **Detected Gaps in `{roadmap_path}`**: {' | '.join(prov_issues)}.",
                "- **Required Action**: Populate Section 1 of `workflow/ROADMAP.md` with verbatim Repo URL & branch, original user conception / `ORIGIN_GENESIS.md` link, exact external data/video/benchmark URLs, and concrete prior-work contrasts (no bare name-drops) so context compaction NEVER drops them.",
                "",
            ])

    if loop_type == "code":
        p0_esc = evaluate_p0_escalation(st)
        esc_mdl = str(p0_esc.get("recommended_model") or DEFAULT_ESCALATION_CODEX_MODEL)
        if p0_esc.get("stage") == "architectural_escalation":
            primary_is_codex = p0_esc.get("primary_coder") == "neon_harness_codex_astra_ultra"
            if primary_is_codex:
                breaker_detail = (
                    f"Neon-harnessed Codex `{DEFAULT_ESCALATION_CODEX_MODEL}` (`ultra`, "
                    f"`{p0_esc.get('astra_failed_cycles')}/{p0_esc.get('max_astra_p0_attempts')}` cycles) failed to clear P0(s)"
                )
                stop_msg = f"**STOP looping Codex `{DEFAULT_ESCALATION_CODEX_MODEL}` (`ultra`)!**"
                tried_msg = "what Neon Harness + Codex Astra already tried"
            else:
                breaker_detail = (
                    f"BOTH Carbon (`{p0_esc.get('max_carbon_p0_attempts')}` cycles) AND Neon-harnessed Codex "
                    f"`{DEFAULT_ESCALATION_CODEX_MODEL}` (`ultra`, `{p0_esc.get('astra_failed_cycles')}/{p0_esc.get('max_astra_p0_attempts')}` cycles) failed to clear P0(s)"
                )
                stop_msg = "**STOP looping Carbon OR Astra!**"
                tried_msg = "what Carbon and Astra already tried"
            lines.extend([
                "## 0.5 MANDATORY ARCHITECTURAL ESCALATION — Stop Brute-Force Patching (ChatGPT Web `6.3 Astra Pro` / Human Strategic Fork)",
                f"- **Circuit Breaker Tripped**: `{', '.join(p0_esc.get('triggers') or [])}` — {breaker_detail}: `{', '.join(p0_esc.get('stuck_p0_ids') or ['(streak)'])}`.",
                f"- **Required Action**: {stop_msg} This is now an architectural/mathematical contradiction or a moving-goalpost reviewer dispute. Neon MUST package a concise diagnostic brief (root conflict + {tried_msg} + `workflow/ROADMAP.md` north star) and either escalate to **ChatGPT Web `6.3 Astra Pro`** for architectural diagnosis OR pause for **human strategic-fork decision**.",
                "",
            ])
        elif p0_esc.get("triggered"):
            primary_is_codex = p0_esc.get("primary_coder") == "neon_harness_codex_astra_ultra"
            if primary_is_codex:
                esc_summary = (
                    f"Neon Harness + Codex `{esc_mdl}` (`ultra`) P0 repair cycles used so far: "
                    f"`{p0_esc.get('astra_failed_cycles')}/{p0_esc.get('max_astra_p0_attempts')}` — "
                    "tighten root-cause diagnosis & Surgical Harness Prompt before Stage-2 circuit breaker trips!"
                )
                prior_summary_hint = "summary of what prior Neon Harness + Astra attempts tried and why they failed/cycled"
            else:
                esc_summary = (
                    f"Carbon exceeded `{p0_esc.get('max_carbon_p0_attempts')}` failed P0 repair cycles; "
                    f"Astra cycles used so far: `{p0_esc.get('astra_failed_cycles')}/{p0_esc.get('max_astra_p0_attempts')}`; "
                    "stop looping Carbon on this P0!"
                )
                prior_summary_hint = "summary of what Carbon already tried and why it failed/cycled"
            lines.extend([
                f"## 0.5 MANDATORY P0 ANTI-STUCK ESCALATION — Neon Harness -> Codex `{esc_mdl}` (`ultra`)",
                f"- **Escalation Triggered**: `{', '.join(p0_esc.get('triggers') or [])}` ({esc_summary}).",
                f"- **Stuck / Cyclic P0 IDs**: `{', '.join(p0_esc.get('stuck_p0_ids') or ['(streak)'])}`",
                f"- **Strict Division of Labor**: **Neon STILL owns the full plan, diagnosis, architectural guardrails, and harness** — NEVER surrender strategy to Codex. Neon writes a tight Surgical Harness Prompt containing: (1) exact stuck/cyclic P0 IDs & reproduction commands, (2) {prior_summary_hint}, (3) exact Neon-approved design & allowed file whitelist, (4) hard ban on drifting from `workflow/ROADMAP.md` or deleting tests/features, (5) exact verification tests Astra must pass before returning diff + proof to Neon.",
                f"- **Harness Execution Command (`{esc_mdl}` @ `ultra`, `workspace-write`)**:",
                "  ```bash",
                f"  {p0_esc.get('command')}",
                "  ```",
                "",
            ])
        perf_det = evaluate_perf_detour(st, batch_dir=batch_info["paths"]["batch_dir"])
        if perf_det.get("stage") == "perf_detour_required":
            latest_s = float(perf_det.get("latest_local_test_seconds") or 0.0)
            thresh_s = float(perf_det.get("threshold_seconds") or DEFAULT_PERF_DETOUR_THRESHOLD_SECONDS)
            ratio_str = (
                f", `{perf_det['bloat_ratio']:.2f}x` vs baseline `{perf_det['baseline_local_test_seconds']:.1f}s`"
                if perf_det.get("bloat_ratio") is not None and perf_det.get("baseline_local_test_seconds") is not None
                else ""
            )
            lines.extend([
                "## 0.6 MANDATORY PERFORMANCE OPTIMIZATION DETOUR (`cProfile` -> Analyze -> Optimize -> Resume Main Loop)",
                f"- **Trigger**: Local code test/basic op wall-clock reached **`{latest_s:.1f}s` (`{latest_s / 60.0:.1f} min`)** >= threshold **`{thresh_s:.0f}s` (`{thresh_s / 60.0:.1f} min`)**{ratio_str} (local code execution ONLY; excludes AI coding, Codex, Web review, or planned full confirmation sweeps). Detour attempts used: `{perf_det.get('detour_attempts_used')}/{perf_det.get('max_detour_attempts')}`.",
                "- **Temporary Interrupt-and-Resume Protocol (DO NOT drift off `workflow/ROADMAP.md`)**:",
                "  1. **Insert `cProfile`**: Profile the slow local test/operation (or a representative bounded slice if full run > 20 min) and save Top-30 `cumtime` + `tottime` stats into this batch directory. Also compare wall-clock vs CPU `tottime` to catch I/O, disk/IPC, lock, subprocess, or GPU-sync waits (use `py-spy`/`perf`/`torch.profiler` for non-Python hotspots).",
                "  2. **Analyze Hotspots (Neon)**: Pinpoint true root bottlenecks (O(N^2) loops, redundant recomputation / missing cache, excessive `deepcopy`/serialization, unvectorized Python loops, GC/allocation churn, or lock/I/O thrashing).",
                "  3. **Equivalence-Preserving Optimization**: Optimize hotspots via `Neon Harness -> Codex gpt-6.3-astra @ ultra` (`workspace-write`, primary) or Neon direct edit. **STRICT SCIENTIFIC INTEGRITY BAN**: NEVER speed up by deleting tests, shrinking test coverage/seeds/horizons without approval, loosening tolerances, or short-circuiting real computation.",
                "  4. **Verify Equivalence & Record Speedup**: Re-run the exact same local test + full regression suite, confirm zero behavioral/numerical regressions, and record `--perf-detour-applied --perf-before-seconds <old> --local-test-seconds <new> --perf-profile-file <path>` in `record-round`.",
                "  5. **Resume Original Loop**: Immediately continue the interrupted main research/code loop step.",
                "- **Ready-to-Run `cProfile` Command**:",
                "  ```bash",
                f"  {perf_det.get('profile_command')}",
                "  ```",
                "",
            ])
        elif perf_det.get("stage") == "perf_escalation":
            latest_s = float(perf_det.get("latest_local_test_seconds") or 0.0)
            thresh_s = float(perf_det.get("threshold_seconds") or DEFAULT_PERF_DETOUR_THRESHOLD_SECONDS)
            lines.extend([
                "## 0.6 PERFORMANCE DETOUR ESCALATION (Stop Repeating `cProfile` — Algorithmic / Hardware Escalation)",
                f"- **Cap Reached**: Local code test/op is STILL `{latest_s:.1f}s` (`{latest_s / 60.0:.1f} min`) >= `{thresh_s:.0f}s` after `{perf_det.get('detour_attempts_used')}/{perf_det.get('max_detour_attempts')}` optimization detour(s).",
                "- **Required Action**: Do NOT loop trivial micro-optimizations again. Escalate to algorithmic redesign / NumPy-Cython-Numba-C++ vectorization (`Neon Harness -> Codex gpt-6.3-astra @ ultra`), offload heavy workload to remote `scheduler` GPU/CPU cluster, OR if profiling proves remaining cost is mathematically irreducible at current scale, document it with `--perf-irreducible-reason` (or raise `--perf-detour-threshold-seconds`) and resume the main loop.",
                "",
            ])
        elif perf_det.get("stage") == "perf_warning":
            latest_s = float(perf_det.get("latest_local_test_seconds") or 0.0)
            lines.extend([
                "## 0.6 PERFORMANCE BLOAT EARLY WARNING",
                f"- **Warning**: Local code test/op wall-clock grew to `{latest_s:.1f}s` (`{latest_s / 60.0:.1f} min`, `{perf_det.get('bloat_ratio'):.2f}x` vs baseline `{perf_det.get('baseline_local_test_seconds'):.1f}s`). Check for unintended algorithmic/serialization overhead before it crosses the `{float(perf_det.get('threshold_seconds') or DEFAULT_PERF_DETOUR_THRESHOLD_SECONDS) / 60.0:.0f}`-min mandatory `cProfile` detour threshold.",
                "",
            ])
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
            "## 2. Standard Code-Loop Audit Questions (Tier-1 Codex & Tier-2 ChatGPT 6.3 Astra Pro)",
            "1. **Previous-Issue Closure**: Are all defects/counterexamples from the previous audit genuinely resolved in code and verified on fresh runs (no shortcuts or narrative-only patches)?",
            "2. **Convergence & Main-Contribution Ablation**: Do experimental metrics show convergence, and does the core mechanism's ablation beat bare baselines and previous milestones without alternative explanations or leakage?",
            "3. **Roadmap Alignment & Next Direction**: Relative to `workflow/ROADMAP.md`, is there any remaining high-leverage next direction or necessary experiment — OR can we declare the code stage complete?",
            "4. **Dual-Model Convergence Declaration**: Explicitly state at the end of your reply:",
            "   - Severity-tagged issues: `P0` (blocking real-runtime bug/cheating/leak/ledger flaw), `P1` (important), `P2` (minor / out-of-threat-model synthetic probe)",
            "   - `new_direction_proposed`: `yes` / `no`",
            "   - `disagreement_status`: `aligned` / `minor` / `ping_pong` (flag if asking to revert something the other model intentionally changed)",
            "   - `goal_achieved`: `yes` / `no` (whether code stage can be considered complete)",
            "   - `verdict`: `code_stage_complete` | `ready_for_paper` | `milestone_passed` | `needs_targeted_fix` | `strategic_fork` | `direction_refuted`",
            "",
            "## 2.5 Scientific P0 Threat-Model Boundary & Milestone Tier-L Hard Cap (Anti-Red-Team-Drift)",
            "- **Real Scientific P0 (Blocking — MUST FIX)**: ONLY bugs, crashes, silent NaNs/wrong denominators, prompt spoilers/cheating, train/eval/split leakage, inactive claimed mechanisms (`activation_count == 0`), or protocol violations **reachable via real production code paths, real simulator outputs, or real datasets**.",
            "- **Synthetic Adversarial Tampering = MAX `P2` (Log & NEVER Block)**: Any counterexample that requires **manually editing/forging on-disk JSON/JSONL/artifact files, crafting synthetic payloads that no real pipeline code path emits, or re-signing tampered artifacts with test/offline private keys** is OUT OF THREAT MODEL for research prototypes (unless cryptographic/Byzantine security is the paper's core stated thesis). Downgrade to `P2` with a 1-line threat-model note — DO NOT add defensive anti-tamper code that bloats validators or risks breaking real runs.",
            f"- **Hard Tier-L Audit Cap (`<= {evaluate_tier_l_audit_budget(st)['cap']}` Distinct-Code-State Passes / Milestone; Used This Round: `{evaluate_tier_l_audit_budget(st)['waves_used']}/{evaluate_tier_l_audit_budget(st)['cap']}`)**:",
            "  - **Pass 1**: Full post-build Tier-L audit under the scientific threat model above.",
            "  - **Pass 2**: **DIFF-ONLY** verification of Pass-1 fixes (NEVER launch a fresh greenfield red-team hunt).",
            "  - **Pass 3 (FINAL)**: **NARROW REGRESSION-ONLY** closure check.",
            "  - **Hard Stop After Pass 3 (NO Pass 4+)**: Even if prior P0 IDs closed and fresh P0 IDs appeared, STOP local Tier-L looping immediately. Downgrade out-of-threat-model probes to `P2` so real `P0 = 0`, OR escalate genuine architectural/scope conflicts directly to **ChatGPT Web `6.3 Astra Pro`** / Human decision.",
            "- **No Defensive Over-Hardening & No Raw-CLI Bypass**: Do NOT pre-harden validators out of fear of hypothetical GPT Web boundary questions (answer out-of-scope tamper probes by stating the research threat model). Inside active loops, always dispatch Tier-L audits via `loop_controller.py run-codex` (use `--role scout` for parallel read-only scouts) so the wave cap stays enforced.",
            "",
            "## 3. PI Triage Constitution (For Antigravity Neon)",
            "- **MUST FIX** all verified real-runtime `P0` code bugs, data/eval leaks, cheating/shortcuts, numerical mismatches, and premature closures — and **ACTIVELY DOWNGRADE** synthetic disk-tamper / private-key-forgery probes to `P2` in `04_triage_decision.md`.",
            "- **PI FINAL AUTHORITY**: Antigravity (Gemini) owns breakthrough direction and final triage decisions; GPT's overly conservative scope-shrink suggestions may be overruled with written rationale in `04_triage_decision.md`.",
            "- **Strict Language Boundary**: Direct User↔Neon chat stays in Chinese, but ALL dispatched subagent tasks, Codex CLI prompts/harnesses, Web Relay prompts & handoff/fidelity dossiers (ChatGPT Web & Gemini Web), and audit outputs MUST be written in **English** (requesting replies in English).",
            "- **Web Thread Reuse-First Decision Gate**: Before EVERY web send, default to **reusing** this conversation's existing healthy canonical alias (`<project>-code-gpt`) with delta updates so `6.3 Astra Pro` does not re-read the repo from scratch; do NOT invent throwaway per-milestone aliases. Open a new tab (`new_thread`/`rollover`, noting a 1-line reason) ONLY for unrelated topics, genuine blind/zero-bias audits, length-limit/downgrade/stall, one-time account shift (then reuse that tab), or paradigm pivots where old history would actively mislead.",
            "- **Fix All P0s First Before 3-Referee / Tier-2 Review (先解决所有 P0 再送三审)**: Whenever any local/self-discovered/Codex `P0` is open (`P0 > 0`), do NOT send to Tier-2 `6.3 Astra Pro` / 3-Referee Panel yet — actively fix all P0s first directly via **Neon Harness -> Codex `gpt-6.3-astra @ ultra` (`workspace-write`)** (max 2 cycles before Stage-2 architectural escalation), re-verify to `P0 = 0`, and then immediately send to Tier-2 / 3-Referee (only exception: Stage-2 `architectural_escalation` after 2 failed Astra cycles).",
            "",
            "## 4. Pre-Live-Experiment & Post-Build Mandatory Audit Gate (Hard Anti-Bypass Rule)",
            "- **Plan Review != Code Review**: A prior blueprint/plan review NEVER waives post-build code audit once implementation is written.",
            "- **Quantified Anti-Skip Line**: NEVER skip external review when changed code lines >= `300` (or >= `150` touching core/runner/eval files), even when unit tests pass 100%.",
            "- **Mandatory Gate Before Launching Paid/Large Live Experiments**: Run `loop_controller.py check-pre-experiment <project_root> --experiment-tier <pilot|confirmation|large_sweep>` before burning live LLM/CLI/GPU runs (requires post-build external audit on current `HEAD` for `pilot`, and BOTH Codex `tier1` + ChatGPT Web `6.3 Astra Pro` `tier2` post-build audits on frozen `HEAD` for `confirmation`/`large_sweep`).",
            "- **Mandatory Pre-Launch Scale-Safety Tri-Audit (`> 1` Account OR `>= 2` CLI Threads)**: Before launching ANY large-scale task using `> 1` account or `>= 2` concurrent CLI threads, ALWAYS audit **(1) Code Efficiency** (hot loops/cProfile/idempotent resume), **(2) Network Traffic Leakage** (prompt/context bloat, base64/image blobs, uncapped retries/missing timeouts, per-worker redundant fetches), and **(3) Disk Space Abuse** (free disk >= 15 GB, no per-run repo/data duplication, bounded log/checkpoint size), then run `loop_controller.py check-scale-safety` -> `record-scale-audit` -> `check-pre-experiment --accounts <A> --cli-threads <T>`.",
        ])
        pf_rec = st.get("plan_fidelity_audit") if isinstance(st.get("plan_fidelity_audit"), dict) else None
        if pf_rec and pf_rec.get("all_passed"):
            pf_head = str(pf_rec.get("head_sha") or "")[:9]
            pf_act = pf_rec.get("mechanism_activations")
            pf_web = "web_reviewed=yes" if pf_rec.get("web_reviewed") else "awaiting_web_review"
            pf_diff = _git_code_diff_stats(root, str(pf_rec.get("head_sha") or "")) if pf_rec.get("head_sha") else {"changed_code_lines": 0, "dirty_code_lines": 0, "changed_code_files": []}
            pf_mat, pf_sens, pf_lines = _plan_fidelity_diff_assessment(pf_diff)
            pf_dirty = int(pf_diff.get("dirty_code_lines") or 0)
            if pf_mat or pf_dirty > 0:
                sens_note = f", sensitive={pf_sens[:3]}" if pf_sens else ""
                pf_status_line = (
                    f"STALE AFTER CODE CHANGE (+{pf_lines} code lines / +{pf_dirty} dirty since `{pf_head}`{sens_note}) — "
                    f"re-run local Plan-Fidelity & Anti-Cheating audit + `record-fidelity-audit` on current `HEAD`!"
                )
            elif pf_lines > 0:
                pf_status_line = (
                    f"VERIFIED on `{pf_head}` (`{pf_web}`, `mechanism_activations={pf_act}`, "
                    f"`baseline_beat_ok={pf_rec.get('baseline_beat_ok')}`; +{pf_lines} minor non-core lines tolerated)"
                )
            else:
                pf_status_line = (
                    f"VERIFIED on `{pf_head}` (`{pf_web}`, `mechanism_activations={pf_act}`, "
                    f"`baseline_beat_ok={pf_rec.get('baseline_beat_ok')}`, `dossier={pf_rec.get('dossier_file')}`)"
                )
        elif pf_rec:
            pf_status_line = (
                f"INCOMPLETE/FAILED on `{str(pf_rec.get('head_sha') or '')[:9]}` "
                f"(`plan_compared_ok={pf_rec.get('plan_compared_ok')}`, `no_cheating_ok={pf_rec.get('no_cheating_ok')}`, "
                f"`mechanism_active_ok={pf_rec.get('mechanism_active_ok')}`, `mechanism_activations={pf_rec.get('mechanism_activations')}`, "
                f"`baseline_beat_ok={pf_rec.get('baseline_beat_ok')}`, `primary_gain={pf_rec.get('primary_metric_gain')}`)"
            )
        else:
            pf_status_line = "NOT YET RECORDED on this loop"
        lines.extend([
            "",
            "## 4.1 Two-Tier Plan-Fidelity, Anti-Cheating & Full-Baseline Dominance Gate",
            f"- **Current Plan-Fidelity Status**: {pf_status_line}",
            "- **Calibrated Role Split**: **Codex `gpt-6.3-astra @ ultra`** owns ALL routine code debugging, test/P0 fixes, AND full-repo line-by-line anti-cheating inspection (Web Pro cannot see every local file). **ChatGPT Web `6.3 Astra Pro` (max)** owns deep research/experimental analysis, compromise judgment, and proposing >=2 concrete architectural/methodological solutions (plus Stage-2 escalation ONLY when a conflict survives 2 Codex repair cycles).",
            "- **Tier-L (Fast 2-Min Local Check — Every Major Change `>= 300` code lines or `>= 150` core/prompt/eval lines, OR suspiciously good results)**: Neon + read-only Codex check (1) `ROADMAP.md` alignment (encourage evidence-backed **Good Drift** when logged; ban silent **Bad Drift**), (2) raw Prompt/Harness/Eval code for answer spoilers or Track-2 isomorphism, (3) **at least 1 real raw input prompt + output trace** & core mechanism `activation_count > 0`. Do NOT block 20 min on Web Pro for pure refactors/bugfixes.",
            "- **Full-Baseline Dominance Gate (禁子集臂错觉 — 发大规模确认实验/冻结签字前必验全臂净提升)**: Subset-arm dev runs are fine for fast iteration, **BUT BEFORE requesting freeze sign-off (`code_stage_complete`) OR launching ANY `confirmation`/`large_sweep`**, you MUST evaluate the **COMPLETE baseline matrix on the SAME frozen `HEAD` dev split** — including (1) prior-version / ablated parent baseline (e.g. 1D `horizontal_only`), (2) simple/unassisted control (e.g. `flat_base`), (3) trivial/random floor, and (4) strong control — and prove genuine positive improvement on the **primary headline metric** (never celebrate secondary metrics or subset-arm wins while losing on headline net utility to prior-version or simple baselines!).",
            "- **Tier-W (Dossier + Push + ChatGPT Web `6.3 Astra Pro` Analysis — True Milestones or P0-Clean Poor Results)**: Required at **(a) first-green / initial pilot**, **(b) first target achievement**, **(c) poor/zero-gain results after local code P0s are cleared (`P0=0`)**, **(d) substantive method/benchmark/scope pivot**, OR **(e) before `n=5`/frozen confirmation sweeps or paper writing**. Write `05_plan_fidelity_and_integrity_audit.md`, commit & push, record via:",
            "  `loop_controller.py record-fidelity-audit <project_root> --plan-compared-ok --no-cheating-ok --mechanism-active-ok --mechanism-activations <N> --baseline-beat-ok --primary-metric <metric> --method-score <M> --best-baseline-score <B> --baseline-arms \"<arm1,arm2,...>\" --dossier-file <dossier.md> [--trace-file <trace.jsonl>] [--web-reviewed]`",
            "  and verify `loop_controller.py check-plan-fidelity <project_root>` exits `0` (minor `<= 50`-line non-core tweaks like timeout/logging do not invalidate a verified Web Pro sign-off, whereas any edit in core/prompt/eval/llm files or `> 50` lines invalidates it).",
        ])
    else:
        expert_anchors = st.get("expert_anchors") or []
        offline_anchors = st.get("offline_anchors") or []
        anchors = st.get("reference_anchors") or []
        total_dist_anchors = len(expert_anchors) + len(offline_anchors) + len(anchors)
        venue = st.get("target_venue") or "(unspecified target venue / degree thesis)"
        venue_tier = st.get("venue_tier") or "tier_s"
        ms_fmt = st.get("manuscript_format") or "latex"
        truth_step = (st.get("steps") or {}).get("truth_audit") or {}
        truth_enabled = bool(truth_step.get("enabled", True))
        kill_step = (st.get("steps") or {}).get("kill_argument_web") or {}
        kill_enabled = bool(kill_step.get("enabled", False))
        open_p0s_paper = [
            it for it in prev_issues if str(it.get("severity") or "P0").strip().upper() == "P0"
        ]
        prev_rounds_paper = list(st.get("rounds") or [])
        last_round_p0_paper = int(prev_rounds_paper[-1].get("p0_count") or 0) if prev_rounds_paper else 0
        if open_p0s_paper or last_round_p0_paper > 0:
            lines.extend([
                "## 0.5 FIX ALL OPEN P0s FIRST BEFORE 3-REFEREE PANEL (先解决所有已知 P0 再送三审)",
                f"- **Unresolved P0s detected**: `open_p0_ledger={len(open_p0s_paper)}`, `last_round_p0={last_round_p0_paper}`.",
                "- **Fix-First Workflow (不带着 P0 送三审)**: Do NOT send to Mode A1 (Simulated Top-Venue 3-Referee Panel / 三审) or Mode B3 (Kill-Argument) yet, and do NOT pause — immediately resolve ALL known P0s first:",
                "  - **Prose / LaTeX / citation / cohesion P0s**: Neon fixes directly & verifies;",
                "  - **Code / experiment / plotting / repro-script P0s**: fix directly via **Neon Harness -> Codex `gpt-6.3-astra @ ultra` (`workspace-write`)** (never let Codex edit manuscript prose).",
                "- Once all P0s are fixed and verified (`P0 = 0`, `loop_controller.py check-three-referee <project_root> --loop-type paper` exits `0`), **immediately launch 3-Referee Panel (三审)**.",
                "",
            ])
        lines.extend([
            "## 1. Paper-Loop Constraints & Prose-vs-Truth Division of Labor",
            f"- **Target Venue / Standard**: {venue} (`venue_tier={venue_tier}`, `format={ms_fmt}`)",
            "- **Codex Prose/Style Review**: **DISABLED** (manuscript prose & layout review route strictly to Gemini Web Neon Max / Antigravity Neon; Codex MUST NEVER edit prose).",
            f"- **Zero-Context Read-Only Truth Audit (Codex)**: `{'ENABLED (read-only numeric/citation/repro only)' if truth_enabled else 'DISABLED'}`",
            f"- **Kill-Argument Adversarial Gate (ChatGPT 6.3 Astra Pro Web)**: `{'ENABLED' if kill_enabled else 'ON-DEMAND (tier_s pre-submission)'}`",
            f"- **Distribution Anchors (Target: 1–2 Experts + 4–8 Offline Data, ≥5 total)**: `experts={len(expert_anchors)}`, `offline_data={len(offline_anchors)}`, `overlays={len(anchors)}`",
        ])
        if expert_anchors:
            lines.append("- **Expert Anchors (1–2 gold-standard exemplars)**:")
            for a in expert_anchors:
                lines.append(f"  - `{a}`")
        if offline_anchors:
            lines.append("- **Offline Data Anchors (4–8 strong related papers defining distribution support)**:")
            for a in offline_anchors:
                lines.append(f"  - `{a}`")
        if anchors:
            lines.append("- **Reference / House-Style / Advisor Anchors**:")
            for a in anchors:
                lines.append(f"  - `{a}`")
        if total_dist_anchors < 5:
            lines.append(
                "- **Anchor Coverage Reminder**: Fewer than 5 distribution anchors are configured; before major drafting/restructuring, first decompose the project into **3–4 specific sub-categories** (never just 1 broad umbrella), mine prior GPT-6.3 Astra Pro / Gemini discussions **AND** run fresh web searches for every sub-category to build `paper/DISTRIBUTION_PROFILE.md` (1–2 Experts + 4–8 strong Offline Data, quality over quantity)."
            )
        if not campaign:
            lines.append(
                "- Verify the full objective, including claims, citations and rendered PDF. Execute feasible proposals now. "
                "Respect user-defined limits, real decisions, explicit reminders and required experiment confirmation."
            )
        lines.append(
            "- **Origin Genesis Soul Check**: Preserve the project's first-principles intellectual lineage & co-created human–AI sparks distilled in `paper/ORIGIN_GENESIS.md` (excavated across early local docs, Antigravity chat transcripts, AND same-project ChatGPT Web / Gemini Web ideation threads — capturing both user intuitions and AI-co-evolved conceptual leaps) so multi-round revisions never sand the paper down into a soulless template imitation — while keeping ideation sparks clearly separated from verified empirical claims."
        )
        lines.append(
            "- **Distribution Support Rule**: Innovate freely *within* the anchor distribution; anything NONE of the anchors do (e.g., `.py` filenames, internal version/hash dumps, defensive audit disclaimers) is **OOD-forbidden**; anything most anchors include that we lack must be flagged explicitly as a structural gap (`<!-- DATA_NEEDED -->`)."
        )
        lines.append(
            "- **Fix All P0s Before 3-Referee Panel (先改好所有已知 P0 再送三审)**: Always fix and verify ALL self-discovered, local-check, and Track B P0 defects (`P0 = 0`, zero unresolved `<!-- DATA_NEEDED -->` / `% [VERIFY]` slots) BEFORE sending to Mode A1 (3-Referee Panel / 三审) or Mode B3 (Kill-Argument). For code/experiment/script P0s, dispatch directly via **Neon Harness -> Codex `gpt-6.3-astra @ ultra` (`workspace-write`)**; for prose/LaTeX P0s, Neon fixes directly (never let Codex edit manuscript prose). Confirm `loop_controller.py check-three-referee <project_root> --loop-type paper` exits `0`, then immediately launch 3-referee review."
        )
        lines.append(
            "- **3-Tier Media & Bandwidth Hygiene**: Routine web review rounds MUST upload **text-only `.tex` or source `.md` (NO images/heavy PDFs)**; bulk local image/figure audits (`> 3–5` images) MUST run in a short-lived isolated subagent on 96–110 DPI JPEGs returning plain text only (never keep raw PNGs in long-running main context); compiled PDF page-by-page visual scans run ONLY 1–2 times (core freeze & final pre-submission) using a 150 DPI compressed review PDF."
        )
        lines.extend([
            "",
            "## 2. Mandatory Previous-Review Resolution Check (Injected into Gemini Web Neon Max Prompt)",
        ])
        if prev_issues:
            lines.append(
                "Verify item-by-item whether every previous review issue has been cleanly resolved WITHOUT introducing new typos, broken cross-references, or '拧巴' narrative seams:"
            )
            lines.append("")
            for idx, item in enumerate(prev_issues, 1):
                iid = item.get("id") or f"R{idx}"
                sev = item.get("severity") or "P0"
                lines.append(f"- **[{iid} | {sev}]** {item.get('summary', '')}")
        else:
            lines.append("First review round in this paper loop. Perform a comprehensive venue-calibrated audit against `workflow/ROADMAP.md` and reference anchors.")

        lines.extend([
            "",
            "## 3. Standard Paper-Loop Review Checklist (Gemini Web Neon Max + Read-Only Truth Audit)",
            "1. **Substantive Logic & Claims**: Are all claims strictly supported by verified raw tables/figures and aligned with `workflow/ROADMAP.md` (no overclaim, no missing baseline)?",
            "2. **Anti-拧巴 & Cross-Section Cohesion ('牵一发动全身')**: Verify chapter progression, unified terminology (Wikipedia/domain conventions), symbol hygiene (zero full/half-width mix), and synchronized Abstract/Intro/Conclusion/Appendix updates.",
            "3. **De-AI & Code-Agent-Scar Magnifying Glass**: Flag defensive audit/disclaimer prose, leaked script/version/hash artifacts, AI clichés, and non-academic brackets (`【】`/`「」`).",
            "4. **Rendered PDF Visual Scan & 3-Layer Citations**: Inspect compiled PDF pages for font/whitespace/layout/glyph defects; verify every citation exists, has canonical DBLP/CrossRef metadata, and genuinely supports its citing sentence.",
            "5. **Convergence Declaration**: Explicitly state at the end of your reply:",
            "   - Severity-tagged findings: `P0` (blocking flaw), `P1` (important), `P2` (minor polish)",
            "   - `new_direction_proposed`: `yes` / `no`",
            "   - `disagreement_status`: `aligned` / `minor` / `ping_pong`",
            "   - `goal_achieved`: `yes` / `no` (whether manuscript is ready to submit / finalize)",
            "   - `verdict`: `paper_stage_complete` | `ready_to_submit` | `minor_revision` | `major_revision` | `strategic_fork`",
            "",
            "## 4. Author Triage Rule (For Antigravity Neon)",
            "- **Strict Language Boundary**: Direct User↔Neon chat stays in Chinese, but ALL dispatched subagent prompts, Codex read-only verification prompts, and Gemini Web / ChatGPT Web review prompts & handoff briefs MUST be written in **English** (requesting replies in English; only `thesis_cn` manuscript body prose itself remains Chinese).",
            "- **Web Thread Reuse-First Decision Gate**: Default to **reusing** this conversation's existing healthy `<project>-paper-gemini` / `<project>-paper-gpt` tab across follow-up rounds; open a new tab (`new_thread`/`rollover`, noting a 1-line reason) ONLY for genuine blind 3-referee / Kill-Argument audits, length-limit/stall/downgrade, or an intentional one-time account shift.",
            "- Classify every external critique into `TRUE_DEFECT` / `MISSING_EXPOSITION` / `REVIEWER_MISJUDGMENT` / `OVER_CONSERVATIVE_VETO` against primary local code/data before editing.",
            "- Fix all valid `P0` and accepted `P1` items cohesively (never breaking global flow) and log item-by-item closure in `04_revision_log.md`.",
        ])

    lines.extend([
        "",
        "## True While-Loop Stop Rule",
        "After every result and on every wake, check the current ledger, evidence, scope, "
        "pending work and remaining budget. Reassess the original objective before closing it.",
        "If an authorized next step remains, set `new_direction_proposed` to `yes` and "
        "`goal_achieved` to `no`. The owner must resume existing work or execute that step "
        "with a fresh round brief. A milestone alone cannot close a continuing objective.",
        "Honor user stops and hard limits. Record unavoidable decisions or dependencies as "
        "holds. Only report completion after verifying the requested deliverables and checking "
        "that no useful in-scope work remains.",
    ])
    return "\n".join(lines).strip() + "\n"


def _issue_family_tokens(item: dict[str, Any]) -> tuple[str | None, set[str]]:
    fam_raw = str(item.get("category") or item.get("family") or "").strip().lower()
    fam = fam_raw or None
    text = " ".join(
        str(item.get(k) or "")
        for k in ("category", "family", "file", "module", "component", "summary")
    )
    tokens: set[str] = set()
    for m in re.findall(r"[a-zA-Z][a-zA-Z0-9_]{2,}", text.lower()):
        if m not in _P0_FAMILY_STOPWORDS:
            tokens.add(m)
            if "_" in m:
                for sub in m.split("_"):
                    if len(sub) >= 3 and sub not in _P0_FAMILY_STOPWORDS:
                        tokens.add(sub)
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", text):
        if len(run) == 2:
            if run not in _P0_FAMILY_STOPWORDS:
                tokens.add(run)
        else:
            for i in range(len(run) - 1):
                bg = run[i : i + 2]
                if bg not in _P0_FAMILY_STOPWORDS:
                    tokens.add(bg)
    return fam, tokens


def _same_bug_class(
    fam_a: str | None,
    toks_a: set[str],
    fam_b: str | None,
    toks_b: set[str],
) -> bool:
    if fam_a and fam_b and fam_a == fam_b:
        return True
    if not toks_a or not toks_b:
        return False
    inter = toks_a & toks_b
    if len(inter) < 2:
        return False
    min_sz = min(len(toks_a), len(toks_b))
    return len(inter) >= 3 or (len(inter) / max(1, min_sz)) >= 0.40


def _is_codex_primary_coder(st: dict[str, Any] | None) -> bool:
    """Return True when Code Loop primary implementation is Neon Harness + Codex (default since gpt-6.3-astra)."""
    if not isinstance(st, dict):
        return True
    impl = (st.get("steps") or {}).get("implement_and_run") or {}
    if not isinstance(impl, dict) or not impl:
        return False
    ch = str(impl.get("channel") or "").strip().lower()
    mdl = str(impl.get("model") or "").strip().lower()
    if ch == "codex":
        return True
    if ch == "antigravity" or mdl in ("carbon", "neon") or mdl.startswith("gemini"):
        return False
    return "gpt-" in mdl or "astra" in mdl or "codex" in mdl


def evaluate_tier_l_audit_budget(st: dict[str, Any] | None) -> dict[str, Any]:
    """Evaluate per-milestone Tier-L audit wave budget (Code Loop only; default cap = 3 distinct code states)."""
    if not isinstance(st, dict) or st.get("loop_type") != "code":
        return {
            "enabled": False,
            "cap": DEFAULT_MAX_TIER_L_AUDITS_PER_MILESTONE,
            "waves_used": 0,
            "remaining_waves": DEFAULT_MAX_TIER_L_AUDITS_PER_MILESTONE,
            "cap_reached": False,
            "trailing_p0_rounds": 0,
            "next_wave_index": 1,
            "next_wave_scope": "N/A",
            "waves": [],
        }
    term = st.get("termination") or {}
    cap = max(1, int(term.get("max_tier_l_audits_per_milestone") or DEFAULT_MAX_TIER_L_AUDITS_PER_MILESTONE))
    cur_round = int(st.get("current_round") or 0)
    active_batch = st.get("active_batch")
    tracker = st.get("tier_l_audit_tracker")
    active_waves: list[dict[str, Any]] = []
    if isinstance(tracker, dict):
        same_round = int(tracker.get("round") or 0) == cur_round
        same_batch = (tracker.get("active_batch") or None) == (active_batch or None)
        if same_round and same_batch and isinstance(tracker.get("waves"), list):
            active_waves = [w for w in tracker["waves"] if isinstance(w, dict)]

    trailing_p0_rounds = 0
    for r in reversed(list(st.get("rounds") or [])):
        if int(r.get("p0_count") or 0) > 0:
            trailing_p0_rounds += 1
        else:
            break

    waves_used = len(active_waves)
    remaining = max(0, cap - waves_used)
    cap_reached = waves_used >= cap
    next_idx = waves_used + 1
    if cap_reached:
        scope = (
            f"CAP_REACHED ({waves_used}/{cap}) — STOP local Tier-L looping! Downgrade synthetic "
            "disk-tamper/private-key probes to P2 or escalate real conflicts to ChatGPT Web 6.3 Astra Pro / Human."
        )
    elif next_idx == 1:
        scope = f"Pass 1/{cap} — full post-build Tier-L audit (real-runtime bugs/cheating/leakage only; synthetic tamper probes = max P2)"
    elif next_idx < cap:
        scope = f"Pass {next_idx}/{cap} — DIFF-ONLY verification of prior fixes (DO NOT launch a fresh greenfield red-team hunt)"
    else:
        scope = f"FINAL Pass {next_idx}/{cap} — NARROW REGRESSION-ONLY closure check (no fresh out-of-scope P0 hunts)"

    return {
        "enabled": True,
        "cap": cap,
        "waves_used": waves_used,
        "remaining_waves": remaining,
        "cap_reached": cap_reached,
        "trailing_p0_rounds": trailing_p0_rounds,
        "next_wave_index": next_idx,
        "next_wave_scope": scope,
        "waves": active_waves,
    }


def evaluate_p0_escalation(st: dict[str, Any]) -> dict[str, Any]:
    """Anti-stuck P0 escalation & circuit breaker (Code Loop ONLY; NEVER Paper Loop).

    Default mode (`Neon Harness + Codex gpt-6.3-astra @ ultra` primary coder):
      - Round 1 (P0 discovered): `normal` — Neon writes the Surgical Harness Prompt and dispatches
        Codex `gpt-6.3-astra` (`ultra`, `workspace-write`) directly.
      - After 1 failed Astra cycle or cyclic reopen (`codex_astra_ultra`): tightened Neon Harness
        warning (1/2 cycles used, 1 repair cycle remaining before circuit breaker).
      - After >=2 failed Astra cycles (`architectural_escalation`): trips a hard `strategic_fork`
        pause so Neon escalates to ChatGPT Web `6.3 Astra Pro` (`max`) architectural diagnosis or
        human decision.

    Legacy Carbon mode (explicit `--code-model Carbon` or legacy `implement_and_run.channel == "antigravity"`):
      - Stage 0 (`normal`): Carbon `/swarm` handles up to 2 P0 repair cycles.
      - Stage 1 (`codex_astra_ultra`): After >=2 failed Carbon cycles, escalate via Neon Harness
        to Codex `gpt-6.3-astra` (`ultra`, `workspace-write`).
      - Stage 2 (`architectural_escalation`): After >=2 failed Astra cycles, trip `strategic_fork`.
    """
    loop_type = st.get("loop_type")
    term = st.get("termination") or {}
    primary_codex = _is_codex_primary_coder(st)
    max_attempts = max(1, int(term.get("carbon_p0_escalation_attempts") or DEFAULT_CARBON_P0_ESCALATION_ATTEMPTS))
    max_astra_attempts = max(1, int(term.get("astra_p0_escalation_attempts") or DEFAULT_ASTRA_P0_ESCALATION_ATTEMPTS))
    max_tier_l_cap = max(1, int(term.get("max_tier_l_audits_per_milestone") or DEFAULT_MAX_TIER_L_AUDITS_PER_MILESTONE))
    tier_l_budget = evaluate_tier_l_audit_budget(st)
    esc_model = str(term.get("escalation_codex_model") or DEFAULT_ESCALATION_CODEX_MODEL)
    esc_effort = str(term.get("escalation_codex_effort") or DEFAULT_ESCALATION_CODEX_EFFORT)
    wsl_root = str(st.get("wsl_project_root") or "<wsl_project_root>")
    harness_cmd = (
        f'python3 "$HOME/.aris/relay-dir/loop_controller.py" run-codex "{wsl_root}" '
        f'--loop-type code --sandbox workspace-write --model {esc_model} --effort {esc_effort} '
        f'--prompt-file "<neon_astra_harness_prompt.md>" -o "<codex_astra_fix_report.md>"'
    )

    base_res: dict[str, Any] = {
        "triggered": False,
        "stage": "normal",
        "loop_type": loop_type,
        "primary_coder": "neon_harness_codex_astra_ultra" if primary_codex else "carbon_swarm",
        "max_carbon_p0_attempts": 0 if primary_codex else max_attempts,
        "max_astra_p0_attempts": max_astra_attempts,
        "max_tier_l_audits_per_milestone": max_tier_l_cap,
        "tier_l_waves_used": tier_l_budget["waves_used"],
        "tier_l_cap_reached": tier_l_budget["cap_reached"],
        "consecutive_p0_rounds": 0,
        "failed_carbon_cycles": 0,
        "astra_failed_cycles": 0,
        "triggers": [],
        "reasons": [],
        "stuck_p0_ids": [],
        "recommended_fixer": "codex_workspace_write" if (loop_type == "code" and primary_codex) else None,
        "recommended_model": esc_model if (loop_type == "code" and primary_codex) else None,
        "recommended_effort": esc_effort if (loop_type == "code" and primary_codex) else None,
        "recommended_sandbox": "workspace-write" if (loop_type == "code" and primary_codex) else None,
        "harness_owner": "Neon",
        "escalate_to_web_or_human": False,
        "trigger_strategic_fork": False,
        "command": harness_cmd if (loop_type == "code" and primary_codex) else None,
    }
    if loop_type != "code":
        return base_res

    rounds = list(st.get("rounds") or [])
    if not rounds:
        return base_res

    open_p0s = [
        item for item in (st.get("open_issues") or [])
        if str(item.get("severity") or "").upper() == "P0" and item.get("status", "open") != "resolved"
    ]
    cur_round = int(rounds[-1].get("round") or len(rounds))
    cur_p0_count = int(rounds[-1].get("p0_count") or 0)
    if cur_p0_count == 0 and not open_p0s:
        return base_res

    # Consecutive trailing rounds ending with P0 > 0
    trailing_p0_rounds: list[dict[str, Any]] = []
    for r in reversed(rounds):
        if int(r.get("p0_count") or 0) > 0:
            trailing_p0_rounds.append(r)
        else:
            break
    trailing_p0_rounds.reverse()
    p0_streak = len(trailing_p0_rounds)

    # Historical P0 occurrences & resolved P0 signatures across rounds
    hist_p0s: list[tuple[int, dict[str, Any], str | None, set[str]]] = []
    resolved_by_round: dict[str, int] = {}
    for r in rounds:
        rnum = int(r.get("round") or 0)
        for rid in (r.get("resolved_ids") or []):
            resolved_by_round[str(rid)] = rnum
        for item in (r.get("added_issues") or []):
            if str(item.get("severity") or "").upper() == "P0":
                fam, toks = _issue_family_tokens(item)
                hist_p0s.append((rnum, item, fam, toks))

    resolved_p0_sigs: list[tuple[int, str, str | None, set[str]]] = []
    for rnum, item, fam, toks in hist_p0s:
        iid = str(item.get("id") or "")
        res_r = resolved_by_round.get(iid)
        if res_r is not None:
            resolved_p0_sigs.append((res_r, iid, fam, toks))

    triggers: list[str] = []
    reasons: list[str] = []
    stuck_ids: set[str] = set()
    max_persistent_cycles = 0
    trigger_threshold = 1 if primary_codex else max_attempts

    # 1. Persistent open P0 ID across >= trigger_threshold fix cycles
    for item in open_p0s:
        iid = str(item.get("id") or "")
        opened_r = int(item.get("opened_round") or cur_round)
        failed_cycles = cur_round - opened_r
        max_persistent_cycles = max(max_persistent_cycles, failed_cycles)
        if failed_cycles >= trigger_threshold:
            if "persistent_p0_id" not in triggers:
                triggers.append("persistent_p0_id")
            stuck_ids.add(iid)
            reasons.append(
                f"P0 '{iid}' opened in round {opened_r} remains unresolved at round {cur_round} "
                f"({failed_cycles} failed fix cycle(s) >= {trigger_threshold})"
            )

    # 2. Reopened / cyclic P0 (same ID or same bug class was resolved earlier, then came back as P0!)
    for item in open_p0s:
        iid = str(item.get("id") or "")
        opened_r = int(item.get("opened_round") or cur_round)
        fam, toks = _issue_family_tokens(item)
        for res_r, prev_id, prev_fam, prev_toks in resolved_p0_sigs:
            if opened_r > res_r and (
                (iid and iid == prev_id) or _same_bug_class(fam, toks, prev_fam, prev_toks)
            ):
                if "reopened_or_cyclic_p0" not in triggers:
                    triggers.append("reopened_or_cyclic_p0")
                stuck_ids.add(iid)
                reasons.append(
                    f"Cyclic P0 '{iid}' (round {opened_r}) re-triggered previously resolved P0 '{prev_id}' (resolved round {res_r})"
                )
                break

    # 3. Same-class P0 recurring across >= trigger_threshold + 1 distinct rounds
    for item in open_p0s:
        iid = str(item.get("id") or "")
        opened_r = int(item.get("opened_round") or cur_round)
        fam, toks = _issue_family_tokens(item)
        matched_rounds: set[int] = set(range(opened_r, cur_round + 1))
        for rnum, h_item, h_fam, h_toks in hist_p0s:
            if _same_bug_class(fam, toks, h_fam, h_toks):
                matched_rounds.add(rnum)
        if len(matched_rounds) >= trigger_threshold + 1:
            if "same_class_p0_cluster" not in triggers:
                triggers.append("same_class_p0_cluster")
            stuck_ids.add(iid)
            fixer_label = f"Codex {esc_model} ({esc_effort})" if primary_codex else "Carbon"
            reasons.append(
                f"Same-class P0 family around '{iid}' recurred across {len(matched_rounds)} distinct rounds "
                f"{sorted(matched_rounds)} (>= {trigger_threshold} failed {fixer_label} cycle(s))"
            )

    # 4. Consecutive P0 round streak >= trigger_threshold + 1 (catches rotating whack-a-mole P0s A->B->C)
    if p0_streak >= trigger_threshold + 1:
        if "consecutive_p0_round_streak" not in triggers:
            triggers.append("consecutive_p0_round_streak")
        for item in open_p0s:
            if item.get("id"):
                stuck_ids.add(str(item["id"]))
        reasons.append(
            f"{p0_streak} consecutive rounds ended with P0 > 0 "
            f"({p0_streak - 1} consecutive fix cycle(s) failed to clear P0s)"
        )

    # 4b. Rotating new-ID whack-a-mole P0s: prior P0s were closed while brand-new P0 IDs were minted
    if p0_streak >= 2:
        prior_closed_in_streak = any(bool(r.get("resolved_ids")) for r in trailing_p0_rounds[1:])
        new_p0_minted_in_streak = any(
            any(str(it.get("severity") or "").upper() == "P0" for it in (r.get("added_issues") or []))
            for r in trailing_p0_rounds[1:]
        )
        if prior_closed_in_streak and new_p0_minted_in_streak:
            if "rotating_new_p0_whack_a_mole" not in triggers:
                triggers.append("rotating_new_p0_whack_a_mole")
            for item in open_p0s:
                if item.get("id"):
                    stuck_ids.add(str(item["id"]))
            reasons.append(
                f"Whack-a-mole P0 churn across {p0_streak} consecutive rounds: previous P0 IDs were closed "
                "while brand-new P0 IDs were opened (counts against the milestone Tier-L cap; verify "
                "scientific P0 threat-model boundary and downgrade synthetic disk-tamper probes to P2)."
            )

    # Count Astra failed cycles in current P0 sequence
    explicit_astra_failures = sum(
        1 for r in trailing_p0_rounds if str(r.get("fixer") or "").strip().lower() == "codex_astra_ultra"
    )
    explicit_carbon_failures = sum(
        1 for r in trailing_p0_rounds if str(r.get("fixer") or "").strip().lower() == "carbon"
    )
    prior_astra_stage_rounds = 0
    for idx_r, r in enumerate(trailing_p0_rounds[:-1]):
        if str(r.get("p0_escalation_stage") or "") in ("codex_astra_ultra", "architectural_escalation"):
            prior_astra_stage_rounds = len(trailing_p0_rounds) - 1 - idx_r
            break
    if primary_codex:
        # Under Neon Harness + Codex gpt-6.3-astra primary coding, every post-discovery P0 repair round
        # (not explicitly tagged as legacy carbon) is an Astra repair cycle.
        non_carbon_repair_rounds = sum(
            1 for r in trailing_p0_rounds[1:] if str(r.get("fixer") or "").strip().lower() != "carbon"
        )
        persistent_non_carbon = max(0, max_persistent_cycles - explicit_carbon_failures)
        astra_failed_cycles = max(
            explicit_astra_failures,
            prior_astra_stage_rounds,
            non_carbon_repair_rounds,
            persistent_non_carbon,
        )
        failed_carbon_cycles = explicit_carbon_failures
    else:
        overflow_astra_cycles = max(0, max(p0_streak - 1, max_persistent_cycles) - max_attempts)
        astra_failed_cycles = max(explicit_astra_failures, prior_astra_stage_rounds, overflow_astra_cycles)
        failed_carbon_cycles = min(max_attempts, max(0, p0_streak - 1))

    if explicit_astra_failures >= max_astra_attempts and not triggers:
        triggers.append("astra_p0_cap_exceeded")
        for item in open_p0s:
            if item.get("id"):
                stuck_ids.add(str(item["id"]))

    milestone_cap_tripped = bool(
        (primary_codex and p0_streak >= max_tier_l_cap)
        or (tier_l_budget["cap_reached"] and (cur_p0_count > 0 or bool(open_p0s)))
    )
    if milestone_cap_tripped and "tier_l_milestone_cap_exceeded" not in triggers:
        triggers.append("tier_l_milestone_cap_exceeded")
        for item in open_p0s:
            if item.get("id"):
                stuck_ids.add(str(item["id"]))
        reasons.append(
            f"Milestone Tier-L audit cap reached (p0_streak={p0_streak}, tier_l_waves={tier_l_budget['waves_used']}, "
            f"cap={max_tier_l_cap}); STOP local Tier-L fix/re-audit looping regardless of whether new P0 IDs appeared."
        )

    base_res["consecutive_p0_rounds"] = p0_streak
    base_res["failed_carbon_cycles"] = failed_carbon_cycles
    base_res["astra_failed_cycles"] = astra_failed_cycles
    if not triggers:
        return base_res

    # Stage 2 Circuit Breaker: Astra failed >= max_astra_attempts cycles OR milestone Tier-L cap hit -> escalate!
    if astra_failed_cycles >= max_astra_attempts or milestone_cap_tripped:
        if astra_failed_cycles >= max_astra_attempts and "astra_p0_cap_exceeded" not in triggers:
            triggers.append("astra_p0_cap_exceeded")
        reasons.append(
            f"Codex {esc_model} ({esc_effort}) hit P0 / Tier-L cap (astra_failed_cycles={astra_failed_cycles}/{max_astra_attempts}, "
            f"p0_streak={p0_streak}/{max_tier_l_cap}); stopping local Tier-L patching -> trigger strategic_fork to "
            "downgrade out-of-threat-model synthetic probes to P2 or escalate to ChatGPT Web 6.3 Astra Pro / Human."
        )
        base_res.update({
            "triggered": True,
            "stage": "architectural_escalation",
            "triggers": triggers,
            "reasons": reasons,
            "stuck_p0_ids": sorted(stuck_ids),
            "recommended_fixer": "chatgpt_web_6pro_or_human",
            "recommended_model": "6.3 Astra Pro",
            "recommended_effort": "max",
            "recommended_sandbox": "read-only",
            "harness_owner": "Neon",
            "escalate_to_web_or_human": True,
            "trigger_strategic_fork": True,
            "command": None,
        })
        return base_res

    # Stage 1 Escalation / Tightened Harness: Neon Harness -> Codex gpt-6.3-astra (ultra, workspace-write)
    base_res.update({
        "triggered": True,
        "stage": "codex_astra_ultra",
        "triggers": triggers,
        "reasons": reasons,
        "stuck_p0_ids": sorted(stuck_ids),
        "recommended_fixer": "codex_workspace_write",
        "recommended_model": esc_model,
        "recommended_effort": esc_effort,
        "recommended_sandbox": "workspace-write",
        "harness_owner": "Neon",
        "escalate_to_web_or_human": False,
        "trigger_strategic_fork": False,
        "command": harness_cmd,
    })
    return base_res


def evaluate_perf_detour(
    st: dict[str, Any],
    *,
    batch_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Detect local code performance degradation (>= 20 min wall-clock on basic local test/op) and trigger temporary cProfile detour.

    Measures strictly local code execution / basic test / smoke operation wall-clock seconds
    (NEVER AI coding, Codex CLI, Web review wait, or planned multi-hour full confirmation sweeps).
    Stages:
      - `normal`: local execution speed within budget (or explicitly waived as irreducible).
      - `perf_warning`: early bloat warning (>= 10 min AND >= 3x baseline slowdown).
      - `perf_detour_required`: local test/op >= threshold (default 1200s = 20 min); temporarily insert
        `cProfile` -> analyze -> equivalence-preserving optimization -> verify speedup -> resume main loop.
      - `perf_escalation`: >= 2 consecutive optimization detours still >= threshold; stop repeating
        `cProfile` and escalate to algorithmic/vectorization/hardware (`scheduler`) or `gpt-6.3-astra @ ultra`.
    """
    loop_type = st.get("loop_type")
    term = st.get("termination") or {}
    raw_thresh = term.get("perf_detour_threshold_seconds")
    threshold_s = DEFAULT_PERF_DETOUR_THRESHOLD_SECONDS if raw_thresh is None else max(0.0, float(raw_thresh))
    raw_warn = term.get("perf_warning_seconds")
    warning_s = DEFAULT_PERF_WARNING_SECONDS if raw_warn is None else max(0.0, float(raw_warn))
    bloat_ratio_thresh = max(1.1, float(term.get("perf_bloat_ratio") or DEFAULT_PERF_BLOAT_RATIO))
    max_attempts = max(1, int(term.get("max_perf_detour_attempts") or DEFAULT_MAX_PERF_DETOUR_ATTEMPTS))

    base_res: dict[str, Any] = {
        "triggered": False,
        "stage": "normal",
        "loop_type": loop_type,
        "threshold_seconds": threshold_s,
        "warning_seconds": warning_s,
        "bloat_ratio_threshold": bloat_ratio_thresh,
        "max_detour_attempts": max_attempts,
        "baseline_local_test_seconds": None,
        "latest_local_test_seconds": None,
        "latest_local_test_cmd": None,
        "bloat_ratio": None,
        "detour_attempts_used": 0,
        "triggers": [],
        "reasons": [],
        "irreducible_waived": False,
        "profile_command": None,
        "resume_main_loop": True,
    }
    if loop_type != "code" or threshold_s <= 0.0:
        return base_res

    rounds = list(st.get("rounds") or [])
    if not rounds:
        return base_res

    timed_rounds: list[tuple[int, float, dict[str, Any]]] = []
    for idx, r in enumerate(rounds):
        val = r.get("local_test_seconds")
        if val is not None:
            try:
                sec = float(val)
            except (TypeError, ValueError):
                continue
            if sec > 0.0:
                timed_rounds.append((idx, sec, r))
    if not timed_rounds:
        return base_res

    baseline_s = timed_rounds[0][1]
    latest_idx, latest_s, latest_rec = timed_rounds[-1]
    latest_cmd = str(latest_rec.get("local_test_cmd") or "").strip() or None
    bloat_ratio = round(latest_s / baseline_s, 2) if baseline_s > 0.0 else None

    # Check if latest slow round (or a subsequent round) explicitly waived with irreducible rationale
    irreducible_reason = str(latest_rec.get("perf_irreducible_reason") or "").strip()
    if not irreducible_reason:
        for r in rounds[latest_idx + 1:]:
            if str(r.get("perf_irreducible_reason") or "").strip():
                irreducible_reason = str(r.get("perf_irreducible_reason")).strip()
                break

    # Count consecutive trailing perf detour attempts since last fast (< threshold) timed round
    detour_attempts_used = 0
    for r in reversed(rounds):
        val = r.get("local_test_seconds")
        if val is not None:
            try:
                sec = float(val)
            except (TypeError, ValueError):
                sec = -1.0
            if 0.0 < sec < threshold_s:
                break
        if bool(r.get("perf_detour_applied")):
            detour_attempts_used += 1

    base_res["baseline_local_test_seconds"] = round(baseline_s, 2)
    base_res["latest_local_test_seconds"] = round(latest_s, 2)
    base_res["latest_local_test_cmd"] = latest_cmd
    base_res["bloat_ratio"] = bloat_ratio
    base_res["detour_attempts_used"] = detour_attempts_used

    if latest_s < threshold_s:
        if warning_s > 0.0 and latest_s >= warning_s and bloat_ratio is not None and bloat_ratio >= bloat_ratio_thresh:
            base_res["stage"] = "perf_warning"
            base_res["triggers"] = ["progressive_local_test_bloat"]
            base_res["reasons"] = [
                f"Local test/op wall-clock grew to {latest_s:.1f}s ({latest_s / 60.0:.1f} min, "
                f"{bloat_ratio:.2f}x baseline {baseline_s:.1f}s) — approaching {threshold_s / 60.0:.0f}-min detour cap"
            ]
        return base_res

    if irreducible_reason:
        base_res["irreducible_waived"] = True
        base_res["reasons"] = [f"Irreducible runtime waived with documented rationale: {irreducible_reason}"]
        return base_res

    out_dir = str(batch_dir or "<active_batch_dir>")
    target_hint = latest_cmd or "-m pytest <slow_local_test_target>"
    if target_hint.startswith("python ") or target_hint.startswith("python3 "):
        target_hint = target_hint.split(" ", 1)[1].strip()
    elif target_hint.startswith("pytest"):
        target_hint = "-m " + target_hint
    prof_path = f"{out_dir}/perf_profile.prof"
    top_path = f"{out_dir}/perf_cprofile_top.txt"
    prof_cmd = (
        f'python3 -m cProfile -o "{prof_path}" {target_hint} && '
        f'python3 "$HOME/.aris/relay-dir/loop_controller.py" profile-summary "{prof_path}" --top 30 -o "{top_path}"'
    )

    triggers = ["local_test_time_exceeded"]
    if bloat_ratio is not None and bloat_ratio >= bloat_ratio_thresh:
        triggers.append("progressive_local_test_bloat")
    reasons = [
        f"Local code test/basic op wall-clock reached {latest_s:.1f}s ({latest_s / 60.0:.1f} min) "
        f">= {threshold_s:.0f}s ({threshold_s / 60.0:.1f} min) threshold"
        + (f" ({bloat_ratio:.2f}x vs baseline {baseline_s:.1f}s)" if bloat_ratio is not None else "")
    ]

    if detour_attempts_used >= max_attempts:
        triggers.append("perf_detour_cap_exceeded")
        reasons.append(
            f"{detour_attempts_used} optimization detour(s) already applied (>= {max_attempts}) without dropping "
            f"below {threshold_s / 60.0:.0f} min — escalate to algorithmic/vectorization/hardware (`scheduler`) "
            "or Neon-harnessed Codex gpt-6.3-astra (ultra), or document --perf-irreducible-reason."
        )
        base_res.update({
            "triggered": True,
            "stage": "perf_escalation",
            "triggers": triggers,
            "reasons": reasons,
            "profile_command": prof_cmd,
        })
        return base_res

    base_res.update({
        "triggered": True,
        "stage": "perf_detour_required",
        "triggers": triggers,
        "reasons": reasons,
        "profile_command": prof_cmd,
    })
    return base_res


def evaluate_termination(st: dict[str, Any], round_rec: dict[str, Any], *,
                         campaign: dict | None = None) -> tuple[bool, list[str], str]:
    """Evaluate 4-condition dual-model convergence gate & strict evidence/revision binding (R1-05, R1-18).

    Returns (should_continue, reasons, next_status).
    next_status in {'active', 'paused', 'completed', 'budget_exhausted'}.
    """
    term = st.get("termination") or {}
    steps = st.get("steps") or {}
    reasons: list[str] = []
    status = "active"

    rounds_list = list(st.get("rounds") or [])
    round_nums = [int(r.get("round") or 0) for r in rounds_list]
    contiguous_history = (
        len(round_nums) >= 1
        and round_nums == list(range(1, len(round_nums) + 1))
    )

    round_num = int(round_rec.get("round") or len(rounds_list))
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
    commit_sha = round_rec.get("commit_sha")
    evidence_files = round_rec.get("evidence_files") or []
    tier1_verdict = str(round_rec.get("tier1_verdict") or "").strip().lower()
    tier2_verdict = str(round_rec.get("tier2_verdict") or "").strip().lower()

    stop_verdicts = {str(v).lower() for v in (term.get("stop_on_verdicts") or [])}
    approved_reviewer_verdicts = stop_verdicts | {"approved", "pass"}
    explicit_goal_ok = (goal_achieved is True) and (not stop_verdicts or verdict in stop_verdicts)

    # 1. Safety brakes (PAUSE for human tie-break — only AFTER completing current round)
    if term.get("pause_on_ping_pong", True) and disagreement == "ping_pong":
        reasons.append("dual-model ping-pong disagreement detected (needs human tie-break)")
        status = "paused"

    if term.get("pause_on_strategic_fork", True) and (
        strategic_fork or verdict in ("strategic_fork", "direction_refuted", "dead_end")
    ):
        if verdict in ("direction_refuted", "dead_end"):
            reasons.append(
                f"{verdict}: unanimous falsification / dead-end stop-loss pause (awaiting user pivot or closeout)"
            )
        else:
            reasons.append("strategic fork requires human decision")
        status = "paused"

    if st.get("loop_type") == "code" and term.get("pause_on_strategic_fork", True):
        p0_esc_term = evaluate_p0_escalation(st)
        if p0_esc_term.get("trigger_strategic_fork"):
            reasons.append(
                f"strategic_fork: P0 survived Neon Harness + Codex {DEFAULT_ESCALATION_CODEX_MODEL} (ultra) repair cap "
                "— escalate to ChatGPT Web 6.3 Astra Pro architectural consultation or human decision"
            )
            status = "paused"

    # 2. Dual-Model Convergence Completion Gate (ALL required invariants must hold)
    if status != "paused":
        cond_history = contiguous_history and len(round_nums) >= min_rounds and round_num >= min_rounds
        cond_p0 = (not term.get("require_zero_p0_and_prev_resolved", True)) or (p0 == 0 and unresolved_prev == 0)
        cond_p1 = (not term.get("require_zero_p1", True)) or (p1 == 0)
        cond_no_new_dir = (not term.get("require_no_new_direction", True)) or (not new_dir)
        cond_aligned = (not term.get("require_zero_disagreement", True)) or (disagreement == "aligned")
        cond_goal = (not term.get("require_goal_achieved", True)) or explicit_goal_ok
        cond_tests = tests_verified is not False

        require_ev = bool(term.get("require_evidence_for_completion", st.get("loop_type") == "code"))
        if require_ev:
            ev_non_empty = len(evidence_files) > 0
            ev_all_verified = all(
                bool(e.get("verified")) and bool(e.get("sha256")) and not bool(e.get("cross_batch_violation"))
                for e in evidence_files
            )
            ev_has_active_batch = (
                any(bool(e.get("in_active_batch")) for e in evidence_files)
                if round_rec.get("batch")
                else True
            )
            cond_evidence = (
                is_valid_commit_sha(commit_sha)
                and tests_verified is True
                and ev_non_empty
                and ev_all_verified
                and ev_has_active_batch
            )
        else:
            cond_evidence = True

        require_dual = bool(
            term.get("require_dual_verdicts_for_completion", False)
            and st.get("loop_type") == "code"
        )
        need_t1 = require_dual and bool((steps.get("codex_audit") or {}).get("enabled", True))
        need_t2 = require_dual and bool((steps.get("web_audit") or {}).get("enabled", True))
        cond_t1 = (tier1_verdict in approved_reviewer_verdicts) if need_t1 else (
            (not tier1_verdict) or (tier1_verdict in approved_reviewer_verdicts)
        )
        cond_t2 = (tier2_verdict in approved_reviewer_verdicts) if need_t2 else (
            (not tier2_verdict) or (tier2_verdict in approved_reviewer_verdicts)
        )
        cond_reviewers = cond_t1 and cond_t2

        if (
            cond_history
            and cond_p0
            and cond_p1
            and cond_no_new_dir
            and cond_aligned
            and cond_goal
            and cond_tests
            and cond_evidence
            and cond_reviewers
            and not relay_reviews.unresolved(st)
        ):
            if not campaign and term.get("continuous") and (verdict == "milestone_passed" or new_dir):
                round_rec["campaign_checkpoint"] = "Execute the next authorized direction before concluding."
            elif st.get("research_program") and not relay_research.completion_ready(
                    Path(st["wsl_project_root"]), st):
                round_rec["research_checkpoint"] = "Reconcile pending comparisons, confirmation or final review."
            elif campaign and not relay_campaign.can_complete(campaign, st, round_rec):
                # Preserve the original stage verdict and its evidence for replay.
                round_rec["campaign_checkpoint"] = (
                    "Stage complete. Assess the full research objective and choose the next authorized stage."
                )
            else:
                reasons.append(
                    f"dual-model convergence reached (round={round_num}/{max_rounds}, verdict='{verdict}', "
                    f"commit='{commit_sha or '-'}', P0=0, P1=0, prev_resolved=all, "
                    "no_new_direction=true, disagreement='aligned', goal_achieved=true)"
                )
                status = "completed"

    # 3. Hard round budget cap -> distinct NON-SUCCESS `budget_exhausted` (NEVER false `completed`, R1-05)
    if not campaign and term.get("continuous") and status != "completed" and round_num >= max_rounds:
        # A new, explicitly open-ended lane has a rolling storage window.
        # Never convert a user ceiling, a legacy ledger or a registered cap.
        term["max_rounds"] = max_rounds = round_num + 1
    exhausted = campaign["remaining"] == 0 if campaign else round_num >= max_rounds
    if status == "active" and exhausted:
        reasons.append("budget_exhausted: shared campaign allowance consumed" if campaign else
                       f"budget_exhausted: reached max_rounds ({round_num}/{max_rounds}) without meeting convergence criteria")
        status = "budget_exhausted"

    # 4. Periodic human reminder after exceeding N continuous rounds (always AFTER completing full round)
    remind_after = int(term.get("remind_after_rounds") or 0)
    since_ack = int(st.get("rounds_since_human_ack") or 0)
    if not campaign and status in ("active", "paused") and remind_after > 0 and since_ack > remind_after:
        reasons.append(
            f"human_reminder: completed {since_ack} continuous rounds (> {remind_after}-round threshold) "
            "without convergence; paused for manual intervention (stop or resume)"
        )
        status = "paused"

    # 5. Optional per-round human checkpoint (always AFTER completing full round)
    if not campaign and status == "active" and term.get("pause_each_round"):
        reasons.append("pause_each_round enabled (awaiting user go-ahead for next round)")
        status = "paused"

    should_continue = status == "active"
    return should_continue, reasons, status


# ─── Internal Shared Round Operations ───────────────────────────────────────

def _normalize_issue_tuples(issues: list[dict[str, Any]]) -> list[tuple[str, str, str, str]]:
    return sorted(
        (
            str(x.get("id") or ""),
            str(x.get("severity") or "P0").upper(),
            str(x.get("source") or "audit"),
            str(x.get("summary") or ""),
        )
        for x in issues
    )


def _canonical_round_signature(rec: dict[str, Any]) -> dict[str, Any]:
    """Full normalized payload hash/signature for strict R1-15 idempotency check."""
    return {
        "round": rec.get("round"),
        "batch": rec.get("batch"),
        "verdict": rec.get("verdict"),
        "p0_count": rec.get("p0_count"),
        "p1_count": rec.get("p1_count"),
        "resolved_ids": sorted(str(x) for x in (rec.get("resolved_ids") or [])),
        "added_issues": _normalize_issue_tuples(list(rec.get("added_issues") or [])),
        "new_direction_proposed": bool(rec.get("new_direction_proposed", False)),
        "disagreement_status": rec.get("disagreement_status"),
        "goal_achieved": rec.get("goal_achieved"),
        "roadmap_updated": bool(rec.get("roadmap_updated", False)),
        "strategic_fork": bool(rec.get("strategic_fork", False)),
        "commit_sha": rec.get("commit_sha"),
        "tests_verified": rec.get("tests_verified"),
        "tier1_verdict": rec.get("tier1_verdict"),
        "tier2_verdict": rec.get("tier2_verdict"),
        "summary": rec.get("summary") or "",
        "review_kind": rec.get("review_kind", "auto"),
        "evidence_hashes": sorted(
            (str(e.get("path") or ""), str(e.get("sha256") or ""))
            for e in (rec.get("evidence_files") or [])
        ),
    }


def _allocate_batch(root: Path, st: dict, next_num: int, slug: str | None, *, campaign: dict | None = None) -> dict:
    """Allocate once under the loop lock and any shared admission lock."""
    if campaign and next_num > st["termination"]["max_rounds"]:
        # Extend storage for exactly the slot just admitted. The registry
        # remains authoritative for the user's shared research allowance.
        st["termination"]["max_rounds"] = next_num
    stage_key = "diagnosis" if st["loop_type"] == "code" else "revise"
    eff_slug = slug or f"r{next_num:02d}_{st['loop_type']}"
    wf = root / "workflow"
    stage = workflow_init.STAGE_MAP[stage_key]
    stage_dir = wf / stage
    if stage_dir.resolve() != stage_dir:
        raise ValueError("Refusing to create a batch outside the worktree's workflow directory")
    stage_dir.mkdir(parents=True, exist_ok=True)
    max_b = 0
    for child in stage_dir.iterdir():
        if child.is_dir():
            m = re.match(r"^batch_(\d+)", child.name)
            if m:
                max_b = max(max_b, int(m.group(1)))
    batch_name = f"batch_{max_b + 1:03d}_{workflow_init.sanitize_slug(eff_slug)}"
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
    return batch_info


def _open_next_round(
    root: Path,
    loop_type: str | None = None,
    *,
    slug: str | None = None,
    force: bool = False,
    fresh_quota: bool = False,
    dry_run_backup: bool = False,
    skip_codex_probe: bool = False,
    gemini_handoff: bool = False,
) -> tuple[bool, dict[str, Any]]:
    lt = _resolve_loop_type(root, loop_type)

    with loop_state_lock(root, lt):
        st = load_state(root, lt)
        if not st:
            raise RuntimeError(f"loop_state not initialized in {root}; run 'configure' first")
        if st.get("status") in TERMINAL_STATUSES and not force:
            return False, {
                "ok": False,
                "should_continue": False,
                "status": st.get("status"),
                "reason": f"loop is already in terminal status '{st.get('status')}'; reconfigure or pass --force",
            }
        campaign = relay_planning.check_dispatch(st, root)
        if st.get("codex_plan"):
            raise ValueError("Resolve the human checkpoint or refresh the open Codex batch")
        if st.get("codex_reassess"):
            if not gemini_handoff or st.get("status") != "active":
                raise ValueError("Run assess and plan-round. Explicit handback requires an active loop and --gemini-handoff.")
            st.pop("codex_reassess")

        max_rounds = int((st.get("termination") or {}).get("max_rounds") or 8)
        recorded_count = len(st.get("rounds") or [])
        cur_round = int(st.get("current_round") or 0)
        if cur_round > recorded_count and (campaign or not force):
            return False, {
                "ok": False,
                "should_continue": False,
                "status": st.get("status"),
                "reason": f"round {cur_round} is still open and unrecorded; call record-round first or pass --force",
            }
        next_num = recorded_count + 1
        if next_num > max_rounds and not campaign and not force:
            return False, {
                "ok": False,
                "should_continue": False,
                "reason": f"max_rounds ({max_rounds}) already reached; reconfigure or pass --force",
            }

        skill_snap = _current_skill_snapshot(lt)
        skill_updated: dict[str, Any] | None = None
        if skill_snap is not None:
            prev_skill_sha = str(st.get("last_seen_skill_sha256") or "").strip()
            curr_skill_sha = skill_snap["sha256"]
            if prev_skill_sha and prev_skill_sha != curr_skill_sha:
                skill_updated = {
                    "changed": True,
                    "skill_name": skill_snap["skill_name"],
                    "skill_path": skill_snap["skill_path"],
                    "prev_sha": prev_skill_sha,
                    "curr_sha": curr_skill_sha,
                    "size_bytes": skill_snap["size_bytes"],
                }
            st["last_seen_skill_name"] = skill_snap["skill_name"]
            st["last_seen_skill_sha256"] = curr_skill_sha

        with relay_campaign.admission(root, lt, st):
            batch_info = _allocate_batch(root, st, next_num, slug, campaign=campaign)
            save_state(root, st)
        st_snapshot = json.loads(json.dumps(st))
        exp_loop_id = st_snapshot.get("loop_id")
        exp_ver = int(st_snapshot.get("state_version") or 0)

    # Probe Codex routing OUTSIDE per-loop lock, then CAS-merge safely under lock (R1-15, R1-17)
    codex_routing, _ = resolve_loop_codex_routing(
        st_snapshot,
        upcoming_round=next_num,
        use_cache=not fresh_quota,
        dry_run_backup=dry_run_backup,
        skip_probe=skip_codex_probe,
        reserve=False,
    )
    if codex_routing is not None and not codex_routing.get("skipped"):
        st_latest = merge_codex_routing_state(
            root,
            codex_routing,
            expected_round=next_num,
            expected_loop_id=exp_loop_id,
            expected_state_version=exp_ver,
        )
    else:
        st_latest = st_snapshot

    prompt_pack = build_round_prompt_injection(root, st_latest, next_num, batch_info,
                                               codex_routing=codex_routing, campaign=campaign,
                                               skill_updated=skill_updated)
    research = relay_research.snapshot(root, st_latest)
    if (
        st_latest.get("research_program")
        or research.get("studies")
        or research.get("paper")
        or research.get("claims")
        or research.get("archived_failures")
    ):
        prompt_pack += relay_research.brief(research)
    prompt_file = Path(batch_info["paths"]["batch_dir"]) / "00_round_prompt_injection.md"
    daemon.atomic_write_text(prompt_file, prompt_pack)
    batch_info["paths"]["prompt_injection_md"] = str(prompt_file)

    return True, {
        "ok": True,
        "round": next_num,
        "max_rounds": campaign["max_rounds"] if campaign else (
            None if st_latest["termination"].get("continuous") else max_rounds),
        "loop_type": st_latest["loop_type"],
        "roadmap_md": str(root / "workflow" / "ROADMAP.md"),
        "steps": st_latest["steps"],
        "codex_routing": codex_routing,
        "open_issues_count": len([i for i in st_latest.get("open_issues", []) if i.get("status", "open") != "resolved"]),
        "batch": batch_info,
        "prompt_injection_md": str(prompt_file),
        "skill_updated": skill_updated,
        "research": research,
    }


def _record_round_core(
    root: Path,
    loop_type: str | None,
    *,
    round_override: int | None = None,
    verdict: str,
    p0_count_arg: int | None = None,
    p1_count_arg: int | None = None,
    resolved_ids_in: list[str] | None = None,
    new_issues_in: list[str] | None = None,
    open_issues_list: list[Any] | None = None,
    new_direction_proposed: bool = False,
    disagreement: str = "aligned",
    goal_achieved: bool | None = None,
    roadmap_updated: bool = False,
    strategic_fork: bool = False,
    commit_sha_arg: str | None = None,
    evidence_files_in: list[str] | None = None,
    verify_sha256_in: list[str] | None = None,
    tests_verified: bool | None = None,
    tier1_verdict: str | None = None,
    tier2_verdict: str | None = None,
    fixer: str | None = None,
    local_test_seconds: float | None = None,
    local_test_cmd: str | None = None,
    perf_detour_applied: bool = False,
    perf_before_seconds: float | None = None,
    perf_profile_file: str | None = None,
    perf_irreducible_reason: str | None = None,
    summary: str = "",
    review_kind: str = "auto",
    codex_client: bool = False,
) -> dict[str, Any]:
    lt = _resolve_loop_type(root, loop_type)

    # Peek active_batch before lock so we can verify evidence locality cleanly without holding lock during hashing
    pre_st = load_state(root, lt)
    active_batch_rel = pre_st.get("active_batch") if isinstance(pre_st, dict) else None
    wf_dir = root / "workflow"
    active_batch_dir = (wf_dir / active_batch_rel) if active_batch_rel else None

    evidence_records = collect_and_verify_evidence(
        list(evidence_files_in or []),
        list(verify_sha256_in or []),
        active_batch_dir=active_batch_dir,
        workflow_dir=wf_dir,
    )
    commit_sha = commit_sha_arg if commit_sha_arg is not None else detect_git_commit(root)

    with loop_state_lock(root, lt):
        st = load_state(root, lt)
        if not st:
            raise RuntimeError(f"loop_state not initialized in {root}")

        existing_rounds = list(st.get("rounds") or [])
        active_round = int(st.get("current_round") or 0)
        round_num = int(round_override) if round_override is not None else active_round
        if round_num < 1:
            raise ValueError("no active round opened; call 'next-round' before 'record-round'")

        resolved_ids = set(resolved_ids_in or [])

        # Parse newly added issues cleanly
        added_issues: list[dict[str, Any]] = []
        for idx, item in enumerate(open_issues_list or [], 1):
            if isinstance(item, str):
                entry = {
                    "id": f"R{round_num}-{idx}",
                    "severity": "P0",
                    "source": "audit",
                    "summary": item,
                    "status": "open",
                    "opened_round": round_num,
                }
            elif isinstance(item, dict):
                entry = {
                    "id": str(item.get("id") or f"R{round_num}-{idx}"),
                    "severity": str(item.get("severity") or "P0").upper(),
                    "source": str(item.get("source") or "audit"),
                    "summary": str(item.get("summary") or ""),
                    "status": "open",
                    "opened_round": round_num,
                }
                if item.get("category"):
                    entry["category"] = str(item["category"])
                elif item.get("family"):
                    entry["category"] = str(item["family"])
                if item.get("file"):
                    entry["file"] = str(item["file"])
            else:
                continue
            added_issues.append(entry)
        for idx, txt in enumerate(new_issues_in or [], len(added_issues) + 1):
            added_issues.append({
                "id": f"R{round_num}-{idx}",
                "severity": "P0",
                "source": "audit",
                "summary": txt,
                "status": "open",
                "opened_round": round_num,
            })

        # Idempotency check if round_num was already recorded (R1-15: full normalized payload!)
        prior_same = next((r for r in existing_rounds if int(r.get("round") or -1) == round_num), None)
        if prior_same is not None:
            candidate_rec = {
                "round": round_num,
                "batch": prior_same.get("batch"),
                "verdict": verdict,
                "p0_count": p0_count_arg if p0_count_arg is not None else prior_same.get("p0_count"),
                "p1_count": p1_count_arg if p1_count_arg is not None else prior_same.get("p1_count"),
                "resolved_ids": sorted(resolved_ids),
                "added_issues": added_issues,
                "new_direction_proposed": bool(new_direction_proposed),
                "disagreement_status": disagreement,
                "goal_achieved": goal_achieved,
                "roadmap_updated": bool(roadmap_updated),
                "strategic_fork": bool(strategic_fork),
                "commit_sha": commit_sha,
                "tests_verified": tests_verified,
                "tier1_verdict": tier1_verdict,
                "tier2_verdict": tier2_verdict,
                "summary": summary or "",
                "evidence_files": evidence_records,
                "review_kind": review_kind,
            }
            if _canonical_round_signature(candidate_rec) == _canonical_round_signature(prior_same):
                return {
                    "ok": True,
                    "idempotent_replay": True,
                    "loop_type": st["loop_type"],
                    "round_record": prior_same,
                    "web_review": relay_reviews.status(st),
                    "should_continue": st.get("status") == "active",
                    "stop_reasons": st.get("last_stop_reasons") or [],
                    "status": st.get("status"),
                    "remaining_open_issues": st.get("open_issues") or [],
                }
            raise ValueError(
                f"conflicting duplicate record-round for round {round_num} "
                f"(payload mismatch against existing recorded round)"
            )

        # Enforce strict contiguous round progression & active round check (R1-05)
        expected_next = len(existing_rounds) + 1
        existing_nums = [int(r.get("round") or 0) for r in existing_rounds]
        if existing_nums != list(range(1, expected_next)):
            raise ValueError(
                f"corrupted non-contiguous round history {existing_nums}; refusing to record round {round_num}"
            )
        if round_num != expected_next:
            raise ValueError(
                f"non-contiguous round {round_num}: expected round {expected_next} "
                f"(cannot skip rounds or record out of order)"
            )
        if active_round != expected_next or st.get("status") != "running":
            raise ValueError(
                f"round {round_num} is not currently active (status={st.get('status')!r}, current_round={active_round}); "
                "call 'next-round' first"
            )

        # Re-verify evidence locality against authoritative locked active_batch
        locked_batch = st.get("active_batch")
        if locked_batch and locked_batch != active_batch_rel:
            evidence_records = collect_and_verify_evidence(
                list(evidence_files_in or []),
                list(verify_sha256_in or []),
                active_batch_dir=wf_dir / locked_batch,
                workflow_dir=wf_dir,
            )

        campaign = relay_planning.check_record(st, wf_dir)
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
        if p0_count_arg is not None and int(p0_count_arg) < ledger_p0:
            raise ValueError(
                f"p0_count={p0_count_arg} contradicts open issue ledger (ledger has {ledger_p0} open P0 entries)"
            )
        if p1_count_arg is not None and int(p1_count_arg) < ledger_p1:
            raise ValueError(
                f"p1_count={p1_count_arg} contradicts open issue ledger (ledger has {ledger_p1} open P1 entries)"
            )
        p0_count = int(p0_count_arg) if p0_count_arg is not None else ledger_p0
        p1_count = int(p1_count_arg) if p1_count_arg is not None else ledger_p1

        st["open_issues"] = merged_open
        rec = {
            "round": round_num,
            "batch": locked_batch,
            "verdict": verdict,
            "p0_count": p0_count,
            "p1_count": p1_count,
            "ledger_p0_count": ledger_p0,
            "ledger_p1_count": ledger_p1,
            "unresolved_prev_count": unresolved_prev,
            "resolved_ids": sorted(resolved_ids),
            "added_issues": added_issues,
            "new_issues_count": len(added_issues),
            "new_direction_proposed": bool(new_direction_proposed),
            "disagreement_status": disagreement,
            "goal_achieved": goal_achieved,
            "roadmap_updated": bool(roadmap_updated),
            "strategic_fork": bool(strategic_fork),
            "commit_sha": commit_sha,
            "tests_verified": tests_verified,
            "tier1_verdict": tier1_verdict,
            "tier2_verdict": tier2_verdict,
            "evidence_files": evidence_records,
            "summary": summary or "",
            "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }
        if st.get("codex_plan"):
            rec["codex_plan"] = st.pop("codex_plan")
            st["codex_reassess"] = True
        if fixer:
            rec["fixer"] = str(fixer).strip().lower()
        if local_test_seconds is not None:
            rec["local_test_seconds"] = round(max(0.0, float(local_test_seconds)), 3)
        if local_test_cmd:
            rec["local_test_cmd"] = str(local_test_cmd).strip()
        if perf_detour_applied:
            rec["perf_detour_applied"] = True
        if perf_before_seconds is not None:
            rec["perf_before_seconds"] = round(max(0.0, float(perf_before_seconds)), 3)
            if local_test_seconds is not None and float(local_test_seconds) > 0.0 and float(perf_before_seconds) > 0.0:
                rec["perf_speedup_x"] = round(float(perf_before_seconds) / float(local_test_seconds), 2)
        if perf_profile_file:
            rec["perf_profile_file"] = str(perf_profile_file).strip()
        if perf_irreducible_reason:
            rec["perf_irreducible_reason"] = str(perf_irreducible_reason).strip()
        if st.get("research_program"):
            view = relay_research.snapshot(root, st)
            rec["research_checkpoint"] = {k: view[k] for k in ("revision", "next", "confirmed_candidates")}
        existing_rounds.append(rec)
        st["rounds"] = existing_rounds
        if (rec.get("codex_plan") or st.get("codex_reassess") or st.get("codex_reviews")
                or review_kind != "auto" or codex_client):
            stats = {}
            if lt == "code" and (root / ".git").exists():
                prev = existing_rounds[-2].get("commit_sha") if len(existing_rounds) > 1 else None
                try:
                    stats = _git_code_diff_stats(root, prev if is_valid_commit_sha(prev) else None)
                except (OSError, subprocess.TimeoutExpired):
                    stats["unavailable"] = True
            relay_reviews.route(st, rec, review_kind, stats)
        st["rounds_since_human_ack"] = int(st.get("rounds_since_human_ack") or 0) + 1

        p0_escalation = evaluate_p0_escalation(st)
        rec["p0_escalation_stage"] = p0_escalation.get("stage", "normal")
        perf_detour = evaluate_perf_detour(st, batch_dir=(wf_dir / locked_batch) if locked_batch else None)
        rec["perf_detour_stage"] = perf_detour.get("stage", "normal")
        should_continue, stop_reasons, next_status = evaluate_termination(st, rec, campaign=campaign)
        st["status"] = next_status
        if campaign and next_status == "paused":
            st["campaign_pause_anchor"] = campaign["anchor"]
        st["last_stop_reasons"] = stop_reasons
        st["p0_escalation"] = p0_escalation
        st["perf_detour"] = perf_detour
        save_state(root, st)
        if campaign:
            relay_campaign.checkpoint(campaign)
        st_after = json.loads(json.dumps(st))

    # Non-nested context sync/revocation outside loop_state_lock (R1-03, R1-17)
    if st_after.get("loop_type") == "code":
        sync_active_loop_router_context(st_after)
    elif st_after.get("loop_type") == "paper" and st_after.get("status") in TERMINAL_OR_PAUSED_STATUSES:
        sync_active_loop_router_context(st_after, allow_paper_truth_audit=True)

    return {
        "ok": True,
        "loop_type": st_after["loop_type"],
        "round_record": rec,
        "web_review": relay_reviews.status(st_after),
        "should_continue": should_continue,
        "relay_action": "assess" if should_continue else "check_all_lanes_and_goal",
        **({"campaign_budget": {k: campaign[k] for k in ("max_rounds", "used", "remaining")}}
           if campaign else {}),
        "stop_reasons": stop_reasons,
        "reminder_triggered": any("human_reminder:" in r for r in stop_reasons),
        "rounds_since_human_ack": int(st_after.get("rounds_since_human_ack") or 0),
        "status": st_after["status"],
        "remaining_open_issues": st_after["open_issues"],
        "p0_escalation": st_after.get("p0_escalation") or evaluate_p0_escalation(st_after),
        "perf_detour": st_after.get("perf_detour") or evaluate_perf_detour(st_after),
    }


# ─── Commands ────────────────────────────────────────────────────────────────

def _configure_settings(args: argparse.Namespace, base: dict, chosen_alias: str) -> None:
    if args.loop_type == "code":
        if args.code_model:
            base["steps"]["implement_and_run"]["model"] = args.code_model
            cm_low = args.code_model.strip().lower()
            if cm_low in ("carbon", "neon") or cm_low.startswith("gemini"):
                base["steps"]["implement_and_run"]["channel"] = "antigravity"
                base["steps"]["implement_and_run"].pop("sandbox", None)
                base["steps"]["implement_and_run"].pop("harness", None)
            else:
                base["steps"]["implement_and_run"]["channel"] = "codex"
                base["steps"]["implement_and_run"]["harness"] = "Neon"
                base["steps"]["implement_and_run"]["sandbox"] = "workspace-write"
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
            if args.codex_account_mode != "pinned" and not args.codex_account:
                routing_cfg["pinned_alias"] = None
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
        if getattr(args, "no_auto_push", False):
            base["steps"]["handoff_and_push"]["auto_push"] = False
        base["steps"]["web_audit"]["alias"] = chosen_alias
        if args.relay_mode:
            base["steps"]["web_audit"]["relay_mode"] = args.relay_mode
        if args.web_model:
            base["steps"]["web_audit"]["expected_model"] = daemon.normalize_chatgpt_web_model(args.web_model)
        if args.web_effort:
            base["steps"]["web_audit"]["expected_effort"] = args.web_effort
        if base["steps"]["web_audit"]["expected_model"] == daemon.CHATGPT_WEB_MODEL:
            base["steps"]["web_audit"]["expected_effort"] = "max"
        if args.no_web:
            base["steps"]["web_audit"]["enabled"] = False
    else:
        base["steps"]["codex_audit"]["enabled"] = False
        if getattr(args, "venue_tier", None):
            base["venue_tier"] = args.venue_tier
        if getattr(args, "manuscript_format", None):
            base["manuscript_format"] = args.manuscript_format
        if args.analysis_model:
            base["steps"]["draft_and_revise"]["model"] = args.analysis_model
            base["steps"]["self_polish"]["model"] = args.analysis_model
        if args.analysis_effort:
            base["steps"]["draft_and_revise"]["effort"] = args.analysis_effort
            base["steps"]["self_polish"]["effort"] = args.analysis_effort
        truth_step = base["steps"]["truth_audit"]
        truth_step["sandbox"] = "read-only"
        truth_step["forbid_prose_edits"] = True
        if getattr(args, "no_truth_audit", False) or args.no_codex:
            truth_step["enabled"] = False
        if args.codex_model:
            truth_step["model"] = args.codex_model
        if args.codex_effort:
            truth_step["effort"] = args.codex_effort
        t_routing = truth_step["account_routing"]
        if args.codex_account_mode:
            t_routing["mode"] = args.codex_account_mode
            t_routing["enabled"] = args.codex_account_mode != "off"
            if args.codex_account_mode != "pinned" and not args.codex_account:
                t_routing["pinned_alias"] = None
        if args.codex_account:
            t_routing["mode"] = "pinned"
            t_routing["pinned_alias"] = args.codex_account
            t_routing["enabled"] = True
        if args.no_backup_auto_redeem:
            t_routing["backup_auto_redeem"]["enabled"] = False
            t_routing["voucher_mode"] = "manual_only"
        base["steps"]["web_review"]["alias"] = chosen_alias
        if getattr(args, "no_auto_push", False):
            base["steps"]["handoff_and_push"] = {"auto_push": False}
        if args.relay_mode:
            base["steps"]["web_review"]["relay_mode"] = args.relay_mode
        if args.web_model:
            base["steps"]["web_review"]["expected_model"] = args.web_model
        if args.web_effort:
            base["steps"]["web_review"]["expected_effort"] = args.web_effort
        if args.no_web:
            base["steps"]["web_review"]["enabled"] = False
        if getattr(args, "enable_kill_argument", False) or getattr(args, "kill_argument_alias", None):
            base["steps"]["kill_argument_web"]["enabled"] = True
            base["steps"]["kill_argument_web"]["alias"] = (
                getattr(args, "kill_argument_alias", None)
                or daemon.build_project_alias(root.name, "chatgpt", task_type="code")
            )
        if args.target_venue:
            base["target_venue"] = args.target_venue
        if getattr(args, "expert_anchor", None):
            base["expert_anchors"] = list(args.expert_anchor)
        if getattr(args, "offline_anchor", None):
            base["offline_anchors"] = list(args.offline_anchor)
        if args.anchor:
            base["reference_anchors"] = list(args.anchor)

    if args.max_rounds is not None:
        base["termination"]["max_rounds"] = max(1, int(args.max_rounds))
        base["termination"].pop("continuous", None)
    elif getattr(args, "continuous", False):
        base["termination"]["continuous"] = True
    if args.min_rounds is not None:
        base["termination"]["min_rounds_for_completion"] = max(1, int(args.min_rounds))
    if getattr(args, "remind_after_rounds", None) is not None:
        base["termination"]["remind_after_rounds"] = max(0, int(args.remind_after_rounds))
    if getattr(args, "perf_detour_threshold_seconds", None) is not None and args.loop_type == "code":
        base["termination"]["perf_detour_threshold_seconds"] = max(0.0, float(args.perf_detour_threshold_seconds))
    if getattr(args, "max_tier_l_audits", None) is not None and args.loop_type == "code":
        base["termination"]["max_tier_l_audits_per_milestone"] = max(1, int(args.max_tier_l_audits))
    if args.stop_when_zero_p1:
        base["termination"]["require_zero_p1"] = True
    if args.require_evidence:
        base["termination"]["require_evidence_for_completion"] = True
    if getattr(args, "no_require_evidence", False):
        base["termination"]["require_evidence_for_completion"] = False
        base["termination"]["require_dual_verdicts_for_completion"] = False
    if args.pause_each_round:
        base["termination"]["pause_each_round"] = True
    if args.no_pause_on_fork:
        base["termination"]["pause_on_strategic_fork"] = False
    if args.stop_verdict:
        base["termination"]["stop_on_verdicts"] = list(args.stop_verdict)
    if args.final_standard:
        base["termination"]["custom_final_standard"] = args.final_standard
    if getattr(args, "require_plan_fidelity", False) and args.loop_type == "code":
        base["termination"]["require_plan_fidelity_audit"] = True


def cmd_configure(args: argparse.Namespace) -> int:
    root = daemon.normalize_local_path(args.project_root)
    if not root.is_dir():
        raise FileNotFoundError(f"project root does not exist: {root}")
    wf_dir = root / "workflow"
    code = args.loop_type == "code"
    default_alias = daemon.build_project_alias(root.name, "chatgpt" if code else "gemini", task_type=args.loop_type)
    with loop_state_lock(root, args.loop_type):
        existing = load_state(root, args.loop_type)
        campaign = relay_campaign.lookup(root, args.loop_type, existing)
        if existing and getattr(args, "continuous", False):
            raise ValueError("Cannot turn an existing budget into an open-ended assignment")
        if existing.get("termination", {}).get("continuous") and args.max_rounds is not None:
            raise ValueError("Do not treat the storage window as a round ceiling")
        if campaign or existing.get("research_program") or existing.get("termination", {}).get("continuous"):
            # Reconfigure in place. Rebuilding from defaults would clear a
            # pending decision, active batch, review history and user stop.
            if (args.reset or args.pause_each_round or args.remind_after_rounds
                    or args.max_rounds not in (None, existing["termination"]["max_rounds"])):
                raise ValueError("Cannot reset or change a registered research budget via configure.")
            if args.no_require_evidence or args.no_pause_on_fork or args.stop_verdict or args.final_standard:
                raise ValueError("Cannot replace campaign acceptance criteria or safety gates via configure.")
            if existing["status"] in TERMINAL_OR_PAUSED_STATUSES or not relay_planning.runnable(
                    campaign, in_flight=existing["status"] == "running"):
                raise ValueError("Cannot configure a stopped or suspended campaign.")
            base = existing
        else:
            base = deepcopy(CODE_LOOP_DEFAULTS if code else PAPER_LOOP_DEFAULTS)
        reviewer = base["steps"]["web_audit" if code else "web_review"]
        chosen_alias = args.web_alias or reviewer.get("alias") or default_alias
        if not (wf_dir / "relay_config.json").is_file() or not (wf_dir / "ROADMAP.md").is_file():
            with contextlib.redirect_stdout(io.StringIO()):
                workflow_init.main(["init", str(root), "--web-alias" if code else "--paper-alias", chosen_alias])
        _configure_settings(args, base, chosen_alias)
        keep_history = (existing.get("loop_type") == args.loop_type) and (not args.reset)
        state = {
            "schema_version": 4,
            "loop_id": existing.get("loop_id") if keep_history and existing.get("loop_id") else f"loop_{uuid.uuid4().hex[:10]}",
            "state_version": int(existing.get("state_version") or 0),
            "project_name": root.name,
            "wsl_project_root": str(root),
            "roadmap_md": str(wf_dir / "ROADMAP.md"),
            "status": "active",
            "current_round": existing.get("current_round", 0) if keep_history else 0,
            "rounds_since_human_ack": int(existing.get("rounds_since_human_ack") or 0) if keep_history else 0,
            "open_issues": existing.get("open_issues", []) if keep_history else [],
            "rounds": existing.get("rounds", []) if keep_history else [],
            **base,
        }
        if keep_history and existing.get("research_program"):
            state["research_program"] = existing["research_program"]
        if keep_history and existing.get("last_seen_codex_skill_sha256"):
            state["last_seen_codex_skill_sha256"] = existing["last_seen_codex_skill_sha256"]
        if keep_history and isinstance(existing.get("scale_safety_audit"), dict):
            state["scale_safety_audit"] = existing["scale_safety_audit"]
        if keep_history and isinstance(existing.get("plan_fidelity_audit"), dict):
            state["plan_fidelity_audit"] = existing["plan_fidelity_audit"]
        if keep_history and isinstance(existing.get("tier_l_audit_tracker"), dict):
            state["tier_l_audit_tracker"] = existing["tier_l_audit_tracker"]
        if args.initial_issue:
            for idx, txt in enumerate(args.initial_issue, 1):
                state["open_issues"].append(
                    {"id": f"INIT-{idx}", "severity": "P0", "source": "user_seed", "summary": txt, "status": "open"}
                )
        p = save_state(root, state)

    if args.loop_type == "code":
        sync_active_loop_router_context(state)

    print(json.dumps({"ok": True, "loop_state_path": str(p), "state": state}, ensure_ascii=False, indent=2))
    return 0


def _dependency_review_target(alias: str, commit: str) -> dict[str, Any]:
    """Inspect the current binding, not an alias label copied into the review packet."""
    status = client_lib.api_request("GET", "/api/status", auto_start=False, timeout=10)
    bindings = status.get("bindings") or {}
    bound = bindings.get(alias) or {}
    client, tab = bound.get("client_id"), bound.get("tab_id")
    url = daemon.RelayHub._norm_thread_url(bound.get("thread_url"))
    if (status.get("ok") is not True or status.get("extension_connected") is not True
            or bound.get("site") != "chatgpt" or not client or type(tab) is not int
            or not re.fullmatch(r"https://(?:chatgpt\.com|chat\.openai\.com)(?:/.*)?", url)
            or not daemon._matches_web_model(bound, relay_reviews.MODEL)):
        raise ValueError("Verify the dedicated ChatGPT 6.3 Astra Pro alias and extension connection")
    profile = next((p for p in status.get("connected_profiles", []) if p.get("client_id") == client), {})
    if profile.get("astra_pro_guard") is not True or "chatgpt_cooldown" not in profile:
        raise ValueError("The bound profile is disconnected or lacks the Astra Pro guard")
    cooldown = profile["chatgpt_cooldown"]
    if cooldown is not None and cooldown.get("severity") != "suspected_fast_reply":
        raise ValueError("Respect the profile's confirmed or manual cooldown")

    def same_target(record):
        return ((record.get("client_id"), record.get("tab_id")) == (client, tab)
                or (daemon.is_specific_conversation_url(url)
                    and daemon.RelayHub._norm_thread_url(record.get("thread_url")) == url))

    if any(other != alias and same_target(record) for other, record in bindings.items()):
        raise ValueError("This tab or conversation is shared with another alias")
    if not isinstance(status.get("active_jobs"), list):
        raise ValueError("Cannot establish which Web jobs are in flight")
    for job in status["active_jobs"]:
        target = job.get("target") or {}
        if (target.get("alias") == alias or same_target(target) or same_target(job)
                or (job.get("repo_context") or {}).get("commit") == commit):
            raise ValueError("Reconcile the active Web job before attempting recovery")
    if any(job.get("kind") == "send" and (job.get("target") or {}).get("alias") == alias
           and (job.get("repo_context") or {}).get("commit") == commit for job in status.get("recent_jobs", [])):
        raise ValueError("Reconcile the existing review of this commit on the bound alias")
    return {"alias": alias, "site": "chatgpt", "client_id": client, "tab_id": tab,
            "thread_url": bound["thread_url"]}


def _probe_dependency_reviewer(target: dict[str, Any]) -> None:
    """Read the live selector and composer. Never persist DOM, draft or conversation data."""
    result = client_lib.api_request("POST", "/api/probe", payload=target, auto_start=False, timeout=20)
    probe = result.get("probe") or {}
    debug = probe.get("composerDebug") or {}
    if (result.get("ok") is not True or result.get("tab_id") != target["tab_id"]
            or probe.get("ok") is not True or probe.get("site") != "chatgpt"
            or daemon.RelayHub._norm_thread_url(probe.get("url"))
            != daemon.RelayHub._norm_thread_url(target["thread_url"])
            or not daemon._matches_web_model({"model_label": probe.get("modelLabel")}, relay_reviews.MODEL)):
        raise ValueError("Live browser probe did not verify the bound 6.3 Astra Pro tab")
    if (probe.get("composerFound") is not True or probe.get("threadLimitReached") is not False
            or probe.get("waitingHuman") or probe.get("downgradeNotice")
            or probe.get("waiting_human") or probe.get("downgrade_notice")
            or str(probe.get("composerText") or "").strip()
            or (debug.get("generating") or {}).get("active") is not False
            or debug.get("uploadInProgress") or debug.get("filePreviews")):
        raise ValueError("Web review tab is busy, unavailable or requires human attention")


def _submit_dependency_review(root: Path, st: dict[str, Any], packet: dict[str, Any]) -> dict[str, Any]:
    """Reserve an already authorized review under the caller's lane lock. Never resume the lane."""
    recovery = packet.get("recover_dependency")
    hold = st.get("codex_hold") or {}
    review = hold.get("pause_review") or {}
    if (not isinstance(recovery, dict) or packet.get("authorized") is not True
            or st["status"] != "paused" or "codex_pause_review" in st
            or st.get("stopped_at") or st.get("stop_reason") or st.get("human_hold")
            or hold.get("decision") != "pause" or hold.get("from") not in ("active", "running")
            or hold.get("source", "agent") != "agent"
            or not re.fullmatch(r"[0-9a-f]{64}", str(hold.get("digest")))
            or review.get("gate") != "dependency"
            or not re.fullmatch(r"[0-9a-f]{64}", str(recovery.get("proposal_digest")))
            or st.get("last_stop_reasons") != [hold.get("stop"), hold.get("rationale"),
                                               review.get("constraint"), review.get("resume_when")]):
        raise ValueError("Review recovery requires the original agent-confirmed dependency pause")
    relay_planning._review_pause({"digest": recovery["proposal_digest"]}, review)
    audit = {"proposal_digest": recovery["proposal_digest"]}
    for key in ("authorization", "evidence"):
        value = recovery.get(key)
        if not isinstance(value, str) or not 0 < len(value.strip()) <= 600:
            raise ValueError("Document the original review authorization and fresh availability evidence")
        audit[key] = value.strip()
    if audit["evidence"] in (review["evidence"], audit["authorization"]):
        raise ValueError("Provide new reviewer availability evidence")

    rounds, current, term = st["rounds"], st["current_round"], st["termination"]
    reminder = term.get("remind_after_rounds", 0)
    if (type(current) is not int or type(term["max_rounds"]) is not int or not 0 < current < term["max_rounds"]
            or current != len(rounds) + (hold["from"] == "running")
            or hold.get("round") != len(rounds) + 1
            or [r["round"] for r in rounds] != list(range(1, len(rounds) + 1))
            or term.get("pause_each_round")
            or (reminder > 0 and st.get("rounds_since_human_ack", 0) > reminder)):
        raise ValueError("Keep budget, human checkpoints and round boundaries intact")
    step = st["steps"]["web_audit" if st["loop_type"] == "code" else "web_review"]
    alias = packet.get("alias")
    if (not relay_reviews.enabled(st) or step.get("provider") != "chatgpt_web"
            or not isinstance(alias, str) or not alias.strip() or alias != step.get("alias")):
        raise ValueError("Recovery requires the lane's authorized ChatGPT alias and Web/push policy")
    rows = st.get("codex_reviews", [])
    numbers = packet.get("rounds")
    due = {r["round"] for r in rows if r["status"] == "due" and not r.get("job_id")}
    if (not isinstance(numbers, list) or not numbers
            or any(type(n) is not int or not 1 <= n <= len(rounds) for n in numbers)
            or len(set(numbers)) != len(numbers) or not set(numbers) <= due
            or any(r["status"] == "pending" for r in rows)
            or not re.fullmatch(r"[0-9a-f]{40}", str(packet.get("commit")))):
        raise ValueError("Only recorded due rounds without prior jobs qualify for recovery")

    # The temporary view allows normal packet, Git and attachment validation.
    # Neither a successful reservation nor the rejection rollback can clear the hold.
    view = deepcopy(st)
    view["status"] = view.pop("codex_hold")["from"]
    target = _dependency_review_target(alias, packet["commit"])
    _probe_dependency_reviewer(target)

    def save_reviews(project, temporary):
        saved = deepcopy(temporary["codex_reviews"])
        pending = [r for r in saved if r["round"] in numbers and r["status"] == "pending"]
        if pending:
            if target != _dependency_review_target(alias, packet["commit"]):
                raise ValueError("Web reviewer binding changed during verification")
            for row in pending:
                row["dependency_recovery"] = {**audit, "verified_ns": time.time_ns(),
                                               "model": relay_reviews.MODEL, "tab_id": target["tab_id"]}
        st["codex_reviews"] = saved
        save_state(project, st, set_active=False)

    return relay_reviews.submit(root, view, packet, save_reviews)


def _review_command(root, kind, cmd, packet, *, recording=None):
    # Serialize just the reservation and enqueue RPC for this lane. Never wait
    # for a browser reply while holding this lock or any other lane's lock.
    with loop_state_lock(root, kind):
        st = load_state(root, kind)
        if not st or st.get("loop_type") != kind or Path(st["wsl_project_root"]).resolve() != root.resolve():
            raise ValueError("Wrong review ledger or worktree")
        result = {}
        if cmd != "review-status" and (not isinstance(packet, dict) or packet.get("loop_id") != st["loop_id"]):
            raise ValueError("Supply the matching loop_id")
        if cmd == "review-submit":
            if not evaluate_three_referee_gate(root, loop_type=kind)["allowed"]:
                raise ValueError("Review blocked by the zero-P0 gate. Resolve defects first.")
            # A packet supplied as part of the last authorized record may
            # finish that round. Never reopen the lane for a later submission.
            final_packet = (st["status"] == "budget_exhausted" and recording == st["current_round"]
                            and recording in (packet.get("rounds") or []))
            campaign = relay_campaign.lookup(root, kind, st)
            if not relay_planning.runnable(campaign, in_flight=st["status"] == "running" or final_packet):
                raise ValueError("Campaign boundary. Reconcile existing review receipts without submitting.")
            if "recover_dependency" in packet:
                if recording is not None:
                    raise ValueError("Dependency recovery is only available via review-submit")
                result = _submit_dependency_review(root, st, packet)
            else:
                result = relay_reviews.submit(root, st, packet, save_state, final_packet=final_packet)
        elif cmd == "review-queue":
            # Import explicit historical decision boundaries. This never
            # unpauses a lane, modifies a completed round or authorizes a send.
            before = len(st.get("codex_reviews", []))
            for n in packet["rounds"]:
                relay_reviews.enqueue(st, n, "historical")
            if len(st.get("codex_reviews", [])) != before:
                save_state(root, st)
        elif cmd == "review-resolve":
            if packet.get("decision") not in ("accept", "fix", "retry"):
                raise ValueError("Use accept, fix or retry")
            relay_reviews.resolve(st, packet["job_id"], packet["decision"], packet["summary"])
            save_state(root, st)
        elif cmd == "review-disposition":
            relay_reviews.disposition(root, st, packet)
            save_state(root, st)
        elif cmd == "review-policy":
            relay_reviews.update_policy(st, packet)
            save_state(root, st)
        return {"ok": True, "loop_id": st["loop_id"], "web_review": relay_reviews.status(st), **result}


def cmd_review(args: argparse.Namespace) -> int:
    packet = {} if args.cmd == "review-status" else json.load(sys.stdin)
    result = _review_command(daemon.normalize_local_path(args.project_root), args.loop_type, args.cmd, packet)
    print(json.dumps(result, ensure_ascii=False))
    return 0


def cmd_research(args: argparse.Namespace) -> int:
    root = daemon.normalize_local_path(args.project_root).resolve()
    kind = args.loop_type
    packet = json.load(sys.stdin) if args.cmd == "research-apply" else None
    if not (root / "workflow").is_dir():
        raise ValueError("Select an existing workflow")
    with contextlib.ExitStack() as locks:
        # Both lanes may reference frozen code claims. Always acquire code first.
        locks.enter_context(loop_state_lock(root, "code"))
        if kind == "paper":
            locks.enter_context(loop_state_lock(root, kind))
        st = load_state(root, kind)
        if (not st or st.get("loop_type") != kind or not st.get("loop_id")
                or Path(st["wsl_project_root"]).resolve() != root):
            raise ValueError("Use the original loop and worktree")
        replay = False
        if args.cmd == "research-apply":
            relay_planning.check_dispatch(st, root)
            replay = relay_research.apply(root, st, packet)
        view = relay_research.snapshot(root, st)
        campaign = relay_campaign.lookup(root, kind, st)
        if not relay_planning.runnable(campaign, in_flight=st["status"] == "running"):
            view.update(dispatch_allowed=False, next="hold")
        if args.cmd == "research-verify":
            view["verified_files"] = relay_research.verify(root, st)
        if args.cmd == "research-apply" and not replay:
            save_state(root, st, set_active=False)
    print(json.dumps(dict(ok=True, loop_id=st["loop_id"], idempotent_replay=replay, **view), ensure_ascii=False))
    return 0


def _codex_assessment(root: Path, st: dict[str, Any], kind: str) -> tuple[dict[str, Any], str | None]:
    """Preview skill changes without consuming a notice or invalidating a plan already in flight."""
    snapshot = relay_planning.assess(root, st, kind)
    snapshot["skill_updated"] = None
    if snapshot["action"] not in ("plan", "refresh"):
        return snapshot, None
    name = "paper-writing-relay" if kind == "paper" else "research-relay-workflow"
    path = Path.home() / ".agents" / "skills" / name / "SKILL.md"
    if not path.is_file():
        path = Path(__file__).resolve().parents[2] / "skills" / "skills-codex" / name / "SKILL.md"
    try:
        raw = path.read_bytes()
        digest = hashlib.sha256(raw)
        skills = path.parent.parent
        candidates = list((path.parent / "references").glob("*.md"))
        if kind == "paper":
            shared = skills / "research-relay-workflow" / "references"
            candidates.extend([shared / "reviews.md", shared / "continuation.md"])
        references = sorted(p for p in candidates if p.is_file())
        for ref in references:
            key = ref.relative_to(skills).as_posix().encode()
            digest.update(b"\0" + key + b"\0" + hashlib.sha256(ref.read_bytes()).digest())
    except OSError:
        # The controller can run standalone or while skills are being synced.
        # Retry next time without discarding the last successful fingerprint.
        return snapshot, None
    current = digest.hexdigest()
    previous = st.get("last_seen_codex_skill_sha256") or ""
    # An upgraded ledger already has Codex plans but no fingerprint. A new
    # ledger silently establishes its baseline on the first successful plan.
    if previous != current and (
            previous or st.get("codex_plan") or any(r.get("codex_plan") for r in st["rounds"])):
        snapshot["skill_updated"] = {
            "changed": True, "skill_name": name, "skill_path": str(path),
            "prev_sha": previous, "curr_sha": current, "size_bytes": len(raw),
            "references": [str(p) for p in references],
        }
    return snapshot, current


def cmd_assess(args: argparse.Namespace) -> int:
    root = daemon.normalize_local_path(args.project_root)
    st = load_state(root, args.loop_type)
    snapshot, _ = _codex_assessment(root, st, args.loop_type)
    print(json.dumps(snapshot, ensure_ascii=False))
    return 0


def cmd_plan_round(args: argparse.Namespace) -> int:
    """Validate a fresh model-authored decision, then open or refresh exactly one batch."""
    root = daemon.normalize_local_path(args.project_root)
    kind = args.loop_type
    proposal = json.load(sys.stdin)
    with loop_state_lock(root, kind), contextlib.ExitStack() as admission:
        st = load_state(root, kind)
        snapshot, skill_sha = _codex_assessment(root, st, kind)
        plan = relay_planning.validate(snapshot, proposal)
        campaign = snapshot.get("campaign")
        pending = st.pop("codex_pause_review", None)
        if "review_packet" in proposal:
            if plan["decision"] == "pause" or not evaluate_three_referee_gate(root, loop_type=kind)["allowed"]:
                raise ValueError("Review cannot launch under a pause or failed zero-P0 gate")
            relay_reviews.submit(root, st, proposal["review_packet"], save_state)
        if "review_packet" in proposal or (pending and plan["decision"] != "pause"):
            snapshot["web_review"] = relay_reviews.status(st)
        if plan["decision"] == "pause" and pending is None:
            # The first model request is a checkpoint, not permission to close
            # the campaign. Keep the existing batch and round number intact.
            st["codex_pause_review"] = plan
            # The pending flag is part of the registry digest. Instructions
            # must refer to the new position, even before the next assess.
            if campaign:
                campaign = relay_campaign.lookup(root, kind, st)
            result = {"ok": True, "status": st["status"], "round": st["current_round"],
                      "action": "review-pause", "relay_action": "assess", "should_continue": True,
                      "pause_review": relay_planning.pause_instructions(plan, campaign)}
        elif plan["decision"] == "pause":
            if campaign:
                reason = relay_campaign.review_pause(campaign, plan)
                if reason:
                    # Keep the original proposal intact, without consuming a
                    # round or allowing a rejected decision to stop the loop.
                    print(json.dumps({"ok": False, "error": reason, "status": st["status"],
                                      "action": "review-pause", "relay_action": "assess",
                                      "should_continue": True, "pause_review": snapshot["pause_review"],
                                      "campaign": campaign}, ensure_ascii=False))
                    return 1
                st["campaign_pause_anchor"] = campaign["anchor"]
            st["codex_hold"] = {**plan, "from": st["status"]}
            st["status"] = "paused"
            review = plan["pause_review"]
            st["last_stop_reasons"] = [plan["stop"], plan["rationale"], review["constraint"],
                                       review["resume_when"]]
            result = {"ok": True, "status": "paused", "should_continue": False,
                      "round": st["current_round"], "stop_reasons": st["last_stop_reasons"],
                      "pause_review": review,
                      "relay_action": "check_all_lanes_and_goal"}
        else:
            if pending:
                plan["reconsidered_pause"] = pending["stop"]
            if snapshot["action"] == "plan":
                admission.enter_context(relay_campaign.admission(root, kind, st))
                _allocate_batch(root, st, plan["round"], args.slug, campaign=campaign)
            # Keep the decision digest tied to the input assessment. A research
            # event, in contrast, applies to the newly allocated running batch.
            text = relay_planning.render({**snapshot, "research": relay_research.snapshot(root, st)}, plan)
            directory = root / "workflow" / st["active_batch"]
            # A legacy handoff or an edited brief must survive a takeover.
            old = st.get("codex_plan") or {}
            prompt = directory / old.get("prompt", "00_round_prompt_injection.md")
            if (prompt.parent != directory or prompt.is_symlink()
                    or not re.fullmatch(r"00_(round_prompt_injection|codex_round_[0-9a-f]{16})\.md", prompt.name)):
                raise ValueError("Invalid prompt path")
            if prompt.exists() and hashlib.sha256(prompt.read_bytes()).hexdigest() != old.get("prompt_sha256"):
                prompt = directory / f"00_codex_round_{snapshot['digest'][:16]}.md"
                if prompt.is_symlink() or (prompt.exists() and prompt.read_text(encoding="utf-8") != text):
                    raise ValueError("Prompt file already edited. Preserve it and reconcile.")
            plan.update(prompt=prompt.name, prompt_sha256=hashlib.sha256(text.encode()).hexdigest())
            daemon.atomic_write_text(prompt, text)
            st["codex_plan"] = plan
            if skill_sha:
                st["last_seen_codex_skill_sha256"] = skill_sha
            st.pop("codex_reassess", None)
            st["last_stop_reasons"] = []
            result = {"ok": True, "status": "running", "round": plan["round"],
                      "action": snapshot["action"], "batch": st["active_batch"],
                      "skill_updated": snapshot["skill_updated"],
                      "prompt_injection_md": str(prompt), "prompt_sha256": plan["prompt_sha256"],
                      "digest": plan["digest"], "task": plan["task"], "stop": plan["stop"]}
        result["web_review"] = relay_reviews.status(st) if plan["decision"] == "pause" else snapshot["web_review"]
        save_state(root, st)
    if st["status"] == "paused":
        sync_active_loop_router_context(st, allow_paper_truth_audit=kind == "paper")
    print(json.dumps(result, ensure_ascii=False))
    return 0


def cmd_next_round(args: argparse.Namespace) -> int:
    root = daemon.normalize_local_path(args.project_root)
    ok, payload = _open_next_round(
        root,
        args.loop_type,
        slug=args.slug,
        force=bool(args.force),
        fresh_quota=bool(getattr(args, "fresh_quota", False)),
        dry_run_backup=bool(getattr(args, "dry_run_backup", False)),
        skip_codex_probe=bool(getattr(args, "skip_codex_probe", False)),
        gemini_handoff=bool(getattr(args, "gemini_handoff", False)),
    )
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if ok else 1


def cmd_record_round(args: argparse.Namespace) -> int:
    root = daemon.normalize_local_path(args.project_root)
    open_issues_list: list[Any] = []
    if args.open_issues_json:
        raw_new = json.loads(args.open_issues_json)
        if not isinstance(raw_new, list):
            raise ValueError("--open-issues-json must be a JSON list")
        open_issues_list = raw_new

    goal_flag: bool | None = None
    if args.goal_achieved:
        goal_flag = True
    elif args.not_goal_achieved:
        goal_flag = False

    tests_verified: bool | None = None
    if args.tests_passed:
        tests_verified = True
    elif args.tests_failed:
        tests_verified = False

    packet = json.load(sys.stdin) if args.review_packet else None
    out = _record_round_core(
        root,
        args.loop_type,
        review_kind=("result" if args.review_packet and args.review_kind == "auto" else args.review_kind),
        codex_client=getattr(args, "codex_client", False),
        round_override=args.round,
        verdict=args.verdict,
        p0_count_arg=args.p0_count,
        p1_count_arg=args.p1_count,
        resolved_ids_in=list(args.resolved_id or []),
        new_issues_in=list(args.new_issue or []),
        open_issues_list=open_issues_list,
        new_direction_proposed=bool(args.new_direction_proposed),
        disagreement=args.disagreement,
        goal_achieved=goal_flag,
        roadmap_updated=bool(args.roadmap_updated),
        strategic_fork=bool(args.strategic_fork),
        commit_sha_arg=args.commit_sha,
        evidence_files_in=list(args.evidence_file or []),
        verify_sha256_in=list(args.verify_sha256 or []),
        tests_verified=tests_verified,
        tier1_verdict=args.tier1_verdict,
        tier2_verdict=args.tier2_verdict,
        fixer=args.fixer,
        local_test_seconds=args.local_test_seconds,
        local_test_cmd=args.local_test_cmd,
        perf_detour_applied=bool(args.perf_detour_applied),
        perf_before_seconds=args.perf_before_seconds,
        perf_profile_file=args.perf_profile_file,
        perf_irreducible_reason=args.perf_irreducible_reason,
        summary=args.summary or "",
    )
    if packet is not None:
        try:
            reply = _review_command(root, out["loop_type"], "review-submit", packet,
                                    recording=None if out.get("idempotent_replay") else out["round_record"]["round"])
            out["review_submission"] = reply
            out["web_review"] = reply["web_review"]
        except (ValueError, KeyError, OSError, RuntimeError, TypeError) as exc:
            # Recording succeeded. Preserve this receipt even on a failed send.
            out["review_error"] = str(exc)
            out["web_review"] = relay_reviews.status(load_state(root, out["loop_type"]))
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 2 if "review_error" in out else 0


def cmd_codex_route(args: argparse.Namespace) -> int:
    root = daemon.normalize_local_path(args.project_root)
    with loop_state_lock(root, "code"):
        st = load_state(root, "code")
        relay_planning.check_dispatch(st, root)
        if not st:
            raise RuntimeError(f"code loop_state not initialized in {root}; run 'configure --loop-type code' first")
        expected_round = int(st.get("current_round") or 0)
        expected_loop_id = st.get("loop_id")
        expected_ver = int(st.get("state_version") or 0)
        st_snap = json.loads(json.dumps(st))

    routing, _ = resolve_loop_codex_routing(
        st_snap,
        use_cache=not bool(args.fresh),
        dry_run_backup=bool(args.dry_run_backup),
        reserve=False,
    )
    if routing is not None and not routing.get("skipped"):
        merge_codex_routing_state(
            root,
            routing,
            expected_round=expected_round,
            expected_loop_id=expected_loop_id,
            expected_state_version=expected_ver,
        )
    print(json.dumps({"ok": True, "codex_routing": routing}, ensure_ascii=False, indent=2))
    return 0


def _snapshot_git_worktree_fingerprint(root: Path) -> str | None:
    """Return a SHA-256 fingerprint of tracked+untracked worktree state, or None outside git."""
    try:
        st_r = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain=v1", "-uall"],
            capture_output=True, text=True, timeout=5.0, check=False,
        )
        if st_r.returncode != 0:
            return None
        diff_r = subprocess.run(
            ["git", "-C", str(root), "diff", "--no-ext-diff"],
            capture_output=True, text=True, timeout=5.0, check=False,
        )
        if diff_r.returncode != 0:
            return None
    except Exception:
        return None
    h = hashlib.sha256()
    h.update(st_r.stdout.encode("utf-8", errors="replace"))
    h.update(b"\x00")
    h.update(diff_r.stdout.encode("utf-8", errors="replace"))
    return h.hexdigest()


def _compute_tier_l_wave_key(root: Path) -> tuple[str, str | None]:
    """Return a code-state fingerprint excluding `workflow/` so parallel scouts share 1 wave while each code fix starts a new wave."""
    head_sha = detect_git_commit(root)
    if head_sha is not None:
        h = hashlib.sha256()
        h.update(head_sha.encode("ascii"))
        for git_args in (
            ["status", "--porcelain=v1", "-uall", "--", ".", ":!workflow"],
            ["diff", "--no-ext-diff", "--", ".", ":!workflow"],
            ["diff", "--cached", "--no-ext-diff", "--", ".", ":!workflow"],
        ):
            try:
                r = subprocess.run(
                    ["git", "-C", str(root), *git_args],
                    capture_output=True, text=True, timeout=5.0, check=False,
                )
                h.update(b"\x00")
                h.update((r.stdout if r.returncode == 0 else "").encode("utf-8", errors="replace"))
            except Exception:
                h.update(b"\x00")
        return f"git:{head_sha[:12]}:{h.hexdigest()[:16]}", head_sha

    # Non-git workspace fallback: fingerprint non-workflow files by relative path, size, and mtime_ns
    h = hashlib.sha256()
    entries: list[str] = []
    try:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(
                d for d in dirnames
                if d not in (".git", "__pycache__", ".pytest_cache", "node_modules", ".venv", "venv")
                and not (Path(dirpath) == root and d == "workflow")
            )
            for fn in sorted(filenames):
                fp = Path(dirpath) / fn
                try:
                    st_info = fp.stat()
                    rel = fp.relative_to(root).as_posix()
                    entries.append(f"{rel}:{st_info.st_size}:{st_info.st_mtime_ns}")
                except OSError:
                    continue
    except OSError:
        pass
    h.update("\n".join(entries).encode("utf-8", errors="replace"))
    return f"fs:{h.hexdigest()[:16]}", None


def cmd_run_codex(args: argparse.Namespace) -> int:
    """Run Codex audit strictly fail-closed with shared thread capture, reservation & supervision.

    Supports both Code Loop (`steps.codex_audit`) and Paper Loop zero-context read-only truth audit
    (`--loop-type paper`, `steps.truth_audit`, strictly enforcing `sandbox="read-only"`).
    Enforces the per-milestone Tier-L distinct-code-state audit wave cap (`max_tier_l_audits_per_milestone`,
    default 3) for read-only Code Loop audits unless `--role scout` or explicit human `--allow-tier-l-override`.
    """
    root = daemon.normalize_local_path(args.project_root)
    lt = getattr(args, "loop_type", None) or "code"
    role = str(getattr(args, "role", None) or "auto").strip().lower()
    tier_l_override = str(getattr(args, "allow_tier_l_override", None) or "").strip()

    with loop_state_lock(root, lt):
        st = load_state(root, lt)
        relay_planning.check_dispatch(st, root)
        if not st:
            raise RuntimeError(f"{lt} loop_state not initialized in {root}; run 'configure --loop-type {lt}' first")
        codex_step_preview = (st.get("steps") or {}).get("truth_audit" if lt == "paper" else "codex_audit") or {}
        eff_sandbox_preview = "read-only" if lt == "paper" else (args.sandbox or codex_step_preview.get("sandbox") or "read-only")

        # Hard Per-Milestone Tier-L Audit Wave Cap (Code Loop read-only audits only; scouts exempt)
        is_tier_l_audit = (
            lt == "code"
            and str(eff_sandbox_preview) == "read-only"
            and role in ("auto", "tier-l")
            and not args.resume
        )
        if is_tier_l_audit:
            term_cfg = st.get("termination") or {}
            tier_l_cap = max(
                1,
                int(term_cfg.get("max_tier_l_audits_per_milestone") or DEFAULT_MAX_TIER_L_AUDITS_PER_MILESTONE),
            )
            cur_round_val = int(st.get("current_round") or 0)
            active_batch_val = st.get("active_batch")
            tracker = st.get("tier_l_audit_tracker")
            if (
                not isinstance(tracker, dict)
                or int(tracker.get("round") or 0) != cur_round_val
                or (tracker.get("active_batch") or None) != (active_batch_val or None)
                or not isinstance(tracker.get("waves"), list)
            ):
                tracker = {
                    "round": cur_round_val,
                    "active_batch": active_batch_val,
                    "waves": [],
                }
            wave_key, head_sha = _compute_tier_l_wave_key(root)
            existing_wave = next(
                (w for w in tracker["waves"] if isinstance(w, dict) and w.get("wave_key") == wave_key),
                None,
            )
            if existing_wave is not None:
                existing_wave["runs"] = int(existing_wave.get("runs") or 1) + 1
                existing_wave["last_run_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            else:
                if len(tracker["waves"]) >= tier_l_cap and not tier_l_override:
                    err_payload = {
                        "ok": False,
                        "error": "tier_l_audit_cap_exceeded",
                        "round": cur_round_val,
                        "active_batch": active_batch_val,
                        "waves_used": len(tracker["waves"]),
                        "cap": tier_l_cap,
                        "wave_key": wave_key,
                        "next_action": (
                            f"TIER_L_CAP_REACHED ({len(tracker['waves'])}/{tier_l_cap}): STOP local Tier-L "
                            "fix/re-audit looping immediately! Downgrade synthetic disk-tamper / private-key "
                            "probes to P2 so real P0=0, OR escalate real architectural conflicts to ChatGPT Web "
                            "6.3 Astra Pro / Human decision. (Pass --role scout for non-audit read-only scouting, "
                            "or --allow-tier-l-override '<reason>' ONLY with explicit human approval.)"
                        ),
                    }
                    print(json.dumps(err_payload, ensure_ascii=False, indent=2), file=sys.stderr)
                    return 2
                wave_rec: dict[str, Any] = {
                    "wave_index": len(tracker["waves"]) + 1,
                    "wave_key": wave_key,
                    "commit_sha": head_sha,
                    "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "last_run_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "runs": 1,
                }
                if tier_l_override:
                    wave_rec["override_reason"] = tier_l_override
                tracker["waves"].append(wave_rec)
                w_idx = wave_rec["wave_index"]
                if w_idx == 2 and tier_l_cap >= 2:
                    print(
                        f"[loop-codex][TIER-L] Pass {w_idx}/{tier_l_cap} (diff-only verification; DO NOT launch a greenfield red-team hunt)",
                        file=sys.stderr,
                    )
                elif w_idx >= tier_l_cap:
                    print(
                        f"[loop-codex][TIER-L] FINAL Pass {w_idx}/{tier_l_cap} (narrow regression-only closure check; NO Pass {tier_l_cap + 1}+ without human override)",
                        file=sys.stderr,
                    )
            st["tier_l_audit_tracker"] = tracker
            save_state(root, st, set_active=False)

        expected_round = int(st.get("current_round") or 0)
        expected_loop_id = st.get("loop_id")
        expected_ver = int(st.get("state_version") or 0)
        st_snap = json.loads(json.dumps(st))

    if lt == "paper":
        codex_step = (st_snap.get("steps") or {}).get("truth_audit") or {}
        if not codex_step.get("enabled", False):
            raise RuntimeError("truth_audit is disabled for this paper loop")
        if args.sandbox and args.sandbox != "read-only":
            raise ValueError(
                "paper loop truth_audit is strictly read-only; Codex must never edit manuscript prose"
            )
    else:
        codex_step = (st_snap.get("steps") or {}).get("codex_audit") or {}
        if not codex_step.get("enabled", True):
            raise RuntimeError("codex_audit is disabled for this code loop")

    prompt_text = args.prompt
    if args.prompt_file:
        prompt_text = daemon.normalize_local_path(args.prompt_file).read_text(encoding="utf-8")
    if not prompt_text:
        raise ValueError("either --prompt or --prompt-file is required")

    default_effort = "ultra"
    model = args.model or codex_step.get("model") or DEFAULT_CODEX_MODEL
    effort = args.effort or codex_step.get("effort") or default_effort
    sandbox = "read-only" if lt == "paper" else (args.sandbox or codex_step.get("sandbox") or "read-only")

    routing_cfg = codex_step.get("account_routing") or {}
    routing_enabled = (
        bool(routing_cfg.get("enabled", True))
        and routing_cfg.get("mode", "auto") != "off"
        and os.environ.get("CODEX_ROUTER_DISABLED", "").strip().lower() not in ("1", "true", "yes")
    )
    accounts_root = acct_router.get_accounts_root()

    chosen_alias: str | None = None
    chosen_home: str | None = None
    chosen_email: str | None = None
    res_id: str | None = None

    if routing_enabled:
        # Strict fail-closed (R1-04): NEVER fall back to default ~/.codex even when discovered pool is empty!
        if not acct_router.discover_accounts(accounts_root):
            raise acct_router.RoutingError(
                f"No usable isolated Codex accounts found under '{accounts_root}' (fail-closed; "
                "set CODEX_ROUTER_DISABLED=1 or --codex-account-mode off for explicit default-home execution)"
            )

        # 1. Resume path: validate thread affinity BEFORE any account selection/consume + reserve headroom (R1-09, R1-11)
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
            if chosen_alias:
                res_id = acct_router.reserve_for_alias(
                    accounts_root,
                    alias=chosen_alias,
                    job_size=acct_router.effort_to_job_size(str(effort)),
                )
        else:
            # 2. Fresh execution: fail-closed selection + atomic reservation (R1-04, R1-11)
            routing, res_id = resolve_loop_codex_routing(
                st_snap,
                use_cache=not bool(args.fresh),
                dry_run_backup=bool(args.dry_run_backup),
                reserve=True,
                accounts_root=accounts_root,
                allow_paper_truth_audit=(lt == "paper"),
                requested_model=str(model),
            )
            if routing is not None and not routing.get("skipped"):
                merge_codex_routing_state(
                    root,
                    routing,
                    loop_type=lt,
                    expected_round=expected_round,
                    expected_loop_id=expected_loop_id,
                    expected_state_version=expected_ver,
                )
            sel = (routing or {}).get("selected")
            if not sel or not sel.get("codex_home"):
                if res_id:
                    acct_router.release_reservation(accounts_root, res_id)
                raise acct_router.RoutingError("No available isolated Codex account with sufficient headroom (fail-closed)")
            home_path = Path(str(sel["codex_home"]))
            if not home_path.is_dir() or not (home_path / "auth.json").is_file():
                if res_id:
                    acct_router.release_reservation(accounts_root, res_id)
                raise acct_router.RoutingError(f"Selected codex_home '{home_path}' missing auth.json")
            chosen_alias = str(sel.get("alias") or "")
            chosen_home = str(home_path)
            chosen_email = sel.get("email")

    out_md_path = daemon.normalize_local_path(args.out_md) if args.out_md else None
    real_codex = acct_router.resolve_real_codex_bin()
    codex_args: list[str] = ["exec"]
    if args.resume:
        codex_args += ["resume", args.resume]
    codex_args += ["--skip-git-repo-check", "--json", "-m", str(model), "-c", f'model_reasoning_effort="{effort}"']
    if args.resume:
        codex_args += ["-c", f'sandbox_mode="{sandbox}"']
    else:
        codex_args += ["--cd", str(root), "-s", str(sandbox)]
    if out_md_path is not None:
        codex_args += ["-o", str(out_md_path)]
    codex_args.append("-")
    parsed_cmd = acct_router.parse_codex_argv(codex_args)
    cmd = [
        real_codex,
        *codex_routed_bin.inject_exec_mcp_isolation_flags(
            codex_routed_bin.inject_anti_plugin_leak_flags(codex_args, parsed_cmd),
            parsed_cmd,
        ),
    ]

    cli_timeout = getattr(args, "timeout", None)
    cli_startup_timeout = getattr(args, "startup_timeout", None)
    excluded_aliases: set[str] = set()
    max_failover_attempts = 1 if (args.resume or not routing_enabled) else 3
    attempt_idx = 0
    while True:
        attempt_idx += 1
        env = os.environ.copy()
        if chosen_home:
            env["CODEX_HOME"] = chosen_home
        capture_spec = (
            (chosen_alias, chosen_home, chosen_email, str(root), accounts_root)
            if (not args.resume and chosen_alias and chosen_home)
            else None
        )
        pre_fp = (
            _snapshot_git_worktree_fingerprint(root)
            if (not args.resume and routing_enabled and str(sandbox) != "read-only")
            else None
        )
        actual_alias = chosen_alias
        inner_tried: set[str] = set()
        try:
            rc, captured_tid = codex_routed_bin.run_supervised_codex(
                cmd,
                env=env,
                capture_thread_for=capture_spec,
                cwd=str(root),
                input_bytes=prompt_text.encode("utf-8"),
                timeout_sec=cli_timeout,
                startup_timeout_sec=cli_startup_timeout,
                tried_aliases_out=inner_tried,
            )
            if captured_tid and chosen_alias:
                owner = acct_router.lookup_thread_account(captured_tid, accounts_root=accounts_root) or {}
                actual_alias = str(owner.get("alias") or chosen_alias)
                print(
                    f"[loop-codex] thread_id={captured_tid} pinned to alias={actual_alias}",
                    file=sys.stderr,
                )
        finally:
            if res_id:
                acct_router.release_reservation(accounts_root, res_id)
                res_id = None
            for _al in {chosen_alias, actual_alias, *inner_tried}:
                if _al:
                    acct_router.invalidate_cache(accounts_root, _al)

        excluded_aliases.update(a for a in (chosen_alias, actual_alias, *inner_tried) if a)
        if rc == 0 or rc in (124, 141) or attempt_idx >= max_failover_attempts or len(excluded_aliases) >= max_failover_attempts or not chosen_alias:
            return rc

        # Mid-run quota exhaustion failover: if run_supervised_codex could not replay pre-work
        # (e.g. account exhausted mid-audit or before editing any file), automatically switch
        # to another available account when disk state is clean or sandbox is read-only.
        exhausted_now = any(
            acct_router.is_alias_quota_exhausted(accounts_root, a)
            for a in (actual_alias, chosen_alias)
            if a
        )
        if not exhausted_now:
            return rc
        override = acct_router.get_manual_override(accounts_root)
        if override and str(override.get("mode") or "").lower() == "strict":
            return rc
        safe_to_retry = (
            str(sandbox) == "read-only"
            or (pre_fp is not None and _snapshot_git_worktree_fingerprint(root) == pre_fp)
        )
        if not safe_to_retry:
            print(
                f"[loop-codex] account '{actual_alias}' hit usage limit after modifying workspace files; "
                f"marked exhausted so the next call automatically switches to another account.",
                file=sys.stderr,
            )
            return rc

        if out_md_path is not None and out_md_path.is_file():
            try:
                out_md_path.unlink()
            except OSError:
                pass
        try:
            routing, res_id = resolve_loop_codex_routing(
                st_snap,
                use_cache=True,
                dry_run_backup=bool(args.dry_run_backup),
                reserve=True,
                accounts_root=accounts_root,
                allow_paper_truth_audit=(lt == "paper"),
                excluded_aliases=excluded_aliases,
                requested_model=str(model),
            )
        except Exception:
            return rc
        sel = (routing or {}).get("selected")
        if not sel or not sel.get("codex_home") or str(sel.get("alias") or "") in excluded_aliases:
            if res_id:
                acct_router.release_reservation(accounts_root, res_id)
                res_id = None
            return rc
        next_home = Path(str(sel["codex_home"]))
        if not next_home.is_dir() or not (next_home / "auth.json").is_file():
            if res_id:
                acct_router.release_reservation(accounts_root, res_id)
                res_id = None
            return rc
        next_alias = str(sel.get("alias") or "")
        print(
            f"[loop-codex] account '{chosen_alias}' exhausted mid-run; automatically switching to '{next_alias}'",
            file=sys.stderr,
        )
        if routing is not None and not routing.get("skipped"):
            merge_codex_routing_state(
                root,
                routing,
                loop_type=lt,
                expected_round=expected_round,
                expected_loop_id=expected_loop_id,
                expected_state_version=expected_ver,
            )
        chosen_alias = next_alias
        chosen_home = str(next_home)
        chosen_email = sel.get("email")


def cmd_run_cycle(args: argparse.Namespace) -> int:
    """Execute one atomic automated review cycle inside the active batch (Tier-1 Codex -> optional push -> Tier-2 Web)."""
    root = daemon.normalize_local_path(args.project_root)
    lt = _resolve_loop_type(root, args.loop_type)
    st = load_state(root, lt)
    relay_planning.check_dispatch(st, root)
    if not st or not st.get("active_batch"):
        raise RuntimeError(f"no active batch for {lt} loop in {root}; run 'next-round' first")

    batch_dir = root / "workflow" / st["active_batch"]
    att_dir = batch_dir / "attachments"
    att_dir.mkdir(parents=True, exist_ok=True)
    steps = st.get("steps") or {}
    relay_cli = Path(__file__).resolve().parent / "relay_cli.py"
    result: dict[str, Any] = {"ok": True, "batch": st["active_batch"], "round": st.get("current_round")}

    # 1. Optional Tier-1 Codex (Code Loop only)
    if lt == "code" and (steps.get("codex_audit") or {}).get("enabled", True) and not args.skip_codex:
        codex_prompt = daemon.normalize_local_path(args.codex_prompt_file) if args.codex_prompt_file else (batch_dir / "00_round_prompt_injection.md")
        codex_out = batch_dir / "02_codex_audit.md"
        rc_c = main([
            "run-codex", str(root),
            "--prompt-file", str(codex_prompt),
            "-o", str(codex_out),
        ])
        result["codex_rc"] = rc_c
        result["codex_audit_md"] = str(codex_out)
        if rc_c != 0:
            result["ok"] = False
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return rc_c

    # The Codex send path publishes once, after the review gates and model check.
    web_step = steps.get("web_audit" if lt == "code" else "web_review") or {}
    send_web = web_step.get("enabled", True) and not args.skip_web
    codex_review = bool(st.get("codex_plan") or client_lib.is_codex_client())

    # Zero-P0 Hard Gate: check BEFORE any git push or Tier-2 Web / 3-Referee dispatch!
    if send_web and not bool(getattr(args, "allow_p0_escalation", False)):
        p0_gate = evaluate_three_referee_gate(root, loop_type=lt)
        if not p0_gate["allowed"]:
            result["ok"] = False
            result["blocked_by_open_p0"] = True
            result["three_referee_gate"] = p0_gate
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 2

    auto_push = (steps.get("handoff_and_push") or {}).get("auto_push")
    if not (send_web and codex_review) and (args.push or (auto_push and not codex_review)):
        push_r = subprocess.run(["git", "-C", str(root), "push", "origin", "HEAD"], capture_output=True, text=True)
        result["git_push_rc"] = push_r.returncode
        if push_r.returncode != 0:
            result.update(ok=False, error="git push failed. Web review was not sent.")
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return push_r.returncode

    # 3. Tier-2 Web Relay send & silent attachment flowback
    if send_web:
        alias = args.web_alias or web_step.get("alias")
        if not alias:
            raise ValueError("web alias not configured")
        if codex_review and auto_push is False:
            raise ValueError("Codex web review blocked: auto_push is disabled for this loop")
        md_files = [str(daemon.normalize_local_path(f)) for f in (args.md_file or [])]
        if not md_files:
            for cand_name in ("01_handoff.md", "02_codex_audit.md"):
                cand = batch_dir / cand_name
                if cand.is_file():
                    md_files.append(str(cand))
        web_out = batch_dir / ("03_web_diagnosis.md" if lt == "code" else "03_web_review.md")
        web_prompt = args.web_prompt or (
            f"Please complete the audit strictly following the attached files and Round {st.get('current_round')} requirements, "
            f"reply in English, and conclude with the structured Dual-Model Convergence Declaration and .md attachment."
        )
        cmd = [
            sys.executable, str(relay_cli), "send",
            "-a", str(alias),
            "--repo-dir", str(root),
            "-p", web_prompt,
            "-o", str(web_out),
            "--download-attachments",
            "--attachments-dir", str(att_dir),
            "--wait",
        ]
        if codex_review:
            cmd.append("--codex-review")
        for mf in md_files:
            cmd += ["-f", mf]
        wr = subprocess.run(cmd, capture_output=True, text=True)
        result["web_relay_rc"] = wr.returncode
        result["web_out_md"] = str(web_out)
        try:
            job = json.loads(wr.stdout)
        except ValueError:
            job = {}
        if wr.returncode != 0:
            result["ok"] = False
            result["web_relay_stderr"] = job.get("error") or wr.stderr.strip()[-500:]
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return wr.returncode
        if codex_review:
            receipt = job.get("repo_context") or {}
            if not (job.get("repo_context_injected") and receipt.get("push_verified")):
                raise RuntimeError("Missing verified Codex web review publication receipt")
            result["repo_context"] = receipt
        att_digests = []
        for f in sorted(att_dir.rglob("*")):
            if f.is_file() and f.stat().st_size > 0:
                att_digests.append({
                    "path": str(f),
                    "relpath": str(f.relative_to(att_dir)),
                    "name": f.name,
                    "size_bytes": f.stat().st_size,
                    "sha256": compute_file_sha256(f),
                })
        result["attachments"] = att_digests

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_stop(args: argparse.Namespace) -> int:
    """Manually stop a loop (e.g., after >4-round human reminder) and immediately revoke router auth."""
    root = daemon.normalize_local_path(args.project_root)
    lt = _resolve_loop_type(root, args.loop_type)
    reason = args.reason or "manually stopped by user"
    with loop_state_lock(root, lt):
        st = load_state(root, lt)
        if not st:
            raise RuntimeError(f"loop_state not initialized in {root}")
        st["status"] = "stopped_by_user"
        st.pop("codex_pause_review", None)
        st["stop_reason"] = reason
        st["stopped_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        reasons = list(st.get("last_stop_reasons") or [])
        reasons.append(f"stopped_by_user: {reason}")
        st["last_stop_reasons"] = reasons[-10:]
        save_state(root, st)
        st_after = json.loads(json.dumps(st))

    if st_after.get("loop_type") == "code":
        sync_active_loop_router_context(st_after)
    elif st_after.get("loop_type") == "paper":
        sync_active_loop_router_context(st_after, allow_paper_truth_audit=True)

    print(
        json.dumps(
            {
                "ok": True,
                "loop_type": st_after["loop_type"],
                "status": st_after["status"],
                "current_round": st_after.get("current_round", 0),
                "stop_reason": reason,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_resume(args: argparse.Namespace) -> int:
    """Resume a paused loop after human acknowledgement, resetting rounds_since_human_ack to 0."""
    root = daemon.normalize_local_path(args.project_root)
    lt = _resolve_loop_type(root, args.loop_type)
    with loop_state_lock(root, lt):
        st = load_state(root, lt)
        if not st:
            raise RuntimeError(f"loop_state not initialized in {root}")
        cur_status = str(st.get("status") or "")
        if "codex_pause_review" in st:
            raise ValueError("This loop is awaiting pause review. Use assess and plan-round.")
        campaign = relay_campaign.lookup(root, lt, st)
        if campaign:
            # A model-authored note cannot release its own checkpoint. The
            # registry must first bind a newer authorized user turn.
            if (cur_status != "paused" or campaign["state"] != "active" or not (args.note or "").strip()
                    or not campaign.get("anchor") or campaign["anchor"] == st.get("campaign_pause_anchor")):
                raise ValueError("A paused campaign requires a new user-authorized turn and resume --note.")
        if cur_status in TERMINAL_STATUSES and not args.force:
            raise RuntimeError(
                f"cannot resume terminal status '{cur_status}'; reconfigure or pass --force"
            )
        hold = st.pop("codex_hold", None)
        st["status"] = "running" if hold and hold["from"] == "running" else "active"
        if campaign:
            st.pop("campaign_pause_anchor", None)
            # Check the prospective state to distinguish a paused, reserved
            # final slot from a request to open work beyond the shared cap.
            if not relay_planning.runnable(relay_campaign.lookup(root, lt, st), in_flight=st["status"] == "running"):
                raise ValueError("A campaign limit or independent hold still applies.")
        if hold:
            st["codex_reassess"] = True
        st["rounds_since_human_ack"] = 0
        st["last_human_ack_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        if args.note:
            st["last_human_note"] = args.note
        save_state(root, st)
        st_after = json.loads(json.dumps(st))

    if st_after.get("loop_type") == "code":
        sync_active_loop_router_context(st_after)

    print(
        json.dumps(
            {
                "ok": True,
                "loop_type": st_after["loop_type"],
                "status": st_after["status"],
                "current_round": st_after.get("current_round", 0),
                "rounds_since_human_ack": 0,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_while_loop(args: argparse.Namespace) -> int:
    """True while-loop executor: runs full rounds continuously until completed, budget_exhausted, stopped_by_user, or paused."""
    root = daemon.normalize_local_path(args.project_root)
    lt = _resolve_loop_type(root, args.loop_type)
    history: list[dict[str, Any]] = []
    final_status = "unknown"
    stop_reasons: list[str] = []
    first_iter = True

    while True:
        st = load_state(root, lt)
        if not st:
            raise RuntimeError(f"loop_state not initialized in {root}; run 'configure' first")
        cur_status = str(st.get("status") or "")
        if cur_status in TERMINAL_STATUSES:
            final_status = cur_status
            stop_reasons = list(st.get("last_stop_reasons") or [])
            break

        # Explicitly invoking while-loop on a paused loop acknowledges the prior human checkpoint
        if first_iter and cur_status == "paused":
            if st.get("codex_hold") or st.get("codex_reassess") or relay_campaign.lookup(root, lt, st):
                raise ValueError("Human decision required. Use resume after acknowledgement, then assess.")
            with loop_state_lock(root, lt):
                st_p = load_state(root, lt)
                if st_p and st_p.get("status") == "paused":
                    st_p["status"] = "active"
                    st_p["rounds_since_human_ack"] = 0
                    st_p["last_human_ack_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
                    save_state(root, st_p)
        first_iter = False

        next_r = len(st.get("rounds") or []) + 1
        slug = f"{args.slug_prefix}_r{next_r:02d}" if args.slug_prefix else None
        ok, opened = _open_next_round(
            root,
            lt,
            slug=slug,
            force=False,
            fresh_quota=bool(args.fresh_quota),
            dry_run_backup=bool(args.dry_run_backup),
            skip_codex_probe=bool(args.skip_codex_probe),
        )
        if not ok:
            final_status = str(opened.get("status") or cur_status or "stopped")
            stop_reasons = [str(opened.get("reason") or "could not open next round")]
            break

        batch_dir = Path(opened["batch"]["paths"]["batch_dir"])
        verdict_json_path = batch_dir / "05_round_verdict.json"
        env = os.environ.copy()
        env.update({
            "LOOP_PROJECT_ROOT": str(root),
            "LOOP_TYPE": str(opened["loop_type"]),
            "LOOP_ROUND": str(opened["round"]),
            "LOOP_BATCH_DIR": str(batch_dir),
            "LOOP_ATTACHMENTS_DIR": str(opened["batch"]["paths"]["attachments_dir"]),
            "LOOP_PROMPT_INJECTION_MD": str(opened["prompt_injection_md"]),
            "LOOP_VERDICT_JSON": str(verdict_json_path),
            "LOOP_STATE_PATH": str(state_path(root, lt)),
        })

        proc = subprocess.run(args.work_cmd, shell=True, cwd=str(root), env=env)
        if proc.returncode != 0:
            raise RuntimeError(f"while-loop round {opened['round']} work_cmd failed with rc={proc.returncode}")
        if not verdict_json_path.is_file():
            raise FileNotFoundError(
                f"while-loop round {opened['round']} work_cmd did not write {verdict_json_path}"
            )
        vp = json.loads(verdict_json_path.read_text(encoding="utf-8"))

        recorded = _record_round_core(
            root,
            lt,
            round_override=int(opened["round"]),
            verdict=str(vp["verdict"]),
            p0_count_arg=vp.get("p0_count"),
            p1_count_arg=vp.get("p1_count"),
            resolved_ids_in=list(vp.get("resolved_ids") or []),
            new_issues_in=list(vp.get("new_issues") or []),
            open_issues_list=list(vp.get("open_issues") or []),
            new_direction_proposed=bool(vp.get("new_direction_proposed", False)),
            disagreement=str(vp.get("disagreement") or "aligned"),
            goal_achieved=vp.get("goal_achieved"),
            roadmap_updated=bool(vp.get("roadmap_updated", False)),
            strategic_fork=bool(vp.get("strategic_fork", False)),
            commit_sha_arg=vp.get("commit_sha"),
            evidence_files_in=list(vp.get("evidence_files") or []),
            verify_sha256_in=list(vp.get("verify_sha256") or []),
            tests_verified=vp.get("tests_verified"),
            tier1_verdict=vp.get("tier1_verdict"),
            tier2_verdict=vp.get("tier2_verdict"),
            fixer=vp.get("fixer"),
            local_test_seconds=vp.get("local_test_seconds"),
            local_test_cmd=vp.get("local_test_cmd"),
            perf_detour_applied=bool(vp.get("perf_detour_applied", False)),
            perf_before_seconds=vp.get("perf_before_seconds"),
            perf_profile_file=vp.get("perf_profile_file"),
            perf_irreducible_reason=vp.get("perf_irreducible_reason"),
            summary=str(vp.get("summary") or ""),
        )
        history.append({
            "round": opened["round"],
            "batch": opened["batch"]["batch_name"],
            "status": recorded["status"],
            "should_continue": recorded["should_continue"],
            "reminder_triggered": recorded.get("reminder_triggered", False),
            "rounds_since_human_ack": recorded.get("rounds_since_human_ack", 0),
            "stop_reasons": recorded["stop_reasons"],
        })
        final_status = str(recorded["status"])
        stop_reasons = list(recorded["stop_reasons"])

        # Human intervention (`paused` / reminder) or terminal (`completed` / `budget_exhausted`) stops ONLY after full round!
        if not recorded["should_continue"]:
            break

    print(
        json.dumps(
            {
                "ok": True,
                "loop_type": lt,
                "rounds_executed": len(history),
                "final_status": final_status,
                "reminder_triggered": any("human_reminder:" in r for r in stop_reasons),
                "stop_reasons": stop_reasons,
                "history": history,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _is_code_file_path(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/").lstrip("./")
    low = norm.lower()
    for seg in NON_CODE_PATH_SEGMENTS:
        if low.startswith(seg) or f"/{seg}" in low:
            return False
    return Path(norm).suffix.lower() in CODE_FILE_SUFFIXES


def _is_core_or_runner_path(rel_path: str) -> bool:
    low = rel_path.replace("\\", "/").lstrip("./").lower()
    if low.startswith("tests/") or "/tests/" in low or Path(low).name.startswith("test_"):
        return False
    return any(h in low for h in CORE_OR_RUNNER_HINTS)


def _is_fidelity_sensitive_path(rel_path: str) -> bool:
    low = rel_path.replace("\\", "/").lstrip("./").lower()
    if low.startswith("tests/") or "/tests/" in low or Path(low).name.startswith("test_"):
        return False
    return any(h in low for h in FIDELITY_SENSITIVE_HINTS)


def _plan_fidelity_diff_assessment(diff_stats: dict[str, Any]) -> tuple[bool, list[str], int]:
    """Classify post-audit code diff: sensitive-file edits (even 1 line) or >50 non-core lines invalidate audit."""
    if diff_stats.get("unavailable"):
        return True, [], int(diff_stats.get("changed_code_lines") or 0)
    changed_files = list(diff_stats.get("changed_code_files") or [])
    changed_lines = int(diff_stats.get("changed_code_lines") or 0)
    sensitive_files = [f for f in changed_files if _is_fidelity_sensitive_path(f)]
    is_material = bool(sensitive_files) or (changed_lines > FIDELITY_MINOR_NONCORE_LINE_CAP)
    return is_material, sensitive_files, changed_lines


def _sha_matches(a: str | None, b: str | None) -> bool:
    if not is_valid_commit_sha(a) or not is_valid_commit_sha(b):
        return False
    al = str(a).strip().lower()
    bl = str(b).strip().lower()
    return al.startswith(bl) or bl.startswith(al)


def _parse_git_numstat_code_lines(stdout: str) -> tuple[int, list[str]]:
    total = 0
    files: list[str] = []
    for raw in stdout.splitlines():
        parts = raw.split("\t")
        if len(parts) < 3:
            continue
        added_s, deleted_s, rel = parts[0], parts[1], parts[-1]
        if not _is_code_file_path(rel):
            continue
        files.append(rel)
        if added_s.isdigit():
            total += int(added_s)
        if deleted_s.isdigit():
            total += int(deleted_s)
    return total, files


def _git_code_diff_stats(root: Path, base_commit: str | None) -> dict[str, Any]:
    head_sha = detect_git_commit(root)
    committed_lines = 0
    committed_files: list[str] = []
    dirty_lines = 0
    dirty_files: list[str] = []
    effective_base = base_commit
    unavailable = not head_sha

    if head_sha:
        if not effective_base:
            parent_cp = subprocess.run(
                ["git", "-C", str(root), "rev-parse", "--verify", "HEAD~1"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            effective_base = parent_cp.stdout.strip() if parent_cp.returncode == 0 else EMPTY_GIT_TREE_SHA
        if effective_base and not _sha_matches(effective_base, head_sha):
            diff_cp = subprocess.run(
                ["git", "-C", str(root), "diff", "--numstat", f"{effective_base}..HEAD"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if diff_cp.returncode == 0:
                committed_lines, committed_files = _parse_git_numstat_code_lines(diff_cp.stdout)
            else:
                unavailable = True

        wt_cp = subprocess.run(
            ["git", "-C", str(root), "diff", "--numstat", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if wt_cp.returncode == 0:
            wt_lines, wt_files = _parse_git_numstat_code_lines(wt_cp.stdout)
            dirty_lines += wt_lines
            dirty_files.extend(wt_files)
        else:
            unavailable = True

        untracked_cp = subprocess.run(
            ["git", "-C", str(root), "ls-files", "--others", "--exclude-standard"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if untracked_cp.returncode == 0:
            for rel in untracked_cp.stdout.splitlines():
                rel = rel.strip()
                if not rel or not _is_code_file_path(rel):
                    continue
                dirty_files.append(rel)
                fpath = root / rel
                try:
                    if fpath.is_symlink() or not fpath.is_file():
                        unavailable = True
                        continue
                    dirty_lines += len(fpath.read_text(encoding="utf-8", errors="replace").splitlines())
                except OSError:
                    unavailable = True
        else:
            unavailable = True

    all_files = sorted(set(committed_files + dirty_files))
    core_files = [f for f in all_files if _is_core_or_runner_path(f)]
    return {
        "head_sha": head_sha,
        "effective_base": effective_base,
        "unavailable": unavailable,
        "committed_code_lines": committed_lines,
        "dirty_code_lines": dirty_lines,
        "changed_code_lines": committed_lines + dirty_lines,
        "changed_code_files": all_files,
        "core_or_runner_files": core_files,
        "core_or_runner_touched": bool(core_files),
    }


_SCALE_SCAN_SKIP_DIRS = {
    ".git", ".venv", "venv", "env", "node_modules", "__pycache__", ".pytest_cache",
    ".mypy_cache", "build", "dist", ".worktrees", "workflow", "tests", "test",
}


def _collect_disk_health(
    root: Path,
    *,
    min_free_gb: float = SCALE_SAFETY_MIN_FREE_GB,
    estimated_runs: int | None = None,
    per_run_disk_mb: float | None = None,
) -> dict[str, Any]:
    """Measure real free disk space on workspace, /tmp, and $HOME; project sweep footprint."""
    probe_paths: list[tuple[str, Path]] = [("workspace", root)]
    tmp_path = Path("/tmp")
    if tmp_path.exists():
        probe_paths.append(("tmp", tmp_path))
    home_path = Path.home()
    if home_path.exists():
        probe_paths.append(("home", home_path))

    seen_devs: set[int] = set()
    mounts: list[dict[str, Any]] = []
    reasons: list[str] = []
    ws_free_gb: float | None = None

    for label, p in probe_paths:
        target = p if p.exists() else p.parent
        try:
            dev = os.stat(target).st_dev
        except OSError:
            dev = -1
        if dev != -1 and dev in seen_devs and label != "workspace":
            continue
        if dev != -1:
            seen_devs.add(dev)
        try:
            du = shutil.disk_usage(target)
        except OSError:
            continue
        total_gb = round(du.total / (1024 ** 3), 2)
        free_gb = round(du.free / (1024 ** 3), 2)
        used_pct = round((du.used / du.total) * 100.0, 1) if du.total > 0 else 0.0
        entry = {
            "label": label,
            "path": str(target),
            "total_gb": total_gb,
            "free_gb": free_gb,
            "used_pct": used_pct,
        }
        mounts.append(entry)
        if label == "workspace":
            ws_free_gb = free_gb
        if free_gb < min_free_gb:
            reasons.append(
                f"low_free_disk_{label}: only {free_gb:.2f} GB free on {target} "
                f"(< required floor {min_free_gb:.1f} GB); prune stale artifacts before launching large run"
            )
        if used_pct >= SCALE_SAFETY_MAX_USED_PCT:
            reasons.append(
                f"high_disk_usage_{label}: disk is {used_pct:.1f}% full on {target} "
                f"(>= {SCALE_SAFETY_MAX_USED_PCT:.0f}% hard limit)"
            )

    projected_gb: float | None = None
    if estimated_runs is not None and per_run_disk_mb is not None and estimated_runs > 0 and per_run_disk_mb > 0:
        projected_gb = round((float(estimated_runs) * float(per_run_disk_mb)) / 1024.0, 3)
        if ws_free_gb is not None:
            if projected_gb > ws_free_gb * 0.5:
                reasons.append(
                    f"projected_disk_abuse: {estimated_runs} runs x {per_run_disk_mb:g} MB = {projected_gb:.2f} GB "
                    f"exceeds 50% of available workspace free disk ({ws_free_gb:.2f} GB)"
                )
            elif (ws_free_gb - projected_gb) < min_free_gb:
                reasons.append(
                    f"projected_disk_breaches_floor: {projected_gb:.2f} GB projected output leaves "
                    f"{ws_free_gb - projected_gb:.2f} GB (< {min_free_gb:.1f} GB safety floor)"
                )

    return {
        "ok": len(reasons) == 0,
        "min_free_gb": min_free_gb,
        "mounts": mounts,
        "projected_disk_gb": projected_gb,
        "reasons": reasons,
    }


def _scan_scale_safety_risks(
    root: Path,
    *,
    target_paths: list[str] | None = None,
    max_files: int = 80,
) -> dict[str, Any]:
    """Lightweight static scanner surfacing efficiency, network-leak, and disk-abuse hotspots in project Python code."""
    py_files: list[Path] = []
    if target_paths:
        for raw in target_paths:
            p = Path(raw)
            if not p.is_absolute():
                p = root / p
            if p.is_file() and p.suffix == ".py":
                py_files.append(p)
            elif p.is_dir():
                for child in sorted(p.rglob("*.py")):
                    if any(part in _SCALE_SCAN_SKIP_DIRS for part in child.parts):
                        continue
                    py_files.append(child)
    else:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in sorted(dirnames) if d not in _SCALE_SCAN_SKIP_DIRS and not d.startswith(".")]
            for fn in sorted(filenames):
                if fn.endswith(".py"):
                    py_files.append(Path(dirpath) / fn)
                    if len(py_files) >= max_files:
                        break
            if len(py_files) >= max_files:
                break

    py_files = py_files[:max_files]
    findings: dict[str, list[dict[str, Any]]] = {
        "efficiency": [],
        "network_leak": [],
        "disk_abuse": [],
    }

    http_call_re = re.compile(r"\b(?:requests\.(?:get|post|put|delete|request)|httpx\.(?:get|post|request)|urllib\.request\.urlopen)\s*\(")
    subproc_re = re.compile(r"\bsubprocess\.(?:run|check_output|check_call)\s*\(")
    remote_dl_re = re.compile(r"\b(?:git\s+clone|pip\s+install|hf_hub_download|snapshot_download|wget\s+|curl\s+-)\b")
    b64_img_re = re.compile(r"\b(?:base64\.b64encode|data:image/)\b")
    deepcopy_re = re.compile(r"\b(?:copy\.)?deepcopy\s*\(")
    copytree_re = re.compile(r"\bshutil\.copytree\s*\(")
    heavy_dump_re = re.compile(r"\b(?:torch\.save|pickle\.dump|np\.savez?|joblib\.dump)\s*\(")
    while_true_re = re.compile(r"^\s*while\s+True\s*:")

    for fp in py_files:
        try:
            text = fp.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        lines = text.splitlines()
        rel = str(fp.relative_to(root)) if fp.is_relative_to(root) else str(fp)
        for idx, line in enumerate(lines, start=1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            window = "\n".join(lines[idx - 1 : min(len(lines), idx + 5)])

            # 1. Code efficiency signals
            if deepcopy_re.search(line) and len(findings["efficiency"]) < 20:
                findings["efficiency"].append({
                    "file": rel, "line": idx, "kind": "deepcopy_hotspot",
                    "detail": "deepcopy() detected — verify not inside tight simulation/eval loop",
                })
            if subproc_re.search(line) and "timeout" not in window and len(findings["efficiency"]) < 20:
                findings["efficiency"].append({
                    "file": rel, "line": idx, "kind": "subprocess_missing_timeout",
                    "detail": "subprocess call without explicit timeout= — risk of hung CLI worker",
                })
            if while_true_re.search(line) and "sleep(" not in window and "break" not in window and len(findings["efficiency"]) < 20:
                findings["efficiency"].append({
                    "file": rel, "line": idx, "kind": "unbounded_while_true",
                    "detail": "while True loop without visible sleep/break guard nearby — verify backoff & retry cap",
                })

            # 2. Network traffic leakage signals
            if http_call_re.search(line) and "timeout" not in window and len(findings["network_leak"]) < 20:
                findings["network_leak"].append({
                    "file": rel, "line": idx, "kind": "http_missing_timeout",
                    "detail": "HTTP request without explicit timeout= — risk of hung socket or retry storm",
                })
            if remote_dl_re.search(line) and len(findings["network_leak"]) < 20:
                findings["network_leak"].append({
                    "file": rel, "line": idx, "kind": "remote_fetch_in_code",
                    "detail": "Remote fetch/install/clone call found — ensure cached once before multi-worker fan-out",
                })
            if b64_img_re.search(line) and any(k in window.lower() for k in ("prompt", "message", "content", "payload", "codex", "openai", "gemini")) and len(findings["network_leak"]) < 20:
                findings["network_leak"].append({
                    "file": rel, "line": idx, "kind": "binary_or_image_in_prompt",
                    "detail": "Base64/image payload near LLM prompt builder — verify no multi-turn proxy bandwidth leak",
                })

            # 3. Disk space abuse signals
            if copytree_re.search(line) and len(findings["disk_abuse"]) < 20:
                findings["disk_abuse"].append({
                    "file": rel, "line": idx, "kind": "shutil_copytree_duplication",
                    "detail": "shutil.copytree() found — ensure not duplicating repos/datasets per run (prefer symlinks/read-only share)",
                })
            if heavy_dump_re.search(line) and len(findings["disk_abuse"]) < 20:
                findings["disk_abuse"].append({
                    "file": rel, "line": idx, "kind": "heavy_binary_dump",
                    "detail": "Binary artifact serialization found — verify per-run size cap, compression, and retention/cleanup",
                })

    return {
        "scanned_files_count": len(py_files),
        "counts": {k: len(v) for k, v in findings.items()},
        "findings": findings,
    }


def record_scale_safety_audit(
    root: Path,
    *,
    accounts: int = 2,
    cli_threads: int = 2,
    efficiency_ok: bool = False,
    network_ok: bool = False,
    disk_ok: bool = False,
    projected_disk_gb: float | None = None,
    projected_net_mb: float | None = None,
    estimated_runs: int | None = None,
    profile_file: str | None = None,
    notes: str = "",
) -> dict[str, Any]:
    """Persist HEAD-bound 3-way scale-safety audit attestation in workflow/loop_state_code.json."""
    diff_stats = _git_code_diff_stats(root, None)
    head_sha = diff_stats["head_sha"]
    dirty_lines = int(diff_stats["dirty_code_lines"])
    record = {
        "head_sha": head_sha,
        "dirty_code_lines_at_audit": dirty_lines,
        "accounts": int(accounts),
        "cli_threads": int(cli_threads),
        "efficiency_ok": bool(efficiency_ok),
        "network_ok": bool(network_ok),
        "disk_ok": bool(disk_ok),
        "all_passed": bool(efficiency_ok and network_ok and disk_ok),
        "projected_disk_gb": projected_disk_gb,
        "projected_net_mb": projected_net_mb,
        "estimated_runs": estimated_runs,
        "profile_file": profile_file,
        "notes": str(notes or "").strip(),
        "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    with loop_state_lock(root, "code"):
        st = load_state(root, "code")
        if not isinstance(st, dict) or st.get("loop_type") != "code":
            raise RuntimeError(
                "workflow/loop_state_code.json is not configured; run `loop_controller.py configure <root> --loop-type code` first."
            )
        st["scale_safety_audit"] = record
        save_state(root, st)
    return {"ok": True, "scale_safety_audit": record}


def _resolve_dossier_path(root: Path, dossier_file: str) -> tuple[Path, str]:
    raw = str(dossier_file or "").strip()
    if not raw:
        raise ValueError("--dossier-file is required and must point to a non-empty plan-fidelity audit markdown file.")
    is_abs_like = (
        raw.startswith(("/", "~", "\\\\"))
        or bool(re.match(r"^[A-Za-z]:[\\/]", raw))
        or Path(raw).is_absolute()
    )
    if is_abs_like:
        cand = daemon.normalize_local_path(raw).resolve()
    else:
        cand = (root / raw).resolve()
    try:
        rel = str(cand.relative_to(root.resolve()))
    except ValueError:
        rel = str(cand)
    return cand, rel


def record_plan_fidelity_audit(
    root: Path,
    *,
    plan_compared_ok: bool = False,
    no_cheating_ok: bool = False,
    mechanism_active_ok: bool = False,
    baseline_beat_ok: bool = False,
    primary_metric: str = "",
    method_score: float | None = None,
    best_baseline_score: float | None = None,
    lower_is_better: bool = False,
    baseline_arms: str = "",
    baseline_waiver_reason: str = "",
    dossier_file: str = "",
    trace_file: str | None = None,
    mechanism_activations: int | None = None,
    omissions_count: int = 0,
    compromises_count: int = 0,
    web_reviewed: bool = False,
    notes: str = "",
) -> dict[str, Any]:
    """Persist HEAD-bound Post-First-Green Plan-Fidelity, Anti-Cheating & Full-Baseline Dominance attestation."""
    dossier_abs, dossier_rel = _resolve_dossier_path(root, dossier_file)
    if not dossier_abs.is_file():
        raise FileNotFoundError(f"Plan-fidelity dossier file does not exist: {dossier_abs}")
    dossier_bytes = dossier_abs.read_bytes()
    if len(dossier_bytes.strip()) == 0:
        raise ValueError(f"Plan-fidelity dossier file is empty: {dossier_abs}")
    dossier_sha256 = hashlib.sha256(dossier_bytes).hexdigest()

    trace_rel: str | None = None
    trace_abs_str: str | None = None
    trace_sha256: str | None = None
    trace_bytes_len: int | None = None
    if trace_file and str(trace_file).strip():
        t_abs, t_rel = _resolve_dossier_path(root, str(trace_file))
        if not t_abs.is_file():
            raise FileNotFoundError(f"Spot-checked raw trace file does not exist: {t_abs}")
        t_bytes = t_abs.read_bytes()
        if len(t_bytes.strip()) == 0:
            raise ValueError(f"Spot-checked raw trace file is empty: {t_abs}")
        trace_rel = t_rel
        trace_abs_str = str(t_abs)
        trace_sha256 = hashlib.sha256(t_bytes).hexdigest()
        trace_bytes_len = len(t_bytes)

    diff_stats = _git_code_diff_stats(root, None)
    head_sha = diff_stats["head_sha"]
    dirty_lines = int(diff_stats["dirty_code_lines"])
    mech_val = int(mechanism_activations) if mechanism_activations is not None else None
    mech_count_ok = (mech_val is None) or (mech_val > 0)

    arms_list = [a.strip() for a in str(baseline_arms or "").split(",") if a.strip()]
    waiver = str(baseline_waiver_reason or "").strip()
    primary_gain: float | None = None
    score_gain_ok = True
    if method_score is not None and best_baseline_score is not None:
        m_val = float(method_score)
        b_val = float(best_baseline_score)
        primary_gain = (b_val - m_val) if lower_is_better else (m_val - b_val)
        score_gain_ok = (primary_gain > 0.0) or bool(waiver)
    arms_count_ok = (len(arms_list) == 0) or (len(arms_list) >= 2) or bool(waiver)
    # Note: baseline_beat_ok is enforced on check-plan-fidelity & confirmation/large_sweep;
    # numeric loss (score_gain_ok=False) or single-arm list always fails closed immediately!
    all_passed = bool(
        plan_compared_ok
        and no_cheating_ok
        and mechanism_active_ok
        and mech_count_ok
        and score_gain_ok
        and arms_count_ok
        and dirty_lines == 0
        and bool(head_sha)
    )
    record = {
        "head_sha": head_sha,
        "dirty_code_lines_at_audit": dirty_lines,
        "plan_compared_ok": bool(plan_compared_ok),
        "no_cheating_ok": bool(no_cheating_ok),
        "mechanism_active_ok": bool(mechanism_active_ok),
        "mechanism_activations": mech_val,
        "baseline_beat_ok": bool(baseline_beat_ok or waiver),
        "primary_metric": str(primary_metric or "").strip() or None,
        "method_score": float(method_score) if method_score is not None else None,
        "best_baseline_score": float(best_baseline_score) if best_baseline_score is not None else None,
        "lower_is_better": bool(lower_is_better),
        "primary_metric_gain": round(primary_gain, 6) if primary_gain is not None else None,
        "baseline_arms": arms_list,
        "baseline_waiver_reason": waiver or None,
        "omissions_count": max(0, int(omissions_count or 0)),
        "compromises_count": max(0, int(compromises_count or 0)),
        "dossier_file": dossier_rel,
        "dossier_abs_path": str(dossier_abs),
        "dossier_sha256": dossier_sha256,
        "dossier_bytes": len(dossier_bytes),
        "trace_file": trace_rel,
        "trace_abs_path": trace_abs_str,
        "trace_sha256": trace_sha256,
        "trace_bytes": trace_bytes_len,
        "web_reviewed": bool(web_reviewed),
        "all_passed": all_passed,
        "notes": str(notes or "").strip(),
        "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    with loop_state_lock(root, "code"):
        st = load_state(root, "code")
        if not isinstance(st, dict) or st.get("loop_type") != "code":
            raise RuntimeError(
                "workflow/loop_state_code.json is not configured; run `loop_controller.py configure <root> --loop-type code` first."
            )
        st["plan_fidelity_audit"] = record
        save_state(root, st)
    return {"ok": True, "plan_fidelity_audit": record}


def evaluate_plan_fidelity_gate(
    root: Path,
    *,
    require_web_review: bool = True,
    require_baseline_beat: bool = True,
    require_audit: bool = True,
) -> dict[str, Any]:
    """Fail-closed Post-First-Green / Pre-Scale-Up Plan-Fidelity, Mechanism-Activation & Anti-Cheating Gate.

    Verifies:
      1. Valid loop_controller-managed `workflow/loop_state_code.json` and clean committed `HEAD`.
      2. HEAD-bound `plan_fidelity_audit` recorded via `record-fidelity-audit` covering:
         - Itemized Plan-vs-Implementation matrix (`plan_compared_ok`)
         - Prompt/Harness/Eval anti-cheating & anti-isomorphism check (`no_cheating_ok`)
         - Core mechanism non-trivial activation (`mechanism_active_ok` and `mechanism_activations > 0` if supplied)
         - Non-empty tamper-checked dossier markdown (`dossier_file` + live `dossier_sha256` match)
      3. When `require_web_review=True`, verifies the dossier & code have been reviewed by ChatGPT Web
         `6.3 Astra Pro` (either `web_reviewed=True` on the fidelity record OR a passing `tier2_verdict`
         recorded on the audited `HEAD` / current code-equivalent `HEAD` in `rounds`).
    """
    st = load_state(root, "code")
    valid_state = (
        isinstance(st, dict)
        and st.get("loop_type") == "code"
        and isinstance(st.get("rounds"), list)
        and isinstance(st.get("termination"), dict)
    )
    if not valid_state:
        return {
            "ok": not require_audit,
            "allowed": not require_audit,
            "enforced": bool(require_audit),
            "require_web_review": bool(require_web_review),
            "reasons": (
                ["unconfigured_or_stub_loop_state: initialize `workflow/loop_state_code.json` with `loop_controller.py configure <root> --loop-type code` first."]
                if require_audit
                else []
            ),
            "warnings": [],
            "recorded_audit": None,
            "next_action": (
                "BLOCKED: run `loop_controller.py configure <root> --loop-type code`, complete the 4-point Plan-Fidelity audit, and record via `record-fidelity-audit`."
                if require_audit
                else "Plan-fidelity gate not enforced."
            ),
        }

    rec = st.get("plan_fidelity_audit") if isinstance(st.get("plan_fidelity_audit"), dict) else None
    enforced = bool(require_audit or (rec is not None))
    diff_now = _git_code_diff_stats(root, None)
    head_sha = diff_now["head_sha"]
    dirty_lines = int(diff_now["dirty_code_lines"])
    reasons: list[str] = []
    warnings: list[str] = []

    if rec is None:
        msg = (
            "missing_plan_fidelity_audit: after first-green / target-achieved build, audit Plan-vs-Implementation fidelity, "
            "prompt/harness anti-cheating, and core mechanism activation (>0), write `05_plan_fidelity_and_integrity_audit.md`, "
            "push, and record via `loop_controller.py record-fidelity-audit <root> --plan-compared-ok --no-cheating-ok --mechanism-active-ok --mechanism-activations <N> --dossier-file <path>`."
        )
        if enforced:
            reasons.append(msg)
        else:
            warnings.append(msg)
        return {
            "ok": not enforced,
            "allowed": not enforced,
            "enforced": enforced,
            "require_web_review": bool(require_web_review),
            "head_sha": head_sha,
            "dirty_code_lines": dirty_lines,
            "recorded_audit": None,
            "web_review_satisfied": False,
            "reasons": reasons,
            "warnings": warnings,
            "next_action": (
                "BLOCKED: complete the Post-First-Green Plan-Fidelity, Mechanism-Activation & Anti-Cheating Audit, write dossier, record via `record-fidelity-audit`, push, and submit to ChatGPT Web 6.3 Astra Pro."
                if enforced
                else "ADVISORY: record a Plan-Fidelity audit via `record-fidelity-audit` before scaling up or writing the paper."
            ),
        }

    if not head_sha:
        reasons.append("not_a_git_commit: cannot bind plan_fidelity_audit to a git HEAD commit")
    if dirty_lines > 0:
        reasons.append(
            f"dirty_code_tree_after_plan_fidelity_audit: {dirty_lines} uncommitted code lines; commit and re-run `record-fidelity-audit`"
        )
    if int(rec.get("dirty_code_lines_at_audit") or 0) > 0:
        reasons.append(
            f"plan_fidelity_audit_recorded_on_dirty_tree: {rec.get('dirty_code_lines_at_audit')} dirty code lines existed when audit was recorded; commit cleanly and re-run `record-fidelity-audit`"
        )

    rec_sha = rec.get("head_sha")
    code_changed_since_audit = False
    if head_sha and rec_sha and not _sha_matches(rec_sha, head_sha):
        diff_since = _git_code_diff_stats(root, str(rec_sha))
        is_material, sens_files, changed_since_lines = _plan_fidelity_diff_assessment(diff_since)
        if is_material:
            code_changed_since_audit = True
            detail = (
                f"touched fidelity-sensitive files {sens_files[:5]}"
                if sens_files
                else f"{changed_since_lines} non-core code lines changed (> {FIDELITY_MINOR_NONCORE_LINE_CAP} cap)"
            )
            reasons.append(
                f"stale_plan_fidelity_audit: recorded on {str(rec_sha)[:9]} but by HEAD {str(head_sha)[:9]} {detail}; re-verify and re-run `record-fidelity-audit`"
            )
        elif changed_since_lines > 0:
            warnings.append(
                f"minor_noncore_code_tweak_since_fidelity_audit: +{changed_since_lines} non-core code lines in {list(diff_since.get('changed_code_files') or [])[:5]} since {str(rec_sha)[:9]} (tolerated without forcing Web Pro re-review)"
            )

    if not rec.get("plan_compared_ok"):
        reasons.append("plan_fidelity_incomplete: missing `--plan-compared-ok` (itemized Plan-vs-Implementation matrix not verified)")
    if not rec.get("no_cheating_ok"):
        reasons.append("plan_fidelity_incomplete: missing `--no-cheating-ok` (prompt spoiler / Track-2 isomorphism / eval leakage check not verified)")
    if not rec.get("mechanism_active_ok"):
        reasons.append("plan_fidelity_incomplete: missing `--mechanism-active-ok` (core mechanism non-trivial activation not verified)")
    mech_val = rec.get("mechanism_activations")
    if mech_val is not None and int(mech_val) <= 0:
        reasons.append(
            f"zero_mechanism_activation: recorded mechanism_activations={mech_val} (<= 0); claimed core mechanism did NOT fire — fix prompt spoiler / bypass before advancing"
        )

    waiver_txt = str(rec.get("baseline_waiver_reason") or "").strip()
    m_score = rec.get("method_score")
    b_score = rec.get("best_baseline_score")
    low_better = bool(rec.get("lower_is_better"))
    if m_score is not None and b_score is not None:
        gain_val = (float(b_score) - float(m_score)) if low_better else (float(m_score) - float(b_score))
        if gain_val <= 0.0 and not waiver_txt:
            metric_lbl = rec.get("primary_metric") or "primary_metric"
            cmp_lbl = "lower" if low_better else "higher"
            reasons.append(
                f"no_primary_metric_gain_over_baselines: {metric_lbl} method={m_score} did NOT beat best baseline={b_score} ({cmp_lbl} is better, gain={gain_val:+.4f}); fix method/pricing on dev BEFORE launching large confirmation sweeps!"
            )
    arms_rec = list(rec.get("baseline_arms") or [])
    if len(arms_rec) == 1 and not waiver_txt:
        reasons.append(
            f"incomplete_baseline_subset: only 1 baseline arm recorded ({arms_rec}); must compare full baseline matrix (>=2 arms including prior-version/parent & simple controls) on frozen HEAD"
        )
    if require_baseline_beat and not rec.get("baseline_beat_ok") and not waiver_txt:
        reasons.append(
            "missing_full_baseline_dominance_proof: before freeze sign-off or confirmation/large_sweep, evaluate ALL required baselines (prior-version/parent baseline e.g. horizontal_only, simple control e.g. flat_base, random floor, and strong control) on the SAME frozen HEAD dev split and record `--baseline-beat-ok --primary-metric <m> --method-score <M> --best-baseline-score <B> --baseline-arms \"a,b,...\"` (or explicit `--baseline-waiver-reason` for Pareto/boundary studies)."
        )

    dossier_raw = str(rec.get("dossier_file") or rec.get("dossier_abs_path") or "").strip()
    expected_sha = str(rec.get("dossier_sha256") or "").strip()
    if not dossier_raw or not expected_sha:
        reasons.append("missing_plan_fidelity_dossier: dossier path or SHA-256 missing in recorded audit")
    else:
        cand_path, _ = _resolve_dossier_path(root, dossier_raw)
        if not cand_path.is_file():
            abs_fallback = Path(str(rec.get("dossier_abs_path") or ""))
            if abs_fallback.is_file():
                cand_path = abs_fallback
        if not cand_path.is_file():
            reasons.append(f"plan_fidelity_dossier_missing: {dossier_raw} no longer exists on disk")
        else:
            live_bytes = cand_path.read_bytes()
            if len(live_bytes.strip()) == 0:
                reasons.append(f"plan_fidelity_dossier_empty: {dossier_raw} is empty")
            else:
                live_sha = hashlib.sha256(live_bytes).hexdigest()
                if live_sha != expected_sha:
                    reasons.append(
                        f"plan_fidelity_dossier_modified: {dossier_raw} SHA-256 changed after audit ({live_sha[:12]} != {expected_sha[:12]}); re-run `record-fidelity-audit`"
                    )

    trace_raw = str(rec.get("trace_file") or rec.get("trace_abs_path") or "").strip()
    expected_trace_sha = str(rec.get("trace_sha256") or "").strip()
    if trace_raw and expected_trace_sha:
        t_cand, _ = _resolve_dossier_path(root, trace_raw)
        if not t_cand.is_file():
            t_abs_fb = Path(str(rec.get("trace_abs_path") or ""))
            if t_abs_fb.is_file():
                t_cand = t_abs_fb
        if not t_cand.is_file():
            reasons.append(f"plan_fidelity_trace_missing: {trace_raw} no longer exists on disk")
        else:
            t_live_bytes = t_cand.read_bytes()
            if len(t_live_bytes.strip()) == 0:
                reasons.append(f"plan_fidelity_trace_empty: {trace_raw} is empty")
            else:
                t_live_sha = hashlib.sha256(t_live_bytes).hexdigest()
                if t_live_sha != expected_trace_sha:
                    reasons.append(
                        f"plan_fidelity_trace_modified: {trace_raw} SHA-256 changed after audit ({t_live_sha[:12]} != {expected_trace_sha[:12]}); re-run `record-fidelity-audit`"
                    )
    else:
        warnings.append(
            "trace_file_recommended: pass `--trace-file <raw_trace.jsonl>` on `record-fidelity-audit` to anchor anti-cheating to a spot-checked real raw input/output trace."
        )

    # Check web review satisfaction (explicit flag OR passing tier2_verdict on HEAD / code-equivalent audited HEAD)
    term = st.get("termination") or {}
    stop_verdicts = {str(v).lower() for v in (term.get("stop_on_verdicts") or [])}
    passing_verdicts = PRE_EXPERIMENT_PASSING_VERDICTS | stop_verdicts
    web_review_satisfied = bool(rec.get("web_reviewed"))
    if not web_review_satisfied and not code_changed_since_audit:
        for r in list(st.get("rounds") or []):
            if int(r.get("p0_count") or 0) > 0:
                continue
            r_sha = r.get("commit_sha")
            if str(r.get("tier2_verdict") or "").strip().lower() not in passing_verdicts:
                continue
            sha_equiv = _sha_matches(r_sha, head_sha) or (rec_sha and _sha_matches(r_sha, rec_sha))
            if not sha_equiv and is_valid_commit_sha(r_sha) and head_sha:
                r_mat, _, _ = _plan_fidelity_diff_assessment(_git_code_diff_stats(root, str(r_sha)))
                sha_equiv = not r_mat
            if sha_equiv:
                web_review_satisfied = True
                break

    if require_web_review and not web_review_satisfied:
        reasons.append(
            "missing_web_review_of_plan_fidelity_dossier: push code + dossier and submit to ChatGPT Web 6.3 Astra Pro, "
            "then record passing `--tier2-verdict` via `record-round` (or re-record with `--web-reviewed`) before scaling up or writing paper."
        )

    allowed = len(reasons) == 0
    return {
        "ok": allowed,
        "allowed": allowed,
        "enforced": enforced,
        "require_web_review": bool(require_web_review),
        "head_sha": head_sha,
        "dirty_code_lines": dirty_lines,
        "recorded_audit": rec,
        "web_review_satisfied": web_review_satisfied,
        "reasons": reasons,
        "warnings": warnings,
        "next_action": (
            f"CLEAR: Plan-Fidelity, Mechanism-Activation & Anti-Cheating Gate passed on HEAD {str(head_sha)[:9]}."
            if allowed
            else (
                "BLOCKED: resolve plan-fidelity / anti-cheating / mechanism-activation / web-review gaps, update dossier, "
                "commit cleanly, and re-run `record-fidelity-audit`."
            )
        ),
    }


def evaluate_scale_safety(
    root: Path,
    *,
    accounts: int = 1,
    cli_threads: int = 1,
    estimated_runs: int | None = None,
    per_run_disk_mb: float | None = None,
    min_free_gb: float = SCALE_SAFETY_MIN_FREE_GB,
    require_audit: bool = False,
    target_paths: list[str] | None = None,
) -> dict[str, Any]:
    """Pre-launch Scale-Safety Gate for large multi-account (>1) or multi-CLI-thread (>=2) tasks.

    Verifies:
      1. Live OS free disk space & projected footprint (`>= 15 GB` free, projected output `<= 50%` of free disk).
      2. Automated static scan across project Python code for code-efficiency, network-leak, and disk-abuse hotspots.
      3. When `accounts > 1` or `cli_threads >= 2` (or `require_audit=True`): fail-closed requirement that a
         HEAD-bound 3-way audit (`efficiency_ok`, `network_ok`, `disk_ok`) was recorded on a clean code tree via
         `loop_controller.py record-scale-audit`.
    """
    acct_n = max(1, int(accounts or 1))
    thr_n = max(1, int(cli_threads or 1))
    large_scale_cli = (acct_n > 1) or (thr_n >= 2)
    enforced = bool(require_audit or large_scale_cli)

    disk_health = _collect_disk_health(
        root,
        min_free_gb=min_free_gb,
        estimated_runs=estimated_runs,
        per_run_disk_mb=per_run_disk_mb,
    )
    risk_scan = _scan_scale_safety_risks(root, target_paths=target_paths)
    diff_stats = _git_code_diff_stats(root, None)
    head_sha = diff_stats["head_sha"]
    dirty_lines = int(diff_stats["dirty_code_lines"])

    st = load_state(root, "code")
    audit = st.get("scale_safety_audit") if isinstance(st, dict) else None
    audit_valid_for_head = False
    reasons: list[str] = []

    if enforced:
        if not disk_health["ok"]:
            reasons.extend(disk_health["reasons"])
        if dirty_lines > 0:
            reasons.append(
                f"dirty_code_tree_before_scale_launch: {dirty_lines} uncommitted code lines; "
                "commit audited code before launching multi-account / multi-CLI-thread run"
            )
        if not isinstance(audit, dict):
            reasons.append(
                f"missing_scale_safety_audit: launching with accounts={acct_n}, cli_threads={thr_n} "
                "requires inspecting (1) code efficiency, (2) network traffic leakage, and (3) disk space abuse, "
                "then recording via `loop_controller.py record-scale-audit <root> --accounts <A> --cli-threads <T> --efficiency-ok --network-ok --disk-ok`"
            )
        else:
            if not _sha_matches(audit.get("head_sha"), head_sha):
                reasons.append(
                    f"stale_scale_safety_audit: recorded audit was for {str(audit.get('head_sha') or 'none')[:9]}, "
                    f"not current HEAD {str(head_sha or 'none')[:9]}; re-verify efficiency, network leakage, and disk usage"
                )
            else:
                missing_dims = [
                    dim
                    for dim, key in (
                        ("code_efficiency", "efficiency_ok"),
                        ("network_traffic_leakage", "network_ok"),
                        ("disk_space_abuse", "disk_ok"),
                    )
                    if not bool(audit.get(key))
                ]
                if missing_dims:
                    reasons.append(
                        f"incomplete_scale_safety_audit: unchecked dimension(s) {missing_dims}; "
                        "all 3 checks (--efficiency-ok, --network-ok, --disk-ok) must pass before launch"
                    )
                else:
                    audit_valid_for_head = True

    allowed = len(reasons) == 0
    return {
        "ok": allowed,
        "allowed": allowed,
        "enforced": enforced,
        "large_scale_cli": large_scale_cli,
        "accounts": acct_n,
        "cli_threads": thr_n,
        "head_sha": head_sha,
        "dirty_code_lines": dirty_lines,
        "audit_valid_for_head": audit_valid_for_head,
        "recorded_audit": audit,
        "disk_health": disk_health,
        "static_risk_scan": risk_scan,
        "reasons": reasons,
        "next_action": (
            f"CLEAR: scale-safety tri-audit passed for accounts={acct_n}, cli_threads={thr_n} on HEAD {str(head_sha)[:9]}."
            if allowed
            else "BLOCKED: inspect code efficiency, network traffic leakage, and disk space abuse; fix findings, commit, and run `loop_controller.py record-scale-audit <root> --accounts <A> --cli-threads <T> --efficiency-ok --network-ok --disk-ok`."
        ),
    }


def evaluate_pre_experiment_gate(
    root: Path,
    *,
    experiment_tier: str = "pilot",
    base_commit: str | None = None,
    code_line_threshold: int = PRE_EXPERIMENT_CODE_LINE_THRESHOLD,
    accounts: int = 1,
    cli_threads: int = 1,
    estimated_runs: int | None = None,
    per_run_disk_mb: float | None = None,
    min_free_gb: float = SCALE_SAFETY_MIN_FREE_GB,
    require_plan_fidelity: bool = False,
) -> dict[str, Any]:
    """Programmatic anti-bypass gate blocking paid/large live experiments on unaudited builds.

    Enforces:
      1. Valid loop_controller-managed `workflow/loop_state_code.json` (rejects missing/hand-written stubs).
      2. Plan Review != Post-Build Code Review (checks audit verdicts recorded against current `HEAD`).
      3. Quantified anti-skip floor (`>= 300` changed code lines, or `>= 150` touching core/runner files):
         - `pilot`: requires clean code tree + at least ONE passing post-build audit (`tier1` Codex OR `tier2` Web Pro) on `HEAD`.
         - `confirmation` / `large_sweep`: requires clean code tree + BOTH passing post-build audits (`tier1` Codex AND `tier2` Web Pro) on frozen `HEAD`.
      4. Multi-Account / Multi-CLI-Thread Scale-Safety Tri-Audit (`accounts > 1` OR `cli_threads >= 2`):
         requires live free-disk safety AND HEAD-bound verification of code efficiency, network traffic leakage,
         and disk space abuse recorded via `record-scale-audit`.
    """
    tier = (experiment_tier or "pilot").strip().lower()
    if tier not in ("pilot", "confirmation", "large_sweep"):
        raise ValueError(f"Unsupported experiment_tier: {experiment_tier!r}")

    st = load_state(root, "code")
    valid_state = (
        isinstance(st, dict)
        and st.get("loop_type") == "code"
        and isinstance(st.get("rounds"), list)
        and isinstance(st.get("termination"), dict)
    )
    if not valid_state:
        return {
            "ok": False,
            "allowed": False,
            "experiment_tier": tier,
            "reasons": [
                "unconfigured_or_stub_loop_state: workflow/loop_state_code.json is missing or a hand-written stub; "
                "initialize with `loop_controller.py configure <root> --loop-type code` and record post-build audits."
            ],
            "next_action": "Run `loop_controller.py configure <root> --loop-type code`, run post-build external audit(s), and record via `record-round`.",
        }

    term = st.get("termination") or {}
    steps = st.get("steps") or {}
    stop_verdicts = {str(v).lower() for v in (term.get("stop_on_verdicts") or [])}
    passing_verdicts = PRE_EXPERIMENT_PASSING_VERDICTS | stop_verdicts
    rounds = list(st.get("rounds") or [])

    need_codex_enabled = bool((steps.get("codex_audit") or {}).get("enabled", True))
    need_web_enabled = bool((steps.get("web_audit") or {}).get("enabled", True))
    if tier != "pilot" and (st.get("codex_plan") or st.get("codex_reassess") or st.get("codex_reviews")):
        # A local-only policy disables automated calls. It is not an audit
        # of the build and cannot by itself authorize a frozen experiment.
        need_codex_enabled = need_web_enabled = True

    last_any_audited_sha: str | None = None
    last_dual_audited_sha: str | None = None
    for r in rounds:
        sha = r.get("commit_sha")
        if not is_valid_commit_sha(sha) or int(r.get("p0_count") or 0) > 0:
            continue
        t1 = str(r.get("tier1_verdict") or "").strip().lower() in passing_verdicts
        t2 = str(r.get("tier2_verdict") or "").strip().lower() in passing_verdicts
        if t1 or t2:
            last_any_audited_sha = str(sha)
        if (t1 or not need_codex_enabled) and (t2 or not need_web_enabled):
            last_dual_audited_sha = str(sha)

    ref_base = base_commit or (
        last_dual_audited_sha if tier in ("confirmation", "large_sweep") else last_any_audited_sha
    )
    diff_stats = _git_code_diff_stats(root, ref_base)
    head_sha = diff_stats["head_sha"]

    has_head_t1 = False
    has_head_t2 = False
    latest_head_p0 = 0
    for r in rounds:
        if not _sha_matches(r.get("commit_sha"), head_sha):
            continue
        p0_val = int(r.get("p0_count") or 0)
        latest_head_p0 = p0_val
        if p0_val > 0:
            continue
        if str(r.get("tier1_verdict") or "").strip().lower() in passing_verdicts:
            has_head_t1 = True
        if str(r.get("tier2_verdict") or "").strip().lower() in passing_verdicts:
            has_head_t2 = True

    reasons: list[str] = []
    if not head_sha:
        reasons.append("not_a_git_commit: cannot verify frozen HEAD commit before live experiment")
    if latest_head_p0 > 0:
        reasons.append(f"open_p0_on_head: latest audit on HEAD reported {latest_head_p0} unresolved P0 defect(s)")
    if tier != "pilot" and relay_reviews.unresolved(st):
        reasons.append("unresolved_web_review: reconcile outstanding reviews and verify corrections before sign-off")
    if diff_stats.get("unavailable"):
        reasons.append("unverified_code_diff: inspect missing Git history or unreadable code before launch")

    changed_lines = int(diff_stats["changed_code_lines"])
    dirty_lines = int(diff_stats["dirty_code_lines"])
    core_touched = bool(diff_stats["core_or_runner_touched"])
    exceeds_threshold = (
        changed_lines >= code_line_threshold
        or (core_touched and changed_lines >= PRE_EXPERIMENT_CORE_TOUCH_LINE_THRESHOLD)
    )

    if tier == "pilot":
        if exceeds_threshold:
            if dirty_lines > 0:
                reasons.append(
                    f"dirty_code_tree_before_pilot: {dirty_lines} uncommitted code lines; commit & audit before launching live pilot"
                )
            if not (has_head_t1 or has_head_t2):
                prior_note = (
                    f" (prior audit on {last_any_audited_sha[:9]} does NOT cover post-build HEAD {str(head_sha)[:9]}; Plan Review != Code Review)"
                    if last_any_audited_sha and head_sha and not _sha_matches(last_any_audited_sha, head_sha)
                    else ""
                )
                reasons.append(
                    f"post_build_audit_required_before_pilot: {changed_lines} unaudited code lines changed{prior_note}; "
                    "run at least Codex read-only audit or ChatGPT Web 6.3 Astra Pro review on HEAD and record via `loop_controller.py record-round`."
                )
    else:
        # confirmation / large_sweep: strict frozen dual-audit gate
        if dirty_lines > 0:
            reasons.append(
                f"uncommitted_code_changes_before_frozen_{tier}: {dirty_lines} dirty code lines; commit, push, and dual-audit frozen HEAD first"
            )
        already_dual_covered = (
            last_dual_audited_sha is not None
            and head_sha is not None
            and (_sha_matches(last_dual_audited_sha, head_sha) or changed_lines == 0)
            and dirty_lines == 0
        )
        if not already_dual_covered:
            if need_codex_enabled and not has_head_t1:
                reasons.append(
                    f"missing_post_build_codex_tier1_audit: frozen {tier} on HEAD {str(head_sha)[:9]} requires passing Codex read-only `tier1_verdict` "
                    f"({changed_lines} unaudited code lines since last dual-audited commit)"
                )
            if need_web_enabled and not has_head_t2:
                reasons.append(
                    f"missing_post_build_web_tier2_audit: frozen {tier} on HEAD {str(head_sha)[:9]} requires passing ChatGPT Web 6.3 Astra Pro `tier2_verdict` "
                    f"({changed_lines} unaudited code lines since last dual-audited commit)"
                )

    scale_safety = evaluate_scale_safety(
        root,
        accounts=accounts,
        cli_threads=cli_threads,
        estimated_runs=estimated_runs,
        per_run_disk_mb=per_run_disk_mb,
        min_free_gb=min_free_gb,
        require_audit=False,
    )
    if scale_safety["enforced"] and not scale_safety["allowed"]:
        for r_item in scale_safety["reasons"]:
            if r_item not in reasons:
                reasons.append(r_item)

    plan_fidelity_required = bool(require_plan_fidelity or term.get("require_plan_fidelity_audit"))
    plan_fidelity = evaluate_plan_fidelity_gate(
        root,
        require_web_review=(tier != "pilot"),
        require_baseline_beat=(tier in ("confirmation", "large_sweep")),
        require_audit=plan_fidelity_required,
    )
    if plan_fidelity["enforced"] and not plan_fidelity["allowed"]:
        for r_item in plan_fidelity["reasons"]:
            if r_item not in reasons:
                reasons.append(r_item)

    allowed = len(reasons) == 0
    return {
        "ok": allowed,
        "allowed": allowed,
        "experiment_tier": tier,
        "head_sha": head_sha,
        "last_any_audited_sha": last_any_audited_sha,
        "last_dual_audited_sha": last_dual_audited_sha,
        "has_head_tier1_audit": has_head_t1,
        "has_head_tier2_audit": has_head_t2,
        "diff_stats": diff_stats,
        "scale_safety": scale_safety,
        "plan_fidelity": plan_fidelity,
        "thresholds": {
            "code_line_threshold": code_line_threshold,
            "core_touch_line_threshold": PRE_EXPERIMENT_CORE_TOUCH_LINE_THRESHOLD,
            "min_free_gb": min_free_gb,
        },
        "reasons": reasons,
        "next_action": (
            f"CLEAR: proceed to launch {tier} experiment on frozen HEAD {str(head_sha)[:9]}."
            if allowed
            else (
                "BLOCKED: complete required post-build external audit(s), plan-fidelity/anti-cheating audit (when enforced), "
                "AND (for >1 account / >=2 CLI threads) the 3-way scale-safety audit on committed HEAD before launch."
            )
        ),
    }


def cmd_check_pre_experiment(args: argparse.Namespace) -> int:
    root = daemon.normalize_local_path(args.project_root)
    res = evaluate_pre_experiment_gate(
        root,
        experiment_tier=args.experiment_tier,
        base_commit=args.base_commit,
        code_line_threshold=args.threshold,
        accounts=args.accounts,
        cli_threads=args.cli_threads,
        estimated_runs=args.estimated_runs,
        per_run_disk_mb=args.per_run_disk_mb,
        min_free_gb=args.min_free_gb,
        require_plan_fidelity=bool(getattr(args, "require_plan_fidelity", False)),
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["allowed"] else 2


def cmd_check_plan_fidelity(args: argparse.Namespace) -> int:
    root = daemon.normalize_local_path(args.project_root)
    res = evaluate_plan_fidelity_gate(
        root,
        require_web_review=not bool(getattr(args, "before_web_review", False)),
        require_baseline_beat=not bool(getattr(args, "dev_only", False)),
        require_audit=True,
    )
    res["roadmap_provenance"] = inspect_roadmap_provenance(root)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["allowed"] else 2


def cmd_record_fidelity_audit(args: argparse.Namespace) -> int:
    root = daemon.normalize_local_path(args.project_root)
    res = record_plan_fidelity_audit(
        root,
        plan_compared_ok=bool(args.plan_compared_ok),
        no_cheating_ok=bool(args.no_cheating_ok),
        mechanism_active_ok=bool(args.mechanism_active_ok),
        baseline_beat_ok=bool(getattr(args, "baseline_beat_ok", False)),
        primary_metric=getattr(args, "primary_metric", "") or "",
        method_score=getattr(args, "method_score", None),
        best_baseline_score=getattr(args, "best_baseline_score", None),
        lower_is_better=bool(getattr(args, "lower_is_better", False)),
        baseline_arms=getattr(args, "baseline_arms", "") or "",
        baseline_waiver_reason=getattr(args, "baseline_waiver_reason", "") or "",
        dossier_file=args.dossier_file,
        trace_file=getattr(args, "trace_file", None),
        mechanism_activations=args.mechanism_activations,
        omissions_count=args.omissions_count,
        compromises_count=args.compromises_count,
        web_reviewed=bool(args.web_reviewed),
        notes=args.notes or "",
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["plan_fidelity_audit"]["all_passed"] else 2


def cmd_check_scale_safety(args: argparse.Namespace) -> int:
    root = daemon.normalize_local_path(args.project_root)
    res = evaluate_scale_safety(
        root,
        accounts=args.accounts,
        cli_threads=args.cli_threads,
        estimated_runs=args.estimated_runs,
        per_run_disk_mb=args.per_run_disk_mb,
        min_free_gb=args.min_free_gb,
        require_audit=bool(args.require_audit),
        target_paths=list(args.path or []) or None,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["allowed"] else 2


def cmd_record_scale_audit(args: argparse.Namespace) -> int:
    root = daemon.normalize_local_path(args.project_root)
    res = record_scale_safety_audit(
        root,
        accounts=args.accounts,
        cli_threads=args.cli_threads,
        efficiency_ok=bool(args.efficiency_ok),
        network_ok=bool(args.network_ok),
        disk_ok=bool(args.disk_ok),
        projected_disk_gb=args.projected_disk_gb,
        projected_net_mb=args.projected_net_mb,
        estimated_runs=args.estimated_runs,
        profile_file=args.profile_file,
        notes=args.notes or "",
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["scale_safety_audit"]["all_passed"] else 2


_AUDIT_P0_NUM_RE = re.compile(
    r"(?:^|[\s(—–\-,;|])(?:\*\*)?(?:p0_count|p0\s+count|p0)(?:\*\*)?\s*[:=]\s*(?:\*\*)?(\d+)(?:\*\*)?\b",
    re.IGNORECASE | re.MULTILINE,
)
_AUDIT_P0_ITEM_RE = re.compile(
    r"(?:^|\n)\s*(?:[-*]\s*\*\*\[[^\]]*\|\s*P0\s*\]\*\*|#{2,4}\s*(?:\[)?P0[-_:\s]\d+|\|\s*P0\s*\|\s*(?:OPEN|FAIL)\b)",
    re.IGNORECASE,
)
_MANUSCRIPT_P0_PLACEHOLDER_RE = re.compile(
    r"(?:<!--\s*DATA_NEEDED\s*:|%\s*\[VERIFY\]|\b(?:TODO|FIXME)\s*\(\s*P0\s*\))",
    re.IGNORECASE,
)
_MANUSCRIPT_SKIP_BASENAMES = {
    "paper_plan.md",
    "distribution_profile.md",
    "origin_genesis.md",
    "readme.md",
    "changelog.md",
}


def _extract_p0_count_from_audit_md(md_path: Path) -> int | None:
    """Extract declared P0 count from an audit/review Markdown report (preferring explicit numeric P0 = N)."""
    if not md_path.is_file():
        return None
    try:
        text = md_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    matches = list(_AUDIT_P0_NUM_RE.finditer(text))
    if matches:
        try:
            return int(matches[-1].group(1))
        except (TypeError, ValueError):
            pass
    item_hits = list(_AUDIT_P0_ITEM_RE.finditer(text))
    if item_hits:
        return len(item_hits)
    return None


def _scan_manuscript_p0_placeholders(
    root: Path,
    *,
    manuscript_paths: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Scan manuscript .tex/.md files for unresolved hard P0 placeholders (DATA_NEEDED, [VERIFY], TODO(P0))."""
    targets: list[Path] = []
    if manuscript_paths:
        for raw in manuscript_paths:
            p = Path(raw)
            if not p.is_absolute():
                p = root / p
            if p.is_file():
                targets.append(p)
            elif p.is_dir():
                for child in sorted(p.rglob("*")):
                    if child.is_file() and child.suffix.lower() in {".tex", ".md"}:
                        if child.name.lower() not in _MANUSCRIPT_SKIP_BASENAMES:
                            targets.append(child)
    else:
        for sub in ("paper", "manuscript"):
            d = root / sub
            if d.is_dir():
                for child in sorted(d.rglob("*")):
                    if child.is_file() and child.suffix.lower() in {".tex", ".md"}:
                        if "workflow" in child.parts or child.name.lower() in _MANUSCRIPT_SKIP_BASENAMES:
                            continue
                        targets.append(child)

    hits: list[dict[str, Any]] = []
    for fp in targets[:120]:
        try:
            lines = fp.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue
        rel = str(fp.relative_to(root)) if fp.is_relative_to(root) else str(fp)
        for idx, line in enumerate(lines, start=1):
            m = _MANUSCRIPT_P0_PLACEHOLDER_RE.search(line)
            if m:
                hits.append({
                    "file": rel,
                    "line": idx,
                    "marker": m.group(0),
                    "snippet": line.strip()[:140],
                })
                if len(hits) >= 30:
                    return hits
    return hits


def evaluate_three_referee_gate(
    root: Path,
    *,
    loop_type: str = "paper",
    manuscript_paths: list[str] | None = None,
    audit_files: list[str] | None = None,
) -> dict[str, Any]:
    """Fail-closed Zero-P0 Gate before launching 3-Referee Panel (三审) / Kill-Argument / Tier-2 final sign-off.

    Hard rule: NEVER run 3-referee / final panel review while ANY P0 defect remains unresolved (`P0 > 0`).
    Blocks if ANY of the following holds:
      1. `loop_state_<loop_type>.json` open_issues ledger contains any unresolved `P0` item.
      2. Most recent recorded round in `loop_state_<loop_type>.json` had `p0_count > 0`.
      3. Active batch audit report(s) (`02_codex_audit.md`, `02_truth_audit.md`, `02_citation_audit.md`, or explicit
         `audit_files`) declare `P0 > 0`.
      4. (Paper loop) Manuscript `.tex`/`.md` files still contain unresolved P0 placeholders (`<!-- DATA_NEEDED:`,
         `% [VERIFY]`, `TODO(P0)`, `FIXME(P0)`).
    """
    lt = "code" if (loop_type or "").strip().lower() == "code" else "paper"
    st = load_state(root, lt)

    open_p0_items: list[dict[str, Any]] = []
    latest_round_p0 = 0
    latest_round_num: int | None = None
    if isinstance(st, dict):
        for it in (st.get("open_issues") or []):
            if not isinstance(it, dict):
                continue
            sev = str(it.get("severity") or "P0").strip().upper()
            status = str(it.get("status") or "open").strip().lower()
            if sev == "P0" and status != "resolved":
                open_p0_items.append({
                    "id": it.get("id") or "P0",
                    "summary": str(it.get("summary") or "")[:180],
                })
        rounds = list(st.get("rounds") or [])
        if rounds:
            last_r = rounds[-1]
            latest_round_num = last_r.get("round")
            latest_round_p0 = int(last_r.get("p0_count") or 0)

    # Check active batch audit files + any explicitly supplied audit_files
    audit_candidates: list[Path] = []
    if isinstance(st, dict) and st.get("active_batch"):
        bdir = root / "workflow" / str(st["active_batch"])
        for name in ("02_codex_audit.md", "02_truth_audit.md", "02_citation_audit.md"):
            cand = bdir / name
            if cand.is_file():
                audit_candidates.append(cand)
    for raw_af in (audit_files or []):
        af = Path(raw_af)
        if not af.is_absolute():
            af = root / af
        if af.is_file() and af not in audit_candidates:
            audit_candidates.append(af)

    active_audit_p0_files: list[dict[str, Any]] = []
    for af in audit_candidates:
        cnt = _extract_p0_count_from_audit_md(af)
        if cnt is not None and cnt > 0:
            active_audit_p0_files.append({
                "file": str(af.relative_to(root)) if af.is_relative_to(root) else str(af),
                "p0_count": cnt,
            })

    manuscript_placeholders = (
        _scan_manuscript_p0_placeholders(root, manuscript_paths=manuscript_paths)
        if lt == "paper"
        else []
    )

    reasons: list[str] = []
    if open_p0_items:
        ids = ", ".join(str(x["id"]) for x in open_p0_items[:8])
        reasons.append(
            f"open_p0_in_ledger: {len(open_p0_items)} unresolved P0 issue(s) in loop_state_{lt}.json ({ids}); "
            "resolve and verify ALL P0s to P0=0 before launching 3-referee / Tier-2 review"
        )
    if latest_round_p0 > 0:
        reasons.append(
            f"latest_round_p0_unresolved: round {latest_round_num} recorded p0_count={latest_round_p0}; "
            "fix all P0s and record a verified P0=0 closure round before launching 3-referee / Tier-2 review"
        )
    if active_audit_p0_files:
        desc = ", ".join(f"{x['file']} (P0={x['p0_count']})" for x in active_audit_p0_files)
        reasons.append(
            f"active_audit_p0_unresolved: active audit report(s) show unresolved P0s ({desc}); "
            "fix all P0s before launching 3-referee / Tier-2 review"
        )
    if manuscript_placeholders:
        sample = ", ".join(f"{h['file']}:{h['line']} ({h['marker']})" for h in manuscript_placeholders[:5])
        reasons.append(
            f"manuscript_unresolved_p0_placeholders: {len(manuscript_placeholders)} unresolved P0 placeholder(s) "
            f"found ({sample}); fill/verify before launching 3-referee review"
        )

    allowed = len(reasons) == 0
    p0_esc = evaluate_p0_escalation(st) if isinstance(st, dict) and lt == "code" else None
    tier_l_budget = evaluate_tier_l_audit_budget(st) if isinstance(st, dict) and lt == "code" else None
    esc_stage = (p0_esc or {}).get("stage", "normal")
    tier_l_cap_hit = bool(
        lt == "code"
        and (
            esc_stage == "architectural_escalation"
            or bool((tier_l_budget or {}).get("cap_reached"))
        )
    )
    if allowed:
        recommended_fixer = None
    elif lt == "code":
        if tier_l_cap_hit:
            recommended_fixer = "architectural_escalation"
        elif _is_codex_primary_coder(st):
            recommended_fixer = "neon_harness_codex_astra_ultra"
        else:
            recommended_fixer = "codex_astra_ultra" if esc_stage == "codex_astra_ultra" else "carbon_swarm_then_astra_after_2"
    else:
        recommended_fixer = "neon_prose_direct_or_neon_harness_codex_astra_ultra_for_scripts"

    recommended_chatgpt_model = "6.3 Astra Pro"
    upgrade_notice = _legacy_chatgpt_model_upgrade_notice(st)

    clear_action = (
        f"CLEAR: all P0s resolved (P0=0) for {lt} loop; proceed immediately to launch 3-referee / Tier-2 review "
        f"(default ChatGPT Web model: '{recommended_chatgpt_model}' max)."
    )
    if upgrade_notice:
        clear_action += f" UPGRADE NOTICE: {upgrade_notice}"

    blocked_action = (
        "TIER_L_CAP_REACHED_ESCALATE_OR_TRIAGE: Tier-L audit cap / architectural_escalation tripped — "
        "STOP local Tier-L patching immediately! Either (1) downgrade synthetic disk-tamper / private-key / "
        "out-of-threat-model probes to P2 with written rationale so real P0=0, OR (2) escalate the remaining "
        "real architectural conflict directly to ChatGPT Web 6.3 Astra Pro (`--allow-p0-escalation`) or Human decision."
        if tier_l_cap_hit
        else (
            "FIX_P0_FIRST (先改好所有已知 P0 再送三审): resolve all open real-runtime P0s first "
            "(prose/LaTeX -> Neon direct; code/experiment/script P0s -> Neon Harness + Codex gpt-6.3-astra @ ultra [workspace-write], "
            "max 2 fix cycles / <= 3 Tier-L passes per milestone before escalation), "
            "re-verify to P0=0 (`check-three-referee` exit 0), then immediately launch 3-referee review."
        )
    )

    return {
        "ok": allowed,
        "allowed": allowed,
        "loop_type": lt,
        "open_p0_count": len(open_p0_items),
        "open_p0_items": open_p0_items,
        "latest_round": latest_round_num,
        "latest_round_p0": latest_round_p0,
        "active_audit_p0_files": active_audit_p0_files,
        "manuscript_p0_placeholders": manuscript_placeholders,
        "p0_escalation_stage": esc_stage,
        "tier_l_budget": tier_l_budget,
        "recommended_fixer": recommended_fixer,
        "recommended_chatgpt_web_model": recommended_chatgpt_model,
        "web_model_upgrade_notice": upgrade_notice,
        "reasons": reasons,
        "next_action": clear_action if allowed else blocked_action,
    }


def cmd_check_three_referee(args: argparse.Namespace) -> int:
    root = daemon.normalize_local_path(args.project_root)
    lt = _resolve_loop_type(root, args.loop_type)
    res = evaluate_three_referee_gate(
        root,
        loop_type=lt,
        manuscript_paths=list(args.manuscript or []) or None,
        audit_files=list(args.audit_file or []) or None,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["allowed"] else 2


_ROADMAP_UNFILLED_PLACEHOLDER_RE = re.compile(
    r"_\((?:Fill from|Core modules|Paths to|Record exact|Record GitHub/)[^)\n]*\)_",
    re.IGNORECASE,
)
_ORIGIN_SECTION_RE = re.compile(
    r"\b(?:origin(?:al)?\s+(?:conception|motivation|idea|spark|genesis|framing)|"
    r"genesis|evolution\s+(?:arc|history|from)|initial\s+(?:conception|motivation|spark))\b|"
    r"原始构想|研究起源|演进脉络",
    re.IGNORECASE,
)
_EXTERNAL_SOURCE_URL_CHECKS: tuple[tuple[str, re.Pattern[str], re.Pattern[str]], ...] = (
    (
        "bilibili",
        re.compile(r"\bbilibili\b", re.IGNORECASE),
        re.compile(r"https?://(?:www\.|space\.|m\.)?bilibili\.com/[^\s)\]>]+", re.IGNORECASE),
    ),
    (
        "youtube",
        re.compile(r"\byoutube\b", re.IGNORECASE),
        re.compile(r"https?://(?:www\.|m\.)?(?:youtube\.com|youtu\.be)/[^\s)\]>]+", re.IGNORECASE),
    ),
    (
        "kaggle",
        re.compile(r"\bkaggle\b", re.IGNORECASE),
        re.compile(r"https?://(?:www\.)?kaggle\.com/[^\s)\]>]+", re.IGNORECASE),
    ),
    (
        "zenodo",
        re.compile(r"\bzenodo\b", re.IGNORECASE),
        re.compile(r"https?://(?:www\.)?zenodo\.org/[^\s)\]>]+", re.IGNORECASE),
    ),
)


def inspect_roadmap_provenance(root: Path) -> dict[str, Any]:
    """Inspect workflow/ROADMAP.md for unfilled scaffold placeholders and missing source anchors."""
    roadmap_path = root / "workflow" / "ROADMAP.md"
    repo_ctx = daemon.detect_git_repo_context([root])
    origin_docs = workflow_init.discover_origin_docs(root)
    genesis_docs = [p for p in origin_docs if Path(p).name.lower() == "origin_genesis.md"]
    if not roadmap_path.is_file():
        return {
            "exists": False,
            "roadmap_path": str(roadmap_path),
            "unfilled_placeholders": [],
            "has_repo_url": False,
            "repo_context": repo_ctx,
            "discovered_origin_docs": origin_docs,
            "unlinked_genesis_docs": genesis_docs,
            "ok": False,
        }
    try:
        text = roadmap_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        text = ""
    placeholders = [m.group(0) for m in _ROADMAP_UNFILLED_PLACEHOLDER_RE.finditer(text)]
    has_repo_url = bool(daemon._PROMPT_REPO_URL_RE.search(text))
    text_lower = text.lower()
    unlinked_genesis = [
        p for p in genesis_docs
        if p.lower() not in text_lower and Path(p).name.lower() not in text_lower
    ]
    needs_repo = bool(repo_ctx and repo_ctx.get("repo_url")) and not has_repo_url
    return {
        "exists": True,
        "roadmap_path": str(roadmap_path),
        "unfilled_placeholders": placeholders,
        "has_repo_url": has_repo_url,
        "repo_context": repo_ctx,
        "discovered_origin_docs": origin_docs,
        "unlinked_genesis_docs": unlinked_genesis,
        "ok": (len(placeholders) == 0) and (not needs_repo) and (len(unlinked_genesis) == 0),
    }


def evaluate_web_package_preflight(
    root: Path,
    *,
    docs: list[str] | None = None,
    prompt_file: str | None = None,
    fresh_thread: bool = False,
    require_pushed: bool = False,
) -> dict[str, Any]:
    """Pre-send self-containment & provenance gate for plans/dossiers sent to ChatGPT/Gemini Web."""
    blocking: list[str] = []
    warnings: list[str] = []

    resolved_docs: list[Path] = []
    for raw in docs or []:
        p = daemon.normalize_local_path(raw)
        if not p.is_absolute():
            p = (root / p).resolve()
        if not p.is_file():
            blocking.append(f"missing_doc: file not found on disk: {p}")
            continue
        resolved_docs.append(p)
        if daemon._is_skipped_artifact_path(p):
            blocking.append(
                f"doc_in_scratch_artifact_dir: `{p}` lives under a skipped artifact directory (brain/.aris); "
                "save project plans inside the project Git repository (e.g. workflow/01_plan/ or reviews/) and commit/push"
            )

    prompt_text = ""
    if prompt_file:
        pf = daemon.normalize_local_path(prompt_file)
        if not pf.is_absolute():
            pf = (root / pf).resolve()
        if not pf.is_file():
            blocking.append(f"missing_prompt_file: prompt file not found on disk: {pf}")
        else:
            prompt_text = pf.read_text(encoding="utf-8", errors="ignore")

    doc_texts: list[tuple[Path, str]] = []
    for p in resolved_docs:
        if p.suffix.lower() in daemon._TEXT_ATTACHMENT_SUFFIXES:
            doc_texts.append((p, p.read_text(encoding="utf-8", errors="ignore")))

    combined = "\n\n".join([prompt_text, *(txt for _, txt in doc_texts)])
    repo_ctx = daemon.detect_git_repo_context([root])
    rm_prov = inspect_roadmap_provenance(root)

    # 1. Repository URL & push status
    has_repo_url = bool(daemon._PROMPT_REPO_URL_RE.search(combined))
    if repo_ctx and repo_ctx.get("repo_url"):
        if not has_repo_url:
            blocking.append(
                f"missing_repo_url_in_package: project Git remote is `{repo_ctx['repo_url']}` "
                f"(branch `{repo_ctx.get('branch')}`, commit `{repo_ctx.get('commit')}`), "
                "yet neither prompt nor attached doc(s) include any repository URL"
            )
        if repo_ctx.get("unpushed_hint"):
            msg = (
                f"unpushed_head: local HEAD (`{repo_ctx.get('branch')}@{repo_ctx.get('commit')}`) "
                "appears ahead of origin; push before sending so the web reviewer can inspect live commits"
            )
            if require_pushed:
                blocking.append(msg)
            else:
                warnings.append(msg)

    # 2. Unresolved template / P0 placeholders inside outgoing docs
    for p, txt in doc_texts:
        rm_hits = _ROADMAP_UNFILLED_PLACEHOLDER_RE.findall(txt)
        p0_hits = _MANUSCRIPT_P0_PLACEHOLDER_RE.findall(txt)
        if rm_hits or p0_hits:
            sample = ", ".join((rm_hits + p0_hits)[:4])
            blocking.append(f"unresolved_placeholders_in_doc: `{p.name}` contains template/P0 placeholders ({sample})")

    # 3. External source mentioned repeatedly without a verbatim URL
    for platform, mention_re, url_re in _EXTERNAL_SOURCE_URL_CHECKS:
        hits = mention_re.findall(combined)
        if hits and not url_re.search(combined):
            msg = (
                f"external_source_missing_url ({platform}): package mentions `{platform}` {len(hits)} time(s) "
                f"with ZERO verbatim `{platform}` URL — recover the exact URL from ROADMAP.md or transcript.jsonl"
            )
            if len(hits) >= 2:
                blocking.append(msg)
            else:
                warnings.append(msg)

    # 4. Fresh-thread original conception / ORIGIN_GENESIS.md check
    genesis_docs = [p for p in rm_prov.get("discovered_origin_docs") or [] if Path(p).name.lower() == "origin_genesis.md"]
    attached_names = {p.name.lower() for p in resolved_docs}
    has_origin_arc = ("origin_genesis.md" in attached_names) or bool(_ORIGIN_SECTION_RE.search(combined))
    if fresh_thread:
        if genesis_docs and not has_origin_arc:
            blocking.append(
                f"missing_origin_conception_arc: `{genesis_docs[0]}` exists on disk, yet this fresh-thread "
                "package neither attaches it nor includes an Original Conception & Evolution section"
            )
        elif not has_origin_arc:
            warnings.append(
                "no_origin_conception_section_detected: fresh-thread plans should include a brief Original Conception & Evolution Arc section"
            )

    if rm_prov.get("exists") and rm_prov.get("unfilled_placeholders"):
        warnings.append(
            f"roadmap_has_unfilled_placeholders: workflow/ROADMAP.md still has "
            f"{len(rm_prov['unfilled_placeholders'])} unfilled template placeholder(s)"
        )

    allowed = len(blocking) == 0
    return {
        "ok": allowed,
        "allowed": allowed,
        "fresh_thread": fresh_thread,
        "docs_checked": [str(p) for p in resolved_docs],
        "has_repo_url": has_repo_url,
        "repo_context": repo_ctx,
        "roadmap_provenance": rm_prov,
        "blocking_issues": blocking,
        "warnings": warnings,
    }


def cmd_check_web_package(args: argparse.Namespace) -> int:
    root = daemon.normalize_local_path(args.project_root)
    res = evaluate_web_package_preflight(
        root,
        docs=list(args.doc or []),
        prompt_file=args.prompt_file,
        fresh_thread=bool(args.fresh_thread),
        require_pushed=bool(args.require_pushed),
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["allowed"] else 2


def cmd_profile_summary(args: argparse.Namespace) -> int:
    """Format a Python cProfile .prof file into Top-N cumtime & tottime tables (stdlib pstats)."""
    prof_path = daemon.normalize_local_path(args.prof_file)
    if not prof_path.is_file():
        raise FileNotFoundError(f"cProfile file not found: {prof_path}")
    top_n = max(1, int(args.top))
    buf = io.StringIO()
    stats = pstats.Stats(str(prof_path), stream=buf)
    stats.strip_dirs()
    buf.write(f"=== cProfile Summary: {prof_path.name} (top {top_n} by cumtime) ===\n")
    stats.sort_stats("cumtime").print_stats(top_n)
    buf.write(f"\n=== cProfile Summary: {prof_path.name} (top {top_n} by tottime) ===\n")
    stats.sort_stats("tottime").print_stats(top_n)
    if args.callers:
        buf.write(f"\n=== Top {min(15, top_n)} Callers (cumtime) ===\n")
        stats.sort_stats("cumtime").print_callers(min(15, top_n))
    report = buf.getvalue()
    if args.out:
        out_path = daemon.normalize_local_path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        daemon.atomic_write_text(out_path, report)
    if args.json:
        print(
            json.dumps(
                {
                    "ok": True,
                    "prof_file": str(prof_path),
                    "out_file": str(daemon.normalize_local_path(args.out)) if args.out else None,
                    "total_calls": int(stats.total_calls),
                    "prim_calls": int(stats.prim_calls),
                    "total_tt_seconds": round(float(stats.total_tt), 4),
                    "top": top_n,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        sys.stdout.write(report)
    return 0


def _legacy_chatgpt_model_upgrade_notice(state: dict[str, Any] | None) -> str | None:
    """Warn existing projects whose saved workflow state still pins legacy ChatGPT '6 Pro'."""
    if not isinstance(state, dict):
        return None
    steps = state.get("steps") or {}
    for step_key in ("web_audit", "web_review", "kill_argument_web"):
        step = steps.get(step_key) or {}
        if not isinstance(step, dict):
            continue
        provider = str(step.get("provider") or "").lower()
        exp = str(step.get("expected_model") or "").strip()
        if (provider == "chatgpt_web" and exp and exp != daemon.CHATGPT_WEB_MODEL
                and daemon.normalize_chatgpt_web_model(exp) == daemon.CHATGPT_WEB_MODEL):
            alias = str(step.get("alias") or "<alias>")
            return (
                f"Legacy ChatGPT expected_model={exp!r} detected in {step_key} (alias={alias!r}). "
                f"Codex reviews require {daemon.CHATGPT_WEB_MODEL} (max). The relay will try the existing thread first. "
                f"If unavailable, roll over to a compatible profile with `relay_cli.py rollover {alias} --switch-profile`."
            )
    return None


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
                "p0_escalation": evaluate_p0_escalation(st_active) if st_active else None,
                "tier_l_budget": evaluate_tier_l_audit_budget(st_active) if st_active else None,
                "perf_detour": evaluate_perf_detour(st_active) if st_active else None,
                "recommended_chatgpt_web_model": "6.3 Astra Pro",
                "web_model_upgrade_notice": _legacy_chatgpt_model_upgrade_notice(st_active),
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
    sp.add_argument("--no-auto-push", action="store_true")
    sp.add_argument("--venue-tier", choices=["tier_s", "tier_a", "standard", "thesis_cn"])
    sp.add_argument("--manuscript-format", choices=["latex", "docx", "markdown"])
    sp.add_argument("--no-truth-audit", action="store_true", help="Disable Codex read-only truth audit in paper loop")
    sp.add_argument("--enable-kill-argument", action="store_true", help="Enable optional ChatGPT 6.3 Astra Pro Kill-Argument gate in paper loop")
    sp.add_argument("--kill-argument-alias", help="Web relay alias for ChatGPT 6.3 Astra Pro Kill-Argument gate in paper loop")
    sp.add_argument("--target-venue")
    sp.add_argument("--expert-anchor", action="append", help="1–2 top exemplar anchor papers/theses (Expert)")
    sp.add_argument("--offline-anchor", action="append", help="4–8 strongly-related distribution anchor papers (Offline Data)")
    sp.add_argument("--anchor", action="append")
    limits = sp.add_mutually_exclusive_group()
    limits.add_argument("--max-rounds", type=int)
    limits.add_argument("--continuous", action="store_true",
                        help="New ongoing assignment without a numerical round limit. Preserve resource and scope limits.")
    sp.add_argument("--min-rounds", type=int, help="Minimum rounds before completion gate can pass (default 1)")
    sp.add_argument("--remind-after-rounds", type=int, help="Pause after exceeding N continuous rounds (default 0, disabled)")
    sp.add_argument("--perf-detour-threshold-seconds", type=float, help="Local code test/op wall-clock threshold in seconds triggering temporary cProfile detour (default 1200 = 20 min; 0 disables)")
    sp.add_argument("--max-tier-l-audits", type=int, help="Hard cap on distinct-code-state Tier-L read-only audit waves per milestone/round (default 3)")
    sp.add_argument("--stop-verdict", action="append")
    sp.add_argument("--stop-when-zero-p1", action="store_true")
    sp.add_argument("--require-evidence", action="store_true", help="Require verified commit+evidence+tests+dual approval (default on for code loop)")
    sp.add_argument("--no-require-evidence", action="store_true", help="Explicitly disable strict evidence/dual-verdict completion gate")
    sp.add_argument("--require-plan-fidelity", action="store_true", help="Always enforce HEAD-bound Post-First-Green Plan-Fidelity, Mechanism-Activation & Anti-Cheating Gate on check-pre-experiment")
    sp.add_argument("--final-standard")
    sp.add_argument("--pause-each-round", action="store_true")
    sp.add_argument("--no-pause-on-fork", action="store_true")
    sp.add_argument("--initial-issue", action="append")
    sp.add_argument("--reset", action="store_true")
    sp.set_defaults(func=cmd_configure)

    for action in ("review-status", "review-queue", "review-submit", "review-resolve",
                   "review-disposition", "review-policy"):
        sp = sub.add_parser(action, help="Inspect or process the lane's durable Web review queue (mutations take JSON on stdin)")
        sp.add_argument("project_root")
        sp.add_argument("--loop-type", choices=["code", "paper"], required=True)
        sp.set_defaults(func=cmd_review)

    for name in ("research-status", "research-apply", "research-verify"):
        sp = sub.add_parser(name, help="Inspect, commit or verify the shared research decisions")
        sp.add_argument("project_root")
        sp.add_argument("--loop-type", choices=["code", "paper"], required=True)
        sp.set_defaults(func=cmd_research)

    sp = sub.add_parser("assess", help="Inspect live decision inputs without opening a round")
    sp.add_argument("project_root")
    sp.add_argument("--loop-type", choices=["code", "paper"], required=True)
    sp.set_defaults(func=cmd_assess)

    sp = sub.add_parser("plan-round", help="Bind a reviewed JSON decision on stdin to an open or new round")
    sp.add_argument("project_root")
    sp.add_argument("--loop-type", choices=["code", "paper"], required=True)
    sp.add_argument("--slug")
    sp.set_defaults(func=cmd_plan_round)

    sp = sub.add_parser("next-round", help="Open next loop batch and emit 00_round_prompt_injection.md")
    sp.add_argument("project_root")
    sp.add_argument("--loop-type", choices=["code", "paper"])
    sp.add_argument("--slug")
    sp.add_argument("--force", action="store_true")
    sp.add_argument("--fresh-quota", action="store_true")
    sp.add_argument("--dry-run-backup", action="store_true")
    sp.add_argument("--skip-codex-probe", action="store_true")
    sp.add_argument("--gemini-handoff", action="store_true", help="Explicitly return an active Codex campaign to Gemini")
    sp.set_defaults(func=cmd_next_round)

    sp = sub.add_parser("codex-route", help="Resolve optimal Codex account & guarded backup auto-redeem for Code Loop")
    sp.add_argument("project_root")
    sp.add_argument("--fresh", action="store_true")
    sp.add_argument("--dry-run-backup", action="store_true")
    sp.set_defaults(func=cmd_codex_route)

    sp = sub.add_parser("run-codex", help="Run Codex audit via optimal routed account (Code Loop or Paper Loop read-only truth audit)")
    sp.add_argument("project_root")
    sp.add_argument("--loop-type", choices=["code", "paper"], default="code")
    sp.add_argument("--prompt")
    sp.add_argument("--prompt-file")
    sp.add_argument("-o", "--out-md")
    sp.add_argument("--resume")
    sp.add_argument("--model")
    sp.add_argument("--effort")
    sp.add_argument("--sandbox", choices=["read-only", "workspace-write"])
    sp.add_argument("--fresh", action="store_true")
    sp.add_argument("--dry-run-backup", action="store_true")
    sp.add_argument("--timeout", type=float, default=None, help="Wall-clock timeout in seconds (0 disables; default 3600)")
    sp.add_argument("--startup-timeout", type=float, default=None, help="Max seconds with zero output at startup (0 disables; default 180)")
    sp.add_argument(
        "--role",
        choices=["auto", "tier-l", "scout", "fix"],
        default="auto",
        help="Execution role for Tier-L wave accounting: 'scout' exempts parallel read-only scouting from the 3-wave Tier-L cap (default auto)",
    )
    sp.add_argument(
        "--allow-tier-l-override",
        help="Explicit human-approved reason allowing a Tier-L read-only audit beyond max_tier_l_audits_per_milestone",
    )
    sp.set_defaults(func=cmd_run_codex)

    sp = sub.add_parser("run-cycle", help="Run one atomic Tier-1 Codex -> optional push -> Tier-2 Web Pro cycle for active batch")
    sp.add_argument("project_root")
    sp.add_argument("--loop-type", choices=["code", "paper"])
    sp.add_argument("--codex-prompt-file")
    sp.add_argument("--md-file", action="append")
    sp.add_argument("--web-alias")
    sp.add_argument("--web-prompt")
    sp.add_argument("--push", action="store_true")
    sp.add_argument("--skip-codex", action="store_true")
    sp.add_argument("--skip-web", action="store_true")
    sp.add_argument(
        "--allow-p0-escalation",
        action="store_true",
        help="Override Zero-P0 gate ONLY for Code Hub Stage-2 architectural_escalation after 2x Astra repair cap",
    )
    sp.set_defaults(func=cmd_run_cycle)

    sp = sub.add_parser("while-loop", help="True while-loop executor running full rounds until completed, paused, or budget_exhausted")
    sp.add_argument("project_root")
    sp.add_argument("--loop-type", choices=["code", "paper"])
    sp.add_argument("--slug-prefix")
    sp.add_argument("--work-cmd", required=True, help="Shell command executing one round and writing $LOOP_VERDICT_JSON")
    sp.add_argument("--fresh-quota", action="store_true")
    sp.add_argument("--dry-run-backup", action="store_true")
    sp.add_argument("--skip-codex-probe", action="store_true")
    sp.set_defaults(func=cmd_while_loop)

    sp = sub.add_parser("record-round", help="Record round verdict/convergence signals and evaluate termination gates")
    sp.add_argument("project_root")
    sp.add_argument("--loop-type", choices=["code", "paper"])
    sp.add_argument("--round", type=int)
    sp.add_argument("--verdict", required=True)
    sp.add_argument("--review-kind", choices=relay_reviews.KINDS, default="auto")
    sp.add_argument("--review-packet", action="store_true", help="After recording, submit scoped review JSON on stdin without waiting")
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
    sp.add_argument("--tier1-verdict", help="Tier-1 Codex reviewer verdict (required for strict Code Loop completion)")
    sp.add_argument("--tier2-verdict", help="Tier-2 Web reviewer verdict (required for strict Code Loop completion)")
    sp.add_argument(
        "--fixer",
        choices=["carbon", "codex_astra_ultra", "neon"],
        help="Optional fixer attribution for this round (speeds up Stage-2 Astra circuit breaker tracking)",
    )
    sp.add_argument("--local-test-seconds", type=float, help="Wall-clock seconds of basic local code test/op (EXCLUDING AI coding, Codex, Web review, or planned full confirmation sweeps)")
    sp.add_argument("--local-test-cmd", help="Optional slow local test/op command target recorded for cProfile detour hints")
    sp.add_argument("--perf-detour-applied", action="store_true", help="Record that this round executed the temporary cProfile -> analyze -> optimize detour")
    sp.add_argument("--perf-before-seconds", type=float, help="Pre-optimization local test wall-clock seconds (paired with --perf-detour-applied)")
    sp.add_argument("--perf-profile-file", help="Path to saved cProfile summary/report artifact")
    sp.add_argument("--perf-irreducible-reason", help="Explicit written rationale if cProfile proved remaining runtime >= threshold is irreducible")
    sp.add_argument("--summary")
    sp.set_defaults(func=cmd_record_round)

    sp = sub.add_parser("stop", help="Manually stop a loop and revoke workspace router authorization")
    sp.add_argument("project_root")
    sp.add_argument("--loop-type", choices=["code", "paper"])
    sp.add_argument("--reason", help="Reason for manual stop")
    sp.set_defaults(func=cmd_stop)

    sp = sub.add_parser("resume", help="Resume a paused loop after human acknowledgement (resets reminder counter)")
    sp.add_argument("project_root")
    sp.add_argument("--loop-type", choices=["code", "paper"])
    sp.add_argument("--note", help="Human guidance note logged on resume")
    sp.add_argument("--force", action="store_true")
    sp.set_defaults(func=cmd_resume)

    sp = sub.add_parser(
        "check-pre-experiment",
        help="Fail-closed anti-bypass gate verifying post-build external audit (and scale-safety tri-audit for >1 account / >=2 CLI threads)",
    )
    sp.add_argument("project_root")
    sp.add_argument(
        "--experiment-tier",
        choices=["pilot", "confirmation", "large_sweep"],
        default="pilot",
        help="Experiment tier: pilot (requires >=1 post-build audit when >=300 code lines changed) or confirmation/large_sweep (requires frozen HEAD + dual Codex+Web audit)",
    )
    sp.add_argument("--base-commit", help="Optional explicit base commit SHA for diff line counting")
    sp.add_argument("--threshold", type=int, default=PRE_EXPERIMENT_CODE_LINE_THRESHOLD, help="Changed code-line threshold requiring post-build audit (default 300)")
    sp.add_argument("--accounts", type=int, default=1, help="Number of accounts used by the upcoming run (>1 enforces 3-way scale-safety audit)")
    sp.add_argument("--cli-threads", type=int, default=1, help="Number of concurrent CLI threads used (>=2 enforces 3-way scale-safety audit)")
    sp.add_argument("--estimated-runs", type=int, help="Optional total run count for disk footprint projection")
    sp.add_argument("--per-run-disk-mb", type=float, help="Optional measured/estimated MB written per run")
    sp.add_argument("--min-free-gb", type=float, default=SCALE_SAFETY_MIN_FREE_GB, help="Minimum free disk floor in GB (default 15.0)")
    sp.add_argument("--require-plan-fidelity", action="store_true", help="Fail closed unless a HEAD-bound Plan-Fidelity, Mechanism-Activation & Anti-Cheating audit is recorded and verified")
    sp.set_defaults(func=cmd_check_pre_experiment)

    sp = sub.add_parser(
        "check-plan-fidelity",
        help="Fail-closed Post-First-Green / Pre-Scale-Up gate verifying Plan-vs-Implementation fidelity, zero cheating, non-zero core mechanism activation, full-baseline dominance on HEAD, tamper-checked dossier, and Web 6.3 Astra Pro review",
    )
    sp.add_argument("project_root")
    sp.add_argument("--before-web-review", action="store_true", help="Check items 1-3 + full-baseline dominance + dossier integrity right before sending to ChatGPT Web 6.3 Astra Pro (skip requiring web review yet)")
    sp.add_argument("--dev-only", action="store_true", help="Skip requiring full-baseline dominance (allowed ONLY for early dev pilots, NEVER before confirmation/large_sweep)")
    sp.set_defaults(func=cmd_check_plan_fidelity)

    sp = sub.add_parser(
        "record-fidelity-audit",
        help="Record HEAD-bound Post-First-Green Plan-Fidelity, Anti-Cheating & Full-Baseline Dominance attestation with tamper-checked dossier SHA-256",
    )
    sp.add_argument("project_root")
    sp.add_argument("--plan-compared-ok", action="store_true", help="Confirmed itemized Plan-vs-Implementation audit (EXACT / MODIFIED_OR_COMPROMISED / DROPPED_OR_DEFERRED) completed")
    sp.add_argument("--no-cheating-ok", action="store_true", help="Confirmed zero prompt answer formulas/spoilers, zero Track-2 structural isomorphism shortcuts, and zero eval leakage")
    sp.add_argument("--mechanism-active-ok", action="store_true", help="Confirmed claimed core mechanism(s) fired non-trivially and contributed causally")
    sp.add_argument("--mechanism-activations", type=int, help="Measured activation count of core mechanism(s); values <= 0 fail closed")
    sp.add_argument("--baseline-beat-ok", action="store_true", help="Confirmed full baseline matrix (prior-version/parent, simple control, random floor, strong control) was run on SAME frozen HEAD dev split and beaten on primary metric")
    sp.add_argument("--primary-metric", help="Name of primary headline metric compared across all baseline arms (e.g. G_tau, Pass@1)")
    sp.add_argument("--method-score", type=float, help="Measured dev score of the proposed method on HEAD")
    sp.add_argument("--best-baseline-score", type=float, help="Best dev score among ALL required baseline arms on the same frozen HEAD; if method does not beat this, fails closed unless --baseline-waiver-reason is set")
    sp.add_argument("--lower-is-better", action="store_true", help="Set when lower values of --primary-metric are better (e.g. loss, cost, latency, error)")
    sp.add_argument("--baseline-arms", help="Comma-separated list of ALL baseline arms actually evaluated on HEAD (e.g. 'flat_base,horizontal_only,vertical_only,flat_strong,random_legal'; requires >=2 arms)")
    sp.add_argument("--baseline-waiver-reason", help="Explicit user-approved rationale ONLY for Pareto multi-metric trade-off or honest negative/boundary studies where scalar primary gain is not expected")
    sp.add_argument("--dossier-file", required=True, help="Path to non-empty Plan-Fidelity & Deviation Dossier markdown (e.g. 05_plan_fidelity_and_integrity_audit.md)")
    sp.add_argument("--trace-file", help="Optional path to a non-empty spot-checked raw LLM input/output trace file (SHA-256 tamper-checked)")
    sp.add_argument("--omissions-count", type=int, default=0, help="Number of planned items dropped/deferred and explicitly documented in dossier")
    sp.add_argument("--compromises-count", type=int, default=0, help="Number of planned items modified/compromised and explicitly documented in dossier")
    sp.add_argument("--web-reviewed", action="store_true", help="Mark that ChatGPT Web 6.3 Astra Pro has reviewed this dossier + pushed HEAD")
    sp.add_argument("--notes", help="Concise summary of fidelity findings, compromises, and mechanism activation telemetry")
    sp.set_defaults(func=cmd_record_fidelity_audit)

    sp = sub.add_parser(
        "check-scale-safety",
        help="Inspect live free disk, scan code for efficiency/network-leak/disk-abuse hotspots, and verify HEAD-bound scale-safety audit",
    )
    sp.add_argument("project_root")
    sp.add_argument("--accounts", type=int, default=2, help="Number of accounts used (default 2)")
    sp.add_argument("--cli-threads", type=int, default=2, help="Number of concurrent CLI threads (default 2)")
    sp.add_argument("--estimated-runs", type=int, help="Optional total run count for disk footprint projection")
    sp.add_argument("--per-run-disk-mb", type=float, help="Optional measured/estimated MB written per run")
    sp.add_argument("--min-free-gb", type=float, default=SCALE_SAFETY_MIN_FREE_GB, help="Minimum free disk floor in GB (default 15.0)")
    sp.add_argument("--require-audit", action="store_true", help="Force fail-closed check even when accounts=1 & cli-threads=1")
    sp.add_argument("--path", action="append", help="Optional specific file or directory path(s) to scan")
    sp.set_defaults(func=cmd_check_scale_safety)

    sp = sub.add_parser(
        "record-scale-audit",
        help="Record HEAD-bound verification of code efficiency, network leakage, and disk space safety before launching a multi-account / multi-CLI-thread task",
    )
    sp.add_argument("project_root")
    sp.add_argument("--accounts", type=int, default=2)
    sp.add_argument("--cli-threads", type=int, default=2)
    sp.add_argument("--efficiency-ok", action="store_true", help="Confirmed code efficiency / hot-loop / resume-cache audit passed")
    sp.add_argument("--network-ok", action="store_true", help="Confirmed network/proxy traffic leakage audit passed (bounded prompts, no binary bloat, timeouts & retry caps)")
    sp.add_argument("--disk-ok", action="store_true", help="Confirmed disk space & log/checkpoint footprint audit passed")
    sp.add_argument("--projected-disk-gb", type=float, help="Estimated total disk output in GB")
    sp.add_argument("--projected-net-mb", type=float, help="Estimated total network/proxy traffic in MB")
    sp.add_argument("--estimated-runs", type=int, help="Planned number of runs")
    sp.add_argument("--profile-file", help="Optional path to cProfile summary file")
    sp.add_argument("--notes", help="Concise summary of verified checks and mitigations")
    sp.set_defaults(func=cmd_record_scale_audit)

    sp = sub.add_parser(
        "check-three-referee",
        help="Fail-closed Zero-P0 gate: blocks 3-referee panel (三审) / Kill-Argument / Tier-2 review until ALL P0s are resolved to P0=0",
    )
    sp.add_argument("project_root")
    sp.add_argument("--loop-type", choices=["code", "paper"], default="paper")
    sp.add_argument("--manuscript", action="append", help="Optional manuscript .tex/.md file or directory to scan for unresolved P0 placeholders")
    sp.add_argument("--audit-file", action="append", help="Optional extra audit .md report path(s) to verify P0=0")
    sp.set_defaults(func=cmd_check_three_referee)

    sp = sub.add_parser(
        "check-web-package",
        help="Pre-send provenance & self-containment gate for web review plans/dossiers (repo URL, push status, brain/ scratch guard, origin arc, bare external platform mentions)",
    )
    sp.add_argument("project_root")
    sp.add_argument("--doc", action="append", help="Absolute or repo-relative path to outgoing .md plan/dossier (repeatable)")
    sp.add_argument("--prompt-file", help="Optional path to outgoing web prompt file")
    sp.add_argument("--fresh-thread", action="store_true", help="Enforce fresh zero-memory thread checks (origin conception / ORIGIN_GENESIS.md coverage)")
    sp.add_argument("--require-pushed", action="store_true", help="Treat unpushed local HEAD as a blocking error instead of a warning")
    sp.set_defaults(func=cmd_check_web_package)

    sp = sub.add_parser("profile-summary", help="Summarize a Python cProfile .prof file into Top-N cumtime & tottime hotspot tables")
    sp.add_argument("prof_file", help="Path to .prof file generated by python3 -m cProfile -o ...")
    sp.add_argument("--top", type=int, default=30, help="Number of top functions to display per sort key (default 30)")
    sp.add_argument("--callers", action="store_true", help="Also include caller breakdown for top cumtime functions")
    sp.add_argument("-o", "--out", help="Optional output file path to save the formatted hotspot report")
    sp.add_argument("--json", action="store_true", help="Print compact JSON stats to stdout instead of full table")
    sp.set_defaults(func=cmd_profile_summary)

    sp = sub.add_parser("status", help="Show code & paper loop configurations, round counts, and open issues")
    sp.add_argument("project_root")
    sp.add_argument("--loop-type", choices=["code", "paper"])
    sp.set_defaults(func=cmd_status)

    args = p.parse_args(argv)
    # Only the process entry point gets its owner from the environment. Library
    # callers (including Gemini integrations) identify Codex via the ledger or an explicit kind.
    args.codex_client = argv is None and client_lib.is_codex_client()
    try:
        return args.func(args)
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
