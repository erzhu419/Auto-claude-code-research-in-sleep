"""Publish a Codex research review's committed snapshot, never the working tree."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any


def review_root(*, requested: bool, codex_client: bool, project: Path | None,
                files: list[Path], alias: str | None) -> Path | None:
    """Support explicit reviews and existing Codex MCP clients with an active loop.

    The daemon cwd can be unrelated. Never publish based on the location of
    an arbitrary attachment alone. An old client needs an actual Codex ledger.
    """
    # The reply destination belongs to the campaign. Attachments may come from
    # other projects and must never choose a repository to publish.
    candidates = {p.parent for p in files[0].parents if p.name == "workflow"} if files else set()
    if project is not None:
        candidates.add(project)
    roots = set()
    for root in candidates:
        restricted = False
        matched = False
        for kind in ("code", "paper"):
            path = root / "workflow" / f"loop_state_{kind}.json"
            if not path.is_file():
                continue
            state = json.loads(path.read_text(encoding="utf-8"))
            batch = state.get("active_batch")
            steps = state.get("steps") or {}
            step = steps.get("web_audit" if kind == "code" else "web_review") or {}
            no_push = (steps.get("handoff_and_push") or {}).get("auto_push") is False
            restricted |= no_push
            matches_batch = batch and any(root / "workflow" / batch in f.parents for f in files)
            if not (matches_batch or (alias and step.get("alias") == alias)
                    or (kind == "paper" and alias and (steps.get("kill_argument_web") or {}).get("alias") == alias)):
                continue
            if not (requested or codex_client or state.get("codex_plan") or state.get("codex_reassess")):
                continue
            matched = True
            if no_push:
                raise ValueError("Codex web review blocked: auto_push is disabled for this loop")
            roots.add(root)
        if requested and root == project and restricted and not matched:
            raise ValueError("Codex web review blocked: unknown lane in worktree with auto_push disabled")
    if requested:
        if not project and not roots:
            raise ValueError("Codex web review requires repo_dir for the authorized project")
        if project:
            roots.add(project)
    if len(roots) > 1:
        raise ValueError("Conflicting Codex review worktrees. Check repo_dir and the active batch.")
    return next(iter(roots), None)


def _git(root: Path, *args: str) -> str:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        env.pop(key, None)
    try:
        result = subprocess.run(
            ["git", "-C", str(root), *args], stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=120, env=env,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"Review blocked: git {args[0]} timed out") from None
    # Git can echo credentials in both stdout and stderr.
    if result.returncode:
        # Never interpolate raw Git diagnostics. HTTP remotes can echo secrets.
        failure = (result.stderr + "\n" + result.stdout).lower()
        category = "Check HEAD, origin, branch permissions and authentication."
        for patterns, advice in (
            (("read-only file system", "operation not permitted"), "Local filesystem is read-only or restricted. Check the actual Git directory and worktree permissions."),
            (("index.lock", "another git process"), "Git index is locked. Check the owning process. Do not delete a live lock."),
            (("non-fast-forward", "fetch first"), "Remote branch advanced. Reconcile changes without force-pushing."),
            (("protected branch", "gh006", "gh013", "pre-receive hook declined"), "Remote branch policy rejected the change. Check repository rules."),
            (("authentication failed", "could not read username", "publickey", "401", "403", "permission to ", "write access to repository"), "Remote authentication or repository write access failed."),
            (("could not resolve host", "failed to connect", "connection timed out"), "Git remote is unreachable. Check connectivity."),
            (("permission denied",), "Permission denied. Check local Git directories and the remote credential helper."),
        ):
            if any(p in failure for p in patterns):
                category = advice
                break
        raise RuntimeError(f"Review blocked: git {args[0]} failed (exit {result.returncode}). {category}")
    return result.stdout.strip()


def _github_url(remote: str) -> str:
    match = re.fullmatch(
        r"(?:git@github\.com:|ssh://git@github\.com(?::22)?/|https://(?:[^/\s@]+@)?github\.com(?::443)?/)"
        r"([A-Za-z0-9-]+)/([A-Za-z0-9_.-]+)/?", remote, re.I)
    if not match or match[2].removesuffix(".git") in {"", ".", ".."}:
        raise ValueError("Review requires a single GitHub origin (HTTPS or SSH)")
    return f"https://github.com/{match[1]}/{match[2].removesuffix('.git')}"


def preflight(root: Path) -> dict[str, Any]:
    """Read-only local diagnostics. Neither stage files nor attempt remote authentication."""
    root = root.resolve()
    git_dir = Path(_git(root, "rev-parse", "--absolute-git-dir"))
    common = Path(_git(root, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    problems = []
    for name, path in (("worktree_git_dir", git_dir), ("common_git_dir", common),
                       ("objects", common / "objects"), ("refs", common / "refs")):
        if not os.access(path, os.W_OK | os.X_OK) or (os.statvfs(path).f_flag & getattr(os, "ST_RDONLY", 1)):
            problems.append(f"{name} read-only")
    if (git_dir / "index.lock").exists():
        problems.append("index.lock exists")
    for role in ("AUTHOR", "COMMITTER"):
        try:
            _git(root, "var", f"GIT_{role}_IDENT")
        except RuntimeError:
            problems.append(f"missing Git {role.lower()} identity")
    publication = []
    branch = sha = url = None
    try:
        branch = _git(root, "symbolic-ref", "--quiet", "--short", "HEAD")
        sha = _git(root, "rev-parse", "--verify", "HEAD")
        url = _github_url(_git(root, "remote", "get-url", "--all", "origin"))
        if _github_url(_git(root, "remote", "get-url", "--push", "--all", "origin")).lower() != url.lower():
            publication.append("origin fetch and push repositories differ")
    except (RuntimeError, ValueError) as exc:
        publication.append(str(exc))
    return {"ok": not problems and not publication, "git_dir": str(git_dir), "common_dir": str(common),
            "branch": branch, "commit": sha, "repo_url": url, "commit_checks": problems,
            "publication_checks": publication, "remote_write_access": "untested",
            "scope": "Read-only diagnostic. Reuse the original authorization only within its agreed scope."}


def publish(root: Path, *, pin: tuple[str, str, str] | None = None) -> dict[str, Any]:
    """Push one pinned commit without force or implicit tags and verify GitHub's ref."""
    url = _github_url(_git(root, "remote", "get-url", "--push", "--all", "origin"))
    if _github_url(_git(root, "remote", "get-url", "--all", "origin")).lower() != url.lower():
        raise ValueError("Review blocked: origin fetch and push repositories differ")
    ref = _git(root, "symbolic-ref", "--quiet", "HEAD")
    sha = _git(root, "rev-parse", "--verify", "HEAD")
    if not ref.startswith("refs/heads/") or not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("Review requires a checked out branch and full commit SHA")
    if pin is not None and (url.lower(), ref.removeprefix("refs/heads/"), sha) != pin:
        raise ValueError("Review blocked: approved repository, branch or commit changed in queue")
    _git(root, "push", "--no-follow-tags", "--recurse-submodules=no", "origin", f"{sha}:{ref}")
    if _git(root, "ls-remote", "--exit-code", "--refs", "origin", ref) != f"{sha}\t{ref}":
        raise RuntimeError("Review blocked: GitHub branch does not match the submitted commit")
    if _git(root, "rev-parse", "--verify", "HEAD") != sha or _git(root, "symbolic-ref", "--quiet", "HEAD") != ref:
        raise RuntimeError("Review blocked: local branch or HEAD changed during push")
    return {"repo_url": url, "branch": ref.removeprefix("refs/heads/"), "commit": sha,
            "commit_url": f"{url}/commit/{sha}", "push_verified": True, "unpushed_hint": False}


def with_header(prompt: str, context: dict[str, Any]) -> str:
    return (f"[Repository Context: Repo: {context['repo_url']} | branch: {context['branch']} | "
            f"commit: {context['commit']} | verified: {context['commit_url']}]\n\n{prompt}")
