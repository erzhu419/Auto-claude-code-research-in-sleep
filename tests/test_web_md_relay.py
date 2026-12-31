"""End-to-end tests for mcp-servers/web-md-relay (daemon, MCP server, CLI, and JS Markdown extractor)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
RELAY_DIR = REPO_ROOT / "mcp-servers" / "web-md-relay"
sys.path.insert(0, str(RELAY_DIR))

import client_lib  # noqa: E402
import daemon  # noqa: E402


# ─── Pure-stdlib RFC 6455 test WS client ─────────────────────────────────────

async def ws_connect(host: str, port: int, path: str, origin: str = "chrome-extension://testid") -> tuple[asyncio.StreamReader, asyncio.StreamWriter, int]:
    reader, writer = await asyncio.open_connection(host, port)
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    headers = [
        f"GET {path} HTTP/1.1",
        f"Host: {host}:{port}",
        "Upgrade: websocket",
        "Connection: Upgrade",
        f"Sec-WebSocket-Key: {key}",
        "Sec-WebSocket-Version: 13",
    ]
    if origin:
        headers.append(f"Origin: {origin}")
    writer.write(("\r\n".join(headers) + "\r\n\r\n").encode("ascii"))
    await writer.drain()
    head = await reader.readuntil(b"\r\n\r\n")
    first = head.decode("iso-8859-1").split("\r\n")[0]
    status = int(first.split(" ")[1])
    if status == 101:
        expected = base64.b64encode(hashlib.sha1((key + daemon.WS_GUID).encode("ascii")).digest()).decode("ascii")
        assert expected in head.decode("iso-8859-1")
    return reader, writer, status


async def ws_send_masked_text(writer: asyncio.StreamWriter, text: str) -> None:
    payload = text.encode("utf-8")
    mask = os.urandom(4)
    header = bytearray([0x81])
    n = len(payload)
    if n < 126:
        header.append(0x80 | n)
    elif n < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", n))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", n))
    masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
    writer.write(bytes(header) + mask + masked)
    await writer.drain()


async def ws_recv_server_text(reader: asyncio.StreamReader) -> dict[str, Any]:
    head = await asyncio.wait_for(reader.readexactly(2), timeout=5.0)
    length = head[1] & 0x7F
    if length == 126:
        length = struct.unpack("!H", await reader.readexactly(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", await reader.readexactly(8))[0]
    payload = await asyncio.wait_for(reader.readexactly(length), timeout=5.0)
    return json.loads(payload.decode("utf-8"))


# ─── Unit tests ──────────────────────────────────────────────────────────────

def test_normalize_local_path_wsl_and_windows() -> None:
    if os.name == "nt":
        pytest.skip("WSL path conversion runs on POSIX")
    assert str(daemon.normalize_local_path(r"\\wsl.localhost\Ubuntu-22.04\tmp\demo.md")) == "/tmp/demo.md"
    assert str(daemon.normalize_local_path(r"\\wsl$\Ubuntu-22.04\tmp\demo.md")) == "/tmp/demo.md"
    assert str(daemon.normalize_local_path(r"C:\Users\alice\report.md")) == "/mnt/c/Users/alice/report.md"
    assert str(daemon.normalize_local_path("/tmp/plain.md")) == "/tmp/plain.md"
    with pytest.raises(ValueError):
        daemon.normalize_local_path("relative/path.md")


def test_origin_guard() -> None:
    assert daemon.is_allowed_ws_origin("chrome-extension://abcdefghijklmnop")
    assert daemon.is_allowed_ws_origin("")
    assert not daemon.is_allowed_ws_origin("https://evil.example.com")
    assert not daemon.is_allowed_ws_origin("http://127.0.0.1:8080")


def test_ws_security_and_end_to_end_flow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Test daemon + mock Chrome extension + MCP stdio server end-to-end."""
    monkeypatch.setattr(daemon, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(daemon, "JOBS_DIR", tmp_path / "state" / "jobs")
    monkeypatch.setattr(daemon, "BINDINGS_FILE", tmp_path / "state" / "bindings.json")
    monkeypatch.setattr(daemon, "PID_FILE", tmp_path / "state" / "daemon.pid")
    daemon.ensure_state_dir()

    token = "test-secret-token-123456"
    hub = daemon.RelayHub(token=token)
    server = daemon.RelayServer(hub=hub, host="127.0.0.1", port=0)

    # Prepare a sample input Markdown report
    in_md = tmp_path / "handoff_v1.md"
    in_md.write_text("# Experiment Handoff\n\nLoss dropped from $1.20$ to $0.42$.\n", encoding="utf-8")
    out_md = tmp_path / "audit_out" / "gpt6_audit_v1.md"
    last_md = tmp_path / "audit_out" / "last_reply.md"

    # Large payload (>70KB) to exercise 64-bit / 16-bit WS framing
    big_reply = "# GPT-6 Audit\n\n" + ("Formula $\\alpha + \\beta = \\gamma$.\n" * 2800)

    async def scenario() -> None:
        await server.start()
        port = server.port
        base_url = f"http://127.0.0.1:{port}"

        # 1. Reject bad origin and bad token on WS
        r_bad, w_bad, st_bad = await ws_connect("127.0.0.1", port, f"/ws?token={token}", origin="https://attacker.com")
        assert st_bad == 403
        w_bad.close()

        r_tok, w_tok, st_tok = await ws_connect("127.0.0.1", port, "/ws?token=wrong", origin="chrome-extension://ok")
        assert st_tok == 401
        w_tok.close()

        # 2. Connect mock extension cleanly
        ext_r, ext_w, st_ok = await ws_connect("127.0.0.1", port, f"/ws?token={token}")
        assert st_ok == 101
        await ws_send_masked_text(
            ext_w,
            json.dumps(
                {
                    "type": "hello",
                    "version": "1.0.0-test",
                    "tabs": [
                        {
                            "tab_id": 42,
                            "site": "chatgpt",
                            "url": "https://chatgpt.com/c/proj-hegel",
                            "title": "Hegel GPT-6 Pro",
                            "active": False,
                        }
                    ],
                }
            ),
        )
        ack = await ws_recv_server_text(ext_r)
        assert ack["type"] == "hello_ack"

        # Background coroutine acting as the mock Chrome extension
        ext_received_jobs: list[dict[str, Any]] = []

        async def mock_ext_loop() -> None:
            while True:
                try:
                    msg = await ws_recv_server_text(ext_r)
                except Exception:
                    break
                if msg.get("type") == "rpc" and msg.get("action") == "list_tabs":
                    await ws_send_masked_text(
                        ext_w,
                        json.dumps(
                            {
                                "type": "rpc_result",
                                "req_id": msg["req_id"],
                                "ok": True,
                                "tabs": [
                                    {
                                        "tab_id": 42,
                                        "site": "chatgpt",
                                        "url": "https://chatgpt.com/c/proj-hegel",
                                        "title": "Hegel GPT-6 Pro",
                                        "active": False,
                                    }
                                ],
                            }
                        ),
                    )
                elif msg.get("type") == "run_job":
                    ext_received_jobs.append(msg)
                    jid = msg["job_id"]
                    if msg["kind"] == "read_last":
                        await ws_send_masked_text(
                            ext_w,
                            json.dumps(
                                {
                                    "type": "job_event",
                                    "job_id": jid,
                                    "event": "completed",
                                    "site": "chatgpt",
                                    "tab_id": 42,
                                    "thread_url": "https://chatgpt.com/c/proj-hegel-updated",
                                    "delivery_mode": "read_last",
                                    "markdown": "## Existing Reply\n\nAll checks passed.",
                                }
                            ),
                        )
                    else:
                        # Verify alias resolved into target fields and .md attachment arrived intact
                        assert msg["target"]["site"] == "chatgpt"
                        assert msg["target"]["tab_id"] == 42
                        assert msg["target"]["thread_url"] == "https://chatgpt.com/c/proj-hegel"
                        assert len(msg["attachments"]) == 1
                        assert msg["attachments"][0]["name"] == "handoff_v1.md"
                        decoded = base64.b64decode(msg["attachments"][0]["contentBase64"]).decode("utf-8")
                        assert "Loss dropped" in decoded

                        # Simulate waiting_human pause, then generating, then large completion
                        await ws_send_masked_text(
                            ext_w,
                            json.dumps(
                                {
                                    "type": "job_event",
                                    "job_id": jid,
                                    "event": "progress",
                                    "state": "waiting_human",
                                    "waiting_reason": "Please verify login in Chrome",
                                    "site": "chatgpt",
                                    "tab_id": 42,
                                }
                            ),
                        )
                        await asyncio.sleep(0.25)
                        await ws_send_masked_text(
                            ext_w,
                            json.dumps(
                                {
                                    "type": "job_event",
                                    "job_id": jid,
                                    "event": "progress",
                                    "state": "generating",
                                    "detail": "ChatGPT Pro thinking",
                                    "current_chars": 1200,
                                    "delivery_mode": "attach:file_input",
                                    "site": "chatgpt",
                                    "tab_id": 42,
                                    "thread_url": "https://chatgpt.com/c/proj-hegel-updated",
                                }
                            ),
                        )
                        await asyncio.sleep(0.15)
                        await ws_send_masked_text(
                            ext_w,
                            json.dumps(
                                {
                                    "type": "job_event",
                                    "job_id": jid,
                                    "event": "completed",
                                    "site": "chatgpt",
                                    "tab_id": 42,
                                    "thread_url": "https://chatgpt.com/c/proj-hegel-updated",
                                    "delivery_mode": "attach:file_input",
                                    "markdown": big_reply,
                                }
                            ),
                        )

        ext_task = asyncio.create_task(mock_ext_loop())

        # 3. Drive MCP stdio server in a worker thread against our live daemon
        def run_mcp_session() -> None:
            env = os.environ.copy()
            env["WEB_MD_RELAY_HOST"] = "127.0.0.1"
            env["WEB_MD_RELAY_PORT"] = str(port)
            env["WEB_MD_RELAY_TOKEN"] = token
            env["WEB_MD_RELAY_NO_AUTOSTART"] = "1"
            proc = subprocess.Popen(
                [sys.executable, str(RELAY_DIR / "mcp_server.py")],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
            )
            assert proc.stdin and proc.stdout

            def rpc(req_id: int, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
                msg = {"jsonrpc": "2.0", "id": req_id, "method": method}
                if params is not None:
                    msg["params"] = params
                proc.stdin.write(json.dumps(msg) + "\n")
                proc.stdin.flush()
                line = proc.stdout.readline()
                return json.loads(line)

            try:
                init = rpc(1, "initialize", {"protocolVersion": "2024-11-05"})
                assert init["result"]["serverInfo"]["name"] == "web-md-relay"

                tools = rpc(2, "tools/list")
                names = {t["name"] for t in tools["result"]["tools"]}
                assert {"web_relay_status", "web_relay_send", "web_relay_poll", "web_relay_read_last", "web_relay_bind_tab"} <= names

                # Bind alias 'hegel-gpt6'
                bind_res = rpc(
                    3,
                    "tools/call",
                    {"name": "web_relay_bind_tab", "arguments": {"alias": "hegel-gpt6", "tab_id": 42}},
                )
                assert not bind_res["result"]["isError"]
                assert bind_res["result"]["structuredContent"]["binding"]["site"] == "chatgpt"

                # Send .md file via alias
                send_res = rpc(
                    4,
                    "tools/call",
                    {
                        "name": "web_relay_send",
                        "arguments": {
                            "alias": "hegel-gpt6",
                            "md_files": [str(in_md)],
                            "prompt": "Audit this handoff.",
                            "output_md": str(out_md),
                            "wait_seconds": 5,
                        },
                    },
                )
                assert not send_res["result"]["isError"]
                st1 = send_res["result"]["structuredContent"]
                # Should wake immediately on waiting_human (or complete if fast)
                assert st1["state"] in {"waiting_human", "done"}
                jid = st1["job_id"]

                # Poll until done
                cur = st1
                for idx in range(5, 12):
                    if cur["done"]:
                        break
                    poll_res = rpc(
                        idx,
                        "tools/call",
                        {"name": "web_relay_poll", "arguments": {"job_id": jid, "wait_seconds": 5}},
                    )
                    cur = poll_res["result"]["structuredContent"]
                    if cur["state"] == "waiting_human":
                        time.sleep(0.15)
                assert cur["state"] == "done"
                assert cur["delivery_mode"] == "attach:file_input"
                assert cur["thread_url"] == "https://chatgpt.com/c/proj-hegel-updated"

                # Test read_last tool
                rl_res = rpc(
                    20,
                    "tools/call",
                    {
                        "name": "web_relay_read_last",
                        "arguments": {"alias": "hegel-gpt6", "output_md": str(last_md)},
                    },
                )
                assert not rl_res["result"]["isError"]
                assert rl_res["result"]["structuredContent"]["state"] == "done"
            finally:
                proc.stdin.close()
                proc.wait(timeout=5)

        await asyncio.to_thread(run_mcp_session)

        # Verify output files & alias URL update
        assert out_md.is_file()
        assert out_md.read_text(encoding="utf-8").strip() == big_reply.strip()
        meta_file = out_md.with_suffix(".md.meta.json")
        assert meta_file.is_file()
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        assert meta["site"] == "chatgpt"
        assert meta["response_chars"] == len(big_reply.strip())
        assert hub.bindings["hegel-gpt6"]["thread_url"] == "https://chatgpt.com/c/proj-hegel-updated"
        assert "All checks passed." in last_md.read_text(encoding="utf-8")

        # Verify CLI status works too (run in thread so it doesn't block this event loop)
        cli_status = await asyncio.to_thread(
            client_lib.api_request,
            "GET",
            "/api/status",
            base_url=base_url,
            token=token,
            auto_start=False,
        )
        assert cli_status["extension_connected"] is True

        # Verify cancel endpoint cleanly cancels an in-flight job
        cancel_out = tmp_path / "audit_out" / "cancelled.md"
        cancel_job = await hub.submit_job(
            {
                "alias": "hegel-gpt6",
                "prompt": "cancel me",
                "output_md": str(cancel_out),
            },
            kind="send",
        )
        cancelled = await hub.cancel_job(cancel_job.job_id)
        assert cancelled.state == "cancelled"

        ext_task.cancel()
        ext_w.close()
        await server.stop()

    asyncio.run(scenario())


def test_md_extract_js_with_node() -> None:
    """Verify DOM-to-Markdown extraction (KaTeX, Gemini data-math, code fences, tables, thought filtering)."""
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not installed on PATH")

    js_test = r"""
const assert = require('assert');
const { domToMarkdown, domToMarkdownWithAssets, decodeDataSvgUri } = require(process.argv[1]);

// Minimal DOM tree mock implementing nodeType, tagName, className, childNodes, children, textContent, getAttribute, querySelector, querySelectorAll
function el(tag, attrs = {}, children = []) {
  const node = {
    nodeType: 1,
    tagName: tag.toUpperCase(),
    className: attrs.class || '',
    _attrs: attrs,
    childNodes: [],
    get children() { return this.childNodes.filter(c => c.nodeType === 1); },
    get textContent() { return this.childNodes.map(c => c.nodeType === 3 ? c.nodeValue : c.textContent).join(''); },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this._attrs, k) ? this._attrs[k] : null; },
    querySelectorAll(sel) {
      const out = [];
      const selectors = sel.split(',').map(s => s.trim());
      function match(n, s) {
        if (s === 'tr') return n.tagName === 'TR';
        if (s === 'code') return n.tagName === 'CODE';
        if (s === 'annotation[encoding="application/x-tex"]') {
          return n.tagName === 'ANNOTATION' && n.getAttribute('encoding') === 'application/x-tex';
        }
        return false;
      }
      function walk(n) {
        for (const c of n.children) {
          if (selectors.some(s => match(c, s))) out.push(c);
          walk(c);
        }
      }
      walk(this);
      return out;
    },
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
  };
  for (const ch of children) {
    node.childNodes.push(typeof ch === 'string' ? { nodeType: 3, nodeValue: ch } : ch);
  }
  return node;
}

const tree = el('div', { class: 'markdown' }, [
  el('model-thoughts', {}, [el('p', {}, ['INTERNAL THOUGHT SHOULD BE SKIPPED'])]),
  el('h2', {}, ['Audit Verdict']),
  el('p', {}, [
    'The bound ',
    el('span', { class: 'katex' }, [
      el('math', {}, [el('annotation', { encoding: 'application/x-tex' }, ['\\epsilon \\le 0.05'])]),
      el('span', { class: 'katex-html', 'aria-hidden': 'true' }, ['GARBAGE_RENDER']),
    ]),
    ' and Gemini inline ',
    el('span', { class: 'math-inline', 'data-math': 'O(N \\log N)' }, ['IGNORED']),
    ' hold.',
  ]),
  el('div', { class: 'katex-display' }, [
    el('math', {}, [el('annotation', { encoding: 'application/x-tex' }, ['J(\\theta) = \\mathbb{E}[R]'])]),
  ]),
  el('pre', {}, [
    el('div', { class: 'code-block-decoration' }, [el('span', {}, ['python']), el('button', {}, ['Copy code'])]),
    el('code', { class: 'language-python' }, ['def f(x):\n    return x + 1\n']),
  ]),
  el('table', {}, [
    el('tr', {}, [el('th', {}, ['Method']), el('th', {}, ['Score'])]),
    el('tr', {}, [el('td', {}, ['Hegel | M9']), el('td', {}, ['0.91'])]),
  ]),
  el('ul', {}, [
    el('li', {}, ['Fix reset bug', el('ul', {}, [el('li', {}, ['Check seed 42'])])]),
    el('li', {}, [el('strong', {}, ['Verify']), ' ledger']),
  ]),
]);

const md = domToMarkdown(tree);
assert(!md.includes('INTERNAL THOUGHT'), 'thoughts leaked: ' + md);
assert(!md.includes('GARBAGE_RENDER'), 'katex html leaked: ' + md);
assert(!md.includes('Copy code'), 'copy button leaked: ' + md);
assert(md.includes('## Audit Verdict'), md);
assert(md.includes('$\\epsilon \\le 0.05$'), md);
assert(md.includes('$O(N \\log N)$'), md);
assert(md.includes('$$\nJ(\\theta) = \\mathbb{E}[R]\n$$'), md);
assert(md.includes('```python\ndef f(x):\n    return x + 1\n```'), md);
assert(md.includes('| Hegel \\| M9 | 0.91 |'), md);
assert(md.includes('- Fix reset bug\n  - Check seed 42'), md);
assert(md.includes('- **Verify** ledger'), md);

// Verify data:image/svg+xml extraction (both percent-encoded UTF-8 & base64, including inside lists)
const rawSvg1 = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 40"><text x="10" y="25">Hegel Revision Blanket</text></svg>';
const rawSvg2 = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 80 40"><title>Wormhole Graph</title><rect width="80" height="40"/></svg>';
const svgTree = el('div', { class: 'markdown' }, [
  el('p', {}, ['Diagram overview:']),
  el('img', {
    src: 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(rawSvg1),
    alt: 'Architecture Map',
  }),
  el('ul', {}, [
    el('li', {}, [
      'Nested item ',
      el('img', {
        src: 'data:image/svg+xml;base64,' + Buffer.from(rawSvg2, 'utf8').toString('base64'),
      }),
    ]),
  ]),
  el('img', { src: 'https://example.com/ignored.png', alt: 'Ignored PNG' }),
]);
const withAssets = domToMarkdownWithAssets(svgTree);
assert.strictEqual(withAssets.inlineSvgs.length, 2, 'expected 2 extracted inline SVGs');
assert.strictEqual(withAssets.inlineSvgs[0].source, 'inline_data_svg');
assert.strictEqual(withAssets.inlineSvgs[0].mime, 'image/svg+xml');
assert(withAssets.inlineSvgs[0].filename.startsWith('svg_01_Architecture_Map'), withAssets.inlineSvgs[0].filename);
assert.strictEqual(
  Buffer.from(withAssets.inlineSvgs[0].contentBase64, 'base64').toString('utf8'),
  rawSvg1
);
assert(withAssets.inlineSvgs[1].filename.startsWith('svg_02_Wormhole_Graph'), withAssets.inlineSvgs[1].filename);
assert.strictEqual(
  Buffer.from(withAssets.inlineSvgs[1].contentBase64, 'base64').toString('utf8'),
  rawSvg2
);
assert(withAssets.markdown.includes(withAssets.inlineSvgs[0].placeholder), withAssets.markdown);
assert(withAssets.markdown.includes(withAssets.inlineSvgs[1].placeholder), withAssets.markdown);
assert(!withAssets.markdown.includes('ignored.png'), withAssets.markdown);
assert.strictEqual(decodeDataSvgUri('data:image/png;base64,AAAA'), null);

// Verify direct inline <svg> flowchart capture, UI-icon exclusion, Shadow DOM, <iframe srcdoc>, cross-origin <iframe>, <canvas>, and mermaid lang
const shadowHost = el('div', { class: 'visual-host' }, []);
shadowHost.shadowRoot = {
  childNodes: [
    el('svg', { viewBox: '0 0 320 140' }, [
      el('rect', { width: '100', height: '40' }),
      el('path', { d: 'M100 20 L180 20' }),
      el('foreignObject', { width: '100', height: '40' }, [el('div', {}, ['Shadow Flow Node'])]),
    ]),
  ],
};
const fakePngB64 = Buffer.alloc(320, 0x89).toString('base64');
const canvasEl = el('canvas', { width: '400', height: '200', 'aria-label': 'Canvas Chart' }, []);
canvasEl.width = 400;
canvasEl.height = 200;
canvasEl.toDataURL = () => 'data:image/png;base64,' + fakePngB64;

const flowTree = el('div', { class: 'markdown' }, [
  el('h2', {}, ['5.1 完整运行结构']),
  // Tiny 16x16 UI icon SVG MUST be skipped
  el('svg', { width: '16', height: '16', viewBox: '0 0 16 16' }, [el('path', { d: 'M1 1 L15 15' })]),
  // Direct inline <svg> flowchart MUST be captured
  el('svg', { viewBox: '0 0 600 240' }, [
    el('rect', { x: '10', y: '10', width: '120', height: '40' }),
    el('path', { d: 'M130 30 L210 30' }),
    el('text', { x: '20', y: '35' }, ['Tier 0 Arbitrator']),
    el('text', { x: '220', y: '35' }, ['Vertical Probe']),
  ]),
  // Shadow DOM <svg> MUST be captured
  shadowHost,
  // <iframe srcdoc> with styled <svg> MUST embed CSS & capture SVG
  el('iframe', {
    title: 'Iframe Styled Flow',
    srcdoc: '<html><head><style>.box{fill:#fff}</style></head><body><svg viewBox="0 0 400 180"><rect class="box" width="90" height="40"/><text x="10" y="25">Loop A</text></svg></body></html>',
  }),
  // <iframe srcdoc> pure-HTML flowchart MUST preserve readable text + .html link
  el('iframe', {
    title: 'Pure HTML Flow',
    srcdoc: '<html><body><div class="node">Step 1: Observe Blindspot</div><div class="node">Step 2: Invent Probe</div></body></html>',
  }),
  // Cross-origin sandbox iframe MUST emit placeholder into iframeCollector
  el('iframe', {
    src: 'https://sandbox.oaiusercontent.com/visual/123',
    title: 'Cross Origin Diagram',
    width: '600',
    height: '320',
  }),
  // <canvas> diagram MUST capture PNG
  canvasEl,
  // Inline data:image/png diagram MUST capture PNG
  el('img', { src: 'data:image/png;base64,' + fakePngB64, alt: 'Inline Raster Plot' }),
  // Trusted remote diagram image MUST emit placeholder into imageCollector
  el('img', { src: 'https://files.oaiusercontent.com/chart-51.png', alt: 'Remote Chart' }),
  // Mermaid fenced code block language tag
  el('pre', {}, [el('code', { class: 'language-mermaid' }, ['flowchart TD\n  A --> B'])]),
]);
const flowAssets = domToMarkdownWithAssets(flowTree, {
  svgCollector: [],
  iframeCollector: [],
  imageCollector: [],
});
assert.strictEqual(flowAssets.inlineSvgs.length, 6, 'expected 6 direct visual assets, got ' + flowAssets.inlineSvgs.length);
assert.strictEqual(flowAssets.inlineSvgs[0].source, 'inline_dom_svg');
const domSvgXml = Buffer.from(flowAssets.inlineSvgs[0].contentBase64, 'base64').toString('utf8');
assert(domSvgXml.includes('xmlns="http://www.w3.org/2000/svg"') && domSvgXml.includes('Tier 0 Arbitrator'), domSvgXml);
assert.strictEqual(flowAssets.inlineSvgs[1].source, 'inline_dom_svg');
assert(flowAssets.inlineSvgs[1].alt.includes('Shadow Flow Node'), flowAssets.inlineSvgs[1].alt);
assert.strictEqual(flowAssets.inlineSvgs[2].source, 'iframe_svg');
const styledIframeSvg = Buffer.from(flowAssets.inlineSvgs[2].contentBase64, 'base64').toString('utf8');
assert(styledIframeSvg.includes('<defs><style>') && styledIframeSvg.includes('.box{fill:#fff}'), styledIframeSvg);
assert.strictEqual(flowAssets.inlineSvgs[3].source, 'iframe_html');
assert(flowAssets.markdown.includes('> Step 1: Observe Blindspot'), flowAssets.markdown);
assert.strictEqual(flowAssets.inlineSvgs[4].source, 'inline_canvas_png');
assert.strictEqual(flowAssets.inlineSvgs[5].source, 'inline_data_img');
assert.strictEqual(flowAssets.iframeVisuals.length, 1);
assert(flowAssets.markdown.includes('{{ARIS_IFRAME_VISUAL:1}}'), flowAssets.markdown);
assert.strictEqual(flowAssets.remoteImages.length, 1);
assert(flowAssets.markdown.includes('{{ARIS_IMG_ASSET:1}}'), flowAssets.markdown);
assert(flowAssets.markdown.includes('```mermaid\nflowchart TD\n  A --> B\n```'), flowAssets.markdown);
console.log('JS_MD_EXTRACT_OK');
"""
    res = subprocess.run(
        [node_bin, "-e", js_test, str(RELAY_DIR / "chrome-extension" / "md_extract.js")],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "JS_MD_EXTRACT_OK" in res.stdout


def test_attachment_download_collection_and_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify daemon moves downloaded staging files into batch attachments_dir and cleans up staging dir."""
    monkeypatch.setattr(daemon, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(daemon, "JOBS_DIR", tmp_path / "state" / "jobs")
    monkeypatch.setattr(daemon, "BINDINGS_FILE", tmp_path / "state" / "bindings.json")
    daemon.ensure_state_dir()

    hub = daemon.RelayHub(token="tok")
    staging = tmp_path / "Downloads" / "aris-relay" / "job123"
    staging.mkdir(parents=True)
    dl_file = staging / "00_FULL_AUDIT_ZH.md"
    dl_file.write_text("# Downloaded Audit\n\nAll numbers verified.\n", encoding="utf-8")

    out_md = tmp_path / "project" / "workflow" / "03_diagnosis" / "batch_001_m9" / "03_web_diagnosis.md"
    att_dir = out_md.parent / "attachments"
    job = daemon.RelayJob(
        job_id="job123",
        kind="send",
        state="generating",
        created_at=time.time(),
        updated_at=time.time(),
        target={"alias": "hegel"},
        prompt="",
        mode="attach",
        attachment_paths=[],
        output_md=str(out_md),
        timeout_sec=300,
        stable_sec=5,
        download_attachments=True,
        attachments_dir=str(att_dir),
        site="chatgpt",
    )
    hub._write_output_files(
        job,
        "Main reply text",
        None,
        [
            {"filename": "00_FULL_AUDIT_ZH.md", "fullPath": str(dl_file), "fileSize": 42, "mime": "text/markdown"},
            {
                "filename": "silent_mem.md",
                "contentBase64": base64.b64encode(b"# Silent In-Memory OK\n").decode("ascii"),
                "fileSize": 22,
                "mime": "text/markdown",
            },
        ],
    )
    moved = att_dir / "00_FULL_AUDIT_ZH.md"
    silent_mem = att_dir / "silent_mem.md"
    assert moved.is_file()
    assert silent_mem.is_file()
    assert "All numbers verified." in moved.read_text(encoding="utf-8")
    assert "Silent In-Memory OK" in silent_mem.read_text(encoding="utf-8")
    assert not staging.exists()
    assert not staging.parent.exists()
    assert len(job.downloaded_attachments) == 2
    meta = json.loads(out_md.with_suffix(".md.meta.json").read_text(encoding="utf-8"))
    assert {x["name"] for x in meta["downloaded_attachments"]} == {"00_FULL_AUDIT_ZH.md", "silent_mem.md"}


def test_zip_attachment_auto_extraction_and_zip_slip_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify .zip attachments auto-extract safely into attachments/<stem>_extracted/ while blocking Zip-Slip."""
    import io
    import zipfile

    monkeypatch.setattr(daemon, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(daemon, "JOBS_DIR", tmp_path / "state" / "jobs")
    monkeypatch.setattr(daemon, "BINDINGS_FILE", tmp_path / "state" / "bindings.json")
    daemon.ensure_state_dir()

    hub = daemon.RelayHub(token="tok")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("report/verdict.md", "# Verdict\nAll good.\n")
        zf.writestr("metrics.json", '{"score": 0.99}\n')
        zf.writestr("../../escape_evil.txt", "SHOULD NOT BE WRITTEN OUTSIDE")
        zf.writestr("/abs/evil.txt", "SHOULD NOT BE WRITTEN")
    zip_bytes = buf.getvalue()

    out_md = tmp_path / "project" / "workflow" / "03_diagnosis" / "batch_001_zip" / "03_web_diagnosis.md"
    att_dir = out_md.parent / "attachments"
    job = daemon.RelayJob(
        job_id="job_zip",
        kind="send",
        state="generating",
        created_at=time.time(),
        updated_at=time.time(),
        target={"alias": "hegel"},
        prompt="",
        mode="attach",
        attachment_paths=[],
        output_md=str(out_md),
        timeout_sec=300,
        stable_sec=5,
        download_attachments=True,
        attachments_dir=str(att_dir),
        site="chatgpt",
    )
    hub._write_output_files(
        job,
        "Main web reply text with zip bundle",
        None,
        [
            {
                "filename": "audit_bundle.zip",
                "contentBase64": base64.b64encode(zip_bytes).decode("ascii"),
                "fileSize": len(zip_bytes),
                "mime": "application/zip",
            }
        ],
    )
    meta = json.loads(out_md.with_suffix(".md.meta.json").read_text(encoding="utf-8"))
    att = meta["downloaded_attachments"][0]
    assert att["name"] == "audit_bundle.zip"
    assert att["sha256"] == hashlib.sha256(zip_bytes).hexdigest()
    ex_dir = Path(att["extract_dir"])
    assert ex_dir.is_dir()
    assert (ex_dir / "report" / "verdict.md").read_text(encoding="utf-8").startswith("# Verdict")
    assert (ex_dir / "metrics.json").read_text(encoding="utf-8").strip() == '{"score": 0.99}'
    assert {f["relpath"] for f in att["extracted_files"]} == {"report/verdict.md", "metrics.json"}
    assert all(len(f["sha256"]) == 64 for f in att["extracted_files"])
    assert len(att["extract_skipped"]) == 2
    assert not (tmp_path / "escape_evil.txt").exists()
    assert not (out_md.parent / "escape_evil.txt").exists()


def test_codex_wsl_bridge_rewrite_and_workflow_init(tmp_path: Path) -> None:
    """Verify UNC cwd rewriting in codex_wsl_bridge and batch auto-increment in workflow_init."""
    import codex_wsl_bridge
    import workflow_init

    raw = '\ufeff{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"codex","arguments":{"prompt":"hi","cwd":"\\\\\\\\wsl.localhost\\\\Ubuntu-22.04\\\\home\\\\alice\\\\workspace\\\\Demo"}}}'
    rewritten = json.loads(codex_wsl_bridge.rewrite_request(raw))
    assert rewritten["params"]["arguments"]["cwd"] == "/home/alice/workspace/Demo"

    proj = tmp_path / "demo_project"
    proj.mkdir()
    assert workflow_init.main(
        ["init", str(proj), "--web-alias", "demo-gpt6", "--paper-alias", "demo-gemini", "--web-model", "6 Pro"]
    ) == 0
    assert (proj / "workflow" / "01_brainstorm").is_dir()
    assert (proj / "workflow" / "03_diagnosis").is_dir()
    assert (proj / "workflow" / "04_revise").is_dir()
    assert (proj / "workflow" / "PROJECT_STATE.md").is_file()

    assert workflow_init.main(["new-batch", str(proj), "diagnosis", "m1_check"]) == 0
    assert workflow_init.main(["new-batch", str(proj), "diagnosis", "m2_fix"]) == 0
    assert workflow_init.main(["new-batch", str(proj), "rollover", "m2_carryover"]) == 0
    assert (proj / "workflow" / "03_diagnosis" / "batch_001_m1_check" / "attachments").is_dir()
    assert (proj / "workflow" / "03_diagnosis" / "batch_002_m2_fix" / "attachments").is_dir()
    assert (proj / "workflow" / "05_handoff" / "batch_001_m2_carryover" / "attachments").is_dir()

    assert workflow_init.main(
        ["record-thread", str(proj), "--codex-thread", "thr-abc-123", "--web-url", "https://chatgpt.com/c/old1"]
    ) == 0
    assert workflow_init.main(
        ["record-thread", str(proj), "--web-url", "https://chatgpt.com/c/new2", "--rollover-reason", "thread_limit_reached"]
    ) == 0
    cfg = json.loads((proj / "workflow" / "relay_config.json").read_text(encoding="utf-8"))
    assert cfg["codex_thread_id"] == "thr-abc-123"
    assert cfg["web_alias"] == "demo-gpt6"
    assert cfg["web_aliases"]["diagnosis"] == "demo-gpt6"
    assert cfg["web_aliases"]["revise_paper"] == "demo-gemini"
    assert cfg["codex_model"] == "gpt-6.3-astra"
    assert cfg["model_routing"]["antigravity"]["harness_and_triage"] == "Neon"
    assert cfg["model_routing"]["antigravity"]["code_and_experiments"] == "Neon Harness + Codex gpt-6.3-astra (ultra)"
    assert cfg["model_routing"]["antigravity"]["analysis_writing_push"] == "Neon"
    assert cfg["web_url"] == "https://chatgpt.com/c/new2"
    assert cfg["web_thread_history"][0]["url"] == "https://chatgpt.com/c/old1"


def test_thread_limit_detection_and_rollover_flow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Project URL derivation, thread_limit_reached propagation, and model-checked rollover."""
    assert (
        daemon.derive_new_thread_url(
            "https://chatgpt.com/g/g-p-demo0001-sample-proj/c/6afe9742-old", "chatgpt"
        )
        == "https://chatgpt.com/g/g-p-demo0001-sample-proj/project"
    )
    assert daemon.derive_new_thread_url("https://chatgpt.com/c/abc123", "chatgpt") == "https://chatgpt.com/"
    assert (
        daemon.derive_new_thread_url("https://gemini.google.com/u/1/app/xyz789", "gemini")
        == "https://gemini.google.com/u/1/app"
    )

    monkeypatch.setattr(daemon, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(daemon, "JOBS_DIR", tmp_path / "state" / "jobs")
    monkeypatch.setattr(daemon, "BINDINGS_FILE", tmp_path / "state" / "bindings.json")
    monkeypatch.setattr(daemon, "PID_FILE", tmp_path / "state" / "daemon.pid")
    daemon.ensure_state_dir()

    token = "rollover-test-token"
    hub = daemon.RelayHub(token=token)
    server = daemon.RelayServer(hub=hub, host="127.0.0.1", port=0)

    old_url = "https://chatgpt.com/g/g-p-demo0001-sample-proj/c/6afe9742-old"
    proj_url = "https://chatgpt.com/g/g-p-demo0001-sample-proj/project"
    hub._upsert_binding(
        "hegel",
        site="chatgpt",
        tab_id=101,
        thread_url=old_url,
        title="分析M2问题",
        model_label="6 Pro",
    )

    async def scenario() -> None:
        await server.start()
        ext_r, ext_w, st = await ws_connect("127.0.0.1", server.port, f"/ws?token={token}")
        assert st == 101
        await ws_send_masked_text(ext_w, json.dumps({"type": "hello", "version": "1.0.0", "tabs": []}))
        ack = await ws_recv_server_text(ext_r)
        assert ack["type"] == "hello_ack"

        rpc_calls = {"count": 0}

        async def mock_ext() -> None:
            while True:
                try:
                    msg = await ws_recv_server_text(ext_r)
                except Exception:
                    break
                if msg.get("type") == "run_job":
                    await ws_send_masked_text(
                        ext_w,
                        json.dumps(
                            {
                                "type": "job_event",
                                "job_id": msg["job_id"],
                                "event": "failed",
                                "error_code": "thread_limit_reached",
                                "thread_limit_reached": True,
                                "error": "Conversation length limit reached: 你已达到此对话的长度上限",
                                "model_label": "6 Pro",
                                "suggested_new_thread_url": proj_url,
                                "tab_id": 101,
                                "site": "chatgpt",
                                "thread_url": old_url,
                            }
                        ),
                    )
                elif msg.get("type") == "rpc" and msg.get("action") == "open_new_thread":
                    rpc_calls["count"] += 1
                    assert msg["params"]["url"] == proj_url
                    if rpc_calls["count"] == 1:
                        # First call simulates wrong default model -> must NOT auto-rebind
                        await ws_send_masked_text(
                            ext_w,
                            json.dumps(
                                {
                                    "type": "rpc_result",
                                    "req_id": msg["req_id"],
                                    "ok": True,
                                    "tab_id": 202,
                                    "site": "chatgpt",
                                    "url": proj_url,
                                    "title": "Assumption Agent",
                                    "model_label": "6.2 中",
                                    "expected_model": "6 Pro",
                                    "model_matches": False,
                                    "composer_ready": True,
                                    "waiting_human": None,
                                }
                            ),
                        )
                    else:
                        # Second call simulates matching model -> MUST auto-rebind & archive old thread
                        await ws_send_masked_text(
                            ext_w,
                            json.dumps(
                                {
                                    "type": "rpc_result",
                                    "req_id": msg["req_id"],
                                    "ok": True,
                                    "tab_id": 203,
                                    "site": "chatgpt",
                                    "url": proj_url,
                                    "title": "Assumption Agent",
                                    "model_label": "6 Pro",
                                    "expected_model": "6 Pro",
                                    "model_matches": True,
                                    "composer_ready": True,
                                    "waiting_human": None,
                                }
                            ),
                        )

        t = asyncio.create_task(mock_ext())

        # 1. Sending to maxed-out thread surfaces structured thread_limit_reached
        job = await hub.submit_job(
            {"alias": "hegel", "prompt": "next check", "output_md": str(tmp_path / "out.md")},
            kind="send",
        )
        done_job = await hub.wait_job(job.job_id, wait_seconds=5)
        assert done_job.state == "error"
        assert done_job.error_code == "thread_limit_reached"
        assert done_job.thread_limit_reached is True
        assert done_job.suggested_new_thread_url == proj_url

        # 2. First rollover sees wrong model ("6.2 中" vs "6 Pro") -> refuses to overwrite alias
        r1 = await hub.rollover_alias("hegel", expected_model="6 Pro")
        assert r1["rebound"] is False
        assert r1["needs_model_switch"] is True
        assert hub.bindings["hegel"]["thread_url"] == old_url

        # 3. Second rollover sees matching "6 Pro" -> rebinds alias and archives old_url
        r2 = await hub.rollover_alias("hegel", expected_model="6 Pro")
        assert r2["rebound"] is True
        assert r2["needs_model_switch"] is False
        assert hub.bindings["hegel"]["tab_id"] == 203
        assert hub.bindings["hegel"]["thread_url"] == proj_url
        assert hub.bindings["hegel"]["previous_threads"][0]["thread_url"] == old_url

        t.cancel()
        ext_w.close()
        await server.stop()

    asyncio.run(scenario())


def test_loop_controller_code_and_paper_modes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Verify configurable Code Loop (previous-issue prompt injection + Codex) vs Paper Loop (NO Codex)."""
    import loop_controller

    # ── 1. Code Loop ──
    code_proj = tmp_path / "code_proj"
    code_proj.mkdir()
    assert (
        loop_controller.main(
            [
                "configure",
                str(code_proj),
                "--loop-type",
                "code",
                "--code-model",
                "gpt-6.3-astra",
                "--analysis-model",
                "Neon",
                "--codex-model",
                "gpt-6.3-astra",
                "--codex-effort",
                "ultra",
                "--web-alias",
                "hegel",
                "--web-model",
                "6 Pro",
                "--max-rounds",
                "4",
                "--initial-issue",
                "Private grader missed return coefficient check",
            ]
        )
        == 0
    )
    capsys.readouterr()

    assert loop_controller.main(["next-round", str(code_proj), "--slug", "m941_fix"]) == 0
    r1_out = json.loads(capsys.readouterr().out)
    assert r1_out["round"] == 1
    assert r1_out["steps"]["codex_audit"]["enabled"] is True
    p1_text = Path(r1_out["prompt_injection_md"]).read_text(encoding="utf-8")
    assert "Private grader missed return coefficient check" in p1_text
    assert "Codex Audit Enabled**: `True`" in p1_text
    assert "Use research-apply to record new decisions." not in p1_text

    # Round 1 resolves INIT-1 but discovers a new P0 -> loop MUST continue
    assert (
        loop_controller.main(
            [
                "record-round",
                str(code_proj),
                "--verdict",
                "needs_targeted_fix",
                "--resolved-id",
                "INIT-1",
                "--new-issue",
                "Attribution ablation still missing frozen-source baseline",
            ]
        )
        == 0
    )
    rec1 = json.loads(capsys.readouterr().out)
    assert rec1["should_continue"] is True
    assert rec1["round_record"]["p0_count"] == 1

    # Round 2 prompt injection must automatically carry Round 1's new issue
    assert loop_controller.main(["next-round", str(code_proj), "--slug", "m941_ablation"]) == 0
    r2_out = json.loads(capsys.readouterr().out)
    p2_text = Path(r2_out["prompt_injection_md"]).read_text(encoding="utf-8")
    assert "Attribution ablation still missing frozen-source baseline" in p2_text
    assert "Private grader missed return coefficient check" not in p2_text

    # Round 2 resolves R1-1 with verdict milestone_passed, BUT a new direction is proposed -> MUST continue!
    assert (
        loop_controller.main(
            [
                "record-round",
                str(code_proj),
                "--loop-type",
                "code",
                "--verdict",
                "milestone_passed",
                "--resolved-id",
                "R1-1",
                "--p0-count",
                "0",
                "--new-direction-proposed",
                "--disagreement",
                "aligned",
            ]
        )
        == 0
    )
    rec2_newdir = json.loads(capsys.readouterr().out)
    assert rec2_newdir["should_continue"] is True

    # Ping-pong disagreement between Gemini & GPT MUST pause for human tie-break
    assert loop_controller.main(["next-round", str(code_proj), "--loop-type", "code", "--slug", "m941_disagree"]) == 0
    r3_out = json.loads(capsys.readouterr().out)
    assert "ROADMAP.md" in Path(r3_out["prompt_injection_md"]).read_text(encoding="utf-8")
    assert (
        loop_controller.main(
            [
                "record-round",
                str(code_proj),
                "--loop-type",
                "code",
                "--verdict",
                "needs_targeted_fix",
                "--p0-count",
                "0",
                "--disagreement",
                "ping_pong",
            ]
        )
        == 0
    )
    rec3_pp = json.loads(capsys.readouterr().out)
    assert rec3_pp["should_continue"] is False
    assert rec3_pp["status"] == "paused"

    # Round 4 satisfies all 4 convergence criteria + strict default evidence/dual-verdict gate -> MUST complete!
    assert loop_controller.main(["next-round", str(code_proj), "--loop-type", "code", "--slug", "m941_done"]) == 0
    r4_out = json.loads(capsys.readouterr().out)
    ev4 = Path(r4_out["batch"]["paths"]["attachments_dir"]) / "r4_verdict.md"
    ev4.write_text("# Round 4 Approved\n", encoding="utf-8")
    ev4_sha = hashlib.sha256(ev4.read_bytes()).hexdigest()
    assert (
        loop_controller.main(
            [
                "record-round",
                str(code_proj),
                "--loop-type",
                "code",
                "--verdict",
                "code_stage_complete",
                "--p0-count",
                "0",
                "--commit-sha",
                "42fc7b5a1b2c3d4e",
                "--evidence-file",
                str(ev4),
                "--verify-sha256",
                f"{ev4}={ev4_sha}",
                "--tests-passed",
                "--tier1-verdict",
                "code_stage_complete",
                "--tier2-verdict",
                "code_stage_complete",
                "--disagreement",
                "aligned",
                "--goal-achieved",
            ]
        )
        == 0
    )
    rec4 = json.loads(capsys.readouterr().out)
    assert rec4["should_continue"] is False
    assert rec4["status"] == "completed"

    # ── 2. Paper Loop on SAME project (separate state file, MUST disable Codex audit) ──
    assert (
        loop_controller.main(
            [
                "configure",
                str(code_proj),
                "--loop-type",
                "paper",
                "--analysis-model",
                "Neon",
                "--target-venue",
                "Operations Research",
                "--anchor",
                "/docs/ref_anchor_1.pdf",
                "--max-rounds",
                "3",
            ]
        )
        == 0
    )
    cfg_out = json.loads(capsys.readouterr().out)
    assert cfg_out["state"]["steps"]["codex_audit"]["enabled"] is False
    assert cfg_out["state"]["steps"]["web_review"]["alias"] == "code_proj-paper-gemini"
    assert (code_proj / "workflow" / "loop_state_code.json").is_file()
    assert (code_proj / "workflow" / "loop_state_paper.json").is_file()
    assert (code_proj / "workflow" / "ROADMAP.md").is_file()

    assert loop_controller.main(["next-round", str(code_proj), "--loop-type", "paper", "--slug", "or_rev1"]) == 0
    pr1 = json.loads(capsys.readouterr().out)
    assert pr1["batch"]["stage"] == "04_revise"
    ptxt = Path(pr1["prompt_injection_md"]).read_text(encoding="utf-8")
    assert "DISABLED" in ptxt
    assert "Operations Research" in ptxt
    assert "/docs/ref_anchor_1.pdf" in ptxt
    assert "ROADMAP.md" in ptxt

    # Strategic fork pauses the paper loop for user decision
    assert (
        loop_controller.main(
            [
                "record-round",
                str(code_proj),
                "--loop-type",
                "paper",
                "--verdict",
                "strategic_fork",
                "--p0-count",
                "1",
                "--strategic-fork",
            ]
        )
        == 0
    )
    prec = json.loads(capsys.readouterr().out)
    assert prec["should_continue"] is False
    assert prec["status"] == "paused"


def test_build_project_alias_and_new_thread_auto_bind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify standardized <project>-<code|paper>-<gpt|gemini> alias naming and auto-bind defaults."""
    assert daemon.build_project_alias("/home/alice/workspace/Demo Project", "chatgpt", "code") == "Demo-Project-code-gpt"
    assert daemon.build_project_alias("/home/alice/workspace/Demo Project", "gemini", "paper") == "Demo-Project-paper-gemini"
    assert (
        daemon.build_project_alias("Auto-claude-code-research-in-sleep", "gemini", "paper")
        == "Auto-claude-code-research-in-sleep-paper-gemini"
    )
    assert daemon.build_project_alias("Thesis-paper-gemini", "gemini", "paper") == "Thesis-paper-gemini"

    monkeypatch.setattr(daemon, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(daemon, "JOBS_DIR", tmp_path / "state" / "jobs")
    monkeypatch.setattr(daemon, "BINDINGS_FILE", tmp_path / "state" / "bindings.json")
    monkeypatch.setattr(daemon, "PID_FILE", tmp_path / "state" / "daemon.pid")
    daemon.ensure_state_dir()

    token = "new-thread-tok"
    hub = daemon.RelayHub(token=token)
    server = daemon.RelayServer(hub=hub, host="127.0.0.1", port=0)

    async def scenario() -> None:
        await server.start()
        ext_r, ext_w, st = await ws_connect("127.0.0.1", server.port, f"/ws?token={token}")
        assert st == 101
        await ws_send_masked_text(ext_w, json.dumps({"type": "hello", "version": "1.0.0", "tabs": []}))
        await ws_recv_server_text(ext_r)

        async def mock_ext() -> None:
            while True:
                try:
                    msg = await ws_recv_server_text(ext_r)
                except Exception:
                    break
                if msg.get("type") == "rpc" and msg.get("action") == "open_new_thread":
                    p = msg["params"]
                    assert p["select_model"] == "Neon"
                    assert p["select_effort"] == "max"
                    await ws_send_masked_text(
                        ext_w,
                        json.dumps(
                            {
                                "type": "rpc_result",
                                "req_id": msg["req_id"],
                                "ok": True,
                                "tab_id": 777,
                                "site": "gemini",
                                "url": "https://gemini.google.com/app",
                                "title": "Google Gemini",
                                "model_label": "Neon 极高",
                                "expected_model": "Neon",
                                "model_matches": True,
                                "composer_ready": True,
                                "waiting_human": None,
                            }
                        ),
                    )

        t = asyncio.create_task(mock_ext())
        res = await hub.create_and_bind_thread(
            site="gemini",
            project_name="/home/alice/workspace/Auto-claude-code-research-in-sleep",
            task_type="paper",
        )
        assert res["ok"] is True
        assert res["bound"] is True
        assert res["alias"] == "Auto-claude-code-research-in-sleep-paper-gemini"
        assert res["requested_model"] == "Neon"
        assert res["requested_effort"] == "max"
        assert hub.bindings["Auto-claude-code-research-in-sleep-paper-gemini"]["tab_id"] == 777
        assert hub.bindings["Auto-claude-code-research-in-sleep-paper-gemini"]["model_label"] == "Neon 极高"

        t.cancel()
        ext_w.close()
        await server.stop()

    asyncio.run(scenario())


def test_multi_profile_routing_no_disconnect_wars(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify two Chrome profiles (ChatGPT Pro + Gemini Ultra) stay connected simultaneously and route by site/tab."""
    monkeypatch.setattr(daemon, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(daemon, "JOBS_DIR", tmp_path / "state" / "jobs")
    monkeypatch.setattr(daemon, "BINDINGS_FILE", tmp_path / "state" / "bindings.json")
    monkeypatch.setattr(daemon, "PID_FILE", tmp_path / "state" / "daemon.pid")
    daemon.ensure_state_dir()

    token = "multi-prof-tok"
    hub = daemon.RelayHub(token=token)
    server = daemon.RelayServer(hub=hub, host="127.0.0.1", port=0)

    async def scenario() -> None:
        await server.start()
        r1, w1, s1 = await ws_connect("127.0.0.1", server.port, f"/ws?token={token}")
        r2, w2, s2 = await ws_connect("127.0.0.1", server.port, f"/ws?token={token}")
        assert s1 == 101 and s2 == 101

        await ws_send_masked_text(
            w1,
            json.dumps(
                {
                    "type": "hello",
                    "profile_id": "prof-gpt",
                    "version": "1.0.0",
                    "tabs": [{"tab_id": 10, "window_id": 1, "site": "chatgpt", "url": "https://chatgpt.com/c/gpt1"}],
                }
            ),
        )
        ack1 = await ws_recv_server_text(r1)
        assert ack1["type"] == "hello_ack"

        await ws_send_masked_text(
            w2,
            json.dumps(
                {
                    "type": "hello",
                    "profile_id": "prof-gemini",
                    "version": "1.0.0",
                    "tabs": [{"tab_id": 20, "window_id": 2, "site": "gemini", "url": "https://gemini.google.com/app/gem1"}],
                }
            ),
        )
        ack2 = await ws_recv_server_text(r2)
        assert ack2["type"] == "hello_ack"

        # BOTH profiles remain connected simultaneously!
        assert len(hub._active_clients()) == 2
        assert len(hub.tabs) == 2

        # Site affinity picks prof-gemini for gemini, prof-gpt for chatgpt
        assert hub._pick_client(site="gemini").client_id == "prof-gemini"
        assert hub._pick_client(site="chatgpt").client_id == "prof-gpt"
        assert hub._pick_client(target={"tab_id": 20}).client_id == "prof-gemini"
        assert hub._pick_client(target={"tab_id": 10}).client_id == "prof-gpt"

        w1.close()
        w2.close()
        await server.stop()

    asyncio.run(scenario())


def test_model_downgrade_detection_confirmed_and_fast_reply(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify silent ChatGPT 6 Pro quota downgrade detection (banner, slug/label drift, fast ~2m reply) & binding preservation."""
    # 1. Explicit banner -> confirmed
    s1, sev1, r1 = daemon.assess_model_downgrade(
        site="chatgpt", expected_model="6 Pro", actual_model_label="6 Pro",
        turn_model_slug="gpt-6-pro", downgrade_notice="You've reached your Pro limit. Responses will use another model.",
        elapsed_sec=120.0, thinking_sec=90,
    )
    assert s1 is True and sev1 == "confirmed" and "banner" in (r1 or "")

    # 2. Turn model slug drifted off Pro -> confirmed
    s2, sev2, _ = daemon.assess_model_downgrade(
        site="chatgpt", expected_model="6 Pro", actual_model_label="6 Pro",
        turn_model_slug="gpt-6-2-instant", downgrade_notice=None,
        elapsed_sec=500.0, thinking_sec=400,
    )
    assert s2 is True and sev2 == "confirmed"

    # 3. Header model_label drifted off Pro -> confirmed
    s3, sev3, _ = daemon.assess_model_downgrade(
        site="chatgpt", expected_model="6 Pro", actual_model_label="6.2 Instant",
        turn_model_slug=None, downgrade_notice=None,
        elapsed_sec=500.0, thinking_sec=400,
    )
    assert s3 is True and sev3 == "confirmed"

    # 4. Fast ~2m thinking time (< 180s) on expected 6 Pro -> suspected_fast_reply
    s4, sev4, _ = daemon.assess_model_downgrade(
        site="chatgpt", expected_model="6 Pro", actual_model_label="6 Pro",
        turn_model_slug=None, downgrade_notice=None,
        elapsed_sec=130.0, thinking_sec=115, had_attachments=True, prompt_chars=500,
    )
    assert s4 is True and sev4 == "suspected_fast_reply"

    # 5. Fast ~2m wall clock without thinking_sec on substantive review -> suspected_fast_reply
    s5, sev5, _ = daemon.assess_model_downgrade(
        site="chatgpt", expected_model="6 Pro", actual_model_label="6 Pro",
        turn_model_slug=None, downgrade_notice=None,
        elapsed_sec=120.0, thinking_sec=None, had_attachments=True, prompt_chars=400,
    )
    assert s5 is True and sev5 == "suspected_fast_reply"

    # 6. Genuine 6 Pro run (~21m thinking) -> NOT flagged
    s6, sev6, r6 = daemon.assess_model_downgrade(
        site="chatgpt", expected_model="6 Pro", actual_model_label="6 Pro",
        turn_model_slug="gpt-6-pro", downgrade_notice=None,
        elapsed_sec=1310.0, thinking_sec=1280, had_attachments=True, prompt_chars=600,
    )
    assert s6 is False and sev6 is None and r6 is None

    # 7. Gemini Neon fast reply -> NOT false-flagged
    s7, sev7, _ = daemon.assess_model_downgrade(
        site="gemini", expected_model="Neon", actual_model_label="Neon",
        turn_model_slug=None, downgrade_notice=None,
        elapsed_sec=45.0, thinking_sec=30, had_attachments=True, prompt_chars=500,
    )
    assert s7 is False and sev7 is None

    # 8. End-to-end RelayHub._on_job_event preserves binding's expected "6 Pro" and records meta flags
    monkeypatch.setattr(daemon, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(daemon, "JOBS_DIR", tmp_path / "state" / "jobs")
    monkeypatch.setattr(daemon, "BINDINGS_FILE", tmp_path / "state" / "bindings.json")
    daemon.ensure_state_dir()

    hub = daemon.RelayHub(token="tok-dg")
    hub._upsert_binding(
        "proj-review-gpt", site="chatgpt", tab_id=101,
        thread_url="https://chatgpt.com/c/abc", model_label="6 Pro",
    )
    out_md = tmp_path / "review.md"
    job = daemon.RelayJob(
        job_id="dg1", kind="send", state="generating",
        created_at=time.time() - 110.0, updated_at=time.time(),
        target={"alias": "proj-review-gpt", "site": "chatgpt", "tab_id": 101},
        prompt="x" * 300, mode="auto", attachment_paths=[str(tmp_path / "plan.md")],
        output_md=str(out_md), timeout_sec=1800.0, stable_sec=6.0,
        site="chatgpt", tab_id=101, thread_url="https://chatgpt.com/c/abc",
        expected_model="6 Pro",
    )
    hub.jobs["dg1"] = job
    asyncio.run(
        hub._on_job_event(
            {
                "type": "job_event",
                "job_id": "dg1",
                "event": "completed",
                "site": "chatgpt",
                "tab_id": 101,
                "thread_url": "https://chatgpt.com/c/abc",
                "model_label": "6.2 Instant",
                "turn_model_slug": "gpt-6-2-instant",
                "thinking_sec": 95,
                "markdown": "## Quick Reply\nLooks fine.",
            }
        )
    )
    pub = job.to_public()
    assert pub["state"] == "done"
    assert pub["model_downgrade_suspected"] is True
    assert pub["model_downgrade_severity"] == "confirmed"
    assert "WARNING: possible model downgrade" in pub["phase_detail"]
    # Binding must still remember expected "6 Pro" (NOT overwritten by downgraded "6.2 Instant")
    assert hub.bindings["proj-review-gpt"]["model_label"] == "6 Pro"
    meta = json.loads(Path(pub["meta_path"]).read_text(encoding="utf-8"))
    assert meta["model_downgrade_suspected"] is True
    assert meta["expected_model"] == "6 Pro"
    assert meta["turn_model_slug"] == "gpt-6-2-instant"
    assert meta["thinking_sec"] == 95


def test_cross_profile_downgrade_failover_cooldown_and_project_url_safety(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify downgrade marks profile cooldown, surfaces alternate ChatGPT profile only, and cross-profile rollover uses clean root URL."""
    monkeypatch.setattr(daemon, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(daemon, "JOBS_DIR", tmp_path / "state" / "jobs")
    monkeypatch.setattr(daemon, "BINDINGS_FILE", tmp_path / "state" / "bindings.json")
    monkeypatch.setattr(daemon, "PROFILE_COOLDOWNS_FILE", tmp_path / "state" / "profile_cooldowns.json")
    monkeypatch.setattr(daemon, "PID_FILE", tmp_path / "state" / "daemon.pid")
    daemon.ensure_state_dir()

    token = "failover-tok"
    hub = daemon.RelayHub(token=token)
    server = daemon.RelayServer(hub=hub, host="127.0.0.1", port=0)

    async def scenario() -> None:
        await server.start()
        r1, w1, _ = await ws_connect("127.0.0.1", server.port, f"/ws?token={token}")
        r2, w2, _ = await ws_connect("127.0.0.1", server.port, f"/ws?token={token}")
        r3, w3, _ = await ws_connect("127.0.0.1", server.port, f"/ws?token={token}")

        await ws_send_masked_text(w1, json.dumps({
            "type": "hello", "profile_id": "prof-gmail", "version": "1.0.0",
            "tabs": [{"tab_id": 10, "window_id": 1, "site": "chatgpt", "url": "https://chatgpt.com/g/g-p-secret123/c/old1"}],
        }))
        await ws_recv_server_text(r1)

        await ws_send_masked_text(w2, json.dumps({
            "type": "hello", "profile_id": "prof-me", "version": "1.0.0",
            "tabs": [{"tab_id": 20, "window_id": 2, "site": "chatgpt", "url": "https://chatgpt.com/"}],
        }))
        await ws_recv_server_text(r2)

        await ws_send_masked_text(w3, json.dumps({
            "type": "hello", "profile_id": "prof-gem-only", "version": "1.0.0",
            "tabs": [{"tab_id": 30, "window_id": 3, "site": "gemini", "url": "https://gemini.google.com/app/g1"}],
        }))
        await ws_recv_server_text(r3)

        hub._upsert_binding(
            "proj-code-gpt", site="chatgpt", tab_id=10,
            thread_url="https://chatgpt.com/g/g-p-secret123/c/old1",
            model_label="6 Pro", client_id="prof-gmail",
        )

        # Confirmed downgrade on prof-gmail. Timing on its own is job-local.
        out_md = tmp_path / "downgraded.md"
        job = daemon.RelayJob(
            job_id="fo1", kind="send", state="generating",
            created_at=time.time() - 95.0, updated_at=time.time(),
            target={"alias": "proj-code-gpt", "site": "chatgpt", "tab_id": 10},
            prompt="audit " * 80, mode="auto", attachment_paths=[str(tmp_path / "doc.md")],
            output_md=str(out_md), timeout_sec=1800.0, stable_sec=6.0,
            site="chatgpt", tab_id=10, client_id="prof-gmail",
            thread_url="https://chatgpt.com/g/g-p-secret123/c/old1", expected_model="6 Pro",
        )
        hub.jobs["fo1"] = job
        await hub._on_job_event(
            {
                "type": "job_event", "job_id": "fo1", "event": "completed",
                "site": "chatgpt", "tab_id": 10, "model_label": "6 Pro",
                "thinking_sec": 85, "markdown": "Quick shallow answer.", "downgrade_notice": "Usage limit reached",
            },
            client=hub.ext_clients["prof-gmail"],
        )
        pub = job.to_public()
        assert pub["model_downgrade_suspected"] is True
        assert pub["failover_recommended"] is True
        assert pub["alternate_profiles"] == ["prof-me"]  # excludes prof-gmail (cooled) and prof-gem-only (no chatgpt tab)
        assert hub.get_profile_cooldown("prof-gmail", "chatgpt") is not None

        # Even a fresh _pick_client(site="chatgpt") must now prefer healthy prof-me over cooled prof-gmail!
        assert hub._pick_client(site="chatgpt").client_id == "prof-me"

        # Now run cross-profile rollover(switch_profile=True) and capture the open_new_thread RPC on prof-me
        seen_open_urls: list[str] = []

        async def mock_me_ext() -> None:
            while True:
                msg = await ws_recv_server_text(r2)
                if msg.get("type") == "rpc" and msg.get("action") == "open_new_thread":
                    seen_open_urls.append(str(msg["params"].get("url") or ""))
                    await ws_send_masked_text(w2, json.dumps({
                        "type": "rpc_result", "req_id": msg["req_id"], "ok": True,
                        "site": "chatgpt", "tab_id": 222, "url": "https://chatgpt.com/",
                        "title": "ChatGPT", "model_label": "6 Pro", "model_matches": True,
                        "composer_ready": True, "waiting_human": None,
                    }))

        t = asyncio.create_task(mock_me_ext())
        res = await hub.rollover_alias(
            "proj-code-gpt",
            expected_model="6 Pro",
            switch_profile=True,
            reason="model_downgrade_failover",
        )
        assert res["ok"] is True and res["rebound"] is True
        assert res["switched_profile"] is True
        assert res["previous_client_id"] == "prof-gmail"
        assert res["client_id"] == "prof-me"
        # MUST open clean root https://chatgpt.com/, NOT prof-gmail's private /g/g-p-secret123/project URL!
        assert seen_open_urls == ["https://chatgpt.com/"]
        assert hub.bindings["proj-code-gpt"]["client_id"] == "prof-me"
        assert hub.bindings["proj-code-gpt"]["tab_id"] == 222

        t.cancel()
        w1.close(); w2.close(); w3.close()
        await server.stop()

    asyncio.run(scenario())


def test_relay_cli_exit_on_human_and_auto_push_default(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Verify relay_cli._wait_loop(..., exit_on_human=True) wakes immediately (code 2) on waiting_human, and CODE_LOOP_DEFAULTS enables auto_push."""
    import loop_controller
    import relay_cli

    assert loop_controller.CODE_LOOP_DEFAULTS["steps"]["handoff_and_push"]["auto_push"] is True

    calls = {"n": 0}

    def fake_api(method: str, path: str, **kw: Any) -> dict[str, Any]:
        calls["n"] += 1
        if calls["n"] == 1:
            return {"job_id": "j_wh", "state": "generating", "done": False, "elapsed_sec": 5.0}
        return {
            "job_id": "j_wh",
            "state": "waiting_human",
            "done": False,
            "waiting_reason": "Please complete login in Chrome",
            "elapsed_sec": 12.0,
        }

    monkeypatch.setattr(relay_cli.client_lib, "api_request", fake_api)
    rc = relay_cli._wait_loop(
        {"job_id": "j_wh", "state": "queued", "done": False, "elapsed_sec": 0.1},
        wait_all=True,
        exit_on_human=True,
    )
    assert rc == 2
    out = json.loads(capsys.readouterr().out)
    assert out["state"] == "waiting_human"


def test_parallel_multi_workflow_chatgpt_load_balancing_and_per_conversation_locks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify multiple concurrent workflows run in parallel on distinct threads AND load-balance across online ChatGPT Chrome profiles."""
    monkeypatch.setattr(daemon, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(daemon, "JOBS_DIR", tmp_path / "state" / "jobs")
    monkeypatch.setattr(daemon, "BINDINGS_FILE", tmp_path / "state" / "bindings.json")
    monkeypatch.setattr(daemon, "PROFILE_COOLDOWNS_FILE", tmp_path / "state" / "profile_cooldowns.json")
    monkeypatch.setattr(daemon, "PID_FILE", tmp_path / "state" / "daemon.pid")
    daemon.ensure_state_dir()

    token = "conc-tok"
    hub = daemon.RelayHub(token=token)
    server = daemon.RelayServer(hub=hub, host="127.0.0.1", port=0)

    async def scenario() -> None:
        await server.start()
        r1, w1, _ = await ws_connect("127.0.0.1", server.port, f"/ws?token={token}")
        r2, w2, _ = await ws_connect("127.0.0.1", server.port, f"/ws?token={token}")

        await ws_send_masked_text(w1, json.dumps({
            "type": "hello", "profile_id": "prof-gmail", "version": "1.0.0",
            "tabs": [
                {"tab_id": 10, "window_id": 1, "site": "chatgpt", "url": "https://chatgpt.com/c/kg1"},
                {"tab_id": 11, "window_id": 1, "site": "chatgpt", "url": "https://chatgpt.com/c/other"},
            ],
        }))
        await ws_recv_server_text(r1)

        await ws_send_masked_text(w2, json.dumps({
            "type": "hello", "profile_id": "prof-me", "version": "1.0.0",
            "tabs": [
                {"tab_id": 20, "window_id": 2, "site": "chatgpt", "url": "https://chatgpt.com/c/hegel1"},
            ],
        }))
        await ws_recv_server_text(r2)

        # 1. Distinct conversations MUST produce distinct lock keys (parallel execution!),
        #    while two different aliases pointing to the SAME conversation URL share ONE lock!
        k_kg = hub._lock_key({"alias": "kg-gpt", "site": "chatgpt", "thread_url": "https://chatgpt.com/c/kg1"})
        k_hegel = hub._lock_key({"alias": "hegel-gpt", "site": "chatgpt", "thread_url": "https://chatgpt.com/c/hegel1"})
        k_kg_dup = hub._lock_key({"alias": "kg-alt", "site": "chatgpt", "thread_url": "https://chatgpt.com/c/kg1?ref=1"})
        assert k_kg != k_hegel
        assert k_kg == k_kg_dup

        # 2. When prof-gmail already has an in-flight ChatGPT job, a second workflow requesting
        #    a new ChatGPT thread MUST automatically load-balance onto idle prof-me!
        hub.jobs["inflight_kg"] = daemon.RelayJob(
            job_id="inflight_kg", kind="send", state="generating",
            created_at=time.time(), updated_at=time.time(),
            target={"alias": "kg-gpt", "site": "chatgpt", "tab_id": 10},
            prompt="p", mode="auto", attachment_paths=[],
            output_md=str(tmp_path / "kg.md"), timeout_sec=1800.0, stable_sec=6.0,
            site="chatgpt", tab_id=10, client_id="prof-gmail",
            thread_url="https://chatgpt.com/c/kg1",
        )
        picked = hub._pick_client(site="chatgpt")
        assert picked.client_id == "prof-me"

        # 3. Submit TWO concurrent jobs (one on prof-gmail/kg1, one on prof-me/hegel1) and verify BOTH dispatch simultaneously!
        hub.jobs.clear()
        hub._upsert_binding("kg-gpt", site="chatgpt", tab_id=10, thread_url="https://chatgpt.com/c/kg1", model_label="6 Pro", client_id="prof-gmail")
        hub._upsert_binding("hegel-gpt", site="chatgpt", tab_id=20, thread_url="https://chatgpt.com/c/hegel1", model_label="6 Pro", client_id="prof-me")

        j1 = await hub.submit_job({"alias": "kg-gpt", "prompt": "audit kg", "output_md": str(tmp_path / "kg_out.md")})
        j2 = await hub.submit_job({"alias": "hegel-gpt", "prompt": "audit hegel", "output_md": str(tmp_path / "hegel_out.md")})

        # Both profiles receive run_job concurrently without waiting for the other to complete!
        m1 = await asyncio.wait_for(ws_recv_server_text(r1), timeout=3.0)
        m2 = await asyncio.wait_for(ws_recv_server_text(r2), timeout=3.0)
        assert m1["type"] == "run_job" and m1["job_id"] == j1.job_id
        assert m2["type"] == "run_job" and m2["job_id"] == j2.job_id

        # Complete both in reverse order (j2 finishes first, j1 second)
        await ws_send_masked_text(w2, json.dumps({
            "type": "job_event", "job_id": j2.job_id, "event": "completed",
            "site": "chatgpt", "tab_id": 20, "thread_url": "https://chatgpt.com/c/hegel1",
            "model_label": "6 Pro", "markdown": "Hegel OK",
        }))
        await ws_send_masked_text(w1, json.dumps({
            "type": "job_event", "job_id": j1.job_id, "event": "completed",
            "site": "chatgpt", "tab_id": 10, "thread_url": "https://chatgpt.com/c/kg1",
            "model_label": "6 Pro", "markdown": "KG OK",
        }))
        done2 = await hub.wait_job(j2.job_id, wait_seconds=5.0)
        done1 = await hub.wait_job(j1.job_id, wait_seconds=5.0)
        assert done1.state == "done" and (tmp_path / "kg_out.md").read_text(encoding="utf-8").strip() == "KG OK"
        assert done2.state == "done" and (tmp_path / "hegel_out.md").read_text(encoding="utf-8").strip() == "Hegel OK"

        w1.close(); w2.close()
        await server.stop()

    asyncio.run(scenario())


def test_auto_nav_never_hijacks_permanent_conversation_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the user manually clicks another chat inside a bound tab mid-job, auto_nav must NEVER overwrite the permanent /c/<idA> binding."""
    monkeypatch.setattr(daemon, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(daemon, "JOBS_DIR", tmp_path / "state" / "jobs")
    monkeypatch.setattr(daemon, "BINDINGS_FILE", tmp_path / "state" / "bindings.json")
    daemon.ensure_state_dir()

    hub = daemon.RelayHub(token="tok-nav")
    kg_url = "https://chatgpt.com/c/00000001-6474-83e8-8cb3-9c68d4c79c1f"
    other_url = "https://chatgpt.com/g/g-p-demo0001000000000000000000000000/c/00000002-a834-83ec-b8c2-69310c2930b3"

    # 1. Permanent binding must NOT be hijacked by another chat URL
    hub._upsert_binding("demo-review-gpt", site="chatgpt", tab_id=10, thread_url=kg_url, model_label="6 Pro")
    job = daemon.RelayJob(
        job_id="nav1", kind="send", state="generating",
        created_at=time.time(), updated_at=time.time(),
        target={"alias": "demo-review-gpt", "site": "chatgpt", "tab_id": 10},
        prompt="p", mode="auto", attachment_paths=[], output_md=str(tmp_path / "out.md"),
        timeout_sec=1800.0, stable_sec=6.0, site="chatgpt", tab_id=10, thread_url=kg_url,
    )
    hub.jobs["nav1"] = job
    asyncio.run(hub._on_job_event({
        "type": "job_event", "job_id": "nav1", "event": "progress", "state": "generating",
        "site": "chatgpt", "tab_id": 10, "thread_url": other_url, "title": "OtherChat",
    }))
    assert hub.bindings["demo-review-gpt"]["thread_url"] == kg_url

    # 2. Temporary local-chatgpt URL MUST still upgrade cleanly to permanent server URL
    hub._upsert_binding(
        "new-proj", site="chatgpt", tab_id=20,
        thread_url="https://chatgpt.com/c/local-chatgpt%3A025a546f-c970-4523-b37e-62eebc9d5b79",
        model_label="6 Pro",
    )
    job2 = daemon.RelayJob(
        job_id="nav2", kind="send", state="generating",
        created_at=time.time(), updated_at=time.time(),
        target={"alias": "new-proj", "site": "chatgpt", "tab_id": 20},
        prompt="p", mode="auto", attachment_paths=[], output_md=str(tmp_path / "out2.md"),
        timeout_sec=1800.0, stable_sec=6.0, site="chatgpt", tab_id=20,
    )
    hub.jobs["nav2"] = job2
    asyncio.run(hub._on_job_event({
        "type": "job_event", "job_id": "nav2", "event": "progress", "state": "generating",
        "site": "chatgpt", "tab_id": 20, "thread_url": kg_url, "title": "Real Chat",
    }))
    assert hub.bindings["new-proj"]["thread_url"] == kg_url


def test_paper_loop_dual_track_config_and_read_only_truth_audit_guard(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Verify Paper Loop dual-track configuration, prompt injection, and strict read-only Codex truth-audit guard."""
    import loop_controller

    proj = tmp_path / "thesis_proj"
    proj.mkdir()

    # 1. Configure dual-track paper loop (thesis_cn + docx + kill_argument + anchors)
    assert (
        loop_controller.main(
            [
                "configure",
                str(proj),
                "--loop-type",
                "paper",
                "--venue-tier",
                "thesis_cn",
                "--manuscript-format",
                "docx",
                "--target-venue",
                "中文博士学位论文",
                "--expert-anchor",
                "/docs/exemplar_1.pdf",
                "--expert-anchor",
                "/docs/exemplar_2.pdf",
                "--offline-anchor",
                "/docs/offline_1.pdf",
                "--offline-anchor",
                "/docs/offline_2.pdf",
                "--offline-anchor",
                "/docs/offline_3.pdf",
                "--offline-anchor",
                "/docs/offline_4.pdf",
                "--anchor",
                "/docs/导师批注_第1章.docx",
                "--enable-kill-argument",
                "--kill-argument-alias",
                "thesis-kill-gpt",
                "--max-rounds",
                "4",
            ]
        )
        == 0
    )
    cfg = json.loads(capsys.readouterr().out)["state"]
    assert cfg["venue_tier"] == "thesis_cn"
    assert cfg["manuscript_format"] == "docx"
    # Codex prose review MUST stay strictly disabled
    assert cfg["steps"]["codex_audit"]["enabled"] is False
    # Zero-context read-only truth audit is enabled and strictly read-only
    assert cfg["steps"]["truth_audit"]["enabled"] is True
    assert cfg["steps"]["truth_audit"]["sandbox"] == "read-only"
    assert cfg["steps"]["truth_audit"]["forbid_prose_edits"] is True
    assert cfg["steps"]["kill_argument_web"]["enabled"] is True
    assert cfg["steps"]["kill_argument_web"]["alias"] == "thesis-kill-gpt"
    assert len(cfg["expert_anchors"]) == 2
    assert len(cfg["offline_anchors"]) == 4
    assert len(cfg["reference_anchors"]) == 1

    # 2. next-round prompt pack surfaces dual-track division, expert+offline distribution anchors, anti-拧巴, De-AI, and PDF visual scan
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "paper", "--slug", "ch1_anchor"]) == 0
    nr = json.loads(capsys.readouterr().out)
    ptxt = Path(nr["prompt_injection_md"]).read_text(encoding="utf-8")
    assert "venue_tier=thesis_cn" in ptxt
    assert "format=docx" in ptxt
    assert "DISABLED" in ptxt
    assert "ENABLED (read-only numeric/citation/repro only)" in ptxt
    assert "experts=2" in ptxt and "offline_data=4" in ptxt
    assert "ORIGIN_GENESIS.md" in ptxt
    assert "OOD-forbidden" in ptxt
    assert "True While-Loop Stop Rule" in ptxt
    assert "Anchor Coverage Reminder" not in ptxt
    assert "牵一发动全身" in ptxt
    assert "TRUE_DEFECT" in ptxt
    assert loop_controller.PAPER_LOOP_DEFAULTS["termination"]["max_rounds"] == 16
    assert loop_controller.CODE_LOOP_DEFAULTS["termination"]["max_rounds"] == 8

    # 3. Hard guard: run-codex --loop-type paper MUST refuse workspace-write!
    rc_write = loop_controller.main(
        [
            "run-codex",
            str(proj),
            "--loop-type",
            "paper",
            "--sandbox",
            "workspace-write",
            "--prompt",
            "check numbers",
        ]
    )
    err_write = capsys.readouterr().err
    assert rc_write == 1
    assert "strictly read-only" in err_write

    # 4. --no-truth-audit disables truth_audit and causes run-codex --loop-type paper to fail closed
    assert (
        loop_controller.main(
            [
                "configure",
                str(proj),
                "--loop-type",
                "paper",
                "--no-truth-audit",
            ]
        )
        == 0
    )
    cfg2 = json.loads(capsys.readouterr().out)["state"]
    assert cfg2["steps"]["truth_audit"]["enabled"] is False
    rc_dis = loop_controller.main(
        [
            "run-codex",
            str(proj),
            "--loop-type",
            "paper",
            "--prompt",
            "check numbers",
        ]
    )
    err_dis = capsys.readouterr().err
    assert rc_dis == 1
    assert "truth_audit is disabled" in err_dis


def test_paper_writing_relay_skill_assets_present_and_well_formed() -> None:
    """Verify paper-writing-relay skill and its 3 modular references exist and preserve core invariants."""
    import re

    repo_root = Path(__file__).resolve().parents[1]
    skill_dir = repo_root / "skills" / "paper-writing-relay"
    skill_md = skill_dir / "SKILL.md"
    assert skill_md.is_file()
    text = skill_md.read_text(encoding="utf-8")
    assert "name: paper-writing-relay" in text
    assert "read-only" in text
    assert "牵一发动全身" in text
    assert "DATA_NEEDED" in text
    assert "ORIGIN_GENESIS.md" in text
    assert "DISTRIBUTION_PROFILE.md" in text
    assert "Dual-Source" in text
    assert "3–4 concrete sub-categories" in text
    assert "while should_continue" in text
    assert "Hand Back to `research-relay-workflow`" in text
    assert "gpt-image-2.6" in text
    assert not re.search(r"\bsk-[A-Za-z0-9]{16,}\b", text)
    assert "scheduler.py wait-for" in text
    for ref_name in (
        "writing-craft-and-de-ai.md",
        "venue-tiers-and-formats.md",
        "audit-and-figure-protocols.md",
    ):
        ref_path = skill_dir / "references" / ref_name
        assert ref_path.is_file(), f"missing reference: {ref_path}"
        ref_text = ref_path.read_text(encoding="utf-8")
        assert len(ref_text) > 1000
        assert not re.search(r"\bsk-[A-Za-z0-9]{16,}\b", ref_text)
    audit_ref = (skill_dir / "references" / "audit-and-figure-protocols.md").read_text(encoding="utf-8")
    assert "queue_dump" in audit_ref and "submit-jsonl" in audit_ref
    research_md = (repo_root / "skills" / "research-relay-workflow" / "SKILL.md").read_text(encoding="utf-8")
    assert "scheduler.py wait-for" in research_md
    assert "submit_cpu_batch" in research_md
    assert "paper-writing-relay" in research_md


def test_inline_data_svg_auto_export_and_link_rewrite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify automatic silent export of data:image/svg+xml diagrams (placeholder + raw fallback + collision handling)."""
    import urllib.parse

    monkeypatch.setattr(daemon, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(daemon, "JOBS_DIR", tmp_path / "state" / "jobs")
    monkeypatch.setattr(daemon, "BINDINGS_FILE", tmp_path / "state" / "bindings.json")
    daemon.ensure_state_dir()

    hub = daemon.RelayHub(token="tok-svg")
    out_dir = tmp_path / "notes"
    out_md = out_dir / "reply.md"
    att_dir = out_dir / "attachments"
    att_dir.mkdir(parents=True, exist_ok=True)
    # Pre-seed an existing file to exercise collision-safe naming + link rewrite accuracy
    (att_dir / "svg_01_Architecture.svg").write_text("<svg>old</svg>", encoding="utf-8")

    svg_a = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 40"><text x="5" y="20">Layer A</text></svg>'
    svg_b = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 40"><title>Fallback B</title></svg>'
    svg_c = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 40"><text x="5" y="20">Base64 C</text></svg>'

    raw_md = (
        "# Diagram Analysis\n\n"
        "![Architecture]({{ARIS_SVG_LINK:svg_01_Architecture.svg}})\n\n"
        f"![Raw Percent](data:image/svg+xml;charset=utf-8,{urllib.parse.quote(svg_b)})\n\n"
        f"![Raw B64](data:image/svg+xml;base64,{base64.b64encode(svg_c.encode('utf-8')).decode('ascii')})\n"
    )
    job = daemon.RelayJob(
        job_id="svgjob1",
        kind="read_last",
        state="generating",
        created_at=time.time(),
        updated_at=time.time(),
        target={"alias": "hegel-principle", "site": "chatgpt", "tab_id": 99},
        prompt="",
        mode="auto",
        attachment_paths=[],
        output_md=str(out_md),
        timeout_sec=120.0,
        stable_sec=6.0,
        site="chatgpt",
        tab_id=99,
        thread_url="https://chatgpt.com/c/svg-test",
    )
    hub.jobs["svgjob1"] = job

    asyncio.run(
        hub._on_job_event(
            {
                "type": "job_event",
                "job_id": "svgjob1",
                "event": "completed",
                "site": "chatgpt",
                "tab_id": 99,
                "thread_url": "https://chatgpt.com/c/svg-test",
                "delivery_mode": "read_last",
                "markdown": raw_md,
                "downloaded_files": [
                    {
                        "index": 1,
                        "filename": "svg_01_Architecture.svg",
                        "placeholder": "{{ARIS_SVG_LINK:svg_01_Architecture.svg}}",
                        "alt": "Architecture",
                        "contentBase64": base64.b64encode(svg_a.encode("utf-8")).decode("ascii"),
                        "fileSize": len(svg_a.encode("utf-8")),
                        "mime": "image/svg+xml",
                        "source": "inline_data_svg",
                    }
                ],
            }
        )
    )

    assert job.state == "done"
    saved_md = out_md.read_text(encoding="utf-8")
    assert "{{ARIS_SVG_LINK:" not in saved_md
    assert "data:image/svg+xml" not in saved_md
    # Collision disambiguated target MUST be linked accurately!
    assert "![Architecture](attachments/svg_01_Architecture_1.svg)" in saved_md
    assert (att_dir / "svg_01_Architecture_1.svg").read_text(encoding="utf-8") == svg_a
    # Pre-existing file stays untouched
    assert (att_dir / "svg_01_Architecture.svg").read_text(encoding="utf-8") == "<svg>old</svg>"

    # Verify all 3 SVGs recorded in job & .meta.json
    assert len(job.downloaded_attachments) == 3
    assert all(a["source"] == "inline_data_svg" and a["mime"] == "image/svg+xml" for a in job.downloaded_attachments)
    assert Path(job.downloaded_attachments[1]["path"]).read_text(encoding="utf-8") == svg_b
    assert Path(job.downloaded_attachments[2]["path"]).read_text(encoding="utf-8") == svg_c
    meta = json.loads(out_md.with_suffix(".md.meta.json").read_text(encoding="utf-8"))
    assert len(meta["downloaded_attachments"]) == 3
    assert meta["response_chars"] == job.response_chars == len(saved_md.strip())

    # Custom attachments_dir in a sibling folder should produce accurate ../custom_svgs/... relative links
    custom_dir = tmp_path / "custom_svgs"
    out_md2 = out_dir / "reply_custom.md"
    job2 = daemon.RelayJob(
        job_id="svgjob2",
        kind="read_last",
        state="generating",
        created_at=time.time(),
        updated_at=time.time(),
        target={"alias": "hegel-principle", "site": "chatgpt", "tab_id": 99},
        prompt="",
        mode="auto",
        attachment_paths=[],
        output_md=str(out_md2),
        timeout_sec=120.0,
        stable_sec=6.0,
        site="chatgpt",
        tab_id=99,
        attachments_dir=str(custom_dir),
    )
    hub.jobs["svgjob2"] = job2
    asyncio.run(
        hub._on_job_event(
            {
                "type": "job_event",
                "job_id": "svgjob2",
                "event": "completed",
                "site": "chatgpt",
                "tab_id": 99,
                "markdown": "![Arch]({{ARIS_SVG_LINK:svg_01_Arch.svg}})",
                "downloaded_files": [
                    {
                        "filename": "svg_01_Arch.svg",
                        "placeholder": "{{ARIS_SVG_LINK:svg_01_Arch.svg}}",
                        "alt": "Arch",
                        "contentBase64": base64.b64encode(svg_a.encode("utf-8")).decode("ascii"),
                        "mime": "image/svg+xml",
                        "source": "inline_data_svg",
                    }
                ],
            }
        )
    )
    assert job2.state == "done"
    assert "![Arch](../custom_svgs/svg_01_Arch.svg)" in out_md2.read_text(encoding="utf-8")
    assert (custom_dir / "svg_01_Arch.svg").read_text(encoding="utf-8") == svg_a

    # Verify new inline visual sources (inline_dom_svg, iframe_svg, iframe_html, inline_canvas_png)
    # are saved with rewritten links and excluded from broken-download false positives.
    out_md3 = tmp_path / "batch_vis" / "review.md"
    vis_svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 200"><text x="10" y="20">Flowchart</text></svg>'
    vis_html = "<html><body><div>Step 1 -> Step 2</div></body></html>"
    vis_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
    job3 = daemon.RelayJob(
        job_id="visjob3",
        kind="read_last",
        state="generating",
        created_at=time.time(),
        updated_at=time.time(),
        target={"alias": "vis-test", "site": "chatgpt"},
        prompt="",
        mode="auto",
        attachment_paths=[],
        output_md=str(out_md3),
        timeout_sec=120.0,
        stable_sec=6.0,
        site="chatgpt",
        tab_id=99,
        thread_url="https://chatgpt.com/c/vis-test",
    )
    hub.jobs["visjob3"] = job3
    asyncio.run(
        hub._on_job_event(
            {
                "type": "job_event",
                "job_id": "visjob3",
                "event": "completed",
                "site": "chatgpt",
                "tab_id": 99,
                "markdown": (
                    "## 5.1 Flow\n\n"
                    "![Flow]({{ARIS_SVG_LINK:svg_01_Flowchart.svg}})\n\n"
                    "[Interactive]({{ARIS_SVG_LINK:visual_02_Flow.html}})\n\n"
                    "![Canvas]({{ARIS_SVG_LINK:diagram_03_Canvas.png}})\n"
                ),
                "downloaded_files": [
                    {
                        "filename": "svg_01_Flowchart.svg",
                        "placeholder": "{{ARIS_SVG_LINK:svg_01_Flowchart.svg}}",
                        "alt": "Flow",
                        "contentBase64": base64.b64encode(vis_svg.encode("utf-8")).decode("ascii"),
                        "mime": "image/svg+xml",
                        "source": "iframe_svg",
                    },
                    {
                        "filename": "visual_02_Flow.html",
                        "placeholder": "{{ARIS_SVG_LINK:visual_02_Flow.html}}",
                        "alt": "Interactive",
                        "contentBase64": base64.b64encode(vis_html.encode("utf-8")).decode("ascii"),
                        "mime": "text/html",
                        "source": "iframe_html",
                    },
                    {
                        "filename": "diagram_03_Canvas.png",
                        "placeholder": "{{ARIS_SVG_LINK:diagram_03_Canvas.png}}",
                        "alt": "Canvas",
                        "contentBase64": base64.b64encode(vis_png).decode("ascii"),
                        "mime": "image/png",
                        "source": "inline_canvas_png",
                    },
                ],
            }
        )
    )
    assert job3.state == "done"
    saved3 = out_md3.read_text(encoding="utf-8")
    assert "{{ARIS_SVG_LINK:" not in saved3
    assert "![Flow](attachments/svg_01_Flowchart.svg)" in saved3
    assert "[Interactive](attachments/visual_02_Flow.html)" in saved3
    assert "![Canvas](attachments/diagram_03_Canvas.png)" in saved3
    assert (out_md3.parent / "attachments" / "svg_01_Flowchart.svg").read_text(encoding="utf-8") == vis_svg
    assert (out_md3.parent / "attachments" / "diagram_03_Canvas.png").read_bytes() == vis_png
    broken = daemon.assess_broken_download_links(
        site="chatgpt",
        markdown="See [missing.zip](sandbox:/mnt/data/missing.zip)",
        downloaded_files=[{"filename": "missing.zip", "source": "iframe_svg"}],
        download_attachments=True,
    )
    assert len(broken) == 1 and broken[0]["filename"] == "missing.zip"


def test_read_last_all_turns_and_turn_index_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify all_turns and turn_index parameters propagate from HTTP/submit_job into run_job payload."""
    monkeypatch.setattr(daemon, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(daemon, "JOBS_DIR", tmp_path / "state" / "jobs")
    monkeypatch.setattr(daemon, "BINDINGS_FILE", tmp_path / "state" / "bindings.json")
    daemon.ensure_state_dir()

    token = "tok-all-turns"
    hub = daemon.RelayHub(token=token)
    server = daemon.RelayServer(hub=hub, host="127.0.0.1", port=0)

    async def scenario() -> None:
        await server.start()
        port = server.port
        ext_r, ext_w, st = await ws_connect("127.0.0.1", port, f"/ws?token={token}")
        assert st == 101
        await ws_send_masked_text(
            ext_w,
            json.dumps(
                {
                    "type": "hello",
                    "version": "1.1.0",
                    "tabs": [{"tab_id": 77, "site": "chatgpt", "url": "https://chatgpt.com/c/all-turns", "title": "Full Chat", "active": False}],
                }
            ),
        )
        await ws_recv_server_text(ext_r)
        hub._upsert_binding("full-chat", site="chatgpt", tab_id=77, thread_url="https://chatgpt.com/c/all-turns")

        out_md = tmp_path / "full_thread.md"
        job = await hub.submit_job(
            {"alias": "full-chat", "output_md": str(out_md), "all_turns": True, "turn_index": 0},
            kind="read_last",
        )
        run_msg = await asyncio.wait_for(ws_recv_server_text(ext_r), timeout=3.0)
        assert run_msg["type"] == "run_job"
        assert run_msg["kind"] == "read_last"
        assert run_msg["all_turns"] is True
        assert run_msg["turn_index"] == 0

        await ws_send_masked_text(
            ext_w,
            json.dumps(
                {
                    "type": "job_event",
                    "job_id": job.job_id,
                    "event": "completed",
                    "site": "chatgpt",
                    "tab_id": 77,
                    "thread_url": "https://chatgpt.com/c/all-turns",
                    "markdown": "## User (Turn 1)\n\nHi\n\n---\n\n## Assistant (Turn 1)\n\nHello",
                }
            ),
        )
        done = await hub.wait_job(job.job_id, wait_seconds=5.0)
        assert done.state == "done"
        assert done.all_turns is True
        assert done.turn_index == 0
        assert "## User (Turn 1)" in out_md.read_text(encoding="utf-8")

        ext_w.close()
        await server.stop()

    asyncio.run(scenario())


def test_read_last_v120_scroll_reload_and_last_n_turns_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify v1.2.0 last_n_turns, reload, scroll_to_bottom, turns_count, and scroll_debug roundtrip."""
    monkeypatch.setattr(daemon, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(daemon, "JOBS_DIR", tmp_path / "state" / "jobs")
    monkeypatch.setattr(daemon, "BINDINGS_FILE", tmp_path / "state" / "bindings.json")
    daemon.ensure_state_dir()

    token = "tok-v120-scroll"
    hub = daemon.RelayHub(token=token)
    server = daemon.RelayServer(hub=hub, host="127.0.0.1", port=0)

    async def scenario() -> None:
        await server.start()
        port = server.port
        ext_r, ext_w, st = await ws_connect("127.0.0.1", port, f"/ws?token={token}")
        assert st == 101
        await ws_send_masked_text(
            ext_w,
            json.dumps(
                {
                    "type": "hello",
                    "version": "1.2.0",
                    "tabs": [{"tab_id": 88, "site": "chatgpt", "url": "https://chatgpt.com/c/v120", "title": "V120 Chat", "active": False}],
                }
            ),
        )
        await ws_recv_server_text(ext_r)
        hub._upsert_binding("v120-chat", site="chatgpt", tab_id=88, thread_url="https://chatgpt.com/c/v120")

        out_md = tmp_path / "last3.md"
        job = await hub.submit_job(
            {
                "alias": "v120-chat",
                "output_md": str(out_md),
                "last_n_turns": 3,
                "reload": True,
                "scroll_to_bottom": True,
            },
            kind="read_last",
        )
        run_msg = await asyncio.wait_for(ws_recv_server_text(ext_r), timeout=3.0)
        assert run_msg["kind"] == "read_last"
        assert run_msg["last_n_turns"] == 3
        assert run_msg["reload"] is True
        assert run_msg["scroll_to_bottom"] is True

        await ws_send_masked_text(
            ext_w,
            json.dumps(
                {
                    "type": "job_event",
                    "job_id": job.job_id,
                    "event": "completed",
                    "site": "chatgpt",
                    "tab_id": 88,
                    "thread_url": "https://chatgpt.com/c/v120",
                    "markdown": "# V120 Chat\n\n## User (Turn 1)\n\nQ1\n\n## Assistant (Turn 1)\n\nA1",
                    "turns_count": 3,
                    "user_turns_count": 3,
                    "assistant_turns_count": 3,
                    "reloaded": True,
                    "scroll_debug": {"mode": "last_n_turns_3", "scrollSteps": 2, "totalDiscovered": 3},
                }
            ),
        )
        done = await hub.wait_job(job.job_id, wait_seconds=5.0)
        assert done.state == "done"
        assert done.last_n_turns == 3
        assert done.reload is True
        assert done.reloaded is True
        assert done.turns_count == 3
        assert done.user_turns_count == 3
        assert done.assistant_turns_count == 3
        assert done.scroll_debug == {"mode": "last_n_turns_3", "scrollSteps": 2, "totalDiscovered": 3}
        meta = json.loads(Path(done.meta_path).read_text(encoding="utf-8"))
        assert meta["turns_count"] == 3
        assert meta["reloaded"] is True
        assert meta["scroll_debug"]["mode"] == "last_n_turns_3"

        ext_w.close()
        await server.stop()

    asyncio.run(scenario())


def test_gemini_native_attach_and_inline_guard_extension_contract() -> None:
    """Guard v1.3.9 Gemini native attachment, uncapped PerformanceObserver, aria-busy fix, and large inline_fallback cap."""
    ext_dir = RELAY_DIR / "chrome-extension"
    manifest = json.loads((ext_dir / "manifest.json").read_text(encoding="utf-8"))
    content_js = (ext_dir / "content.js").read_text(encoding="utf-8")
    bg_js = (ext_dir / "background.js").read_text(encoding="utf-8")

    assert manifest["version"] == "1.3.23"

    # 0. v1.3.11: Strict scoped Stop-button detection (never matches chat-history resource-card buttons)
    #    + bounded pre-send waiting loop with silent reload & early waiting_human escalation
    assert 'button[aria-label*="Stop" i]' not in content_js
    assert 'button[aria-label*="停止"]' not in content_js
    assert "STRICT_STOP_LABEL_RE" in content_js
    assert "isExcludedStopAncestor" in content_js
    assert "resource-card" in content_js
    assert "findActiveStopButton" in content_js
    assert "PRE_SEND_RELOAD_MS = 120000" in bg_js
    assert "PRE_SEND_STUCK_HUMAN_MS = 180000" in bg_js
    assert "Pre-send tab stuck in generating state" in bg_js

    # 1. Uncapped PerformanceObserver tracking for Google upload + ProcessFile HTTP 200
    assert "PerformanceObserver" in content_js
    assert "push\\.clients6\\.google\\.com\\/upload" in content_js
    assert "BardFrontendService\\/ProcessFile" in content_js
    assert "waitGeminiProcessFiles" in content_js

    # 2. MAIN-world click & single file-change dispatch (never double-fires change)
    assert "main_world_click_marker" in bg_js
    assert "main_world_fire_file_change" in bg_js
    assert "main_world_composer_sync" in bg_js
    assert "Never fire both" in content_js

    # 3. Gemini blank /app zero-state thread bootstrap before Turn 1 native file upload
    assert "isBlankGeminiApp" in bg_js
    assert "Initializing new Gemini conversation thread before native file upload" in bg_js

    # 4. Large-manuscript silent inline_fallback guard (>12k chars refuses inline dump)
    assert "MAX_AUTO_INLINE_FALLBACK_CHARS = 12000" in content_js
    assert "Refusing silent inline_fallback" in content_js

    # 5. Background-tab stale aria-busy="true" fix in isGenerating("gemini")
    assert "leaving `aria-busy=\"true\"` permanently" in content_js


def test_default_web_timeout_is_40_minutes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """All web-relay layers (daemon, CLI, MCP schema, Chrome extension) default to 2400s (40 min)."""
    import mcp_server  # noqa: E402

    assert daemon.DEFAULT_TIMEOUT_SEC == 2400.0

    # CLI parser default
    cli_src = (RELAY_DIR / "relay_cli.py").read_text(encoding="utf-8")
    assert 'add_argument("--timeout-sec", type=float, default=2400)' in cli_src

    # MCP tool schema description
    send_tool = next(t for t in mcp_server.TOOLS if t["name"] == "web_relay_send")
    assert "default 2400 = 40 min" in send_tool["inputSchema"]["properties"]["timeout_sec"]["description"]

    # Chrome extension background.js fallbacks
    bg_js = (RELAY_DIR / "chrome-extension" / "background.js").read_text(encoding="utf-8")
    assert "(Number(msg.timeout_sec) || 2400) * 1000" in bg_js
    assert "Timed out after ${msg.timeout_sec || 2400}s waiting for web reply" in bg_js

    # Daemon submit_job default (omitted and explicit None)
    monkeypatch.setattr(daemon, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(daemon, "JOBS_DIR", tmp_path / "state" / "jobs")
    monkeypatch.setattr(daemon, "BINDINGS_FILE", tmp_path / "state" / "bindings.json")
    daemon.ensure_state_dir()

    sent_payloads: list[dict[str, Any]] = []

    class _FakeWS:
        closed = False

        async def send_json(self, payload: dict[str, Any]) -> None:
            sent_payloads.append(payload)

    async def check_daemon_default() -> None:
        hub = daemon.RelayHub(token="tok-timeout")
        now = time.time()
        hub.ext_clients["c1"] = daemon.ExtClient(
            client_id="c1",
            ws=_FakeWS(),  # type: ignore[arg-type]
            info={"version": "1.3.10"},
            connected_at=now,
            last_seen=now,
            tabs=[{"site": "chatgpt", "tab_id": 1, "url": "https://chatgpt.com/c/demo"}],
        )
        hub._upsert_binding("demo", site="chatgpt", tab_id=1, thread_url="https://chatgpt.com/c/demo")
        out_md = tmp_path / "reply.md"
        job_omitted = await hub.submit_job(
            {"alias": "demo", "prompt": "hi", "output_md": str(out_md)},
            kind="send",
        )
        assert job_omitted.timeout_sec == 2400.0
        job_none = await hub.submit_job(
            {"alias": "demo", "prompt": "hi", "output_md": str(out_md), "timeout_sec": None},
            kind="send",
        )
        assert job_none.timeout_sec == 2400.0
        await asyncio.sleep(0.05)
        assert any(p.get("type") == "run_job" and p.get("timeout_sec") == 2400.0 for p in sent_payloads)
        for task in list(hub._job_tasks.values()):
            task.cancel()
        await asyncio.gather(*hub._job_tasks.values(), return_exceptions=True)

    asyncio.run(check_daemon_default())


def test_pre_experiment_audit_gate_blocks_bypass_and_allows_audited_commits(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Verify programmatic Pre-Live-Experiment gate blocks unaudited builds & hand-written stubs."""
    import subprocess
    import loop_controller

    proj = tmp_path / "demo_proj"
    proj.mkdir()

    def _git(*args: str) -> str:
        cp = subprocess.run(
            ["git", "-C", str(proj), *args],
            check=True,
            capture_output=True,
            text=True,
        )
        return cp.stdout.strip()

    _git("init")
    _git("config", "user.email", "alice@example.com")
    _git("config", "user.name", "Alice")
    (proj / "README.md").write_text("# Demo\n", encoding="utf-8")
    _git("add", "README.md")
    _git("commit", "-m", "init plan commit")
    sha_plan = _git("rev-parse", "HEAD")

    # 1. Hand-written stub loop_state_code.json MUST fail closed (exit 2)
    wf = proj / "workflow"
    wf.mkdir(parents=True)
    (wf / "loop_state_code.json").write_text(
        json.dumps({"branch": "main", "phase": "U3", "status": "in_progress"}),
        encoding="utf-8",
    )
    rc_stub = loop_controller.main(["check-pre-experiment", str(proj), "--experiment-tier", "pilot"])
    out_stub = json.loads(capsys.readouterr().out)
    assert rc_stub == 2 and out_stub["allowed"] is False
    assert any("unconfigured_or_stub_loop_state" in r for r in out_stub["reasons"])

    # 2. Properly configure code loop and record a Plan Review on sha_plan
    assert loop_controller.main(["configure", str(proj), "--loop-type", "code", "--reset"]) == 0
    capsys.readouterr()
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "plan", "--skip-codex-probe"]) == 0
    nr1 = json.loads(capsys.readouterr().out)
    ptxt = Path(nr1["prompt_injection_md"]).read_text(encoding="utf-8")
    assert "Plan Review != Code Review" in ptxt
    assert "check-pre-experiment" in ptxt
    assert (
        loop_controller.main(
            [
                "record-round",
                str(proj),
                "--loop-type",
                "code",
                "--verdict",
                "milestone_passed",
                "--p0-count",
                "0",
                "--p1-count",
                "0",
                "--commit-sha",
                sha_plan,
                "--tier1-verdict",
                "pass",
                "--tier2-verdict",
                "pass",
                "--tests-passed",
            ]
        )
        == 0
    )
    capsys.readouterr()

    # 3. Implement 350 lines of core engine code in a NEW post-build commit (sha_build)
    (proj / "src").mkdir()
    (proj / "src" / "engine.py").write_text(
        "\n".join(f"VAL_{i} = {i}" for i in range(350)) + "\n",
        encoding="utf-8",
    )
    _git("add", "src/engine.py")
    _git("commit", "-m", "implement 350-line U3 core")
    sha_build = _git("rev-parse", "HEAD")

    # Plan Review on sha_plan MUST NOT waive post-build audit on sha_build!
    rc_pilot_blk = loop_controller.main(["check-pre-experiment", str(proj), "--experiment-tier", "pilot"])
    out_pilot_blk = json.loads(capsys.readouterr().out)
    assert rc_pilot_blk == 2 and out_pilot_blk["allowed"] is False
    assert out_pilot_blk["diff_stats"]["committed_code_lines"] == 350
    assert any("post_build_audit_required_before_pilot" in r for r in out_pilot_blk["reasons"])
    assert any("Plan Review != Code Review" in r for r in out_pilot_blk["reasons"])

    rc_conf_blk = loop_controller.main(["check-pre-experiment", str(proj), "--experiment-tier", "confirmation"])
    out_conf_blk = json.loads(capsys.readouterr().out)
    assert rc_conf_blk == 2 and out_conf_blk["allowed"] is False
    assert any("missing_post_build_codex_tier1_audit" in r for r in out_conf_blk["reasons"])
    assert any("missing_post_build_web_tier2_audit" in r for r in out_conf_blk["reasons"])

    # 4. Record post-build Codex Tier-1 pass on sha_build -> pilot ALLOWED, confirmation STILL BLOCKED (missing Web Tier-2)
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "codex_check", "--skip-codex-probe"]) == 0
    capsys.readouterr()
    assert (
        loop_controller.main(
            [
                "record-round",
                str(proj),
                "--loop-type",
                "code",
                "--verdict",
                "pilot_ready",
                "--p0-count",
                "0",
                "--p1-count",
                "0",
                "--commit-sha",
                sha_build,
                "--tier1-verdict",
                "pass",
                "--tests-passed",
            ]
        )
        == 0
    )
    capsys.readouterr()

    rc_pilot_ok = loop_controller.main(["check-pre-experiment", str(proj), "--experiment-tier", "pilot"])
    out_pilot_ok = json.loads(capsys.readouterr().out)
    assert rc_pilot_ok == 0 and out_pilot_ok["allowed"] is True

    rc_conf_still_blk = loop_controller.main(["check-pre-experiment", str(proj), "--experiment-tier", "confirmation"])
    out_conf_still_blk = json.loads(capsys.readouterr().out)
    assert rc_conf_still_blk == 2 and out_conf_still_blk["allowed"] is False
    assert any("missing_post_build_web_tier2_audit" in r for r in out_conf_still_blk["reasons"])

    # 5. A newer round finding P0=1 on sha_build MUST re-block even pilot!
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "web_p0", "--skip-codex-probe"]) == 0
    capsys.readouterr()
    assert (
        loop_controller.main(
            [
                "record-round",
                str(proj),
                "--loop-type",
                "code",
                "--verdict",
                "needs_targeted_fix",
                "--p0-count",
                "1",
                "--p1-count",
                "0",
                "--new-issue",
                "P0:leak",
                "--commit-sha",
                sha_build,
                "--tier2-verdict",
                "major_revision",
            ]
        )
        == 0
    )
    capsys.readouterr()
    p0_issue_id = loop_controller.load_state(proj, "code")["open_issues"][0]["id"]
    rc_reblk = loop_controller.main(["check-pre-experiment", str(proj), "--experiment-tier", "pilot"])
    out_reblk = json.loads(capsys.readouterr().out)
    assert rc_reblk == 2 and out_reblk["allowed"] is False
    assert any("open_p0_on_head" in r for r in out_reblk["reasons"])

    # 6. Dual-audit pass on sha_build -> confirmation ALLOWED, and docs/evidence-only commit preserves ALLOWED
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "dual_ok", "--skip-codex-probe"]) == 0
    capsys.readouterr()
    assert (
        loop_controller.main(
            [
                "record-round",
                str(proj),
                "--loop-type",
                "code",
                "--verdict",
                "milestone_passed",
                "--p0-count",
                "0",
                "--p1-count",
                "0",
                "--resolved-id",
                p0_issue_id,
                "--commit-sha",
                sha_build,
                "--tier1-verdict",
                "pass",
                "--tier2-verdict",
                "pass",
                "--tests-passed",
            ]
        )
        == 0
    )
    capsys.readouterr()
    rc_conf_ok = loop_controller.main(["check-pre-experiment", str(proj), "--experiment-tier", "confirmation"])
    out_conf_ok = json.loads(capsys.readouterr().out)
    assert rc_conf_ok == 0 and out_conf_ok["allowed"] is True

    (proj / "docs" / "evidence").mkdir(parents=True)
    (proj / "docs" / "evidence" / "pilot_summary.json").write_text('{"ok": true}\n', encoding="utf-8")
    _git("add", "docs/evidence/pilot_summary.json")
    _git("commit", "-m", "record pilot evidence only")
    rc_ev_ok = loop_controller.main(["check-pre-experiment", str(proj), "--experiment-tier", "confirmation"])
    out_ev_ok = json.loads(capsys.readouterr().out)
    assert rc_ev_ok == 0 and out_ev_ok["allowed"] is True

    # 7. Verify SKILL.md contains the hardened Pre-Live-Experiment anti-bypass rules
    repo_root = Path(__file__).resolve().parents[1]
    skill_md = (repo_root / "skills" / "research-relay-workflow" / "SKILL.md").read_text(encoding="utf-8")
    assert "Plan Review ≠ Post-Build Code Review" in skill_md
    assert "check-pre-experiment" in skill_md
    assert "STRICTLY `< 150` changed code lines" in skill_md
    assert "gpt-6.3-astra" in skill_md and "ultra" in skill_md and "Neon Harness" in skill_md
    assert "Gemini Carbon (High)" in skill_md and "`<= 3` Carbon workers" in skill_md
    assert "Scheme A" in skill_md
    assert "`IDEA_SEED`" in skill_md
    assert "direction_refuted" in skill_md

    # Verify direction_refuted / dead_end stop-loss verdicts immediately pause (never falsely complete)
    proj_refuted = tmp_path / "refuted_stop_loss_proj"
    proj_refuted.mkdir()
    assert loop_controller.main(["configure", str(proj_refuted), "--loop-type", "code", "--max-rounds", "8"]) == 0
    capsys.readouterr()
    assert loop_controller.main(["next-round", str(proj_refuted), "--loop-type", "code", "--slug", "r1_refute", "--skip-codex-probe"]) == 0
    capsys.readouterr()
    assert loop_controller.main([
        "record-round", str(proj_refuted), "--loop-type", "code",
        "--verdict", "direction_refuted", "--p0-count", "0", "--p1-count", "0",
    ]) == 0
    ref_out = json.loads(capsys.readouterr().out)
    assert ref_out["status"] == "paused"
    assert ref_out["should_continue"] is False
    assert any("direction_refuted:" in r for r in ref_out["stop_reasons"])
    for rel_skill in ("skills/paper-writing-relay/SKILL.md", "skills/gpt-web-review/SKILL.md"):
        s_txt = (repo_root / rel_skill).read_text(encoding="utf-8")
        assert "Gemini Carbon (High)" in s_txt and "`<= 3` Carbon workers" in s_txt
        assert "Hydrogen" in s_txt and "Neon" in s_txt


