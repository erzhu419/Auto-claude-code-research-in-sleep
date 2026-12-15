#!/usr/bin/env python3
"""3-way relay skill synchronizer & single-read size guard (Repo -> Antigravity + Codex).

Keeps tracked relay skills in sync across:
  1. Repo source of truth (`skills/<skill>/` and `skills/skills-codex/<skill>/`)
  2. Antigravity global skills (`%USERPROFILE%/.gemini/config/skills/` or `/mnt/c/Users/*/.gemini/config/skills/`)
  3. Codex WSL research and writing skills (`~/.agents/skills/<skill>/`)

Also enforces the Antigravity single-read byte cap (`< 46,080` bytes) on primary `SKILL.md`
files so no skill is silently truncated mid-file on first load.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

SINGLE_READ_MAX_BYTES = 46080
SKIP_DIR_NAMES = {"__pycache__", ".git", ".pytest_cache"}
SKIP_SUFFIXES = {".pyc", ".pyo", ".swp", ".tmp"}

GEMINI_SKILLS = (
    "research-relay-workflow",
    "paper-writing-relay",
    "gpt-web-review",
)
CODEX_SKILLS = (
    ("skills-codex/research-relay-workflow", "research-relay-workflow"),
    ("skills-codex/paper-writing-relay", "paper-writing-relay"),
)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _detect_win_gemini_skills_dir() -> Path | None:
    if os.name == "nt":
        up = os.environ.get("USERPROFILE")
        if up:
            return Path(up) / ".gemini" / "config" / "skills"
        return Path.home() / ".gemini" / "config" / "skills"
    # Running inside WSL: auto-detect /mnt/c/Users/<winuser>/.gemini/config/skills
    users_root = Path("/mnt/c/Users")
    if users_root.is_dir():
        cands = [
            p / ".gemini" / "config" / "skills"
            for p in sorted(users_root.iterdir())
            if p.is_dir() and (p / ".gemini" / "config" / "skills").is_dir()
        ]
        if len(cands) == 1:
            return cands[0]
        if cands:
            # Prefer user whose .gemini/config/skills already contains research-relay-workflow
            for c in cands:
                if (c / "research-relay-workflow").exists():
                    return c
            return cands[0]
    return None


def _detect_wsl_codex_skills_dir() -> Path | None:
    if os.name != "nt":
        return Path.home() / ".agents" / "skills"
    return None


def _iter_skill_files(src_dir: Path) -> list[tuple[Path, Path]]:
    items: list[tuple[Path, Path]] = []
    for p in sorted(src_dir.rglob("*")):
        if any(part in SKIP_DIR_NAMES for part in p.parts):
            continue
        if p.is_dir():
            continue
        if p.suffix.lower() in SKIP_SUFFIXES:
            continue
        rel = p.relative_to(src_dir)
        items.append((p, rel))
    return items


def check_skill_sizes(repo_root: Path, max_bytes: int = SINGLE_READ_MAX_BYTES) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    targets = [
        repo_root / "skills" / name / "SKILL.md" for name in GEMINI_SKILLS
    ] + [
        repo_root / "skills" / src_rel / "SKILL.md" for src_rel, _ in CODEX_SKILLS
    ]
    for p in targets:
        if not p.is_file():
            results.append({"path": str(p), "exists": False, "size_bytes": 0, "ok": False})
            continue
        size = len(p.read_bytes())
        results.append({
            "path": str(p.relative_to(repo_root)),
            "exists": True,
            "size_bytes": size,
            "limit_bytes": max_bytes,
            "ok": size < max_bytes,
        })
    return results


def sync_pair(src_dir: Path, dst_dir: Path, *, check_only: bool) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not src_dir.is_dir():
        return [{"src": str(src_dir), "dst": str(dst_dir), "status": "missing_source", "ok": False}]
    for src_file, rel in _iter_skill_files(src_dir):
        dst_file = dst_dir / rel
        src_data = src_file.read_bytes()
        src_sha = _sha256_bytes(src_data)
        dst_sha = _sha256_bytes(dst_file.read_bytes()) if dst_file.is_file() else None
        if dst_sha == src_sha:
            rows.append({
                "file": str(rel).replace("\\", "/"),
                "dst": str(dst_file),
                "status": "match",
                "sha256": src_sha[:12],
                "ok": True,
            })
            continue
        if check_only:
            rows.append({
                "file": str(rel).replace("\\", "/"),
                "dst": str(dst_file),
                "status": "missing_target" if dst_sha is None else "drift",
                "src_sha256": src_sha[:12],
                "dst_sha256": dst_sha[:12] if dst_sha else None,
                "ok": False,
            })
            continue
        dst_file.parent.mkdir(parents=True, exist_ok=True)
        tmp_file = dst_file.with_name(f".{dst_file.name}.tmp.{os.getpid()}")
        tmp_file.write_bytes(src_data)
        os.replace(tmp_file, dst_file)
        ver_sha = _sha256_bytes(dst_file.read_bytes())
        rows.append({
            "file": str(rel).replace("\\", "/"),
            "dst": str(dst_file),
            "status": "synced",
            "sha256": ver_sha[:12],
            "ok": ver_sha == src_sha,
        })
    return rows


def run_sync(
    repo_root: Path,
    *,
    win_gemini_dir: Path | None,
    wsl_codex_dir: Path | None,
    check_only: bool = False,
    check_size: bool = True,
    max_bytes: int = SINGLE_READ_MAX_BYTES,
) -> dict[str, Any]:
    size_checks = check_skill_sizes(repo_root, max_bytes=max_bytes) if check_size else []
    sync_results: dict[str, list[dict[str, Any]]] = {}

    if win_gemini_dir is not None:
        for name in GEMINI_SKILLS:
            src = repo_root / "skills" / name
            dst = win_gemini_dir / name
            sync_results[f"gemini:{name}"] = sync_pair(src, dst, check_only=check_only)

    if wsl_codex_dir is not None:
        for src_rel, dst_name in CODEX_SKILLS:
            src = repo_root / "skills" / src_rel
            dst = wsl_codex_dir / dst_name
            sync_results[f"codex:{dst_name}"] = sync_pair(src, dst, check_only=check_only)

    sizes_ok = all(r["ok"] for r in size_checks)
    mirrors_ok = all(item["ok"] for rows in sync_results.values() for item in rows)
    return {
        "ok": bool(sizes_ok and mirrors_ok),
        "mode": "check" if check_only else "sync",
        "repo_root": str(repo_root),
        "win_gemini_dir": str(win_gemini_dir) if win_gemini_dir else None,
        "wsl_codex_dir": str(wsl_codex_dir) if wsl_codex_dir else None,
        "sizes_ok": sizes_ok,
        "mirrors_ok": mirrors_ok,
        "size_checks": size_checks,
        "sync_results": sync_results,
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Sync & verify relay skills across repo, Antigravity, and Codex.")
    p.add_argument("--repo-root", default=str(Path(__file__).resolve().parents[1]))
    p.add_argument("--win-gemini-dir", help="Override Antigravity global skills directory")
    p.add_argument("--wsl-codex-dir", help="Override Codex ~/.agents/skills directory")
    p.add_argument("--skip-gemini", action="store_true", help="Skip syncing Antigravity skills")
    p.add_argument("--skip-codex", action="store_true", help="Skip syncing Codex skills")
    p.add_argument("--check", action="store_true", help="Read-only check mode (exit 2 on drift or oversize)")
    p.add_argument("--no-size-check", action="store_true", help="Disable <46,080 B single-read size guard")
    p.add_argument("--json", action="store_true", help="Print JSON output")
    args = p.parse_args(argv)

    repo_root = Path(args.repo_root).resolve()
    win_dir = None if args.skip_gemini else (
        Path(args.win_gemini_dir).expanduser() if args.win_gemini_dir else _detect_win_gemini_skills_dir()
    )
    codex_dir = None if args.skip_codex else (
        Path(args.wsl_codex_dir).expanduser() if args.wsl_codex_dir else _detect_wsl_codex_skills_dir()
    )
    res = run_sync(
        repo_root,
        win_gemini_dir=win_dir,
        wsl_codex_dir=codex_dir,
        check_only=bool(args.check),
        check_size=not bool(args.no_size_check),
    )
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"sync_skills [{res['mode']}]: ok={res['ok']} (sizes_ok={res['sizes_ok']}, mirrors_ok={res['mirrors_ok']})")
        for sc in res["size_checks"]:
            mark = "OK" if sc["ok"] else "OVERSIZE"
            print(f"  [{mark:8s}] {sc['path']}: {sc['size_bytes']:,d} / {sc.get('limit_bytes', SINGLE_READ_MAX_BYTES):,d} B")
        for group, rows in res["sync_results"].items():
            for row in rows:
                print(f"  [{row['status']:14s}] {group}/{row.get('file', '')} -> {row.get('sha256') or row.get('src_sha256')}")
    return 0 if res["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
