#!/usr/bin/env python3
"""Optional low-weekly-quota preference for the next idle thread admission.

The caller determines idle status, applies explicit pins first, and performs
normal quota admission. This module never reserves quota or changes a pin.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import stat
import sys
import tempfile
import time
from pathlib import Path

import codex_account_router as router
import codex_thread_routes as routes


_WEEK = 7 * 24 * 60
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_ERRORS = (OSError, ValueError, KeyError, TypeError, OverflowError, AttributeError, RuntimeError)


def _key(value: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise router.RoutingError("Invalid thread or turn identifier")
    return value.lower() if routes._UUID.fullmatch(value) else value


def _validate_rule(source: str, target: str, below: float) -> None:
    routes._check_alias(source)
    routes._check_alias(target)
    if source == target or not router._is_finite_number(below) or not 0 < below <= 100:
        raise router.RoutingError("Use distinct aliases and a threshold in (0, 100]")


def _path(root: Path) -> Path:
    state = router.get_state_dir(root)
    if state.is_symlink():
        raise router.RoutingError("Invalid resume policy directory")
    return state / "resume_policy.json"


def _read(path: Path) -> dict:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {"version": 1, "rule": None, "threads": {}}
    with os.fdopen(fd, encoding="utf-8") as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or info.st_nlink > 1):
            raise router.RoutingError("Unsafe resume policy file")
        try:
            doc = json.load(stream, object_pairs_hook=routes._unique_keys)
        except RecursionError:
            raise router.RoutingError("Invalid resume policy") from None
    if (not isinstance(doc, dict) or set(doc) != {"version", "rule", "threads"}
            or type(doc["version"]) is not int or doc["version"] != 1
            or not isinstance(doc["threads"], dict)):
        raise router.RoutingError("Invalid resume policy")
    rule = doc["rule"]
    if rule is not None:
        if not isinstance(rule, dict) or set(rule) != {"source", "target", "below"}:
            raise router.RoutingError("Invalid resume rule")
        _validate_rule(**rule)
    for key, entry in doc["threads"].items():
        if (_key(key) != key or not isinstance(entry, dict) or set(entry) != {"turn", "alias", "at"}
                or not router._is_finite_number(entry["at"]) or entry["at"] <= 0):
            raise router.RoutingError("Invalid resume history")
        routes._check_alias(entry["alias"])
        _key(entry["turn"])
    return doc


def _update(root: Path, *, rule: dict | None = None, thread: str | None = None,
            alias: str | None = None, turn: str | None = None) -> None:
    path = _path(root)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with router.file_lock(path.with_suffix(".lock")):
        doc = _read(path)
        if thread is None:
            doc["rule"] = rule
        else:
            previous = doc["threads"].get(thread)
            if previous and previous["turn"] == turn and previous["alias"] == alias:
                return
            doc["threads"][thread] = {"alias": alias, "turn": turn, "at": time.time()}
        fd, tmp = tempfile.mkstemp(prefix=".resume_policy.", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(doc, stream, sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, path)
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            Path(tmp).unlink(missing_ok=True)


def configure(root: Path, source: str, target: str, below: float = 30) -> None:
    _validate_rule(source, target, below)
    routes._require_accounts(root, {source, target})
    _update(root, rule={"source": source, "target": target, "below": below})


def clear(root: Path) -> None:
    """Disable the preference without discarding actual turn history."""
    _update(root, rule=None)


def record(root: Path, thread: str, alias: str, turn: str) -> None:
    """Record an actual turn, never an admission attempt or account selection."""
    routes._check_alias(alias)
    routes._require_accounts(root, {alias})
    _update(root, thread=_key(thread), alias=alias, turn=_key(turn))


def last_alias(root: Path, thread: str) -> str | None:
    try:
        return _read(_path(root))["threads"].get(_key(thread), {}).get("alias")
    except _ERRORS:
        return None


def _window(snap: router.AccountSnapshot, name: str, now: float) -> float | None:
    used = getattr(snap, name + "_used_pct")
    reset = getattr(snap, name + "_resets_at")
    if (router._is_finite_number(used) and 0 <= used <= 100
            and router._is_finite_number(reset) and reset > now):
        return 100.0 - used
    return None


def _low_week(snap: router.AccountSnapshot, below: float, now: float) -> bool:
    weekly = [name for name in ("primary", "secondary")
              if getattr(snap, name + "_window_mins") == _WEEK]
    if len(weekly) != 1:
        return False
    remaining = _window(snap, weekly[0], now)
    return remaining is not None and remaining < below


def _eligible(root: Path, source: str, target: str, below: float) -> bool:
    homes = dict(router.discover_accounts(root))
    pair = (source, target)
    if not all(a in homes for a in pair):
        return False
    now = time.time()
    ttl = float(os.environ.get("CODEX_ROUTER_CACHE_TTL", router.CACHE_TTL_DEFAULT_SEC))
    if not router._is_finite_number(ttl) or ttl < 0:
        return False
    with router.cache_lock(root):
        cache = router._load_cache_doc_unlocked(root)
    gens = cache["generations"]
    snaps = {}
    for name in pair:
        raw = cache["entries"].get(name)
        if raw is None:
            break
        snap = router.AccountSnapshot.from_dict(raw)
        if (not router._is_finite_number(snap.fetched_at) or now - snap.fetched_at > ttl
                or snap.codex_home != str(homes[name])):
            break
        if snap.error is not None or snap.alias != name or snap.fetched_at > now:
            return False
        if name == source and not _low_week(snap, below, now):
            return False
        snaps[name] = snap
    if len(snaps) != 2:
        # A completed turn invalidates its account's cached quota. Refresh only
        # when the two relevant entries cannot answer the question locally.
        fresh, gens = router._probe_all_with_generations(root, use_cache=True)
        snaps = {s.alias: s for s in fresh}
    with router.pool_lock(root):
        now = time.time()
        with router.cache_lock(root):
            current = router._load_cache_doc_unlocked(root)["generations"]
        for name in pair:
            snap = snaps.get(name)
            if (not snap or snap.error is not None or snap.codex_home != str(homes[name])
                    or not isinstance(snap.account_id, str) or not snap.account_id.strip()
                    or not router._is_finite_number(snap.fetched_at)
                    or not 0 <= now - snap.fetched_at <= max(ttl, 1)
                    or current.get(name, 0) != gens.get(name, 0)):
                return False
        src, dst = snaps[source], snaps[target]
        if (not _low_week(src, below, now) or src.account_id.strip() == dst.account_id.strip()
                or (dst.ordinary_usage_allowed is not None and dst.ordinary_usage_allowed is not True)
                or _window(dst, "primary", now) is None
                or (any(v is not None for v in (dst.secondary_used_pct, dst.secondary_resets_at,
                                                dst.secondary_window_mins))
                    and _window(dst, "secondary", now) is None)):
            return False
        holds = router._quota_holds_unlocked(root, now)
        if target in holds or any(h.get("account_id") == dst.account_id for h in holds.values()):
            return False
        reserved = router._active_reserved_by_alias_unlocked(root, now)
        score = router.score_accounts([dst], now=now, reserved_by_alias=reserved)[0]
        return score.tier_label == "OPTIMAL_FREE"


def preferred(root: Path, thread: str) -> str | None:
    """Return an eligible target hint. Yields whenever global manual_override is active."""
    try:
        if router.get_manual_override(root) is not None:
            return None
        key = _key(thread)
        path = _path(root)
        doc = _read(path)
        rule = doc["rule"]
        last = doc["threads"].get(key)
        if not rule or not last or last["alias"] != rule["source"]:
            return None
        if _eligible(root, **rule):
            # A user may clear the policy or start another turn during a refresh.
            current = _read(path)
            if current["rule"] == rule and current["threads"].get(key) == last:
                return rule["target"]
    except _ERRORS:
        pass
    return None


def status(root: Path, thread: str | None = None) -> dict:
    """Local state only, with no quota probes or authentication reads."""
    doc = _read(_path(root))
    result = {"rule": doc["rule"], "thread_count": len(doc["threads"])}
    if thread is not None:
        key = _key(thread)
        entry = doc["threads"].get(key)
        result.update(thread_id=key, last=entry)
        if entry:
            entry["local_time"] = dt.datetime.fromtimestamp(entry["at"]).astimezone().isoformat()
    return result


def main(argv: list[str] | None = None) -> int:
    parser = routes._Parser(description=__doc__)
    parser.add_argument("--accounts-root")
    commands = parser.add_subparsers(dest="command", required=True)
    config = commands.add_parser("configure")
    config.add_argument("source")
    config.add_argument("target")
    config.add_argument("--below", type=float, default=30)
    commands.add_parser("clear")
    commands.add_parser("status").add_argument("thread", nargs="?")
    args = parser.parse_args(argv)
    try:
        root = router.get_accounts_root(args.accounts_root)
        if args.command == "configure":
            configure(root, args.source, args.target, args.below)
        elif args.command == "clear":
            clear(root)
        print(json.dumps(status(root, getattr(args, "thread", None)), sort_keys=True))
        return 0
    except _ERRORS:
        print("Check the resume rule, account aliases and local state", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