def test_p0_anti_stuck_escalation_to_neon_harnessed_codex_astra_ultra(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Verify default Neon Harness + Codex gpt-6.3-astra @ ultra P0 guard, plus legacy cyclic & same-class triggers."""
    import loop_controller

    # 1. Default Neon Harness + Codex gpt-6.3-astra @ ultra coding loop:
    #    R1 open P0 -> R2 (1st Astra repair fails) triggers tightened codex_astra_ultra warning -> R3 resolves!
    proj = tmp_path / "stuck_p0_proj"
    proj.mkdir()
    assert loop_controller.main(["configure", str(proj), "--loop-type", "code"]) == 0
    cfg_out = json.loads(capsys.readouterr().out)
    impl_step = cfg_out["state"]["steps"]["implement_and_run"]
    assert impl_step["channel"] == "codex"
    assert impl_step["harness"] == "Neon"
    assert impl_step["model"] == "gpt-6.3-astra"
    assert impl_step["effort"] == "ultra"
    assert impl_step["sandbox"] == "workspace-write"
    assert cfg_out["state"]["steps"]["codex_audit"]["model"] == "gpt-6.3-astra"

    # Round 1: discover P0-01
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "r1", "--skip-codex-probe"]) == 0
    capsys.readouterr()
    assert loop_controller.main([
        "record-round", str(proj), "--loop-type", "code",
        "--verdict", "needs_targeted_fix", "--p0-count", "1", "--p1-count", "0",
        "--open-issues-json", json.dumps([{"id": "P0-01", "severity": "P0", "category": "wormhole_cert", "summary": "虫洞证书越权续命 refit v1->v2"}]),
    ]) == 0
    r1_out = json.loads(capsys.readouterr().out)
    assert r1_out["p0_escalation"]["triggered"] is False
    assert r1_out["p0_escalation"]["primary_coder"] == "neon_harness_codex_astra_ultra"
    assert r1_out["p0_escalation"]["recommended_model"] == "gpt-6.3-astra"

    # Round 2: after 1st Neon Harness + gpt-6.3-astra @ ultra attempt, P0-01 STILL open -> tightened Stage-1 warning (1/2)!
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "r2", "--skip-codex-probe"]) == 0
    capsys.readouterr()
    assert loop_controller.main([
        "record-round", str(proj), "--loop-type", "code",
        "--verdict", "needs_targeted_fix", "--p0-count", "1", "--p1-count", "0",
    ]) == 0
    r2_out = json.loads(capsys.readouterr().out)
    esc = r2_out["p0_escalation"]
    assert esc["triggered"] is True
    assert esc["stage"] == "codex_astra_ultra"
    assert esc["astra_failed_cycles"] == 1
    assert "persistent_p0_id" in esc["triggers"]
    assert "consecutive_p0_round_streak" in esc["triggers"]
    assert esc["recommended_model"] == "gpt-6.3-astra"
    assert esc["recommended_effort"] == "ultra"
    assert esc["recommended_sandbox"] == "workspace-write"
    assert esc["harness_owner"] == "Neon"
    assert "--model gpt-6.3-astra --effort ultra" in esc["command"]

    # Opening Round 3 MUST inject the mandatory Neon-harness -> Codex gpt-6.3-astra ultra banner
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "r3_astra", "--skip-codex-probe"]) == 0
    nr3 = json.loads(capsys.readouterr().out)
    ptxt3 = Path(nr3["prompt_injection_md"]).read_text(encoding="utf-8")
    assert "MANDATORY P0 ANTI-STUCK ESCALATION" in ptxt3
    assert "gpt-6.3-astra" in ptxt3 and "ultra" in ptxt3
    assert "Neon STILL owns the full plan" in ptxt3

    # Resolving P0-01 resets escalation cleanly to False
    assert loop_controller.main([
        "record-round", str(proj), "--loop-type", "code",
        "--verdict", "milestone_passed", "--p0-count", "0", "--p1-count", "0",
        "--resolved-id", "P0-01",
    ]) == 0
    r3_out = json.loads(capsys.readouterr().out)
    assert r3_out["p0_escalation"]["triggered"] is False

    # 2. Cyclic reopen (same bug class re-breaks after resolution) -> triggers reopened_or_cyclic_p0!
    st_cyclic = {
        "loop_type": "code",
        "wsl_project_root": str(proj),
        "termination": {"carbon_p0_escalation_attempts": 2},
        "rounds": [
            {"round": 1, "p0_count": 1, "resolved_ids": [], "added_issues": [{"id": "P0-A", "severity": "P0", "summary": "wormhole certificate donor guard stale refit"}]},
            {"round": 2, "p0_count": 0, "resolved_ids": ["P0-A"], "added_issues": []},
            {"round": 3, "p0_count": 1, "resolved_ids": [], "added_issues": [{"id": "P0-B", "severity": "P0", "summary": "wormhole certificate donor guard regressed on recertification"}]},
        ],
        "open_issues": [
            {"id": "P0-B", "severity": "P0", "status": "open", "opened_round": 3, "summary": "wormhole certificate donor guard regressed on recertification"},
        ],
    }
    esc_cyc = loop_controller.evaluate_p0_escalation(st_cyclic)
    assert esc_cyc["triggered"] is True
    assert "reopened_or_cyclic_p0" in esc_cyc["triggers"]
    assert esc_cyc["recommended_model"] == "gpt-6.3-astra"

    # 3. Same-class P0 cluster across 3 distinct rounds with different IDs (Chinese summaries)
    st_same_cls = {
        "loop_type": "code",
        "wsl_project_root": str(proj),
        "termination": {"carbon_p0_escalation_attempts": 2},
        "rounds": [
            {"round": 1, "p0_count": 1, "resolved_ids": [], "added_issues": [{"id": "P0-1", "severity": "P0", "summary": "虫洞证书越权续命检查遗漏"}]},
            {"round": 2, "p0_count": 0, "resolved_ids": ["P0-1"], "added_issues": []},
            {"round": 3, "p0_count": 1, "resolved_ids": [], "added_issues": [{"id": "P0-2", "severity": "P0", "summary": "虫洞证书重验边界异常"}]},
            {"round": 4, "p0_count": 1, "resolved_ids": [], "added_issues": [{"id": "P0-3", "severity": "P0", "summary": "虫洞证书跨代失效未触发"}]},
        ],
        "open_issues": [
            {"id": "P0-3", "severity": "P0", "status": "open", "opened_round": 4, "summary": "虫洞证书跨代失效未触发"},
        ],
    }
    esc_cls = loop_controller.evaluate_p0_escalation(st_same_cls)
    assert esc_cls["triggered"] is True
    assert "same_class_p0_cluster" in esc_cls["triggers"]

    # 4. Paper Loop MUST NEVER trigger Codex workspace-write escalation
    st_paper = dict(st_cyclic, loop_type="paper")
    esc_paper = loop_controller.evaluate_p0_escalation(st_paper)
    assert esc_paper["triggered"] is False
    assert esc_paper["stage"] == "normal"


def test_p0_stage2_astra_circuit_breaker_and_strategic_fork(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Verify both default Neon Harness + gpt-6.3-astra @ ultra 2-cycle circuit breaker AND legacy Carbon -> Astra 3-stage compatibility."""
    import loop_controller

    # 1. Legacy --code-model Carbon 3-stage CLI flow (Carbon x2 -> gpt-6.3-astra @ ultra x2 -> architectural_escalation)
    proj = tmp_path / "stage2_explicit_proj"
    proj.mkdir()
    assert loop_controller.main([
        "configure", str(proj), "--loop-type", "code",
        "--code-model", "Carbon",
        "--remind-after-rounds", "0", "--max-rounds", "10",
    ]) == 0
    capsys.readouterr()

    # R1: discover P0-01
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "r1", "--skip-codex-probe"]) == 0
    capsys.readouterr()
    assert loop_controller.main([
        "record-round", str(proj), "--loop-type", "code",
        "--verdict", "needs_targeted_fix", "--p0-count", "1", "--p1-count", "0",
        "--open-issues-json", json.dumps([{"id": "P0-01", "severity": "P0", "category": "solver_invariant", "summary": "conservation invariant broken under refit"}]),
    ]) == 0
    r1 = json.loads(capsys.readouterr().out)
    assert r1["p0_escalation"]["stage"] == "normal"
    assert r1["status"] == "active"

    # R2: 1st Carbon repair attempt still P0 -> normal
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "r2", "--skip-codex-probe"]) == 0
    capsys.readouterr()
    assert loop_controller.main([
        "record-round", str(proj), "--loop-type", "code",
        "--verdict", "needs_targeted_fix", "--p0-count", "1", "--p1-count", "0",
        "--fixer", "carbon",
    ]) == 0
    r2 = json.loads(capsys.readouterr().out)
    assert r2["p0_escalation"]["stage"] == "normal"
    assert r2["status"] == "active"

    # R3: 2nd Carbon repair attempt still P0 -> enters Stage 1 (codex_astra_ultra), stays active
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "r3", "--skip-codex-probe"]) == 0
    capsys.readouterr()
    assert loop_controller.main([
        "record-round", str(proj), "--loop-type", "code",
        "--verdict", "needs_targeted_fix", "--p0-count", "1", "--p1-count", "0",
        "--fixer", "carbon",
    ]) == 0
    r3 = json.loads(capsys.readouterr().out)
    assert r3["p0_escalation"]["stage"] == "codex_astra_ultra"
    assert r3["p0_escalation"]["astra_failed_cycles"] == 0
    assert r3["p0_escalation"]["trigger_strategic_fork"] is False
    assert r3["status"] == "active"
    assert r3["should_continue"] is True

    # R4: 1st Astra attempt still P0 -> MUST STAY locked on codex_astra_ultra (never switch back to Carbon!)
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "r4_astra1", "--skip-codex-probe"]) == 0
    capsys.readouterr()
    assert loop_controller.main([
        "record-round", str(proj), "--loop-type", "code",
        "--verdict", "needs_targeted_fix", "--p0-count", "1", "--p1-count", "0",
        "--fixer", "codex_astra_ultra",
    ]) == 0
    r4 = json.loads(capsys.readouterr().out)
    assert r4["p0_escalation"]["stage"] == "codex_astra_ultra"
    assert r4["p0_escalation"]["recommended_model"] == "gpt-6.3-astra"
    assert r4["p0_escalation"]["recommended_effort"] == "ultra"
    assert r4["p0_escalation"]["astra_failed_cycles"] == 1
    assert r4["p0_escalation"]["trigger_strategic_fork"] is False
    assert r4["status"] == "active"
    assert r4["should_continue"] is True

    # Opening R5 prompt pack must show Astra progress (1/2)
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "r5_astra2", "--skip-codex-probe"]) == 0
    nr5 = json.loads(capsys.readouterr().out)
    ptxt5 = Path(nr5["prompt_injection_md"]).read_text(encoding="utf-8")
    assert "MANDATORY P0 ANTI-STUCK ESCALATION" in ptxt5
    assert "Astra cycles used so far: `1/2`" in ptxt5

    # R5: 2nd Astra attempt still P0 -> TRIPS Stage 2 Circuit Breaker (architectural_escalation + auto strategic_fork pause!)
    assert loop_controller.main([
        "record-round", str(proj), "--loop-type", "code",
        "--verdict", "needs_targeted_fix", "--p0-count", "1", "--p1-count", "0",
        "--fixer", "codex_astra_ultra",
    ]) == 0
    r5 = json.loads(capsys.readouterr().out)
    esc5 = r5["p0_escalation"]
    assert esc5["stage"] == "architectural_escalation"
    assert esc5["triggered"] is True
    assert esc5["astra_failed_cycles"] == 2
    assert esc5["max_astra_p0_attempts"] == 2
    assert esc5["escalate_to_web_or_human"] is True
    assert esc5["trigger_strategic_fork"] is True
    assert "astra_p0_cap_exceeded" in esc5["triggers"]
    assert esc5["recommended_fixer"] == "chatgpt_web_6pro_or_human"
    assert esc5["recommended_model"] == "6.3 Astra Pro"
    assert esc5["command"] is None
    assert r5["status"] == "paused"
    assert r5["should_continue"] is False
    assert any("strategic_fork" in reason for reason in r5["stop_reasons"])

    # status reports paused + architectural_escalation cleanly
    assert loop_controller.main(["status", str(proj), "--loop-type", "code"]) == 0
    st5 = json.loads(capsys.readouterr().out)
    assert st5["active_state"]["status"] == "paused"
    assert st5["p0_escalation"]["stage"] == "architectural_escalation"
    assert st5["p0_escalation"]["trigger_strategic_fork"] is True

    # Manual next-round (after human/6.3 Astra Pro consultation) emits MANDATORY ARCHITECTURAL ESCALATION banner; resolving P0 resets cleanly to normal
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "r6_consult", "--skip-codex-probe"]) == 0
    nr6 = json.loads(capsys.readouterr().out)
    ptxt6 = Path(nr6["prompt_injection_md"]).read_text(encoding="utf-8")
    assert "MANDATORY ARCHITECTURAL ESCALATION" in ptxt6
    assert "STOP looping Carbon OR Astra!" in ptxt6

    assert loop_controller.main([
        "record-round", str(proj), "--loop-type", "code",
        "--verdict", "milestone_passed", "--p0-count", "0", "--p1-count", "0",
        "--resolved-id", "P0-01",
    ]) == 0
    r6 = json.loads(capsys.readouterr().out)
    assert r6["p0_escalation"]["stage"] == "normal"
    assert r6["p0_escalation"]["triggered"] is False
    assert r6["p0_escalation"]["astra_failed_cycles"] == 0
    assert r6["p0_escalation"]["trigger_strategic_fork"] is False
    assert r6["status"] == "active"

    # 2. Automatic progression under NEW DEFAULT Neon Harness + Codex gpt-6.3-astra @ ultra (WITHOUT --fixer flag: R1->R3)
    proj_auto = tmp_path / "stage2_auto_proj"
    proj_auto.mkdir()
    assert loop_controller.main([
        "configure", str(proj_auto), "--loop-type", "code",
        "--remind-after-rounds", "0", "--max-rounds", "10",
    ]) == 0
    capsys.readouterr()
    stages_seen: list[tuple[int, str, int, str]] = []
    for rnum in range(1, 4):
        assert loop_controller.main(["next-round", str(proj_auto), "--loop-type", "code", "--slug", f"a{rnum}", "--skip-codex-probe"]) == 0
        capsys.readouterr()
        rec_argv = [
            "record-round", str(proj_auto), "--loop-type", "code",
            "--verdict", "needs_targeted_fix", "--p0-count", "1", "--p1-count", "0",
        ]
        if rnum == 1:
            rec_argv += ["--open-issues-json", json.dumps([{"id": "P0-X", "severity": "P0", "summary": "leakage guard failed"}])]
        assert loop_controller.main(rec_argv) == 0
        out = json.loads(capsys.readouterr().out)
        stages_seen.append((rnum, out["p0_escalation"]["stage"], out["p0_escalation"]["astra_failed_cycles"], out["status"]))
    assert stages_seen == [
        (1, "normal", 0, "active"),
        (2, "codex_astra_ultra", 1, "active"),
        (3, "architectural_escalation", 2, "paused"),
    ]
    assert loop_controller.main(["next-round", str(proj_auto), "--loop-type", "code", "--slug", "a4_consult", "--skip-codex-probe"]) == 0
    na4 = json.loads(capsys.readouterr().out)
    ptxt_a4 = Path(na4["prompt_injection_md"]).read_text(encoding="utf-8")
    assert "MANDATORY ARCHITECTURAL ESCALATION" in ptxt_a4
    assert "STOP looping Codex `gpt-6.3-astra` (`ultra`)!" in ptxt_a4

    # 3. Proactive --fixer codex_astra_ultra x 2 on R1 & R2 trips Stage 2 immediately on R2
    proj_proactive = tmp_path / "stage2_proactive_proj"
    proj_proactive.mkdir()
    assert loop_controller.main([
        "configure", str(proj_proactive), "--loop-type", "code",
        "--remind-after-rounds", "0", "--max-rounds", "10",
    ]) == 0
    capsys.readouterr()
    assert loop_controller.main(["next-round", str(proj_proactive), "--loop-type", "code", "--slug", "p1", "--skip-codex-probe"]) == 0
    capsys.readouterr()
    assert loop_controller.main([
        "record-round", str(proj_proactive), "--loop-type", "code",
        "--verdict", "needs_targeted_fix", "--p0-count", "1", "--p1-count", "0",
        "--fixer", "codex_astra_ultra",
        "--open-issues-json", json.dumps([{"id": "P0-P", "severity": "P0", "summary": "hard mathematical deadlock"}]),
    ]) == 0
    p1_out = json.loads(capsys.readouterr().out)
    assert p1_out["p0_escalation"]["stage"] == "normal"
    assert p1_out["p0_escalation"]["astra_failed_cycles"] == 1
    assert p1_out["status"] == "active"

    assert loop_controller.main(["next-round", str(proj_proactive), "--loop-type", "code", "--slug", "p2", "--skip-codex-probe"]) == 0
    capsys.readouterr()
    assert loop_controller.main([
        "record-round", str(proj_proactive), "--loop-type", "code",
        "--verdict", "needs_targeted_fix", "--p0-count", "1", "--p1-count", "0",
        "--fixer", "codex_astra_ultra",
    ]) == 0
    p2_out = json.loads(capsys.readouterr().out)
    assert p2_out["p0_escalation"]["stage"] == "architectural_escalation"
    assert "astra_p0_cap_exceeded" in p2_out["p0_escalation"]["triggers"]
    assert p2_out["p0_escalation"]["trigger_strategic_fork"] is True
    assert p2_out["status"] == "paused"

    # 4. Cyclic reopen -> Astra x 2 -> Stage 2
    st_cyc_s2 = {
        "loop_type": "code",
        "wsl_project_root": str(proj),
        "termination": {"carbon_p0_escalation_attempts": 2, "astra_p0_escalation_attempts": 2},
        "rounds": [
            {"round": 1, "p0_count": 1, "resolved_ids": [], "added_issues": [{"id": "P0-A", "severity": "P0", "summary": "wormhole certificate donor guard stale refit"}], "p0_escalation_stage": "normal"},
            {"round": 2, "p0_count": 0, "resolved_ids": ["P0-A"], "added_issues": [], "p0_escalation_stage": "normal"},
            {"round": 3, "p0_count": 1, "resolved_ids": [], "added_issues": [{"id": "P0-B", "severity": "P0", "summary": "wormhole certificate donor guard regressed on recertification"}], "p0_escalation_stage": "codex_astra_ultra"},
            {"round": 4, "p0_count": 1, "resolved_ids": [], "added_issues": [], "p0_escalation_stage": "codex_astra_ultra"},
            {"round": 5, "p0_count": 1, "resolved_ids": [], "added_issues": []},
        ],
        "open_issues": [
            {"id": "P0-B", "severity": "P0", "status": "open", "opened_round": 3, "summary": "wormhole certificate donor guard regressed on recertification"},
        ],
    }
    esc_cyc_s2 = loop_controller.evaluate_p0_escalation(st_cyc_s2)
    assert esc_cyc_s2["stage"] == "architectural_escalation"
    assert esc_cyc_s2["astra_failed_cycles"] == 2
    assert esc_cyc_s2["trigger_strategic_fork"] is True

    # 5. Paper Loop MUST NEVER trigger Stage 1 or Stage 2 even with explicit astra tags
    st_paper_s2 = dict(st_cyc_s2, loop_type="paper")
    st_paper_s2["rounds"] = [dict(r, fixer="codex_astra_ultra") for r in st_cyc_s2["rounds"]]
    esc_paper_s2 = loop_controller.evaluate_p0_escalation(st_paper_s2)
    assert esc_paper_s2["stage"] == "normal"
    assert esc_paper_s2["triggered"] is False
    assert esc_paper_s2["trigger_strategic_fork"] is False

    # 6. Skill doc parity check
    skill_text = (REPO_ROOT / "skills" / "research-relay-workflow" / "SKILL.md").read_text(encoding="utf-8")
    assert "architectural_escalation" in skill_text
    assert "Stage-2 Circuit Breaker" in skill_text
    assert "--fixer codex_astra_ultra" in skill_text


