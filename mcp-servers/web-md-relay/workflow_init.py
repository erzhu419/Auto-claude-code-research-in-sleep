#!/usr/bin/env python3
"""Unified per-project research workflow directory initializer and batch manager.

Creates a consistent, self-documenting archive layout inside any project root:
  <project_root>/workflow/
    ├── PROJECT_STATE.md
    ├── relay_config.json
    ├── 01_brainstorm/   (batch_NNN_<slug>/)
    ├── 02_plan/         (batch_NNN_<slug>/)
    ├── 03_diagnosis/    (batch_NNN_<slug>/)
    ├── 04_revise/       (batch_NNN_<slug>/)
    └── 05_handoff/      (handoff_<date>_<slug>.md)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import daemon  # noqa: E402

STAGE_MAP = {
    "brainstorm": "01_brainstorm",
    "01_brainstorm": "01_brainstorm",
    "plan": "02_plan",
    "02_plan": "02_plan",
    "diagnosis": "03_diagnosis",
    "audit": "03_diagnosis",
    "03_diagnosis": "03_diagnosis",
    "revise": "04_revise",
    "review": "04_revise",
    "paper": "04_revise",
    "04_revise": "04_revise",
    "handoff": "05_handoff",
    "rollover": "05_handoff",
    "05_handoff": "05_handoff",
}

STAGE_FILES = {
    "01_brainstorm": {
        "input_md": "01_context.md",
        "codex_md": "02_codex_check.md",
        "web_reply_md": "03_web_reply.md",
        "decision_md": "04_synthesis.md",
    },
    "02_plan": {
        "input_md": "01_plan_draft.md",
        "codex_md": "02_codex_check.md",
        "web_reply_md": "03_web_audit.md",
        "decision_md": "04_plan_final.md",
    },
    "03_diagnosis": {
        "input_md": "01_handoff.md",
        "codex_md": "02_codex_audit.md",
        "web_reply_md": "03_web_diagnosis.md",
        "decision_md": "04_triage_decision.md",
    },
    "04_revise": {
        "input_md": "01_manuscript_handoff.md",
        "codex_md": "02_codex_verify.md",
        "web_reply_md": "03_web_review.md",
        "decision_md": "04_revision_log.md",
    },
    "05_handoff": {
        "input_md": "01_rollover_brief.md",
        "codex_md": "02_codex_state.md",
        "web_reply_md": "03_web_ack.md",
        "decision_md": "04_next_steps.md",
    },
}

DEFAULT_MODEL_ROUTING = {
    "antigravity": {
        "harness_and_triage": "Neon",
        "code_and_experiments": "Neon Harness + Codex gpt-6.3-astra (ultra)",
        "analysis_writing_push": "Neon",
    },
    "codex_audit": {
        "purpose": "code_project_data_verification",
        "model": "gpt-6.3-astra",
        "deep_effort": "ultra",
        "quick_effort": "xhigh",
    },
    "web_reviewers": {
        "diagnosis_and_strategy": {"provider": "chatgpt_web", "expected_model": daemon.CHATGPT_WEB_MODEL, "effort": "max"},
        "paper_review": {"provider": "gemini_web", "expected_model": None},
    },
}


def sanitize_slug(raw: str) -> str:
    s = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff_-]+", "_", (raw or "").strip())
    s = re.sub(r"_+", "_", s).strip("_")
    return s[:48] or "round"


_ORIGIN_SCAN_SKIP_DIRS = {
    ".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache",
    ".worktrees", "workflow", "results", "runs", "outputs", "logs", "checkpoints",
    "dist", "build", ".mypy_cache", ".ruff_cache",
}


def discover_origin_docs(root: Path, *, max_depth: int = 4, limit: int = 12) -> list[str]:
    """Bounded, fast scan for project origin/genesis/initial-thought docs under root."""
    if not root.is_dir():
        return []
    genesis_hits: list[str] = []
    other_hits: list[str] = []
    root_str = str(root)
    base_depth = root_str.rstrip("/\\").count(os.sep)
    try:
        for dirpath, dirnames, filenames in os.walk(root):
            cur_depth = dirpath.rstrip("/\\").count(os.sep) - base_depth
            dirnames[:] = sorted(
                d for d in dirnames
                if d not in _ORIGIN_SCAN_SKIP_DIRS and not d.startswith(".")
            )
            if cur_depth >= max_depth:
                dirnames[:] = []
            rel_dir = Path(dirpath).relative_to(root)
            rel_dir_parts = [part.lower() for part in rel_dir.parts]
            in_origin_dir = bool(rel_dir_parts) and rel_dir_parts[0] in {"initial thought", "initial_thought", "md", "markdown"}
            for fname in sorted(filenames):
                fl = fname.lower()
                if not fl.endswith((".md", ".txt")):
                    continue
                rel_posix = (rel_dir / fname).as_posix() if rel_dir != Path(".") else fname
                if fl == "origin_genesis.md":
                    genesis_hits.append(rel_posix)
                elif in_origin_dir:
                    other_hits.append(rel_posix)
                elif cur_depth == 0 and (
                    fl in {"gemini.md", "claude.md"}
                    or "plan" in fl
                    or "roadmap" in fl
                    or "brainstorm" in fl
                ):
                    other_hits.append(rel_posix)
    except OSError:
        return []
    seen: set[str] = set()
    ordered: list[str] = []
    for p in [*genesis_hits, *other_hits]:
        if p not in seen:
            seen.add(p)
            ordered.append(p)
        if len(ordered) >= limit:
            break
    return ordered


def lookup_codex_project(wsl_root: Path) -> dict[str, Any] | None:
    db = Path.home() / ".codex" / "state_5.sqlite"
    if not db.is_file():
        return None
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        row = con.execute(
            "SELECT p.id, p.name, r.path FROM projects p "
            "JOIN project_roots r ON p.id = r.project_id "
            "WHERE r.path = ? LIMIT 1",
            (str(wsl_root),),
        ).fetchone()
        con.close()
        if row:
            return {"codex_project_id": row[0], "codex_project_title": row[1], "root_path": row[2]}
    except Exception:
        pass
    return None


def load_cfg(wf_dir: Path) -> dict[str, Any]:
    p = wf_dir / "relay_config.json"
    if p.is_file():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
        except (OSError, ValueError):
            pass
    return {}


def save_cfg(wf_dir: Path, cfg: dict[str, Any]) -> Path:
    p = wf_dir / "relay_config.json"
    daemon.atomic_write_text(p, json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")
    return p


def _set_web_reviewer(routing: dict[str, Any], model: str | None, *, explicit: bool) -> str:
    reviewer = routing.setdefault("web_reviewers", {}).setdefault("diagnosis_and_strategy", {})
    reviewer.setdefault("provider", "chatgpt_web")
    expected = daemon.normalize_chatgpt_web_model(model or reviewer.get("expected_model"), explicit=explicit)
    reviewer["expected_model"] = expected
    if expected == daemon.CHATGPT_WEB_MODEL:
        reviewer["effort"] = "max"
    return expected


def cmd_init(args: argparse.Namespace) -> int:
    root = daemon.normalize_local_path(args.project_root)
    if not root.is_dir():
        raise FileNotFoundError(f"project root does not exist: {root}")
    wf = root / "workflow"
    wf.mkdir(parents=True, exist_ok=True)
    for stage_dir in sorted(set(STAGE_MAP.values())):
        (wf / stage_dir).mkdir(parents=True, exist_ok=True)

    codex_proj = lookup_codex_project(root)
    cfg = load_cfg(wf)
    codex_model = args.codex_model or cfg.get("codex_model") or "gpt-6.3-astra"
    codex_effort = args.codex_effort or cfg.get("codex_effort") or "ultra"
    web_alias = args.web_alias or cfg.get("web_alias")
    paper_alias = args.paper_alias or (cfg.get("web_aliases") or {}).get("revise_paper")

    routing = json.loads(json.dumps(DEFAULT_MODEL_ROUTING))
    if isinstance(cfg.get("model_routing"), dict):
        for k, v in cfg["model_routing"].items():
            if isinstance(v, dict) and isinstance(routing.get(k), dict):
                routing[k].update(v)
            else:
                routing[k] = v
    routing["codex_audit"]["model"] = codex_model
    routing["codex_audit"]["deep_effort"] = codex_effort
    expected_web_model = _set_web_reviewer(
        routing, args.web_model or cfg.get("web_expected_model"), explicit=bool(args.web_model)
    )

    web_aliases = dict(cfg.get("web_aliases") or {})
    if web_alias:
        web_aliases.setdefault("default", web_alias)
        web_aliases["diagnosis"] = web_alias
        web_aliases.setdefault("plan", web_alias)
        web_aliases.setdefault("brainstorm", web_alias)
    if paper_alias:
        web_aliases["revise_paper"] = paper_alias

    cfg.update(
        {
            "project_name": root.name,
            "wsl_project_root": str(root),
            "codex_model": codex_model,
            "codex_effort": codex_effort,
            "codex_project": codex_proj or cfg.get("codex_project"),
            "web_expected_model": expected_web_model,
            "web_aliases": web_aliases,
            "model_routing": routing,
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }
    )
    if web_alias:
        cfg["web_alias"] = web_alias
    if args.web_url:
        cfg["web_url"] = args.web_url
    cfg_path = save_cfg(wf, cfg)

    state_md = wf / "PROJECT_STATE.md"
    if not state_md.exists():
        state_md.write_text(
            f"# {root.name} — Research Workflow State\n\n"
            f"- **WSL Project Root**: `{root}`\n"
            f"- **Codex Project Alignment**: `{(codex_proj or {}).get('codex_project_title') or root.name}` (`cwd` strictly bound to `{root}`)\n"
            f"- **Web Pro Alias (Diagnosis / Strategy)**: `{web_alias or '(unbound)'}` (expected model: `{expected_web_model}`)\n"
            f"- **Web Paper Review Alias (Gemini Web)**: `{paper_alias or '(unbound)'}`\n"
            f"- **Current Stage**: `01_brainstorm`\n"
            f"- **Latest Batch**: `(none yet)`\n\n"
            f"## Model Routing Policy\n"
            f"- **Code & Experiments (Neon Harness + Codex CLI)**: `Neon` harness -> `Codex {codex_model}` (`{codex_effort}`, `workspace-write`)\n"
            f"- **Analysis / Paper Writing / Push / Triage / Rollover Brief (Antigravity)**: `Neon`\n"
            f"- **Code / Project / Data Audit (Tier-1)**: `Codex MCP` (`{codex_model}`, effort `{codex_effort}`, same WSL `cwd`)\n"
            f"- **Milestone Diagnosis (Tier-2)**: `ChatGPT Web Pro` (`{web_alias or 'alias'}`)\n"
            f"- **Paper Review (Independent Reviewer)**: `Gemini Web` (`{paper_alias or 'alias'}`)\n\n"
            f"## Thread Rollover History\n"
            f"- _(No web thread rollovers yet.)_\n",
            encoding="utf-8",
        )

    roadmap_md = wf / "ROADMAP.md"
    if not roadmap_md.exists():
        repo_ctx = daemon.detect_git_repo_context([root])
        if repo_ctx and repo_ctx.get("repo_url"):
            repo_anchor = f"`{repo_ctx['repo_url']}` (branch `{repo_ctx.get('branch') or 'main'}`)"
        else:
            repo_anchor = "_(Record GitHub/GitLab URL & active branch once remote is configured)_"
        origin_docs = discover_origin_docs(root)
        if origin_docs:
            origin_anchor = ", ".join(f"`{p}`" for p in origin_docs[:8])
        else:
            origin_anchor = "_(Paths to ORIGIN_GENESIS.md / initial brainstorm / early design docs)_"
        roadmap_md.write_text(
            f"# {root.name} — North-Star Research Roadmap & Architecture Anchor\n\n"
            f"> **Purpose**: Every code/paper loop round cross-checks progress against this living blueprint\n"
            f"> to prevent drift into local micro-fixes, shortcutting, or chasing an outdated architecture.\n"
            f"> Keep Section 1's verbatim source anchors populated so long-chat context compaction NEVER drops\n"
            f"> the repo URL, original user conception, external data/video links, or key prior-work contrasts.\n"
            f"> When empirical evidence reveals that an early idea was too vague or flawed, explicitly\n"
            f"> record a `ROADMAP_UPDATE` below instead of silently drifting.\n"
            f"> For a registered continuing project, treat stage completion as a checkpoint. "
            f"Reassess the original research objective and the remaining shared budget. "
            f"Continue with the next authorized question until the full objective or a genuine stop condition is reached.\n\n"
            f"## 1. Original Research Thesis, Origin Provenance & Source Anchors\n"
            f"- **Repository & Active Branch**: {repo_anchor}\n"
            f"- **Core Claim / Hypothesis**: _(Fill from initial thought / preregistration / initial web chat)_\n"
            f"- **Primary Architecture & Mechanisms**: _(Core modules and why each is hypothesized to matter)_\n"
            f"- **Original Conception & Genesis Docs**: {origin_anchor}\n"
            f"- **External Data / Video / Benchmark URLs (Verbatim)**: _(Record exact verbatim URLs for every external dataset, video channel, simulator, or benchmark so context compaction never drops them)_\n"
            f"- **Key Prior-Work / Baseline Anchors (URL + Contrast)**: _(Record exact arXiv/GitHub URL + 1-2 line concrete mechanism/limitation contrast for every named competitor/baseline — zero bare name-drops)_\n\n"
            f"## 2. Code-Stage Completion Standard (Dual-Model Convergence Gate)\n"
            f"Code stage is complete ONLY when ALL of the following hold:\n"
            f"1. Experimental results have converged and main-contribution ablations hold cleanly (zero cheating/leakage/shortcuts, `P0 = 0`, all previous issues resolved).\n"
            f"2. **Neither Antigravity (Gemini) nor GPT (Codex / Web Pro) proposes any new high-leverage next direction or required experiment.**\n"
            f"3. **Zero active ping-pong disagreement between Gemini and GPT** (no revert-and-reapply oscillation).\n"
            f"4. Verified state meets the final code-stage target in this Roadmap.\n\n"
            f"## 3. Paper-Stage Completion Standard (Dual-Model Convergence Gate)\n"
            f"Paper stage is complete ONLY when ALL of the following hold:\n"
            f"1. Zero blocking flaws (`P0 = 0`), claims/tables/figures/symbols/references verified, human academic tone restored.\n"
            f"2. **Neither Antigravity (Neon) nor Gemini Web (Neon Max) proposes any new substantive revision direction.**\n"
            f"3. **Zero active ping-pong disagreement** between author model and Gemini reviewer.\n"
            f"4. Manuscript meets target venue / thesis defense standard.\n\n"
            f"## 4. Architecture Evolution Log (`v1 -> ...`)\n"
            f"- `v1 ({time.strftime('%Y-%m-%d')})`: Initial roadmap scaffold created.\n",
            encoding="utf-8",
        )

    print(
        json.dumps(
            {
                "ok": True,
                "workflow_dir": str(wf),
                "config_path": str(cfg_path),
                "state_md": str(state_md),
                "roadmap_md": str(roadmap_md),
                "config": cfg,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_new_batch(args: argparse.Namespace) -> int:
    root = daemon.normalize_local_path(args.project_root)
    wf = root / "workflow"
    stage = STAGE_MAP.get(args.stage.lower())
    if not stage:
        raise ValueError(f"unknown stage {args.stage!r}; expected one of: brainstorm, plan, diagnosis, revise, handoff")
    stage_dir = wf / stage
    stage_dir.mkdir(parents=True, exist_ok=True)

    # Auto-increment batch_NNN
    max_num = 0
    for child in stage_dir.iterdir():
        if child.is_dir():
            m = re.match(r"^batch_(\d+)", child.name)
            if m:
                max_num = max(max_num, int(m.group(1)))
    next_num = max_num + 1
    slug = sanitize_slug(args.slug)
    batch_name = f"batch_{next_num:03d}_{slug}"
    batch_dir = stage_dir / batch_name
    att_dir = batch_dir / "attachments"
    att_dir.mkdir(parents=True, exist_ok=True)

    names = STAGE_FILES[stage]
    paths = {k: str(batch_dir / fname) for k, fname in names.items()}
    paths["batch_dir"] = str(batch_dir)
    paths["attachments_dir"] = str(att_dir)

    cfg = load_cfg(wf)
    cfg["last_stage"] = stage
    cfg["last_batch"] = f"{stage}/{batch_name}"
    cfg["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    save_cfg(wf, cfg)

    print(
        json.dumps(
            {
                "ok": True,
                "project_root": str(root),
                "stage": stage,
                "batch_name": batch_name,
                "paths": paths,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_record_thread(args: argparse.Namespace) -> int:
    root = daemon.normalize_local_path(args.project_root)
    wf = root / "workflow"
    wf.mkdir(parents=True, exist_ok=True)
    cfg = load_cfg(wf)
    cfg.setdefault("project_name", root.name)
    cfg["wsl_project_root"] = str(root)
    if args.codex_thread:
        cfg["codex_thread_id"] = args.codex_thread
        history = cfg.get("codex_thread_history") or []
        if args.codex_thread not in history:
            history.append(args.codex_thread)
        cfg["codex_thread_history"] = history
    if args.web_alias:
        cfg["web_alias"] = args.web_alias
        aliases = dict(cfg.get("web_aliases") or {})
        aliases["default"] = args.web_alias
        aliases["diagnosis"] = args.web_alias
        cfg["web_aliases"] = aliases
    if args.paper_alias:
        aliases = dict(cfg.get("web_aliases") or {})
        aliases["revise_paper"] = args.paper_alias
        cfg["web_aliases"] = aliases
    if args.web_url:
        old_url = cfg.get("web_url")
        if old_url and old_url != args.web_url:
            w_hist = list(cfg.get("web_thread_history") or [])
            if not any(h.get("url") == old_url for h in w_hist):
                w_hist.append(
                    {
                        "url": old_url,
                        "retired_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                        "reason": args.rollover_reason or "thread_rollover",
                    }
                )
            cfg["web_thread_history"] = w_hist[-50:]
        cfg["web_url"] = args.web_url
    if args.web_model or cfg.get("web_expected_model") or cfg.get("model_routing", {}).get("web_reviewers"):
        cfg["web_expected_model"] = _set_web_reviewer(
            cfg.setdefault("model_routing", {}), args.web_model or cfg.get("web_expected_model"),
            explicit=bool(args.web_model),
        )
    cfg["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    save_cfg(wf, cfg)
    print(json.dumps({"ok": True, "config": cfg}, ensure_ascii=False, indent=2))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    root = daemon.normalize_local_path(args.project_root)
    wf = root / "workflow"
    cfg = load_cfg(wf)
    stages_summary: dict[str, list[str]] = {}
    for s in sorted(set(STAGE_MAP.values())):
        sd = wf / s
        if sd.is_dir():
            stages_summary[s] = sorted(p.name for p in sd.iterdir() if p.is_dir())[-5:]
        else:
            stages_summary[s] = []
    print(
        json.dumps(
            {
                "ok": True,
                "project_root": str(root),
                "initialized": wf.is_dir(),
                "codex_project": lookup_codex_project(root),
                "config": cfg,
                "recent_batches": stages_summary,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="workflow_init.py", description="Unified research workflow archive manager")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("init", help="Initialize workflow/ directories and relay_config.json in a project")
    sp.add_argument("project_root")
    sp.add_argument("--web-alias")
    sp.add_argument("--paper-alias", help="Optional Gemini Web alias for independent paper review")
    sp.add_argument("--web-url")
    sp.add_argument("--web-model", help="Expected web Pro model label (default '6.3 Astra Pro')")
    sp.add_argument("--codex-model")
    sp.add_argument("--codex-effort")
    sp.set_defaults(func=cmd_init)

    sp = sub.add_parser("new-batch", help="Create the next numbered batch directory under a stage")
    sp.add_argument("project_root")
    sp.add_argument("stage", choices=sorted(STAGE_MAP.keys()))
    sp.add_argument("slug")
    sp.set_defaults(func=cmd_new_batch)

    sp = sub.add_parser("record-thread", help="Save project's Codex threadId and/or Web alias/rollover URL")
    sp.add_argument("project_root")
    sp.add_argument("--codex-thread")
    sp.add_argument("--web-alias")
    sp.add_argument("--paper-alias")
    sp.add_argument("--web-url")
    sp.add_argument("--web-model")
    sp.add_argument("--rollover-reason")
    sp.set_defaults(func=cmd_record_thread)

    sp = sub.add_parser("status", help="Show workflow config, Codex project match, and recent batches")
    sp.add_argument("project_root")
    sp.set_defaults(func=cmd_status)

    args = p.parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
