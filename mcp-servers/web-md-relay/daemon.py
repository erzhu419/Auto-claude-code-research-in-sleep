#!/usr/bin/env python3
"""Local HTTP + WebSocket bridge daemon for Web Markdown Relay.

Pure Python stdlib (asyncio). Binds strictly to 127.0.0.1 so both WSL2 clients
(Codex CLI, Claude Code, scripts) and Windows clients (Chrome extension,
Antigravity App via WSL2 localhostForwarding) share the same endpoint with zero
firewall changes and zero external dependencies.

Contract:
  - Extension connects via WebSocket: ws://127.0.0.1:<port>/ws?token=<token>
  - Clients (MCP / CLI) talk HTTP JSON: http://127.0.0.1:<port>/api/<endpoint>
    with header X-Relay-Token: <token>
  - Input: one or more local .md/.txt/.json/.pdf files + optional prompt
  - Output: clean Markdown written atomically to output_md (+ .meta.json sidecar)
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import mimetypes
import os
import re
import secrets
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.parse
import uuid
import zipfile
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import review_publish

HOST = os.environ.get("WEB_MD_RELAY_HOST", "127.0.0.1")
PORT = int(os.environ.get("WEB_MD_RELAY_PORT", "18765"))
STATE_DIR = Path(
    os.environ.get("WEB_MD_RELAY_STATE_DIR", str(Path.home() / ".aris" / "web-md-relay"))
).expanduser().resolve()
TOKEN_FILE = STATE_DIR / "token"
PID_FILE = STATE_DIR / "daemon.pid"
BINDINGS_FILE = STATE_DIR / "bindings.json"
PROFILE_COOLDOWNS_FILE = STATE_DIR / "profile_cooldowns.json"
PROFILE_ACCOUNTS_FILE: Path | None = None
CODEX_MANUAL_OVERRIDE_FILE: Path | None = None
CODEX_QUOTA_CACHE_FILE: Path | None = None
CODEX_QUOTA_EXHAUSTED_FILE: Path | None = None
DEFAULT_PROFILE_COOLDOWN_SEC = 3 * 3600.0
GEMINI_REFUSAL_COOLDOWN_SEC = float(
    os.environ.get("WEB_MD_RELAY_GEMINI_REFUSAL_COOLDOWN_SEC", str(24 * 3600.0))
)
DEFAULT_TIMEOUT_SEC = 2400.0  # 40 minutes default for web reviews
CHATGPT_WEB_MODEL = "6.3 Astra Pro"
JOBS_DIR = STATE_DIR / "jobs"
LOG_FILE = STATE_DIR / "daemon.log"

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_HTTP_BODY = 256 * 1024 * 1024  # 256 MB
MAX_ATTACHMENT_BYTES = 150 * 1024 * 1024  # 150 MB per file (supports >30MB Gemini PDFs)
INLINE_B64_THRESHOLD_BYTES = 2 * 1024 * 1024  # Files >2MB stream over localhost HTTP instead of WS JSON
STAGED_ATTACHMENT_TTL_SEC = 7200.0  # Keep staged attachment paths addressable for 2 hours
ALLOWED_WS_ORIGINS_PREFIX = ("chrome-extension://", "extension://")


# ─── Path & token helpers ────────────────────────────────────────────────────

def _profile_accounts_file() -> Path:
    return PROFILE_ACCOUNTS_FILE if PROFILE_ACCOUNTS_FILE is not None else (STATE_DIR / "profile_accounts.json")


def _codex_manual_override_file() -> Path:
    if CODEX_MANUAL_OVERRIDE_FILE is not None:
        return CODEX_MANUAL_OVERRIDE_FILE
    env_override = os.environ.get("WEB_MD_RELAY_MANUAL_OVERRIDE_FILE", "").strip()
    if env_override:
        return Path(env_override).expanduser()
    accounts_root = Path(
        os.environ.get("CODEX_ACCOUNTS_ROOT", str(Path.home() / ".codex-accounts"))
    ).expanduser()
    return accounts_root / "_router_state" / "manual_override.json"


def _codex_quota_cache_file() -> Path:
    if CODEX_QUOTA_CACHE_FILE is not None:
        return CODEX_QUOTA_CACHE_FILE
    env_cache = os.environ.get("WEB_MD_RELAY_QUOTA_CACHE_FILE", "").strip()
    if env_cache:
        return Path(env_cache).expanduser()
    accounts_root = Path(
        os.environ.get("CODEX_ACCOUNTS_ROOT", str(Path.home() / ".codex-accounts"))
    ).expanduser()
    return accounts_root / "_router_state" / "quota_cache.json"


def _codex_quota_exhausted_file() -> Path:
    if CODEX_QUOTA_EXHAUSTED_FILE is not None:
        return CODEX_QUOTA_EXHAUSTED_FILE
    if CODEX_QUOTA_CACHE_FILE is not None:
        return CODEX_QUOTA_CACHE_FILE.parent / "quota_exhausted.json"
    env_ex = os.environ.get("WEB_MD_RELAY_QUOTA_EXHAUSTED_FILE", "").strip()
    if env_ex:
        return Path(env_ex).expanduser()
    accounts_root = Path(
        os.environ.get("CODEX_ACCOUNTS_ROOT", str(Path.home() / ".codex-accounts"))
    ).expanduser()
    return accounts_root / "_router_state" / "quota_exhausted.json"


def read_codex_quota_exhausted(now: float | None = None) -> set[str]:
    """Return lowercase aliases currently holding an unexpired quota_exhausted.json hold."""
    path = _codex_quota_exhausted_file()
    if not path.is_file():
        return set()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    if not isinstance(raw, dict):
        return set()
    cur_now = time.time() if now is None else float(now)
    held: set[str] = set()
    for alias, entry in raw.items():
        if not isinstance(entry, dict):
            continue
        until = entry.get("until")
        if (
            isinstance(until, (int, float))
            and not isinstance(until, bool)
            and cur_now < float(until) <= cur_now + 3600.0
        ):
            clean = str(alias or "").strip().lower()
            if clean:
                held.add(clean)
    return held


def _extract_remaining_quota_pct(entry: dict[str, Any]) -> tuple[float | None, float | None]:
    """Return (remaining_pct, used_pct) from a codex_account_router quota_cache entry."""
    if not isinstance(entry, dict) or entry.get("error"):
        return None, None
    raw_p = entry.get("primary_used_pct")
    if raw_p is None or isinstance(raw_p, bool):
        return None, None
    try:
        used_p = max(0.0, min(100.0, float(raw_p)))
    except (TypeError, ValueError):
        return None, None
    if not (used_p == used_p and abs(used_p) != float("inf")):
        return None, None
    rem_p = max(0.0, 100.0 - used_p)
    used_eff = used_p
    rem_eff = rem_p
    raw_s = entry.get("secondary_used_pct")
    if raw_s is not None and not isinstance(raw_s, bool):
        try:
            used_s = max(0.0, min(100.0, float(raw_s)))
            if used_s == used_s and abs(used_s) != float("inf"):
                rem_eff = min(rem_eff, max(0.0, 100.0 - used_s))
                used_eff = max(used_eff, used_s)
        except (TypeError, ValueError):
            pass
    if entry.get("ordinary_usage_allowed") is False:
        rem_eff = 0.0
    return round(rem_eff, 2), round(used_eff, 2)


def read_codex_quota_cache() -> dict[str, dict[str, Any]]:
    """Read-only snapshot of codex_account_router quota_cache.json keyed by lowercase alias & email."""
    path = _codex_quota_cache_file()
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    entries = raw.get("entries") if isinstance(raw, dict) else None
    if not isinstance(entries, dict):
        return {}
    by_key: dict[str, dict[str, Any]] = {}
    for key_alias, entry in entries.items():
        if not isinstance(entry, dict):
            continue
        rem_pct, used_pct = _extract_remaining_quota_pct(entry)
        if rem_pct is None:
            continue
        rec = {
            "alias": str(entry.get("alias") or key_alias or "").strip() or None,
            "email": str(entry.get("email") or "").strip() or None,
            "remaining_pct": rem_pct,
            "used_pct": used_pct,
            "ordinary_usage_allowed": entry.get("ordinary_usage_allowed"),
            "fetched_at": entry.get("fetched_at"),
        }
        if rec["alias"]:
            by_key[f"alias:{rec['alias'].lower()}"] = rec
        if rec["email"]:
            by_key[f"email:{rec['email'].lower()}"] = rec
    return by_key


def read_codex_manual_override(now: float | None = None) -> dict[str, Any] | None:
    """Read-only view of tui-top / codex_account_router manual_override.json (ignores expired pins)."""
    path = _codex_manual_override_file()
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    alias = str(raw.get("alias") or "").strip()
    if not alias:
        return None
    cur_now = time.time() if now is None else float(now)
    exp_at = raw.get("expires_at")
    if exp_at is not None:
        try:
            if cur_now >= float(exp_at):
                return None
        except (TypeError, ValueError):
            pass
    mode = str(raw.get("mode") or "priority").strip().lower()
    trans = str(raw.get("transition") or "next-gap").strip().lower()
    return {
        "pin_id": raw.get("pin_id"),
        "alias": alias,
        "email": str(raw.get("email") or "").strip() or None,
        "mode": mode if mode in ("priority", "strict") else "priority",
        "transition": trans if trans in ("next-gap", "quiet-window") else "next-gap",
        "until_redeem": bool(raw.get("until_redeem", False)),
        "set_at": raw.get("set_at"),
        "expires_at": exp_at,
        "note": str(raw.get("note") or "").strip(),
    }


def ensure_state_dir() -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(STATE_DIR, 0o700)
    except OSError:
        pass


def load_or_create_token() -> str:
    ensure_state_dir()
    env_tok = os.environ.get("WEB_MD_RELAY_TOKEN", "").strip()
    if env_tok:
        return env_tok
    if TOKEN_FILE.is_file():
        tok = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if tok:
            return tok
    tok = secrets.token_hex(24)
    fd, tmp = tempfile.mkstemp(prefix="token-", dir=STATE_DIR)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(tok + "\n")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, TOKEN_FILE)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return tok


def normalize_local_path(raw: str) -> Path:
    """Convert Windows / WSL UNC paths into native Path for the current OS."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("path must be a nonempty string")
    s = raw.strip()
    if os.name != "nt":
        # Running inside WSL / Linux:
        # 1) \\wsl.localhost\<distro>\path or \\wsl$\<distro>\path -> /path
        m = re.match(r"^(?:\\\\|//)(?:wsl\.localhost|wsl\$)[\\/][^\\/]+([\\/].*)$", s, re.I)
        if m:
            s = m.group(1).replace("\\", "/")
        else:
            # 2) C:\Users\... or C:/Users/... -> /mnt/c/Users/...
            m2 = re.match(r"^([A-Za-z]):[\\/](.*)$", s)
            if m2:
                drive = m2.group(1).lower()
                rest = m2.group(2).replace("\\", "/")
                s = f"/mnt/{drive}/{rest}"
    p = Path(s).expanduser()
    if not p.is_absolute():
        raise ValueError(f"path must be absolute: {raw!r}")
    return p.resolve()


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".relay-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def guess_mime(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in {".md", ".markdown"}:
        # text/plain is universally accepted by both ChatGPT and Gemini file uploaders
        # while preserving the .md filename.
        return "text/plain"
    if ext == ".json":
        return "application/json"
    if ext == ".pdf":
        return "application/pdf"
    if ext in {".txt", ".csv", ".tsv", ".yaml", ".yml", ".tex", ".py", ".log"}:
        return "text/plain"
    mime, _ = mimetypes.guess_type(str(path))
    return mime or "application/octet-stream"


def load_attachments(
    paths: list[str],
    *,
    inline_mode: bool = False,
    stage_fn: Any | None = None,
) -> list[dict[str, Any]]:
    attachments: list[dict[str, Any]] = []
    for raw in paths:
        p = normalize_local_path(raw)
        if not p.is_file():
            raise FileNotFoundError(f"attachment not found: {raw} (resolved: {p})")
        size = p.stat().st_size
        if size > MAX_ATTACHMENT_BYTES:
            raise ValueError(
                f"attachment exceeds {MAX_ATTACHMENT_BYTES // (1024 * 1024)} MB limit: {p.name}"
            )
        mime = guess_mime(p)
        is_text_ext = p.suffix.lower() in {".md", ".markdown", ".txt", ".json", ".yaml", ".yml", ".tex", ".py", ".csv"}
        if not inline_mode and stage_fn is not None and size > INLINE_B64_THRESHOLD_BYTES:
            att_id = stage_fn(p, mime, size)
            attachments.append(
                {
                    "name": p.name,
                    "sourcePath": str(p),
                    "mimeType": mime,
                    "sizeBytes": size,
                    "attId": att_id,
                    "contentBase64": None,
                    "textContent": None,
                }
            )
            continue
        data = p.read_bytes()
        text_preview = data.decode("utf-8", errors="replace") if is_text_ext else None
        attachments.append(
            {
                "name": p.name,
                "sourcePath": str(p),
                "mimeType": mime,
                "sizeBytes": len(data),
                "attId": None,
                "contentBase64": None if inline_mode else base64.b64encode(data).decode("ascii"),
                "textContent": text_preview,
            }
        )
    return attachments


def build_inline_bundle(prompt: str, attachments: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    if prompt.strip():
        parts.append(prompt.strip())
    for att in attachments:
        if att.get("textContent") is None:
            raise ValueError(f"inline mode only supports text/markdown files, got binary: {att['name']}")
        parts.append(f"\n\n===== BEGIN FILE: {att['name']} =====\n{att['textContent']}\n===== END FILE: {att['name']} =====")
    return "".join(parts).strip()


# ─── RFC 6455 WebSocket framing (pure stdlib) ────────────────────────────────

class WebSocketClosed(Exception):
    pass


class WebSocketConnection:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader = reader
        self.writer = writer
        self.closed = False
        self._send_lock = asyncio.Lock()

    async def send_frame(self, opcode: int, payload: bytes) -> None:
        if self.closed:
            raise WebSocketClosed("socket closed")
        async with self._send_lock:
            header = bytearray()
            header.append(0x80 | (opcode & 0x0F))
            length = len(payload)
            if length < 126:
                header.append(length)
            elif length < 65536:
                header.append(126)
                header.extend(struct.pack("!H", length))
            else:
                header.append(127)
                header.extend(struct.pack("!Q", length))
            self.writer.write(bytes(header) + payload)
            await self.writer.drain()

    async def send_json(self, obj: dict[str, Any]) -> None:
        data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        await self.send_frame(0x1, data)

    async def send_pong(self, payload: bytes = b"") -> None:
        await self.send_frame(0xA, payload[:125])

    async def send_ping(self, payload: bytes = b"ka") -> None:
        await self.send_frame(0x9, payload[:125])

    async def close(self, code: int = 1000, reason: str = "") -> None:
        if self.closed:
            return
        self.closed = True
        try:
            body = struct.pack("!H", code) + reason.encode("utf-8")[:120]
            self.writer.write(bytes([0x88, len(body)]) + body)
            await self.writer.drain()
        except OSError:
            pass
        try:
            self.writer.close()
            await self.writer.wait_closed()
        except OSError:
            pass

    async def recv_message(self) -> str:
        """Read one complete WebSocket text message (handling fragmentation & pings)."""
        chunks: list[bytes] = []
        msg_opcode: int | None = None
        while True:
            try:
                head = await self.reader.readexactly(2)
            except (asyncio.IncompleteReadError, ConnectionError, OSError) as exc:
                self.closed = True
                raise WebSocketClosed("EOF") from exc
            b1, b2 = head[0], head[1]
            fin = bool(b1 & 0x80)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", await self.reader.readexactly(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", await self.reader.readexactly(8))[0]
            if length > MAX_HTTP_BODY:
                await self.close(1009, "message too large")
                raise WebSocketClosed("frame too large")
            mask_key = await self.reader.readexactly(4) if masked else b""
            payload = await self.reader.readexactly(length) if length else b""
            if masked and payload:
                payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))

            if opcode == 0x8:  # close
                await self.close(1000)
                raise WebSocketClosed("peer closed")
            if opcode == 0x9:  # ping
                await self.send_pong(payload)
                continue
            if opcode == 0xA:  # pong
                continue

            if opcode in (0x1, 0x2):
                msg_opcode = opcode
                chunks = [payload]
            elif opcode == 0x0:
                if msg_opcode is None:
                    await self.close(1002, "unexpected continuation")
                    raise WebSocketClosed("protocol error")
                chunks.append(payload)
            else:
                await self.close(1002, "unsupported opcode")
                raise WebSocketClosed("unsupported opcode")

            if fin:
                full = b"".join(chunks)
                return full.decode("utf-8", errors="replace")


def derive_new_thread_url(thread_url: str | None, site: str | None = None) -> str:
    """Derive a clean new-chat URL while preserving ChatGPT Project or Gemini Gem/account scope."""
    u = (thread_url or "").split("?")[0].split("#")[0].rstrip("/")
    low = u.lower()
    if (site == "chatgpt") or ("chatgpt.com" in low or "chat.openai.com" in low):
        m_proj = re.match(r"^(https://(?:chatgpt\.com|chat\.openai\.com)/g/[^/]+)(?:/.*)?$", u, re.I)
        if m_proj:
            return f"{m_proj.group(1)}/project"
        return "https://chatgpt.com/"
    if (site == "gemini") or ("gemini.google.com" in low):
        m_gem = re.match(r"^(https://gemini\.google\.com(?:/u/\d+)?/gem/[^/]+)(?:/.*)?$", u, re.I)
        if m_gem:
            return m_gem.group(1)
        m_app = re.match(r"^(https://gemini\.google\.com(?:/u/\d+)?)/(?:app|chat)(?:/.*)?$", u, re.I)
        if m_app:
            return f"{m_app.group(1)}/app"
        return "https://gemini.google.com/app"
    return u or "https://chatgpt.com/"


def build_project_alias(project_name: str, site: str, task_type: str | None = None) -> str:
    """Build standardized '<project>-<code|paper>-<gpt|gemini>' (or '<project>-<gpt|gemini>') alias."""
    raw = Path(project_name.rstrip("\\/")).name if ("/" in project_name or "\\" in project_name) else project_name
    clean = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff._-]+", "-", raw.strip()).strip("-")
    clean = re.sub(r"-+", "-", clean) or "project"
    suffix = "gemini" if site == "gemini" else "gpt"
    tt = (task_type or "").strip().lower()
    if tt in {"code", "paper"}:
        tail = f"-{tt}-{suffix}"
        if clean.lower().endswith(tail):
            return clean
        # Strip trailing bare -gpt / -gemini if present so we don't duplicate
        clean = re.sub(rf"-{suffix}$", "", clean, flags=re.I)
        return f"{clean}{tail}"
    if clean.lower().endswith(f"-{suffix}"):
        return clean
    return f"{clean}-{suffix}"


def _web_model_label(label: str) -> str:
    """Use the same toolbar spelling rules as chrome-extension/chatgpt_model.js."""
    text = unicodedata.normalize("NFKC", label).lower().strip()
    text = re.sub(r"^(?:chat)?gpt[\s_-]*", "", text)
    text = re.sub(r"(?<![.\d])(\d+)[_-](\d+)(?!\d)", r"\1.\2", text)
    return re.sub(r"[-_()\s]+", " ", text).strip()


def normalize_chatgpt_web_model(label: str | None, *, explicit: bool = False) -> str:
    """Migrate requested Pro labels; never rewrite an observed model or a Codex CLI ID."""
    text = str(label or "").strip()
    key = _web_model_label(text)
    if (not key or key == "astra pro" or (not explicit and key == "6 pro")
            or re.search(r"(?<![.\d])6\.[23] (?:astra )?pro\b", key)):
        return CHATGPT_WEB_MODEL
    return text


def _matches_web_model(result: dict[str, Any], expected: str | None) -> bool:
    """Require actual version, family and tier even if an older extension says they match."""
    if not result.get("model_matches", True):
        return False
    if expected != CHATGPT_WEB_MODEL:
        return True
    selection = result.get("model_selection") or result.get("result") or {}
    if (not isinstance(selection, dict) or not selection.get("ok", True)
            or not selection.get("model_matches", True)):
        return False
    labels = [_web_model_label(str(s)) for s in (result.get("model_label"), selection.get("afterModel")) if s]
    expected_version = expected.split()[0]
    return bool(labels) and all(
        re.match(r"^\d+\.\d+ astra pro\b", label)
        and set(re.findall(r"\d+(?:\.\d+)*", label)) == {expected_version}
        and not re.search(r"\b(sol|luna|terra|instant|mini|auto|low|medium|high|standard|light)\b|低|中|(?<!最)高", label)
        for label in labels
    )


def default_model_and_effort_for_site(site: str) -> tuple[str, str]:
    """Default top-tier model & max reasoning effort per web site."""
    if site == "gemini":
        return ("Neon", "max")
    return (CHATGPT_WEB_MODEL, "max")


def is_specific_conversation_url(url: str | None) -> bool:
    u = (url or "").split("?")[0].split("#")[0].rstrip("/").lower()
    if re.match(r"^https://(chatgpt\.com|chat\.openai\.com)(/g/[^/]+)?/c/[^/]+$", u):
        return True
    if re.match(r"^https://gemini\.google\.com(/u/\d+)?/(app|gem/[^/]+)/[^/]+$", u):
        return True
    return False


def assess_model_downgrade(
    *,
    site: str | None,
    expected_model: str | None,
    actual_model_label: str | None,
    turn_model_slug: str | None,
    downgrade_notice: str | None,
    elapsed_sec: float,
    thinking_sec: int | None,
    kind: str = "send",
    had_attachments: bool = False,
    prompt_chars: int = 0,
    min_pro_thinking_sec: int = 180,
    min_pro_elapsed_sec: float = 210.0,
) -> tuple[bool, str | None, str | None]:
    """Detect silent ChatGPT Pro quota cap downgrade (banner, model drift, or suspiciously fast reply).

    Returns (suspected, severity, reason) where severity in {'confirmed', 'suspected_fast_reply', None}.
    """
    notice = str(downgrade_notice or "").strip()
    # Older extensions can include thread-length notices in the quota field.
    thread_limit = re.search(r"(?:对话|会话|聊天)(?:的)?(?:长度|上下文)|(?:maximum length|context length).{0,32}conversation", notice, re.I)
    if notice and (not thread_limit or re.search(r"quota|usage limit|rate limit|降级|模型额度|切换.{0,10}模型", notice, re.I)):
        return (
            True,
            "confirmed",
            f"rate-limit/downgrade banner visible on page: {str(downgrade_notice).strip()[:180]}",
        )

    if (site or "").lower() != "chatgpt":
        return False, None, None

    exp = (expected_model or "").strip()
    expects_pro = bool(re.search(r"\bpro\b", exp, re.I))
    if not expects_pro:
        return False, None, None
    expects_astra = bool(re.search(r"\bastra\b", exp, re.I))
    exp_ver_m = re.search(r"(?<![.\d])(\d+(?:\.\d+)?)(?![.\d])", exp)
    exp_ver = exp_ver_m.group(1) if exp_ver_m else None

    slug = (turn_model_slug or "").strip()
    if slug and not re.search(r"pro", slug, re.I):
        return (
            True,
            "confirmed",
            f"turn_model_slug '{slug}' does not match expected '{exp}' (silent model downgrade)",
        )
    if slug and expects_astra:
        version = re.search(r"(?<![.\d])(\d+)[.\-_](\d+)(?!\d)", slug)
        if ((version and exp_ver and ".".join(version.groups()) != exp_ver)
                or re.search(r"(?:^|[-_\s])(sol|luna|terra|instant|mini|gpt-?5\b|gpt-?6(?![.\-_]\d))", slug, re.I)):
            return (
                True,
                "confirmed",
                f"turn_model_slug '{slug}' drifted away from expected '{exp}' (silent model downgrade)",
            )

    actual = (actual_model_label or "").strip()
    if actual and exp == CHATGPT_WEB_MODEL:
        if not _matches_web_model({"model_label": actual}, exp):
            return True, "confirmed", f"active model_label '{actual}' drifted away from expected '{exp}'"
        actual = exp
    if actual and not re.search(r"\bpro\b", actual, re.I):
        return (
            True,
            "confirmed",
            f"active model_label '{actual}' drifted away from expected '{exp}' (silent model downgrade)",
        )
    if actual and expects_astra and not re.search(r"\bastra\b", actual, re.I):
        return (
            True,
            "confirmed",
            f"active model_label '{actual}' drifted away from expected '{exp}' (silent model downgrade)",
        )
    if actual and exp_ver and not re.search(rf"(?<![.\d]){re.escape(exp_ver)}(?![.\d])", actual):
        return (
            True,
            "confirmed",
            f"active model_label '{actual}' version drifted away from expected '{exp}' (silent model downgrade)",
        )

    if kind == "send":
        if thinking_sec is not None and int(thinking_sec) < int(min_pro_thinking_sec):
            return (
                True,
                "suspected_fast_reply",
                f"expected '{exp}' but model only thought for {int(thinking_sec)}s (< {int(min_pro_thinking_sec)}s); "
                "verify this reply independently. Timing alone does not establish an account limit",
            )
        substantive = had_attachments or (prompt_chars >= 200)
        if thinking_sec is None and substantive and float(elapsed_sec) < float(min_pro_elapsed_sec):
            return (
                True,
                "suspected_fast_reply",
                f"expected '{exp}' on substantive review but completed in only {float(elapsed_sec):.1f}s "
                f"(< {float(min_pro_elapsed_sec):.0f}s) without Pro thinking time; "
                "verify this reply independently. Timing alone does not establish an account limit",
            )

    return False, None, None


GEMINI_LARGE_PAYLOAD_TOKEN_LIMIT_BYTES = int(
    os.environ.get("WEB_MD_RELAY_GEMINI_TOKEN_LIMIT_PAYLOAD_BYTES", str(64 * 1024))
)

_GEMINI_TOKEN_LIMIT_REFUSAL_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Observed Gemini Web silent token-limit / context-overflow canned fallbacks
    re.compile(
        r"我只是一个(?:大型)?(?:文本|文字)\s*(?:ai|人工智能|模型|助手).{0,32}"
        r"(?:理解不了|不具备|无法|不能|没法|帮不上|帮上忙|帮到你|帮不到|回答|协助|处理)",
        re.IGNORECASE,
    ),
    re.compile(
        r"我只是一个语言模型.{0,24}不具备这方面的(?:信息|能力)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bi(?:'m| am)\s+(?:just\s+|only\s+)?a\s+text(?:-based)?\s+(?:ai|model|assistant)\b"
        r".{0,80}\b(?:can't|cannot|unable|don't have the ability|not able|won't be able)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bi(?:'m| am)\s+having\s+(?:a\s+)?(?:hard|difficult|trouble)\s+time\s+"
        r"(?:fulfilling|processing|completing|handling|answering)\b",
        re.IGNORECASE,
    ),
)