def test_perf_detour_cprofile_trigger_optimize_resume_and_escalation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Verify >=20 min local test/op triggers temporary cProfile detour, real profile-summary works, speedup resumes loop, and 2 failed detours escalate cleanly."""
    import cProfile
    import loop_controller

    # 1. Baseline -> early bloat warning -> >=20 min detour -> real cProfile summary -> optimized speedup -> clean resume
    proj = tmp_path / "perf_detour_proj"
    proj.mkdir()
    assert loop_controller.main([
        "configure", str(proj), "--loop-type", "code",
        "--remind-after-rounds", "0", "--max-rounds", "10",
    ]) == 0
    capsys.readouterr()

    # R1: fast baseline (120s)
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "p1", "--skip-codex-probe"]) == 0
    capsys.readouterr()
    assert loop_controller.main([
        "record-round", str(proj), "--loop-type", "code",
        "--verdict", "needs_targeted_fix", "--p0-count", "0", "--p1-count", "1",
        "--local-test-seconds", "120", "--local-test-cmd", "pytest tests/test_core.py",
    ]) == 0
    r1 = json.loads(capsys.readouterr().out)
    assert r1["perf_detour"]["stage"] == "normal"
    assert r1["perf_detour"]["triggered"] is False
    assert r1["perf_detour"]["baseline_local_test_seconds"] == 120.0
    assert r1["perf_detour"]["bloat_ratio"] == 1.0

    # R2: progressive bloat warning (720s = 12 min, 6.0x baseline >= 3x & >= 600s, < 1200s)
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "p2", "--skip-codex-probe"]) == 0
    capsys.readouterr()
    assert loop_controller.main([
        "record-round", str(proj), "--loop-type", "code",
        "--verdict", "needs_targeted_fix", "--p0-count", "0", "--p1-count", "1",
        "--local-test-seconds", "720", "--local-test-cmd", "pytest tests/test_core.py",
    ]) == 0
    r2 = json.loads(capsys.readouterr().out)
    assert r2["perf_detour"]["stage"] == "perf_warning"
    assert r2["perf_detour"]["triggered"] is False
    assert "progressive_local_test_bloat" in r2["perf_detour"]["triggers"]

    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "p3", "--skip-codex-probe"]) == 0
    nr3 = json.loads(capsys.readouterr().out)
    assert "PERFORMANCE BLOAT EARLY WARNING" in Path(nr3["prompt_injection_md"]).read_text(encoding="utf-8")

    # R3: crosses 20 min cap (1380s = 23 min >= 1200s) -> MANDATORY temporary perf detour (loop stays active!)
    assert loop_controller.main([
        "record-round", str(proj), "--loop-type", "code",
        "--verdict", "needs_targeted_fix", "--p0-count", "0", "--p1-count", "1",
        "--local-test-seconds", "1380", "--local-test-cmd", "pytest tests/test_core.py",
    ]) == 0
    r3 = json.loads(capsys.readouterr().out)
    pd3 = r3["perf_detour"]
    assert pd3["triggered"] is True
    assert pd3["stage"] == "perf_detour_required"
    assert pd3["bloat_ratio"] == 11.5
    assert pd3["detour_attempts_used"] == 0
    assert "local_test_time_exceeded" in pd3["triggers"]
    assert "python3 -m cProfile -o" in pd3["profile_command"]
    assert "profile-summary" in pd3["profile_command"]
    assert r3["status"] == "active"
    assert r3["should_continue"] is True

    # status surfaces perf_detour cleanly
    assert loop_controller.main(["status", str(proj), "--loop-type", "code"]) == 0
    st3 = json.loads(capsys.readouterr().out)
    assert st3["perf_detour"]["stage"] == "perf_detour_required"

    # Opening R4 injects mandatory cProfile detour banner + scientific integrity ban
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "p4_detour", "--skip-codex-probe"]) == 0
    nr4 = json.loads(capsys.readouterr().out)
    ptxt4 = Path(nr4["prompt_injection_md"]).read_text(encoding="utf-8")
    assert "MANDATORY PERFORMANCE OPTIMIZATION DETOUR" in ptxt4
    assert "STRICT SCIENTIFIC INTEGRITY BAN" in ptxt4
    assert "profile-summary" in ptxt4

    # Real cProfile + loop_controller profile-summary end-to-end check
    prof_file = Path(nr4["batch"]["paths"]["batch_dir"]) / "perf_profile.prof"
    top_txt = Path(nr4["batch"]["paths"]["batch_dir"]) / "perf_cprofile_top.txt"
    pr = cProfile.Profile()
    pr.enable()
    _dummy_acc = sum(i * i for i in range(5000))
    pr.disable()
    assert _dummy_acc > 0
    pr.dump_stats(str(prof_file))

    assert loop_controller.main([
        "profile-summary", str(prof_file), "--top", "10", "--callers", "-o", str(top_txt), "--json",
    ]) == 0
    ps_out = json.loads(capsys.readouterr().out)
    assert ps_out["ok"] is True
    assert ps_out["total_calls"] > 0
    top_content = top_txt.read_text(encoding="utf-8")
    assert "by cumtime" in top_content
    assert "by tottime" in top_content
    assert "Callers" in top_content

    # R4: after cProfile optimization drops runtime from 1380s -> 45s -> resets to normal & resumes main loop!
    assert loop_controller.main([
        "record-round", str(proj), "--loop-type", "code",
        "--verdict", "needs_targeted_fix", "--p0-count", "0", "--p1-count", "1",
        "--perf-detour-applied", "--perf-before-seconds", "1380",
        "--local-test-seconds", "45", "--perf-profile-file", str(top_txt),
    ]) == 0
    r4 = json.loads(capsys.readouterr().out)
    assert r4["perf_detour"]["triggered"] is False
    assert r4["perf_detour"]["stage"] == "normal"
    assert r4["perf_detour"]["detour_attempts_used"] == 0
    assert r4["round_record"]["perf_speedup_x"] == 30.67
    assert r4["status"] == "active"

    # 2. Anti-bypass (omitting timing does not clear detour), 2-attempt cap (perf_escalation), and irreducible waiver
    proj2 = tmp_path / "perf_escalation_proj"
    proj2.mkdir()
    assert loop_controller.main([
        "configure", str(proj2), "--loop-type", "code",
        "--remind-after-rounds", "0", "--max-rounds", "10",
    ]) == 0
    capsys.readouterr()

    # R1: 1500s -> detour required
    assert loop_controller.main(["next-round", str(proj2), "--loop-type", "code", "--slug", "e1", "--skip-codex-probe"]) == 0
    capsys.readouterr()
    assert loop_controller.main([
        "record-round", str(proj2), "--loop-type", "code",
        "--verdict", "needs_targeted_fix", "--p0-count", "0", "--p1-count", "1",
        "--local-test-seconds", "1500",
    ]) == 0
    assert json.loads(capsys.readouterr().out)["perf_detour"]["stage"] == "perf_detour_required"

    # R2: omits --local-test-seconds -> STILL perf_detour_required (no silent bypass!)
    assert loop_controller.main(["next-round", str(proj2), "--loop-type", "code", "--slug", "e2", "--skip-codex-probe"]) == 0
    capsys.readouterr()
    assert loop_controller.main([
        "record-round", str(proj2), "--loop-type", "code",
        "--verdict", "needs_targeted_fix", "--p0-count", "0", "--p1-count", "1",
    ]) == 0
    assert json.loads(capsys.readouterr().out)["perf_detour"]["stage"] == "perf_detour_required"

    # R3: 1st detour still >= 1200s -> attempts=1, still perf_detour_required
    assert loop_controller.main(["next-round", str(proj2), "--loop-type", "code", "--slug", "e3", "--skip-codex-probe"]) == 0
    capsys.readouterr()
    assert loop_controller.main([
        "record-round", str(proj2), "--loop-type", "code",
        "--verdict", "needs_targeted_fix", "--p0-count", "0", "--p1-count", "1",
        "--perf-detour-applied", "--perf-before-seconds", "1500", "--local-test-seconds", "1300",
    ]) == 0
    e3 = json.loads(capsys.readouterr().out)["perf_detour"]
    assert e3["stage"] == "perf_detour_required"
    assert e3["detour_attempts_used"] == 1

    # R4: 2nd detour still >= 1200s -> trips perf_escalation (anti-loop cap!)
    assert loop_controller.main(["next-round", str(proj2), "--loop-type", "code", "--slug", "e4", "--skip-codex-probe"]) == 0
    capsys.readouterr()
    assert loop_controller.main([
        "record-round", str(proj2), "--loop-type", "code",
        "--verdict", "needs_targeted_fix", "--p0-count", "0", "--p1-count", "1",
        "--perf-detour-applied", "--perf-before-seconds", "1300", "--local-test-seconds", "1250",
    ]) == 0
    e4 = json.loads(capsys.readouterr().out)["perf_detour"]
    assert e4["stage"] == "perf_escalation"
    assert e4["detour_attempts_used"] == 2
    assert "perf_detour_cap_exceeded" in e4["triggers"]

    assert loop_controller.main(["next-round", str(proj2), "--loop-type", "code", "--slug", "e5", "--skip-codex-probe"]) == 0
    nr_e5 = json.loads(capsys.readouterr().out)
    assert "PERFORMANCE DETOUR ESCALATION" in Path(nr_e5["prompt_injection_md"]).read_text(encoding="utf-8")

    # R5: explicit irreducible rationale waives detour cleanly
    assert loop_controller.main([
        "record-round", str(proj2), "--loop-type", "code",
        "--verdict", "needs_targeted_fix", "--p0-count", "0", "--p1-count", "1",
        "--local-test-seconds", "1250",
        "--perf-irreducible-reason", "Exact dense O(N^3) kernel verified by cProfile; offloaded full sweeps to GPU scheduler",
    ]) == 0
    e5 = json.loads(capsys.readouterr().out)["perf_detour"]
    assert e5["irreducible_waived"] is True
    assert e5["triggered"] is False
    assert e5["stage"] == "normal"

    # 3. Custom threshold & Paper Loop exclusion
    st_custom = {
        "loop_type": "code",
        "termination": {"perf_detour_threshold_seconds": 300.0},
        "rounds": [{"round": 1, "local_test_seconds": 310.0}],
    }
    assert loop_controller.evaluate_perf_detour(st_custom)["stage"] == "perf_detour_required"

    st_disabled = dict(st_custom, termination={"perf_detour_threshold_seconds": 0.0})
    assert loop_controller.evaluate_perf_detour(st_disabled)["stage"] == "normal"

    st_paper = dict(st_custom, loop_type="paper", rounds=[{"round": 1, "local_test_seconds": 5000.0}])
    assert loop_controller.evaluate_perf_detour(st_paper)["triggered"] is False
    assert loop_controller.evaluate_perf_detour(st_paper)["stage"] == "normal"

    # 4. Skill doc parity check
    skill_text = (REPO_ROOT / "skills" / "research-relay-workflow" / "SKILL.md").read_text(encoding="utf-8")
    assert "2D. Auto Performance Optimization Detour" in skill_text
    assert "profile-summary" in skill_text
    assert "--local-test-seconds" in skill_text


def test_gemini_refusal_detection_and_auto_cross_profile_failover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Gemini blanket refusal detection, 24h cooldown, Turn-1 auto-failover, pre-failover, and Turn-2+ safe handoff."""
    # 1. Unit tests for assess_gemini_refusal (true positives + strict false-positive guards)
    refused, reason = daemon.assess_gemini_refusal(
        site="gemini",
        markdown="我只是一个语言模型，理解不了这个问题，因此没法帮上忙。",
    )
    assert refused is True
    assert reason and "blanket refusal" in reason

    refused_en, _ = daemon.assess_gemini_refusal(
        site="gemini",
        markdown="I'm just a language model and I can't help with that.",
    )
    assert refused_en is True

    refused_err, _ = daemon.assess_gemini_refusal(
        site="gemini",
        markdown="Something went wrong. Please try again.",
    )
    assert refused_err is True

    # Newly observed Chinese Gemini canned refusal variants (v1.3.20)
    for variant in (
        "身为一个语言模型，我没办法提供这方面的帮助。",
        "我是一个语言模型，这超出了我的设计用途。",
        "由于程序代码的局限，我没法办到。",
        "我无法提供这方面的帮助，因为我只是一个语言模型。",
        "请恕我爱莫能助，我只是一个语言模型，不能理解或回复你的这个问题。",
    ):
        v_ref, v_reason = daemon.assess_gemini_refusal(site="gemini", markdown=variant)
        assert v_ref is True, f"expected refusal match for {variant!r}"
        assert v_reason

    # Long structured Markdown quoting these variants must NOT false-positive
    long_variant_quote = (
        "## Diagnostic Log\n\n"
        "Observed canned replies such as '由于程序代码的局限，我没法办到。' and "
        "'身为一个语言模型，我没办法提供这方面的帮助。' on hidden tabs. "
        + ("Substantive technical audit of Theorem 1 and Table 4. " * 10)
    )
    assert daemon.assess_gemini_refusal(site="gemini", markdown=long_variant_quote) == (False, None)

    # Handshake & long genuine review quoting refusal text must NOT false-positive
    assert daemon.assess_gemini_refusal(site="gemini", markdown="就绪") == (False, None)
    long_review = (
        "## Referee 1 Evaluation\n\n"
        "In Section 4.2, the baseline model returned '我只是一个语言模型，理解不了这个问题，因此没法帮上忙。' "
        "on 3 out of 200 edge prompts. " + ("Detailed substantive critique of Theorem 2 and Table 3. " * 12)
    )
    assert daemon.assess_gemini_refusal(site="gemini", markdown=long_review) == (False, None)
    # ChatGPT site is not classified as Gemini refusal
    assert daemon.assess_gemini_refusal(
        site="chatgpt",
        markdown="我只是一个语言模型，理解不了这个问题，因此没法帮上忙。",
    ) == (False, None)

    # 2. End-to-end two-profile RelayHub failover flow
    monkeypatch.setattr(daemon, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(daemon, "JOBS_DIR", tmp_path / "state" / "jobs")
    monkeypatch.setattr(daemon, "BINDINGS_FILE", tmp_path / "state" / "bindings.json")
    monkeypatch.setattr(daemon, "PROFILE_COOLDOWNS_FILE", tmp_path / "state" / "profile_cooldowns.json")
    monkeypatch.setattr(daemon, "PID_FILE", tmp_path / "state" / "daemon.pid")
    daemon.ensure_state_dir()

    token = "gemini-failover-test-token"
    hub = daemon.RelayHub(token=token)
    server = daemon.RelayServer(hub=hub, host="127.0.0.1", port=0)

    sample_doc = tmp_path / "manuscript.md"
    sample_doc.write_text("# Manuscript Draft\nTheorem 1 holds.\n", encoding="utf-8")

    # Bind fresh blank Gemini tab to degraded profile A
    hub._upsert_binding(
        "demo-paper-gemini",
        site="gemini",
        tab_id=101,
        thread_url="https://gemini.google.com/app",
        title="Google Gemini",
        model_label="Neon 高",
        client_id="prof-gemini-a",
    )
    hub._upsert_binding(
        "demo2-paper-gemini",
        site="gemini",
        tab_id=102,
        thread_url="https://gemini.google.com/app",
        title="Google Gemini",
        model_label="Neon 高",
        client_id="prof-gemini-a",
    )
    hub._upsert_binding(
        "multi-paper-gemini",
        site="gemini",
        tab_id=103,
        thread_url="https://gemini.google.com/app/existingconv123",
        title="Existing Thread",
        model_label="Neon 高",
        client_id="prof-gemini-a",
    )

    async def scenario() -> None:
        await server.start()
        r_a, w_a, st_a = await ws_connect("127.0.0.1", server.port, f"/ws?token={token}")
        r_b, w_b, st_b = await ws_connect("127.0.0.1", server.port, f"/ws?token={token}")
        assert st_a == 101 and st_b == 101

        await ws_send_masked_text(
            w_a,
            json.dumps({
                "type": "hello",
                "version": "1.3.12",
                "profile_id": "prof-gemini-a",
                "tabs": [
                    {"tab_id": 101, "site": "gemini", "url": "https://gemini.google.com/app", "title": "Google Gemini"},
                    {"tab_id": 102, "site": "gemini", "url": "https://gemini.google.com/app", "title": "Google Gemini"},
                    {"tab_id": 103, "site": "gemini", "url": "https://gemini.google.com/app/existingconv123", "title": "Existing Thread"},
                ],
            }),
        )
        assert (await ws_recv_server_text(r_a))["type"] == "hello_ack"

        await ws_send_masked_text(
            w_b,
            json.dumps({
                "type": "hello",
                "version": "1.3.12",
                "profile_id": "prof-gemini-b",
                "tabs": [
                    {"tab_id": 201, "site": "gemini", "url": "https://gemini.google.com/app", "title": "Google Gemini"},
                ],
            }),
        )
        assert (await ws_recv_server_text(r_b))["type"] == "hello_ack"

        events_a: list[dict] = []
        events_b: list[dict] = []
        next_b_tab = {"id": 210}

        async def mock_profile_a() -> None:
            while True:
                try:
                    msg = await ws_recv_server_text(r_a)
                except Exception:
                    break
                events_a.append(msg)
                if msg.get("type") == "run_job":
                    t_url = (msg.get("target") or {}).get("thread_url") or "https://gemini.google.com/app"
                    is_multi = "existingconv123" in t_url
                    await ws_send_masked_text(
                        w_a,
                        json.dumps({
                            "type": "job_event",
                            "job_id": msg["job_id"],
                            "event": "completed",
                            "site": "gemini",
                            "tab_id": (msg.get("target") or {}).get("tab_id") or 101,
                            "thread_url": t_url,
                            "model_label": "Neon 高",
                            "assistant_turns_count": 3 if is_multi else 1,
                            "markdown": "我只是一个语言模型，理解不了这个问题，因此没法帮上忙。",
                        }),
                    )

        async def mock_profile_b() -> None:
            while True:
                try:
                    msg = await ws_recv_server_text(r_b)
                except Exception:
                    break
                events_b.append(msg)
                if msg.get("type") == "rpc" and msg.get("action") == "open_new_thread":
                    next_b_tab["id"] += 1
                    tid = next_b_tab["id"]
                    await ws_send_masked_text(
                        w_b,
                        json.dumps({
                            "type": "rpc_result",
                            "req_id": msg["req_id"],
                            "ok": True,
                            "tab_id": tid,
                            "site": "gemini",
                            "url": "https://gemini.google.com/app",
                            "title": "Google Gemini",
                            "model_label": "Neon 高",
                            "expected_model": msg["params"].get("expected_model") or "Neon",
                            "model_matches": True,
                            "composer_ready": True,
                            "waiting_human": None,
                        }),
                    )
                elif msg.get("type") == "run_job":
                    assert len(msg.get("attachments") or []) == 1
                    tid = (msg.get("target") or {}).get("tab_id") or 211
                    await ws_send_masked_text(
                        w_b,
                        json.dumps({
                            "type": "job_event",
                            "job_id": msg["job_id"],
                            "event": "completed",
                            "site": "gemini",
                            "tab_id": tid,
                            "thread_url": f"https://gemini.google.com/app/healthy_{tid}",
                            "title": "Healthy Gemini Review",
                            "model_label": "Neon 高",
                            "assistant_turns_count": 1,
                            "markdown": "## Full Peer Review\n\nTheorem 1 proof is solid and clearly structured.",
                        }),
                    )

        ta = asyncio.create_task(mock_profile_a())
        tb = asyncio.create_task(mock_profile_b())

        # Scenario A: Turn-1 send hits refusal on prof-gemini-a -> auto-switches to prof-gemini-b!
        out1 = tmp_path / "review_turn1.md"
        j1 = await hub.submit_job(
            {
                "alias": "demo-paper-gemini",
                "prompt": "Please review manuscript.md",
                "md_files": [str(sample_doc)],
                "output_md": str(out1),
            },
            kind="send",
        )
        done1 = await hub.wait_job(j1.job_id, wait_seconds=10)
        assert done1.state == "done"
        assert done1.auto_failover_used is True
        assert done1.failover_from_client_id == "prof-gemini-a"
        assert done1.client_id == "prof-gemini-b"
        assert done1.refusal_suspected is False
        assert "Theorem 1 proof is solid" in out1.read_text(encoding="utf-8")
        assert hub.bindings["demo-paper-gemini"]["client_id"] == "prof-gemini-b"

        # Status snapshot exposes gemini_cooldown on prof-gemini-a and None on prof-gemini-b
        snap = hub.status_snapshot()
        by_cid = {p["client_id"]: p for p in snap["connected_profiles"]}
        assert by_cid["prof-gemini-a"]["gemini_cooldown"] is not None
        assert by_cid["prof-gemini-b"]["gemini_cooldown"] is None

        # Scenario B: Fresh alias still pointing at cooled prof-gemini-a -> pre-switches directly without hitting prof-gemini-a!
        a_jobs_before = sum(1 for e in events_a if e.get("type") == "run_job")
        out2 = tmp_path / "review_prefailover.md"
        j2 = await hub.submit_job(
            {
                "alias": "demo2-paper-gemini",
                "prompt": "Second review",
                "md_files": [str(sample_doc)],
                "output_md": str(out2),
            },
            kind="send",
        )
        done2 = await hub.wait_job(j2.job_id, wait_seconds=10)
        assert done2.state == "done"
        assert done2.auto_failover_used is True
        assert done2.failover_from_client_id == "prof-gemini-a"
        assert done2.client_id == "prof-gemini-b"
        a_jobs_after = sum(1 for e in events_a if e.get("type") == "run_job")
        assert a_jobs_after == a_jobs_before  # Never even touched degraded profile A!

        # Scenario C: Turn-2+ multi-turn thread refusal does NOT drop prior context; flags failover_recommended=True!
        assert hub.clear_profile_cooldown("prof-gemini-a", "gemini") == 1
        out3 = tmp_path / "review_multiturn.md"
        j3 = await hub.submit_job(
            {
                "alias": "multi-paper-gemini",
                "prompt": "Follow-up turn 3",
                "output_md": str(out3),
            },
            kind="send",
        )
        done3 = await hub.wait_job(j3.job_id, wait_seconds=10)
        assert done3.state == "done"
        assert done3.auto_failover_used is False
        assert done3.refusal_suspected is True
        assert done3.failover_recommended is True
        assert done3.alternate_profiles == ["prof-gemini-b"]
        assert hub.get_profile_cooldown("prof-gemini-a", "gemini") is not None

        # Rollover with switch_profile=True cleanly moves multi-paper-gemini to prof-gemini-b
        ro = await hub.rollover_alias(
            "multi-paper-gemini",
            site="gemini",
            expected_model="Neon",
            switch_profile=True,
            reason="gemini_refusal_failover",
        )
        assert ro["rebound"] is True
        assert ro["switched_profile"] is True
        assert ro["client_id"] == "prof-gemini-b"
        assert hub.bindings["multi-paper-gemini"]["client_id"] == "prof-gemini-b"

        ta.cancel()
        tb.cancel()
        w_a.close()
        w_b.close()
        await server.stop()

    asyncio.run(scenario())

    # 3. Skill & extension parity checks
    paper_skill = (REPO_ROOT / "skills" / "paper-writing-relay" / "SKILL.md").read_text(encoding="utf-8")
    assert "Gemini Web Token-Limit & Blanket-Refusal Guard" in paper_skill
    assert "我只是一个文本 AI，在这方面没法帮到你。" in paper_skill
    review_skill = (REPO_ROOT / "skills" / "gpt-web-review" / "SKILL.md").read_text(encoding="utf-8")
    assert "Gemini Web Token-Limit & Blanket-Refusal Guard" in review_skill
    assert "我只是一个文本 AI，在这方面没法帮到你。" in review_skill
    content_js = (REPO_ROOT / "mcp-servers" / "web-md-relay" / "chrome-extension" / "content.js").read_text(encoding="utf-8")
    assert "根据图片和文件生成内容" in content_js
    assert "assistant_turns_count" in content_js
    assert "isChatGPTEmbeddedEditor" in content_js
    assert "chatgpt-writing-block" in content_js
    assert "writing-block-open-link" in content_js
    bg_js = (REPO_ROOT / "mcp-servers" / "web-md-relay" / "chrome-extension" / "background.js").read_text(encoding="utf-8")
    assert "gemini_refusal" in bg_js
    assert "在这方面没法帮到你" in bg_js
    assert "didPostGenReload" in bg_js
    assert "unfocusedPrevTab" in bg_js
    assert "focused: true" not in bg_js
    assert "GEMINI_STREAM_FREEZE_MS" in bg_js
    assert "GEMINI_ZERO_CHAR_STALL_MS" in bg_js
    assert "gemini_stream_stalled" in bg_js
    assert 'pollSite === "gemini"' in bg_js


def test_gemini_zombie_stop_stream_stalled_rescue_and_fast_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify daemon propagates stream_stalled rescued partial output AND 0-char gemini_stream_stalled fast-fail."""
    monkeypatch.setattr(daemon, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(daemon, "JOBS_DIR", tmp_path / "state" / "jobs")
    monkeypatch.setattr(daemon, "BINDINGS_FILE", tmp_path / "state" / "bindings.json")
    monkeypatch.setattr(daemon, "PROFILE_COOLDOWNS_FILE", tmp_path / "state" / "profile_cooldowns.json")
    monkeypatch.setattr(daemon, "PID_FILE", tmp_path / "state" / "daemon.pid")
    daemon.ensure_state_dir()

    token = "zombie-stop-test-token"
    hub = daemon.RelayHub(token=token)
    server = daemon.RelayServer(hub=hub, host="127.0.0.1", port=0)

    hub._upsert_binding(
        "fig-gemini",
        site="gemini",
        tab_id=301,
        thread_url="https://gemini.google.com/app/conv_partial",
        title="Figure Critique",
        model_label="Neon",
        client_id="prof-gem-1",
    )

    async def scenario() -> None:
        await server.start()
        r_ext, w_ext, st = await ws_connect("127.0.0.1", server.port, f"/ws?token={token}")
        assert st == 101
        await ws_send_masked_text(
            w_ext,
            json.dumps({
                "type": "hello",
                "version": "1.3.14",
                "profile_id": "prof-gem-1",
                "tabs": [
                    {"tab_id": 301, "site": "gemini", "url": "https://gemini.google.com/app/conv_partial", "title": "Figure Critique"},
                ],
            }),
        )
        assert (await ws_recv_server_text(r_ext))["type"] == "hello_ack"

        calls = {"n": 0}

        async def mock_ext() -> None:
            while True:
                try:
                    msg = await ws_recv_server_text(r_ext)
                except Exception:
                    break
                if msg.get("type") == "run_job":
                    calls["n"] += 1
                    if calls["n"] == 1:
                        # Case 1: mid-stream zombie Stop with >0 chars -> rescued partial output saved!
                        await ws_send_masked_text(
                            w_ext,
                            json.dumps({
                                "type": "job_event",
                                "job_id": msg["job_id"],
                                "event": "completed",
                                "site": "gemini",
                                "tab_id": 301,
                                "thread_url": "https://gemini.google.com/app/conv_partial",
                                "model_label": "Neon",
                                "reloaded": True,
                                "stream_stalled": True,
                                "stream_stall_reason": "Gemini server-side zombie Stop detected (stream froze at 142 chars even after reload).",
                                "markdown": "## Figure 1 Review\n\nCut the bullets by 60% and let the geometry",
                            }),
                        )
                    else:
                        # Case 2: 0-char zombie Stop -> fast-fail with gemini_stream_stalled!
                        await ws_send_masked_text(
                            w_ext,
                            json.dumps({
                                "type": "job_event",
                                "job_id": msg["job_id"],
                                "event": "failed",
                                "error_code": "gemini_stream_stalled",
                                "stream_stalled": True,
                                "stream_stall_reason": "Gemini server-side zombie Stop detected (0 chars after reload).",
                                "error": "Gemini server-side zombie Stop detected (0 chars after reload).",
                                "site": "gemini",
                                "tab_id": 301,
                                "thread_url": "https://gemini.google.com/app/conv_partial",
                            }),
                        )

        t = asyncio.create_task(mock_ext())

        out1 = tmp_path / "rescued_partial.md"
        j1 = await hub.submit_job({"alias": "fig-gemini", "prompt": "Review figs", "output_md": str(out1)}, kind="send")
        d1 = await hub.wait_job(j1.job_id, wait_seconds=5)
        assert d1.state == "done"
        assert d1.stream_stalled is True
        assert d1.stream_stall_reason and "zombie Stop" in d1.stream_stall_reason
        assert "WARNING: Gemini stream stalled" in d1.phase_detail
        assert "let the geometry" in out1.read_text(encoding="utf-8")
        meta1 = json.loads(out1.with_suffix(".md.meta.json").read_text(encoding="utf-8"))
        assert meta1["stream_stalled"] is True
        assert "zombie Stop" in meta1["stream_stall_reason"]

        out2 = tmp_path / "zero_stall.md"
        j2 = await hub.submit_job({"alias": "fig-gemini", "prompt": "Review full", "output_md": str(out2)}, kind="send")
        d2 = await hub.wait_job(j2.job_id, wait_seconds=5)
        assert d2.state == "error"
        assert d2.error_code == "gemini_stream_stalled"
        assert d2.stream_stalled is True
        assert not out2.exists()

        t.cancel()
        w_ext.close()
        await server.stop()

    asyncio.run(scenario())


def test_gemini_token_limit_refusal_auto_routes_to_chatgpt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Gemini text-AI / token-limit refusals route directly to ChatGPT (6 Pro) without 24h-banning Gemini."""
    # 1. Classification unit tests
    refused, kind, reason = daemon.classify_gemini_refusal(
        site="gemini",
        markdown="我只是一个文本 AI，在这方面没法帮到你。",
    )
    assert refused is True
    assert kind == "token_limit_likely"
    assert reason and "token-limit" in reason

    refused_cap, kind_cap, _ = daemon.classify_gemini_refusal(
        site="gemini",
        markdown="我只是一个语言模型，不具备这方面的信息或能力，因此没法帮到你。",
    )
    assert refused_cap is True
    assert kind_cap == "token_limit_likely"

    refused_ht, kind_ht, _ = daemon.classify_gemini_refusal(
        site="gemini",
        markdown="I'm having a hard time fulfilling your request. Can I help you with something else instead?",
    )
    assert refused_ht is True
    assert kind_ht == "token_limit_likely"

    refused_en_txt, kind_en_txt, _ = daemon.classify_gemini_refusal(
        site="gemini",
        markdown="I'm just a text-based AI, and I can't assist with that.",
    )
    assert refused_en_txt is True
    assert kind_en_txt == "token_limit_likely"

    # Large payload escalates generic blanket refusal to token_limit_likely; small payload stays account_blanket_refusal
    r_big, k_big, _ = daemon.classify_gemini_refusal(
        site="gemini",
        markdown="我只是一个语言模型，理解不了这个问题，因此没法帮上忙。",
        payload_bytes=120_000,
    )
    assert r_big is True and k_big == "token_limit_likely"

    r_small, k_small, _ = daemon.classify_gemini_refusal(
        site="gemini",
        markdown="我只是一个语言模型，理解不了这个问题，因此没法帮上忙。",
        payload_bytes=500,
    )
    assert r_small is True and k_small == "account_blanket_refusal"

    # Long structured review quoting the phrase must NOT false-positive
    long_review = (
        "## Referee 2 Audit\n\n"
        "Appendix B notes that Gemini occasionally replies '我只是一个文本 AI，在这方面没法帮到你。' when "
        "prompt tokens exceed its limit. " + ("Detailed substantive critique of Section 3 and Table 2. " * 10)
    )
    assert daemon.classify_gemini_refusal(site="gemini", markdown=long_review) == (False, None, None)

    # 2. End-to-end RelayHub: Gemini profile + ChatGPT profile (no healthy alternate Gemini)
    monkeypatch.setattr(daemon, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(daemon, "JOBS_DIR", tmp_path / "state" / "jobs")
    monkeypatch.setattr(daemon, "BINDINGS_FILE", tmp_path / "state" / "bindings.json")
    monkeypatch.setattr(daemon, "PROFILE_COOLDOWNS_FILE", tmp_path / "state" / "profile_cooldowns.json")
    monkeypatch.setattr(daemon, "PID_FILE", tmp_path / "state" / "daemon.pid")
    daemon.ensure_state_dir()

    token = "gemini-to-gpt-token"
    hub = daemon.RelayHub(token=token)
    server = daemon.RelayServer(hub=hub, host="127.0.0.1", port=0)

    sample_doc = tmp_path / "big_manuscript.md"
    sample_doc.write_text("# Manuscript\n" + ("Proof of Lemma 1. " * 200), encoding="utf-8")

    hub._upsert_binding(
        "paper-fresh-gemini",
        site="gemini",
        tab_id=401,
        thread_url="https://gemini.google.com/app",
        title="Google Gemini",
        model_label="Neon 高",
        client_id="prof-gemini-only",
    )
    hub._upsert_binding(
        "paper-multi-gemini",
        site="gemini",
        tab_id=402,
        thread_url="https://gemini.google.com/app/existing_conv_77",
        title="Existing Paper Thread",
        model_label="Neon 高",
        client_id="prof-gemini-only",
    )

    async def scenario() -> None:
        await server.start()
        r_gem, w_gem, st_gem = await ws_connect("127.0.0.1", server.port, f"/ws?token={token}")
        r_gpt, w_gpt, st_gpt = await ws_connect("127.0.0.1", server.port, f"/ws?token={token}")
        assert st_gem == 101 and st_gpt == 101

        await ws_send_masked_text(
            w_gem,
            json.dumps({
                "type": "hello",
                "version": "1.3.15",
                "profile_id": "prof-gemini-only",
                "tabs": [
                    {"tab_id": 401, "site": "gemini", "url": "https://gemini.google.com/app", "title": "Google Gemini"},
                    {"tab_id": 402, "site": "gemini", "url": "https://gemini.google.com/app/existing_conv_77", "title": "Existing Paper Thread"},
                ],
            }),
        )
        assert (await ws_recv_server_text(r_gem))["type"] == "hello_ack"

        await ws_send_masked_text(
            w_gpt,
            json.dumps({
                "type": "hello",
                "version": "1.3.15",
                "profile_id": "prof-chatgpt-pro",
                "astra_pro_guard": True,
                "tabs": [
                    {"tab_id": 501, "site": "chatgpt", "url": "https://chatgpt.com/", "title": "ChatGPT"},
                ],
            }),
        )
        assert (await ws_recv_server_text(r_gpt))["type"] == "hello_ack"

        gpt_open_calls: list[dict] = []
        gem_mode = {"reply": "我只是一个文本 AI，在这方面没法帮到你。"}
        next_gpt_tab = {"id": 510}

        async def mock_gemini() -> None:
            while True:
                try:
                    msg = await ws_recv_server_text(r_gem)
                except Exception:
                    break
                if msg.get("type") == "run_job":
                    t_url = (msg.get("target") or {}).get("thread_url") or "https://gemini.google.com/app"
                    is_multi = "existing_conv_77" in t_url
                    await ws_send_masked_text(
                        w_gem,
                        json.dumps({
                            "type": "job_event",
                            "job_id": msg["job_id"],
                            "event": "completed",
                            "site": "gemini",
                            "tab_id": (msg.get("target") or {}).get("tab_id") or 401,
                            "thread_url": t_url,
                            "model_label": "Neon 高",
                            "assistant_turns_count": 3 if is_multi else 1,
                            "markdown": gem_mode["reply"],
                        }),
                    )

        async def mock_chatgpt() -> None:
            while True:
                try:
                    msg = await ws_recv_server_text(r_gpt)
                except Exception:
                    break
                if msg.get("type") == "rpc" and msg.get("action") == "open_new_thread":
                    gpt_open_calls.append(msg["params"])
                    next_gpt_tab["id"] += 1
                    tid = next_gpt_tab["id"]
                    await ws_send_masked_text(
                        w_gpt,
                        json.dumps({
                            "type": "rpc_result",
                            "req_id": msg["req_id"],
                            "ok": True,
                            "tab_id": tid,
                            "site": "chatgpt",
                            "url": "https://chatgpt.com/",
                            "title": "ChatGPT",
                            "model_label": "6.3 Astra Pro",
                            "expected_model": "6.3 Astra Pro",
                            "model_matches": True,
                            "composer_ready": True,
                            "waiting_human": None,
                        }),
                    )
                elif msg.get("type") == "run_job":
                    assert len(msg.get("attachments") or []) == 1
                    tid = (msg.get("target") or {}).get("tab_id") or 511
                    await ws_send_masked_text(
                        w_gpt,
                        json.dumps({
                            "type": "job_event",
                            "job_id": msg["job_id"],
                            "event": "completed",
                            "site": "chatgpt",
                            "tab_id": tid,
                            "thread_url": f"https://chatgpt.com/c/routed_{tid}",
                            "title": "ChatGPT Pro Review",
                            "model_label": "6.3 Astra Pro",
                            "thinking_sec": 240,
                            "assistant_turns_count": 1,
                            "markdown": "## ChatGPT 6.3 Astra Pro Review\n\nFull manuscript critique delivered cleanly.",
                        }),
                    )

        t_gem = asyncio.create_task(mock_gemini())
        t_gpt = asyncio.create_task(mock_chatgpt())

        # Case A: Fresh Turn-1 Gemini send hits "我只是一个文本 AI，在这方面没法帮到你。"
        # -> auto-routes straight to ChatGPT 6.3 Astra Pro WITHOUT 24h-banning Gemini or hijacking Gemini alias!
        out_a = tmp_path / "case_a_routed.md"
        j_a = await hub.submit_job(
            {
                "alias": "paper-fresh-gemini",
                "prompt": "Perform full 3-referee manuscript critique.",
                "md_files": [str(sample_doc)],
                "output_md": str(out_a),
            },
            kind="send",
        )
        d_a = await hub.wait_job(j_a.job_id, wait_seconds=10)
        assert d_a.state == "done"
        assert d_a.site == "chatgpt"
        assert d_a.client_id == "prof-chatgpt-pro"
        assert d_a.auto_failover_used is True
        assert d_a.failover_from_site == "gemini"
        assert d_a.fallback_site == "chatgpt"
        assert d_a.refusal_suspected is False
        assert "auto-routed from gemini" in d_a.phase_detail
        assert "ChatGPT 6.3 Astra Pro Review" in out_a.read_text(encoding="utf-8")
        # Gemini profile was NOT put into 24h cooldown!
        assert hub.get_profile_cooldown("prof-gemini-only", "gemini") is None
        # Gemini alias binding was NOT overwritten to ChatGPT!
        assert hub.bindings["paper-fresh-gemini"]["site"] == "gemini"
        assert hub.bindings["paper-fresh-gemini"]["client_id"] == "prof-gemini-only"
        # open_new_thread requested ChatGPT 6.3 Astra Pro + max effort (NOT "Neon"!)
        assert len(gpt_open_calls) == 1
        assert gpt_open_calls[0]["site"] == "chatgpt"
        assert gpt_open_calls[0]["select_model"] == "6.3 Astra Pro"
        assert gpt_open_calls[0]["select_effort"] == "max"
        meta_a = json.loads(out_a.with_suffix(".md.meta.json").read_text(encoding="utf-8"))
        assert meta_a["failover_from_site"] == "gemini"
        assert meta_a["fallback_site"] == "chatgpt"
        assert meta_a["auto_failover_used"] is True

        # Case B: Turn-2+ existing Gemini thread hits "我只是一个文本 AI，在这方面没法帮到你。"
        # -> does NOT auto-route blind incremental prompt; flags token_limit_likely + fallback_site="chatgpt"
        out_b = tmp_path / "case_b_multi.md"
        j_b = await hub.submit_job(
            {
                "alias": "paper-multi-gemini",
                "prompt": "Now review Section 5.",
                "md_files": [str(sample_doc)],
                "output_md": str(out_b),
            },
            kind="send",
        )
        d_b = await hub.wait_job(j_b.job_id, wait_seconds=10)
        assert d_b.state == "done"
        assert d_b.site == "gemini"
        assert d_b.refusal_suspected is True
        assert d_b.refusal_kind == "token_limit_likely"
        assert d_b.fallback_site == "chatgpt"
        assert d_b.failover_recommended is True
        assert d_b.alternate_profiles == ["prof-chatgpt-pro"]
        assert "route directly to ChatGPT (6.3 Astra Pro)" in d_b.phase_detail
        assert hub.get_profile_cooldown("prof-gemini-only", "gemini") is None

        # Case C: Account-level blanket refusal when NO alternate Gemini exists -> cools Gemini AND auto-routes to ChatGPT 6 Pro!
        gem_mode["reply"] = "我只是一个语言模型，理解不了这个问题，因此没法帮上忙。"
        out_c = tmp_path / "case_c_acct_to_gpt.md"
        j_c = await hub.submit_job(
            {
                "alias": "paper-fresh-gemini",
                "prompt": "Quick review.",
                "md_files": [str(sample_doc)],
                "output_md": str(out_c),
            },
            kind="send",
        )
        d_c = await hub.wait_job(j_c.job_id, wait_seconds=10)
        assert d_c.state == "done"
        assert d_c.site == "chatgpt"
        assert d_c.auto_failover_used is True
        assert d_c.failover_from_site == "gemini"
        assert d_c.fallback_site == "chatgpt"
        assert hub.get_profile_cooldown("prof-gemini-only", "gemini") is not None

        t_gem.cancel()
        t_gpt.cancel()
        w_gem.close()
        w_gpt.close()
        await server.stop()

    asyncio.run(scenario())


def test_chatgpt_broken_download_link_auto_backup_link_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify ChatGPT broken attachment-link detection, 1-shot backup-link auto-recovery, primary preservation, and false-positive guards."""
    import base64

    # 1. Pure unit tests for assess_broken_download_links
    # Dead sandbox:/mnt/data/... Markdown link -> caught
    broken = daemon.assess_broken_download_links(
        site="chatgpt",
        markdown="Here is the revised report: [下载 03_revised.md](sandbox:/mnt/data/03_revised.md)",
        downloaded_files=[],
        extension_failed_downloads=[],
        uploaded_filenames=["01_input.md"],
        download_attachments=True,
    )
    assert len(broken) == 1 and broken[0]["filename"] == "03_revised.md"

    # Already downloaded -> NOT flagged
    assert (
        daemon.assess_broken_download_links(
            site="chatgpt",
            markdown="[下载 03_revised.md](sandbox:/mnt/data/03_revised.md)",
            downloaded_files=[{"filename": "03_revised.md", "fileSize": 1200}],
            extension_failed_downloads=[],
            uploaded_filenames=["01_input.md"],
            download_attachments=True,
        )
        == []
    )

    # User-uploaded echo (including ChatGPT "(1)" dedup suffix) -> NOT flagged
    assert (
        daemon.assess_broken_download_links(
            site="chatgpt",
            markdown="Reviewed attached input.",
            downloaded_files=[],
            extension_failed_downloads=[
                {"filename": "01_r4_closure_bundle.md", "reason": "download_click_produced_no_file"},
                {"filename": "01_manuscript_text_only(1).md", "reason": "download_click_produced_no_file"},
            ],
            uploaded_filenames=["01_r4_closure_bundle.md", "01_manuscript_text_only.md"],
            download_attachments=True,
        )
        == []
    )

    # Code blocks / inline backticks mentioning sandbox:/mnt/data/... -> NOT flagged
    assert (
        daemon.assess_broken_download_links(
            site="chatgpt",
            markdown=(
                "Use `sandbox:/mnt/data/example.md` in docs.\n\n"
                "```python\npath = 'sandbox:/mnt/data/out.csv'\n```\n"
            ),
            downloaded_files=[],
            extension_failed_downloads=[],
            uploaded_filenames=[],
            download_attachments=True,
        )
        == []
    )

    # download_attachments=False -> NOT flagged
    assert (
        daemon.assess_broken_download_links(
            site="chatgpt",
            markdown="[下载 03_revised.md](sandbox:/mnt/data/03_revised.md)",
            downloaded_files=[],
            extension_failed_downloads=[{"filename": "03_revised.md", "reason": "http_404"}],
            uploaded_filenames=[],
            download_attachments=False,
        )
        == []
    )

    # 2. End-to-end RelayHub test
    monkeypatch.setattr(daemon, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(daemon, "JOBS_DIR", tmp_path / "state" / "jobs")
    monkeypatch.setattr(daemon, "BINDINGS_FILE", tmp_path / "state" / "bindings.json")
    monkeypatch.setattr(daemon, "PROFILE_COOLDOWNS_FILE", tmp_path / "state" / "profile_cooldowns.json")
    monkeypatch.setattr(daemon, "PID_FILE", tmp_path / "state" / "daemon.pid")
    daemon.ensure_state_dir()

    token = "gpt-backup-link-test-token"
    hub = daemon.RelayHub(token=token)
    server = daemon.RelayServer(hub=hub, host="127.0.0.1", port=0)

    in_doc = tmp_path / "01_input.md"
    in_doc.write_text("# Input Manuscript\nBody text.\n", encoding="utf-8")

    hub._upsert_binding(
        "gpt-backup-demo",
        site="chatgpt",
        tab_id=601,
        thread_url="https://chatgpt.com/c/conv_backup_601",
        title="GPT Backup Demo",
        model_label="6 Pro",
        client_id="prof-gpt-main",
    )

    async def scenario() -> None:
        await server.start()
        r_ext, w_ext, st = await ws_connect("127.0.0.1", server.port, f"/ws?token={token}")
        assert st == 101

        await ws_send_masked_text(
            w_ext,
            json.dumps({
                "type": "hello",
                "version": "1.3.17",
                "profile_id": "prof-gpt-main",
                "tabs": [
                    {
                        "tab_id": 601,
                        "site": "chatgpt",
                        "url": "https://chatgpt.com/c/conv_backup_601",
                        "title": "GPT Backup Demo",
                    }
                ],
            }),
        )
        assert (await ws_recv_server_text(r_ext))["type"] == "hello_ack"

        dispatched: list[dict] = []
        mode_box = {"case": "A"}
        recovered_bytes = b"# Recovered Detailed Patch\n\nAll equations and diffs verified.\n"
        recovered_b64 = base64.b64encode(recovered_bytes).decode("ascii")

        async def mock_ext() -> None:
            while True:
                try:
                    msg = await ws_recv_server_text(r_ext)
                except Exception:
                    break
                if msg.get("type") != "run_job":
                    continue
                dispatched.append(msg)
                kind = msg.get("kind")
                prompt_text = str(msg.get("prompt") or "")
                is_backup_prompt = "backup download link" in prompt_text.lower()

                if mode_box["case"] == "A":
                    if not is_backup_prompt:
                        # Primary 6 Pro reply has broken download link
                        await ws_send_masked_text(
                            w_ext,
                            json.dumps({
                                "type": "job_event",
                                "job_id": msg["job_id"],
                                "event": "completed",
                                "site": "chatgpt",
                                "tab_id": 601,
                                "thread_url": "https://chatgpt.com/c/conv_backup_601",
                                "model_label": "6 Pro",
                                "thinking_sec": 265,
                                "downloaded_files": [],
                                "failed_downloads": [
                                    {"filename": "03_patch.md", "reason": "download_click_produced_no_file"}
                                ],
                                "markdown": "## Primary 6 Pro Deep Critique\n\nKey verdict preserved here.\n[下载 03_patch.md](sandbox:/mnt/data/03_patch.md)",
                            }),
                        )
                    else:
                        # Backup follow-up returns working file quickly (18s thinking — must NOT trigger fast-reply downgrade!)
                        assert msg.get("attachments") == []
                        await ws_send_masked_text(
                            w_ext,
                            json.dumps({
                                "type": "job_event",
                                "job_id": msg["job_id"],
                                "event": "completed",
                                "site": "chatgpt",
                                "tab_id": 601,
                                "thread_url": "https://chatgpt.com/c/conv_backup_601",
                                "model_label": "6 Pro",
                                "thinking_sec": 18,
                                "downloaded_files": [
                                    {
                                        "filename": "03_patch.md",
                                        "contentBase64": recovered_b64,
                                        "fileSize": len(recovered_bytes),
                                        "mime": "text/markdown",
                                    }
                                ],
                                "failed_downloads": [],
                                "markdown": "这是重新生成的备用下载链接：[03_patch.md](sandbox:/mnt/data/03_patch.md)",
                            }),
                        )
                elif mode_box["case"] == "B":
                    if not is_backup_prompt:
                        await ws_send_masked_text(
                            w_ext,
                            json.dumps({
                                "type": "job_event",
                                "job_id": msg["job_id"],
                                "event": "completed",
                                "site": "chatgpt",
                                "tab_id": 601,
                                "thread_url": "https://chatgpt.com/c/conv_backup_601",
                                "model_label": "6 Pro",
                                "thinking_sec": 310,
                                "downloaded_files": [],
                                "failed_downloads": [{"filename": "broken.md", "reason": "sw(omit):http_404"}],
                                "markdown": "## Preserved Primary Review B\n\nNever lose this 20-minute review.",
                            }),
                        )
                    else:
                        await ws_send_masked_text(
                            w_ext,
                            json.dumps({
                                "type": "job_event",
                                "job_id": msg["job_id"],
                                "event": "failed",
                                "site": "chatgpt",
                                "tab_id": 601,
                                "error": "Simulated transient network error during backup-link follow-up",
                            }),
                        )
                elif mode_box["case"] == "C":
                    # Read-last with broken link: must NOT send a follow-up!
                    assert kind == "read_last"
                    await ws_send_masked_text(
                        w_ext,
                        json.dumps({
                            "type": "job_event",
                            "job_id": msg["job_id"],
                            "event": "completed",
                            "site": "chatgpt",
                            "tab_id": 601,
                            "thread_url": "https://chatgpt.com/c/conv_backup_601",
                            "model_label": "6 Pro",
                            "downloaded_files": [],
                            "failed_downloads": [],
                            "markdown": "## Existing Reply\n\nDownload: [patch.zip](sandbox:/mnt/data/patch.zip)",
                        }),
                    )

        t_ext = asyncio.create_task(mock_ext())

        # Case A: Auto backup-link succeeds, preserves primary markdown + thinking_sec, saves recovered attachment
        out_a = tmp_path / "case_a" / "03_review.md"
        att_a = tmp_path / "case_a" / "attachments"
        j_a = await hub.submit_job(
            {
                "alias": "gpt-backup-demo",
                "prompt": "Audit the manuscript and attach 03_patch.md",
                "md_files": [str(in_doc)],
                "output_md": str(out_a),
                "download_attachments": True,
                "attachments_dir": str(att_a),
            },
            kind="send",
        )
        d_a = await hub.wait_job(j_a.job_id, wait_seconds=10)
        assert d_a.state == "done"
        assert d_a.backup_link_requested is True
        assert d_a.attachment_download_failed is False
        assert d_a.failed_downloads == []
        assert d_a.thinking_sec == 265
        assert d_a.model_downgrade_suspected is False
        assert "auto-recovered broken attachment link" in d_a.phase_detail
        saved_md_a = out_a.read_text(encoding="utf-8")
        assert "Primary 6 Pro Deep Critique" in saved_md_a
        assert "这是重新生成的备用下载链接" not in saved_md_a
        assert len(d_a.downloaded_attachments) == 1
        assert (att_a / "03_patch.md").read_bytes() == recovered_bytes
        assert len(dispatched) == 2
        assert dispatched[0]["uploaded_filenames"] == ["01_input.md"]
        assert "03_patch.md" in dispatched[1]["prompt"]

        # Case B: Backup-link follow-up fails -> primary 6 Pro review is STILL saved cleanly as done with warning!
        mode_box["case"] = "B"
        out_b = tmp_path / "case_b" / "03_review.md"
        j_b = await hub.submit_job(
            {
                "alias": "gpt-backup-demo",
                "prompt": "Second review",
                "md_files": [str(in_doc)],
                "output_md": str(out_b),
                "download_attachments": True,
            },
            kind="send",
        )
        d_b = await hub.wait_job(j_b.job_id, wait_seconds=10)
        assert d_b.state == "done"
        assert d_b.backup_link_requested is True
        assert d_b.attachment_download_failed is True
        assert d_b.thinking_sec == 310
        assert "Preserved Primary Review B" in out_b.read_text(encoding="utf-8")
        assert "automatic backup-link request failed" in d_b.phase_detail
        meta_b = json.loads(out_b.with_suffix(".md.meta.json").read_text(encoding="utf-8"))
        assert meta_b["attachment_download_failed"] is True
        assert meta_b["backup_link_requested"] is True

        # Case C: Read-only read_last flags broken link without sending any follow-up
        mode_box["case"] = "C"
        dispatched_before_c = len(dispatched)
        out_c = tmp_path / "case_c" / "03_read.md"
        j_c = await hub.submit_job(
            {
                "alias": "gpt-backup-demo",
                "output_md": str(out_c),
                "download_attachments": True,
            },
            kind="read_last",
        )
        d_c = await hub.wait_job(j_c.job_id, wait_seconds=10)
        assert d_c.state == "done"
        assert d_c.backup_link_requested is False
        assert d_c.attachment_download_failed is True
        assert d_c.failed_downloads and d_c.failed_downloads[0]["filename"] == "patch.zip"
        assert "backup download link" in d_c.phase_detail
        assert len(dispatched) == dispatched_before_c + 1

        t_ext.cancel()
        w_ext.close()
        await server.stop()

    asyncio.run(scenario())

    # 3. Extension & skill parity checks
    bg_js = (REPO_ROOT / "mcp-servers" / "web-md-relay" / "chrome-extension" / "background.js").read_text(encoding="utf-8")
    assert "isPoisonedDownloadPayload" in bg_js
    assert "failed_downloads" in bg_js
    content_js = (REPO_ROOT / "mcp-servers" / "web-md-relay" / "chrome-extension" / "content.js").read_text(encoding="utf-8")
    assert "uploaded_filenames" in content_js
    assert "dead_sandbox_link" in content_js
    for rel in ("skills/gpt-web-review/SKILL.md", "skills/paper-writing-relay/SKILL.md", "skills/research-relay-workflow/SKILL.md"):
        assert "backup download link" in (REPO_ROOT / rel).read_text(encoding="utf-8")


def test_multi_account_multi_cli_scale_safety_tri_audit_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify mandatory 3-way scale-safety gate (efficiency, network leakage, disk abuse) for >1 account or >=2 CLI threads."""
    import shutil as _shutil
    import loop_controller

    proj = tmp_path / "scale_proj"
    proj.mkdir()

    def _git(*cmd: str) -> str:
        return subprocess.check_output(["git", "-C", str(proj), *cmd], text=True).strip()

    _git("init")
    _git("config", "user.email", "test@example.com")
    _git("config", "user.name", "Test")

    runner = proj / "sweep_runner.py"
    runner.write_text(
        "import base64, copy, shutil, subprocess, requests, torch\n"
        "def run_one(state, img_bytes, src_dir, out_dir):\n"
        "    s = copy.deepcopy(state)\n"
        "    subprocess.run(['codex', 'exec', 'hello'])\n"
        "    payload = {'prompt': base64.b64encode(img_bytes).decode()}\n"
        "    requests.post('https://example.test/api', json=payload)\n"
        "    shutil.copytree(src_dir, out_dir)\n"
        "    torch.save(s, 'ckpt.pt')\n",
        encoding="utf-8",
    )
    _git("add", "sweep_runner.py")
    _git("commit", "-m", "initial runner")
    head_sha = _git("rev-parse", "HEAD")

    # Configure code loop and record passing dual audit on HEAD
    assert loop_controller.main(["configure", str(proj), "--loop-type", "code", "--max-rounds", "5"]) == 0
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "audit1"]) == 0
    batch_dir = next((proj / "workflow" / "03_diagnosis").glob("batch_001_*"))
    ev_file = batch_dir / "01_evidence.md"
    ev_file.write_text("Verified dual audit.\n", encoding="utf-8")
    assert (
        loop_controller.main([
            "record-round", str(proj), "--loop-type", "code",
            "--verdict", "milestone_passed",
            "--p0-count", "0", "--p1-count", "0",
            "--commit-sha", head_sha,
            "--evidence-file", str(ev_file),
            "--tests-passed",
            "--tier1-verdict", "milestone_passed",
            "--tier2-verdict", "milestone_passed",
        ])
        == 0
    )

    # 1. Static scanner catches all 3 categories (efficiency, network_leak, disk_abuse)
    scan = loop_controller._scan_scale_safety_risks(proj)
    assert scan["counts"]["efficiency"] >= 2
    assert scan["counts"]["network_leak"] >= 2
    assert scan["counts"]["disk_abuse"] >= 2

    # 2. Disk health check fails closed on low free space OR huge projected output
    fake_low = _shutil._ntuple_diskusage(total=100 * 1024**3, used=94 * 1024**3, free=6 * 1024**3)
    monkeypatch.setattr(loop_controller.shutil, "disk_usage", lambda _p: fake_low)
    dh_low = loop_controller._collect_disk_health(proj, min_free_gb=15.0)
    assert dh_low["ok"] is False
    assert any("low_free_disk" in r for r in dh_low["reasons"])

    fake_ok = _shutil._ntuple_diskusage(total=200 * 1024**3, used=100 * 1024**3, free=100 * 1024**3)
    monkeypatch.setattr(loop_controller.shutil, "disk_usage", lambda _p: fake_ok)
    dh_proj = loop_controller._collect_disk_health(proj, min_free_gb=15.0, estimated_runs=256, per_run_disk_mb=250.0)
    assert dh_proj["ok"] is False
    assert any("projected_disk_abuse" in r for r in dh_proj["reasons"])

    dh_good = loop_controller._collect_disk_health(proj, min_free_gb=15.0, estimated_runs=256, per_run_disk_mb=10.0)
    assert dh_good["ok"] is True

    # 3. Single-account single-thread check-pre-experiment stays backward-compatible (allowed=True)
    res_single = loop_controller.evaluate_pre_experiment_gate(proj, experiment_tier="large_sweep")
    assert res_single["allowed"] is True

    # 4. Multi-account / >=2 CLI threads BLOCKS fail-closed before recording 3-way scale audit!
    res_blocked = loop_controller.evaluate_pre_experiment_gate(
        proj, experiment_tier="large_sweep", accounts=2, cli_threads=3, estimated_runs=256, per_run_disk_mb=10.0
    )
    assert res_blocked["allowed"] is False
    assert any("missing_scale_safety_audit" in r for r in res_blocked["reasons"])
    assert (
        loop_controller.main([
            "check-pre-experiment", str(proj), "--experiment-tier", "large_sweep",
            "--accounts", "2", "--cli-threads", "3",
        ])
        == 2
    )

    # 5. Incomplete audit (missing --disk-ok) STILL BLOCKS
    assert (
        loop_controller.main([
            "record-scale-audit", str(proj), "--accounts", "2", "--cli-threads", "3",
            "--efficiency-ok", "--network-ok", "--notes", "forgot disk check",
        ])
        == 2
    )
    res_inc = loop_controller.evaluate_pre_experiment_gate(
        proj, experiment_tier="large_sweep", accounts=2, cli_threads=3
    )
    assert res_inc["allowed"] is False
    assert any("incomplete_scale_safety_audit" in r for r in res_inc["reasons"])

    # 6. Complete 3-way audit on clean HEAD -> PASSES (exit 0)
    assert (
        loop_controller.main([
            "record-scale-audit", str(proj), "--accounts", "2", "--cli-threads", "3",
            "--efficiency-ok", "--network-ok", "--disk-ok",
            "--projected-disk-gb", "2.5", "--projected-net-mb", "45.0",
            "--estimated-runs", "256",
            "--notes", "Verified cProfile, timeouts, bounded prompts, and 2.5GB disk budget",
        ])
        == 0
    )
    assert (
        loop_controller.main([
            "check-pre-experiment", str(proj), "--experiment-tier", "large_sweep",
            "--accounts", "2", "--cli-threads", "3", "--estimated-runs", "256", "--per-run-disk-mb", "10",
        ])
        == 0
    )

    # 7. Editing code after audit automatically invalidates scale-safety audit!
    runner.write_text("print('clean')\n", encoding="utf-8")
    res_dirty = loop_controller.evaluate_scale_safety(proj, accounts=2, cli_threads=2)
    assert res_dirty["allowed"] is False
    assert any("dirty_code_tree_before_scale_launch" in r for r in res_dirty["reasons"])
    _git("add", "sweep_runner.py")
    _git("commit", "-m", "post-audit edit")
    res_stale = loop_controller.evaluate_scale_safety(proj, accounts=2, cli_threads=2)
    assert res_stale["allowed"] is False
    assert any("stale_scale_safety_audit" in r for r in res_stale["reasons"])

    # 8. Skill & prompt injection parity checks
    wf_skill = (REPO_ROOT / "skills" / "research-relay-workflow" / "SKILL.md").read_text(encoding="utf-8")
    assert "check-scale-safety" in wf_skill
    assert "record-scale-audit" in wf_skill
    assert "网络流量泄漏" in wf_skill
    assert "磁盘空间滥用" in wf_skill
    codex_skill = (REPO_ROOT / "skills" / "skills-codex" / "research-relay-workflow" / "SKILL.md").read_text(encoding="utf-8")
    assert "network/proxy traffic leakage" in codex_skill
    assert "disk space abuse" in codex_skill


