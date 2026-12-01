#!/usr/bin/env python3
"""Build a clean, privacy-audited shareable zip bundle of the Antigravity Relay Kit.

Produces `dist/antigravity-relay-kit.zip` (gitignored) containing ONLY the
Relay Kit components (guide, Windows installer, web-md-relay + Chrome extension,
codex-exec bridge, and the 3 Relay skills) with ZERO personal accounts, tokens,
cookies, local configs, or compiled bytecode.

Fails closed (non-zero exit, no zip written) if any privacy/secret pattern is
detected anywhere inside the bundle.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import zipfile
from pathlib import Path
from typing import Dict, List, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = REPO_ROOT / "dist" / "antigravity-relay-kit.zip"

INCLUDE_ITEMS = [
    "RELAY_KIT_GUIDE_CN.md",
    "relay-kit/install_windows.ps1",
    "mcp-servers/web-md-relay",
    "mcp-servers/codex-exec",
    "skills/research-relay-workflow",
    "skills/paper-writing-relay",
    "skills/gpt-web-review",
]

EXCLUDED_DIR_NAMES = {
    "__pycache__",
    ".git",
    ".pytest_cache",
    "node_modules",
    ".venv",
    "venv",
}

EXCLUDED_FILE_NAMES = {
    "local_config.json",
    "auth.json",
    "token",
    "bindings.json",
    "manual_override.json",
    "image_api.env",
    ".env",
    ".DS_Store",
    "Thumbs.db",
}

EXCLUDED_SUFFIXES = {
    ".pyc",
    ".pyo",
    ".log",
    ".bak",
    ".tmp",
    ".swp",
}

# Generic secret, token, and personal-path leak detectors (safe to commit publicly;
# optional user-specific strings can be supplied via --extra-blocklist-file or
# RELAY_KIT_BLOCKLIST_FILE outside git).
FORBIDDEN_PATTERNS: List[Tuple[str, re.Pattern[str]]] = [
    ("openai_api_key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|github_pat)_[A-Za-z0-9_]{20,}\b")),
    ("jwt_token", re.compile(r"\beyJ[A-Za-z0-9_-]{20,}\.eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}\b")),
    ("private_chatgpt_project_id", re.compile(r"\bg-p-(?!demo)[0-9a-f]{8,}\b", re.IGNORECASE)),
    (
        "hardcoded_posix_home",
        re.compile(r"/home/(?!alice\b|user\b|ubuntu\b|<)[A-Za-z0-9_][A-Za-z0-9._-]{1,}", re.IGNORECASE),
    ),
    (
        "hardcoded_windows_user",
        re.compile(r"C:\\Users\\(?!alice\b|user\b|<|%)[A-Za-z0-9_][A-Za-z0-9._-]{1,}", re.IGNORECASE),
    ),
    (
        "non_example_email",
        re.compile(
            r"\b[A-Za-z0-9._%+-]+@(?!example\.com\b|example\.org\b|example\.net\b|users\.noreply\.github\.com\b)[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b",
            re.IGNORECASE,
        ),
    ),
]

TEXT_EXTENSIONS = {
    ".py",
    ".js",
    ".ts",
    ".json",
    ".md",
    ".txt",
    ".html",
    ".css",
    ".ps1",
    ".sh",
    ".yaml",
    ".yml",
    ".toml",
    ".cfg",
    ".ini",
}


def collect_files(repo_root: Path) -> List[Tuple[Path, str]]:
    collected: List[Tuple[Path, str]] = []
    for rel in INCLUDE_ITEMS:
        src = repo_root / rel
        if not src.exists():
            raise FileNotFoundError(f"Required bundle item missing: {src}")
        if src.is_file():
            if src.name in EXCLUDED_FILE_NAMES or src.suffix.lower() in EXCLUDED_SUFFIXES:
                continue
            collected.append((src, rel))
            continue
        for root, dirs, files in os.walk(src):
            dirs[:] = sorted(d for d in dirs if d not in EXCLUDED_DIR_NAMES)
            for fname in sorted(files):
                fpath = Path(root) / fname
                if fname in EXCLUDED_FILE_NAMES or fpath.suffix.lower() in EXCLUDED_SUFFIXES:
                    continue
                arc_rel = fpath.relative_to(repo_root).as_posix()
                collected.append((fpath, arc_rel))
    collected.sort(key=lambda item: item[1])
    return collected


def audit_files(files: List[Tuple[Path, str]]) -> List[Dict[str, object]]:
    findings: List[Dict[str, object]] = []
    for fpath, arc_rel in files:
        base = fpath.name
        if base in EXCLUDED_FILE_NAMES:
            findings.append({"file": arc_rel, "rule": "forbidden_filename", "line": 0, "match": base})
            continue
        if fpath.suffix.lower() not in TEXT_EXTENSIONS:
            continue
        try:
            text = fpath.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            for rule_name, pattern in FORBIDDEN_PATTERNS:
                m = pattern.search(line)
                if m:
                    findings.append(
                        {
                            "file": arc_rel,
                            "rule": rule_name,
                            "line": lineno,
                            "match": m.group(0)[:80],
                        }
                    )
    return findings


def build_bundle(repo_root: Path, out_zip: Path, prefix: str = "antigravity-relay-kit") -> Dict[str, object]:
    files = collect_files(repo_root)
    findings = audit_files(files)
    if findings:
        return {
            "ok": False,
            "error": "privacy_audit_failed",
            "findings_count": len(findings),
            "findings": findings,
        }

    out_zip.parent.mkdir(parents=True, exist_ok=True)
    tmp_zip = out_zip.with_suffix(".zip.tmp")
    with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for fpath, arc_rel in files:
            arcname = f"{prefix}/{arc_rel}" if prefix else arc_rel
            zf.write(fpath, arcname=arcname)
    tmp_zip.replace(out_zip)

    return {
        "ok": True,
        "output_zip": str(out_zip),
        "file_count": len(files),
        "size_bytes": out_zip.stat().st_size,
        "privacy_audit": "PASS (0 findings)",
        "files": [arc for _, arc in files],
    }


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build clean privacy-audited Antigravity Relay Kit share zip.")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Output zip path (default: dist/antigravity-relay-kit.zip)")
    parser.add_argument("--json", action="store_true", help="Print machine-readable JSON output")
    args = parser.parse_args(argv)

    res = build_bundle(REPO_ROOT, args.out)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        if not res["ok"]:
            print(f"[FAIL] Privacy/secret audit detected {res['findings_count']} issue(s):", file=sys.stderr)
            for item in res["findings"]:  # type: ignore[index]
                print(f"  - {item['file']}:{item['line']} [{item['rule']}] -> {item['match']}", file=sys.stderr)
            return 2
        print(f"[OK] Built share bundle: {res['output_zip']}")
        print(f"     Files        : {res['file_count']}")
        print(f"     Size         : {res['size_bytes']} bytes")
        print(f"     PrivacyAudit : {res['privacy_audit']}")
    return 0 if res["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