_GEMINI_REFUSAL_PATTERNS: tuple[re.Pattern[str], ...] = (
    *_GEMINI_TOKEN_LIMIT_REFUSAL_PATTERNS,
    re.compile(
        r"(?:我只是|我是|身为)(?:一个)?(?:大型)?(?:文本|文字|语言|对话)?\s*(?:ai|人工智能|语言模型|模型|助手).{0,36}"
        r"(?:理解不了|不具备|无法|不能|没法|没办法|帮不上|帮上忙|帮到你|帮不到|回答|协助|处理|超出.{0,12}(?:用途|能力|范围)|办不到|做不到)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:我(?:目前|现在|暂时)?(?:还)?(?:无法|不能|没法|没办法)(?:提供这方面的帮助|提供相关帮助|回答|协助|帮到你|帮上忙|处理|办到|做到)|请恕我爱莫能助)"
        r".{0,24}(?:因为)?(?:我只是|我是|身为)(?:一个)?(?:大型)?(?:文本|文字|语言|人工智能|ai)?(?:语言)?模型",
        re.IGNORECASE,
    ),
    re.compile(
        r"由于(?:程序)?代码的局限.{0,20}(?:无法|不能|没法|没办法|办不到|做不到|没法办到)",
        re.IGNORECASE,
    ),
    re.compile(
        r"作为(?:一个)?(?:大型)?(?:人工智能|ai|文本|语言)模型.{0,30}"
        r"(?:无法|不能|没法|没办法|帮不上|帮上忙|帮到你|帮不到|回答|协助|提供)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:很?抱歉|对不起)[，,\s]*(?:我)?(?:目前|现在|暂时)?(?:还)?(?:无法|不能|没法|没办法)"
        r"(?:回答|协助|提供|帮助|处理|完成|帮上忙|帮到你|满足)",
        re.IGNORECASE,
    ),
    re.compile(
        r"我(?:目前|现在|暂时)?(?:还)?(?:无法|不能|没法)"
        r"(?:回答这个问题|回答该问题|回答你的问题|回答|协助处理|帮你|帮上忙|帮到你|为您提供帮助|处理这个请求)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:理解不了这个问题|没法帮上忙|在这方面没法帮到你|在这方面无法帮到你|无法回答这个问题|暂时无法回答|我无法为你提供这方面的帮助)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:出了点|出现了?(?:一点|一些)?)问题[，,。\s]*(?:请稍后重试|请重试)?$",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bi(?:'m| am)\s+(?:just\s+|only\s+)?a\s+(?:large\s+)?(?:text(?:-based)?\s+)?(?:ai|language\s+model)\b"
        r".{0,80}\b(?:can't|cannot|unable|don't have the ability|not able|won't be able)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bas\s+an?\s+(?:large\s+)?(?:text(?:-based)?\s+)?(?:ai|language\s+model)\b"
        r".{0,80}\b(?:can't|cannot|unable|not able|won't be able)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:sorry|i apologize)[,.\s]+i\s+(?:can't|cannot|'m unable to|am unable to)\s+"
        r"(?:help|assist|answer|respond|fulfill|process)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bi\s+(?:can't|cannot|am unable to|'m unable to|am not able to|'m not able to)\s+"
        r"(?:help|assist|answer|respond|fulfill)\s+(?:you\s+)?(?:with\s+)?(?:that|this|your request|this question)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bsomething\s+went\s+wrong\.?(?:\s+please\s+try\s+again\.?)?$",
        re.IGNORECASE,
    ),
)


def classify_gemini_refusal(
    *,
    site: str | None,
    markdown: str | None,
    max_refusal_chars: int = 420,
    payload_bytes: int = 0,
) -> tuple[bool, str | None, str | None]:
    """Detect and classify short Gemini Web refusals without false-positiving real reviews.

    Returns ``(refused, kind, reason)`` where ``kind`` is:
    - ``"token_limit_likely"``: canned text-AI / capability / hard-time fallback (e.g.
      *'我只是一个文本 AI，在这方面没法帮到你。'* or *'I'm having a hard time fulfilling your request.'*)
      or a blanket refusal triggered on an oversized payload (>= 64 KB). Typically indicates Gemini
      hit its context/token limit; route directly to ChatGPT (6.3 Astra Pro) without 24h-banning the profile.
    - ``"account_blanket_refusal"``: account-level blanket refusal on a small/normal prompt; cool the
      Gemini profile for 24h and fail over to an alternate Gemini profile (or ChatGPT if none remain).
    """
    if (site or "").lower() != "gemini":
        return False, None, None
    raw = str(markdown or "").strip()
    if not raw:
        return False, None, None
    compact = re.sub(r"\s+", " ", raw).strip()
    if len(compact) > max_refusal_chars:
        return False, None, None
    has_rich_md = any(tok in raw for tok in ("\n## ", "\n### ", "\n| ", "```"))
    if has_rich_md and len(compact) > 160:
        return False, None, None
    for pat in _GEMINI_TOKEN_LIMIT_REFUSAL_PATTERNS:
        if pat.search(compact):
            return (
                True,
                "token_limit_likely",
                f"Gemini returned likely token-limit / text-AI refusal ({len(compact)} chars): {compact[:160]}",
            )
    for pat in _GEMINI_REFUSAL_PATTERNS:
        if pat.search(compact):
            if payload_bytes >= GEMINI_LARGE_PAYLOAD_TOKEN_LIMIT_BYTES:
                return (
                    True,
                    "token_limit_likely",
                    f"Gemini returned blanket refusal on large payload ({payload_bytes} bytes, "
                    f"{len(compact)} chars; likely token limit): {compact[:160]}",
                )
            return (
                True,
                "account_blanket_refusal",
                f"Gemini returned blanket refusal ({len(compact)} chars): {compact[:160]}",
            )
    return False, None, None


def assess_gemini_refusal(
    *,
    site: str | None,
    markdown: str | None,
    max_refusal_chars: int = 420,
    payload_bytes: int = 0,
) -> tuple[bool, str | None]:
    """Backward-compatible wrapper around :func:`classify_gemini_refusal`."""
    refused, _kind, reason = classify_gemini_refusal(
        site=site,
        markdown=markdown,
        max_refusal_chars=max_refusal_chars,
        payload_bytes=payload_bytes,
    )
    return refused, reason


_SANDBOX_MD_LINK_RE = re.compile(
    r"\[[^\]]{1,240}\]\(\s*sandbox:/mnt/data/([^)\s#?]+)[^)]*\)",
    re.IGNORECASE,
)
_SANDBOX_BARE_LINK_RE = re.compile(
    r"(?<![A-Za-z0-9_])sandbox:/mnt/data/([A-Za-z0-9_\u4e00-\u9fff.\-()]+\."
    r"(?:md|zip|tex|csv|tsv|json|txt|py|pdf|docx|xlsx|tar\.gz|tgz))\b",
    re.IGNORECASE,
)
_FENCED_CODE_RE = re.compile(r"```[\s\S]*?```")
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")


def _normalize_attachment_basename(raw: str | None) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    s = re.sub(r"^打开\s+", "", s)
    s = re.sub(r"\s+的预览$", "", s)
    s = re.sub(r"^(?:preview|download)\s+", "", s, flags=re.IGNORECASE)
    s = s.split("?")[0].split("#")[0].replace("\\", "/").rsplit("/", 1)[-1].strip()
    s = re.sub(r"\(\d+\)(?=\.[a-z0-9]{1,8}$)", "", s, flags=re.IGNORECASE)
    return s.lower()


_INLINE_VISUAL_SOURCES = frozenset(
    {
        "inline_data_svg",
        "inline_dom_svg",
        "inline_canvas_png",
        "inline_data_img",
        "inline_remote_img",
        "iframe_svg",
        "iframe_html",
        "iframe_canvas_png",
    }
)


def assess_broken_download_links(
    *,
    site: str | None,
    markdown: str | None,
    downloaded_files: list[dict[str, Any]] | None = None,
    extension_failed_downloads: list[dict[str, Any]] | None = None,
    uploaded_filenames: list[str] | None = None,
    download_attachments: bool = True,
) -> list[dict[str, str]]:
    """Detect broken/un-downloadable attachment links in a ChatGPT (or extension-reported) reply.

    Excludes:
    - user-uploaded input filenames echoed back in ChatGPT citation cards,
    - files that actually downloaded successfully, and
    - ``sandbox:/mnt/data/...`` paths merely quoted inside fenced or inline code spans.
    """
    if not download_attachments:
        return []
    uploaded_set = {
        _normalize_attachment_basename(name)
        for name in (uploaded_filenames or [])
        if _normalize_attachment_basename(name)
    }
    downloaded_set = set()
    for item in (downloaded_files or []):
        if not isinstance(item, dict):
            continue
        if item.get("source") in _INLINE_VISUAL_SOURCES:
            continue
        bn = _normalize_attachment_basename(item.get("filename"))
        if bn:
            downloaded_set.add(bn)

    failed: list[dict[str, str]] = []
    seen_keys: set[str] = set()

    def _add_failed(filename: str, reason: str) -> None:
        clean_name = str(filename or "").strip() or "attachment"
        key = _normalize_attachment_basename(clean_name) or clean_name.lower()
        if key in uploaded_set or key in downloaded_set or key in seen_keys:
            return
        seen_keys.add(key)
        failed.append({"filename": clean_name, "reason": str(reason or "download_failed")})

    for item in (extension_failed_downloads or []):
        if isinstance(item, dict):
            _add_failed(str(item.get("filename") or ""), str(item.get("reason") or "download_failed"))

    if (site or "").lower() == "chatgpt" and markdown:
        prose = _INLINE_CODE_RE.sub(" ", _FENCED_CODE_RE.sub("\n", str(markdown)))
        for m in _SANDBOX_MD_LINK_RE.finditer(prose):
            raw_path = m.group(1)
            fn = raw_path.replace("\\", "/").rsplit("/", 1)[-1]
            _add_failed(fn, "dead_sandbox_link_in_markdown")
        for m in _SANDBOX_BARE_LINK_RE.finditer(prose):
            raw_path = m.group(1)
            fn = raw_path.replace("\\", "/").rsplit("/", 1)[-1]
            _add_failed(fn, "dead_sandbox_link_in_markdown")

    return failed


_PROMPT_REPO_URL_RE = re.compile(
    r"https?://(?:www\.)?(?:github\.com|gitlab\.com|bitbucket\.org|gitee\.com|codeberg\.org|huggingface\.co)/[^\s)\]>]+",
    re.IGNORECASE,
)
_SSH_GIT_REMOTE_RE = re.compile(r"^(?:ssh://)?(?:[^@\s]+@)?([A-Za-z0-9.-]+)(?::\d+)?[:/]([^/\s]+/[^\s]+?)(?:\.git)?/?$")
_SKIP_REPO_DISCOVERY_MARKERS = ("/.gemini/antigravity/brain/", "/.aris/")


def sanitize_git_remote_url(raw_url: str | None) -> str | None:
    """Normalize a Git remote URL to a clean credential-free HTTPS URL, or None for local paths."""
    raw = str(raw_url or "").strip()
    if not raw:
        return None
    if raw.startswith(("http://", "https://")):
        parsed = urllib.parse.urlsplit(raw)
        host = parsed.hostname or ""
        if not host or "." not in host:
            return None
        path = parsed.path.rstrip("/")
        if path.endswith(".git"):
            path = path[:-4]
        if not path or path == "/":
            return None
        scheme = "https" if parsed.scheme.lower() == "https" else parsed.scheme.lower()
        port_part = f":{parsed.port}" if parsed.port and parsed.port not in (80, 443) else ""
        return f"{scheme}://{host}{port_part}{path}"
    if raw.startswith(("file://", "/", "./", "../")):
        return None
    m = _SSH_GIT_REMOTE_RE.match(raw)
    if m:
        host, repo_path = m.group(1), m.group(2).rstrip("/")
        if "." not in host or not repo_path:
            return None
        return f"https://{host}/{repo_path}"
    return None


def detect_git_repo_context(candidate_paths: list[str | Path]) -> dict[str, Any] | None:
    """Discover clean Git repository metadata (HTTPS URL, branch, commit SHA, push status) from local paths."""
    checked_dirs: set[str] = set()
    for raw in candidate_paths:
        if not raw:
            continue
        try:
            p = normalize_local_path(str(raw))
        except Exception:
            continue
        p_posix = p.as_posix().lower()
        if any(marker in p_posix for marker in _SKIP_REPO_DISCOVERY_MARKERS):
            continue
        cur = p if p.is_dir() else p.parent
        while cur and not cur.exists() and cur != cur.parent:
            cur = cur.parent
        if not cur or not cur.exists():
            continue
        dir_key = str(cur)
        if dir_key in checked_dirs:
            continue
        checked_dirs.add(dir_key)
        try:
            top = subprocess.run(
                ["git", "-C", dir_key, "rev-parse", "--show-toplevel"],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
            if top.returncode != 0 or not top.stdout.strip():
                continue
            repo_root = top.stdout.strip()
            rem = subprocess.run(
                ["git", "-C", repo_root, "remote", "get-url", "origin"],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
            url = sanitize_git_remote_url(rem.stdout if rem.returncode == 0 else "")
            if not url:
                continue
            br = subprocess.run(
                ["git", "-C", repo_root, "rev-parse", "--abbrev-ref", "HEAD"],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
            sha = subprocess.run(
                ["git", "-C", repo_root, "rev-parse", "--short=12", "HEAD"],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
            branch = br.stdout.strip() if br.returncode == 0 and br.stdout.strip() else "HEAD"
            commit = sha.stdout.strip() if sha.returncode == 0 and sha.stdout.strip() else ""
            # Fast offline check whether local HEAD matches local tracking ref origin/<branch>
            unpushed_hint = False
            if branch and branch != "HEAD" and commit:
                full_head = subprocess.run(
                    ["git", "-C", repo_root, "rev-parse", "HEAD"],
                    capture_output=True,
                    text=True,
                    timeout=2.0,
                    check=False,
                )
                ref_chk = subprocess.run(
                    ["git", "-C", repo_root, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}"],
                    capture_output=True,
                    text=True,
                    timeout=2.0,
                    check=False,
                )
                if ref_chk.returncode != 0 or (
                    full_head.returncode == 0 and ref_chk.stdout.strip() != full_head.stdout.strip()
                ):
                    unpushed_hint = True
            return {
                "repo_url": url,
                "branch": branch,
                "commit": commit,
                "unpushed_hint": unpushed_hint,
            }
        except Exception:
            continue
    return None


def maybe_prepend_repo_context(
    prompt: str,
    *,
    candidate_paths: list[str | Path],
    has_attachments: bool = False,
    enabled: bool = True,
) -> tuple[str, dict[str, Any] | None, bool]:
    """Automatically prepend a crisp 1-line Git repository header if the prompt omits a repo URL."""
    if not enabled:
        return prompt, None, False
    stripped = (prompt or "").strip()
    # Never clutter tiny handshake/ack turns ("就绪", "ok", "继续") that carry no files
    if not has_attachments and len(stripped) < 25:
        return prompt, None, False
    if _PROMPT_REPO_URL_RE.search(stripped):
        return prompt, None, False
    ctx = detect_git_repo_context(candidate_paths)
    if not ctx:
        return prompt, None, False
    parts = [f"Repo: {ctx['repo_url']}"]
    if ctx.get("branch"):
        parts.append(f"branch: {ctx['branch']}")
    if ctx.get("commit"):
        parts.append(f"commit: {ctx['commit']}")
    suffix = (
        " (note: local HEAD may be ahead of origin; treat attached files as authoritative)"
        if ctx.get("unpushed_hint")
        else ""
    )
    header = f"[Repository Context: {' | '.join(parts)}{suffix}]"
    new_prompt = f"{header}\n\n{prompt}" if stripped else header
    return new_prompt, ctx, True


_TEXT_ATTACHMENT_SUFFIXES = {
    ".md", ".markdown", ".txt", ".rst", ".tex", ".json", ".yaml", ".yml", ".toml", ".py", ".sh",
}


def _is_skipped_artifact_path(raw: str | Path | None) -> bool:
    """Return True if raw points inside an Antigravity brain/ or .aris/ scratch directory."""
    if not raw:
        return False
    try:
        p_posix = normalize_local_path(str(raw)).as_posix().lower()
    except Exception:
        p_posix = str(raw).replace("\\", "/").lower()
    return any(marker in p_posix for marker in _SKIP_REPO_DISCOVERY_MARKERS)


def _attachments_contain_repo_url(md_files: list[str], *, max_bytes_per_file: int = 262144) -> bool:
    """Inspect attached text/Markdown files for an explicit Git repository URL."""
    for raw in md_files:
        if not raw:
            continue
        try:
            p = normalize_local_path(str(raw))
        except Exception:
            continue
        if p.suffix.lower() not in _TEXT_ATTACHMENT_SUFFIXES or not p.is_file():
            continue
        try:
            with p.open("rb") as fh:
                chunk = fh.read(max_bytes_per_file)
            text = chunk.decode("utf-8", errors="ignore")
        except Exception:
            continue
        if _PROMPT_REPO_URL_RE.search(text):
            return True
    return False


def validate_repo_context_guard(
    *,
    prompt: str,
    md_files: list[str],
    output_md: str | None,
    explicit_repo_dir: str | None,
    repo_context: dict[str, Any] | None,
    include_repo_context: bool,
    has_attachments: bool,
    review_root: Path | None,
) -> str | None:
    """Fail closed when sending scratch/brain artifacts without repo_dir or any repo URL.

    Returns an optional non-blocking warning string (e.g. when local HEAD is ahead of origin),
    or raises ``ValueError`` before queuing/sending when repo context would otherwise be silently dropped.
    """
    if not include_repo_context or review_root is not None:
        return None
    stripped = (prompt or "").strip()
    has_explicit_url = bool(_PROMPT_REPO_URL_RE.search(stripped)) or _attachments_contain_repo_url(md_files)
    if explicit_repo_dir and repo_context is None and not has_explicit_url:
        raise ValueError(
            f"Explicit repo_dir={explicit_repo_dir!r} did not resolve to a Git repository with a valid "
            "origin remote, and neither prompt nor attached files contain a repository URL. "
            "Pass the project Git root in repo_dir, include the GitHub/GitLab URL explicitly, "
            "or pass include_repo_context=false for non-repository documents."
        )
    if repo_context is not None:
        if repo_context.get("unpushed_hint"):
            branch = repo_context.get("branch") or "HEAD"
            commit = repo_context.get("commit") or ""
            return (
                f"Local HEAD ({branch}@{commit}) appears ahead of origin/{branch}; "
                "push committed changes so the web reviewer can inspect the latest remote commits."
            )
        return None
    if has_explicit_url:
        return None
    has_skipped_artifact = any(_is_skipped_artifact_path(p) for p in [*md_files, output_md] if p)
    if has_skipped_artifact and not explicit_repo_dir and (has_attachments or len(stripped) >= 120):
        raise ValueError(
            "Refusing to send artifact/scratch document(s) without repository context: "
            "input/output files live under a skipped artifact directory (e.g. .gemini/antigravity/brain/), "
            "repo_dir was omitted, and neither prompt nor attached files contain a Git repository URL. "
            "Fix by: (1) saving project plans inside your project Git repo and pushing HEAD, "
            "(2) passing repo_dir='<project_root>', "
            "(3) including the GitHub/GitLab repo URL + branch + pushed commit SHA (plus original conception, "
            "verbatim external data/video URLs, and concrete prior-work contrasts for fresh-thread plans), OR "
            "(4) passing include_repo_context=false explicitly ONLY for genuinely non-repository documents."
        )
    return None


# ─── Relay State & Job Manager ───────────────────────────────────────────────

@dataclass
class RelayJob:
    job_id: str
    kind: str  # "send" | "read_last"
    state: str  # queued | dispatching | sending | generating | waiting_human | done | error | cancelled
    created_at: float
    updated_at: float
    target: dict[str, Any]
    prompt: str
    mode: str
    attachment_paths: list[str]
    output_md: str
    timeout_sec: float
    stable_sec: float
    include_frontmatter: bool = False
    download_attachments: bool = False
    attachments_dir: str | None = None
    all_turns: bool = False
    last_n_turns: int | None = None
    turn_index: int | None = None
    reload: bool = False
    scroll_to_bottom: bool = True
    turns_count: int | None = None
    user_turns_count: int | None = None
    assistant_turns_count: int | None = None
    scroll_debug: dict[str, Any] | None = None
    reloaded: bool = False
    tab_id: int | None = None
    thread_url: str | None = None
    site: str | None = None
    client_id: str | None = None
    expected_model: str | None = None
    select_effort: str | None = None
    model_label: str | None = None
    turn_model_slug: str | None = None
    thinking_sec: int | None = None
    downgrade_notice: str | None = None
    model_downgrade_suspected: bool = False
    model_downgrade_severity: str | None = None  # "confirmed" | "suspected_fast_reply" | None
    model_downgrade_reason: str | None = None
    refusal_suspected: bool = False
    refusal_kind: str | None = None  # "token_limit_likely" | "hidden_tab_refusal" | "account_blanket_refusal" | None
    refusal_reason: str | None = None
    tab_hidden_at_submit: bool | None = None
    stream_stalled: bool = False
    stream_stall_reason: str | None = None
    auto_failover: bool = True
    auto_failover_used: bool = False
    failover_from_client_id: str | None = None
    failover_from_site: str | None = None
    fallback_site: str | None = None  # e.g. "chatgpt" when Gemini hits token limit / has no healthy backup
    alternate_profiles: list[str] = field(default_factory=list)
    failover_recommended: bool = False
    auto_retry_broken_downloads: bool = True
    attachment_download_failed: bool = False
    failed_downloads: list[dict[str, Any]] = field(default_factory=list)
    backup_link_requested: bool = False
    repo_context: dict[str, Any] | None = None
    repo_context_injected: bool = False
    repo_context_warning: str | None = None
    in_place_model_upgraded: bool = False
    delivery_mode: str | None = None
    phase_detail: str = ""
    waiting_reason: str | None = None
    current_chars: int = 0
    error: str | None = None
    error_code: str | None = None
    thread_limit_reached: bool = False
    suggested_new_thread_url: str | None = None
    response_chars: int = 0
    response_preview: str = ""
    response_sha256: str | None = None
    downloaded_attachments: list[dict[str, Any]] = field(default_factory=list)
    meta_path: str | None = None
    finished_at: float | None = None
    _event: asyncio.Event = field(default_factory=asyncio.Event, repr=False, compare=False)
    _retry_selection: bool = field(default=False, repr=False, compare=False)
    _retried_selection: bool = field(default=False, repr=False, compare=False)
    _payload_attachments: list[dict[str, Any]] = field(default_factory=list, repr=False, compare=False)
    _payload_bytes: int = field(default=0, repr=False, compare=False)
    _review_root: Path | None = field(default=None, repr=False, compare=False)
    _review_pin: tuple[str, str, str] | None = field(default=None, repr=False, compare=False)
    _pre_send_is_fresh: bool = field(default=False, repr=False, compare=False)
    _explicit_expected_model: bool = field(default=False, repr=False, compare=False)
    _failover_attempted: bool = field(default=False, repr=False, compare=False)
    _failover_next_client_id: str | None = field(default=None, repr=False, compare=False)
    _failover_next_site: str | None = field(default=None, repr=False, compare=False)
    _failover_next_reason: str | None = field(default=None, repr=False, compare=False)
    _backup_link_attempted: bool = field(default=False, repr=False, compare=False)
    _backup_link_pending: bool = field(default=False, repr=False, compare=False)
    _backup_link_prompt: str = field(default="", repr=False, compare=False)
    _saved_primary_markdown: str | None = field(default=None, repr=False, compare=False)
    _saved_primary_thoughts: str | None = field(default=None, repr=False, compare=False)
    _saved_primary_downloads: list[dict[str, Any]] = field(default_factory=list, repr=False, compare=False)
    _saved_primary_download_debug: list[dict[str, Any]] = field(default_factory=list, repr=False, compare=False)
    _saved_primary_meta: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    def to_public(self) -> dict[str, Any]:
        now = time.time()
        elapsed = round((self.finished_at or now) - self.created_at, 1)
        return {
            "job_id": self.job_id,
            "kind": self.kind,
            "state": self.state,
            "done": self.state in {"done", "error", "cancelled"},
            "site": self.site,
            "tab_id": self.tab_id,
            "thread_url": self.thread_url,
            "client_id": self.client_id,
            "expected_model": self.expected_model,
            "select_effort": self.select_effort,
            "model_label": self.model_label,
            "turn_model_slug": self.turn_model_slug,
            "thinking_sec": self.thinking_sec,
            "downgrade_notice": self.downgrade_notice,
            "model_downgrade_suspected": self.model_downgrade_suspected,
            "model_downgrade_severity": self.model_downgrade_severity,
            "model_downgrade_reason": self.model_downgrade_reason,
            "refusal_suspected": self.refusal_suspected,
            "refusal_kind": self.refusal_kind,
            "refusal_reason": self.refusal_reason,
            "tab_hidden_at_submit": self.tab_hidden_at_submit,
            "stream_stalled": self.stream_stalled,
            "stream_stall_reason": self.stream_stall_reason,
            "auto_failover": self.auto_failover,
            "auto_failover_used": self.auto_failover_used,
            "failover_from_client_id": self.failover_from_client_id,
            "failover_from_site": self.failover_from_site,
            "fallback_site": self.fallback_site,
            "alternate_profiles": self.alternate_profiles,
            "failover_recommended": self.failover_recommended,
            "auto_retry_broken_downloads": self.auto_retry_broken_downloads,
            "attachment_download_failed": self.attachment_download_failed,
            "failed_downloads": self.failed_downloads,
            "backup_link_requested": self.backup_link_requested,
            "repo_context": self.repo_context,
            "repo_context_injected": self.repo_context_injected,
            "repo_context_warning": self.repo_context_warning,
            "in_place_model_upgraded": self.in_place_model_upgraded,
            "target": self.target,
            "mode": self.mode,
            "delivery_mode": self.delivery_mode,
            "attachment_paths": self.attachment_paths,
            "download_attachments": self.download_attachments,
            "attachments_dir": self.attachments_dir,
            "all_turns": self.all_turns,
            "last_n_turns": self.last_n_turns,
            "turn_index": self.turn_index,
            "reload": self.reload,
            "scroll_to_bottom": self.scroll_to_bottom,
            "turns_count": self.turns_count,
            "user_turns_count": self.user_turns_count,
            "assistant_turns_count": self.assistant_turns_count,
            "scroll_debug": self.scroll_debug,
            "reloaded": self.reloaded,
            "downloaded_attachments": self.downloaded_attachments,
            "output_md": self.output_md,
            "meta_path": self.meta_path,
            "elapsed_sec": elapsed,
            "timeout_sec": self.timeout_sec,
            "phase_detail": self.phase_detail,
            "waiting_reason": self.waiting_reason,
            "current_chars": self.current_chars,
            "response_chars": self.response_chars,
            "response_preview": self.response_preview,
            "response_sha256": self.response_sha256,
            "error": self.error,
            "error_code": self.error_code,
            "thread_limit_reached": self.thread_limit_reached,
            "suggested_new_thread_url": self.suggested_new_thread_url,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "finished_at": self.finished_at,
        }


@dataclass
class ExtClient:
    client_id: str
    ws: WebSocketConnection
    info: dict[str, Any]
    connected_at: float
    last_seen: float
    tabs: list[dict[str, Any]] = field(default_factory=list)


class RelayHub:
    def __init__(self, token: str) -> None:
        self.token = token
        self.started_at = time.time()
        self.ext_clients: dict[str, ExtClient] = {}
        self.ext_info: dict[str, Any] = {}
        self.ext_connected_at: float | None = None
        self.ext_last_seen: float | None = None
        self.tabs: list[dict[str, Any]] = []
        self.bindings: dict[str, dict[str, Any]] = self._load_bindings()
        self.profile_cooldowns: dict[str, dict[str, Any]] = self._load_profile_cooldowns()
        self.profile_accounts: dict[str, dict[str, Any]] = self._load_profile_accounts()
        self.jobs: dict[str, RelayJob] = {}
        self._load_persisted_jobs()
        self._dispatches: dict[str, tuple[RelayJob, asyncio.Event]] = {}
        self._pending_rpc: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._job_tasks: dict[str, asyncio.Task[None]] = {}
        self._job_clients: dict[str, str] = {}
        self._staged_attachments: dict[str, dict[str, Any]] = {}
        self._profile_models: dict[tuple[str, str], set[str]] = {}
        self._profile_missing_models: dict[tuple[str, str], set[str]] = {}
        self._seed_profile_models_from_bindings()

    def stage_attachment(self, path: Path, mime_type: str, size_bytes: int) -> str:
        now = time.time()
        expired = [
            k for k, v in self._staged_attachments.items()
            if now - float(v.get("created_at") or 0.0) > STAGED_ATTACHMENT_TTL_SEC
        ]
        for k in expired:
            self._staged_attachments.pop(k, None)
        att_id = uuid.uuid4().hex[:20]
        self._staged_attachments[att_id] = {
            "path": path,
            "name": path.name,
            "mimeType": mime_type,
            "sizeBytes": size_bytes,
            "created_at": now,
        }
        return att_id

    def get_staged_attachment(self, att_id: str) -> dict[str, Any] | None:
        entry = self._staged_attachments.get(att_id)
        if not entry:
            return None
        if time.time() - float(entry.get("created_at") or 0.0) > STAGED_ATTACHMENT_TTL_SEC:
            self._staged_attachments.pop(att_id, None)
            return None
        return entry

    def _load_profile_cooldowns(self) -> dict[str, dict[str, Any]]:
        if PROFILE_COOLDOWNS_FILE.is_file():
            try:
                data = json.loads(PROFILE_COOLDOWNS_FILE.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    now = time.time()
                    return {
                        k: v for k, v in data.items()
                        if isinstance(v, dict) and float(v.get("expires_at") or 0.0) > now
                        and not (v.get("site") == "chatgpt" and v.get("severity") == "suspected_fast_reply")
                    }
            except (OSError, ValueError):
                pass
        return {}

    def _save_profile_cooldowns(self) -> None:
        ensure_state_dir()
        now = time.time()
        live = {
            k: v for k, v in self.profile_cooldowns.items()
            if isinstance(v, dict) and float(v.get("expires_at") or 0.0) > now
        }
        self.profile_cooldowns = live
        atomic_write_text(PROFILE_COOLDOWNS_FILE, json.dumps(live, ensure_ascii=False, indent=2) + "\n")

    @staticmethod
    def _cooldown_key(client_id: str, site: str) -> str:
        return f"{client_id}::{site.lower()}"

    def mark_profile_cooldown(
        self,
        client_id: str | None,
        site: str | None,
        *,
        reason: str = "model_downgrade",
        severity: str | None = None,
        duration_sec: float = DEFAULT_PROFILE_COOLDOWN_SEC,
    ) -> None:
        if not client_id or not site:
            return
        if site.lower() == "chatgpt" and severity == "suspected_fast_reply":
            return
        now = time.time()
        self.profile_cooldowns[self._cooldown_key(client_id, site)] = {
            "client_id": client_id,
            "site": site.lower(),
            "reason": reason,
            "severity": severity,
            "marked_at": now,
            "expires_at": now + max(60.0, float(duration_sec)),
        }
        self._save_profile_cooldowns()

    def get_profile_cooldown(self, client_id: str, site: str | None) -> dict[str, Any] | None:
        if not client_id or not site:
            return None
        rec = self.profile_cooldowns.get(self._cooldown_key(client_id, site))
        if not isinstance(rec, dict):
            return None
        if float(rec.get("expires_at") or 0.0) <= time.time():
            self.profile_cooldowns.pop(self._cooldown_key(client_id, site), None)
            return None
        return rec

    def clear_profile_cooldown(self, client_id: str, site: str | None = None) -> int:
        if not client_id:
            return 0
        removed = 0
        if site:
            if self.profile_cooldowns.pop(self._cooldown_key(client_id, site), None) is not None:
                removed = 1
        else:
            prefix = f"{client_id}::"
            keys = [k for k in list(self.profile_cooldowns.keys()) if k.startswith(prefix)]
            for k in keys:
                self.profile_cooldowns.pop(k, None)
                removed += 1
        if removed:
            self._save_profile_cooldowns()
        return removed

    def _load_profile_accounts(self) -> dict[str, dict[str, Any]]:
        path = _profile_accounts_file()
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    out: dict[str, dict[str, Any]] = {}
                    for cid, rec in data.items():
                        cid_s = str(cid or "").strip()
                        if not cid_s or not isinstance(rec, dict):
                            continue
                        alias_s = str(rec.get("alias") or "").strip() or None
                        email_s = str(rec.get("email") or "").strip() or None
                        if not alias_s and not email_s:
                            continue
                        out[cid_s] = {
                            "alias": alias_s,
                            "email": email_s,
                            "chatgpt_web_enabled": bool(rec.get("chatgpt_web_enabled", True)),
                            "updated_at": rec.get("updated_at"),
                        }
                    return out
            except (OSError, ValueError):
                pass
        return {}

    def _save_profile_accounts(self) -> None:
        path = _profile_accounts_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, json.dumps(self.profile_accounts, ensure_ascii=False, indent=2) + "\n")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    def _resolve_profile_client_id(self, client_id_or_alias: str) -> str:
        raw = str(client_id_or_alias or "").strip()
        if not raw:
            raise ValueError("client_id (or bound tab alias) is required")
        b = self.bindings.get(raw)
        if isinstance(b, dict) and str(b.get("client_id") or "").strip():
            return str(b["client_id"]).strip()
        return raw

    def set_profile_account(
        self,
        client_id_or_alias: str,
        account_alias: str | None = None,
        *,
        email: str | None = None,
        chatgpt_web_enabled: bool = True,
        clear: bool = False,
    ) -> dict[str, Any]:
        cid = self._resolve_profile_client_id(client_id_or_alias)
        if clear:
            removed = self.profile_accounts.pop(cid, None) is not None
            if removed:
                self._save_profile_accounts()
            return {
                "ok": True,
                "cleared": removed,
                "client_id": cid,
                "profile_accounts": self.profile_accounts,
            }
        alias_s = str(account_alias or "").strip() or None
        email_s = str(email or "").strip() or None
        if not alias_s and not email_s:
            raise ValueError("account_alias or email is required (or pass clear=true)")
        # Maintain 1:1 mapping per account alias / email across Chrome profiles
        for other_cid in list(self.profile_accounts.keys()):
            if other_cid == cid:
                continue
            other = self.profile_accounts[other_cid]
            same_alias = bool(alias_s and other.get("alias") and str(other["alias"]).lower() == alias_s.lower())
            same_email = bool(email_s and other.get("email") and str(other["email"]).lower() == email_s.lower())
            if same_alias or same_email:
                self.profile_accounts.pop(other_cid, None)
        rec = {
            "alias": alias_s,
            "email": email_s,
            "chatgpt_web_enabled": bool(chatgpt_web_enabled),
            "updated_at": time.time(),
        }
        self.profile_accounts[cid] = rec
        # Re-check ChatGPT Pro model availability on freshly mapped/upgraded profile
        self._profile_missing_models.pop((cid, "chatgpt"), None)
        self._save_profile_accounts()
        return {
            "ok": True,
            "client_id": cid,
            "mapping": rec,
            "profile_accounts": self.profile_accounts,
        }

    def is_profile_chatgpt_web_enabled(self, client_id: str) -> bool:
        rec = self.profile_accounts.get(client_id)
        if not isinstance(rec, dict):
            return False
        return bool(rec.get("chatgpt_web_enabled", True))

    def has_configured_chatgpt_web_pool(self) -> bool:
        return any(
            isinstance(rec, dict) and bool(rec.get("chatgpt_web_enabled", True))
            for rec in self.profile_accounts.values()
        )

    def get_profile_quota_info(
        self,
        client_id: str,
        quota_cache: dict[str, dict[str, Any]] | None = None,
        exhausted_holds: set[str] | None = None,
    ) -> dict[str, Any] | None:
        rec = self.profile_accounts.get(client_id)
        if not isinstance(rec, dict):
            return None
        qc = quota_cache if quota_cache is not None else read_codex_quota_cache()
        holds = exhausted_holds if exhausted_holds is not None else read_codex_quota_exhausted()
        alias_s = str(rec.get("alias") or "").strip().lower()
        email_s = str(rec.get("email") or "").strip().lower()
        base: dict[str, Any] | None = None
        if alias_s and f"alias:{alias_s}" in qc:
            base = dict(qc[f"alias:{alias_s}"])
        elif email_s and f"email:{email_s}" in qc:
            base = dict(qc[f"email:{email_s}"])
        if alias_s and alias_s in holds:
            if base is None:
                return {
                    "alias": rec.get("alias"),
                    "email": rec.get("email"),
                    "remaining_pct": 0.0,
                    "used_pct": 100.0,
                    "ordinary_usage_allowed": False,
                    "quota_exhausted_hold": True,
                }
            base["remaining_pct"] = 0.0
            base["quota_exhausted_hold"] = True
        return base

    def is_profile_quota_exhausted(
        self,
        client_id: str,
        *,
        quota_cache: dict[str, dict[str, Any]] | None = None,
        exhausted_holds: set[str] | None = None,
    ) -> bool:
        qinfo = self.get_profile_quota_info(
            client_id, quota_cache=quota_cache, exhausted_holds=exhausted_holds
        )
        if not qinfo:
            return False
        if qinfo.get("quota_exhausted_hold") or qinfo.get("ordinary_usage_allowed") is False:
            return True
        rem = qinfo.get("remaining_pct")
        return rem is not None and float(rem) < 1.0

    def match_profile_for_account(
        self,
        *,
        alias: str | None = None,
        email: str | None = None,
        require_chatgpt_web_enabled: bool = False,
    ) -> str | None:
        want_alias = str(alias or "").strip().lower()
        want_email = str(email or "").strip().lower()
        if not want_alias and not want_email:
            return None
        for cid, rec in self.profile_accounts.items():
            if not isinstance(rec, dict):
                continue
            if require_chatgpt_web_enabled and not bool(rec.get("chatgpt_web_enabled", True)):
                continue
            rec_alias = str(rec.get("alias") or "").strip().lower()
            rec_email = str(rec.get("email") or "").strip().lower()
            if want_alias and rec_alias and rec_alias == want_alias:
                return cid
            if want_email and rec_email and rec_email == want_email:
                return cid
        return None

    def get_active_manual_override(self, site: str = "chatgpt") -> dict[str, Any] | None:
        """Return active tui-top manual override resolved to a ChatGPT-Web-enabled Chrome profile."""
        if (site or "").strip().lower() != "chatgpt":
            return None
        mo = read_codex_manual_override()
        if not mo:
            return None
        matched_cid = self.match_profile_for_account(
            alias=mo.get("alias"),
            email=mo.get("email"),
            require_chatgpt_web_enabled=True,
        )
        client = self.ext_clients.get(matched_cid) if matched_cid else None
        matched_online = bool(client is not None and not client.ws.closed)
        matched_has_chatgpt = bool(
            matched_online and client is not None and any(t.get("site") == "chatgpt" for t in client.tabs)
        )
        matched_cooled = bool(
            matched_cid and self.get_profile_cooldown(matched_cid, "chatgpt") is not None
        )
        matched_quota_exhausted = bool(
            matched_cid and self.is_profile_quota_exhausted(matched_cid)
        )
        mode = str(mo.get("mode") or "priority").lower()
        active_for_web = bool(
            matched_cid
            and matched_online
            and matched_has_chatgpt
            and (mode == "strict" or (not matched_cooled and not matched_quota_exhausted))
        )
        return {
            **mo,
            "matched_client_id": matched_cid,
            "matched_online": matched_online,
            "matched_has_chatgpt_tab": matched_has_chatgpt,
            "matched_cooled": matched_cooled,
            "matched_quota_exhausted": matched_quota_exhausted,
            "active_for_chatgpt_web": active_for_web,
        }

    def _chatgpt_web_ranking_key(
        self,
        c: ExtClient,
        *,
        site_tabs: list[dict[str, Any]],
        non_cooled: int,
        model_aff: int,
        busy: int,
        mo: dict[str, Any] | None,
        quota_cache: dict[str, dict[str, Any]],
        exhausted_holds: set[str] | None = None,
        pool_configured: bool,
    ) -> tuple[Any, ...]:
        """Rank ChatGPT Web profiles:
        1. Eligible ChatGPT-Web-pool profiles beat unmapped/disabled profiles when a pool is configured.
        2. Profiles with remaining free quota (>= 1%) beat exhausted (0% / held) profiles so an exhausted
           account automatically switches to another healthy account even in tui-top priority mode.
        3. Active tui-top manual_override (when enrolled & not exhausted) wins first; otherwise highest remaining quota wins!
        """
        has_site = 1 if site_tabs else 0
        in_web_pool = 1 if (not pool_configured or self.is_profile_chatgpt_web_enabled(c.client_id)) else 0
        model_not_missing = 1 if model_aff > 0 else 0
        manual_cid = mo.get("matched_client_id") if mo else None
        manual_mode = str(mo.get("mode") or "priority").lower() if mo else "priority"
        manual_active_eligible = bool(
            manual_cid and in_web_pool and c.client_id == manual_cid
        )
        manual_match = 1 if manual_active_eligible else 0
        qinfo = (
            self.get_profile_quota_info(c.client_id, quota_cache=quota_cache, exhausted_holds=exhausted_holds)
            if in_web_pool
            else None
        )
        quota_exhausted = bool(
            qinfo is not None
            and (
                qinfo.get("quota_exhausted_hold")
                or qinfo.get("ordinary_usage_allowed") is False
                or (qinfo.get("remaining_pct") is not None and float(qinfo["remaining_pct"]) < 1.0)
            )
        )
        quota_available = 0 if quota_exhausted else 1
        has_quota = 1 if (qinfo is not None and qinfo.get("remaining_pct") is not None) else 0
        quota_rem = float(qinfo["remaining_pct"]) if has_quota and qinfo is not None else -1.0
        specific = sum(1 for t in site_tabs if is_specific_conversation_url(t.get("url")))
        # Strict manual pin only overrides cooldown/quota when the pinned account is actually in the ChatGPT Web pool
        if mo and mo.get("active_for_chatgpt_web") and manual_mode == "strict":
            return (
                has_site,
                manual_match,
                non_cooled,
                in_web_pool,
                model_not_missing,
                quota_available,
                has_quota,
                quota_rem,
                model_aff,
                -busy,
                specific,
                len(site_tabs),
                c.last_seen,
            )
        return (
            has_site,
            non_cooled,
            in_web_pool,
            model_not_missing,
            quota_available,
            manual_match,
            has_quota,
            quota_rem,
            model_aff,
            -busy,
            specific,
            len(site_tabs),
            c.last_seen,
        )

    @staticmethod
    def _norm_model_key(label: str | None) -> str:
        s = str(label or "").strip().lower()
        s = re.sub(r"^(?:chatgpt|gpt|gemini)[\s-]+", "", s)
        return re.sub(r"\s+", " ", s).strip()

    def _seed_profile_models_from_bindings(self) -> None:
        for b in (self.bindings or {}).values():
            if not isinstance(b, dict):
                continue
            cid = str(b.get("client_id") or "").strip()
            site = str(b.get("site") or "").strip().lower()
            ml = self._norm_model_key(b.get("model_label"))
            if cid and site and ml:
                self._profile_models.setdefault((cid, site), set()).add(ml)

    def _record_profile_model(
        self,
        client_id: str | None,
        site: str | None,
        *,
        actual_model: str | None = None,
        requested_model: str | None = None,
        model_matches: bool | None = None,
    ) -> None:
        cid = str(client_id or "").strip()
        s = str(site or "").strip().lower()
        if not cid or not s:
            return
        key = (cid, s)
        act_k = self._norm_model_key(actual_model)
        req_k = self._norm_model_key(requested_model)
        if act_k:
            self._profile_models.setdefault(key, set()).add(act_k)
            if key in self._profile_missing_models:
                self._profile_missing_models[key].discard(act_k)
        if req_k and model_matches is True:
            self._profile_models.setdefault(key, set()).add(req_k)
            if key in self._profile_missing_models:
                self._profile_missing_models[key].discard(req_k)
        elif req_k and model_matches is False:
            self._profile_missing_models.setdefault(key, set()).add(req_k)
            if key in self._profile_models:
                self._profile_models[key].discard(req_k)

    def _profile_model_affinity(self, client_id: str, site: str | None, preferred_model: str | None) -> int:
        """Return 2 if profile is known to support preferred_model, 1 if unknown, 0 if known missing."""
        req_k = self._norm_model_key(preferred_model)
        s = str(site or "").strip().lower()
        if not req_k or not s:
            return 1
        key = (client_id, s)
        known = self._profile_models.get(key) or set()
        if req_k in known:
            return 2
        missing = self._profile_missing_models.get(key) or set()
        if req_k in missing:
            return 0
        return 1

    def find_alternate_profiles(
        self,
        site: str | None,
        *,
        exclude_client_ids: list[str] | set[str] | None = None,
        only_healthy: bool = True,
        preferred_model: str | None = None,
    ) -> list[str]:
        if not site:
            return []
        eff_pref = preferred_model
        if eff_pref is None:
            eff_pref, _ = default_model_and_effort_for_site(site)
        excl = set(exclude_client_ids or [])
        is_gpt = site.lower() == "chatgpt"
        mo = self.get_active_manual_override(site) if is_gpt else None
        quota_cache = read_codex_quota_cache() if is_gpt else {}
        exhausted_holds = read_codex_quota_exhausted() if is_gpt else set()
        pool_configured = self.has_configured_chatgpt_web_pool() if is_gpt else False
        cands: list[tuple[tuple[Any, ...], str]] = []
        for c in self._active_clients():
            if c.client_id in excl:
                continue
            site_tabs = [t for t in c.tabs if t.get("site") == site]
            if not site_tabs:
                continue
            cooled = self.get_profile_cooldown(c.client_id, site) is not None
            if only_healthy and cooled:
                continue
            non_cooled = 0 if cooled else 1
            aff = self._profile_model_affinity(c.client_id, site, eff_pref)
            if is_gpt:
                key = self._chatgpt_web_ranking_key(
                    c,
                    site_tabs=site_tabs,
                    non_cooled=non_cooled,
                    model_aff=aff,
                    busy=0,
                    mo=mo,
                    quota_cache=quota_cache,
                    exhausted_holds=exhausted_holds,
                    pool_configured=pool_configured,
                )
            else:
                key = (non_cooled, aff, len(site_tabs), c.last_seen)
            cands.append((key, c.client_id))
        cands.sort(key=lambda item: item[0], reverse=True)
        return [cid for _, cid in cands]

    @property
    def ext_ws(self) -> WebSocketConnection | None:
        for c in self._active_clients():
            return c.ws
        return None

    def _active_clients(self) -> list[ExtClient]:
        return [c for c in self.ext_clients.values() if not c.ws.closed]

    def _rebuild_tabs(self) -> list[dict[str, Any]]:
        merged: list[dict[str, Any]] = []
        for cid, c in list(self.ext_clients.items()):
            if c.ws.closed:
                continue
            for t in c.tabs:
                item = dict(t)
                item["client_id"] = cid
                merged.append(item)
        self.tabs = merged
        return merged

    async def broadcast_bindings(self) -> None:
        for c in self._active_clients():
            try:
                await c.ws.send_json({"type": "bindings_sync", "bindings": self.bindings})
            except Exception:
                pass

    def _pick_client(
        self,
        *,
        target: dict[str, Any] | None = None,
        site: str | None = None,
        client_id: str | None = None,
        exclude_client_ids: list[str] | set[str] | None = None,
        prefer_non_cooled: bool = True,
        require_site_tab: bool = False,
        preferred_model: str | None = None,
    ) -> ExtClient:
        active = self._active_clients()
        if not active:
            raise RuntimeError(
                "Chrome extension is not connected to daemon. "
                "Load the unpacked extension in Chrome and confirm its badge shows ON."
            )
        excl = {str(x).strip() for x in (exclude_client_ids or []) if x}
        pool = [c for c in active if c.client_id not in excl]
        if not pool:
            raise RuntimeError(
                f"No alternate Chrome profile available (excluded={sorted(excl)}, connected={[c.client_id for c in active]})."
            )

        tgt = target or {}
        want_site = site or tgt.get("site")
        if require_site_tab and want_site:
            site_pool = [c for c in pool if any(t.get("site") == want_site for t in c.tabs)]
            if not site_pool:
                raise RuntimeError(
                    f"No alternate Chrome profile has an open '{want_site}' tab "
                    f"(excluded={sorted(excl)}). Open {want_site} in another signed-in Chrome profile first."
                )
            pool = site_pool

        # Chrome tab IDs are scoped to a profile, even on fresh home tabs.
        want_cid = client_id or tgt.get("client_id")
        if not want_cid and tgt.get("alias"):
            b = self.bindings.get(str(tgt["alias"]))
            if b:
                want_cid = b.get("client_id")
        if want_cid in excl:
            want_cid = None

        preferred = next((c for c in pool if c.client_id == want_cid), None)
        if client_id and not preferred:
            raise RuntimeError("Requested Chrome profile is disconnected or excluded")
        if client_id and preferred:
            return preferred
        want_url = self._norm_thread_url(tgt.get("thread_url"))
        # Mirror resolveTargetTab in the extension. A saved tab may have navigated away.
        if is_specific_conversation_url(want_url):
            for c in sorted(pool, key=lambda c: c is not preferred):
                if any(self._norm_thread_url(t.get("url")) == want_url for t in c.tabs):
                    return c
        if preferred:
            return preferred
        want_tab_id = tgt.get("tab_id")
        if want_tab_id is not None and not is_specific_conversation_url(want_url):
            if want_cid:
                raise RuntimeError("Chrome profile owning the bound tab is disconnected")
            for c in pool:
                if any(t.get("tab_id") == want_tab_id for t in c.tabs):
                    return c

        # 4. Site affinity (ChatGPT Web honors tui-top manual_override when in Web pool, else highest remaining quota)
        if want_site:
            in_flight_by_client: dict[str, int] = {}
            for j in self.jobs.values():
                if j.state not in {"done", "error", "cancelled"} and (j.site or "").lower() == str(want_site).lower():
                    cid = j.client_id or self._job_clients.get(j.job_id)
                    if cid:
                        in_flight_by_client[cid] = in_flight_by_client.get(cid, 0) + 1

            is_gpt = str(want_site).lower() == "chatgpt"
            mo = self.get_active_manual_override(want_site) if is_gpt else None
            quota_cache = read_codex_quota_cache() if is_gpt else {}
            exhausted_holds = read_codex_quota_exhausted() if is_gpt else set()
            pool_configured = self.has_configured_chatgpt_web_pool() if is_gpt else False

            def _site_score(c: ExtClient) -> tuple[Any, ...]:
                site_tabs = [t for t in c.tabs if t.get("site") == want_site]
                has_site = 1 if site_tabs else 0
                non_cooled = 1 if (not prefer_non_cooled or self.get_profile_cooldown(c.client_id, want_site) is None) else 0
                model_aff = self._profile_model_affinity(c.client_id, want_site, preferred_model)
                busy = in_flight_by_client.get(c.client_id, 0)
                if is_gpt:
                    return self._chatgpt_web_ranking_key(
                        c,
                        site_tabs=site_tabs,
                        non_cooled=non_cooled,
                        model_aff=model_aff,
                        busy=busy,
                        mo=mo,
                        quota_cache=quota_cache,
                        exhausted_holds=exhausted_holds,
                        pool_configured=pool_configured,
                    )
                specific = sum(1 for t in site_tabs if is_specific_conversation_url(t.get("url")))
                return (has_site, non_cooled, model_aff, -busy, specific, len(site_tabs), c.last_seen)

            ranked = sorted(pool, key=_site_score, reverse=True)
            if _site_score(ranked[0])[0] > 0:
                return ranked[0]

        # 5. Fallback: most recently active eligible profile
        return max(pool, key=lambda c: c.last_seen)

    def _load_bindings(self) -> dict[str, dict[str, Any]]:
        if BINDINGS_FILE.is_file():
            try:
                data = json.loads(BINDINGS_FILE.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except (OSError, ValueError):
                pass
        return {}

    def _save_bindings(self) -> None:
        atomic_write_text(BINDINGS_FILE, json.dumps(self.bindings, ensure_ascii=False, indent=2) + "\n")

    def _persist_job(self, job: RelayJob) -> None:
        p = JOBS_DIR / f"{job.job_id}.json"
        atomic_write_text(p, json.dumps(job.to_public(), ensure_ascii=False, indent=2) + "\n")

    def mark_interrupted_jobs(self) -> None:
        """Repair the durable queue only after acquiring the daemon's listening socket."""
        for path in JOBS_DIR.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if (not isinstance(data, dict) or data.get("job_id") != path.stem
                        or data.get("state") in {"done", "error", "cancelled", None}):
                    continue
                # A crashed send may have reached the browser. Keep its identity
                # and delivery evidence for reconciliation rather than retrying.
                recovered = self.jobs.get(path.stem)
                self._mark_interrupted(data, recovered.finished_at if recovered else None)
                atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
            except (OSError, ValueError):
                continue

    @staticmethod
    def _mark_interrupted(data: dict[str, Any], finished_at: float | None = None) -> None:
        now = finished_at or time.time()
        data.update(state="error", done=True, updated_at=now, finished_at=now,
                    error="daemon restarted while job was in flight",
                    error_code="daemon_restarted", phase_detail="Reconcile delivery before retrying")

    def _load_persisted_jobs(self) -> None:
        if not JOBS_DIR.is_dir():
            return
        # Job IDs are random, so filename order is not a history window.
        recent = []
        for path in JOBS_DIR.glob("*.json"):
            try:
                recent.append((path.stat().st_mtime_ns, path))
            except OSError:
                continue
        for _, p in sorted(recent)[-100:]:
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
                if d.get("state", "error") not in {"done", "error", "cancelled"}:
                    self._mark_interrupted(d)
                job = RelayJob(
                    job_id=d["job_id"],
                    kind=d.get("kind", "send"),
                    state=d.get("state", "error"),
                    created_at=d.get("created_at", time.time()),
                    updated_at=d.get("updated_at", time.time()),
                    target=d.get("target") or {},
                    prompt="",
                    mode=d.get("mode", "attach"),
                    attachment_paths=d.get("attachment_paths") or [],
                    output_md=d.get("output_md", ""),
                    timeout_sec=d.get("timeout_sec", DEFAULT_TIMEOUT_SEC),
                    stable_sec=6.0,
                    tab_id=d.get("tab_id"),
                    thread_url=d.get("thread_url"),
                    site=d.get("site"),
                    client_id=d.get("client_id"),
                    expected_model=d.get("expected_model"),
                    select_effort=d.get("select_effort"),
                    model_label=d.get("model_label"),
                    turn_model_slug=d.get("turn_model_slug"),
                    thinking_sec=d.get("thinking_sec"),
                    downgrade_notice=d.get("downgrade_notice"),
                    model_downgrade_suspected=bool(d.get("model_downgrade_suspected", False)),
                    model_downgrade_severity=d.get("model_downgrade_severity"),
                    model_downgrade_reason=d.get("model_downgrade_reason"),
                    refusal_suspected=bool(d.get("refusal_suspected", False)),
                    refusal_kind=d.get("refusal_kind"),
                    refusal_reason=d.get("refusal_reason"),
                    tab_hidden_at_submit=d.get("tab_hidden_at_submit"),
                    stream_stalled=bool(d.get("stream_stalled", False)),
                    stream_stall_reason=d.get("stream_stall_reason"),
                    auto_failover=bool(d.get("auto_failover", True)),
                    auto_failover_used=bool(d.get("auto_failover_used", False)),
                    failover_from_client_id=d.get("failover_from_client_id"),
                    failover_from_site=d.get("failover_from_site"),
                    fallback_site=d.get("fallback_site"),
                    alternate_profiles=list(d.get("alternate_profiles") or []),
                    failover_recommended=bool(d.get("failover_recommended", False)),
                    auto_retry_broken_downloads=bool(d.get("auto_retry_broken_downloads", True)),
                    attachment_download_failed=bool(d.get("attachment_download_failed", False)),
                    failed_downloads=list(d.get("failed_downloads") or []),
                    backup_link_requested=bool(d.get("backup_link_requested", False)),
                    repo_context=d.get("repo_context"),
                    repo_context_injected=bool(d.get("repo_context_injected", False)),
                    repo_context_warning=d.get("repo_context_warning"),
                    in_place_model_upgraded=bool(d.get("in_place_model_upgraded", False)),
                    delivery_mode=d.get("delivery_mode"),
                    phase_detail=d.get("phase_detail", ""),
                    waiting_reason=d.get("waiting_reason"),
                    current_chars=d.get("current_chars", 0),
                    error=d.get("error"),
                    error_code=d.get("error_code"),
                    thread_limit_reached=bool(d.get("thread_limit_reached", False)),
                    suggested_new_thread_url=d.get("suggested_new_thread_url"),
                    response_chars=d.get("response_chars", 0),
                    response_preview=d.get("response_preview", ""),
                    response_sha256=d.get("response_sha256"),
                    download_attachments=bool(d.get("download_attachments", False)),
                    attachments_dir=d.get("attachments_dir"),
                    all_turns=bool(d.get("all_turns", False)),
                    last_n_turns=d.get("last_n_turns"),
                    turn_index=d.get("turn_index"),
                    reload=bool(d.get("reload", False)),
                    scroll_to_bottom=bool(d.get("scroll_to_bottom", True)),
                    turns_count=d.get("turns_count"),
                    user_turns_count=d.get("user_turns_count"),
                    assistant_turns_count=d.get("assistant_turns_count"),
                    scroll_debug=d.get("scroll_debug"),
                    reloaded=bool(d.get("reloaded", False)),
                    downloaded_attachments=d.get("downloaded_attachments") or [],
                    meta_path=d.get("meta_path"),
                    finished_at=d.get("finished_at"),
                )
                job._event.set()
                self.jobs[job.job_id] = job
            except Exception:
                continue
        self._repair_home_activity()

    def _repair_home_activity(self) -> None:
        """Ignore legacy prefix matches only when the persisted finish time proves one."""
        completed = [j for j in self.jobs.values() if j.state == "done"
                     and isinstance(j.finished_at, (float, int)) and isinstance(j.target, dict)]
        for alias, binding in self.bindings.items():
            if not isinstance(binding, dict):
                continue
            url = self._norm_thread_url(binding.get("thread_url"))
            stamp = binding.get("last_used_at")
            if not stamp or not url or is_specific_conversation_url(url):
                continue
            evidence = [j for j in completed if j.finished_at == stamp]
            if len(evidence) != 1:
                continue
            job = evidence[0]
            actual = self._norm_thread_url(job.thread_url or job.target.get("thread_url"))
            if (not is_specific_conversation_url(actual) or not actual.startswith(url + "/")
                    or alias in self._job_binding_aliases(job)):
                continue
            # Do not rewrite history files at startup. Restore the last known
            # legitimate completion if available, otherwise show the bind time.
            previous = max(
                (j for j in completed if j.finished_at < stamp and alias in self._job_binding_aliases(j)),
                key=lambda j: j.finished_at,
                default=None,
            )
            if previous:
                binding.update(last_used_at=previous.finished_at, last_job_kind=previous.kind)
            else:
                binding.pop("last_used_at", None)
                binding.pop("last_job_kind", None)

    def _notify_job(self, job: RelayJob) -> None:
        job.updated_at = time.time()
        self._persist_job(job)
        job._event.set()
        if job.state not in {"done", "error", "cancelled"}:
            # Clear right away on next waiter cycle via fresh replace
            job._event = asyncio.Event()

    def _lock_key(self, target: dict[str, Any]) -> str:
        url = self._norm_thread_url(target.get("thread_url"))
        if is_specific_conversation_url(url):
            return f"url:{url}"
        if target.get("tab_id") is not None:
            cid = target.get("client_id") or ""
            return f"tab:{cid}:{target['tab_id']}"
        if target.get("alias"):
            return f"alias:{target['alias']}"
        return f"site:{target.get('site', 'chatgpt')}"

    def _dispatch_keys(self, job: RelayJob) -> set[str]:
        # Keep the originally requested conversation as well as any live
        # identity learned when a fresh tab becomes a permanent conversation.
        target = job.target
        keys = {self._lock_key(target)}
        if target.get("alias"):
            keys.add(f"alias:{target['alias']}")
        url = self._norm_thread_url(job.thread_url or target.get("thread_url"))
        if is_specific_conversation_url(url):
            keys.add(f"url:{url}")
        cid = job.client_id or target.get("client_id")
        tid = job.tab_id if job.tab_id is not None else target.get("tab_id")
        if tid is None:
            return keys
        # An unscoped tab request uses the same first open match as _pick_client.
        live = next((t for t in self.tabs if t.get("tab_id") == tid
                     and (not cid or t.get("client_id") == cid)), {})
        tab = self._tab_key(cid or live.get("client_id"), tid)
        live_url = self._norm_thread_url(live.get("url"))
        if not is_specific_conversation_url(url) and is_specific_conversation_url(live_url):
            keys.add(f"url:{live_url}")
        if tab and (not is_specific_conversation_url(url) or not live_url or url == live_url):
            keys.add(f"tab:{tab[0]}:{tab[1]}")
        return keys

    @asynccontextmanager
    async def _claim_target(self, job: RelayJob):
        # Compare live identities on every admission. Checking and registering
        # contain no await, so a waiter cannot race a second claimant.
        while True:
            keys = self._dispatch_keys(job)
            blocker = next((released for other, released in self._dispatches.values()
                            if keys & self._dispatch_keys(other)), None)
            if blocker is None:
                break
            await blocker.wait()
            # A follow-up queued on a new tab can outlive its first send.
            # Pin the resulting URL before competing with direct URL requests.
            target = job.target
            binding = self.bindings.get(target.get("alias")) or {}
            tab = self._tab_key(target.get("client_id"), target.get("tab_id"))
            if (tab and tab == self._tab_key(binding.get("client_id"), binding.get("tab_id"))
                    and not target.get("open_new_tab")
                    and not is_specific_conversation_url(target.get("thread_url"))
                    and is_specific_conversation_url(binding.get("thread_url"))):
                job.thread_url = target["thread_url"] = binding["thread_url"]
                job._pre_send_is_fresh = False
        released = asyncio.Event()
        self._dispatches[job.job_id] = (job, released)
        try:
            yield
        finally:
            self._dispatches.pop(job.job_id, None)
            released.set()

    async def register_extension(self, ws: WebSocketConnection, hello: dict[str, Any]) -> ExtClient:
        tabs = hello.get("tabs") if isinstance(hello.get("tabs"), list) else []
        raw_pid = str(hello.get("profile_id") or "").strip()
        if raw_pid:
            cid = raw_pid
        else:
            win_ids = sorted({int(t["window_id"]) for t in tabs if t.get("window_id") is not None})
            cid = f"win:{win_ids[0]}" if win_ids else f"conn:{uuid.uuid4().hex[:8]}"

        now = time.time()
        info = {
            "version": hello.get("version", "unknown"),
            "astra_pro_guard": hello.get("astra_pro_guard") is True,
            "userAgent": hello.get("userAgent", ""),
            "client_id": cid,
        }
        old = self.ext_clients.get(cid)
        client = ExtClient(
            client_id=cid,
            ws=ws,
            info=info,
            connected_at=now,
            last_seen=now,
            tabs=list(tabs),
        )
        self.ext_clients[cid] = client
        self.ext_info = info
        self.ext_connected_at = now
        self.ext_last_seen = now
        self._rebuild_tabs()
        if old and old.ws is not ws and not old.ws.closed:
            await old.ws.close(1000, "replaced by newer extension connection for same profile")
        await ws.send_json({"type": "hello_ack", "bindings": self.bindings, "client_id": cid})
        return client

    def unregister_extension(self, ws: WebSocketConnection) -> None:
        removed = False
        for cid, c in list(self.ext_clients.items()):
            if c.ws is ws:
                del self.ext_clients[cid]
                removed = True
        if removed:
            self._rebuild_tabs()

    def _upsert_binding(
        self,
        alias: str,
        *,
        site: str | None,
        tab_id: int | None,
        thread_url: str | None,
        title: str = "",
        model_label: str | None = None,
        client_id: str | None = None,
        rollover_reason: str | None = None,
    ) -> dict[str, Any]:
        old = self.bindings.get(alias) or {}
        prev_threads: list[dict[str, Any]] = list(old.get("previous_threads") or [])
        old_url = old.get("thread_url")
        if (
            old_url
            and thread_url
            and old_url.split("?")[0].rstrip("/") != thread_url.split("?")[0].rstrip("/")
            and is_specific_conversation_url(old_url)
        ):
            if not any(p.get("thread_url") == old_url for p in prev_threads):
                prev_threads.append(
                    {
                        "thread_url": old_url,
                        "title": old.get("title", ""),
                        "model_label": old.get("model_label"),
                        "retired_at": time.time(),
                        "reason": rollover_reason or "rebound",
                    }
                )
            prev_threads = prev_threads[-50:]

        now_ts = time.time()
        entry: dict[str, Any] = {
            "alias": alias,
            "site": site or old.get("site"),
            "tab_id": tab_id if tab_id is not None else old.get("tab_id"),
            "thread_url": thread_url or old_url,
            "title": title or old.get("title", ""),
            "model_label": model_label or old.get("model_label"),
            "updated_at": now_ts,
        }
        prev_used = old.get("last_used_at")
        if isinstance(prev_used, (int, float)) and prev_used > 0:
            entry["last_used_at"] = prev_used
        if old.get("last_job_kind"):
            entry["last_job_kind"] = old.get("last_job_kind")
        cid = client_id or old.get("client_id")
        if cid:
            entry["client_id"] = cid
        if prev_threads:
            entry["previous_threads"] = prev_threads
        self.bindings[alias] = entry
        self._record_profile_model(
            entry.get("client_id"),
            entry.get("site"),
            actual_model=entry.get("model_label"),
        )
        self._save_bindings()
        return entry

    @staticmethod
    def _norm_thread_url(url: str | None) -> str:
        return str(url or "").split("?")[0].split("#")[0].rstrip("/").lower()

    @staticmethod
    def _tab_key(client_id: str | None, tab_id: int | str | None) -> tuple[str, int] | None:
        if not isinstance(client_id, str) or not client_id.strip():
            return None
        if not re.fullmatch(r"[0-9]{1,10}", str(tab_id)):
            return None
        return client_id, int(tab_id)

    def _find_matching_binding_aliases(
        self,
        *,
        alias: str | None = None,
        thread_url: str | None = None,
        client_id: str | None = None,
        tab_id: int | None = None,
    ) -> list[str]:
        matched: list[str] = []
        if alias and alias in self.bindings:
            matched.append(alias)
        u_norm = self._norm_thread_url(thread_url)
        tab = self._tab_key(client_id, tab_id)
        for k, b in self.bindings.items():
            if k in matched or not isinstance(b, dict):
                continue
            b_norm = self._norm_thread_url(b.get("thread_url"))
            # Home/project URLs are shared navigation roots. Conversely a
            # concrete binding survives a tab navigating to a different chat.
            if u_norm and is_specific_conversation_url(b_norm):
                if b_norm == u_norm:
                    matched.append(k)
                continue
            if tab and tab == self._tab_key(b.get("client_id"), b.get("tab_id")):
                matched.append(k)
        return matched

    def _job_binding_aliases(self, job: RelayJob) -> list[str]:
        return self._find_matching_binding_aliases(
            alias=job.target.get("alias"),
            thread_url=job.thread_url or job.target.get("thread_url"),
            client_id=job.client_id or job.target.get("client_id"),
            tab_id=job.tab_id if job.tab_id is not None else job.target.get("tab_id"),
        )

    def _touch_binding_activity(self, job: RelayJob, ts: float | None = None) -> None:
        stamp = float(ts if ts is not None else time.time())
        changed = False
        for a in self._job_binding_aliases(job):
            b = self.bindings.get(a)
            if not isinstance(b, dict):
                continue
            cur = float(b.get("last_used_at") or 0.0)
            if stamp >= cur:
                b["last_used_at"] = stamp
                b["last_job_kind"] = job.kind
                changed = True
        if changed:
            self._save_bindings()

    async def create_and_bind_thread(
        self,
        *,
        site: str,
        alias: str | None = None,
        project_name: str | None = None,
        task_type: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        open_url: str | None = None,
        client_id: str | None = None,
        exclude_client_ids: list[str] | None = None,
        auto_bind: bool = True,
        force_bind: bool = False,
    ) -> dict[str, Any]:
        if site not in {"chatgpt", "gemini"}:
            raise ValueError("site must be 'chatgpt' or 'gemini'")
        tt = (task_type or "").strip().lower() or None
        if tt is not None and tt not in {"code", "paper"}:
            raise ValueError("task_type must be 'code' or 'paper'")
        final_alias = (alias or "").strip()
        if not final_alias and project_name:
            final_alias = build_project_alias(project_name, site, task_type=tt)
        if not final_alias:
            raise ValueError("alias or project_name is required")

        def_model, def_effort = default_model_and_effort_for_site(site)
        req_model = model if model is not None else def_model
        req_effort = effort if effort is not None else def_effort
        if site == "chatgpt":
            req_model = normalize_chatgpt_web_model(req_model, explicit=model is not None)
            if req_model == CHATGPT_WEB_MODEL:
                req_effort, force_bind = "max", False
        target_url = open_url or ("https://gemini.google.com/app" if site == "gemini" else "https://chatgpt.com/")

        client = self._pick_client(
            site=site,
            client_id=client_id,
            exclude_client_ids=exclude_client_ids,
            prefer_non_cooled=True,
            require_site_tab=bool(exclude_client_ids),
            preferred_model=req_model,
        )
        res = await self.rpc_extension(
            "open_new_thread",
            {
                "url": target_url,
                "site": site,
                "select_model": req_model,
                "select_effort": req_effort,
                "expected_model": req_model,
            },
            timeout=45.0,
            client=client,
        )
        if not res.get("ok"):
            raise RuntimeError(str(res.get("error") or "failed to create background thread"))

        waiting_human = res.get("waiting_human")
        actual_model = res.get("model_label")
        model_matches = _matches_web_model(res, req_model)
        if not waiting_human:
            self._record_profile_model(
                client.client_id,
                site,
                actual_model=actual_model,
                requested_model=req_model,
                model_matches=model_matches,
            )

        # When client_id is not explicitly pinned and the first chosen Chrome profile does not have
        # the requested top-tier model (e.g. one ChatGPT account lacks '6.3 Astra Pro' while another has it),
        # automatically probe alternate healthy profiles for the same site and clean up unused blank tabs
        # (respecting strict tui-top manual override so strict mode never silently switches accounts).
        mo = self.get_active_manual_override(site) if site == "chatgpt" else None
        strict_manual_pinned = bool(
            mo and str(mo.get("mode") or "").lower() == "strict" and mo.get("matched_client_id") == client.client_id
        )
        if (
            not client_id
            and not strict_manual_pinned
            and req_model
            and not waiting_human
            and not model_matches
            and not open_url
        ):
            tried_cids = list(exclude_client_ids or [])
            tried_cids.append(client.client_id)
            unused_tabs: list[tuple[ExtClient, int]] = []
            if res.get("tab_id") is not None:
                unused_tabs.append((client, int(res["tab_id"])))
            for alt_cid in self.find_alternate_profiles(
                site,
                exclude_client_ids=tried_cids,
                only_healthy=True,
                preferred_model=req_model,
            ):
                alt_client = self.ext_clients.get(alt_cid)
                if not alt_client or alt_client.ws.closed:
                    continue
                tried_cids.append(alt_cid)
                try:
                    alt_res = await self.rpc_extension(
                        "open_new_thread",
                        {
                            "url": target_url,
                            "site": site,
                            "select_model": req_model,
                            "select_effort": req_effort,
                            "expected_model": req_model,
                        },
                        timeout=45.0,
                        client=alt_client,
                    )
                except Exception:
                    continue
                if alt_res.get("ok") and not alt_res.get("waiting_human"):
                    alt_matches = _matches_web_model(alt_res, req_model)
                    self._record_profile_model(
                        alt_client.client_id,
                        site,
                        actual_model=alt_res.get("model_label"),
                        requested_model=req_model,
                        model_matches=alt_matches,
                    )
                    if alt_matches:
                        for old_c, old_tid in unused_tabs:
                            try:
                                await self.rpc_extension("close_tab", {"tab_id": old_tid}, timeout=5.0, client=old_c)
                            except Exception:
                                pass
                        client = alt_client
                        res = alt_res
                        waiting_human = res.get("waiting_human")
                        actual_model = res.get("model_label")
                        model_matches = True
                        break
                if alt_res.get("ok") and alt_res.get("tab_id") is not None:
                    try:
                        await self.rpc_extension("close_tab", {"tab_id": int(alt_res["tab_id"])}, timeout=5.0, client=alt_client)
                    except Exception:
                        pass

        should_bind = auto_bind and (not waiting_human) and (model_matches or force_bind or not req_model)

        binding = None
        if should_bind:
            binding = self._upsert_binding(
                final_alias,
                site=res.get("site") or site,
                tab_id=res.get("tab_id"),
                thread_url=res.get("url") or target_url,
                title=res.get("title") or "",
                model_label=actual_model or req_model,
                client_id=client.client_id,
                rollover_reason="new_thread",
            )
            await self.broadcast_bindings()

        return {
            "ok": True,
            "alias": final_alias,
            "site": res.get("site") or site,
            "client_id": client.client_id,
            "bound": bool(binding),
            "needs_model_switch": bool(req_model and not model_matches),
            "waiting_human": waiting_human,
            "requested_model": req_model,
            "requested_effort": req_effort,
            "actual_model": actual_model,
            "tab_id": res.get("tab_id"),
            "url": res.get("url") or target_url,
            "binding": binding,
            "model_selection": res.get("model_selection"),
            "tab": res,
        }

    async def rollover_alias(
        self,
        alias: str,
        *,
        expected_model: str | None = None,
        select_effort: str | None = None,
        open_url: str | None = None,
        site: str | None = None,
        client_id: str | None = None,
        exclude_client_ids: list[str] | None = None,
        switch_profile: bool = False,
        force_bind: bool = False,
        reason: str = "thread_limit_reached",
    ) -> dict[str, Any]:
        old = self.bindings.get(alias)
        if not old and not open_url and not site:
            raise ValueError(
                f"unknown alias {alias!r}; pass open_url or site, or bind the alias first"
            )
        target_site = site or (old.get("site") if old else None)
        if not target_site:
            low = (open_url or (old or {}).get("thread_url") or "").lower()
            target_site = "gemini" if "gemini.google.com" in low else "chatgpt"

        old_cid = old.get("client_id") if old else None
        excl = [str(x).strip() for x in (exclude_client_ids or []) if x]
        if switch_profile and old_cid and old_cid not in excl:
            excl.append(old_cid)
            low_reason = reason.lower()
            # A requested switch or a full thread does not imply quota exhaustion.
            if target_site == "gemini" and any(k in low_reason for k in ("downgrade", "quota", "limit", "failover", "refus", "degrad", "block")):
                cd_sec = (
                    GEMINI_REFUSAL_COOLDOWN_SEC
                    if ((target_site or "").lower() == "gemini" and any(k in low_reason for k in ("refus", "block")))
                    else DEFAULT_PROFILE_COOLDOWN_SEC
                )
                self.mark_profile_cooldown(old_cid, target_site, reason=reason, duration_sec=cd_sec)

        # Cross-account safety: NEVER open Account A's private ChatGPT Project (/g/g-p-.../project) inside Account B!
        if open_url:
            target_url = open_url
        elif switch_profile or (client_id and old_cid and client_id != old_cid):
            target_url = "https://gemini.google.com/app" if target_site == "gemini" else "https://chatgpt.com/"
        else:
            target_url = derive_new_thread_url(old.get("thread_url") if old else None, target_site)

        exp_model = expected_model if expected_model is not None else (old.get("model_label") if old else None)
        eff = select_effort or ("max" if (exp_model and re.search(r"\bpro\b|neon", exp_model, re.I)) else None)
        if target_site == "chatgpt":
            exp_model = normalize_chatgpt_web_model(exp_model, explicit=expected_model is not None)
            if exp_model == CHATGPT_WEB_MODEL:
                eff, force_bind = "max", False

        # When rolling over a standard ChatGPT conversation (not a private /g/g-p-.../project URL)
        # without an explicit client_id/open_url and a ChatGPT Web pool is configured, route cleanly
        # via _pick_client so fresh rollover threads follow active tui-top manual_override OR fall back
        # to the ChatGPT Web account with the highest remaining quota!
        mo = self.get_active_manual_override("chatgpt") if target_site == "chatgpt" else None
        follow_pool_on_rollover = bool(
            target_site == "chatgpt"
            and not switch_profile
            and not client_id
            and not excl
            and not open_url
            and target_url == "https://chatgpt.com/"
            and self.has_configured_chatgpt_web_pool()
        )

        if switch_profile or client_id or excl or follow_pool_on_rollover:
            client = self._pick_client(
                site=target_site,
                client_id=client_id,
                exclude_client_ids=excl,
                prefer_non_cooled=True,
                require_site_tab=bool(switch_profile or excl or follow_pool_on_rollover),
                preferred_model=exp_model,
            )
        else:
            client = self._pick_client(
                target={"alias": alias, "site": target_site, "tab_id": old.get("tab_id") if old else None, "thread_url": old.get("thread_url") if old else None},
                site=target_site,
                client_id=old_cid,
                preferred_model=exp_model,
            )

        res = await self.rpc_extension(
            "open_new_thread",
            {
                "url": target_url,
                "site": target_site or "chatgpt",
                "expected_model": exp_model,
                "select_model": exp_model,
                "select_effort": eff,
            },
            timeout=45.0,
            client=client,
        )
        if not res.get("ok"):
            raise RuntimeError(str(res.get("error") or "failed to open new background thread"))

        waiting_human = res.get("waiting_human")
        actual_model = res.get("model_label")
        model_matches = _matches_web_model(res, exp_model)
        if not waiting_human:
            self._record_profile_model(
                client.client_id,
                target_site or "chatgpt",
                actual_model=actual_model,
                requested_model=exp_model,
                model_matches=model_matches,
            )

        # If rollover requested a top-tier model (e.g. '6.3 Astra Pro') absent on the old profile,
        # automatically probe alternate healthy profiles on clean site home URL (never leaking private
        # ChatGPT /g/g-p-... Project URLs across accounts) and close unused blank tabs.
        strict_manual_pinned = bool(
            mo and str(mo.get("mode") or "").lower() == "strict" and mo.get("matched_client_id") == client.client_id
        )
        if (
            not client_id
            and not strict_manual_pinned
            and exp_model
            and not waiting_human
            and not model_matches
            and not force_bind
            and not open_url
        ):
            alt_site = target_site or "chatgpt"
            alt_home_url = "https://gemini.google.com/app" if alt_site == "gemini" else "https://chatgpt.com/"
            tried_cids = list(excl)
            tried_cids.append(client.client_id)
            unused_tabs: list[tuple[ExtClient, int]] = []
            if res.get("tab_id") is not None:
                unused_tabs.append((client, int(res["tab_id"])))
            for alt_cid in self.find_alternate_profiles(
                alt_site,
                exclude_client_ids=tried_cids,
                only_healthy=True,
                preferred_model=exp_model,
            ):
                alt_client = self.ext_clients.get(alt_cid)
                if not alt_client or alt_client.ws.closed:
                    continue
                tried_cids.append(alt_cid)
                try:
                    alt_res = await self.rpc_extension(
                        "open_new_thread",
                        {
                            "url": alt_home_url,
                            "site": alt_site,
                            "expected_model": exp_model,
                            "select_model": exp_model,
                            "select_effort": eff,
                        },
                        timeout=45.0,
                        client=alt_client,
                    )
                except Exception:
                    continue
                if alt_res.get("ok") and not alt_res.get("waiting_human"):
                    alt_matches = _matches_web_model(alt_res, exp_model)
                    self._record_profile_model(
                        alt_client.client_id,
                        alt_site,
                        actual_model=alt_res.get("model_label"),
                        requested_model=exp_model,
                        model_matches=alt_matches,
                    )
                    if alt_matches:
                        for old_c, old_tid in unused_tabs:
                            try:
                                await self.rpc_extension("close_tab", {"tab_id": old_tid}, timeout=5.0, client=old_c)
                            except Exception:
                                pass
                        client = alt_client
                        res = alt_res
                        target_url = alt_home_url
                        waiting_human = res.get("waiting_human")
                        actual_model = res.get("model_label")
                        model_matches = True
                        break
                if alt_res.get("ok") and alt_res.get("tab_id") is not None:
                    try:
                        await self.rpc_extension("close_tab", {"tab_id": int(alt_res["tab_id"])}, timeout=5.0, client=alt_client)
                    except Exception:
                        pass

        should_rebind = (not waiting_human) and (model_matches or force_bind or not exp_model)
        switched = bool(old_cid and client.client_id != old_cid)

        if should_rebind:
            binding = self._upsert_binding(
                alias,
                site=res.get("site") or target_site,
                tab_id=res.get("tab_id"),
                thread_url=res.get("url") or target_url,
                title=res.get("title") or "",
                model_label=actual_model or exp_model,
                client_id=client.client_id,
                rollover_reason=reason,
            )
            await self.broadcast_bindings()
            return {
                "ok": True,
                "alias": alias,
                "rebound": True,
                "switched_profile": switched,
                "previous_client_id": old_cid,
                "client_id": client.client_id,
                "needs_model_switch": False,
                "waiting_human": None,
                "expected_model": exp_model,
                "actual_model": actual_model,
                "previous_thread_url": old.get("thread_url") if old else None,
                "binding": binding,
                "tab": res,
            }

        return {
            "ok": True,
            "alias": alias,
            "rebound": False,
            "needs_model_switch": bool(exp_model and not model_matches),
            "waiting_human": waiting_human,
            "expected_model": exp_model,
            "actual_model": actual_model,
            "previous_thread_url": old.get("thread_url") if old else None,
            "opened_tab_id": res.get("tab_id"),
            "opened_url": res.get("url") or target_url,
            "message": (
                waiting_human
                or f"Opened background tab {res.get('tab_id')} at {res.get('url') or target_url}, "
                f"but detected model {actual_model!r} != expected {exp_model!r}. "
                f"Switch model in Chrome, then rebind alias {alias!r}."
            ),
            "tab": res,
        }

    async def handle_ext_message(self, msg: dict[str, Any], client: ExtClient | None = None) -> None:
        now = time.time()
        self.ext_last_seen = now
        if client is not None:
            client.last_seen = now
        mtype = msg.get("type")
        if mtype == "ping":
            ws = client.ws if client else self.ext_ws
            if ws and not ws.closed:
                await ws.send_json({"type": "pong", "ts": now})
            return
        if mtype == "tabs_update":
            if isinstance(msg.get("tabs"), list):
                if client is not None:
                    client.tabs = msg["tabs"]
                    self._rebuild_tabs()
                else:
                    self.tabs = msg["tabs"]
            return
        if mtype == "bind_alias":
            alias = str(msg.get("alias", "")).strip()
            if alias:
                if msg.get("remove"):
                    self.bindings.pop(alias, None)
                    self._save_bindings()
                else:
                    self._upsert_binding(
                        alias,
                        site=msg.get("site"),
                        tab_id=msg.get("tab_id"),
                        thread_url=msg.get("thread_url"),
                        title=msg.get("title", ""),
                        model_label=msg.get("model_label"),
                        client_id=client.client_id if client else None,
                    )
                await self.broadcast_bindings()
            return
        if mtype == "rpc_result":
            req_id = msg.get("req_id")
            fut = self._pending_rpc.pop(req_id, None)
            if fut and not fut.done():
                fut.set_result(msg)
            return
        if mtype == "job_event":
            await self._on_job_event(msg, client=client)
            return

    async def _on_job_event(self, msg: dict[str, Any], client: ExtClient | None = None) -> None:
        job_id = msg.get("job_id")
        job = self.jobs.get(job_id)
        if not job or job.state in {"done", "error", "cancelled"}:
            return
        expected_cid = self._job_clients.get(job_id)
        if client is not None and expected_cid and client.client_id != expected_cid:
            # Ignore stale events arriving from a previous Chrome profile after failover switched profiles
            return

        if msg.get("tab_id") is not None:
            job.tab_id = msg["tab_id"]
        if client is not None:
            job.client_id = client.client_id
        in_backup_pass = job._backup_link_attempted and job._saved_primary_markdown is not None
        if not in_backup_pass:
            if msg.get("model_label"):
                job.model_label = str(msg["model_label"])
            if msg.get("turn_model_slug"):
                job.turn_model_slug = str(msg["turn_model_slug"])
            if msg.get("thinking_sec") is not None:
                try:
                    job.thinking_sec = int(msg["thinking_sec"])
                except (TypeError, ValueError):
                    pass
            if msg.get("downgrade_notice"):
                job.downgrade_notice = str(msg["downgrade_notice"])
        if msg.get("thread_limit_reached"):
            job.thread_limit_reached = True
        if msg.get("suggested_new_thread_url"):
            job.suggested_new_thread_url = str(msg["suggested_new_thread_url"])
        if msg.get("stream_stalled"):
            job.stream_stalled = True
        if msg.get("stream_stall_reason"):
            job.stream_stall_reason = str(msg["stream_stall_reason"])
        if msg.get("assistant_turns_count") is not None:
            try:
                job.assistant_turns_count = int(msg["assistant_turns_count"])
            except (TypeError, ValueError):
                pass

        # Evaluate downgrade & Gemini blanket refusal BEFORE mutating alias binding so a degraded/refused
        # reply never clobbers expected model labels or finalizes a fresh Turn-1 send without auto-failover.
        ev = msg.get("event")
        eff_site = msg.get("site") or job.site
        active_cid = job.client_id or (client.client_id if client else None)

        if ev == "completed" and not in_backup_pass:
            suspected, sev, reason = assess_model_downgrade(
                site=eff_site,
                expected_model=job.expected_model,
                actual_model_label=job.model_label,
                turn_model_slug=job.turn_model_slug,
                downgrade_notice=job.downgrade_notice,
                elapsed_sec=max(0.0, time.time() - job.created_at),
                thinking_sec=job.thinking_sec,
                kind=job.kind,
                had_attachments=bool(job.attachment_paths),
                prompt_chars=len(job.prompt or ""),
            )
            job.model_downgrade_suspected = suspected
            job.model_downgrade_severity = sev
            job.model_downgrade_reason = reason
            if suspected and sev == "confirmed":
                self.mark_profile_cooldown(
                    active_cid,
                    eff_site,
                    reason=reason or "model_downgrade",
                    severity=sev,
                )
                alts = self.find_alternate_profiles(
                    eff_site,
                    exclude_client_ids=[active_cid] if active_cid else None,
                    only_healthy=True,
                )
                job.alternate_profiles = alts
                job.failover_recommended = bool(alts)

            if msg.get("tab_hidden_at_submit") is not None:
                job.tab_hidden_at_submit = bool(msg.get("tab_hidden_at_submit"))

            refused, refusal_kind, refusal_reason = classify_gemini_refusal(
                site=eff_site,
                markdown=str(msg.get("markdown") or ""),
                payload_bytes=job._payload_bytes,
            )
            if refused:
                if job.tab_hidden_at_submit is True and refusal_kind == "account_blanket_refusal":
                    refusal_kind = "hidden_tab_refusal"
                if job.tab_hidden_at_submit is True and refusal_reason:
                    refusal_reason = (
                        f"{refusal_reason} (tab was hidden/occluded at submit — bring the Gemini tab "
                        f"visible on screen and retry, or fail over to ChatGPT 6.3 Astra Pro)"
                    )
                job.refusal_suspected = True
                job.refusal_kind = refusal_kind
                job.refusal_reason = refusal_reason
                if job.kind == "send":
                    is_fresh_turn1 = job._pre_send_is_fresh or job.assistant_turns_count == 1
                    if refusal_kind in {"token_limit_likely", "hidden_tab_refusal"}:
                        # Likely Gemini token/context ceiling OR hidden-tab anti-automation refusal:
                        # Do NOT 24h-ban the healthy Gemini profile — route directly to ChatGPT (6.3 Astra Pro)
                        # on fresh Turn 1, or warn clearly on Turn 2+ to bring the Gemini tab visible!
                        gpt_alts = self.find_alternate_profiles(
                            "chatgpt",
                            exclude_client_ids=None,
                            only_healthy=True,
                        )
                        job.fallback_site = "chatgpt"
                        job.alternate_profiles = gpt_alts
                        job.failover_recommended = bool(gpt_alts)
                        can_auto_gpt = (
                            job.auto_failover
                            and not job._failover_attempted
                            and bool(gpt_alts)
                            and is_fresh_turn1
                        )
                        if can_auto_gpt:
                            job._failover_next_client_id = gpt_alts[0]
                            job._failover_next_site = "chatgpt"
                            job._failover_next_reason = (
                                "gemini_hidden_tab_refusal_to_chatgpt"
                                if refusal_kind == "hidden_tab_refusal"
                                else "gemini_token_limit_to_chatgpt"
                            )
                            job.failover_from_client_id = active_cid
                            job.failover_from_site = "gemini"
                            job.state = "dispatching"
                            reason_tag = (
                                "Gemini refused while tab was hidden/occluded"
                                if refusal_kind == "hidden_tab_refusal"
                                else "Gemini likely hit token limit"
                            )
                            job.phase_detail = (
                                f"{reason_tag} on {active_cid} ({refusal_reason}); "
                                f"auto-routing directly to ChatGPT (6.3 Astra Pro) on {gpt_alts[0]}"
                            )
                            self._notify_job(job)
                            return
                    else:
                        self.mark_profile_cooldown(
                            active_cid,
                            "gemini",
                            reason=refusal_reason or "gemini_refusal",
                            severity="confirmed",
                            duration_sec=GEMINI_REFUSAL_COOLDOWN_SEC,
                        )
                        alts = self.find_alternate_profiles(
                            "gemini",
                            exclude_client_ids=[active_cid] if active_cid else None,
                            only_healthy=True,
                        )
                        if alts:
                            job.alternate_profiles = alts
                            job.failover_recommended = True
                            can_auto_failover = (
                                job.auto_failover
                                and not job._failover_attempted
                                and is_fresh_turn1
                            )
                            if can_auto_failover:
                                job._failover_next_client_id = alts[0]
                                job._failover_next_site = "gemini"
                                job._failover_next_reason = "gemini_refusal_failover"
                                job.failover_from_client_id = active_cid
                                job.failover_from_site = "gemini"
                                job.state = "dispatching"
                                job.phase_detail = (
                                    f"Gemini blanket refusal detected on {active_cid}; "
                                    f"auto-switching to healthy profile {alts[0]}"
                                )
                                self._notify_job(job)
                                return
                        else:
                            # No healthy alternate Gemini profile remains -> fall back directly to ChatGPT (6.3 Astra Pro)
                            gpt_alts = self.find_alternate_profiles(
                                "chatgpt",
                                exclude_client_ids=None,
                                only_healthy=True,
                            )
                            job.fallback_site = "chatgpt" if gpt_alts else None
                            job.alternate_profiles = gpt_alts
                            job.failover_recommended = bool(gpt_alts)
                            can_auto_gpt = (
                                job.auto_failover
                                and not job._failover_attempted
                                and bool(gpt_alts)
                                and is_fresh_turn1
                            )
                            if can_auto_gpt:
                                job._failover_next_client_id = gpt_alts[0]
                                job._failover_next_site = "chatgpt"
                                job._failover_next_reason = "gemini_refusal_to_chatgpt"
                                job.failover_from_client_id = active_cid
                                job.failover_from_site = "gemini"
                                job.state = "dispatching"
                                job.phase_detail = (
                                    f"Gemini blanket refusal on {active_cid} with no healthy Gemini backup; "
                                    f"auto-routing directly to ChatGPT (6.3 Astra Pro) on {gpt_alts[0]}"
                                )
                                self._notify_job(job)
                                return

        preserve_model = (
            job.expected_model
            if ((job.model_downgrade_suspected or job.refusal_suspected) and job.expected_model)
            else job.model_label
        )
        if (job.kind == "send" and job.expected_model == CHATGPT_WEB_MODEL
                and not _matches_web_model({"model_label": job.model_label}, CHATGPT_WEB_MODEL)):
            # A failed preflight can report a non-Pro toolbar. Keep the
            # binding's previous requirement so the next send still checks it.
            preserve_model = None
        if msg.get("thread_url"):
            incoming_url = str(msg["thread_url"])
            job.thread_url = incoming_url
            # Keep bound alias URL/title/model fresh ONLY when transitioning from a non-specific/temporary URL
            # (e.g. / or /project or /c/local-chatgpt...) -> NEVER hijack an already-permanent /c/<idA> binding
            # if the user manually clicked a different chat /c/<idB> in that same Chrome tab!
            alias = job.target.get("alias")
            if alias and alias in self.bindings and not job.refusal_suspected:
                old_url = str(self.bindings[alias].get("thread_url") or "")
                old_norm = self._norm_thread_url(old_url)
                new_norm = self._norm_thread_url(incoming_url)
                old_is_perm = is_specific_conversation_url(old_norm) and "/c/local-chatgpt" not in old_norm
                # A completion may report a canonical conversation URL, but a
                # temporary navigation back to home must not retire a valid one.
                completed_conversation = ev == "completed" and is_specific_conversation_url(new_norm)
                if completed_conversation or not old_is_perm or old_norm == new_norm:
                    self._upsert_binding(
                        alias,
                        site=msg.get("site") or job.site,
                        tab_id=job.tab_id,
                        thread_url=incoming_url,
                        title=str(msg.get("title") or ""),
                        model_label=preserve_model,
                        client_id=client.client_id if client else None,
                        rollover_reason="auto_nav",
                    )
        elif preserve_model and not job.refusal_suspected:
            alias = job.target.get("alias")
            if alias and alias in self.bindings and self.bindings[alias].get("model_label") != preserve_model:
                self.bindings[alias]["model_label"] = preserve_model
                self.bindings[alias]["updated_at"] = time.time()
                self._save_bindings()
        if msg.get("site"):
            job.site = msg["site"]
        if msg.get("delivery_mode"):
            job.delivery_mode = msg["delivery_mode"]

        if ev == "progress":
            new_state = msg.get("state") or job.state
            if new_state in {"sending", "generating", "waiting_human"}:
                job.state = new_state
            job.phase_detail = str(msg.get("detail") or "")
            job.waiting_reason = msg.get("waiting_reason")
            if isinstance(msg.get("current_chars"), int):
                job.current_chars = msg["current_chars"]
            self._notify_job(job)
        elif ev == "completed":
            if msg.get("turns_count") is not None:
                try:
                    job.turns_count = int(msg["turns_count"])
                except (TypeError, ValueError):
                    pass
            if msg.get("user_turns_count") is not None:
                try:
                    job.user_turns_count = int(msg["user_turns_count"])
                except (TypeError, ValueError):
                    pass
            if msg.get("assistant_turns_count") is not None:
                try:
                    job.assistant_turns_count = int(msg["assistant_turns_count"])
                except (TypeError, ValueError):
                    pass
            if isinstance(msg.get("scroll_debug"), dict):
                job.scroll_debug = msg["scroll_debug"]
            if msg.get("reloaded") is not None:
                job.reloaded = bool(msg["reloaded"])
            markdown = str(msg.get("markdown") or "").strip()
            raw_downloaded = list(msg.get("downloaded_files") or [])
            raw_dl_debug = list(msg.get("download_debug") or [])
            ext_failed = list(msg.get("failed_downloads") or [])
            uploaded_names = [Path(p).name for p in job.attachment_paths]

            if in_backup_pass:
                # Merge newly downloaded backup files while ALWAYS preserving the original full primary reply!
                merged_downloads: list[dict[str, Any]] = []
                new_downloads: list[dict[str, Any]] = []
                seen_dl_sigs: set[tuple[str, int]] = set()
                for idx, item in enumerate([*job._saved_primary_downloads, *raw_downloaded]):
                    if not isinstance(item, dict):
                        continue
                    sig = (_normalize_attachment_basename(item.get("filename")), int(item.get("fileSize") or 0))
                    if sig in seen_dl_sigs:
                        continue
                    seen_dl_sigs.add(sig)
                    merged_downloads.append(item)
                    if idx >= len(job._saved_primary_downloads):
                        new_downloads.append(item)
                merged_debug = [
                    *job._saved_primary_download_debug,
                    {"backup_link_pass": True},
                    *raw_dl_debug,
                ]
                remaining_failed = assess_broken_download_links(
                    site=eff_site,
                    markdown=job._saved_primary_markdown,
                    downloaded_files=merged_downloads,
                    extension_failed_downloads=[*job.failed_downloads, *ext_failed],
                    uploaded_filenames=uploaded_names,
                    download_attachments=job.download_attachments,
                )
                job.failed_downloads = remaining_failed
                job.attachment_download_failed = bool(remaining_failed)

                # Restore primary reply telemetry so fast backup follow-up doesn't overwrite Pro metadata
                pmeta = job._saved_primary_meta
                if pmeta.get("model_label") is not None:
                    job.model_label = pmeta["model_label"]
                if pmeta.get("turn_model_slug") is not None:
                    job.turn_model_slug = pmeta["turn_model_slug"]
                if pmeta.get("thinking_sec") is not None:
                    job.thinking_sec = pmeta["thinking_sec"]

                save_md = job._saved_primary_markdown or markdown
                has_non_svg_dl = any(
                    isinstance(it, dict) and it.get("source") not in _INLINE_VISUAL_SOURCES for it in merged_downloads
                )
                if not has_non_svg_dl and len(markdown) >= 240:
                    save_md = f"{save_md}\n\n---\n\n## Backup Link Follow-Up Reply\n\n{markdown}"
                try:
                    final_markdown = self._write_output_files(
                        job,
                        save_md,
                        job._saved_primary_thoughts,
                        new_downloads,
                        merged_debug,
                        preserve_attachments=True,
                    )
                    job.state = "done"
                    job.response_chars = len(final_markdown)
                    job.response_preview = final_markdown[:400]
                    if remaining_failed:
                        miss_names = ", ".join(x.get("filename") or "attachment" for x in remaining_failed[:6])
                        job.phase_detail = (
                            f"saved markdown output — WARNING: ChatGPT attachment download still failed "
                            f"after backup-link request ({miss_names}); inspect thread or request inline output"
                        )
                    else:
                        job.phase_detail = (
                            "saved markdown output (auto-recovered broken attachment link via backup-link follow-up)"
                        )
                    job.waiting_reason = None
                    job.finished_at = time.time()
                except Exception as exc:
                    job.state = "error"
                    job.error = f"failed writing output_md: {exc}"
                    job.finished_at = time.time()
                self._notify_job(job)
                return

            if not markdown:
                job.state = "error"
                job.error = "extension returned empty markdown response"
                job.finished_at = time.time()
                self._notify_job(job)
                return

            broken_downloads = assess_broken_download_links(
                site=eff_site,
                markdown=markdown,
                downloaded_files=raw_downloaded,
                extension_failed_downloads=ext_failed,
                uploaded_filenames=uploaded_names,
                download_attachments=job.download_attachments,
            )
            job.failed_downloads = broken_downloads
            job.attachment_download_failed = bool(broken_downloads)
            can_auto_backup = (
                bool(broken_downloads)
                and job.kind == "send"
                and job.download_attachments
                and job.auto_retry_broken_downloads
                and (eff_site or "").lower() == "chatgpt"
                and not job._backup_link_attempted
                and not job.refusal_suspected
                and not job.thread_limit_reached
                and not job.model_downgrade_suspected
            )
            if can_auto_backup:
                missing_names = ", ".join(x.get("filename") or "attachment" for x in broken_downloads[:6])
                # The follow-up can fail at publication, transport, or browser
                # dispatch. Persist the first answer before any of those awaits.
                try:
                    primary = self._write_output_files(
                        job, markdown, msg.get("thoughts"), raw_downloaded, raw_dl_debug,
                    )
                except Exception as exc:
                    job.state = "error"
                    job.error = f"failed writing primary output_md: {exc}"
                    job.finished_at = time.time()
                    self._notify_job(job)
                    return
                job.response_chars = len(primary)
                job.response_preview = primary[:400]
                job._saved_primary_markdown = primary
                job._saved_primary_thoughts = msg.get("thoughts")
                # Keep the original download evidence for link checks only.
                # The bytes and any extracted files are already on disk.
                job._saved_primary_downloads = [
                    {k: v for k, v in item.items() if k != "contentBase64"}
                    for item in raw_downloaded if isinstance(item, dict)
                ]
                job._saved_primary_download_debug = raw_dl_debug
                job._saved_primary_meta = {
                    "model_label": job.model_label,
                    "turn_model_slug": job.turn_model_slug,
                    "thinking_sec": job.thinking_sec,
                }
                job._backup_link_prompt = (
                    f"The attachment download link(s) from your previous reply could not be downloaded ({missing_names}). "
                    f"Please do NOT repeat the full text analysis from above; simply generate a fresh backup download link "
                    f"(keeping the exact original filename(s) and full contents unchanged; if the sandbox file expired or was lost, "
                    f"re-write the file and provide a fresh downloadable link)."
                )
                job._backup_link_pending = True
                job.state = "dispatching"
                job.phase_detail = (
                    f"ChatGPT attachment link broken ({missing_names}); "
                    f"automatically requesting backup download link in same thread"
                )
                self._notify_job(job)
                return

            try:
                final_markdown = self._write_output_files(
                    job,
                    markdown,
                    msg.get("thoughts"),
                    raw_downloaded,
                    raw_dl_debug,
                )
                job.state = "done"
                job.response_chars = len(final_markdown)
                job.response_preview = final_markdown[:400]
                if job.refusal_suspected:
                    if job.refusal_kind == "hidden_tab_refusal":
                        alt_hint = (
                            f" (fallback_site=chatgpt, failover_recommended=true, alternates={job.alternate_profiles})"
                            if job.failover_recommended
                            else ""
                        )
                        job.phase_detail = (
                            f"saved markdown output — WARNING: Gemini refused while tab was hidden/occluded: "
                            f"{job.refusal_reason}{alt_hint}"
                        )
                    elif job.refusal_kind == "token_limit_likely" or job.fallback_site == "chatgpt":
                        alt_hint = (
                            f" (fallback_site=chatgpt, failover_recommended=true, alternates={job.alternate_profiles})"
                            if job.failover_recommended
                            else " (fallback_site=chatgpt)"
                        )
                        job.phase_detail = (
                            f"saved markdown output — WARNING: Gemini likely hit token limit / text-AI refusal: "
                            f"{job.refusal_reason} — route directly to ChatGPT (6.3 Astra Pro){alt_hint}"
                        )
                    else:
                        alt_hint = (
                            f" (failover_recommended=true, alternates={job.alternate_profiles})"
                            if job.failover_recommended
                            else ""
                        )
                        job.phase_detail = (
                            f"saved markdown output — WARNING: Gemini blanket refusal detected: "
                            f"{job.refusal_reason}{alt_hint}"
                        )
                elif job.stream_stalled:
                    job.phase_detail = (
                        f"saved partial markdown output — WARNING: Gemini stream stalled (zombie Stop button): "
                        f"{job.stream_stall_reason or 'inspect tail for truncation and open a fresh thread before next send'}"
                    )
                elif job.model_downgrade_suspected:
                    job.phase_detail = (
                        f"saved markdown output — WARNING: possible model downgrade ({job.model_downgrade_severity}): "
                        f"{job.model_downgrade_reason}"
                    )
                elif job.attachment_download_failed:
                    miss_names = ", ".join(x.get("filename") or "attachment" for x in job.failed_downloads[:6])
                    job.phase_detail = (
                        f"saved markdown output — WARNING: ChatGPT attachment link broken / failed to download "
                        f"({miss_names}); send a follow-up in the same thread asking ChatGPT to generate a backup download link"
                    )
                elif job.thread_limit_reached:
                    job.phase_detail = (
                        "saved markdown output (thread length limit reached; rollover recommended before next send)"
                    )
                elif job.auto_failover_used and job.failover_from_site and job.failover_from_site != job.site:
                    job.phase_detail = (
                        f"saved markdown output (auto-routed from {job.failover_from_site} "
                        f"on {job.failover_from_client_id} to {job.site} "
                        f"({job.model_label or job.expected_model or '6.3 Astra Pro'}) on {job.client_id})"
                    )
                elif job.auto_failover_used and job.failover_from_client_id:
                    job.phase_detail = (
                        f"saved markdown output (auto-failed over from {job.failover_from_client_id} "
                        f"to {job.client_id})"
                    )
                elif job.in_place_model_upgraded:
                    job.phase_detail = (
                        f"saved markdown output (upgraded legacy ChatGPT thread in-place to "
                        f"{job.model_label or '6.3 Astra Pro'})"
                    )
                else:
                    job.phase_detail = "saved markdown output"
                job.waiting_reason = None
                job.finished_at = time.time()
                self._touch_binding_activity(job, job.finished_at)
            except Exception as exc:
                job.state = "error"
                job.error = f"failed writing output_md: {exc}"
                job.finished_at = time.time()
            self._notify_job(job)
        elif ev == "failed":
            err_code = str(msg.get("error_code") or "") or None
            err_text = str(msg.get("error") or "unknown extension error")
            # background.js sends this specific rejection before staging any files.
            # A late failure from submit_turn has a tab ID or "sending" state.
            if (not in_backup_pass and job.kind == "send" and job.state == "dispatching"
                    and job.expected_model == CHATGPT_WEB_MODEL and not job._retried_selection
                    and err_code == "model_mismatch" and not msg.get("model_label")
                    and msg.get("tab_id") is None and err_text.endswith("active unknown. Nothing sent.")
                    and job.target.get("alias") and expected_cid):
                job._retry_selection = True
                job.phase_detail = "No submission. Verifying the active model again in the same tab"
                self._notify_job(job)
                return
            if in_backup_pass:
                self._finalize_primary_after_backup_failure(job, err_text)
                return
            if err_code == "gemini_refusal" and (eff_site or "").lower() == "gemini":
                job.refusal_suspected = True
                job.refusal_kind = "account_blanket_refusal"
                job.refusal_reason = err_text
                self.mark_profile_cooldown(
                    active_cid,
                    "gemini",
                    reason=err_text,
                    severity="confirmed",
                    duration_sec=GEMINI_REFUSAL_COOLDOWN_SEC,
                )
                alts = self.find_alternate_profiles(
                    "gemini",
                    exclude_client_ids=[active_cid] if active_cid else None,
                    only_healthy=True,
                )
                is_fresh_turn1 = job._pre_send_is_fresh or job.assistant_turns_count == 1
                if alts:
                    job.alternate_profiles = alts
                    job.failover_recommended = True
                    can_auto_failover = (
                        job.kind == "send"
                        and job.auto_failover
                        and not job._failover_attempted
                        and is_fresh_turn1
                    )
                    if can_auto_failover:
                        job._failover_next_client_id = alts[0]
                        job._failover_next_site = "gemini"
                        job._failover_next_reason = "gemini_refusal_failover"
                        job.failover_from_client_id = active_cid
                        job.failover_from_site = "gemini"
                        job.state = "dispatching"
                        job.phase_detail = (
                            f"Gemini bootstrap refusal on {active_cid}; "
                            f"auto-switching to healthy profile {alts[0]}"
                        )
                        self._notify_job(job)
                        return
                else:
                    gpt_alts = self.find_alternate_profiles(
                        "chatgpt",
                        exclude_client_ids=None,
                        only_healthy=True,
                    )
                    job.fallback_site = "chatgpt" if gpt_alts else None
                    job.alternate_profiles = gpt_alts
                    job.failover_recommended = bool(gpt_alts)
                    can_auto_gpt = (
                        job.kind == "send"
                        and job.auto_failover
                        and not job._failover_attempted
                        and bool(gpt_alts)
                        and is_fresh_turn1
                    )
                    if can_auto_gpt:
                        job._failover_next_client_id = gpt_alts[0]
                        job._failover_next_site = "chatgpt"
                        job._failover_next_reason = "gemini_refusal_to_chatgpt"
                        job.failover_from_client_id = active_cid
                        job.failover_from_site = "gemini"
                        job.state = "dispatching"
                        job.phase_detail = (
                            f"Gemini bootstrap refusal on {active_cid} with no healthy Gemini backup; "
                            f"auto-routing directly to ChatGPT (6.3 Astra Pro) on {gpt_alts[0]}"
                        )
                        self._notify_job(job)
                        return

            job.state = "error"
            job.error = err_text
            if err_code:
                job.error_code = err_code
            if job.error_code == "thread_limit_reached" or msg.get("thread_limit_reached"):
                job.thread_limit_reached = True
                if not job.suggested_new_thread_url:
                    job.suggested_new_thread_url = derive_new_thread_url(job.thread_url, job.site)
            job.phase_detail = str(msg.get("detail") or "")
            job.finished_at = time.time()
            self._notify_job(job)

    def _finalize_primary_after_backup_failure(self, job: RelayJob, err_note: str) -> None:
        """Preserve and save the already-completed primary reply if backup-link follow-up fails or times out."""
        pmeta = job._saved_primary_meta
        if pmeta.get("model_label") is not None:
            job.model_label = pmeta["model_label"]
        if pmeta.get("turn_model_slug") is not None:
            job.turn_model_slug = pmeta["turn_model_slug"]
        if pmeta.get("thinking_sec") is not None:
            job.thinking_sec = pmeta["thinking_sec"]
        save_md = job._saved_primary_markdown or ""
        miss_names = ", ".join(x.get("filename") or "attachment" for x in job.failed_downloads[:6]) or "attachment"
        job.attachment_download_failed = True
        job.backup_link_requested = True
        try:
            final_markdown = self._write_output_files(
                job,
                save_md,
                job._saved_primary_thoughts,
                [],
                [*job._saved_primary_download_debug, {"backup_link_error": err_note}],
                preserve_attachments=True,
            )
            job.state = "done"
            job.error = None
            job.error_code = None
            job.response_chars = len(final_markdown)
            job.response_preview = final_markdown[:400]
            job.phase_detail = (
                f"saved markdown output — WARNING: ChatGPT attachment link broken ({miss_names}); "
                f"automatic backup-link request failed ({err_note}); ask ChatGPT in the same thread for a backup link"
            )
            job.waiting_reason = None
            job.finished_at = time.time()
        except Exception as exc:
            job.state = "error"
            job.error = f"failed writing preserved primary output_md: {exc}"
            job.finished_at = time.time()
        self._notify_job(job)

    @staticmethod
    def _file_sha256(path: Path) -> str:
        h = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()

    @staticmethod
    def _safe_extract_zip(
        zip_path: Path,
        extract_root: Path,
        *,
        max_files: int = 200,
        max_total_bytes: int = 100 * 1024 * 1024,
    ) -> dict[str, Any]:
        """Safely auto-extract a .zip attachment with Zip-Slip, symlink, and zip-bomb guards."""
        extract_root.mkdir(parents=True, exist_ok=True)
        root_real = os.path.realpath(str(extract_root))
        extracted: list[dict[str, Any]] = []
        skipped: list[dict[str, str]] = []
        total_written = 0

        try:
            with zipfile.ZipFile(zip_path, "r") as zf:
                for info in zf.infolist():
                    raw_name = info.filename or ""
                    if not raw_name or info.is_dir():
                        continue
                    # Reject symlinks inside zip archives
                    mode = (info.external_attr >> 16) & 0o170000
                    if mode == stat.S_IFLNK:
                        skipped.append({"member": raw_name, "reason": "symlink_blocked"})
                        continue
                    # Normalize separators & reject absolute / traversal paths (Zip-Slip guard)
                    norm_posix = raw_name.replace("\\", "/")
                    parts = [p for p in norm_posix.split("/") if p not in ("", ".")]
                    if (
                        norm_posix.startswith("/")
                        or re.match(r"^[A-Za-z]:", norm_posix)
                        or not parts
                        or any(p == ".." for p in parts)
                    ):
                        skipped.append({"member": raw_name, "reason": "path_traversal_blocked"})
                        continue
                    if len(extracted) >= max_files:
                        skipped.append({"member": raw_name, "reason": f"max_files_exceeded({max_files})"})
                        continue
                    dest = extract_root.joinpath(*parts)
                    dest_real = os.path.realpath(str(dest))
                    try:
                        if os.path.commonpath([root_real, dest_real]) != root_real or dest_real == root_real:
                            skipped.append({"member": raw_name, "reason": "escape_root_blocked"})
                            continue
                    except ValueError:
                        skipped.append({"member": raw_name, "reason": "escape_root_blocked"})
                        continue

                    dest.parent.mkdir(parents=True, exist_ok=True)
                    h = hashlib.sha256()
                    written = 0
                    overflow = False
                    fd, tmp = tempfile.mkstemp(prefix=".unzip-", suffix=".tmp", dir=dest.parent)
                    try:
                        with zf.open(info, "r") as src_fh, os.fdopen(fd, "wb") as dst_fh:
                            while True:
                                chunk = src_fh.read(65536)
                                if not chunk:
                                    break
                                if total_written + written + len(chunk) > max_total_bytes:
                                    overflow = True
                                    break
                                dst_fh.write(chunk)
                                h.update(chunk)
                                written += len(chunk)
                        if overflow:
                            os.unlink(tmp)
                            skipped.append({"member": raw_name, "reason": f"max_total_bytes_exceeded({max_total_bytes})"})
                            continue
                        os.replace(tmp, dest)
                    finally:
                        if os.path.exists(tmp):
                            os.unlink(tmp)
                    total_written += written
                    extracted.append({
                        "relpath": "/".join(parts),
                        "name": dest.name,
                        "path": str(dest),
                        "size_bytes": written,
                        "sha256": h.hexdigest(),
                    })
        except zipfile.BadZipFile as exc:
            return {
                "extract_dir": str(extract_root),
                "extracted_files": [],
                "skipped": [{"member": zip_path.name, "reason": f"bad_zip: {exc}"}],
            }

        return {
            "extract_dir": str(extract_root),
            "extracted_files": extracted,
            "skipped": skipped,
        }

    @staticmethod
    def _decode_data_svg_uri(uri: str) -> bytes | None:
        m = re.match(r"^data:image/svg\+xml([^,]*),(.*)$", uri.strip(), flags=re.IGNORECASE | re.DOTALL)
        if not m:
            return None
        meta = (m.group(1) or "").lower()
        payload = m.group(2) or ""
        if not payload:
            return None
        try:
            if re.search(r";base64\b", meta):
                raw = base64.b64decode(re.sub(r"\s+", "", payload))
            else:
                raw = urllib.parse.unquote(payload).encode("utf-8")
        except Exception:
            return None
        text = raw.decode("utf-8", errors="replace").strip()
        if not text or not re.search(r"<svg[\s>]", text, flags=re.IGNORECASE):
            return None
        return text.encode("utf-8")

    @staticmethod
    def _sanitize_svg_slug(label: str) -> str:
        if not label:
            return ""
        cleaned = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", label.strip())
        return cleaned.strip("_")[:40]

    @staticmethod
    def _extract_svg_label(svg_text: str, fallback_alt: str = "") -> str:
        if fallback_alt and fallback_alt.strip():
            return fallback_alt.strip()
        tm = re.search(r"<title[^>]*>([^<]+)</title>", svg_text, flags=re.IGNORECASE)
        if tm and tm.group(1).strip():
            return tm.group(1).strip()
        texts: list[str] = []
        for match in re.finditer(r"<text\b[^>]*>([\s\S]*?)</text>", svg_text, flags=re.IGNORECASE):
            t = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", match.group(1))).strip()
            if len(t) > 1:
                texts.append(t)
                if len(texts) >= 3:
                    break
        return " - ".join(texts)[:60]

    @staticmethod
    def _format_relative_md_link(target: Path, base_dir: Path) -> str:
        try:
            rel = os.path.relpath(target, base_dir).replace("\\", "/")
        except ValueError:
            rel = str(target).replace("\\", "/")
        return rel.replace(" ", "%20")

    @staticmethod
    def _write_unique_attachment_bytes(dest_dir: Path, filename: str, raw_bytes: bytes) -> Path:
        safe_name = Path(filename or "attachment.bin").name
        target = dest_dir / safe_name
        if target.exists():
            stem, suf = target.stem, target.suffix
            idx = 1
            while True:
                cand = dest_dir / f"{stem}_{idx}{suf}"
                if not cand.exists():
                    target = cand
                    break
                idx += 1
        fd, tmp = tempfile.mkstemp(prefix=".att-", suffix=".tmp", dir=dest_dir)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(raw_bytes)
            os.replace(tmp, target)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        return target

    def _finalize_attachment_entry(
        self,
        target: Path,
        dest_dir: Path,
        mime: str,
        *,
        source: str = "",
        alt: str = "",
    ) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "name": target.name,
            "path": str(target),
            "size_bytes": target.stat().st_size,
            "sha256": self._file_sha256(target),
            "mime": mime,
        }
        if source:
            entry["source"] = source
        if alt:
            entry["alt"] = alt
        if target.suffix.lower() == ".zip" or (target.stat().st_size >= 22 and zipfile.is_zipfile(target)):
            extract_dir = dest_dir / f"{target.stem}_extracted"
            idx = 1
            while extract_dir.exists():
                extract_dir = dest_dir / f"{target.stem}_extracted_{idx}"
                idx += 1
            uz = self._safe_extract_zip(target, extract_dir)
            entry["extract_dir"] = uz["extract_dir"]
            entry["extracted_files"] = uz["extracted_files"]
            if uz["skipped"]:
                entry["extract_skipped"] = uz["skipped"]
        return entry

    def _attachments_dest_dir(self, job: RelayJob, out_path: Path) -> Path:
        return (
            normalize_local_path(job.attachments_dir)
            if job.attachments_dir
            else (out_path.parent / "attachments")
        )

    def _collect_downloaded_attachments(
        self,
        job: RelayJob,
        out_path: Path,
        downloaded_files: list[dict[str, Any]],
        placeholder_map: dict[str, Path] | None = None,
    ) -> list[dict[str, Any]]:
        if not downloaded_files:
            return []
        dest_dir = self._attachments_dest_dir(job, out_path)
        dest_dir.mkdir(parents=True, exist_ok=True)
        collected: list[dict[str, Any]] = []
        staging_dirs: set[Path] = set()
        for item in downloaded_files:
            source = str(item.get("source") or "")
            alt = str(item.get("alt") or "")
            placeholder = str(item.get("placeholder") or "")
            # 1) Preferred 100% silent in-memory transfer (zero Chrome download UI, zero Downloads/ folder!)
            b64 = item.get("contentBase64")
            if isinstance(b64, str) and b64:
                raw_bytes = base64.b64decode(b64)
                target = self._write_unique_attachment_bytes(
                    dest_dir,
                    item.get("filename") or "attachment.bin",
                    raw_bytes,
                )
                if placeholder and placeholder_map is not None:
                    placeholder_map[placeholder] = target
                collected.append(
                    self._finalize_attachment_entry(
                        target, dest_dir, item.get("mime") or "", source=source, alt=alt
                    )
                )
                continue

            # 2) Fallback: move staged file from Chrome Downloads
            raw_full = item.get("fullPath") or ""
            if not raw_full:
                continue
            try:
                src = normalize_local_path(raw_full)
            except ValueError:
                continue
            if not src.is_file():
                continue
            safe_name = Path(item.get("filename") or src.name).name
            target = dest_dir / safe_name
            if target.exists():
                stem, suf = target.stem, target.suffix
                idx = 1
                while True:
                    cand = dest_dir / f"{stem}_{idx}{suf}"
                    if not cand.exists():
                        target = cand
                        break
                    idx += 1
            if src.parent.name == job.job_id and src.parent.parent.name == "aris-relay":
                staging_dirs.add(src.parent)
            shutil.move(str(src), str(target))
            if placeholder and placeholder_map is not None:
                placeholder_map[placeholder] = target
            collected.append(
                self._finalize_attachment_entry(
                    target, dest_dir, item.get("mime") or "", source=source, alt=alt
                )
            )
        # Clean up empty staging folders inside Windows Downloads/aris-relay/
        for sdir in staging_dirs:
            try:
                if sdir.is_dir() and not any(sdir.iterdir()):
                    sdir.rmdir()
                parent = sdir.parent
                if parent.name == "aris-relay" and parent.is_dir() and not any(parent.iterdir()):
                    parent.rmdir()
            except OSError:
                pass
        return collected

    def _export_inline_markdown_data_svgs(
        self,
        job: RelayJob,
        out_path: Path,
        markdown: str,
        start_index: int = 1,
    ) -> tuple[str, list[dict[str, Any]]]:
        if "data:image/svg+xml" not in markdown.lower():
            return markdown, []
        pattern = re.compile(
            r"!\[([^\]]*)\]\((?:<(data:image/svg\+xml[^>\r\n]+)>|(data:image/svg\+xml[^)\s]+))\)",
            flags=re.IGNORECASE,
        )
        dest_dir: Path | None = None
        extra_collected: list[dict[str, Any]] = []
        counter = start_index

        def _repl(match: re.Match[str]) -> str:
            nonlocal dest_dir, counter
            alt_text = match.group(1) or ""
            uri = match.group(2) or match.group(3) or ""
            svg_bytes = self._decode_data_svg_uri(uri)
            if not svg_bytes:
                return match.group(0)
            if dest_dir is None:
                dest_dir = self._attachments_dest_dir(job, out_path)
                dest_dir.mkdir(parents=True, exist_ok=True)
            svg_text = svg_bytes.decode("utf-8", errors="replace")
            label = self._extract_svg_label(svg_text, alt_text)
            slug = self._sanitize_svg_slug(label)
            fname = f"svg_{counter:02d}{('_' + slug) if slug else ''}.svg"
            counter += 1
            target = self._write_unique_attachment_bytes(dest_dir, fname, svg_bytes)
            extra_collected.append(
                self._finalize_attachment_entry(
                    target,
                    dest_dir,
                    "image/svg+xml",
                    source="inline_data_svg",
                    alt=label or target.stem,
                )
            )
            rel_link = self._format_relative_md_link(target, out_path.parent)
            safe_alt = re.sub(r"[\[\]\r\n]+", " ", alt_text or label or target.stem).strip()
            return f"![{safe_alt}]({rel_link})"

        rewritten = pattern.sub(_repl, markdown)
        return rewritten, extra_collected

    def _write_output_files(
        self,
        job: RelayJob,
        markdown: str,
        thoughts: str | None,
        downloaded_files: list[dict[str, Any]] | None = None,
        download_debug: list[dict[str, Any]] | None = None,
        *,
        preserve_attachments: bool = False,
    ) -> str:
        out_path = normalize_local_path(job.output_md)
        placeholder_map: dict[str, Path] = {}
        collected = self._collect_downloaded_attachments(
            job, out_path, downloaded_files or [], placeholder_map=placeholder_map
        )
        if preserve_attachments:
            collected = [*job.downloaded_attachments, *collected]
        rewritten_md = markdown
        for placeholder, saved_path in placeholder_map.items():
            if placeholder in rewritten_md:
                rel_link = self._format_relative_md_link(saved_path, out_path.parent)
                rewritten_md = rewritten_md.replace(placeholder, rel_link)

        existing_svg_count = sum(
            1
            for item in collected
            if item.get("source") in _INLINE_VISUAL_SOURCES and str(item.get("mime") or "").lower() == "image/svg+xml"
        )
        rewritten_md, extra_svgs = self._export_inline_markdown_data_svgs(
            job, out_path, rewritten_md, start_index=existing_svg_count + 1
        )
        if extra_svgs:
            collected.extend(extra_svgs)
        job.downloaded_attachments = collected

        if job.include_frontmatter:
            fm_lines = [
                "---",
                f"relay_job_id: {job.job_id}",
                f"site: {job.site or ''}",
                f"thread_url: {job.thread_url or ''}",
                f"captured_at: {time.strftime('%Y-%m-%dT%H:%M:%S%z')}",
                "---",
                "",
            ]
            body = "\n".join(fm_lines) + rewritten_md + "\n"
        else:
            body = rewritten_md + "\n"
        atomic_write_text(out_path, body)
        # Hash the exact UTF-8 bytes written by atomic_write_text, including
        # frontmatter, rewritten attachment links and the terminal newline.
        job.response_sha256 = hashlib.sha256(body.encode("utf-8")).hexdigest()

        meta_path = out_path.with_suffix(out_path.suffix + ".meta.json")
        meta = {
            "job_id": job.job_id,
            "kind": job.kind,
            "site": job.site,
            "tab_id": job.tab_id,
            "thread_url": job.thread_url,
            "client_id": job.client_id,
            "expected_model": job.expected_model,
            "select_effort": job.select_effort,
            "model_label": job.model_label,
            "turn_model_slug": job.turn_model_slug,
            "thinking_sec": job.thinking_sec,
            "downgrade_notice": job.downgrade_notice,
            "model_downgrade_suspected": job.model_downgrade_suspected,
            "model_downgrade_severity": job.model_downgrade_severity,
            "model_downgrade_reason": job.model_downgrade_reason,
            "refusal_suspected": job.refusal_suspected,
            "refusal_kind": job.refusal_kind,
            "refusal_reason": job.refusal_reason,
            "tab_hidden_at_submit": job.tab_hidden_at_submit,
            "stream_stalled": job.stream_stalled,
            "stream_stall_reason": job.stream_stall_reason,
            "auto_failover_used": job.auto_failover_used,
            "failover_from_client_id": job.failover_from_client_id,
            "failover_from_site": job.failover_from_site,
            "fallback_site": job.fallback_site,
            "alternate_profiles": job.alternate_profiles,
            "failover_recommended": job.failover_recommended,
            "attachment_download_failed": job.attachment_download_failed,
            "failed_downloads": job.failed_downloads,
            "backup_link_requested": job.backup_link_requested,
            "repo_context": job.repo_context,
            "repo_context_injected": job.repo_context_injected,
            "repo_context_warning": job.repo_context_warning,
            "thread_limit_reached": job.thread_limit_reached,
            "suggested_new_thread_url": job.suggested_new_thread_url,
            "target": job.target,
            "delivery_mode": job.delivery_mode,
            "attachment_paths": job.attachment_paths,
            "downloaded_attachments": collected,
            "output_md": str(out_path),
            "response_chars": len(rewritten_md),
            "response_sha256": job.response_sha256,
            "duration_sec": round(time.time() - job.created_at, 1),
            "captured_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }
        if thoughts:
            meta["thoughts_chars"] = len(thoughts)
        if job.turns_count is not None:
            meta["turns_count"] = job.turns_count
        if job.user_turns_count is not None:
            meta["user_turns_count"] = job.user_turns_count
        if job.assistant_turns_count is not None:
            meta["assistant_turns_count"] = job.assistant_turns_count
        if job.scroll_debug is not None:
            meta["scroll_debug"] = job.scroll_debug
        if job.reloaded:
            meta["reloaded"] = True
        if download_debug:
            meta["download_debug"] = download_debug
        atomic_write_text(meta_path, json.dumps(meta, ensure_ascii=False, indent=2) + "\n")
        job.meta_path = str(meta_path)
        return rewritten_md

    async def rpc_extension(
        self,
        action: str,
        params: dict[str, Any],
        timeout: float = 10.0,
        client: ExtClient | None = None,
    ) -> dict[str, Any]:
        chosen = client or self._pick_client(target=params if isinstance(params, dict) else None)
        req_id = uuid.uuid4().hex[:12]
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending_rpc[req_id] = fut
        try:
            await chosen.ws.send_json({"type": "rpc", "req_id": req_id, "action": action, "params": params})
            return await asyncio.wait_for(fut, timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise RuntimeError(f"extension RPC '{action}' timed out after {timeout:g}s") from exc
        finally:
            self._pending_rpc.pop(req_id, None)

    async def refresh_tabs(self) -> list[dict[str, Any]]:
        active = self._active_clients()
        if active:
            async def _fetch_one(c: ExtClient) -> None:
                try:
                    res = await self.rpc_extension("list_tabs", {}, timeout=5.0, client=c)
                    if isinstance(res.get("tabs"), list):
                        c.tabs = res["tabs"]
                except Exception:
                    pass

            await asyncio.gather(*(_fetch_one(c) for c in active))
            return self._rebuild_tabs()
        return self.tabs

    def resolve_target(self, raw_target: dict[str, Any]) -> dict[str, Any]:
        target = dict(raw_target)
        alias = target.get("alias")
        if alias:
            b = self.bindings.get(alias)
            if not b:
                raise ValueError(
                    f"unknown tab alias {alias!r}; available aliases: {sorted(self.bindings.keys())}"
                )
            if target.get("client_id") and b.get("client_id") and target["client_id"] != b["client_id"]:
                raise ValueError("Requested profile conflicts with the bound alias. Use a dedicated alias.")
            if not target.get("site"):
                target["site"] = b.get("site")
            if target.get("tab_id") is None:
                target["tab_id"] = b.get("tab_id")
            if not target.get("client_id") and b.get("client_id"):
                target["client_id"] = b["client_id"]
            if not target.get("thread_url"):
                target["thread_url"] = b.get("thread_url")
        if target.get("thread_url") and not target.get("site"):
            u = target["thread_url"].lower()
            if "chatgpt.com" in u or "chat.openai.com" in u:
                target["site"] = "chatgpt"
            elif "gemini.google.com" in u:
                target["site"] = "gemini"
        return target

    async def submit_job(self, req: dict[str, Any], kind: str = "send") -> RelayJob:
        if not self.ext_ws or self.ext_ws.closed:
            raise RuntimeError(
                "Chrome extension is not connected. Open Chrome with the Web MD Relay extension enabled."
            )
        output_md = req.get("output_md")
        if not isinstance(output_md, str) or not output_md.strip():
            raise ValueError("output_md is required (absolute path to write the Markdown reply)")
        resolved_out = str(normalize_local_path(output_md))

        target = self.resolve_target(
            {
                "alias": req.get("alias"),
                "site": req.get("site"),
                "tab_id": req.get("tab_id"),
                "client_id": req.get("client_id"),
                "thread_url": req.get("thread_url"),
                "open_new_tab": bool(req.get("open_new_tab", False)),
            }
        )
        if not any(target.get(k) is not None for k in ("alias", "tab_id", "thread_url", "site")):
            raise ValueError("must specify one of alias, tab_id, thread_url, or site ('chatgpt'|'gemini')")

        mode = str(req.get("mode", "auto")).lower()
        if mode not in {"attach", "inline", "auto"}:
            raise ValueError("mode must be 'attach', 'inline', or 'auto'")

        md_files = req.get("md_files") or []
        if not isinstance(md_files, list) or not all(isinstance(x, str) for x in md_files):
            raise ValueError("md_files must be a list of absolute file paths")

        prompt = str(req.get("prompt") or "")
        repo_context: dict[str, Any] | None = None
        repo_context_injected = False
        repo_context_warning: str | None = None
        review_root = None
        if kind == "send":
            attachments = load_attachments(
                md_files,
                inline_mode=(mode == "inline"),
                stage_fn=self.stage_attachment,
            )
            if not prompt.strip() and not attachments:
                raise ValueError("send requires a non-empty prompt and/or at least one file in md_files")
            if not prompt.strip() and attachments:
                names = ", ".join(a["name"] for a in attachments)
                prompt = (
                    f"Please carefully review the attached file(s) ({names}) and provide a complete "
                    f"structured Markdown review and response in English."
                )
            candidate_repo_paths: list[str | Path] = []
            if req.get("repo_dir"):
                candidate_repo_paths.append(str(req["repo_dir"]))
            candidate_repo_paths.extend(md_files)
            if resolved_out:
                candidate_repo_paths.append(resolved_out)
            if req.get("cwd"):
                candidate_repo_paths.append(str(req["cwd"]))
            review_root = review_publish.review_root(
                requested=req.get("codex_review") is True,
                codex_client=req.get("codex_client") is True,
                project=normalize_local_path(req["repo_dir"]) if req.get("repo_dir") else None,
                files=[Path(resolved_out), *(normalize_local_path(p) for p in md_files)],
                alias=target.get("alias"),
            )
            if review_root is None:
                include_repo_ctx = bool(req.get("include_repo_context", True))
                prompt, repo_context, repo_context_injected = maybe_prepend_repo_context(
                    prompt,
                    candidate_paths=candidate_repo_paths,
                    has_attachments=bool(attachments),
                    enabled=include_repo_ctx,
                )
                repo_context_warning = validate_repo_context_guard(
                    prompt=prompt,
                    md_files=md_files,
                    output_md=resolved_out,
                    explicit_repo_dir=(str(req["repo_dir"]).strip() if req.get("repo_dir") else None),
                    repo_context=repo_context,
                    include_repo_context=include_repo_ctx,
                    has_attachments=bool(attachments),
                    review_root=review_root,
                )
            if mode == "inline" and attachments:
                prompt = build_inline_bundle(prompt, attachments)
                attachments = []
        else:
            attachments = []

        raw_timeout = req.get("timeout_sec")
        timeout_sec = float(DEFAULT_TIMEOUT_SEC if raw_timeout is None else raw_timeout)
        if timeout_sec <= 0 or timeout_sec > 7200:
            raise ValueError("timeout_sec must be between 1 and 7200")
        stable_sec = float(req.get("stable_sec", 6.0))
        if stable_sec < 1.0 or stable_sec > 60.0:
            raise ValueError("stable_sec must be between 1 and 60")

        raw_att_dir = req.get("attachments_dir")
        resolved_att_dir = str(normalize_local_path(raw_att_dir)) if raw_att_dir else None

        bound_model = None
        alias_name = target.get("alias")
        if alias_name and alias_name in self.bindings:
            bound_model = self.bindings[alias_name].get("model_label")
        requested_model = str(req.get("expected_model") or req.get("model") or "").strip()
        expected_model = requested_model or (str(bound_model).strip() if bound_model else None)
        if kind == "send" and target.get("site") != "gemini" and expected_model:
            # Retain generic '6 Pro' here: the optional same-thread upgrade
            # below is distinct from a required Astra review.
            expected_model = normalize_chatgpt_web_model(expected_model, explicit=True)
        if review_root is not None and target.get("site") != "gemini":
            expected_model = CHATGPT_WEB_MODEL

        payload_bytes = len(prompt.encode("utf-8")) + sum(int(a.get("sizeBytes") or 0) for a in attachments)
        job_id = uuid.uuid4().hex[:16]
        pin = None
        if "review_id" in req:
            job_id = req["review_id"]
            if (not review_root or target.get("site") != "chatgpt" or not target.get("alias")
                    or not isinstance(job_id, str) or not re.fullmatch(r"[a-f0-9]{16}", job_id)):
                raise ValueError("Pinned review requires a valid review ID and a ChatGPT binding")
            if job_id in self.jobs or (JOBS_DIR / f"{job_id}.json").exists():
                raise ValueError("Review already reserved. Recover by job ID.")
            pin = (str(req.get("expected_repo", "")).lower(), str(req.get("expected_branch", "")),
                   str(req.get("expected_commit", "")))
            if not all(pin) or not re.fullmatch(r"[a-f0-9]{40}", pin[2]):
                raise ValueError("Missing review repository, branch or commit")
        now = time.time()
        job = RelayJob(
            job_id=job_id,
            kind=kind,
            state="queued",
            created_at=now,
            updated_at=now,
            target=target,
            prompt=prompt,
            mode=mode,
            attachment_paths=[str(normalize_local_path(p)) for p in md_files],
            output_md=resolved_out,
            timeout_sec=timeout_sec,
            stable_sec=stable_sec,
            include_frontmatter=bool(req.get("include_frontmatter", False)),
            download_attachments=bool(req.get("download_attachments", False)),
            attachments_dir=resolved_att_dir,
            all_turns=bool(req.get("all_turns", False)),
            last_n_turns=(int(req["last_n_turns"]) if req.get("last_n_turns") is not None else None),
            turn_index=(int(req["turn_index"]) if req.get("turn_index") is not None else None),
            reload=bool(req.get("reload", False)),
            scroll_to_bottom=bool(req.get("scroll_to_bottom", True)),
            site=target.get("site"),
            tab_id=target.get("tab_id"),
            thread_url=target.get("thread_url"),
            expected_model=expected_model,
            select_effort=("max" if expected_model == CHATGPT_WEB_MODEL
                           else req.get("select_effort") or req.get("effort")),
            auto_failover=bool(req.get("auto_failover", True)),
            auto_retry_broken_downloads=bool(req.get("auto_retry_broken_downloads", True)),
            repo_context=repo_context,
            repo_context_injected=repo_context_injected,
            repo_context_warning=repo_context_warning,
            _payload_attachments=attachments,
            _payload_bytes=payload_bytes,
            _review_root=review_root, _review_pin=pin,
            _pre_send_is_fresh=(kind == "send") and (not is_specific_conversation_url(target.get("thread_url"))),
            _explicit_expected_model=bool(requested_model),
        )
        self.jobs[job_id] = job
        self._persist_job(job)

        task = asyncio.create_task(self._run_job(job))
        self._job_tasks[job_id] = task
        return job

    async def _auto_failover_open_tab(
        self,
        job: RelayJob,
        *,
        old_client_id: str | None,
        new_client_id: str,
        target_site: str | None = None,
        reason: str = "gemini_refusal_failover",
    ) -> ExtClient | None:
        """Open a clean background tab for Turn-1 failover (same-site alternate profile OR cross-site to ChatGPT)."""
        new_client = self.ext_clients.get(new_client_id)
        if not new_client or new_client.ws.closed:
            return None
        orig_site = (job.site or "gemini").lower()
        eff_target_site = (target_site or orig_site).lower()
        cross_site = eff_target_site != orig_site
        target_url = "https://gemini.google.com/app" if eff_target_site == "gemini" else "https://chatgpt.com/"
        def_model, def_effort = default_model_and_effort_for_site(eff_target_site)
        exp_model = def_model if cross_site else (job.expected_model or def_model)
        if eff_target_site == "chatgpt":
            exp_model = normalize_chatgpt_web_model(exp_model, explicit=job._explicit_expected_model)
        eff = def_effort if cross_site else (
            "max" if (exp_model and re.search(r"\bpro\b|neon", exp_model, re.I)) else def_effort
        )
        try:
            res = await self.rpc_extension(
                "open_new_thread",
                {
                    "url": target_url,
                    "site": eff_target_site,
                    "expected_model": exp_model,
                    "select_model": exp_model,
                    "select_effort": eff,
                },
                timeout=45.0,
                client=new_client,
            )
        except Exception:
            return None
        if not res.get("ok"):
            return None

        if not res.get("waiting_human"):
            first_matches = _matches_web_model(res, exp_model)
            self._record_profile_model(
                new_client.client_id,
                eff_target_site,
                actual_model=res.get("model_label"),
                requested_model=exp_model,
                model_matches=first_matches,
            )
            if exp_model and not first_matches:
                tried = {new_client.client_id}
                if old_client_id and not cross_site:
                    tried.add(old_client_id)
                unused = [(new_client, int(res["tab_id"]))] if res.get("tab_id") is not None else []
                for alt_cid in self.find_alternate_profiles(
                    eff_target_site,
                    exclude_client_ids=tried,
                    only_healthy=True,
                    preferred_model=exp_model,
                ):
                    alt_c = self.ext_clients.get(alt_cid)
                    if not alt_c or alt_c.ws.closed:
                        continue
                    tried.add(alt_cid)
                    try:
                        alt_res = await self.rpc_extension(
                            "open_new_thread",
                            {
                                "url": target_url,
                                "site": eff_target_site,
                                "expected_model": exp_model,
                                "select_model": exp_model,
                                "select_effort": eff,
                            },
                            timeout=45.0,
                            client=alt_c,
                        )
                    except Exception:
                        continue
                    if alt_res.get("ok") and not alt_res.get("waiting_human"):
                        alt_ok = _matches_web_model(alt_res, exp_model)
                        self._record_profile_model(
                            alt_c.client_id,
                            eff_target_site,
                            actual_model=alt_res.get("model_label"),
                            requested_model=exp_model,
                            model_matches=alt_ok,
                        )
                        if alt_ok:
                            for oc, otid in unused:
                                try:
                                    await self.rpc_extension("close_tab", {"tab_id": otid}, timeout=5.0, client=oc)
                                except Exception:
                                    pass
                            new_client = alt_c
                            res = alt_res
                            break
                    if alt_res.get("ok") and alt_res.get("tab_id") is not None:
                        try:
                            await self.rpc_extension("close_tab", {"tab_id": int(alt_res["tab_id"])}, timeout=5.0, client=alt_c)
                        except Exception:
                            pass

        if exp_model == CHATGPT_WEB_MODEL and (res.get("waiting_human") or not _matches_web_model(res, exp_model)):
            return None
        new_tab_id = res.get("tab_id")
        new_url = res.get("url") or target_url
        new_model = res.get("model_label") or exp_model
        job.target = dict(job.target)
        job.target["site"] = res.get("site") or eff_target_site
        job.target["tab_id"] = new_tab_id
        job.target["thread_url"] = new_url
        job.target["client_id"] = new_client.client_id
        job.expected_model = exp_model
        job.select_effort = eff
        if cross_site:
            # Never hijack a Gemini alias binding to point to ChatGPT!
            job.target.pop("alias", None)
            job.failover_from_site = orig_site
            job.fallback_site = eff_target_site
        job.site = job.target["site"]
        job.tab_id = new_tab_id
        job.thread_url = new_url
        job.client_id = new_client.client_id
        job.failover_from_client_id = old_client_id
        job.auto_failover_used = True
        job._failover_attempted = True

        alias = job.target.get("alias")
        if alias and not cross_site and not res.get("waiting_human"):
            self._upsert_binding(
                alias,
                site=job.site,
                tab_id=new_tab_id,
                thread_url=new_url,
                title=str(res.get("title") or ""),
                model_label=new_model,
                client_id=new_client.client_id,
                rollover_reason=reason,
            )
            await self.broadcast_bindings()
        return new_client

    async def _maybe_inplace_upgrade_chatgpt_legacy_pro(
        self,
        job: RelayJob,
        client: ExtClient,
    ) -> bool:
        """Migrate old aliases on their original profile, retaining the existing conversation."""
        if job.kind != "send" or job.site != "chatgpt" or job.target.get("open_new_tab"):
            return False

        alias = job.target.get("alias")
        bound_model = (self.bindings.get(alias) or {}).get("model_label") if alias else None
        cur_model = str(bound_model or job.expected_model or "").strip()
        required = job.expected_model == CHATGPT_WEB_MODEL
        if not required and (job._explicit_expected_model or not client.info.get("astra_pro_guard")):
            return False
        if (not cur_model or normalize_chatgpt_web_model(cur_model) != CHATGPT_WEB_MODEL
                or _matches_web_model({"model_label": cur_model}, CHATGPT_WEB_MODEL)):
            return False

        target_model = CHATGPT_WEB_MODEL
        # A cached selector failure ranks fresh threads. Always check the
        # actual model in a bound conversation before deciding it is unavailable.
        if not required and self._profile_model_affinity(client.client_id, "chatgpt", target_model) == 0:
            return False

        rpc_params: dict[str, Any] = {
            "site": "chatgpt",
            "model": target_model,
            "effort": "max",
        }
        if alias:
            rpc_params["alias"] = alias
        if job.target.get("tab_id") is not None:
            rpc_params["tab_id"] = job.target["tab_id"]
        if job.target.get("thread_url"):
            rpc_params["thread_url"] = job.target["thread_url"]

        job.state = "dispatching"
        job.phase_detail = (
            f"checking same-account in-place upgrade from legacy '{cur_model}' to '{target_model}'"
        )
        self._notify_job(job)

        try:
            res = await self.rpc_extension("select_model", rpc_params, timeout=15.0, client=client)
        except Exception:
            if required:
                raise
            return False

        sel = res.get("result") if isinstance(res.get("result"), dict) else res
        after_model = str(sel.get("afterModel") or res.get("model_label") or "").strip()
        upgraded = bool(res.get("ok")) and _matches_web_model(res, target_model)
        self._record_profile_model(
            client.client_id,
            "chatgpt",
            actual_model=after_model or None,
            requested_model=target_model,
            model_matches=upgraded if after_model else None,
        )
        if upgraded:
            if res.get("tab_id") is not None:
                job.target = dict(job.target)
                job.target["tab_id"] = int(res["tab_id"])
                job.tab_id = int(res["tab_id"])
            job.expected_model = target_model
            job.select_effort = "max"
            job.model_label = after_model
            job.in_place_model_upgraded = True
            if alias and alias in self.bindings:
                self.bindings[alias]["model_label"] = after_model
                if res.get("tab_id") is not None:
                    self.bindings[alias]["tab_id"] = int(res["tab_id"])
                self.bindings[alias]["updated_at"] = time.time()
                self._save_bindings()
                await self.broadcast_bindings()
            return True

        if required or (after_model and normalize_chatgpt_web_model(after_model, explicit=True) == target_model):
            raise RuntimeError(f"Cannot verify {target_model} on this thread (detected {after_model!r}). "
                               "No prompt sent. Select a compatible profile or roll over.")
        # A non-Astra caller's implicit generic Pro preference is best effort.
        if after_model and not re.search(r"\bpro\b", after_model, re.I):
            try:
                restore_params = dict(rpc_params)
                restore_params["model"] = "6 Pro"
                restore_params["effort"] = "max"
                await self.rpc_extension("select_model", restore_params, timeout=12.0, client=client)
            except Exception:
                pass
        return False

    async def _run_job(self, job: RelayJob) -> None:
        try:
            async with self._claim_target(job):
                if job.state == "cancelled":
                    return
                try:
                    pref_model = job.expected_model or (
                        CHATGPT_WEB_MODEL if (job.site or "").lower() == "chatgpt" else None
                    )
                    chosen_client = self._pick_client(
                        target=job.target,
                        site=job.site,
                        preferred_model=pref_model,
                    )
                except RuntimeError:
                    job.state = "error"
                    job.error = "Chrome extension disconnected before job dispatch"
                    job.finished_at = time.time()
                    self._notify_job(job)
                    return

                # Proactive pre-failover: if a fresh (0-history) Gemini send targets a profile ALREADY
                # in active gemini cooldown and a healthy alternate profile is connected, switch upfront!
                if (
                    job.kind == "send"
                    and (job.site or "").lower() == "gemini"
                    and job.auto_failover
                    and not job._failover_attempted
                    and job._pre_send_is_fresh
                    and self.get_profile_cooldown(chosen_client.client_id, "gemini") is not None
                ):
                    alts = self.find_alternate_profiles(
                        "gemini",
                        exclude_client_ids=[chosen_client.client_id],
                        only_healthy=True,
                    )
                    if alts:
                        old_cid = chosen_client.client_id
                        job.state = "dispatching"
                        job.phase_detail = (
                            f"Target Gemini profile {old_cid} is in cooldown; "
                            f"pre-switching fresh thread to healthy profile {alts[0]}"
                        )
                        self._notify_job(job)
                        switched_client = await self._auto_failover_open_tab(
                            job,
                            old_client_id=old_cid,
                            new_client_id=alts[0],
                            target_site="gemini",
                            reason="gemini_cooldown_prefailover",
                        )
                        if switched_client is not None:
                            chosen_client = switched_client
                    else:
                        gpt_alts = self.find_alternate_profiles(
                            "chatgpt",
                            exclude_client_ids=None,
                            only_healthy=True,
                        )
                        if gpt_alts:
                            old_cid = chosen_client.client_id
                            job.state = "dispatching"
                            job.phase_detail = (
                                f"Target Gemini profile {old_cid} is in cooldown with no healthy Gemini backup; "
                                f"pre-routing fresh thread directly to ChatGPT (6.3 Astra Pro) on {gpt_alts[0]}"
                            )
                            self._notify_job(job)
                            switched_client = await self._auto_failover_open_tab(
                                job,
                                old_client_id=old_cid,
                                new_client_id=gpt_alts[0],
                                target_site="chatgpt",
                                reason="gemini_cooldown_to_chatgpt",
                            )
                            if switched_client is not None:
                                chosen_client = switched_client

                for _attempt in range(3):
                    is_backup_pass = job._backup_link_attempted and job._saved_primary_markdown is not None
                    if job.kind == "send" and job.expected_model == CHATGPT_WEB_MODEL:
                        if chosen_client.info.get("astra_pro_guard") is not True:
                            raise RuntimeError(
                                f"{CHATGPT_WEB_MODEL} requires the updated Web MD Relay extension "
                                "with astra_pro_guard. Reload the extension in this Chrome profile."
                            )
                        job.select_effort = "max"
                    if not is_backup_pass:
                        await self._maybe_inplace_upgrade_chatgpt_legacy_pro(job, chosen_client)
                    # Inside the per-thread lock, after model checks. Queued reviews
                    # and short follow-ups must not reuse an earlier push receipt.
                    wire_prompt = job._backup_link_prompt if is_backup_pass else job.prompt
                    if job._review_root is not None:
                        job.state = "dispatching"
                        job.phase_detail = "Pushing review commit and verifying GitHub branch"
                        self._notify_job(job)
                        kwargs = {"pin": job._review_pin} if job._review_pin else {}
                        context = await asyncio.to_thread(review_publish.publish, job._review_root, **kwargs)
                        if job.state == "cancelled":
                            return
                        if not job._review_pin:
                            # An automatic follow-up is part of this review.
                            # Never publish a later HEAD on its behalf.
                            job._review_pin = (context["repo_url"].lower(), context["branch"], context["commit"])
                        job.repo_context = context
                        job.repo_context_injected = True
                        wire_prompt = review_publish.with_header(wire_prompt, context)
                    self._job_clients[job.job_id] = chosen_client.client_id
                    job.client_id = chosen_client.client_id
                    job.state = "dispatching"
                    if is_backup_pass:
                        miss_names = ", ".join(x.get("filename") or "attachment" for x in job.failed_downloads[:6])
                        job.phase_detail = (
                            f"requesting backup download link in same ChatGPT thread ({miss_names})"
                        )
                    elif job.auto_failover_used and job.failover_from_site and job.failover_from_site != job.site:
                        job.phase_detail = (
                            f"dispatching to {job.site} ({job.expected_model or '6.3 Astra Pro'}) on {chosen_client.client_id} "
                            f"(auto-routed from {job.failover_from_site} on {job.failover_from_client_id})"
                        )
                    elif job.auto_failover_used and job.failover_from_client_id:
                        job.phase_detail = (
                            f"dispatching to alternate healthy Chrome profile {chosen_client.client_id} "
                            f"(failover from {job.failover_from_client_id})"
                        )
                    else:
                        job.phase_detail = "dispatching to Chrome extension"
                    self._notify_job(job)
                    self._touch_binding_activity(job, time.time())

                    # Strip textContent before sending over WS unless auto fallback needs it
                    wire_atts = []
                    if not is_backup_pass:
                        for a in job._payload_attachments:
                            item: dict[str, Any] = {
                                "name": a["name"],
                                "mimeType": a["mimeType"],
                                "sizeBytes": a["sizeBytes"],
                            }
                            if a.get("attId"):
                                item["attId"] = a["attId"]
                            elif a.get("contentBase64") is not None:
                                item["contentBase64"] = a["contentBase64"]
                            if job.mode == "auto" and a.get("textContent") is not None:
                                item["textContent"] = a["textContent"]
                            wire_atts.append(item)

                    eff_timeout = (
                        (job.timeout_sec if job.timeout_sec < 300.0 else min(600.0, job.timeout_sec))
                        if is_backup_pass
                        else job.timeout_sec
                    )
                    payload = {
                        "type": "run_job",
                        "job_id": job.job_id,
                        "kind": job.kind,
                        "target": job.target,
                        "expected_model": job.expected_model,
                        "select_effort": job.select_effort,
                        "prompt": wire_prompt,
                        "mode": "inline" if is_backup_pass else job.mode,
                        "attachments": wire_atts,
                        "uploaded_filenames": [Path(p).name for p in job.attachment_paths],
                        "download_attachments": job.download_attachments,
                        "all_turns": job.all_turns,
                        "last_n_turns": job.last_n_turns,
                        "turn_index": job.turn_index,
                        "reload": job.reload,
                        "scroll_to_bottom": job.scroll_to_bottom,
                        "timeout_sec": eff_timeout,
                        "stable_sec": job.stable_sec,
                    }
                    # Release large memory copy once dispatched
                    job._payload_attachments = []
                    await chosen_client.ws.send_json(payload)

                    retry_dispatch = False
                    deadline = time.time() + eff_timeout + 30.0
                    while job.state not in {"done", "error", "cancelled"}:
                        if job._retry_selection:
                            job._retry_selection = False
                            job._retried_selection = True
                            await asyncio.sleep(0.6)
                            if job.state != "dispatching":
                                continue
                            checked = await self.rpc_extension(
                                "select_model", {**job.target, "model": CHATGPT_WEB_MODEL, "effort": "max"},
                                timeout=15.0, client=chosen_client)
                            if job.state != "dispatching":
                                continue
                            if not checked.get("ok") or not _matches_web_model(checked, CHATGPT_WEB_MODEL):
                                job.error_code = "model_mismatch"
                                raise RuntimeError(f"Could not verify {CHATGPT_WEB_MODEL} on recheck. Nothing sent.")
                            # Same payload, job ID, client and alias, still under the thread lock.
                            await chosen_client.ws.send_json(payload)
                            continue
                        if job._backup_link_pending:
                            job._backup_link_pending = False
                            job._backup_link_attempted = True
                            job.backup_link_requested = True
                            job.target = dict(job.target)
                            job.target["site"] = job.site or job.target.get("site") or "chatgpt"
                            if job.tab_id is not None:
                                job.target["tab_id"] = job.tab_id
                            if job.thread_url:
                                job.target["thread_url"] = job.thread_url
                            job.target["open_new_tab"] = False
                            retry_dispatch = True
                            break

                        if job._failover_next_client_id:
                            next_cid = job._failover_next_client_id
                            next_site = job._failover_next_site
                            next_reason = job._failover_next_reason or "gemini_refusal_failover"
                            prev_kind = job.refusal_kind
                            old_cid = job.failover_from_client_id or chosen_client.client_id
                            job._failover_next_client_id = None
                            job._failover_next_site = None
                            job._failover_next_reason = None
                            job._failover_attempted = True
                            # Best-effort cancel on previous profile so it drops any lingering poll
                            if not chosen_client.ws.closed:
                                try:
                                    await chosen_client.ws.send_json({"type": "cancel_job", "job_id": job.job_id})
                                except Exception:
                                    pass
                            job.refusal_suspected = False
                            job.refusal_kind = None
                            job.refusal_reason = None
                            job.failover_recommended = False
                            job.alternate_profiles = []
                            if job.attachment_paths and job.mode != "inline":
                                job._payload_attachments = load_attachments(
                                    job.attachment_paths,
                                    inline_mode=False,
                                    stage_fn=self.stage_attachment,
                                )
                            switched = await self._auto_failover_open_tab(
                                job,
                                old_client_id=old_cid,
                                new_client_id=next_cid,
                                target_site=next_site,
                                reason=next_reason,
                            )
                            if switched is None:
                                job.state = "error"
                                job.refusal_suspected = True
                                job.refusal_kind = prev_kind
                                target_label = f"{next_site} on {next_cid}" if next_site else next_cid
                                job.refusal_reason = (
                                    f"Gemini refusal on {old_cid}; auto-failover to {target_label} failed to open new tab"
                                )
                                job.error = job.refusal_reason
                                job.finished_at = time.time()
                                self._notify_job(job)
                                break
                            chosen_client = switched
                            retry_dispatch = True
                            break

                        rem = deadline - time.time()
                        if rem <= 0:
                            if not chosen_client.ws.closed:
                                try:
                                    await chosen_client.ws.send_json({"type": "cancel_job", "job_id": job.job_id})
                                except Exception:
                                    pass
                            if is_backup_pass:
                                self._finalize_primary_after_backup_failure(
                                    job, f"backup-link follow-up timed out after {eff_timeout:g}s"
                                )
                                break
                            job.state = "error"
                            job.error = f"job timed out after {job.timeout_sec:g}s"
                            job.finished_at = time.time()
                            self._notify_job(job)
                            break
                        ev = job._event
                        try:
                            await asyncio.wait_for(ev.wait(), timeout=min(rem, 5.0))
                        except asyncio.TimeoutError:
                            # Check if target profile dropped permanently while waiting
                            if chosen_client.ws.closed and (
                                chosen_client.last_seen and time.time() - chosen_client.last_seen > 60
                            ):
                                if is_backup_pass:
                                    self._finalize_primary_after_backup_failure(
                                        job, "Chrome extension disconnected during backup-link follow-up"
                                    )
                                    break
                                job.state = "error"
                                job.error = "Chrome extension disconnected for >60s during job"
                                job.finished_at = time.time()
                                self._notify_job(job)
                                break

                    if not retry_dispatch:
                        break
        except asyncio.CancelledError:
            if job.state not in {"done", "error", "cancelled"}:
                job.state = "cancelled"
                job.finished_at = time.time()
                self._notify_job(job)
        except Exception as exc:
            if (job._backup_link_attempted and job._saved_primary_markdown is not None
                    and job.state not in {"done", "error", "cancelled"}):
                self._finalize_primary_after_backup_failure(job, str(exc))
                return
            job.state = "error"
            job.error = f"daemon error: {exc}"
            job.finished_at = time.time()
            self._notify_job(job)
        finally:
            self._job_tasks.pop(job.job_id, None)
            self._job_clients.pop(job.job_id, None)

    async def wait_job(self, job_id: str, wait_seconds: float = 0.0) -> RelayJob:
        job = self.jobs.get(job_id)
        if not job:
            raise KeyError(f"unknown job_id: {job_id}")
        if wait_seconds > 0 and job.state not in {"done", "error", "cancelled", "waiting_human"}:
            deadline = time.time() + min(wait_seconds, 30.0)
            while job.state not in {"done", "error", "cancelled", "waiting_human"}:
                rem = deadline - time.time()
                if rem <= 0:
                    break
                ev = job._event
                try:
                    await asyncio.wait_for(ev.wait(), timeout=rem)
                except asyncio.TimeoutError:
                    break
        return job

    async def cancel_job(self, job_id: str) -> RelayJob:
        job = self.jobs.get(job_id)
        if not job:
            raise KeyError(f"unknown job_id: {job_id}")
        if job.state in {"done", "error", "cancelled"}:
            return job
        job.state = "cancelled"
        job.phase_detail = "cancelled by client"
        job.finished_at = time.time()
        self._notify_job(job)
        cid = self._job_clients.get(job_id)
        targets = [self.ext_clients[cid]] if (cid and cid in self.ext_clients) else self._active_clients()
        for c in targets:
            if not c.ws.closed:
                try:
                    await c.ws.send_json({"type": "cancel_job", "job_id": job_id})
                except Exception:
                    pass
        task = self._job_tasks.get(job_id)
        if task:
            task.cancel()
        return job

    def status_snapshot(self) -> dict[str, Any]:
        active_clients = self._active_clients()
        connected = bool(active_clients)
        tab_title_by_key: dict[tuple[str, int], str] = {}
        tab_title_by_url: dict[str, str] = {}
        for t in self.tabs:
            title = str(t.get("title") or "").strip()
            if not title:
                continue
            tab = self._tab_key(t.get("client_id"), t.get("tab_id"))
            if tab:
                tab_title_by_key[tab] = title
            nu = self._norm_thread_url(t.get("url"))
            if nu and is_specific_conversation_url(nu):
                tab_title_by_url[nu] = title

        active: list[dict[str, Any]] = []
        for j in self.jobs.values():
            if j.state in {"done", "error", "cancelled"}:
                continue
            pub = j.to_public()
            title = ""
            j_cid = str(j.client_id or j.target.get("client_id") or "")
            j_tid = j.tab_id if j.tab_id is not None else j.target.get("tab_id")
            tab = self._tab_key(j_cid, j_tid)
            nu = self._norm_thread_url(j.thread_url or j.target.get("thread_url"))
            if is_specific_conversation_url(nu):
                title = tab_title_by_url.get(nu, "")
            elif tab:
                title = tab_title_by_key.get(tab, "")
            if not title:
                al = j.target.get("alias")
                if al and al in self.bindings:
                    title = str(self.bindings[al].get("title") or "")
            pub["tab_title"] = title
            active.append(pub)

        binding_activity: dict[str, dict[str, Any]] = {}
        for a, b in self.bindings.items():
            if not isinstance(b, dict):
                continue
            last_ts = max(
                float(b.get("last_used_at") or 0.0),
                float(b.get("updated_at") or 0.0),
            )
            binding_activity[a] = {
                "last_activity_at": last_ts if last_ts > 0 else None,
                "last_job_kind": b.get("last_job_kind"),
                "last_state": None,
            }
        for j in self.jobs.values():
            ts = float(j.finished_at or j.updated_at or j.created_at or 0.0)
            if ts <= 0:
                continue
            for a in self._job_binding_aliases(j):
                rec = binding_activity.get(a)
                if rec is None:
                    continue
                cur = float(rec.get("last_activity_at") or 0.0)
                if ts >= cur:
                    rec["last_activity_at"] = ts
                    rec["last_job_kind"] = j.kind
                    rec["last_state"] = j.state
                elif rec.get("last_state") is None:
                    rec["last_job_kind"] = rec.get("last_job_kind") or j.kind
                    rec["last_state"] = j.state

        recent = sorted(self.jobs.values(), key=lambda j: j.created_at, reverse=True)[:10]
        manual_override = self.get_active_manual_override("chatgpt")
        quota_cache = read_codex_quota_cache()
        exhausted_holds = read_codex_quota_exhausted()
        active_mo_cid = (
            manual_override.get("matched_client_id")
            if (manual_override and manual_override.get("active_for_chatgpt_web"))
            else None
        )
        recommended_gpt: dict[str, Any] | None = None
        try:
            best_gpt = self._pick_client(
                site="chatgpt",
                prefer_non_cooled=True,
                require_site_tab=True,
                preferred_model=CHATGPT_WEB_MODEL,
            )
            best_map = self.profile_accounts.get(best_gpt.client_id) or {}
            best_q = self.get_profile_quota_info(
                best_gpt.client_id, quota_cache=quota_cache, exhausted_holds=exhausted_holds
            )
            if active_mo_cid and best_gpt.client_id == active_mo_cid:
                route_reason = f"manual_override ({manual_override.get('mode', 'priority')})"
            elif manual_override and not manual_override.get("active_for_chatgpt_web"):
                mo_alias = manual_override.get("alias") or "?"
                why_skip = (
                    "quota exhausted"
                    if manual_override.get("matched_quota_exhausted")
                    else "cooled down"
                    if manual_override.get("matched_cooled")
                    else "not eligible in ChatGPT Web pool"
                )
                route_reason = (
                    f"highest_remaining_quota (manual_override '{mo_alias}' {why_skip})"
                    if best_q is not None
                    else f"fallback_pool (manual_override '{mo_alias}' {why_skip})"
                )
            elif best_q is not None:
                route_reason = "highest_remaining_quota (auto)"
            else:
                route_reason = "site_affinity (auto)"
            recommended_gpt = {
                "client_id": best_gpt.client_id,
                "account_alias": best_map.get("alias"),
                "account_email": best_map.get("email"),
                "quota_remaining_pct": best_q.get("remaining_pct") if best_q else None,
                "quota_used_pct": best_q.get("used_pct") if best_q else None,
                "reason": route_reason,
            }
        except RuntimeError:
            recommended_gpt = None

        return {
            "ok": True,
            "host": HOST,
            "port": PORT,
            "pid": os.getpid(),
            "uptime_sec": round(time.time() - self.started_at, 1),
            "extension_connected": connected,
            "connected_profiles_count": len(active_clients),
            "manual_override": manual_override,
            "chatgpt_web_routing": recommended_gpt,
            "profile_accounts": self.profile_accounts,
            "connected_profiles": [
                {
                    "client_id": c.client_id,
                    "account_alias": (self.profile_accounts.get(c.client_id) or {}).get("alias"),
                    "account_email": (self.profile_accounts.get(c.client_id) or {}).get("email"),
                    "chatgpt_web_enabled": self.is_profile_chatgpt_web_enabled(c.client_id),
                    "quota_remaining_pct": (
                        (
                            self.get_profile_quota_info(
                                c.client_id, quota_cache=quota_cache, exhausted_holds=exhausted_holds
                            )
                            or {}
                        ).get("remaining_pct")
                    ),
                    "quota_used_pct": (
                        (
                            self.get_profile_quota_info(
                                c.client_id, quota_cache=quota_cache, exhausted_holds=exhausted_holds
                            )
                            or {}
                        ).get("used_pct")
                    ),
                    "manual_override_active": bool(active_mo_cid and c.client_id == active_mo_cid),
                    "astra_pro_guard": c.info.get("astra_pro_guard") is True,
                    "version": c.info.get("version"),
                    "tabs_count": len(c.tabs),
                    "sites": sorted({str(t.get("site")) for t in c.tabs if t.get("site")}),
                    "last_seen_sec_ago": round(time.time() - c.last_seen, 1),
                    "chatgpt_cooldown": self.get_profile_cooldown(c.client_id, "chatgpt"),
                    "gemini_cooldown": self.get_profile_cooldown(c.client_id, "gemini"),
                    "known_models": {
                        s: sorted(self._profile_models.get((c.client_id, s)) or ())
                        for s in ("chatgpt", "gemini")
                        if self._profile_models.get((c.client_id, s))
                    },
                }
                for c in active_clients
            ],
            "extension_info": self.ext_info if connected else None,
            "extension_last_seen_sec_ago": (
                round(time.time() - self.ext_last_seen, 1) if self.ext_last_seen else None
            ),
            "open_tabs_count": len(self.tabs),
            "bindings": self.bindings,
            "binding_activity": binding_activity,
            "active_jobs": active,
            "recent_jobs": [j.to_public() for j in recent],
        }


# ─── HTTP + WebSocket Server ─────────────────────────────────────────────────

async def write_http_response(
    writer: asyncio.StreamWriter,
    status: int,
    reason: str,
    body: dict[str, Any] | str,
    extra_headers: dict[str, str] | None = None,
) -> None:
    if isinstance(body, dict):
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        ctype = "application/json; charset=utf-8"
    else:
        raw = body.encode("utf-8")
        ctype = "text/plain; charset=utf-8"
    headers = [
        f"HTTP/1.1 {status} {reason}",
        f"Content-Type: {ctype}",
        f"Content-Length: {len(raw)}",
        "Connection: close",
    ]
    for k, v in (extra_headers or {}).items():
        headers.append(f"{k}: {v}")
    writer.write(("\r\n".join(headers) + "\r\n\r\n").encode("utf-8") + raw)
    await writer.drain()


def is_allowed_ws_origin(origin: str) -> bool:
    if not origin:
        return True
    low = origin.lower()
    return any(low.startswith(pref) for pref in ALLOWED_WS_ORIGINS_PREFIX)


class RelayServer:
    def __init__(self, hub: RelayHub, host: str = HOST, port: int = PORT) -> None:
        self.hub = hub
        self.host = host
        self.port = port
        self._server: asyncio.AbstractServer | None = None
        self._stop_event = asyncio.Event()

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle_client, self.host, self.port)
        # Update port if ephemeral port 0 was passed in tests
        sock = self._server.sockets[0]
        self.port = sock.getsockname()[1]

    async def serve_forever(self) -> None:
        await self.start()
        ensure_state_dir()
        self.hub.mark_interrupted_jobs()
        PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
        try:
            await self._stop_event.wait()
        finally:
            await self.stop()

    async def stop(self) -> None:
        self._stop_event.set()
        for c in list(self.hub.ext_clients.values()):
            if not c.ws.closed:
                await c.ws.close(1001, "daemon shutting down")
        if self._server:
            self._server.close()
            await self._server.wait_closed()
        try:
            if PID_FILE.is_file() and PID_FILE.read_text(encoding="utf-8").strip() == str(os.getpid()):
                PID_FILE.unlink()
        except OSError:
            pass

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head_bytes = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=15.0)
        except Exception:
            writer.close()
            return

        try:
            lines = head_bytes.decode("iso-8859-1").split("\r\n")
            req_line = lines[0].split(" ", 2)
            if len(req_line) != 3:
                await write_http_response(writer, 400, "Bad Request", {"error": "malformed request"})
                writer.close()
                return
            method, target_path, _proto = req_line
            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            parsed = urllib.parse.urlsplit(target_path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query)

            # WebSocket upgrade for extension
            if path == "/ws" and headers.get("upgrade", "").lower() == "websocket":
                await self._handle_ws(reader, writer, headers, query)
                return

            # Health endpoint without leaking internals
            if method == "GET" and path == "/health":
                await write_http_response(writer, 200, "OK", {"ok": True, "service": "web-md-relay"})
                writer.close()
                return

            # Authenticate all /api/* calls
            tok = headers.get("x-relay-token") or (query.get("token", [""])[0])
            if not secrets.compare_digest(tok, self.hub.token):
                await write_http_response(writer, 401, "Unauthorized", {"error": "invalid token"})
                writer.close()
                return

            body_bytes = b""
            clen = int(headers.get("content-length", "0") or "0")
            if clen < 0 or clen > MAX_HTTP_BODY:
                await write_http_response(writer, 413, "Payload Too Large", {"error": "body too large"})
                writer.close()
                return
            if clen:
                body_bytes = await asyncio.wait_for(reader.readexactly(clen), timeout=30.0)
            body: dict[str, Any] = {}
            if body_bytes:
                try:
                    body = json.loads(body_bytes.decode("utf-8"))
                except ValueError as exc:
                    await write_http_response(writer, 400, "Bad Request", {"error": f"invalid JSON: {exc}"})
                    writer.close()
                    return

            await self._dispatch_api(writer, method, path, query, body)
        except Exception as exc:
            try:
                await write_http_response(writer, 500, "Internal Server Error", {"error": str(exc)})
            except Exception:
                pass
        finally:
            try:
                if not writer.is_closing():
                    writer.close()
            except Exception:
                pass

    async def _handle_ws(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        headers: dict[str, str],
        query: dict[str, list[str]],
    ) -> None:
        origin = headers.get("origin", "")
        if not is_allowed_ws_origin(origin):
            await write_http_response(writer, 403, "Forbidden", {"error": "disallowed origin"})
            writer.close()
            return
        tok = headers.get("x-relay-token") or (query.get("token", [""])[0])
        if not secrets.compare_digest(tok, self.hub.token):
            await write_http_response(writer, 401, "Unauthorized", {"error": "invalid token"})
            writer.close()
            return
        ws_key = headers.get("sec-websocket-key", "")
        if not ws_key:
            await write_http_response(writer, 400, "Bad Request", {"error": "missing Sec-WebSocket-Key"})
            writer.close()
            return

        accept = base64.b64encode(hashlib.sha1((ws_key + WS_GUID).encode("ascii")).digest()).decode("ascii")
        resp = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
        )
        writer.write(resp.encode("ascii"))
        await writer.drain()

        ws = WebSocketConnection(reader, writer)
        client: ExtClient | None = None
        try:
            # First frame should be hello
            raw = await asyncio.wait_for(ws.recv_message(), timeout=15.0)
            msg = json.loads(raw)
            if msg.get("type") != "hello":
                await ws.close(1002, "expected hello")
                return
            client = await self.hub.register_extension(ws, msg)

            while not ws.closed:
                text = await ws.recv_message()
                try:
                    data = json.loads(text)
                except ValueError:
                    continue
                if isinstance(data, dict):
                    await self.hub.handle_ext_message(data, client=client)
        except (WebSocketClosed, asyncio.TimeoutError, ConnectionError, OSError):
            pass
        finally:
            self.hub.unregister_extension(ws)
            await ws.close()

    async def _dispatch_api(
        self,
        writer: asyncio.StreamWriter,
        method: str,
        path: str,
        query: dict[str, list[str]],
        body: dict[str, Any],
    ) -> None:
        if method == "GET" and path == "/api/status":
            if query.get("refresh", ["0"])[0] == "1":
                await self.hub.refresh_tabs()
            await write_http_response(writer, 200, "OK", self.hub.status_snapshot())
            return

        if method == "GET" and path.startswith("/api/attachment/"):
            att_id = path[len("/api/attachment/"):].strip("/")
            entry = self.hub.get_staged_attachment(att_id)
            if not entry:
                await write_http_response(writer, 404, "Not Found", {"error": f"attachment not found: {att_id}"})
                return
            p: Path = entry["path"]
            if not p.is_file():
                await write_http_response(writer, 404, "Not Found", {"error": f"file missing on disk: {p.name}"})
                return
            size = p.stat().st_size
            hdr = (
                "HTTP/1.1 200 OK\r\n"
                "Content-Type: application/octet-stream\r\n"
                f"Content-Length: {size}\r\n"
                "Cache-Control: no-store\r\n"
                "Connection: close\r\n\r\n"
            )
            writer.write(hdr.encode("utf-8"))
            await writer.drain()
            with p.open("rb") as fh:
                while True:
                    chunk = fh.read(256 * 1024)
                    if not chunk:
                        break
                    writer.write(chunk)
                    await writer.drain()
            return

        if method == "GET" and path == "/api/tabs":
            tabs = await self.hub.refresh_tabs()
            await write_http_response(
                writer,
                200,
                "OK",
                {
                    "extension_connected": bool(self.hub.ext_ws and not self.hub.ext_ws.closed),
                    "tabs": tabs,
                    "bindings": self.hub.bindings,
                },
            )
            return

        if method == "POST" and path == "/api/bind":
            alias = str(body.get("alias") or "").strip()
            if not alias:
                await write_http_response(writer, 400, "Bad Request", {"error": "alias is required"})
                return
            if body.get("remove"):
                removed = self.hub.bindings.pop(alias, None) is not None
                self.hub._save_bindings()
                await self.hub.broadcast_bindings()
                await write_http_response(writer, 200, "OK", {"ok": True, "removed": removed, "bindings": self.hub.bindings})
                return
            tab_id = body.get("tab_id")
            thread_url = body.get("thread_url")
            site = body.get("site")
            title = body.get("title", "")
            matched_client_id = body.get("client_id")
            # Look up metadata from open tabs if tab_id or thread_url given
            tabs = await self.hub.refresh_tabs()
            matches = [t for t in tabs
                       if (not matched_client_id or matched_client_id == t.get("client_id"))
                       and (not site or site == t.get("site"))
                       and (tab_id is None or t.get("tab_id") == tab_id)
                       and (not thread_url or self.hub._norm_thread_url(t.get("url")) == self.hub._norm_thread_url(thread_url))]
            if tab_id is None and not thread_url:
                matches = []
            if len(matches) > 1 or (not matches and (tab_id is not None or not is_specific_conversation_url(thread_url))):
                await write_http_response(writer, 400, "Bad Request", {"error": "Supply a unique matching tab_id and client_id or exact conversation URL"})
                return
            if matches:
                t = matches[0]
                tab_id = t.get("tab_id")
                thread_url = thread_url or t.get("url")
                site = site or t.get("site")
                title = title or t.get("title", "")
                matched_client_id = matched_client_id or t.get("client_id")
            if not thread_url and tab_id is None:
                await write_http_response(writer, 400, "Bad Request", {"error": "tab_id or thread_url is required"})
                return
            if not site and thread_url:
                u = thread_url.lower()
                if "chatgpt.com" in u or "chat.openai.com" in u:
                    site = "chatgpt"
                elif "gemini.google.com" in u:
                    site = "gemini"
            binding = self.hub._upsert_binding(
                alias,
                site=site,
                tab_id=tab_id,
                thread_url=thread_url,
                title=title,
                model_label=body.get("model_label"),
                client_id=matched_client_id,
            )
            await self.hub.broadcast_bindings()
            await write_http_response(writer, 200, "OK", {"ok": True, "binding": binding})
            return

        if method == "POST" and path == "/api/new_thread":
            try:
                res = await self.hub.create_and_bind_thread(
                    site=str(body.get("site") or "gemini"),
                    alias=body.get("alias"),
                    project_name=body.get("project_name"),
                    task_type=body.get("task_type"),
                    model=body.get("model"),
                    effort=body.get("effort"),
                    open_url=body.get("open_url"),
                    client_id=body.get("client_id"),
                    exclude_client_ids=body.get("exclude_client_ids"),
                    auto_bind=bool(body.get("auto_bind", True)),
                    force_bind=bool(body.get("force_bind", False)),
                )
                await write_http_response(writer, 200, "OK", res)
            except ValueError as exc:
                await write_http_response(writer, 400, "Bad Request", {"error": str(exc)})
            except RuntimeError as exc:
                await write_http_response(writer, 503, "Service Unavailable", {"error": str(exc)})
            return

        if method == "POST" and path == "/api/select_model":
            try:
                target = self.hub.resolve_target(
                    {
                        "alias": body.get("alias"),
                        "client_id": body.get("client_id"),
                        "site": body.get("site"),
                        "tab_id": body.get("tab_id"),
                        "thread_url": body.get("thread_url"),
                    }
                )
                target["model"] = body.get("model")
                target["effort"] = body.get("effort")
                if target.get("site") != "gemini" and target["model"]:
                    target["model"] = normalize_chatgpt_web_model(target["model"], explicit=True)
                    if target["model"] == CHATGPT_WEB_MODEL:
                        target["effort"] = "max"
                res = await self.hub.rpc_extension("select_model", target, timeout=25.0)
                if target["model"] == CHATGPT_WEB_MODEL and not _matches_web_model(res, target["model"]):
                    res = {**res, "ok": False, "error": res.get("error") or f"Could not verify {CHATGPT_WEB_MODEL}"}
                await write_http_response(writer, 200, "OK", res)
            except Exception as exc:
                await write_http_response(writer, 400, "Bad Request", {"error": str(exc)})
            return

        if method == "POST" and path == "/api/rollover":
            alias = str(body.get("alias") or "").strip()
            if not alias:
                await write_http_response(writer, 400, "Bad Request", {"error": "alias is required"})
                return
            try:
                res = await self.hub.rollover_alias(
                    alias,
                    expected_model=body.get("expected_model"),
                    select_effort=body.get("select_effort"),
                    open_url=body.get("open_url"),
                    site=body.get("site"),
                    client_id=body.get("client_id"),
                    exclude_client_ids=body.get("exclude_client_ids"),
                    switch_profile=bool(body.get("switch_profile", False)),
                    force_bind=bool(body.get("force_bind", False)),
                    reason=str(body.get("reason") or "thread_limit_reached"),
                )
                await write_http_response(writer, 200, "OK", res)
            except ValueError as exc:
                await write_http_response(writer, 400, "Bad Request", {"error": str(exc)})
            except RuntimeError as exc:
                await write_http_response(writer, 503, "Service Unavailable", {"error": str(exc)})
            return

        if method == "POST" and path == "/api/probe":
            try:
                target = self.hub.resolve_target(
                    {
                        "alias": body.get("alias"),
                        "client_id": body.get("client_id"),
                        "site": body.get("site"),
                        "tab_id": body.get("tab_id"),
                        "thread_url": body.get("thread_url"),
                    }
                )
                res = await self.hub.rpc_extension("dom_probe", target, timeout=15.0)
                if isinstance(res, dict) and res.get("ok"):
                    probe_cid = res.get("client_id") or target.get("client_id")
                    probe_site = res.get("site") or target.get("site")
                    probe_model = (
                        res.get("model_label")
                        or (res.get("probe") or {}).get("model_label")
                        if isinstance(res.get("probe"), dict)
                        else res.get("model_label")
                    )
                    if probe_cid and probe_site and probe_model:
                        self.hub._record_profile_model(
                            str(probe_cid),
                            str(probe_site),
                            actual_model=str(probe_model),
                        )
                await write_http_response(writer, 200, "OK", res)
            except Exception as exc:
                await write_http_response(writer, 400, "Bad Request", {"error": str(exc)})
            return

        if method == "POST" and path in ("/api/send", "/api/codex-review", "/api/pinned-review", "/api/read_last"):
            kind = "read_last" if path == "/api/read_last" else "send"
            if path == "/api/pinned-review" and not body.get("review_id"):
                await write_http_response(writer, 400, "Bad Request", {"error": "Missing review_id"})
                return
            if path in ("/api/codex-review", "/api/pinned-review"):
                body["codex_review"] = True
            try:
                job = await self.hub.submit_job(body, kind=kind)
                wait_sec = float(body.get("wait_seconds", 0.0) or 0.0)
                if wait_sec > 0:
                    job = await self.hub.wait_job(job.job_id, wait_seconds=wait_sec)
                await write_http_response(writer, 200, "OK", job.to_public())
            except (ValueError, FileNotFoundError) as exc:
                await write_http_response(writer, 400, "Bad Request", {"error": str(exc)})
            except RuntimeError as exc:
                await write_http_response(writer, 503, "Service Unavailable", {"error": str(exc)})
            return

        if method == "GET" and path.startswith("/api/jobs/"):
            job_id = path[len("/api/jobs/"):].strip("/")
            wait_sec = float(query.get("wait_seconds", ["0"])[0] or "0")
            try:
                job = await self.hub.wait_job(job_id, wait_seconds=wait_sec)
                await write_http_response(writer, 200, "OK", job.to_public())
            except KeyError as exc:
                await write_http_response(writer, 404, "Not Found", {"error": str(exc)})
            return

        if method == "POST" and path.startswith("/api/jobs/") and path.endswith("/cancel"):
            job_id = path[len("/api/jobs/"):-len("/cancel")].strip("/")
            try:
                job = await self.hub.cancel_job(job_id)
                await write_http_response(writer, 200, "OK", job.to_public())
            except KeyError as exc:
                await write_http_response(writer, 404, "Not Found", {"error": str(exc)})
            return

        if method == "POST" and path == "/api/profile-account":
            cid_or_alias = str(body.get("client_id") or body.get("target") or "").strip()
            if not cid_or_alias:
                await write_http_response(writer, 400, "Bad Request", {"error": "client_id (or bound tab alias) is required"})
                return
            try:
                res = self.hub.set_profile_account(
                    cid_or_alias,
                    account_alias=body.get("account_alias") if "account_alias" in body else body.get("alias"),
                    email=body.get("email"),
                    chatgpt_web_enabled=bool(body.get("chatgpt_web_enabled", True)),
                    clear=bool(body.get("clear", False)),
                )
                await write_http_response(writer, 200, "OK", res)
            except ValueError as exc:
                await write_http_response(writer, 400, "Bad Request", {"error": str(exc)})
            return

        if method == "POST" and path == "/api/cooldown":
            cid = str(body.get("client_id") or "").strip()
            site_val = str(body.get("site") or "").strip().lower() or None
            if not cid:
                await write_http_response(writer, 400, "Bad Request", {"error": "client_id is required"})
                return
            if body.get("clear"):
                removed = self.hub.clear_profile_cooldown(cid, site_val)
                await write_http_response(
                    writer,
                    200,
                    "OK",
                    {"ok": True, "cleared": removed, "client_id": cid, "site": site_val},
                )
                return
            if site_val not in {"chatgpt", "gemini"}:
                await write_http_response(
                    writer, 400, "Bad Request", {"error": "site must be 'chatgpt' or 'gemini' when setting cooldown"}
                )
                return
            default_cd = GEMINI_REFUSAL_COOLDOWN_SEC if site_val == "gemini" else DEFAULT_PROFILE_COOLDOWN_SEC
            dur = float(body.get("duration_sec") or default_cd)
            reason = str(body.get("reason") or "manual_cooldown")
            self.hub.mark_profile_cooldown(cid, site_val, reason=reason, severity="confirmed", duration_sec=dur)
            await write_http_response(
                writer,
                200,
                "OK",
                {"ok": True, "cooldown": self.hub.get_profile_cooldown(cid, site_val)},
            )
            return

        if method == "POST" and path == "/api/shutdown":
            await write_http_response(writer, 200, "OK", {"ok": True, "shutting_down": True})
            asyncio.get_running_loop().call_later(0.1, self._stop_event.set)
            return

        await write_http_response(writer, 404, "Not Found", {"error": f"unknown endpoint: {method} {path}"})


def main() -> int:
    token = load_or_create_token()
    hub = RelayHub(token=token)
    server = RelayServer(hub=hub, host=HOST, port=PORT)

    async def _runner() -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, server._stop_event.set)
            except NotImplementedError:
                pass
        sys.stderr.write(
            f"[web-md-relay] listening on http://{HOST}:{PORT} (ws://{HOST}:{PORT}/ws)\n"
        )
        sys.stderr.flush()
        await server.serve_forever()

    asyncio.run(_runner())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