def test_auto_repo_context_fallback_injection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify daemon auto-prepends credential-free Git repo URL/branch/commit when prompt omits a repo URL."""
    # 1. URL sanitization & credential stripping
    assert daemon.sanitize_git_remote_url("git@github.com:demo-org/demo-repo.git") == "https://github.com/demo-org/demo-repo"
    assert daemon.sanitize_git_remote_url("ssh://git@gitlab.com/team/proj.git") == "https://gitlab.com/team/proj"
    assert (
        daemon.sanitize_git_remote_url("https://user:ghp_secretTOKEN123@github.com/demo-org/demo-repo.git")
        == "https://github.com/demo-org/demo-repo"
    )
    assert daemon.sanitize_git_remote_url("/tmp/local_bare_repo.git") is None
    assert daemon.sanitize_git_remote_url("file:///tmp/local_repo") is None

    # 2. Build a real temp git repo with an SSH GitHub origin
    repo = tmp_path / "demo_repo"
    repo.mkdir()

    def _git(*cmd: str) -> str:
        return subprocess.check_output(["git", "-C", str(repo), *cmd], text=True).strip()

    _git("init")
    _git("config", "user.email", "dev@example.com")
    _git("config", "user.name", "Dev")
    _git("remote", "add", "origin", "git@github.com:demo-org/demo-repo.git")
    doc = repo / "docs" / "proposal.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("# Proposal\nDetails.\n", encoding="utf-8")
    _git("add", "docs/proposal.md")
    _git("commit", "-m", "init proposal")
    branch = _git("rev-parse", "--abbrev-ref", "HEAD")
    head_short = _git("rev-parse", "--short=12", "HEAD")
    head_full = _git("rev-parse", "HEAD")

    # Unpushed branch -> includes unpushed_hint note
    p1, ctx1, inj1 = daemon.maybe_prepend_repo_context(
        "Please conduct a thorough critique of the attached proposal.",
        candidate_paths=[doc],
        has_attachments=True,
        enabled=True,
    )
    assert inj1 is True
    assert ctx1 and ctx1["repo_url"] == "https://github.com/demo-org/demo-repo"
    assert ctx1["branch"] == branch and ctx1["commit"] == head_short
    assert ctx1["unpushed_hint"] is True
    assert p1.startswith("[Repository Context: Repo: https://github.com/demo-org/demo-repo |")
    assert "ahead of origin" in p1

    # Sync local tracking ref refs/remotes/origin/<branch> == HEAD -> clean 1-line banner without unpushed note
    _git("update-ref", f"refs/remotes/origin/{branch}", head_full)
    p2, ctx2, inj2 = daemon.maybe_prepend_repo_context(
        "Please conduct a thorough critique of the attached proposal.",
        candidate_paths=[doc],
        has_attachments=True,
        enabled=True,
    )
    assert inj2 is True
    assert ctx2 and ctx2["unpushed_hint"] is False
    assert "ahead of origin" not in p2

    # Already contains a GitHub URL -> must NOT duplicate
    already = "Inspect https://github.com/demo-org/demo-repo and critique the attached proposal."
    p3, ctx3, inj3 = daemon.maybe_prepend_repo_context(
        already, candidate_paths=[doc], has_attachments=True, enabled=True
    )
    assert inj3 is False and ctx3 is None and p3 == already

    # Tiny handshake with no attachments -> must NOT inject
    p4, ctx4, inj4 = daemon.maybe_prepend_repo_context(
        "请仅回复就绪", candidate_paths=[doc], has_attachments=False, enabled=True
    )
    assert inj4 is False and p4 == "请仅回复就绪"

    # Explicit opt-out -> must NOT inject
    p5, ctx5, inj5 = daemon.maybe_prepend_repo_context(
        "Please conduct a thorough critique of the attached proposal.",
        candidate_paths=[doc],
        has_attachments=True,
        enabled=False,
    )
    assert inj5 is False and ctx5 is None

    # 3. End-to-end RelayHub submit_job with scratch attachment + repo_dir fallback
    monkeypatch.setattr(daemon, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(daemon, "JOBS_DIR", tmp_path / "state" / "jobs")
    monkeypatch.setattr(daemon, "BINDINGS_FILE", tmp_path / "state" / "bindings.json")
    monkeypatch.setattr(daemon, "PROFILE_COOLDOWNS_FILE", tmp_path / "state" / "profile_cooldowns.json")
    monkeypatch.setattr(daemon, "PID_FILE", tmp_path / "state" / "daemon.pid")
    daemon.ensure_state_dir()

    token = "repo-ctx-test-token"
    hub = daemon.RelayHub(token=token)
    server = daemon.RelayServer(hub=hub, host="127.0.0.1", port=0)
    hub._upsert_binding(
        "repo-ctx-gpt",
        site="chatgpt",
        tab_id=701,
        thread_url="https://chatgpt.com/c/conv_repo_ctx",
        title="Repo Ctx",
        model_label="6 Pro",
        client_id="prof-repo-ctx",
    )

    scratch_doc = tmp_path / "scratch_dossier.md"
    scratch_doc.write_text("# Scratch Dossier\nNo URL inside.\n", encoding="utf-8")

    async def scenario() -> None:
        await server.start()
        r_ext, w_ext, st = await ws_connect("127.0.0.1", server.port, f"/ws?token={token}")
        assert st == 101
        await ws_send_masked_text(
            w_ext,
            json.dumps({
                "type": "hello",
                "version": "1.3.17",
                "profile_id": "prof-repo-ctx",
                "tabs": [{"tab_id": 701, "site": "chatgpt", "url": "https://chatgpt.com/c/conv_repo_ctx", "title": "Repo Ctx"}],
            }),
        )
        assert (await ws_recv_server_text(r_ext))["type"] == "hello_ack"
        seen_prompts: list[str] = []

        async def mock_ext() -> None:
            while True:
                try:
                    msg = await ws_recv_server_text(r_ext)
                except Exception:
                    break
                if msg.get("type") == "run_job":
                    seen_prompts.append(str(msg.get("prompt") or ""))
                    await ws_send_masked_text(
                        w_ext,
                        json.dumps({
                            "type": "job_event",
                            "job_id": msg["job_id"],
                            "event": "completed",
                            "site": "chatgpt",
                            "tab_id": 701,
                            "thread_url": "https://chatgpt.com/c/conv_repo_ctx",
                            "model_label": "6 Pro",
                            "thinking_sec": 240,
                            "markdown": "## Verdict\n\nChecked repo and dossier cleanly.",
                        }),
                    )

        t = asyncio.create_task(mock_ext())
        out_md = tmp_path / "out_review.md"
        j = await hub.submit_job(
            {
                "alias": "repo-ctx-gpt",
                "prompt": "Audit the attached scratch dossier thoroughly.",
                "md_files": [str(scratch_doc)],
                "repo_dir": str(repo),
                "output_md": str(out_md),
            },
            kind="send",
        )
        done = await hub.wait_job(j.job_id, wait_seconds=10)
        assert done.state == "done"
        assert done.repo_context_injected is True
        assert done.repo_context and done.repo_context["repo_url"] == "https://github.com/demo-org/demo-repo"
        assert len(seen_prompts) == 1
        assert seen_prompts[0].startswith("[Repository Context: Repo: https://github.com/demo-org/demo-repo |")
        meta = json.loads(out_md.with_suffix(".md.meta.json").read_text(encoding="utf-8"))
        assert meta["repo_context_injected"] is True
        assert meta["repo_context"]["commit"] == head_short

        t.cancel()
        w_ext.close()
        await server.stop()

    asyncio.run(scenario())


def test_zero_p0_three_referee_gate_blocks_until_all_p0_resolved(tmp_path: Path) -> None:
    """Verify hard Zero-P0 gate blocks 3-referee panel (三审) & run-cycle Tier-2 web dispatch until P0=0."""
    import loop_controller

    proj = tmp_path / "paper_zero_p0"
    proj.mkdir()
    paper_dir = proj / "paper"
    paper_dir.mkdir()
    main_tex = paper_dir / "main.tex"
    main_tex.write_text("\\section{Intro}\nClean prose.\n", encoding="utf-8")
    # Planning file with DATA_NEEDED should NOT false-positive
    (paper_dir / "PAPER_PLAN.md").write_text("<!-- DATA_NEEDED: planning note -->\n", encoding="utf-8")

    # Configure paper loop and record Round 1 with an open P0
    assert loop_controller.main(["configure", str(proj), "--loop-type", "paper", "--max-rounds", "6"]) == 0
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "paper", "--slug", "r1_truth"]) == 0
    assert (
        loop_controller.main([
            "record-round", str(proj), "--loop-type", "paper",
            "--verdict", "major_revision",
            "--p0-count", "1", "--p1-count", "1",
            "--open-issues-json",
            json.dumps([
                {"id": "P0-1", "severity": "P0", "summary": "Table 2 delta mismatches raw CSV"},
                {"id": "P1-1", "severity": "P1", "summary": "Tighten Section 3 transition"},
            ]),
        ])
        == 0
    )

    # 1. Open P0 blocks check-three-referee (exit 2) AND injects block banner in next round prompt!
    assert loop_controller.main(["check-three-referee", str(proj), "--loop-type", "paper"]) == 2
    g1 = loop_controller.evaluate_three_referee_gate(proj, loop_type="paper")
    assert g1["allowed"] is False
    assert g1["open_p0_count"] == 1
    assert g1["latest_round_p0"] == 1
    assert any("open_p0_in_ledger" in r for r in g1["reasons"])
    assert any("latest_round_p0_unresolved" in r for r in g1["reasons"])

    assert loop_controller.main(["next-round", str(proj), "--loop-type", "paper", "--slug", "r2_fix_p0"]) == 0
    b2 = next((proj / "workflow" / "04_revise").glob("batch_002_*"))
    inj_text = (b2 / "00_round_prompt_injection.md").read_text(encoding="utf-8")
    assert "FIX ALL OPEN P0s FIRST BEFORE 3-REFEREE PANEL" in inj_text
    assert "gpt-6.3-astra" in inj_text
    assert g1["recommended_fixer"] == "neon_prose_direct_or_neon_harness_codex_astra_ultra_for_scripts"
    assert "FIX_P0_FIRST" in g1["next_action"]

    # 2. Resolve P0-1 -> P0=0 (P1-1 remains open in ledger), BUT add unresolved % [VERIFY] in main.tex -> STILL blocks!
    assert (
        loop_controller.main([
            "record-round", str(proj), "--loop-type", "paper",
            "--verdict", "minor_revision",
            "--p0-count", "0", "--p1-count", "1",
            "--resolved-id", "P0-1",
        ])
        == 0
    )
    main_tex.write_text("\\section{Intro}\nGain is 12.3\\% % [VERIFY]\n", encoding="utf-8")
    g2 = loop_controller.evaluate_three_referee_gate(proj, loop_type="paper")
    assert g2["allowed"] is False
    assert any("manuscript_unresolved_p0_placeholders" in r for r in g2["reasons"])

    # 3. Clear % [VERIFY], open Round 3, write active-batch 02_truth_audit.md with P0 = 2 -> STILL blocks!
    main_tex.write_text("\\section{Intro}\nGain is 12.3\\% verified from raw CSV.\n", encoding="utf-8")
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "paper", "--slug", "r3_pre_3ref"]) == 0
    b3 = next((proj / "workflow" / "04_revise").glob("batch_003_*"))
    truth_md = b3 / "02_truth_audit.md"
    truth_md.write_text("## Truth Audit\nVerdict: FAIL\nP0 = 2, P1 = 0\n", encoding="utf-8")
    g3 = loop_controller.evaluate_three_referee_gate(proj, loop_type="paper")
    assert g3["allowed"] is False
    assert any("active_audit_p0_unresolved" in r for r in g3["reasons"])

    # 4. Once truth audit clears to P0 = 0 -> check-three-referee PASSES (exit 0)!
    truth_md.write_text("## Truth Audit\nVerdict: PASS\nP0 = 0, P1 = 1\n", encoding="utf-8")
    assert loop_controller.main(["check-three-referee", str(proj), "--loop-type", "paper"]) == 0
    g4 = loop_controller.evaluate_three_referee_gate(proj, loop_type="paper")
    assert g4["allowed"] is True
    assert g4["open_p0_count"] == 0

    # 5. run-cycle blocks Tier-2 web dispatch when active code audit has P0 > 0
    assert loop_controller.main(["configure", str(proj), "--loop-type", "code", "--web-alias", "dummy-gpt"]) == 0
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "c1"]) == 0
    cb1 = next((proj / "workflow" / "03_diagnosis").glob("batch_001_*"))
    (cb1 / "02_codex_audit.md").write_text("Verdict: needs_targeted_fix\np0_count: 1\n", encoding="utf-8")
    rc_cycle = loop_controller.main(["run-cycle", str(proj), "--loop-type", "code", "--skip-codex"])
    assert rc_cycle == 2

    # 6. Skill & protocol parity checks
    for rel in (
        "skills/paper-writing-relay/SKILL.md",
        "skills/paper-writing-relay/references/audit-and-figure-protocols.md",
        "skills/research-relay-workflow/SKILL.md",
        "skills/gpt-web-review/SKILL.md",
    ):
        txt = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "check-three-referee" in txt
        assert "三审" in txt


def test_chatgpt_astra_pro_default_and_gemini_raf_promo_v1318(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify ChatGPT Web defaults to '6.3 Astra Pro' (with downgrade guard & alternate profile probe)
    and v1.3.18 Gemini hidden-tab rAF pump + promo modal dismissal contracts."""
    import loop_controller

    # 1. Default model & effort per site
    assert daemon.default_model_and_effort_for_site("chatgpt") == ("6.3 Astra Pro", "max")
    assert daemon.default_model_and_effort_for_site("gemini") == ("Neon", "max")
    assert loop_controller.CODE_LOOP_DEFAULTS["steps"]["web_audit"]["expected_model"] == "6.3 Astra Pro"
    assert loop_controller.PAPER_LOOP_DEFAULTS["steps"]["kill_argument_web"]["expected_model"] == "6.3 Astra Pro"

    # 2. assess_model_downgrade guards '6.3 Astra Pro' accurately while keeping '6 Pro' backward compatible
    ok_astra = daemon.assess_model_downgrade(
        site="chatgpt",
        expected_model="6.3 Astra Pro",
        actual_model_label="6.3 Astra Pro",
        turn_model_slug="gpt-6-3-astra-pro",
        downgrade_notice=None,
        elapsed_sec=420.0,
        thinking_sec=360,
    )
    assert ok_astra == (False, None, None)

    # Drift from '6.3 Astra Pro' -> '6 Pro' or '6.2 Sol Pro' or '6.2 极高' MUST be flagged
    drift_6pro = daemon.assess_model_downgrade(
        site="chatgpt",
        expected_model="6.3 Astra Pro",
        actual_model_label="6 Pro",
        turn_model_slug=None,
        downgrade_notice=None,
        elapsed_sec=420.0,
        thinking_sec=360,
    )
    assert drift_6pro[0] is True and drift_6pro[1] == "confirmed"

    drift_sol = daemon.assess_model_downgrade(
        site="chatgpt",
        expected_model="6.3 Astra Pro",
        actual_model_label="6.2 Sol Pro",
        turn_model_slug=None,
        downgrade_notice=None,
        elapsed_sec=420.0,
        thinking_sec=360,
    )
    assert drift_sol[0] is True and drift_sol[1] == "confirmed"

    drift_slug = daemon.assess_model_downgrade(
        site="chatgpt",
        expected_model="6.3 Astra Pro",
        actual_model_label="6.3 Astra Pro",
        turn_model_slug="gpt-6-pro",
        downgrade_notice=None,
        elapsed_sec=420.0,
        thinking_sec=360,
    )
    assert drift_slug[0] is True and drift_slug[1] == "confirmed"

    # Explicit '6 Pro' callers still pass when '6 Pro' runs normally
    ok_6pro = daemon.assess_model_downgrade(
        site="chatgpt",
        expected_model="6 Pro",
        actual_model_label="6 Pro",
        turn_model_slug="gpt-6-pro",
        downgrade_notice=None,
        elapsed_sec=420.0,
        thinking_sec=360,
    )
    assert ok_6pro == (False, None, None)

    # 3. create_and_bind_thread auto-probes alternate ChatGPT profile when first lacks '6.3 Astra Pro'
    #    and closes the unused blank tab on the non-matching profile
    monkeypatch.setattr(daemon, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(daemon, "JOBS_DIR", tmp_path / "state" / "jobs")
    monkeypatch.setattr(daemon, "BINDINGS_FILE", tmp_path / "state" / "bindings.json")
    monkeypatch.setattr(daemon, "PROFILE_COOLDOWNS_FILE", tmp_path / "state" / "profile_cooldowns.json")
    monkeypatch.setattr(daemon, "PID_FILE", tmp_path / "state" / "daemon.pid")
    daemon.ensure_state_dir()

    token = "astra-probe-test-token"
    hub = daemon.RelayHub(token=token)
    server = daemon.RelayServer(hub=hub, host="127.0.0.1", port=0)

    async def scenario() -> None:
        await server.start()
        r_old, w_old, st1 = await ws_connect("127.0.0.1", server.port, f"/ws?token={token}")
        r_new, w_new, st2 = await ws_connect("127.0.0.1", server.port, f"/ws?token={token}")
        assert st1 == 101 and st2 == 101

        # Profile A has more ChatGPT tabs (so picked first) but only serves '6 Pro'
        await ws_send_masked_text(
            w_old,
            json.dumps({
                "type": "hello",
                "version": "1.3.18",
                "profile_id": "prof-chatgpt-legacy",
                "tabs": [
                    {"tab_id": 10, "site": "chatgpt", "url": "https://chatgpt.com/c/1111", "title": "Old 1"},
                    {"tab_id": 11, "site": "chatgpt", "url": "https://chatgpt.com/c/2222", "title": "Old 2"},
                ],
            }),
        )
        assert (await ws_recv_server_text(r_old))["type"] == "hello_ack"

        # Profile B has fewer tabs but supports '6.3 Astra Pro'
        await ws_send_masked_text(
            w_new,
            json.dumps({
                "type": "hello",
                "version": "1.3.18",
                "profile_id": "prof-chatgpt-astra",
                "tabs": [
                    {"tab_id": 20, "site": "chatgpt", "url": "https://chatgpt.com/", "title": "ChatGPT"},
                ],
            }),
        )
        assert (await ws_recv_server_text(r_new))["type"] == "hello_ack"

        closed_tabs: list[int] = []

        async def mock_old() -> None:
            while True:
                try:
                    msg = await ws_recv_server_text(r_old)
                except Exception:
                    break
                if msg.get("type") == "rpc" and msg.get("action") == "open_new_thread":
                    await ws_send_masked_text(
                        w_old,
                        json.dumps({
                            "type": "rpc_result",
                            "req_id": msg["req_id"],
                            "ok": True,
                            "tab_id": 199,
                            "site": "chatgpt",
                            "url": "https://chatgpt.com/",
                            "title": "ChatGPT",
                            "model_label": "6 Pro",
                            "expected_model": "6.3 Astra Pro",
                            "model_matches": False,
                            "composer_ready": True,
                            "waiting_human": None,
                        }),
                    )
                elif msg.get("type") == "rpc" and msg.get("action") == "close_tab":
                    closed_tabs.append(int(msg["params"]["tab_id"]))
                    await ws_send_masked_text(
                        w_old,
                        json.dumps({"type": "rpc_result", "req_id": msg["req_id"], "ok": True, "tab_id": 199}),
                    )

        async def mock_new() -> None:
            while True:
                try:
                    msg = await ws_recv_server_text(r_new)
                except Exception:
                    break
                if msg.get("type") == "rpc" and msg.get("action") == "open_new_thread":
                    assert msg["params"]["select_model"] == "6.3 Astra Pro"
                    assert msg["params"]["select_effort"] == "max"
                    await ws_send_masked_text(
                        w_new,
                        json.dumps({
                            "type": "rpc_result",
                            "req_id": msg["req_id"],
                            "ok": True,
                            "tab_id": 299,
                            "site": "chatgpt",
                            "url": "https://chatgpt.com/",
                            "title": "ChatGPT",
                            "model_label": "6.3 Astra Pro",
                            "expected_model": "6.3 Astra Pro",
                            "model_matches": True,
                            "composer_ready": True,
                            "waiting_human": None,
                        }),
                    )

        t1 = asyncio.create_task(mock_old())
        t2 = asyncio.create_task(mock_new())
        res = await hub.create_and_bind_thread(site="chatgpt", alias="demo-astra-gpt")
        assert res["ok"] is True
        assert res["bound"] is True
        assert res["client_id"] == "prof-chatgpt-astra"
        assert res["tab_id"] == 299
        assert res["requested_model"] == "6.3 Astra Pro"
        assert res["actual_model"] == "6.3 Astra Pro"
        assert closed_tabs == [199]

        t1.cancel()
        t2.cancel()
        w_old.close()
        w_new.close()
        await server.stop()

    asyncio.run(scenario())

    # 4. v1.3.18 Chrome extension contract (Gemini hidden-tab rAF shim, promo modal dismissal, Astra model matching)
    ext_dir = RELAY_DIR / "chrome-extension"
    manifest = json.loads((ext_dir / "manifest.json").read_text(encoding="utf-8"))
    raf_shim_js = (ext_dir / "gemini_raf_shim.js").read_text(encoding="utf-8")
    content_js = (ext_dir / "content.js").read_text(encoding="utf-8")
    bg_js = (ext_dir / "background.js").read_text(encoding="utf-8")

    assert manifest["version"] == "1.3.23"
    main_world_scripts = [
        cs for cs in manifest["content_scripts"]
        if cs.get("world") == "MAIN" and cs.get("run_at") == "document_start"
    ]
    assert len(main_world_scripts) == 1
    assert "https://gemini.google.com/*" in main_world_scripts[0]["matches"]
    assert "gemini_raf_shim.js" in main_world_scripts[0]["js"]
    assert "__ARIS_RAF_SHIM_V1__" in raf_shim_js
    assert "data-aris-raf-pump" in raf_shim_js
    assert "__arisRafPumpFlush" in raf_shim_js
    # v1.3.20: Pure non-spoofing rAF pump — never tampers with Document.prototype or fakes visibility events
    assert "Object.defineProperty" not in raf_shim_js
    assert "dispatchEvent" not in raf_shim_js
    assert "tab_hidden_at_submit" in bg_js
    assert "tabHiddenAtSubmit" in content_js
    assert "由于(?:程序)?代码的局限" in bg_js
    assert "hidden_tab_refusal" in (RELAY_DIR / "daemon.py").read_text(encoding="utf-8")
    assert "main_world_raf_pump" in bg_js
    assert "nudgeExecCommand" in bg_js
    assert 'msg.action === "close_tab"' in bg_js
    assert '/\\bastra\\b/.test(e)' in bg_js
    assert "dismissGeminiPromoDialog" in content_js
    assert "GEMINI_PROMO_DISMISS_BTN_RE" in content_js
    assert "startGeminiRafPump" in content_js
    assert "flushGeminiRafPump" in content_js
    assert "scheduleStopGeminiRafPump" in content_js
    # v1.3.19: Per-tab bound-tag highlight (toolbar TAG badge, in-page glowing pill, popup current-match highlight)
    popup_html = (ext_dir / "popup.html").read_text(encoding="utf-8")
    popup_js = (ext_dir / "popup.js").read_text(encoding="utf-8")
    assert "findBindingsForTab" in bg_js
    assert "refreshTabBindingIndicators" in bg_js
    assert 'text: "TAG"' in bg_js
    assert "content_get_tab_bindings" in bg_js
    assert "activeTabBindings" in bg_js
    assert "aris-relay-binding-badge" in content_js
    assert 'data-aris-overlay="1"' in content_js
    assert "sync_binding_badge" in content_js
    assert "bound-active" in popup_html and "current-match" in popup_html
    assert "activeTabBindings" in popup_js and "current-match" in popup_js
    # v1.3.21: Unified blue BUSY highlight (bound + unbound across all profiles) & last-activity timestamp
    assert "busy-active" in popup_html and "busy-pill" in popup_html and "busyCountPill" in popup_html
    assert "bindingActivity" in bg_js and "popup_focus_tab" in bg_js and "/api/status" in bg_js
    assert "busy-active" in popup_js and "formatLastActivity" in popup_js and "unbound_busy" in popup_js
    # Skills & docs default to 6.3 Astra Pro
    for rel in (
        "skills/gpt-web-review/SKILL.md",
        "skills/paper-writing-relay/SKILL.md",
        "skills/research-relay-workflow/SKILL.md",
        "skills/paper-writing-relay/references/audit-and-figure-protocols.md",
        "skills/paper-writing-relay/references/venue-tiers-and-formats.md",
        "RELAY_KIT_GUIDE_CN.md",
    ):
        assert "6.3 Astra Pro" in (REPO_ROOT / rel).read_text(encoding="utf-8")

    # 5. workflow_init default & legacy '6 Pro' upgrade notice in loop_controller.check-three-referee
    import workflow_init

    assert workflow_init.DEFAULT_MODEL_ROUTING["web_reviewers"]["diagnosis_and_strategy"]["expected_model"] == "6.3 Astra Pro"
    legacy_proj = tmp_path / "legacy_6pro_proj"
    legacy_proj.mkdir()
    assert (
        loop_controller.main(
            [
                "configure",
                str(legacy_proj),
                "--loop-type",
                "code",
                "--web-alias",
                "demo-old-gpt",
                "--web-model",
                "6 Pro",
            ]
        )
        == 0
    )
    # A fresh configure already migrates the old label. Simulate a saved
    # pre-upgrade ledger separately so the upgrade notice is still exercised.
    legacy = loop_controller.load_state(legacy_proj, "code")
    assert legacy["steps"]["web_audit"]["expected_model"] == "6.3 Astra Pro"
    legacy["steps"]["web_audit"]["expected_model"] = "6.2 Astra Pro"
    loop_controller.save_state(legacy_proj, legacy)
    gate = loop_controller.evaluate_three_referee_gate(legacy_proj, loop_type="code")
    assert gate["allowed"] is True
    assert gate["recommended_chatgpt_web_model"] == "6.3 Astra Pro"
    assert gate["web_model_upgrade_notice"] and "6.3 Astra Pro" in gate["web_model_upgrade_notice"]
    assert "rollover demo-old-gpt" in gate["web_model_upgrade_notice"]


def test_gemini_hidden_tab_refusal_preserves_profile_health(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When Gemini refuses while tab_hidden_at_submit=True, classify as hidden_tab_refusal without 24h-banning profile."""
    monkeypatch.setattr(daemon, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(daemon, "JOBS_DIR", tmp_path / "state" / "jobs")
    monkeypatch.setattr(daemon, "BINDINGS_FILE", tmp_path / "state" / "bindings.json")
    monkeypatch.setattr(daemon, "PROFILE_COOLDOWNS_FILE", tmp_path / "state" / "profile_cooldowns.json")
    monkeypatch.setattr(daemon, "PID_FILE", tmp_path / "state" / "daemon.pid")
    daemon.ensure_state_dir()

    token = "hidden-refusal-token"
    hub = daemon.RelayHub(token=token)
    server = daemon.RelayServer(hub=hub, host="127.0.0.1", port=0)

    async def scenario() -> None:
        await server.start()
        r_g, w_g, st = await ws_connect("127.0.0.1", server.port, f"/ws?token={token}")
        assert st == 101
        await ws_send_masked_text(
            w_g,
            json.dumps(
                {
                    "type": "hello",
                    "version": "1.3.20",
                    "client_id": "prof-gem-hidden",
                    "tabs": [
                        {
                            "tab_id": 501,
                            "site": "gemini",
                            "url": "https://gemini.google.com/app/conv123",
                            "title": "Gemini",
                        }
                    ],
                }
            ),
        )
        assert (await ws_recv_server_text(r_g))["type"] == "hello_ack"

        async def mock_ext() -> None:
            while True:
                try:
                    msg = await ws_recv_server_text(r_g)
                except Exception:
                    break
                if msg.get("type") == "run_job":
                    await ws_send_masked_text(
                        w_g,
                        json.dumps(
                            {
                                "type": "job_event",
                                "job_id": msg["job_id"],
                                "event": "completed",
                                "markdown": "我无法提供这方面的帮助，因为我只是一个语言模型。",
                                "tab_id": 501,
                                "site": "gemini",
                                "thread_url": "https://gemini.google.com/app/conv123",
                                "model_label": "Neon 高",
                                "assistant_turns_count": 2,
                                "tab_hidden_at_submit": True,
                                "visibility_at_submit": "hidden",
                            }
                        ),
                    )

        t = asyncio.create_task(mock_ext())
        job = await hub.submit_job(
            {
                "tab_id": 501,
                "site": "gemini",
                "thread_url": "https://gemini.google.com/app/conv123",
                "prompt": "review attachment",
                "output_md": str(tmp_path / "hidden_out.md"),
                "auto_failover": False,
            },
            kind="send",
        )
        done = await hub.wait_job(job.job_id, wait_seconds=5)
        assert done.state == "done"
        assert done.refusal_suspected is True
        assert done.refusal_kind == "hidden_tab_refusal"
        assert done.tab_hidden_at_submit is True
        assert done.refusal_reason and "hidden/occluded" in done.refusal_reason
        # Crucial: must NOT 24h-ban the healthy Gemini profile!
        assert hub.get_profile_cooldown("prof-gem-hidden", "gemini") is None

        t.cancel()
        w_g.close()
        await server.stop()

    asyncio.run(scenario())


def test_rollover_auto_probes_astra_profile_and_caches_model_affinity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When only one Chrome profile has '6.3 Astra Pro', rollover auto-switches to it (without leaking
    Account A's private Project URL) and subsequent new-thread calls route straight to it on try #1."""
    monkeypatch.setattr(daemon, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(daemon, "JOBS_DIR", tmp_path / "state" / "jobs")
    monkeypatch.setattr(daemon, "BINDINGS_FILE", tmp_path / "state" / "bindings.json")
    monkeypatch.setattr(daemon, "PROFILE_COOLDOWNS_FILE", tmp_path / "state" / "profile_cooldowns.json")
    monkeypatch.setattr(daemon, "PID_FILE", tmp_path / "state" / "daemon.pid")
    daemon.ensure_state_dir()

    token = "astra-rollover-token"
    hub = daemon.RelayHub(token=token)
    server = daemon.RelayServer(hub=hub, host="127.0.0.1", port=0)

    old_proj_chat = "https://chatgpt.com/g/g-p-private123/c/old-6pro-thread"
    hub._upsert_binding(
        "legacy-proj-gpt",
        site="chatgpt",
        tab_id=10,
        thread_url=old_proj_chat,
        title="Legacy 6 Pro Thread",
        model_label="6 Pro",
        client_id="prof-6pro-only",
    )

    async def scenario() -> None:
        await server.start()
        r_old, w_old, st1 = await ws_connect("127.0.0.1", server.port, f"/ws?token={token}")
        r_new, w_new, st2 = await ws_connect("127.0.0.1", server.port, f"/ws?token={token}")
        assert st1 == 101 and st2 == 101

        # Profile A has MORE ChatGPT tabs but only serves 6 Pro / 6.2 Extra High
        await ws_send_masked_text(
            w_old,
            json.dumps({
                "type": "hello",
                "version": "1.3.20",
                "profile_id": "prof-6pro-only",
                "tabs": [
                    {"tab_id": 10, "site": "chatgpt", "url": old_proj_chat, "title": "Legacy"},
                    {"tab_id": 11, "site": "chatgpt", "url": "https://chatgpt.com/c/aaa", "title": "A"},
                    {"tab_id": 12, "site": "chatgpt", "url": "https://chatgpt.com/c/bbb", "title": "B"},
                ],
            }),
        )
        assert (await ws_recv_server_text(r_old))["type"] == "hello_ack"

        # Profile B has fewer tabs but HAS '6.3 Astra Pro'
        await ws_send_masked_text(
            w_new,
            json.dumps({
                "type": "hello",
                "version": "1.3.20",
                "profile_id": "prof-astra-member",
                "tabs": [
                    {"tab_id": 20, "site": "chatgpt", "url": "https://chatgpt.com/", "title": "ChatGPT"},
                ],
            }),
        )
        assert (await ws_recv_server_text(r_new))["type"] == "hello_ack"

        old_opens = []
        old_closes = []
        new_urls = []

        async def mock_old() -> None:
            while True:
                try:
                    msg = await ws_recv_server_text(r_old)
                except Exception:
                    break
                if msg.get("type") == "rpc" and msg.get("action") == "open_new_thread":
                    old_opens.append(msg["params"]["url"])
                    await ws_send_masked_text(
                        w_old,
                        json.dumps({
                            "type": "rpc_result",
                            "req_id": msg["req_id"],
                            "ok": True,
                            "tab_id": 199,
                            "site": "chatgpt",
                            "url": msg["params"]["url"],
                            "title": "ChatGPT",
                            "model_label": "6.2 极高",
                            "expected_model": "6.3 Astra Pro",
                            "model_matches": False,
                            "composer_ready": True,
                            "waiting_human": None,
                        }),
                    )
                elif msg.get("type") == "rpc" and msg.get("action") == "close_tab":
                    old_closes.append(int(msg["params"]["tab_id"]))
                    await ws_send_masked_text(
                        w_old,
                        json.dumps({"type": "rpc_result", "req_id": msg["req_id"], "ok": True, "tab_id": 199}),
                    )

        async def mock_new() -> None:
            next_tid = 290
            while True:
                try:
                    msg = await ws_recv_server_text(r_new)
                except Exception:
                    break
                if msg.get("type") == "rpc" and msg.get("action") == "open_new_thread":
                    next_tid += 1
                    new_urls.append(msg["params"]["url"])
                    await ws_send_masked_text(
                        w_new,
                        json.dumps({
                            "type": "rpc_result",
                            "req_id": msg["req_id"],
                            "ok": True,
                            "tab_id": next_tid,
                            "site": "chatgpt",
                            "url": msg["params"]["url"],
                            "title": "ChatGPT",
                            "model_label": "6.3 Astra Pro",
                            "expected_model": "6.3 Astra Pro",
                            "model_matches": True,
                            "composer_ready": True,
                            "waiting_human": None,
                        }),
                    )

        t1 = asyncio.create_task(mock_old())
        t2 = asyncio.create_task(mock_new())

        # 1. rollover WITHOUT --switch-profile auto-probes prof-astra-member on clean https://chatgpt.com/
        #    (never leaking private /g/g-p-private123/project across accounts!) and closes tab 199 on prof-6pro-only
        r = await hub.rollover_alias("legacy-proj-gpt", expected_model="6.3 Astra Pro")
        assert r["rebound"] is True
        assert r["switched_profile"] is True
        assert r["client_id"] == "prof-astra-member"
        assert r["actual_model"] == "6.3 Astra Pro"
        assert old_closes == [199]
        assert new_urls == ["https://chatgpt.com/"]

        # 2. Next new-thread --site chatgpt goes STRAIGHT to prof-astra-member via cached model affinity
        #    (zero additional open_new_thread calls on prof-6pro-only!)
        before_old_opens = len(old_opens)
        nt = await hub.create_and_bind_thread(site="chatgpt", alias="second-astra-gpt")
        assert nt["bound"] is True
        assert nt["client_id"] == "prof-astra-member"
        assert nt["actual_model"] == "6.3 Astra Pro"
        assert len(old_opens) == before_old_opens

        # 3. Gemini -> ChatGPT alternate lookup also prioritizes prof-astra-member over prof-6pro-only!
        gpt_alts = hub.find_alternate_profiles("chatgpt", only_healthy=True)
        assert gpt_alts[0] == "prof-astra-member"

        t1.cancel()
        t2.cancel()
        w_old.close()
        w_new.close()
        await server.stop()

    asyncio.run(scenario())


def test_same_account_inplace_upgrade_legacy_6pro_to_62_astra_pro(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify same-account zero-context-loss in-place upgrade on send for legacy '6 Pro' bindings,
    caching negative results on 6-Pro-only profiles, and respecting non-Pro / explicit expected_model."""
    monkeypatch.setattr(daemon, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(daemon, "JOBS_DIR", tmp_path / "state" / "jobs")
    monkeypatch.setattr(daemon, "BINDINGS_FILE", tmp_path / "state" / "bindings.json")
    monkeypatch.setattr(daemon, "PROFILE_COOLDOWNS_FILE", tmp_path / "state" / "profile_cooldowns.json")
    monkeypatch.setattr(daemon, "PID_FILE", tmp_path / "state" / "daemon.pid")
    daemon.ensure_state_dir()

    token = "inplace-upgrade-token"
    hub = daemon.RelayHub(token=token)
    server = daemon.RelayServer(hub=hub, host="127.0.0.1", port=0)

    url_member = "https://chatgpt.com/c/conv-member-legacy-6pro"
    url_nonpro = "https://chatgpt.com/c/conv-member-nonpro"
    url_other = "https://chatgpt.com/c/conv-other-6pro-only"

    hub._upsert_binding(
        "member-legacy-gpt",
        site="chatgpt",
        tab_id=101,
        thread_url=url_member,
        title="Member Legacy 6 Pro",
        model_label="6 Pro",
        client_id="prof-member",
    )
    hub._upsert_binding(
        "member-nonpro-gpt",
        site="chatgpt",
        tab_id=102,
        thread_url=url_nonpro,
        title="Member 6.2 Extra High",
        model_label="6.2 极高",
        client_id="prof-member",
    )
    hub._upsert_binding(
        "other-legacy-gpt",
        site="chatgpt",
        tab_id=201,
        thread_url=url_other,
        title="Other Account 6 Pro",
        model_label="6 Pro",
        client_id="prof-other",
    )

    async def scenario() -> None:
        await server.start()
        r_m, w_m, st1 = await ws_connect("127.0.0.1", server.port, f"/ws?token={token}")
        r_o, w_o, st2 = await ws_connect("127.0.0.1", server.port, f"/ws?token={token}")
        assert st1 == 101 and st2 == 101

        await ws_send_masked_text(
            w_m,
            json.dumps({
                "type": "hello",
                "version": "1.3.20",
                "profile_id": "prof-member",
                "astra_pro_guard": True,
                "tabs": [
                    {"tab_id": 101, "site": "chatgpt", "url": url_member, "title": "Member Legacy 6 Pro"},
                    {"tab_id": 102, "site": "chatgpt", "url": url_nonpro, "title": "Member 6.2 Extra High"},
                ],
            }),
        )
        assert (await ws_recv_server_text(r_m))["type"] == "hello_ack"

        await ws_send_masked_text(
            w_o,
            json.dumps({
                "type": "hello",
                "version": "1.3.20",
                "profile_id": "prof-other",
                "astra_pro_guard": True,
                "tabs": [
                    {"tab_id": 201, "site": "chatgpt", "url": url_other, "title": "Other Account 6 Pro"},
                ],
            }),
        )
        assert (await ws_recv_server_text(r_o))["type"] == "hello_ack"

        member_selects: list[dict] = []
        other_selects: list[dict] = []

        async def mock_member() -> None:
            cur_models = {101: "6 Pro", 102: "6.2 极高"}
            while True:
                try:
                    msg = await ws_recv_server_text(r_m)
                except Exception:
                    break
                if msg.get("type") == "rpc" and msg.get("action") == "select_model":
                    p = msg["params"]
                    member_selects.append(p)
                    tid = int(p.get("tab_id") or 101)
                    before = cur_models.get(tid, "6 Pro")
                    if p.get("model") == "6.3 Astra Pro":
                        cur_models[tid] = "6.3 Astra Pro"
                    await ws_send_masked_text(
                        w_m,
                        json.dumps({
                            "type": "rpc_result",
                            "req_id": msg["req_id"],
                            "ok": True,
                            "tab_id": tid,
                            "result": {
                                "ok": True,
                                "site": "chatgpt",
                                "beforeModel": before,
                                "afterModel": cur_models[tid],
                            },
                        }),
                    )
                elif msg.get("type") == "run_job":
                    tid = int(msg["target"].get("tab_id") or 101)
                    await ws_send_masked_text(
                        w_m,
                        json.dumps({
                            "type": "job_event",
                            "job_id": msg["job_id"],
                            "event": "completed",
                            "markdown": "## Substantive Reply\n\nDetailed review preserved in-place.",
                            "tab_id": tid,
                            "site": "chatgpt",
                            "thread_url": msg["target"].get("thread_url"),
                            "model_label": cur_models.get(tid, "6.3 Astra Pro"),
                            "thinking_sec": 300,
                        }),
                    )

        async def mock_other() -> None:
            while True:
                try:
                    msg = await ws_recv_server_text(r_o)
                except Exception:
                    break
                if msg.get("type") == "rpc" and msg.get("action") == "select_model":
                    other_selects.append(msg["params"])
                    await ws_send_masked_text(
                        w_o,
                        json.dumps({
                            "type": "rpc_result",
                            "req_id": msg["req_id"],
                            "ok": True,
                            "tab_id": 201,
                            "result": {
                                "ok": True,
                                "site": "chatgpt",
                                "beforeModel": "6 Pro",
                                "afterModel": "6 Pro",
                            },
                        }),
                    )
                elif msg.get("type") == "run_job":
                    await ws_send_masked_text(
                        w_o,
                        json.dumps({
                            "type": "job_event",
                            "job_id": msg["job_id"],
                            "event": "completed",
                            "markdown": "## Reply on 6 Pro\n\nAccount lacks 6.3 Astra Pro.",
                            "tab_id": 201,
                            "site": "chatgpt",
                            "thread_url": url_other,
                            "model_label": "6 Pro",
                            "thinking_sec": 300,
                        }),
                    )

        tm = asyncio.create_task(mock_member())
        to = asyncio.create_task(mock_other())

        # Case 1: Legacy 6 Pro binding on member account upgrades in-place to 6.3 Astra Pro (same URL, 0 context loss!)
        j1 = await hub.submit_job(
            {"alias": "member-legacy-gpt", "prompt": "round 2", "output_md": str(tmp_path / "m1.md")},
            kind="send",
        )
        d1 = await hub.wait_job(j1.job_id, wait_seconds=5)
        assert d1.state == "done"
        assert d1.in_place_model_upgraded is True
        assert d1.expected_model == "6.3 Astra Pro"
        assert d1.model_label == "6.3 Astra Pro"
        assert d1.thread_url == url_member
        assert hub.bindings["member-legacy-gpt"]["model_label"] == "6.3 Astra Pro"
        assert hub.bindings["member-legacy-gpt"]["thread_url"] == url_member
        assert len(member_selects) == 1

        # Case 1b: Next send on the now-upgraded alias does NOT redundantly call select_model!
        j1b = await hub.submit_job(
            {"alias": "member-legacy-gpt", "prompt": "round 3", "output_md": str(tmp_path / "m1b.md")},
            kind="send",
        )
        d1b = await hub.wait_job(j1b.job_id, wait_seconds=5)
        assert d1b.state == "done"
        assert d1b.in_place_model_upgraded is False
        assert len(member_selects) == 1

        # Case 2: Non-Pro binding ('6.2 极高') is NOT touched
        j2 = await hub.submit_job(
            {"alias": "member-nonpro-gpt", "prompt": "quick check", "output_md": str(tmp_path / "m2.md")},
            kind="send",
        )
        d2 = await hub.wait_job(j2.job_id, wait_seconds=5)
        assert d2.state == "done"
        assert d2.in_place_model_upgraded is False
        assert len(member_selects) == 1

        # Case 3: 6-Pro-only account attempts once, sees 6 Pro, caches missing 6.3 Astra Pro, skips on next send!
        j3a = await hub.submit_job(
            {"alias": "other-legacy-gpt", "prompt": "turn 2", "output_md": str(tmp_path / "o1.md")},
            kind="send",
        )
        d3a = await hub.wait_job(j3a.job_id, wait_seconds=5)
        assert d3a.state == "done"
        assert d3a.in_place_model_upgraded is False
        assert d3a.model_label == "6 Pro"
        assert len(other_selects) == 1

        j3b = await hub.submit_job(
            {"alias": "other-legacy-gpt", "prompt": "turn 3", "output_md": str(tmp_path / "o2.md")},
            kind="send",
        )
        d3b = await hub.wait_job(j3b.job_id, wait_seconds=5)
        assert d3b.state == "done"
        assert len(other_selects) == 1  # cached negative affinity -> 0ms overhead!

        # Case 4: Explicit expected_model="6 Pro" is strictly honored (never overridden)
        hub.bindings["member-legacy-gpt"]["model_label"] = "6 Pro"
        j4 = await hub.submit_job(
            {
                "alias": "member-legacy-gpt",
                "prompt": "stay on 6 pro",
                "expected_model": "6 Pro",
                "output_md": str(tmp_path / "m4.md"),
            },
            kind="send",
        )
        d4 = await hub.wait_job(j4.job_id, wait_seconds=5)
        assert d4.state == "done"
        assert d4.in_place_model_upgraded is False
        assert len(member_selects) == 1

        tm.cancel()
        to.cancel()
        w_m.close()
        w_o.close()
        await server.stop()

    asyncio.run(scenario())


def test_status_snapshot_exposes_binding_activity_and_active_job_titles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify daemon status_snapshot exposes binding_activity last-used timestamps and active_jobs tab_title."""
    monkeypatch.setattr(daemon, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(daemon, "JOBS_DIR", tmp_path / "state" / "jobs")
    monkeypatch.setattr(daemon, "BINDINGS_FILE", tmp_path / "state" / "bindings.json")
    monkeypatch.setattr(daemon, "PROFILE_COOLDOWNS_FILE", tmp_path / "state" / "profile_cooldowns.json")
    monkeypatch.setattr(daemon, "PID_FILE", tmp_path / "state" / "daemon.pid")
    daemon.ensure_state_dir()

    token = "popup-busy-activity-token"
    hub = daemon.RelayHub(token=token)
    server = daemon.RelayServer(hub=hub, host="127.0.0.1", port=0)

    bound_url = "https://chatgpt.com/c/conv-bound-busy"
    adhoc_url = "https://gemini.google.com/app/conv-adhoc-busy"
    hub._upsert_binding(
        "proj-alpha-gpt",
        site="chatgpt",
        tab_id=301,
        thread_url=bound_url,
        title="Alpha Review Thread",
        model_label="6.3 Astra Pro",
        client_id="prof-a",
    )

    async def scenario() -> None:
        await server.start()
        r_a, w_a, st = await ws_connect("127.0.0.1", server.port, f"/ws?token={token}")
        assert st == 101
        await ws_send_masked_text(
            w_a,
            json.dumps({
                "type": "hello",
                "version": "1.3.21",
                "profile_id": "prof-a",
                "tabs": [
                    {"tab_id": 301, "site": "chatgpt", "url": bound_url, "title": "Alpha Review Thread"},
                    {"tab_id": 302, "site": "gemini", "url": adhoc_url, "title": "Adhoc Gemini Paper Check"},
                ],
            }),
        )
        assert (await ws_recv_server_text(r_a))["type"] == "hello_ack"

        # Inject one active bound job and one active unbound job (no completion yet)
        now = time.time()
        j_bound = daemon.RelayJob(
            job_id="job-bound-1",
            kind="send",
            state="generating",
            created_at=now - 42,
            updated_at=now - 2,
            target={"alias": "proj-alpha-gpt", "site": "chatgpt", "tab_id": 301, "thread_url": bound_url},
            prompt="audit",
            mode="auto",
            attachment_paths=[],
            output_md=str(tmp_path / "a.md"),
            timeout_sec=600,
            stable_sec=6.0,
            site="chatgpt",
            tab_id=301,
            thread_url=bound_url,
            client_id="prof-a",
            model_label="6.3 Astra Pro",
            current_chars=1280,
        )
        j_adhoc = daemon.RelayJob(
            job_id="job-adhoc-2",
            kind="send",
            state="sending",
            created_at=now - 10,
            updated_at=now - 1,
            target={"site": "gemini", "tab_id": 302, "thread_url": adhoc_url},
            prompt="review",
            mode="auto",
            attachment_paths=[],
            output_md=str(tmp_path / "b.md"),
            timeout_sec=600,
            stable_sec=6.0,
            site="gemini",
            tab_id=302,
            thread_url=adhoc_url,
            client_id="prof-a",
            model_label="Neon 高",
        )
        hub.jobs[j_bound.job_id] = j_bound
        hub.jobs[j_adhoc.job_id] = j_adhoc
        hub._touch_binding_activity(j_bound, now - 2)

        snap = hub.status_snapshot()
        assert "binding_activity" in snap
        act = snap["binding_activity"]["proj-alpha-gpt"]
        assert act["last_activity_at"] is not None and act["last_activity_at"] >= now - 3
        assert act["last_job_kind"] == "send"
        assert act["last_state"] == "generating"

        by_id = {j["job_id"]: j for j in snap["active_jobs"]}
        assert by_id["job-bound-1"]["tab_title"] == "Alpha Review Thread"
        assert by_id["job-adhoc-2"]["tab_title"] == "Adhoc Gemini Paper Check"

        w_a.close()
        await server.stop()

    asyncio.run(scenario())


def test_plan_fidelity_mechanism_activation_and_anti_cheating_gate(tmp_path):
    """Verify Post-First-Green Plan-Fidelity, Mechanism-Activation (>0), Anti-Cheating & Web-Review Gate."""
    import loop_controller

    proj = tmp_path / "fidelity_proj"
    proj.mkdir()

    def _git(*args):
        res = subprocess.run(
            ["git", *args], cwd=proj, capture_output=True, text=True, check=True
        )
        return res.stdout.strip()

    _git("init")
    _git("config", "user.email", "test@example.com")
    _git("config", "user.name", "Test")
    (proj / "core_engine.py").write_text("def step(x):\n    return x + 1\n", encoding="utf-8")
    _git("add", "core_engine.py")
    _git("commit", "-m", "initial build")
    head_sha = _git("rev-parse", "HEAD")

    assert loop_controller.main(["configure", str(proj), "--loop-type", "code", "--max-rounds", "5"]) == 0
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "first_green"]) == 0
    batch_dir = next((proj / "workflow" / "03_diagnosis").glob("batch_001_*"))

    # Prompt injection includes Section 4.1 Two-Tier Plan-Fidelity Gate + live status
    prompt_txt = (batch_dir / "00_round_prompt_injection.md").read_text(encoding="utf-8")
    assert "## 4.1 Two-Tier Plan-Fidelity" in prompt_txt
    assert "record-fidelity-audit" in prompt_txt
    assert "NOT YET RECORDED" in prompt_txt

    # Record clean dual audit on HEAD (Codex + Web) for baseline confirmation gate
    ev_file = batch_dir / "01_evidence.md"
    ev_file.write_text("Pilot metrics & tests passed.\n", encoding="utf-8")
    assert (
        loop_controller.main([
            "record-round", str(proj), "--loop-type", "code",
            "--verdict", "milestone_passed",
            "--p0-count", "0", "--p1-count", "0",
            "--commit-sha", head_sha,
            "--evidence-file", str(ev_file),
            "--tests-passed",
            "--tier1-verdict", "milestone_passed",
            "--tier2-verdict", "needs_targeted_fix",
        ])
        == 0
    )

    # 1. check-plan-fidelity fails closed when not yet recorded; check-pre-experiment --require-plan-fidelity also blocks
    assert loop_controller.main(["check-plan-fidelity", str(proj)]) == 2
    res_req = loop_controller.evaluate_pre_experiment_gate(
        proj, experiment_tier="pilot", require_plan_fidelity=True
    )
    assert res_req["allowed"] is False
    assert any("missing_plan_fidelity_audit" in r for r in res_req["reasons"])

    # 2. record-fidelity-audit rejects missing or empty dossier file
    dossier = batch_dir / "05_plan_fidelity_and_integrity_audit.md"
    assert (
        loop_controller.main([
            "record-fidelity-audit", str(proj),
            "--plan-compared-ok", "--no-cheating-ok", "--mechanism-active-ok",
            "--mechanism-activations", "12",
            "--dossier-file", str(dossier),
        ])
        == 1
    )
    dossier.write_text("   \n", encoding="utf-8")
    assert (
        loop_controller.main([
            "record-fidelity-audit", str(proj),
            "--plan-compared-ok", "--no-cheating-ok", "--mechanism-active-ok",
            "--mechanism-activations", "12",
            "--dossier-file", str(dossier),
        ])
        == 1
    )

    # 3. Core mechanism fired 0 times -> fails closed (exit 2) AND blocks even plain check-pre-experiment!
    dossier.write_text(
        "# Plan Fidelity & Integrity Audit\n- Module A: EXACT\n- Core mechanism activations: 0\n",
        encoding="utf-8",
    )
    assert (
        loop_controller.main([
            "record-fidelity-audit", str(proj),
            "--plan-compared-ok", "--no-cheating-ok", "--mechanism-active-ok",
            "--mechanism-activations", "0",
            "--dossier-file", str(dossier),
        ])
        == 2
    )
    res_zero = loop_controller.evaluate_plan_fidelity_gate(proj, require_web_review=False)
    assert res_zero["allowed"] is False
    assert any("zero_mechanism_activation" in r for r in res_zero["reasons"])
    res_pre_zero = loop_controller.evaluate_pre_experiment_gate(proj, experiment_tier="pilot")
    assert res_pre_zero["allowed"] is False
    assert any("zero_mechanism_activation" in r for r in res_pre_zero["reasons"])

    # 4. Complete fidelity audit WITHOUT --baseline-beat-ok blocks full check-plan-fidelity (passes --dev-only --before-web-review),
    #    and negative primary-metric gain (e.g. full=28.76 vs horizontal_only=33.35) fails closed immediately!
    dossier.write_text(
        "# Plan Fidelity & Integrity Audit\n- Module A: EXACT\n- Prompt spoilers: 0\n- Core mechanism activations: 17\n",
        encoding="utf-8",
    )
    assert (
        loop_controller.main([
            "record-fidelity-audit", str(proj),
            "--plan-compared-ok", "--no-cheating-ok", "--mechanism-active-ok",
            "--mechanism-activations", "17",
            "--baseline-beat-ok",
            "--primary-metric", "G_tau",
            "--method-score", "28.76",
            "--best-baseline-score", "33.35",
            "--baseline-arms", "flat_base,horizontal_only,vertical_only,flat_strong",
            "--dossier-file", str(dossier),
        ])
        == 2
    )
    res_loss = loop_controller.evaluate_plan_fidelity_gate(proj, require_web_review=False, require_baseline_beat=True)
    assert res_loss["allowed"] is False
    assert any("no_primary_metric_gain_over_baselines" in r for r in res_loss["reasons"])
    # Single-arm baseline subset also fails closed
    assert (
        loop_controller.main([
            "record-fidelity-audit", str(proj),
            "--plan-compared-ok", "--no-cheating-ok", "--mechanism-active-ok",
            "--mechanism-activations", "17",
            "--baseline-beat-ok",
            "--primary-metric", "G_tau",
            "--method-score", "35.0",
            "--best-baseline-score", "30.0",
            "--baseline-arms", "flat_strong",
            "--dossier-file", str(dossier),
        ])
        == 2
    )
    res_sub = loop_controller.evaluate_plan_fidelity_gate(proj, require_web_review=False, require_baseline_beat=True)
    assert res_sub["allowed"] is False
    assert any("incomplete_baseline_subset" in r for r in res_sub["reasons"])
    # Missing --baseline-beat-ok blocks check-plan-fidelity before freeze/confirmation (allowed only with --dev-only)
    assert (
        loop_controller.main([
            "record-fidelity-audit", str(proj),
            "--plan-compared-ok", "--no-cheating-ok", "--mechanism-active-ok",
            "--mechanism-activations", "17",
            "--dossier-file", str(dossier),
        ])
        == 0
    )
    assert loop_controller.main(["check-plan-fidelity", str(proj), "--before-web-review"]) == 2
    assert loop_controller.main(["check-plan-fidelity", str(proj), "--before-web-review", "--dev-only"]) == 0
    # Recording full-baseline dominance with positive gain passes --before-web-review,
    # while full check-plan-fidelity still waits for ChatGPT Web 6.3 Astra Pro review
    assert (
        loop_controller.main([
            "record-fidelity-audit", str(proj),
            "--plan-compared-ok", "--no-cheating-ok", "--mechanism-active-ok",
            "--mechanism-activations", "17",
            "--baseline-beat-ok",
            "--primary-metric", "G_tau",
            "--method-score", "53.10",
            "--best-baseline-score", "38.00",
            "--baseline-arms", "flat_base,horizontal_only,vertical_only,flat_strong,random_legal",
            "--omissions-count", "0", "--compromises-count", "1",
            "--dossier-file", str(dossier),
            "--notes", "Verified zero prompt spoilers, heterogeneous Track 2, 17 core activations, beats full baseline matrix.",
        ])
        == 0
    )
    assert loop_controller.main(["check-plan-fidelity", str(proj), "--before-web-review"]) == 0
    res_need_web = loop_controller.evaluate_plan_fidelity_gate(proj, require_web_review=True)
    assert res_need_web["allowed"] is False
    assert any("missing_web_review_of_plan_fidelity_dossier" in r for r in res_need_web["reasons"])

    # 5. Tampering with the dossier invalidates the SHA-256 check immediately
    dossier.write_text("# Tampered dossier\n", encoding="utf-8")
    res_tampered = loop_controller.evaluate_plan_fidelity_gate(proj, require_web_review=False)
    assert res_tampered["allowed"] is False
    assert any("plan_fidelity_dossier_modified" in r for r in res_tampered["reasons"])

    # Re-record cleanly, commit doc-only change (code HEAD equivalent -> still valid!), then record passing Tier-2 Web verdict
    dossier.write_text(
        "# Plan Fidelity & Integrity Audit (Final)\n- All items verified\n- Core mechanism activations: 17\n",
        encoding="utf-8",
    )
    assert (
        loop_controller.main([
            "record-fidelity-audit", str(proj),
            "--plan-compared-ok", "--no-cheating-ok", "--mechanism-active-ok",
            "--mechanism-activations", "17",
            "--baseline-beat-ok",
            "--primary-metric", "G_tau",
            "--method-score", "53.10",
            "--best-baseline-score", "38.00",
            "--baseline-arms", "flat_base,horizontal_only,vertical_only,flat_strong,random_legal",
            "--dossier-file", str(dossier),
        ])
        == 0
    )
    (proj / "NOTES.md").write_text("doc-only update\n", encoding="utf-8")
    _git("add", "NOTES.md")
    _git("commit", "-m", "doc-only update")
    doc_head = _git("rev-parse", "HEAD")

    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "web_verify"]) == 0
    batch2 = next((proj / "workflow" / "03_diagnosis").glob("batch_002_*"))
    prompt2 = (batch2 / "00_round_prompt_injection.md").read_text(encoding="utf-8")
    assert "VERIFIED on" in prompt2
    assert "Good Drift" in prompt2
    assert "Tier-L" in prompt2
    ev2 = batch2 / "01_web.md"
    ev2.write_text("6.3 Astra Pro approved fidelity dossier.\n", encoding="utf-8")
    assert (
        loop_controller.main([
            "record-round", str(proj), "--loop-type", "code",
            "--verdict", "milestone_passed",
            "--p0-count", "0", "--p1-count", "0",
            "--commit-sha", doc_head,
            "--evidence-file", str(ev2),
            "--tests-passed",
            "--tier1-verdict", "milestone_passed",
            "--tier2-verdict", "milestone_passed",
        ])
        == 0
    )
    # Full gate passes automatically once passing tier2_verdict exists on code-equivalent HEAD
    assert loop_controller.main(["check-plan-fidelity", str(proj)]) == 0
    assert (
        loop_controller.main([
            "check-pre-experiment", str(proj),
            "--experiment-tier", "confirmation",
            "--require-plan-fidelity",
        ])
        == 0
    )

    # 6. History-preserving configure --require-plan-fidelity keeps recorded audit intact
    assert (
        loop_controller.main([
            "configure", str(proj), "--loop-type", "code", "--require-plan-fidelity"
        ])
        == 0
    )
    assert loop_controller.main(["check-pre-experiment", str(proj), "--experiment-tier", "confirmation"]) == 0

    # 6b. Minor non-core tweak (<= 50 lines in non-sensitive file like launch_cli.py) stays VALID with warning (no 20-min Web Pro re-review!)
    (proj / "launch_cli.py").write_text("TIMEOUT_SEC = 300\n", encoding="utf-8")
    _git("add", "launch_cli.py")
    _git("commit", "-m", "minor timeout tweak")
    res_minor = loop_controller.evaluate_plan_fidelity_gate(proj, require_web_review=True)
    assert res_minor["allowed"] is True
    assert res_minor["web_review_satisfied"] is True
    assert any("minor_noncore_code_tweak_since_fidelity_audit" in w for w in res_minor["warnings"])
    assert loop_controller.main(["check-plan-fidelity", str(proj)]) == 0

    # 7. Editing a fidelity-sensitive file (even 1 line in core_engine.py!) immediately invalidates plan_fidelity_audit!
    (proj / "core_engine.py").write_text("def step(x):\n    return x + 2\n", encoding="utf-8")
    res_dirty = loop_controller.evaluate_plan_fidelity_gate(proj, require_web_review=False)
    assert res_dirty["allowed"] is False
    assert any("dirty_code_tree_after_plan_fidelity_audit" in r for r in res_dirty["reasons"])
    _git("add", "core_engine.py")
    _git("commit", "-m", "code change after fidelity audit")
    res_stale = loop_controller.evaluate_plan_fidelity_gate(proj, require_web_review=False)
    assert res_stale["allowed"] is False
    assert any("stale_plan_fidelity_audit" in r for r in res_stale["reasons"])
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "after_major_edit"]) == 0
    batch3 = next((proj / "workflow" / "03_diagnosis").glob("batch_003_*"))
    prompt3 = (batch3 / "00_round_prompt_injection.md").read_text(encoding="utf-8")
    assert "STALE AFTER CODE CHANGE" in prompt3

    # 8. Skill parity assertions
    wf_skill = (REPO_ROOT / "skills" / "research-relay-workflow" / "SKILL.md").read_text(encoding="utf-8")
    assert "record-fidelity-audit" in wf_skill
    assert "check-plan-fidelity" in wf_skill
    assert "05_plan_fidelity_and_integrity_audit.md" in wf_skill
    assert "git status --ignored -s" in wf_skill
    assert "NOT a Routine Code Debugger" in wf_skill
    assert "Good Drift" in wf_skill
    assert "Tier-L" in wf_skill
    assert "每次大改后" in wf_skill
    assert "Full-Baseline Dominance Gate" in wf_skill
    assert "--baseline-beat-ok" in wf_skill
    codex_skill = (REPO_ROOT / "skills" / "skills-codex" / "research-relay-workflow" / "SKILL.md").read_text(encoding="utf-8")
    assert "activation_count > 0" in codex_skill
    assert "git status --ignored -s" in codex_skill
    assert "Good Drift" in codex_skill
    assert "major code/architecture revision" in codex_skill
    assert "跑齐全部对照基线" in codex_skill


