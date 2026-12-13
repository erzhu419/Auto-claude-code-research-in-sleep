#!/usr/bin/env python3
"""Strict per-thread account overrides, separate from Codex session ownership."""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
import tempfile
from pathlib import Path

import codex_account_router as router


_UUID = re.compile(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}")
_ALIAS = re.compile(r"[^\W_][\w.-]*")


def _thread_key(value: str) -> str:
    if not isinstance(value, str) or not _UUID.fullmatch(value):
        raise router.RoutingError("A complete thread UUID is required")
    return value.lower()


def _check_alias(value: str) -> None:
    if not isinstance(value, str) or not _ALIAS.fullmatch(value):
        raise router.RoutingError("Expected a local account alias")


def _require_accounts(root: Path, aliases: set[str]) -> None:
    if aliases and not aliases.issubset(dict(router.discover_accounts(root))):
        raise router.RoutingError("Thread account unavailable. Check the alias or unpin the thread")


def _unique_keys(pairs: list) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return result


def _path(root: Path) -> Path:
    state = router.get_state_dir(root)
    if state.is_symlink():
        raise router.RoutingError("Invalid thread route state directory")
    return state / "thread_routes.json"


def _read(path: Path) -> dict[str, str]:
    # An atomic replacement lets admissions read a complete snapshot without
    # acquiring a second router lock or creating state for unbound threads.
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    except OSError:
        raise router.RoutingError("Cannot open thread routes") from None
    try:
        with os.fdopen(fd, encoding="utf-8") as stream:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077 or info.st_nlink > 1):
                raise ValueError("Unsafe thread routes file")
            doc = json.load(stream, object_pairs_hook=_unique_keys)
        if (not isinstance(doc, dict) or set(doc) != {"version", "bindings"}
                or type(doc["version"]) is not int or doc["version"] != 1
                or not isinstance(doc["bindings"], dict)):
            raise ValueError("Invalid schema")
        for key, alias in doc["bindings"].items():
            if _thread_key(key) != key:
                raise ValueError("Non-canonical thread id")
            _check_alias(alias)
        return doc["bindings"]
    except (ValueError, OSError, RecursionError, router.RoutingError):
        raise router.RoutingError("Invalid or unreadable thread routes. Check thread_routes.json") from None


def _write(path: Path, routes: dict[str, str]) -> None:
    # mkstemp keeps both the staged file and its replacement private from birth.
    fd, temporary = tempfile.mkstemp(prefix=".thread_routes.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump({"version": 1, "bindings": routes}, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temporary).unlink(missing_ok=True)


def lookup(root: Path, thread_id: str) -> str | None:
    """Return the exact pin or None. An unavailable pinned account blocks admission."""
    if not isinstance(thread_id, str) or not _UUID.fullmatch(thread_id):
        return None
    alias = _read(_path(root)).get(thread_id.lower())
    if alias is not None:
        _require_accounts(root, {alias})
    return alias


def bindings(root: Path) -> dict[str, str]:
    routes = _read(_path(root))
    _require_accounts(root, set(routes.values()))
    return routes


def pin(root: Path, thread_id: str, alias: str) -> None:
    key = _thread_key(thread_id)
    _check_alias(alias)
    _require_accounts(root, {alias})
    path = _path(root)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with router.file_lock(path.with_suffix(".lock")):
        routes = _read(path)
        if routes.get(key) != alias:
            routes[key] = alias
            _write(path, routes)


def unpin(root: Path, thread_id: str) -> bool:
    """Allow explicitly removing a pin even after the account was removed."""
    key = _thread_key(thread_id)
    path = _path(root)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with router.file_lock(path.with_suffix(".lock")):
        routes = _read(path)
        if key not in routes:
            return False
        del routes[key]
        _write(path, routes)
        return True


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # argparse otherwise echoes unrecognized arguments, including email addresses.
        super().error("invalid arguments, see --help")


def main(argv: list[str] | None = None) -> int:
    parser = _Parser(description=__doc__)
    parser.add_argument("--accounts-root")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="List exact thread pins")
    for name in ("pin", "get", "unpin"):
        sub = commands.add_parser(name)
        sub.add_argument("thread_id", metavar="UUID")
        if name == "pin":
            sub.add_argument("alias", metavar="ALIAS")
    args = parser.parse_args(argv)
    try:
        root = router.get_accounts_root(args.accounts_root)
        if args.command == "list":
            result = bindings(root)
        else:
            key = _thread_key(args.thread_id)
            if args.command == "pin":
                pin(root, key, args.alias)
                result = {"thread_id": key, "alias": args.alias}
            elif args.command == "unpin":
                result = {"thread_id": key, "removed": unpin(root, key)}
            else:
                result = {"thread_id": key, "alias": lookup(root, key)}
    except router.RoutingError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except OSError:
        print("Cannot access local thread routes", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