def test_production_skill_size_caps_drift_alert_trace_file_and_sync_tool(tmp_path):
    """Verify single-read <46KB skill caps, SKILL.md hot-reload alert, --trace-file check, and tools/sync_skills.py."""
    import importlib.util
    import loop_controller

    # 1. Every primary relay SKILL.md stays strictly under Antigravity's 46,080-byte single-read cap
    sync_spec = importlib.util.spec_from_file_location("sync_skills", REPO_ROOT / "tools" / "sync_skills.py")
    assert sync_spec and sync_spec.loader
    sync_mod = importlib.util.module_from_spec(sync_spec)
    sync_spec.loader.exec_module(sync_mod)

    size_rows = sync_mod.check_skill_sizes(REPO_ROOT)
    assert {Path(row["path"]).as_posix() for row in size_rows} == {
        "skills/research-relay-workflow/SKILL.md",
        "skills/paper-writing-relay/SKILL.md",
        "skills/gpt-web-review/SKILL.md",
        "skills/skills-codex/research-relay-workflow/SKILL.md",
        "skills/skills-codex/paper-writing-relay/SKILL.md",
    }
    for row in size_rows:
        assert row["exists"] is True and row["ok"] is True, f"Skill cap failed: {row}"
    assert (REPO_ROOT / "skills" / "research-relay-workflow" / "references" / "ops-and-cli-reference.md").is_file()

    # 2. tools/sync_skills.py 3-way check/sync/drift detection in isolated tmp dirs
    fake_gemini = tmp_path / "win_gemini_skills"
    fake_codex = tmp_path / "wsl_codex_skills"
    targets = [
        "--repo-root", str(REPO_ROOT),
        "--win-gemini-dir", str(fake_gemini),
        "--wsl-codex-dir", str(fake_codex),
    ]
    assert sync_mod.main([*targets, "--check"]) == 2
    assert not fake_codex.exists() and not fake_gemini.exists()
    assert sync_mod.main(targets) == 0
    assert sync_mod.main([*targets, "--check"]) == 0

    # A Codex-only update must preserve newer edits in the Antigravity install.
    gemini_paper = fake_gemini / "paper-writing-relay" / "SKILL.md"
    gemini_paper.write_bytes(b"newer Gemini draft\n")
    codex_only = [*targets, "--skip-gemini"]
    assert sync_mod.main([*codex_only, "--check"]) == 0
    assert sync_mod.main([*targets, "--check"]) == 2
    for rel in (
        "research-relay-workflow/SKILL.md",
        "paper-writing-relay/SKILL.md",
        "research-relay-workflow/references/continuation.md",
        "research-relay-workflow/references/reviews.md",
        "paper-writing-relay/references/manuscript.md",
    ):
        mirrored = fake_codex / rel
        source = REPO_ROOT / "skills" / "skills-codex" / rel
        assert mirrored.read_bytes() == source.read_bytes()
        mirrored.write_bytes(b"stale\n")
        assert sync_mod.main([*codex_only, "--check"]) == 2
        assert mirrored.read_bytes() == b"stale\n"
        assert sync_mod.main(codex_only) == 0
        assert mirrored.read_bytes() == source.read_bytes()
        assert sync_mod.main([*codex_only, "--check"]) == 0
        assert gemini_paper.read_bytes() == b"newer Gemini draft\n"

    # 3. SKILL.md hot-reload alert in next-round + --trace-file tamper check in record-fidelity-audit
    proj = tmp_path / "prod_loop_proj"
    proj.mkdir()

    def _git(*args):
        return subprocess.check_output(["git", "-C", str(proj), *args], text=True).strip()

    _git("init")
    _git("config", "user.email", "test@example.com")
    _git("config", "user.name", "Test")
    (proj / "core_engine.py").write_text("def run():\n    return 1\n", encoding="utf-8")
    _git("add", "core_engine.py")
    _git("commit", "-m", "init")
    head_sha = _git("rev-parse", "HEAD")

    assert loop_controller.main(["configure", str(proj), "--loop-type", "code", "--max-rounds", "5"]) == 0
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "r1"]) == 0
    b1 = next((proj / "workflow" / "03_diagnosis").glob("batch_001_*"))
    assert "SKILL UPDATED SINCE LAST ROUND" not in (b1 / "00_round_prompt_injection.md").read_text(encoding="utf-8")

    # Simulate an older running loop whose last_seen_skill_sha256 came from an older SKILL.md
    st = loop_controller.load_state(proj, "code")
    st["last_seen_skill_sha256"] = "0" * 64
    loop_controller.save_state(proj, st)
    ev1 = b1 / "01_ev.md"
    ev1.write_text("r1 done\n", encoding="utf-8")
    assert loop_controller.main([
        "record-round", str(proj), "--loop-type", "code",
        "--verdict", "needs_targeted_fix", "--p0-count", "0", "--p1-count", "0",
        "--commit-sha", head_sha, "--evidence-file", str(ev1), "--tests-passed",
    ]) == 0
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "r2"]) == 0
    b2 = next((proj / "workflow" / "03_diagnosis").glob("batch_002_*"))
    p2_txt = (b2 / "00_round_prompt_injection.md").read_text(encoding="utf-8")
    assert "## 0.1 SKILL UPDATED SINCE LAST ROUND" in p2_txt
    assert "Strict Language Boundary" in p2_txt
    assert "Web Thread Reuse-First Decision Gate" in p2_txt
    gpt_rev_md = (REPO_ROOT / "skills" / "gpt-web-review" / "SKILL.md").read_text(encoding="utf-8")
    assert "Reuse existing thread (DEFAULT" in gpt_rev_md

    # 4. --trace-file verification and tamper detection
    dossier = b2 / "05_plan_fidelity_and_integrity_audit.md"
    dossier.write_text("# Fidelity\n- Verified\n", encoding="utf-8")
    trace = b2 / "raw_trace.jsonl"
    trace.write_text('{"prompt": "clean", "activations": 5}\n', encoding="utf-8")
    assert loop_controller.main([
        "record-fidelity-audit", str(proj),
        "--plan-compared-ok", "--no-cheating-ok", "--mechanism-active-ok",
        "--mechanism-activations", "5",
        "--baseline-beat-ok",
        "--primary-metric", "loss",
        "--method-score", "0.18",
        "--best-baseline-score", "0.25",
        "--lower-is-better",
        "--baseline-arms", "base_v1,strong_flat",
        "--dossier-file", str(dossier),
        "--trace-file", str(trace),
    ]) == 0
    assert loop_controller.main(["check-plan-fidelity", str(proj), "--before-web-review"]) == 0
    trace.write_text('{"prompt": "tampered"}\n', encoding="utf-8")
    res_bad_trace = loop_controller.evaluate_plan_fidelity_gate(proj, require_web_review=False)
    assert res_bad_trace["allowed"] is False
    assert any("plan_fidelity_trace_modified" in r for r in res_bad_trace["reasons"])

    # 5. Upgraded paper-writing-relay production invariants (compact single-read + new gates)
    paper_md = (REPO_ROOT / "skills" / "paper-writing-relay" / "SKILL.md").read_text(encoding="utf-8")
    assert len(paper_md.encode("utf-8")) < 28000
    assert "check-plan-fidelity" in paper_md
    assert "paper_full_textonly.txt" in paper_md
    assert "Pre-Submission Release Checklist" in paper_md
    assert "Figure 1" in paper_md
    audit_md = (REPO_ROOT / "skills" / "paper-writing-relay" / "references" / "audit-and-figure-protocols.md").read_text(encoding="utf-8")
    assert "token_limit_likely" in audit_md
    assert "gemini_stream_stalled" in audit_md
    assert "20–25 pages" in audit_md
    craft_md = (REPO_ROOT / "skills" / "paper-writing-relay" / "references" / "writing-craft-and-de-ai.md").read_text(encoding="utf-8")
    assert "Human WHY vs. AI HOW" in craft_md


def test_chatgpt_web_follows_tui_top_manual_override_and_profile_mapping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify ChatGPT Web honors tui-top manual_override when in Web pool, and otherwise picks highest remaining quota."""
    state_dir = tmp_path / "relay_state"
    mo_file = tmp_path / "codex_accounts" / "_router_state" / "manual_override.json"
    qc_file = tmp_path / "codex_accounts" / "_router_state" / "quota_cache.json"
    mo_file.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(daemon, "STATE_DIR", state_dir)
    monkeypatch.setattr(daemon, "JOBS_DIR", state_dir / "jobs")
    monkeypatch.setattr(daemon, "BINDINGS_FILE", state_dir / "bindings.json")
    monkeypatch.setattr(daemon, "PROFILE_COOLDOWNS_FILE", state_dir / "profile_cooldowns.json")
    monkeypatch.setattr(daemon, "PROFILE_ACCOUNTS_FILE", None)
    monkeypatch.setattr(daemon, "CODEX_MANUAL_OVERRIDE_FILE", mo_file)
    monkeypatch.setattr(daemon, "CODEX_QUOTA_CACHE_FILE", qc_file)
    daemon.ensure_state_dir()

    def _write_quota(a_used: float, b_used: float, c_used: float = 5.0, *, b_ordinary: bool = True) -> None:
        qc_file.write_text(
            json.dumps({
                "entries": {
                    "acct-a": {
                        "alias": "acct-a",
                        "email": "a@example.com",
                        "ordinary_usage_allowed": True,
                        "primary_used_pct": a_used,
                        "secondary_used_pct": None,
                        "fetched_at": time.time(),
                        "error": None,
                    },
                    "acct-b": {
                        "alias": "acct-b",
                        "email": "b@example.com",
                        "ordinary_usage_allowed": b_ordinary,
                        "primary_used_pct": b_used,
                        "secondary_used_pct": None,
                        "fetched_at": time.time(),
                        "error": None,
                    },
                    "acct-c-nonweb": {
                        "alias": "acct-c-nonweb",
                        "email": "c@example.com",
                        "ordinary_usage_allowed": True,
                        "primary_used_pct": c_used,
                        "secondary_used_pct": None,
                        "fetched_at": time.time(),
                        "error": None,
                    },
                }
            }),
            encoding="utf-8",
        )

    class _DummyWS:
        closed = False

        async def send_json(self, _obj: dict[str, Any]) -> None:
            return None

    hub = daemon.RelayHub(token="tok-manual-routing")
    now = time.time()
    # prof-a: older default Pro profile with 3 ChatGPT tabs, newer last_seen, and known 6.3 Astra Pro
    prof_a = daemon.ExtClient(
        client_id="prof-a",
        ws=_DummyWS(),  # type: ignore[arg-type]
        info={"version": "1.3.23", "astra_pro_guard": True, "client_id": "prof-a"},
        connected_at=now - 100,
        last_seen=now,
        tabs=[
            {"tab_id": 101, "site": "chatgpt", "url": "https://chatgpt.com/c/existing-conv-a", "title": "Conv A"},
            {"tab_id": 102, "site": "chatgpt", "url": "https://chatgpt.com/g/g-p-secret/c/proj-conv-a", "title": "Proj A"},
            {"tab_id": 103, "site": "chatgpt", "url": "https://chatgpt.com/", "title": "Home A"},
        ],
    )
    # prof-b: newly upgraded second Pro profile with only 1 tab and no known_models yet (affinity=1)
    prof_b = daemon.ExtClient(
        client_id="prof-b",
        ws=_DummyWS(),  # type: ignore[arg-type]
        info={"version": "1.3.23", "astra_pro_guard": True, "client_id": "prof-b"},
        connected_at=now - 200,
        last_seen=now - 50,
        tabs=[
            {"tab_id": 201, "site": "chatgpt", "url": "https://chatgpt.com/c/test-b", "title": "Test B"},
        ],
    )
    # prof-gem: Gemini profile (NOT added to ChatGPT Web pool, even though it has a stray ChatGPT tab)
    prof_gem = daemon.ExtClient(
        client_id="prof-gem",
        ws=_DummyWS(),  # type: ignore[arg-type]
        info={"version": "1.3.23", "astra_pro_guard": True, "client_id": "prof-gem"},
        connected_at=now - 150,
        last_seen=now - 10,
        tabs=[
            {"tab_id": 301, "site": "gemini", "url": "https://gemini.google.com/app/g1", "title": "Gem 1"},
            {"tab_id": 302, "site": "chatgpt", "url": "https://chatgpt.com/", "title": "No-Pro ChatGPT"},
        ],
    )
    hub.ext_clients = {"prof-a": prof_a, "prof-b": prof_b, "prof-gem": prof_gem}
    hub._rebuild_tabs()
    hub._record_profile_model("prof-a", "chatgpt", actual_model="6.3 Astra Pro", requested_model="6.3 Astra Pro", model_matches=True)
    hub._upsert_binding(
        "conv-a-alias",
        site="chatgpt",
        tab_id=101,
        thread_url="https://chatgpt.com/c/existing-conv-a",
        title="Conv A",
        model_label="6.3 Astra Pro",
        client_id="prof-a",
    )
    hub._upsert_binding(
        "proj-a-alias",
        site="chatgpt",
        tab_id=102,
        thread_url="https://chatgpt.com/g/g-p-secret/c/proj-conv-a",
        title="Proj A",
        model_label="6.3 Astra Pro",
        client_id="prof-a",
    )
    hub._upsert_binding(
        "acct-b-test",
        site="chatgpt",
        tab_id=201,
        thread_url="https://chatgpt.com/c/test-b",
        title="Test B",
        client_id="prof-b",
    )

    # 1. Map the 2 ChatGPT Web Pro profiles (and label prof-gem with chatgpt_web_enabled=False)
    res_a = hub.set_profile_account("prof-a", "acct-a", email="a@example.com")
    assert res_a["client_id"] == "prof-a"
    res_b = hub.set_profile_account("acct-b-test", "acct-b", email="b@example.com")
    assert res_b["client_id"] == "prof-b"
    hub.set_profile_account("prof-gem", "acct-c-nonweb", email="c@example.com", chatgpt_web_enabled=False)
    assert (state_dir / "profile_accounts.json").is_file()

    # Reload into a fresh hub to prove persistence
    hub_reloaded = daemon.RelayHub(token="tok-manual-routing")
    assert hub_reloaded.profile_accounts["prof-a"]["alias"] == "acct-a"
    assert hub_reloaded.profile_accounts["prof-b"]["alias"] == "acct-b"
    assert hub_reloaded.profile_accounts["prof-gem"]["chatgpt_web_enabled"] is False

    # Without quota_cache or manual_override, prof-a wins (known 6.3 Astra Pro + more tabs)
    assert hub._pick_client(site="chatgpt", preferred_model="6.3 Astra Pro").client_id == "prof-a"

    # 2. Core principle: in AUTO mode, whichever eligible ChatGPT Web account has MORE remaining quota wins!
    #    acct-b has 91% remaining vs acct-a 32% remaining; acct-c has 95% but is NOT in ChatGPT Web pool!
    _write_quota(a_used=68.0, b_used=9.0, c_used=5.0)
    assert hub._pick_client(site="chatgpt", preferred_model="6.3 Astra Pro").client_id == "prof-b"
    assert hub.find_alternate_profiles("chatgpt", preferred_model="6.3 Astra Pro")[0] == "prof-b"
    snap_auto = hub.status_snapshot()
    assert snap_auto["chatgpt_web_routing"]["account_alias"] == "acct-b"
    assert snap_auto["chatgpt_web_routing"]["quota_remaining_pct"] == 91.0
    assert "highest_remaining_quota" in snap_auto["chatgpt_web_routing"]["reason"]

    # Flip quota: acct-a now has 90% remaining vs acct-b 25% -> prof-a wins immediately!
    _write_quota(a_used=10.0, b_used=75.0, c_used=5.0)
    assert hub._pick_client(site="chatgpt", preferred_model="6.3 Astra Pro").client_id == "prof-a"

    # When ordinary_usage_allowed=False on acct-b, its effective remaining drops to 0.0% so acct-a (32%) wins!
    _write_quota(a_used=68.0, b_used=9.0, b_ordinary=False)
    assert hub._pick_client(site="chatgpt", preferred_model="6.3 Astra Pro").client_id == "prof-a"

    # 3. Core principle: when tui-top pins an account NOT added to ChatGPT Web (e.g. acct-c-nonweb),
    #    even in strict mode, ChatGPT Web falls back to the highest-remaining eligible ChatGPT Web account!
    _write_quota(a_used=68.0, b_used=9.0, c_used=5.0)
    for mo_mode in ("priority", "strict"):
        mo_file.write_text(
            json.dumps({
                "pin_id": f"pin-nonweb-{mo_mode}",
                "alias": "acct-c-nonweb",
                "email": "c@example.com",
                "mode": mo_mode,
                "transition": "next-gap",
                "set_at": now,
                "expires_at": None,
            }),
            encoding="utf-8",
        )
        assert hub.get_active_manual_override("chatgpt")["active_for_chatgpt_web"] is False
        assert hub._pick_client(site="chatgpt", preferred_model="6.3 Astra Pro").client_id == "prof-b"
        snap_fb = hub.status_snapshot()
        assert snap_fb["chatgpt_web_routing"]["account_alias"] == "acct-b"
        assert "highest_remaining_quota" in snap_fb["chatgpt_web_routing"]["reason"]

    # Also test completely unmapped tui-top alias (e.g. brand-new CLI-only account)
    mo_file.write_text(
        json.dumps({"alias": "cli-only-acct", "email": "cli@example.com", "mode": "priority", "expires_at": None}),
        encoding="utf-8",
    )
    assert hub._pick_client(site="chatgpt", preferred_model="6.3 Astra Pro").client_id == "prof-b"

    # 4. Active tui-top manual_override pinning an eligible ChatGPT Web account (acct-a with 32% < acct-b 91%)
    #    STILL honors the operator's explicit manual choice while acct-a has free quota remaining!
    mo_file.write_text(
        json.dumps({
            "pin_id": "pin-a",
            "alias": "acct-a",
            "email": "a@example.com",
            "mode": "priority",
            "transition": "next-gap",
            "set_at": now,
            "expires_at": None,
        }),
        encoding="utf-8",
    )
    assert hub._pick_client(site="chatgpt", preferred_model="6.3 Astra Pro").client_id == "prof-a"

    # 4b. When pinned acct-a runs out of free quota (0% in quota_cache OR active quota_exhausted.json hold),
    #     ChatGPT Web in priority mode MUST automatically switch to acct-b!
    _write_quota(a_used=100.0, b_used=9.0, c_used=5.0)
    assert hub.get_active_manual_override("chatgpt")["matched_quota_exhausted"] is True
    assert hub.get_active_manual_override("chatgpt")["active_for_chatgpt_web"] is False
    assert hub._pick_client(site="chatgpt", preferred_model="6.3 Astra Pro").client_id == "prof-b"
    snap_ex = hub.status_snapshot()
    assert snap_ex["chatgpt_web_routing"]["account_alias"] == "acct-b"
    assert "quota exhausted" in snap_ex["chatgpt_web_routing"]["reason"]

    # Also verify active quota_exhausted.json hold triggers instant spillover even before quota_cache refreshes
    _write_quota(a_used=68.0, b_used=9.0, c_used=5.0)
    ex_file = qc_file.parent / "quota_exhausted.json"
    ex_file.write_text(json.dumps({"acct-a": {"until": time.time() + 180.0}}), encoding="utf-8")
    assert hub._pick_client(site="chatgpt", preferred_model="6.3 Astra Pro").client_id == "prof-b"
    ex_file.unlink()
    assert hub._pick_client(site="chatgpt", preferred_model="6.3 Astra Pro").client_id == "prof-a"

    # Pin acct-b (mode=priority) and verify status_snapshot + isolation invariants
    mo_file.write_text(
        json.dumps({
            "pin_id": "pin-1",
            "alias": "acct-b",
            "email": "b@example.com",
            "mode": "priority",
            "transition": "next-gap",
            "set_at": now,
            "expires_at": None,
            "note": "Switched from tui-top",
        }),
        encoding="utf-8",
    )

    snap = hub.status_snapshot()
    assert snap["manual_override"]["alias"] == "acct-b"
    assert snap["manual_override"]["matched_client_id"] == "prof-b"
    assert snap["manual_override"]["active_for_chatgpt_web"] is True
    by_cid = {p["client_id"]: p for p in snap["connected_profiles"]}
    assert by_cid["prof-b"]["account_alias"] == "acct-b"
    assert by_cid["prof-b"]["quota_remaining_pct"] == 91.0
    assert by_cid["prof-b"]["manual_override_active"] is True
    assert by_cid["prof-a"]["account_alias"] == "acct-a"
    assert by_cid["prof-a"]["quota_remaining_pct"] == 32.0
    assert by_cid["prof-a"]["manual_override_active"] is False

    # Existing bound specific /c/... thread on prof-a MUST stay on prof-a (never cross-account 404!)
    existing_target = hub.resolve_target({"alias": "conv-a-alias"})
    assert hub._pick_client(target=existing_target, site="chatgpt", preferred_model="6.3 Astra Pro").client_id == "prof-a"

    # Gemini routing MUST remain completely unaffected by ChatGPT manual_override
    assert hub._pick_client(site="gemini").client_id == "prof-gem"
    assert hub.get_active_manual_override("gemini") is None

    # 5. Priority mode spills over cleanly when prof-b is in cooldown OR proven missing 6.3 Astra Pro
    hub.mark_profile_cooldown("prof-b", "chatgpt", reason="test_cd", duration_sec=600)
    assert hub._pick_client(site="chatgpt", preferred_model="6.3 Astra Pro").client_id == "prof-a"
    hub.clear_profile_cooldown("prof-b", "chatgpt")
    assert hub._pick_client(site="chatgpt", preferred_model="6.3 Astra Pro").client_id == "prof-b"

    hub._record_profile_model("prof-b", "chatgpt", actual_model="6.2 Extra High", requested_model="6.3 Astra Pro", model_matches=False)
    assert hub._pick_client(site="chatgpt", preferred_model="6.3 Astra Pro").client_id == "prof-a"

    # Re-mapping prof-b clears cached missing-model bit so newly upgraded account gets picked again
    hub.set_profile_account("prof-b", "acct-b", email="b@example.com")
    assert hub._pick_client(site="chatgpt", preferred_model="6.3 Astra Pro").client_id == "prof-b"

    # 6. Strict mode keeps an eligible ChatGPT Web profile pinned even under cooldown
    mo_file.write_text(
        json.dumps({"alias": "acct-b", "email": "b@example.com", "mode": "strict", "expires_at": None}),
        encoding="utf-8",
    )
    hub.mark_profile_cooldown("prof-b", "chatgpt", reason="strict_test", duration_sec=600)
    assert hub._pick_client(site="chatgpt", preferred_model="6.3 Astra Pro").client_id == "prof-b"
    hub.clear_profile_cooldown("prof-b", "chatgpt")

    # 7. Rollover behavior when tui-top pins non-web account (falls back to highest remaining quota = prof-b):
    #    - Standard /c/... thread shifts cleanly onto highest-remaining prof-b
    #    - Private /g/g-p-.../c/... ChatGPT Project stays on owning prof-a (unless switch_profile=True)
    mo_file.write_text(
        json.dumps({"alias": "acct-c-nonweb", "email": "c@example.com", "mode": "priority", "expires_at": None}),
        encoding="utf-8",
    )
    rpc_calls: list[tuple[str, str, dict[str, Any]]] = []

    async def _fake_rpc(action: str, params: dict[str, Any], *, timeout: float = 30.0, client: Any = None) -> dict[str, Any]:
        cid = client.client_id if client else "?"
        rpc_calls.append((action, cid, dict(params)))
        return {
            "ok": True,
            "site": params.get("site") or "chatgpt",
            "tab_id": 900 + len(rpc_calls),
            "url": params.get("url") or "https://chatgpt.com/",
            "title": "New Chat",
            "model_label": "6.3 Astra Pro",
            "model_matches": True,
        }

    monkeypatch.setattr(hub, "rpc_extension", _fake_rpc)

    async def _run_rollovers() -> None:
        r_std = await hub.rollover_alias("conv-a-alias", expected_model="6.3 Astra Pro")
        assert r_std["ok"] is True and r_std["client_id"] == "prof-b"
        assert rpc_calls[-1][1] == "prof-b" and rpc_calls[-1][2]["url"] == "https://chatgpt.com/"

        r_proj = await hub.rollover_alias("proj-a-alias", expected_model="6.3 Astra Pro")
        assert r_proj["ok"] is True and r_proj["client_id"] == "prof-a"
        assert rpc_calls[-1][1] == "prof-a" and rpc_calls[-1][2]["url"] == "https://chatgpt.com/g/g-p-secret/project"

        # New thread also lands on highest-remaining prof-b
        r_new = await hub.create_and_bind_thread(site="chatgpt", alias="brand-new-gpt")
        assert r_new["ok"] is True and r_new["client_id"] == "prof-b"

    asyncio.run(_run_rollovers())

    # 8. Expired manual_override is ignored -> falls back to highest-remaining quota (flip to acct-a 90% > acct-b 25%)
    _write_quota(a_used=10.0, b_used=75.0)
    mo_file.write_text(
        json.dumps({"alias": "acct-b", "email": "b@example.com", "mode": "priority", "expires_at": now - 60}),
        encoding="utf-8",
    )
    assert hub.get_active_manual_override("chatgpt") is None
    assert hub._pick_client(site="chatgpt", preferred_model="6.3 Astra Pro").client_id == "prof-a"

    # 9. Clear profile mapping removes entry cleanly
    clr = hub.set_profile_account("prof-b", clear=True)
    assert clr["cleared"] is True and "prof-b" not in hub.profile_accounts


def test_brain_artifact_repo_context_fail_closed_and_provenance_gates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify daemon fails closed on brain/ artifact sends lacking repo_dir & repo URL,
    and verify ROADMAP provenance + check-web-package catch all 4 compaction-amnesia omissions."""
    import subprocess

    # 1. Prepare a demo Git project with origin remote + ORIGIN_GENESIS.md + early notes
    proj = tmp_path / "demo_project"
    proj.mkdir()
    (proj / "md").mkdir()
    (proj / "md" / "initial_notes.md").write_text("# Early brainstorm\n", encoding="utf-8")
    (proj / "paper").mkdir()
    genesis = proj / "paper" / "ORIGIN_GENESIS.md"
    genesis.write_text("# Origin Genesis\nSparks 1-4 from initial conception.\n", encoding="utf-8")

    def _git(*args: str) -> str:
        r = subprocess.run(["git", "-C", str(proj), *args], capture_output=True, text=True, check=True)
        return r.stdout.strip()

    _git("init", "-q")
    _git("config", "user.email", "tester@example.com")
    _git("config", "user.name", "Tester")
    _git("remote", "add", "origin", "https://github.com/demo-org/demo-research.git")
    _git("add", ".")
    _git("commit", "-q", "-m", "initial commit")
    branch = _git("rev-parse", "--abbrev-ref", "HEAD")
    head_full = _git("rev-parse", "HEAD")

    # 2. Fake Antigravity brain/ artifact directory containing a plan with ZERO repo URL
    brain_dir = tmp_path / ".gemini" / "antigravity" / "brain" / "conv-1234"
    brain_dir.mkdir(parents=True)
    brain_plan = brain_dir / "new_plan.md"
    brain_plan.write_text(
        "# Decoupled Plan\n\nWe mine Bilibili dashcam clips (Bilibili source) and compare against BaselineX.\n",
        encoding="utf-8",
    )
    brain_out = brain_dir / "reviews" / "reply.md"

    # 2a. Daemon fail-closed guard MUST reject brain/ artifact send with omitted repo_dir and no repo URL
    with pytest.raises(ValueError, match="Refusing to send artifact/scratch document"):
        daemon.validate_repo_context_guard(
            prompt="Please critique this fresh research plan in extreme detail.",
            md_files=[str(brain_plan)],
            output_md=str(brain_out),
            explicit_repo_dir=None,
            repo_context=None,
            include_repo_context=True,
            has_attachments=True,
            review_root=None,
        )

    # 2b. Explicit invalid non-git repo_dir without repo URL MUST also fail closed
    not_git = tmp_path / "plain_dir"
    not_git.mkdir()
    with pytest.raises(ValueError, match="Explicit repo_dir="):
        daemon.validate_repo_context_guard(
            prompt="Please critique this plan.",
            md_files=[str(brain_plan)],
            output_md=str(brain_out),
            explicit_repo_dir=str(not_git),
            repo_context=None,
            include_repo_context=True,
            has_attachments=True,
            review_root=None,
        )

    # 2c. Explicit opt-out (include_repo_context=False) allows genuinely non-repository brain/ docs
    assert (
        daemon.validate_repo_context_guard(
            prompt="Personal note review.",
            md_files=[str(brain_plan)],
            output_md=str(brain_out),
            explicit_repo_dir=None,
            repo_context=None,
            include_repo_context=False,
            has_attachments=True,
            review_root=None,
        )
        is None
    )

    # 2d. Passing valid repo_dir injects repo context and returns unpushed warning until pushed
    p_inj, ctx_inj, did_inj = daemon.maybe_prepend_repo_context(
        "Please critique this fresh research plan.",
        candidate_paths=[str(proj), str(brain_plan), str(brain_out)],
        has_attachments=True,
        enabled=True,
    )
    assert did_inj is True and ctx_inj and ctx_inj["repo_url"] == "https://github.com/demo-org/demo-research"
    warn_unpushed = daemon.validate_repo_context_guard(
        prompt=p_inj,
        md_files=[str(brain_plan)],
        output_md=str(brain_out),
        explicit_repo_dir=str(proj),
        repo_context=ctx_inj,
        include_repo_context=True,
        has_attachments=True,
        review_root=None,
    )
    assert warn_unpushed and "ahead of origin" in warn_unpushed

    # Sync remote tracking ref -> warning clears
    _git("update-ref", f"refs/remotes/origin/{branch}", head_full)
    p_inj2, ctx_inj2, _ = daemon.maybe_prepend_repo_context(
        "Please critique this fresh research plan.",
        candidate_paths=[str(proj), str(brain_plan)],
        has_attachments=True,
        enabled=True,
    )
    assert (
        daemon.validate_repo_context_guard(
            prompt=p_inj2,
            md_files=[str(brain_plan)],
            output_md=str(brain_out),
            explicit_repo_dir=str(proj),
            repo_context=ctx_inj2,
            include_repo_context=True,
            has_attachments=True,
            review_root=None,
        )
        is None
    )

    # 2e. Brain/ doc that explicitly contains a GitHub URL inside the attached Markdown is allowed
    brain_plan_with_url = brain_dir / "plan_with_url.md"
    brain_plan_with_url.write_text(
        "# Plan\nRepo: https://github.com/demo-org/demo-research\n",
        encoding="utf-8",
    )
    assert (
        daemon.validate_repo_context_guard(
            prompt="Please critique the attached plan.",
            md_files=[str(brain_plan_with_url)],
            output_md=str(brain_out),
            explicit_repo_dir=None,
            repo_context=None,
            include_repo_context=True,
            has_attachments=True,
            review_root=None,
        )
        is None
    )

    # 3. workflow_init auto-populates ROADMAP.md with GitHub repo URL + discovered ORIGIN_GENESIS.md
    import loop_controller
    import workflow_init

    discovered = workflow_init.discover_origin_docs(proj)
    assert discovered and discovered[0] == "paper/ORIGIN_GENESIS.md"
    assert "md/initial_notes.md" in discovered

    rc_init = workflow_init.main(["init", str(proj)])
    assert rc_init == 0
    roadmap_text = (proj / "workflow" / "ROADMAP.md").read_text(encoding="utf-8")
    assert "https://github.com/demo-org/demo-research" in roadmap_text
    assert "paper/ORIGIN_GENESIS.md" in roadmap_text
    assert "External Data / Video / Benchmark URLs" in roadmap_text

    # 4. loop_controller.inspect_roadmap_provenance flags unfilled placeholders & injects Section 0.2
    prov = loop_controller.inspect_roadmap_provenance(proj)
    assert prov["exists"] is True and prov["has_repo_url"] is True
    assert prov["ok"] is False and len(prov["unfilled_placeholders"]) >= 3

    rc_cfg = loop_controller.main(["configure", str(proj), "--loop-type", "code", "--max-rounds", "5"])
    assert rc_cfg == 0
    st = json.loads((proj / "workflow" / "loop_state_code.json").read_text(encoding="utf-8"))
    inj_md = loop_controller.build_round_prompt_injection(
        proj,
        st,
        round_num=1,
        batch_info={"stage": "03_diagnosis", "batch_name": "batch_001_test", "paths": {"batch_dir": str(proj / "workflow")}},
    )
    assert "ACTION REQUIRED — Populate Missing `workflow/ROADMAP.md` Provenance Anchors" in inj_md

    # 5. check-web-package catches all 4 omissions on the bad brain/ plan (exit 2)
    bad_res = loop_controller.evaluate_web_package_preflight(
        proj,
        docs=[str(brain_plan)],
        fresh_thread=True,
        require_pushed=True,
    )
    assert bad_res["allowed"] is False
    joined_bad = "\n".join(bad_res["blocking_issues"])
    assert "doc_in_scratch_artifact_dir" in joined_bad
    assert "missing_repo_url_in_package" in joined_bad
    assert "external_source_missing_url (bilibili)" in joined_bad
    assert "missing_origin_conception_arc" in joined_bad

    # 6. Once plan is saved inside the Git repo with all verbatim anchors, check-web-package passes (exit 0)
    good_dir = proj / "workflow" / "02_plan"
    good_dir.mkdir(parents=True, exist_ok=True)
    good_plan = good_dir / "complete_plan.md"
    good_plan.write_text(
        "# Complete Research Plan\n\n"
        "- Repo: https://github.com/demo-org/demo-research (branch main)\n"
        "- Video source: Bilibili channel https://space.bilibili.com/123456 (Bilibili dashcam clips)\n\n"
        "## Original Conception & Evolution Arc\n"
        "Evolved from Sparks 1-4 in paper/ORIGIN_GENESIS.md.\n\n"
        "## Prior-Work Contrasts\n"
        "- BaselineX (https://arxiv.org/abs/2501.00001): mechanism X; limitation Y; our delta Z.\n",
        encoding="utf-8",
    )
    good_res = loop_controller.evaluate_web_package_preflight(
        proj,
        docs=[str(good_plan)],
        fresh_thread=True,
        require_pushed=True,
    )
    assert good_res["allowed"] is True, good_res
    assert loop_controller.main(["check-web-package", str(proj), "--doc", str(good_plan), "--fresh-thread"]) == 0
    assert loop_controller.main(["check-web-package", str(proj), "--doc", str(brain_plan), "--fresh-thread"]) == 2

    # 7. Verify skill docs & MCP tool schema carry the provenance & brain/ guardrails
    gpt_skill = (REPO_ROOT / "skills" / "gpt-web-review" / "SKILL.md").read_text(encoding="utf-8")
    assert "Compaction-Recovery" in gpt_skill and "Anti-Name-Drop" in gpt_skill and "check-web-package" in gpt_skill
    wf_skill = (REPO_ROOT / "skills" / "research-relay-workflow" / "SKILL.md").read_text(encoding="utf-8")
    assert "Fresh-Thread & Major-Plan Provenance Gate" in wf_skill and "check-web-package" in wf_skill
    codex_reviews = (REPO_ROOT / "skills" / "skills-codex" / "research-relay-workflow" / "references" / "reviews.md").read_text(encoding="utf-8")
    assert "check-web-package" in codex_reviews
    mcp_src = (REPO_ROOT / "mcp-servers" / "web-md-relay" / "mcp_server.py").read_text(encoding="utf-8")
    assert "include_repo_context=false" in mcp_src and ".gemini/antigravity/brain/" in mcp_src


def test_tier_l_milestone_cap_blocks_fourth_wave_preserves_parallel_scouts_and_allows_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify per-milestone distinct-code-state Tier-L audit cap (=3):
    - Parallel read-only audits/scouts on the SAME code state share 1 wave (even when writing under workflow/).
    - Explicit `--role scout` never consumes Tier-L budget even across code edits.
    - 4th distinct code-state Tier-L read-only audit fails closed (exit 2, tier_l_audit_cap_exceeded).
    - Explicit human `--allow-tier-l-override` permits an audited override and records the rationale.
    - Advancing to a new round resets the wave counter cleanly to 0/3.
    """
    import codex_routed_bin
    import loop_controller

    proj = tmp_path / "tier_l_cap_proj"
    proj.mkdir()
    src = proj / "model.py"
    src.write_text("VALUE = 1\n", encoding="utf-8")

    monkeypatch.setenv("CODEX_ROUTER_DISABLED", "1")
    monkeypatch.setattr(
        codex_routed_bin,
        "run_supervised_codex",
        lambda *a, **kw: (0, None),
    )

    assert loop_controller.main([
        "configure", str(proj), "--loop-type", "code", "--max-tier-l-audits", "3",
    ]) == 0
    capsys.readouterr()
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "m1", "--skip-codex-probe"]) == 0
    capsys.readouterr()

    # Wave 1: two parallel read-only runs on the SAME code state (plus writing workflow/ report) -> still 1 wave!
    assert loop_controller.main([
        "run-codex", str(proj), "--loop-type", "code", "--sandbox", "read-only", "--prompt", "audit pass 1a",
    ]) == 0
    (proj / "workflow" / "scratch_scout.md").write_text("report a\n", encoding="utf-8")
    assert loop_controller.main([
        "run-codex", str(proj), "--loop-type", "code", "--sandbox", "read-only", "--prompt", "audit pass 1b",
    ]) == 0
    capsys.readouterr()
    st1 = loop_controller.load_state(proj, "code")
    b1 = loop_controller.evaluate_tier_l_audit_budget(st1)
    assert b1["waves_used"] == 1 and b1["cap"] == 3 and b1["cap_reached"] is False
    assert b1["waves"][0]["runs"] == 2

    # Wave 2: edit code file -> counts as Pass 2/3 and emits diff-only guidance
    src.write_text("VALUE = 2\n# pass 2 fix\n", encoding="utf-8")
    assert loop_controller.main([
        "run-codex", str(proj), "--loop-type", "code", "--sandbox", "read-only", "--prompt", "audit pass 2",
    ]) == 0
    err2 = capsys.readouterr().err
    assert "Pass 2/3" in err2 and "diff-only" in err2

    # Explicit `--role scout` on a changed file MUST NOT consume Tier-L wave budget
    src.write_text("VALUE = 25\n# scout check\n", encoding="utf-8")
    assert loop_controller.main([
        "run-codex", str(proj), "--loop-type", "code", "--sandbox", "read-only", "--role", "scout",
        "--prompt", "parallel scout",
    ]) == 0
    capsys.readouterr()
    assert loop_controller.evaluate_tier_l_audit_budget(loop_controller.load_state(proj, "code"))["waves_used"] == 2

    # Wave 3 (FINAL): edit code file -> counts as Pass 3/3 and marks cap_reached=True
    src.write_text("VALUE = 3\n# pass 3 fix\n", encoding="utf-8")
    assert loop_controller.main([
        "run-codex", str(proj), "--loop-type", "code", "--sandbox", "read-only", "--prompt", "audit pass 3",
    ]) == 0
    err3 = capsys.readouterr().err
    assert "FINAL Pass 3/3" in err3
    b3 = loop_controller.evaluate_tier_l_audit_budget(loop_controller.load_state(proj, "code"))
    assert b3["waves_used"] == 3 and b3["cap_reached"] is True and b3["remaining_waves"] == 0

    # Wave 4: another code edit -> BLOCKED fail-closed (exit 2) with tier_l_audit_cap_exceeded!
    src.write_text("VALUE = 4\n# pass 4 attempt\n", encoding="utf-8")
    rc4 = loop_controller.main([
        "run-codex", str(proj), "--loop-type", "code", "--sandbox", "read-only", "--prompt", "audit pass 4",
    ])
    err4 = capsys.readouterr().err
    assert rc4 == 2
    assert "tier_l_audit_cap_exceeded" in err4
    assert "TIER_L_CAP_REACHED" in err4

    # Human explicit override succeeds and records override_reason
    rc4_ov = loop_controller.main([
        "run-codex", str(proj), "--loop-type", "code", "--sandbox", "read-only",
        "--allow-tier-l-override", "Human approved one final check",
        "--prompt", "audit pass 4 override",
    ])
    capsys.readouterr()
    assert rc4_ov == 0
    st4 = loop_controller.load_state(proj, "code")
    assert st4["tier_l_audit_tracker"]["waves"][-1]["override_reason"] == "Human approved one final check"

    # Closing Round 1 and opening Round 2 resets Tier-L wave counter cleanly to 0/3
    assert loop_controller.main([
        "record-round", str(proj), "--loop-type", "code",
        "--verdict", "milestone_passed", "--p0-count", "0", "--p1-count", "0",
    ]) == 0
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "m2", "--skip-codex-probe"]) == 0
    capsys.readouterr()
    b_next = loop_controller.evaluate_tier_l_audit_budget(loop_controller.load_state(proj, "code"))
    assert b_next["waves_used"] == 0 and b_next["cap_reached"] is False


def test_rotating_whack_a_mole_new_p0_ids_trip_tier_l_cap_and_unlock_three_referee_action(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Verify closing old P0s while minting brand-new P0 IDs each round still trips the 3-pass
    milestone cap (`rotating_new_p0_whack_a_mole` + `tier_l_milestone_cap_exceeded` + `strategic_fork`),
    switches check-three-referee from FIX_P0_FIRST to TIER_L_CAP_REACHED_ESCALATE_OR_TRIAGE,
    and injects the Scientific P0 Threat-Model Boundary into prompt packs and skills."""
    import loop_controller

    proj = tmp_path / "whack_a_mole_proj"
    proj.mkdir()
    assert loop_controller.main([
        "configure", str(proj), "--loop-type", "code", "--remind-after-rounds", "0", "--max-rounds", "10",
    ]) == 0
    capsys.readouterr()

    # Round 1: prompt injection carries Scientific P0 Threat-Model Boundary & Hard Tier-L Audit Cap
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "r1", "--skip-codex-probe"]) == 0
    nr1 = json.loads(capsys.readouterr().out)
    ptxt1 = Path(nr1["prompt_injection_md"]).read_text(encoding="utf-8")
    assert "Scientific P0 Threat-Model Boundary" in ptxt1
    assert "MAX `P2`" in ptxt1
    assert "Hard Tier-L Audit Cap" in ptxt1

    assert loop_controller.main([
        "record-round", str(proj), "--loop-type", "code",
        "--verdict", "needs_targeted_fix", "--p0-count", "2", "--p1-count", "0",
        "--open-issues-json", json.dumps([
            {"id": "R1-P0-01", "severity": "P0", "summary": "missing horizon clamp"},
            {"id": "R1-P0-02", "severity": "P0", "summary": "wrong metric denominator"},
        ]),
    ]) == 0
    r1 = json.loads(capsys.readouterr().out)
    assert r1["p0_escalation"]["stage"] == "normal"

    # Round 2: close ALL R1 P0s, mint brand-new R2-P0-01 -> triggers rotating_new_p0_whack_a_mole!
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "r2", "--skip-codex-probe"]) == 0
    capsys.readouterr()
    assert loop_controller.main([
        "record-round", str(proj), "--loop-type", "code",
        "--verdict", "needs_targeted_fix", "--p0-count", "1", "--p1-count", "0",
        "--resolved-id", "R1-P0-01", "--resolved-id", "R1-P0-02",
        "--open-issues-json", json.dumps([
            {"id": "R2-P0-01", "severity": "P0", "summary": "unrelated field mismatch in synthetic json"},
        ]),
    ]) == 0
    r2 = json.loads(capsys.readouterr().out)
    assert r2["p0_escalation"]["stage"] == "codex_astra_ultra"
    assert "rotating_new_p0_whack_a_mole" in r2["p0_escalation"]["triggers"]
    assert r2["status"] == "active"

    # Round 3: close R2-P0-01, mint brand-new R3-P0-01 -> trips milestone cap & architectural_escalation pause!
    assert loop_controller.main(["next-round", str(proj), "--loop-type", "code", "--slug", "r3", "--skip-codex-probe"]) == 0
    capsys.readouterr()
    assert loop_controller.main([
        "record-round", str(proj), "--loop-type", "code",
        "--verdict", "needs_targeted_fix", "--p0-count", "1", "--p1-count", "0",
        "--resolved-id", "R2-P0-01",
        "--open-issues-json", json.dumps([
            {"id": "R3-P0-01", "severity": "P0", "summary": "another freshly minted compact summary probe"},
        ]),
    ]) == 0
    r3 = json.loads(capsys.readouterr().out)
    esc3 = r3["p0_escalation"]
    assert esc3["stage"] == "architectural_escalation"
    assert esc3["trigger_strategic_fork"] is True
    assert "rotating_new_p0_whack_a_mole" in esc3["triggers"]
    assert "tier_l_milestone_cap_exceeded" in esc3["triggers"]
    assert r3["status"] == "paused"
    assert r3["should_continue"] is False

    # check-three-referee MUST NOT push Neon back into FIX_P0_FIRST once cap/escalation tripped!
    gate = loop_controller.evaluate_three_referee_gate(proj, loop_type="code")
    assert gate["allowed"] is False
    assert gate["recommended_fixer"] == "architectural_escalation"
    assert "TIER_L_CAP_REACHED_ESCALATE_OR_TRIAGE" in gate["next_action"]
    assert "FIX_P0_FIRST" not in gate["next_action"]

    # status surfaces tier_l_budget cleanly
    assert loop_controller.main(["status", str(proj), "--loop-type", "code"]) == 0
    st_out = json.loads(capsys.readouterr().out)
    assert st_out["tier_l_budget"]["cap"] == 3
    assert st_out["tier_l_budget"]["trailing_p0_rounds"] == 3

    # Skill parity across main SKILL.md, ops reference, and Codex skill mirrors
    wf_skill = (REPO_ROOT / "skills" / "research-relay-workflow" / "SKILL.md").read_text(encoding="utf-8")
    assert "Scientific P0 Threat-Model Boundary" in wf_skill
    assert "max_tier_l_audits_per_milestone = 3" in wf_skill
    ops_ref = (REPO_ROOT / "skills" / "research-relay-workflow" / "references" / "ops-and-cli-reference.md").read_text(encoding="utf-8")
    assert "--role scout" in ops_ref and "--max-tier-l-audits 3" in ops_ref
    codex_skill = (REPO_ROOT / "skills" / "skills-codex" / "research-relay-workflow" / "SKILL.md").read_text(encoding="utf-8")
    assert "Tier-L" in codex_skill and "P2" in codex_skill
    codex_rev = (REPO_ROOT / "skills" / "skills-codex" / "research-relay-workflow" / "references" / "reviews.md").read_text(encoding="utf-8")
    assert "≤3 轮/里程碑" in codex_rev and "科研 P0 威胁边界" in codex_rev






















