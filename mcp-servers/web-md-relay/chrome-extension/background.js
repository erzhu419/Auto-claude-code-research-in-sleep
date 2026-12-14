/* MV3 Service Worker for ARIS Web MD Relay.
 *
 * Maintains a persistent localhost WebSocket to the local relay daemon,
 * manages background-tab job execution without ever stealing window/tab focus,
 * and alerts the user via Chrome notifications ONLY when human action is needed
 * (login / verification) or a long job finishes.
 */

importScripts("chatgpt_model.js");

const DEFAULT_PORT = 18765;
const EXT_VERSION = (chrome.runtime.getManifest && chrome.runtime.getManifest().version) || "1.3.1";
const SITE_HOME = {
  chatgpt: "https://chatgpt.com/",
  gemini: "https://gemini.google.com/app",
};

let ws = null;
let wsConnected = false;
let wsConnectInFlight = false;
let lastPongAt = 0;
let pingTimer = null;
let reconnectTimer = null;
let cachedBindings = {};
let cachedProfileId = "";
const activeJobs = new Map(); // job_id -> { cancelled, tabId, site }

// ─── 100% Silent Attachment Capture (Zero Save-As, Zero Download Bubble) ────
// Strategy:
//   1. Temporarily suppress Chrome's download UI (`downloads.setUiOptions({ enabled: false })`)
//      during the short capture window so the top-right download bubble never interrupts the user.
//   2. Install a reversible MAIN-world interceptor on `HTMLAnchorElement.prototype.click` and
//      `window.open` so when ChatGPT's "下载文件" button generates a signed URL / blob URL,
//      we capture `{url, filename}` BEFORE Chrome's download manager ever opens a dialog!
//   3. Belt-and-suspenders: if a download still reaches `chrome.downloads.onCreated` during the
//      capture window, cancel + erase it immediately and grab its URL.
//   4. Fetch the captured URL bytes silently in memory (via tab fetch for same-origin/blob or
//      SW fetch for signed CDN URLs) and send base64 straight over localhost WebSocket to daemon.py.

let activeDownloadCapture = null;
let downloadCaptureLock = Promise.resolve();

function sanitizeDownloadName(raw) {
  const base = String(raw || "attachment")
    .split(/[\\/]/)
    .pop()
    .replace(/[<>:"|?*\x00-\x1f]/g, "_")
    .trim();
  return base || "attachment";
}

function filenameFromHeadersOrUrl(url, contentDisposition, fallbackHint) {
  if (contentDisposition) {
    const mStar = contentDisposition.match(/filename\*\s*=\s*(?:UTF-8''|utf-8'')([^;\r\n]+)/i);
    if (mStar) {
      try {
        return sanitizeDownloadName(decodeURIComponent(mStar[1].replace(/^["']|["']$/g, "")));
      } catch (_e) {}
    }
    const mPlain = contentDisposition.match(/filename\s*=\s*"?([^";\r\n]+)"?/i);
    if (mPlain) return sanitizeDownloadName(mPlain[1]);
  }
  if (fallbackHint) {
    const cleanHint = fallbackHint
      .replace(/^打开\s+/, "")
      .replace(/\s+的预览$/, "")
      .replace(/^Preview\s+/i, "")
      .trim();
    if (cleanHint && /\.[a-z0-9]{1,8}$/i.test(cleanHint)) {
      return sanitizeDownloadName(cleanHint);
    }
  }
  try {
    const u = new URL(url);
    const rscd = u.searchParams.get("rscd") || u.searchParams.get("response-content-disposition") || "";
    if (rscd) {
      const m = rscd.match(/filename\*?=(?:UTF-8'')?"?([^";]+)/i);
      if (m) return sanitizeDownloadName(decodeURIComponent(m[1]));
    }
    const seg = u.pathname.split("/").filter(Boolean).pop();
    if (seg && seg.includes(".")) return sanitizeDownloadName(decodeURIComponent(seg));
  } catch (_e) {}
  return "attachment.bin";
}

function arrayBufferToBase64(buf) {
  return uint8ToBase64(new Uint8Array(buf));
}

function uint8ToBase64(bytes) {
  let binary = "";
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
  }
  return btoa(binary);
}

function base64ToUint8(b64) {
  const bin = atob(b64 || "");
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

async function stageAttachmentsIfNeeded(tabId, rawAttachments, jobId, emit, tabInfo) {
  const atts = Array.isArray(rawAttachments) ? rawAttachments : [];
  if (!atts.length) return { attachments: [], transferId: null };

  const totalBytes = atts.reduce((acc, a) => acc + (Number(a.sizeBytes) || 0), 0);
  const hasExternalRef = atts.some((a) => Boolean(a.attId));
  if (!hasExternalRef && totalBytes <= 6 * 1024 * 1024) {
    return { attachments: atts, transferId: null };
  }

  const cfg = await loadConfig();
  const transferId = `tx_${jobId}_${Date.now()}`;
  const CHUNK_BYTES = 4 * 1024 * 1024; // 4 MB raw (~5.3 MB base64, well below Chrome 64 MiB IPC limit)
  const stubs = [];

  for (let idx = 0; idx < atts.length; idx++) {
    const att = atts[idx];
    const mb = ((Number(att.sizeBytes) || 0) / (1024 * 1024)).toFixed(1);
    emit({
      event: "progress",
      state: "sending",
      detail: `Streaming attachment ${idx + 1}/${atts.length} (${att.name}, ${mb} MB) to browser tab`,
      tab_id: tabId,
      site: tabInfo.site,
      thread_url: tabInfo.url,
    });

    let bytes;
    if (att.attId) {
      const url = `http://127.0.0.1:${cfg.port}/api/attachment/${encodeURIComponent(att.attId)}`;
      const resp = await fetch(url, {
        method: "GET",
        headers: { "X-Relay-Token": cfg.token || "" },
        cache: "no-store",
      });
      if (!resp.ok) {
        throw new Error(`Failed to fetch staged attachment ${att.name} from daemon (HTTP ${resp.status})`);
      }
      bytes = new Uint8Array(await resp.arrayBuffer());
    } else {
      bytes = base64ToUint8(att.contentBase64 || "");
    }

    const totalChunks = Math.max(1, Math.ceil(bytes.length / CHUNK_BYTES));
    for (let c = 0; c < totalChunks; c++) {
      const slice = bytes.subarray(c * CHUNK_BYTES, Math.min(bytes.length, (c + 1) * CHUNK_BYTES));
      const ack = await chrome.tabs.sendMessage(tabId, {
        action: "stage_attachment_chunk",
        transferId,
        attIndex: idx,
        name: att.name,
        mimeType: att.mimeType || "application/octet-stream",
        sizeBytes: bytes.length,
        chunkIndex: c,
        totalChunks,
        chunkBase64: uint8ToBase64(slice),
      });
      if (!ack || !ack.ok) {
        throw new Error(`Failed to stage chunk ${c + 1}/${totalChunks} for ${att.name}`);
      }
    }

    const stub = {
      name: att.name,
      mimeType: att.mimeType || "application/octet-stream",
      sizeBytes: bytes.length,
      staged: true,
      transferId,
      attIndex: idx,
    };
    if (typeof att.textContent === "string") {
      stub.textContent = att.textContent;
    }
    stubs.push(stub);
  }

  return { attachments: stubs, transferId };
}

function isRelayDownloadItem(item, cap) {
  if (!cap) return false;
  const url = String(item.finalUrl || item.url || "").toLowerCase();
  const ref = String(item.referrer || "").toLowerCase();
  const knownHost =
    /(chatgpt\.com|openai\.com|oaiusercontent\.com|azureedge\.net|blob\.core\.windows\.net|amazonaws\.com|cloudflarestorage\.com|gemini\.google\.com|googleusercontent\.com|googleapis\.com)/i;
  if (knownHost.test(url) || knownHost.test(ref)) return true;
  if (url.startsWith("blob:https://chatgpt.com") || url.startsWith("blob:https://gemini.google.com")) {
    return true;
  }
  if (!ref && Date.now() - cap.lastClickAt < 15000) return true;
  return false;
}

if (chrome.downloads && chrome.downloads.onCreated) {
  chrome.downloads.onCreated.addListener((item) => {
    const cap = activeDownloadCapture;
    if (!cap || !isRelayDownloadItem(item, cap)) return;
    const dlUrl = item.finalUrl || item.url || "";
    if (dlUrl) {
      cap.interceptedUrls.push({
        url: dlUrl,
        filename: item.filename ? sanitizeDownloadName(item.filename) : "",
        source: "downloads_cancel",
      });
    }
    // Cancel immediately BEFORE any Save-As dialog / bubble interrupts the user, then erase history entry
    chrome.downloads.cancel(item.id, () => {
      void chrome.runtime.lastError;
      chrome.downloads.erase({ id: item.id }, () => {
        void chrome.runtime.lastError;
      });
    });
  });
}

async function installSilentDownloadHook(tabId) {
  await chrome.scripting.executeScript({
    target: { tabId },
    world: "MAIN",
    func: () => {
      if (window.__ARIS_DL_HOOK_INSTALLED__) return;
      window.__ARIS_DL_HOOK_INSTALLED__ = true;
      window.__ARIS_DL_CAPTURED__ = [];
      window.__ARIS_DL_DEFERRED_REVOKES__ = [];

      const origAnchorClick = HTMLAnchorElement.prototype.click;
      const origWinOpen = window.open;
      const origRevoke = URL.revokeObjectURL;

      const looksDownload = (href, hasDlAttr) => {
        if (hasDlAttr) return true;
        if (!href) return false;
        return /^(blob:|data:)/i.test(href) ||
          /(oaiusercontent\.com|blob\.core\.windows\.net|azureedge\.net|amazonaws\.com|cloudflarestorage\.com|storage\.googleapis\.com|googleusercontent\.com|backend-api\/estuary|backend-api\/files|interpreter\/download|\/download\b|rscd=attachment|response-content-disposition=attachment)/i.test(href);
      };

      // Defer revoking blob: URLs during capture so background fetch never races revokeObjectURL
      URL.revokeObjectURL = function (u) {
        if (typeof u === "string" && u.startsWith("blob:")) {
          window.__ARIS_DL_DEFERRED_REVOKES__.push(u);
          return;
        }
        return origRevoke.call(URL, u);
      };

      const onCaptureClick = (ev) => {
        try {
          const a = ev.target && ev.target.closest ? ev.target.closest("a[href]") : null;
          if (!a) return;
          const href = a.href || a.getAttribute("href") || "";
          const dlAttr = a.getAttribute("download");
          if (looksDownload(href, a.hasAttribute("download"))) {
            ev.preventDefault();
            ev.stopImmediatePropagation();
            window.__ARIS_DL_CAPTURED__.push({
              url: href,
              filename: dlAttr || "",
              source: "anchor_event_hook",
            });
          }
        } catch (_e) {}
      };
      document.addEventListener("click", onCaptureClick, true);

      window.__ARIS_DL_ORIG__ = { origAnchorClick, origWinOpen, origRevoke, onCaptureClick };

      HTMLAnchorElement.prototype.click = function (...args) {
        try {
          const href = this.href || this.getAttribute("href") || "";
          const dlAttr = this.getAttribute("download");
          if (looksDownload(href, this.hasAttribute("download"))) {
            window.__ARIS_DL_CAPTURED__.push({
              url: href,
              filename: dlAttr || "",
              source: "anchor_hook",
            });
            return; // Block native Chrome download dialog/bubble!
          }
        } catch (_e) {}
        return origAnchorClick.apply(this, args);
      };

      window.open = function (url, ...rest) {
        try {
          const s = String(url || "");
          if (looksDownload(s, false)) {
            window.__ARIS_DL_CAPTURED__.push({
              url: s,
              filename: "",
              source: "window_open_hook",
            });
            return null; // Block popup window / download tab!
          }
        } catch (_e) {}
        return origWinOpen.apply(this, [url, ...rest]);
      };
    },
  });
}

async function collectAndRemoveSilentDownloadHook(tabId) {
  try {
    const res = await chrome.scripting.executeScript({
      target: { tabId },
      world: "MAIN",
      func: () => {
        const items = Array.isArray(window.__ARIS_DL_CAPTURED__)
          ? window.__ARIS_DL_CAPTURED__.slice()
          : [];
        if (window.__ARIS_DL_ORIG__) {
          HTMLAnchorElement.prototype.click = window.__ARIS_DL_ORIG__.origAnchorClick;
          window.open = window.__ARIS_DL_ORIG__.origWinOpen;
          if (window.__ARIS_DL_ORIG__.origRevoke) {
            URL.revokeObjectURL = window.__ARIS_DL_ORIG__.origRevoke;
          }
          if (window.__ARIS_DL_ORIG__.onCaptureClick) {
            document.removeEventListener("click", window.__ARIS_DL_ORIG__.onCaptureClick, true);
          }
          const origRevoke = window.__ARIS_DL_ORIG__.origRevoke;
          const deferred = Array.isArray(window.__ARIS_DL_DEFERRED_REVOKES__)
            ? window.__ARIS_DL_DEFERRED_REVOKES__.slice()
            : [];
          if (origRevoke && deferred.length) {
            setTimeout(() => {
              for (const u of deferred) {
                try { origRevoke.call(URL, u); } catch (_e) {}
              }
            }, 10000);
          }
          delete window.__ARIS_DL_ORIG__;
        }
        delete window.__ARIS_DL_HOOK_INSTALLED__;
        delete window.__ARIS_DL_CAPTURED__;
        delete window.__ARIS_DL_DEFERRED_REVOKES__;
        return items;
      },
    });
    return (res && res[0] && Array.isArray(res[0].result)) ? res[0].result : [];
  } catch (_e) {
    return [];
  }
}

function redactUrlForDebug(rawUrl) {
  try {
    const u = new URL(rawUrl);
    return `${u.protocol}//${u.host}${u.pathname.slice(0, 80)}`;
  } catch (_e) {
    return String(rawUrl || "").slice(0, 60);
  }
}

async function trySwFetch(url, credentials, fallbackHint) {
  const resp = await fetch(url, { credentials, redirect: "follow" });
  if (!resp.ok) {
    return { ok: false, status: resp.status, finalHost: redactUrlForDebug(resp.url || url) };
  }
  const buf = await resp.arrayBuffer();
  const cd = resp.headers.get("content-disposition") || "";
  const mime = resp.headers.get("content-type") || "";
  const name = filenameFromHeadersOrUrl(resp.url || url, cd, fallbackHint);
  return {
    ok: true,
    file: {
      filename: name,
      contentBase64: arrayBufferToBase64(buf),
      fileSize: buf.byteLength,
      mime,
    },
  };
}

function isPoisonedDownloadPayload(file, fallbackHint) {
  if (!file || !file.contentBase64) return "empty_payload";
  const sz = Number(file.fileSize || 0);
  if (sz <= 0) return "zero_bytes";
  const name = String(file.filename || fallbackHint || "").toLowerCase();
  const mime = String(file.mime || "").toLowerCase();
  const expectsHtml = /\.(html?|xhtml)$/i.test(name);
  if (!expectsHtml && mime.includes("text/html")) {
    return "html_error_page";
  }
  const expectsNonJson = /\.(md|zip|tex|pdf|csv|tsv|py|txt|docx|xlsx|tar\.gz|tgz)$/i.test(name);
  if (expectsNonJson && mime.includes("application/json") && sz < 1024) {
    try {
      const txt = atob(file.contentBase64).toLowerCase();
      if (/"(?:detail|error|message)"/.test(txt) && /(not found|expired|failed|invalid|forbidden|gone)/.test(txt)) {
        return "json_error_payload";
      }
    } catch (_e) {}
  }
  return null;
}

async function fetchUrlSilently(tabId, url, fallbackHint, source) {
  const trace = { source: source || "unknown", url: redactUrlForDebug(url), attempts: [] };
  const isBlobOrData = /^(blob:|data:)/i.test(url);
  const isFirstParty = /^https:\/\/(chatgpt\.com|chat\.openai\.com|gemini\.google\.com)\//i.test(url);

  const tryTab = async (credentials) => {
    try {
      const r = await chrome.tabs.sendMessage(tabId, { action: "silent_fetch_url", url, credentials });
      if (r && r.ok && r.contentBase64) {
        const name = filenameFromHeadersOrUrl(url, r.contentDisposition || "", fallbackHint);
        const candidate = {
          filename: name,
          contentBase64: r.contentBase64,
          fileSize: r.sizeBytes || 0,
          mime: r.mime || "",
        };
        const bad = isPoisonedDownloadPayload(candidate, fallbackHint);
        if (bad) {
          trace.attempts.push(`tab(${credentials}):reject:${bad}`);
          return null;
        }
        trace.attempts.push(`tab(${credentials}):ok:${r.sizeBytes || 0}B`);
        return candidate;
      }
      trace.attempts.push(`tab(${credentials}):fail:${(r && r.error) || "empty"}`);
    } catch (err) {
      trace.attempts.push(`tab(${credentials}):err:${String(err && err.message ? err.message : err).slice(0, 80)}`);
    }
    return null;
  };

  const trySw = async (credentials) => {
    try {
      const r = await trySwFetch(url, credentials, fallbackHint);
      if (r.ok) {
        const bad = isPoisonedDownloadPayload(r.file, fallbackHint);
        if (bad) {
          trace.attempts.push(`sw(${credentials}):reject:${bad}`);
          return null;
        }
        trace.attempts.push(`sw(${credentials}):ok:${r.file.fileSize}B`);
        return r.file;
      }
      trace.attempts.push(`sw(${credentials}):http_${r.status}:${r.finalHost}`);
    } catch (err) {
      trace.attempts.push(`sw(${credentials}):err:${String(err && err.message ? err.message : err).slice(0, 80)}`);
    }
    return null;
  };

  let file = null;
  if (isBlobOrData) {
    file = await tryTab("include");
  } else if (isFirstParty) {
    // SW fetch with cookies is CORS-exempt across 302 redirects to permitted CDN hosts!
    file = (await trySw("include")) || (await trySw("omit")) || (await tryTab("include"));
  } else {
    // External signed CDN URL (oaiusercontent / Azure Blob / GCS / S3)
    file = (await trySw("omit")) || (await trySw("include")) || (await tryTab("omit")) || (await tryTab("include"));
  }
  return { file, trace };
}

async function setChromeDownloadUi(enabled) {
  try {
    if (chrome.downloads && chrome.downloads.setUiOptions) {
      await chrome.downloads.setUiOptions({ enabled });
    }
  } catch (_e) {}
}

async function captureTurnDownloads(tabId, jobId, site, timeoutSec = 45, uploadedFilenames = []) {
  let release;
  const prev = downloadCaptureLock;
  downloadCaptureLock = new Promise((r) => {
    release = r;
  });
  await prev;

  const cap = {
    jobId,
    site,
    startedAt: Date.now(),
    lastClickAt: Date.now(),
    interceptedUrls: [],
  };
  activeDownloadCapture = cap;
  await setChromeDownloadUi(false);

  const debug = [];
  const failedDownloads = [];
  const normBase = (raw) =>
    String(raw || "")
      .split(/[\\/]/)
      .pop()
      .split(/[?#]/)[0]
      .replace(/\(\d+\)(?=\.[a-z0-9]{1,8}$)/i, "")
      .trim()
      .toLowerCase();
  const uploadedSet = new Set((Array.isArray(uploadedFilenames) ? uploadedFilenames : []).map(normBase).filter(Boolean));
  try {
    await installSilentDownloadHook(tabId);
    const trig = await chrome.tabs.sendMessage(tabId, {
      action: "trigger_downloads",
      max_files: 25,
      uploaded_filenames: Array.isArray(uploadedFilenames) ? uploadedFilenames : [],
    });
    cap.lastClickAt = Date.now();
    const clicked = (trig && trig.clickedCount) || 0;
    const clickedHints = (trig && Array.isArray(trig.clickedHints)) ? trig.clickedHints : [];
    const hints = (trig && Array.isArray(trig.hints)) ? trig.hints : [];
    const directUrls = (trig && Array.isArray(trig.directUrls)) ? trig.directUrls : [];
    const sandboxLinks = (trig && Array.isArray(trig.sandboxLinks)) ? trig.sandboxLinks : [];
    const toastErrors = (trig && Array.isArray(trig.toastErrors)) ? trig.toastErrors : [];

    // Wait briefly for ChatGPT's async signed-URL fetch callbacks to invoke the hooked anchor click
    if (clicked > 0) {
      const waitDeadline = Date.now() + Math.min(timeoutSec * 1000, 12000);
      while (Date.now() < waitDeadline) {
        await sleep(500);
        const probe = await chrome.scripting.executeScript({
          target: { tabId },
          world: "MAIN",
          func: () => (Array.isArray(window.__ARIS_DL_CAPTURED__) ? window.__ARIS_DL_CAPTURED__.length : 0),
        });
        const hookCount = (probe && probe[0] && probe[0].result) || 0;
        if (hookCount + cap.interceptedUrls.length >= clicked) {
          await sleep(500);
          break;
        }
      }
    }

    const hooked = await collectAndRemoveSilentDownloadHook(tabId);
    const candidates = [...directUrls, ...hooked, ...cap.interceptedUrls];

    // Deduplicate by URL and by (filename, fileSize), then silently fetch bytes into memory
    const seenUrl = new Set();
    const seenFileSig = new Set();
    const downloadedNormSet = new Set();
    const out = [];
    let idx = 0;
    for (const item of candidates) {
      if (!item || !item.url || seenUrl.has(item.url)) continue;
      seenUrl.add(item.url);
      const hint = item.filename || hints[idx] || "";
      idx += 1;
      const { file, trace } = await fetchUrlSilently(tabId, item.url, hint, item.source);
      debug.push(trace);
      if (file && file.contentBase64) {
        const sig = `${file.filename}:${file.fileSize}`;
        if (!seenFileSig.has(sig)) {
          seenFileSig.add(sig);
          downloadedNormSet.add(normBase(file.filename));
          out.push(file);
        }
      } else if (!uploadedSet.has(normBase(hint))) {
        failedDownloads.push({
          filename: hint || redactUrlForDebug(item.url),
          reason: (trace.attempts && trace.attempts.join("; ")) || "fetch_failed",
        });
      }
    }

    // Record dead sandbox:/mnt/data/... or broken file anchors that did not resolve to any downloaded file
    for (const sb of sandboxLinks) {
      const fn = (sb && sb.filename) || "";
      const key = normBase(fn);
      if (key && !downloadedNormSet.has(key) && !uploadedSet.has(key)) {
        failedDownloads.push({
          filename: fn,
          reason: (sb && sb.reason) || "dead_sandbox_link",
        });
      }
    }

    // Record clicked assistant download buttons that produced fewer files than expected
    if (clicked > 0 && out.length < clicked) {
      const clickErrReason = toastErrors.length ? toastErrors.join("; ") : "download_click_produced_no_file";
      const missingHints = clickedHints.filter((h) => {
        const key = normBase(h);
        return !key || (!downloadedNormSet.has(key) && !uploadedSet.has(key));
      });
      const deficit = Math.max(1, clicked - out.length);
      for (let i = 0; i < Math.min(deficit, Math.max(missingHints.length, 1)); i++) {
        const fn = missingHints[i] || `attachment_${i + 1}`;
        if (!failedDownloads.some((f) => normBase(f.filename) === normBase(fn))) {
          failedDownloads.push({ filename: fn, reason: clickErrReason });
        }
      }
    }

    debug.unshift({
      summary: {
        clicked,
        directCount: directUrls.length,
        hookedCount: hooked.length,
        interceptedCount: cap.interceptedUrls.length,
        sandboxLinksCount: sandboxLinks.length,
        toastErrors,
        failedCount: failedDownloads.length,
      },
    });

    return { files: out, debug, failedDownloads };
  } finally {
    await collectAndRemoveSilentDownloadHook(tabId);
    if (activeDownloadCapture === cap) {
      activeDownloadCapture = null;
    }
    await setChromeDownloadUi(true);
    release();
  }
}

// ─── Config & Badge ──────────────────────────────────────────────────────────

async function loadConfig() {
  const stored = await chrome.storage.local.get(["port", "token"]);
  let port = stored.port || DEFAULT_PORT;
  let token = stored.token || "";

  // On first install, auto-load local_config.json generated by install_windows_ext.ps1
  if (!token) {
    try {
      const resp = await fetch(chrome.runtime.getURL("local_config.json"));
      if (resp.ok) {
        const cfg = await resp.json();
        if (cfg.port) port = Number(cfg.port);
        if (cfg.token) token = String(cfg.token).trim();
        await chrome.storage.local.set({ port, token });
      }
    } catch (_e) {
      // Optional file absent; user can set token in popup
    }
  }
  return { port, token };
}

function updateBadge(text, color) {
  chrome.action.setBadgeText({ text });
  chrome.action.setBadgeBackgroundColor({ color });
}

function notifyUser(id, title, message) {
  try {
    chrome.notifications.create(id, {
      type: "basic",
      iconUrl: "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==",
      title,
      message,
      priority: 1,
    });
  } catch (_e) {
    // Notifications optional
  }
}

// ─── Tab Discovery & Content Script Injection ────────────────────────────────

function classifySite(url) {
  const u = (url || "").toLowerCase();
  if (u.startsWith("https://chatgpt.com") || u.startsWith("https://chat.openai.com")) return "chatgpt";
  if (u.startsWith("https://gemini.google.com")) return "gemini";
  return null;
}

async function listSupportedTabs() {
  const all = await chrome.tabs.query({
    url: [
      "https://chatgpt.com/*",
      "https://chat.openai.com/*",
      "https://gemini.google.com/*",
    ],
  });
  return all.map((t) => ({
    tab_id: t.id,
    window_id: t.windowId,
    site: classifySite(t.url),
    url: t.url || "",
    title: t.title || "",
    active: Boolean(t.active),
    discarded: Boolean(t.discarded),
  }));
}

async function ensureContentScript(tabId) {
  try {
    const res = await chrome.tabs.sendMessage(tabId, { action: "ping" });
    if (res && res.ok) return true;
  } catch (_e) {
    // Not yet injected (e.g. tab was already open before extension load)
  }
  await chrome.scripting.executeScript({
    target: { tabId },
    files: ["chatgpt_model.js", "md_extract.js", "content.js"],
  });
  await sleep(250);
  const res = await chrome.tabs.sendMessage(tabId, { action: "ping" });
  return Boolean(res && res.ok);
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function waitTabComplete(tabId, timeoutMs = 30000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const t = await chrome.tabs.get(tabId);
    if (t && t.status === "complete") {
      await sleep(1200);
      return t;
    }
    await sleep(300);
  }
  return chrome.tabs.get(tabId);
}

function normalizeThreadUrl(url) {
  return (url || "").split("?")[0].split("#")[0].replace(/\/+$/, "");
}

function isSpecificConversationUrl(url) {
  const norm = normalizeThreadUrl(url).toLowerCase();
  // ChatGPT standard (/c/<id>) and Project (/g/g-p-.../c/<id>)
  if (/^https:\/\/(chatgpt\.com|chat\.openai\.com)(\/g\/[^/]+)?\/c\/[^/]+$/.test(norm)) {
    return true;
  }
  // Gemini conversation (/app/<id> or /u/0/app/<id> or /gem/<gem>/<id>)
  if (/^https:\/\/gemini\.google\.com(\/u\/\d+)?\/(app|gem\/[^/]+)\/[^/]+$/.test(norm)) {
    return true;
  }
  return false;
}

function findBindingsForTab(tab, bindings = cachedBindings, profileId = cachedProfileId) {
  if (!tab) return [];
  const tabId = tab.id != null ? tab.id : tab.tab_id;
  const tabUrl = tab.url || "";
  const site = tab.site || classifySite(tabUrl);
  if (!site) return [];
  const normTab = normalizeThreadUrl(tabUrl).toLowerCase();
  const matched = [];
  for (const b of Object.values(bindings || {})) {
    if (!b || !b.alias) continue;
    if (b.site && b.site !== site) continue;
    const bUrl = b.thread_url || "";
    if (bUrl && isSpecificConversationUrl(bUrl)) {
      const normBind = normalizeThreadUrl(bUrl).toLowerCase();
      if (normTab && (normTab === normBind || normTab.startsWith(normBind + "/"))) {
        matched.push({ ...b, match_type: "url" });
      }
      continue;
    }
    // Non-specific URL (e.g. fresh /app or / or Project root): match by exact tab_id on same Chrome profile
    if (tabId != null && b.tab_id != null && Number(b.tab_id) === Number(tabId)) {
      if (!b.client_id || !profileId || b.client_id === profileId) {
        matched.push({ ...b, match_type: "tab" });
      }
    }
  }
  matched.sort((a, b) => String(a.alias || "").localeCompare(String(b.alias || "")));
  return matched;
}

async function ensureCachedBindingsLoaded() {
  if (Object.keys(cachedBindings || {}).length > 0 && cachedProfileId) return;
  try {
    const st = await chrome.storage.local.get(["bindings", "profileId"]);
    if (!Object.keys(cachedBindings || {}).length && st.bindings) {
      cachedBindings = st.bindings;
    }
    if (!cachedProfileId && st.profileId) {
      cachedProfileId = st.profileId;
    }
  } catch (_e) {}
}

async function applyTabBindingIndicator(tab) {
  if (!tab || tab.id == null) return;
  const tabId = tab.id;
  const site = classifySite(tab.url);
  if (!site) return;

  await ensureCachedBindingsLoaded();
  const matched = findBindingsForTab(tab, cachedBindings, cachedProfileId);
  const aliases = matched.map((b) => b.alias);

  // 1. Update per-tab Chrome toolbar action badge + hover tooltip
  try {
    let waitingHuman = false;
    for (const j of activeJobs.values()) {
      if (j.waitingHuman) waitingHuman = true;
    }
    if (!wsConnected) {
      chrome.action.setBadgeText({ tabId, text: "OFF" });
      chrome.action.setBadgeBackgroundColor({ tabId, color: "#C62828" });
      chrome.action.setTitle({
        tabId,
        title: aliases.length
          ? `ARIS Web MD Relay (OFF) — 已绑定标签: ${aliases.join(", ")}`
          : "ARIS Web MD Relay (OFF)",
      });
    } else if (waitingHuman) {
      chrome.action.setBadgeText({ tabId, text: "!" });
      chrome.action.setBadgeBackgroundColor({ tabId, color: "#EF6C00" });
      chrome.action.setTitle({
        tabId,
        title: aliases.length
          ? `ARIS Web MD Relay (需要人工确认) — 已绑定标签: ${aliases.join(", ")}`
          : "ARIS Web MD Relay (需要人工确认)",
      });
    } else if (activeJobs.size > 0) {
      chrome.action.setBadgeText({ tabId, text: String(activeJobs.size) });
      chrome.action.setBadgeBackgroundColor({ tabId, color: "#1976D2" });
      chrome.action.setTitle({
        tabId,
        title: aliases.length
          ? `ARIS Web MD Relay (运行中 ${activeJobs.size}) — 已绑定标签: ${aliases.join(", ")}`
          : `ARIS Web MD Relay (运行中 ${activeJobs.size})`,
      });
    } else if (aliases.length > 0) {
      chrome.action.setBadgeText({ tabId, text: "TAG" });
      chrome.action.setBadgeBackgroundColor({ tabId, color: "#00B894" });
      chrome.action.setTitle({
        tabId,
        title: `ARIS Web MD Relay — 当前对话已添加标签: ${aliases.join(", ")}`,
      });
    } else {
      chrome.action.setBadgeText({ tabId, text: "ON" });
      chrome.action.setBadgeBackgroundColor({ tabId, color: "#2E7D32" });
      chrome.action.setTitle({
        tabId,
        title: "ARIS Web MD Relay — 当前对话未添加标签",
      });
    }
  } catch (_e) {}

  // 2. Push live binding state to the page's floating highlight pill (best-effort; ignores unloaded/discarded tabs)
  if (!tab.discarded) {
    chrome.tabs
      .sendMessage(tabId, {
        action: "sync_binding_badge",
        aliases,
        bindings: matched.map((b) => ({
          alias: b.alias,
          site: b.site || site,
          model_label: b.model_label || "",
          thread_url: b.thread_url || "",
        })),
      })
      .catch(() => {});
  }
}

async function refreshTabBindingIndicators(targetTabId = null) {
  await ensureCachedBindingsLoaded();
  try {
    if (targetTabId != null) {
      const tab = await chrome.tabs.get(targetTabId);
      if (tab) await applyTabBindingIndicator(tab);
      return;
    }
    const all = await chrome.tabs.query({
      url: [
        "https://chatgpt.com/*",
        "https://chat.openai.com/*",
        "https://gemini.google.com/*",
      ],
    });
    for (const tab of all) {
      await applyTabBindingIndicator(tab);
    }
  } catch (_e) {}
}

function isNonChatUtilityUrl(url) {
  const norm = normalizeThreadUrl(url).toLowerCase();
  return /^https:\/\/(chatgpt\.com|chat\.openai\.com)\/(library|images|gpts|codex|settings|auth)(\/|$)/.test(norm);
}

async function resolveTargetTab(target) {
  const tabs = await listSupportedTabs();

  // 1. If target pins a specific conversation URL (/c/<id> or /app/<id>),
  //    ALWAYS match by URL first so switching conversations in the same Chrome tab
  //    NEVER sends a prompt into the wrong conversation!
  if (target.thread_url && isSpecificConversationUrl(target.thread_url)) {
    const norm = normalizeThreadUrl(target.thread_url);
    const hit = tabs.find((t) => {
      const u = normalizeThreadUrl(t.url);
      return u === norm || u.startsWith(norm + "/");
    });
    if (hit) return hit;

    // Tab was closed or navigated to a different chat -> open the exact bound thread in background
    const created = await chrome.tabs.create({ url: target.thread_url, active: false });
    await chrome.tabs.update(created.id, { autoDiscardable: false });
    const ready = await waitTabComplete(created.id);
    return {
      tab_id: ready.id,
      site: classifySite(ready.url) || target.site,
      url: ready.url || target.thread_url,
      title: ready.title || "",
    };
  }

  // 2. Exact tab_id (e.g. explicit tab_id call, or bound to a fresh home tab before first send)
  if (target.tab_id != null) {
    const hit = tabs.find((t) => t.tab_id === target.tab_id && !isNonChatUtilityUrl(t.url));
    if (hit) return hit;
  }

  // 3. Fallback non-specific thread_url (e.g. a ChatGPT Project root URL /g/g-p-...)
  if (target.thread_url) {
    const norm = normalizeThreadUrl(target.thread_url);
    const hit = tabs.find((t) => normalizeThreadUrl(t.url) === norm);
    if (hit) return hit;
    const created = await chrome.tabs.create({ url: target.thread_url, active: false });
    await chrome.tabs.update(created.id, { autoDiscardable: false });
    const ready = await waitTabComplete(created.id);
    return {
      tab_id: ready.id,
      site: classifySite(ready.url) || target.site,
      url: ready.url || target.thread_url,
      title: ready.title || "",
    };
  }

  // 4. Match open chat tab by site (skip utility pages like /library and skip tabs busy with another active job!)
  if (target.site) {
    const busyTabIds = new Set();
    for (const ctx of activeJobs.values()) {
      if (ctx && ctx.tabId != null) busyTabIds.add(ctx.tabId);
    }
    const sameSite = tabs.filter((t) => t.site === target.site && !isNonChatUtilityUrl(t.url));
    const idleSameSite = sameSite.filter((t) => !busyTabIds.has(t.tab_id));
    if (idleSameSite.length) {
      const bg = idleSameSite.find((t) => !t.active);
      return bg || idleSameSite[0];
    }
    if (target.open_new_tab && SITE_HOME[target.site]) {
      const created = await chrome.tabs.create({ url: SITE_HOME[target.site], active: false });
      await chrome.tabs.update(created.id, { autoDiscardable: false });
      const ready = await waitTabComplete(created.id);
      return {
        tab_id: ready.id,
        site: target.site,
        url: ready.url || SITE_HOME[target.site],
        title: ready.title || "",
      };
    }
    if (sameSite.length) {
      const bg = sameSite.find((t) => !t.active);
      return bg || sameSite[0];
    }
  }

  throw new Error(
    `No matching open Chrome tab found for target ${JSON.stringify(target)}. ` +
      "Open the ChatGPT/Gemini tab in Chrome (and optionally bind an alias in the extension popup), " +
      "or pass thread_url / open_new_tab=true."
  );
}

// ─── WebSocket Connection to Local Daemon ────────────────────────────────────

function sendWS(obj) {
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify(obj));
  }
}

async function connectWS() {
  if (wsConnectInFlight) return;
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
    return;
  }
  wsConnectInFlight = true;
  try {
    const { port, token } = await loadConfig();
    if (!token) {
      updateBadge("CFG", "#9E9E9E");
      return;
    }
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
      return;
    }

    const url = `ws://127.0.0.1:${port}/ws?token=${encodeURIComponent(token)}`;
    let sock;
    try {
      sock = new WebSocket(url);
    } catch (_e) {
      scheduleReconnect();
      return;
    }
    ws = sock;

    sock.onopen = async () => {
      if (ws !== sock) {
        try { sock.close(1000, "superseded"); } catch (_e) {}
        return;
      }
      wsConnected = true;
      lastPongAt = Date.now();
      updateBadge(activeJobs.size ? String(activeJobs.size) : "ON", activeJobs.size ? "#1976D2" : "#2E7D32");
      const tabs = await listSupportedTabs();
      if (ws !== sock || sock.readyState !== WebSocket.OPEN) return;
      let profileId = "";
      try {
        const st = await chrome.storage.local.get(["profileId"]);
        profileId = st.profileId || "";
        if (!profileId) {
          profileId = `prof-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
          await chrome.storage.local.set({ profileId });
        }
        cachedProfileId = profileId;
      } catch (_e) {}
      sendWS({
        type: "hello",
        version: EXT_VERSION,
        astra_pro_guard: true,
        profile_id: profileId,
        userAgent: navigator.userAgent,
        tabs,
      });
      if (pingTimer) clearInterval(pingTimer);
      // 15s keepalive keeps MV3 service worker active and detects half-open sockets
      pingTimer = setInterval(() => {
        if (ws !== sock) return;
        if (sock.readyState === WebSocket.OPEN) {
          if (lastPongAt && Date.now() - lastPongAt > 45000) {
            try { sock.close(4000, "pong timeout"); } catch (_e) {}
            return;
          }
          sendWS({ type: "ping", ts: Date.now() });
        }
      }, 15000);
    };

    sock.onmessage = async (event) => {
      if (ws !== sock) return;
      lastPongAt = Date.now();
      let msg;
      try {
        msg = JSON.parse(event.data);
      } catch (_e) {
        return;
      }
      await handleDaemonMessage(msg);
    };

    sock.onclose = () => {
      if (ws !== sock) return;
      wsConnected = false;
      ws = null;
      if (pingTimer) {
        clearInterval(pingTimer);
        pingTimer = null;
      }
      updateBadge("OFF", "#C62828");
      scheduleReconnect();
    };

    sock.onerror = () => {
      // onclose will handle cleanup and reconnect
    };
  } finally {
    wsConnectInFlight = false;
  }
}

function scheduleReconnect() {
  if (reconnectTimer) return;
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    connectWS();
  }, 5000);
}

// ─── Cross-Frame & Remote Visual Asset Resolution (Flowcharts / Diagrams) ───

function sanitizeVisualSlug(label) {
  if (!label) return "";
  return String(label)
    .replace(/[^\w\u4e00-\u9fff-]+/g, "_")
    .replace(/^_+|_+$/g, "")
    .slice(0, 40);
}

function encodeUtf8StringBase64(text) {
  const bytes = new TextEncoder().encode(String(text || ""));
  return { contentBase64: uint8ToBase64(bytes), fileSize: bytes.length };
}

function extractVisualSvgLabel(svgXml, fallbackAlt) {
  if (fallbackAlt && String(fallbackAlt).trim()) return String(fallbackAlt).trim();
  const titleMatch = String(svgXml || "").match(/<title[^>]*>([^<]+)<\/title>/i);
  if (titleMatch && titleMatch[1] && titleMatch[1].trim()) return titleMatch[1].trim();
  const texts = [];
  const seen = new Set();
  const addText = (raw) => {
    const t = String(raw || "").replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim();
    if (t && t.length > 1 && !seen.has(t)) {
      seen.add(t);
      texts.push(t);
    }
  };
  let m;
  const reText = /<text\b[^>]*>([\s\S]*?)<\/text>/gi;
  while ((m = reText.exec(svgXml || "")) !== null && texts.length < 3) addText(m[1]);
  if (texts.length < 3) {
    const reForeign = /<foreignObject\b[^>]*>([\s\S]*?)<\/foreignObject>/gi;
    while ((m = reForeign.exec(svgXml || "")) !== null && texts.length < 3) addText(m[1]);
  }
  return texts.join(" - ").slice(0, 60);
}

function normalizeSvgXmlWithCss(rawXml, extraCss) {
  let xml = String(rawXml || "").trim();
  if (!xml || !/<svg[\s>]/i.test(xml)) return null;
  const openEnd = xml.indexOf(">");
  if (openEnd > 0 && !/\bxmlns\s*=/i.test(xml.slice(0, openEnd + 1))) {
    xml = xml.replace(/<svg\b/i, '<svg xmlns="http://www.w3.org/2000/svg"');
  }
  if (extraCss && extraCss.trim()) {
    const safeCss = extraCss.replace(/]]>/g, "]]]]><![CDATA[>");
    const idx = xml.indexOf(">");
    if (idx > 0) {
      xml =
        xml.slice(0, idx + 1) +
        `<defs><style><![CDATA[\n${safeCss}\n]]></style></defs>` +
        xml.slice(idx + 1);
    }
  }
  return xml;
}

function extractTextSummaryFromRawHtml(htmlStr) {
  const stripped = String(htmlStr || "")
    .replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, "\n")
    .replace(/<style\b[^>]*>[\s\S]*?<\/style>/gi, "\n")
    .replace(/<\/(div|p|li|tr|h[1-6]|section|article|header|footer|br|text|tspan|foreignObject)>/gi, "\n")
    .replace(/<[^>]+>/g, " ")
    .replace(/&nbsp;/gi, " ")
    .replace(/&amp;/gi, "&")
    .replace(/&lt;/gi, "<")
    .replace(/&gt;/gi, ">")
    .replace(/&quot;/gi, '"')
    .replace(/&#39;/gi, "'");
  const lines = stripped
    .split(/\r?\n/)
    .map((l) => l.replace(/\s+/g, " ").trim())
    .filter(Boolean);
  const dedup = [];
  for (const l of lines) {
    if (!dedup.length || dedup[dedup.length - 1] !== l) dedup.push(l);
  }
  return dedup.join("\n").trim();
}

async function fetchImageBytesInTab(tabId, url) {
  try {
    const res = await chrome.scripting.executeScript({
      target: { tabId },
      args: [String(url || "")],
      func: async (targetUrl) => {
        try {
          const r = await fetch(targetUrl, { credentials: "include", cache: "no-store" });
          if (!r.ok) return { ok: false, status: r.status };
          const mime = (r.headers.get("content-type") || "").split(";")[0].trim().toLowerCase();
          const buf = await r.arrayBuffer();
          if (buf.byteLength < 256 || buf.byteLength > 20 * 1024 * 1024) {
            return { ok: false, size: buf.byteLength };
          }
          const bytes = new Uint8Array(buf);
          let binary = "";
          const chunk = 0x8000;
          for (let i = 0; i < bytes.length; i += chunk) {
            binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
          }
          return { ok: true, mime, base64: btoa(binary), size: buf.byteLength };
        } catch (err) {
          return { ok: false, error: String(err) };
        }
      },
    });
    return (res && res[0] && res[0].result) || { ok: false };
  } catch (err) {
    return { ok: false, error: String(err) };
  }
}

async function resolveTurnVisualAssets(tabId, payload) {
  let markdown = String((payload && payload.markdown) || "");
  const assets = Array.isArray(payload && payload.inline_svgs) ? payload.inline_svgs.slice() : [];
  const iframeVisuals = Array.isArray(payload && payload.iframe_visuals) ? payload.iframe_visuals : [];
  const remoteImages = Array.isArray(payload && payload.remote_images) ? payload.remote_images : [];

  if (!iframeVisuals.length && !remoteImages.length) {
    return { markdown, assets };
  }

  let nextIdx = assets.length + 1;
  const pushAsset = ({ prefix, ext, label, slugLabel, contentBase64, fileSize, mime, source, linkOnly }) => {
    const idx = nextIdx++;
    const slug = sanitizeVisualSlug(slugLabel !== undefined ? slugLabel : label);
    const filename = `${prefix}_${String(idx).padStart(2, "0")}${slug ? "_" + slug : ""}.${ext}`;
    const placeholder = `{{ARIS_SVG_LINK:${filename}}}`;
    const safeAlt = String(label || `Diagram ${idx}`).replace(/[\[\]\r\n]+/g, " ").trim();
    assets.push({
      index: idx,
      filename,
      placeholder,
      alt: safeAlt,
      contentBase64,
      fileSize,
      mime,
      source,
    });
    return linkOnly ? `[${safeAlt}](${placeholder})` : `![${safeAlt}](${placeholder})`;
  };

  // 1) Resolve cross-origin sandboxed <iframe> visual diagrams (ChatGPT Visuals / Mermaid / HTML widgets)
  if (iframeVisuals.length) {
    let childFrames = [];
    try {
      const injected = await chrome.scripting.executeScript({
        target: { tabId, allFrames: true },
        func: () => {
          if (window === window.top) return { isTop: true };
          const href = String(location.href || "");
          if (/(challenges\.cloudflare\.com|recaptcha|hcaptcha|turnstile)/i.test(href)) {
            return { isTop: false, ignored: true, url: href };
          }
          const cssChunks = [];
          try {
            for (const st of Array.from(document.querySelectorAll("style"))) {
              const t = (st.textContent || "").trim();
              if (t) cssChunks.push(t);
            }
            for (const sheet of Array.from(document.styleSheets || [])) {
              try {
                if (sheet.ownerNode && sheet.ownerNode.tagName === "STYLE") continue;
                const rules = Array.from(sheet.cssRules || []).map((r) => r.cssText).join("\n");
                if (rules) cssChunks.push(rules);
              } catch (_cssErr) {}
            }
          } catch (_e) {}
          const combinedCss = cssChunks.join("\n").slice(0, 120000);

          const svgs = [];
          for (const svgEl of Array.from(document.querySelectorAll("svg"))) {
            try {
              const r = svgEl.getBoundingClientRect();
              const textCount = svgEl.querySelectorAll("text, tspan, foreignObject").length;
              const primitives = svgEl.querySelectorAll("path, rect, circle, ellipse, polygon, polyline, line").length;
              const vb = svgEl.getAttribute("viewBox") || "";
              const vbParts = vb.trim().split(/[\s,]+/).map(Number);
              const vbW = vbParts.length === 4 && Number.isFinite(vbParts[2]) ? vbParts[2] : 0;
              const vbH = vbParts.length === 4 && Number.isFinite(vbParts[3]) ? vbParts[3] : 0;
              const w = Math.max(r.width || 0, vbW);
              const h = Math.max(r.height || 0, vbH);
              if (w > 0 && h > 0 && (w <= 48 || h <= 48) && textCount === 0) continue;
              if (!(textCount >= 1 || primitives >= 2 || (w >= 120 && h >= 60))) continue;
              let xml = new XMLSerializer().serializeToString(svgEl);
              if (!/\bxmlns\s*=/i.test(xml.slice(0, xml.indexOf(">") + 1))) {
                xml = xml.replace(/<svg\b/i, '<svg xmlns="http://www.w3.org/2000/svg"');
              }
              if (r.width >= 60 && r.height >= 40 && !/\bviewBox\s*=/i.test(xml.slice(0, xml.indexOf(">") + 1))) {
                xml = xml.replace(/<svg\b/i, `<svg viewBox="0 0 ${Math.round(r.width)} ${Math.round(r.height)}"`);
              }
              svgs.push({
                xml,
                alt: svgEl.getAttribute("aria-label") || svgEl.getAttribute("title") || "",
                css: /\bclass\s*=|var\(--/i.test(xml) ? combinedCss : "",
              });
            } catch (_svgErr) {}
          }

          const canvases = [];
          if (!svgs.length) {
            for (const cv of Array.from(document.querySelectorAll("canvas"))) {
              try {
                const r = cv.getBoundingClientRect();
                const cw = Math.max(cv.width || 0, r.width || 0);
                const ch = Math.max(cv.height || 0, r.height || 0);
                if (cw < 120 || ch < 60) continue;
                const d = cv.toDataURL("image/png");
                const m = String(d || "").match(/^data:image\/png;base64,(.+)$/i);
                if (m && m[1]) {
                  canvases.push({
                    base64: m[1],
                    alt: cv.getAttribute("aria-label") || cv.getAttribute("title") || "",
                  });
                }
              } catch (_cvErr) {}
            }
          }

          let mermaid = "";
          const mNode = document.querySelector("[data-mermaid], code.language-mermaid, pre.mermaid");
          if (mNode) {
            mermaid = (mNode.getAttribute("data-mermaid") || mNode.textContent || "").trim();
          }

          const text = ((document.body && document.body.innerText) || "").trim().slice(0, 60000);
          const html = ((document.documentElement && document.documentElement.outerHTML) || "").slice(0, 512000);
          return {
            isTop: false,
            url: href,
            title: document.title || "",
            svgs,
            canvases,
            mermaid,
            text,
            html,
          };
        },
      });
      childFrames = (injected || [])
        .map((r) => r && r.result)
        .filter((r) => r && !r.isTop && !r.ignored && ((r.svgs && r.svgs.length) || (r.canvases && r.canvases.length) || r.mermaid || (r.text && r.text.length >= 16)));
    } catch (_allFramesErr) {}

    // Fallback: MAIN-world React props/fiber scan for opaque sandbox="allow-scripts" iframes
    let mainWorldPayloads = [];
    if (childFrames.length < iframeVisuals.length) {
      try {
        const mw = await chrome.scripting.executeScript({
          target: { tabId },
          world: "MAIN",
          func: () => {
            const iframes = Array.from(document.querySelectorAll("main iframe, article iframe, iframe")).filter((f) => {
              const src = f.getAttribute("src") || "";
              if (/(challenges\.cloudflare\.com|recaptcha|hcaptcha|turnstile)/i.test(src)) return false;
              const r = f.getBoundingClientRect();
              return !(r.width > 0 && r.height > 0 && (r.width <= 48 || r.height <= 48));
            });
            const extractFromReact = (startEl) => {
              const found = [];
              const visited = new Set();
              const scanObj = (obj, depth) => {
                if (!obj || typeof obj !== "object" || depth > 5 || visited.size > 120) return;
                if (visited.has(obj)) return;
                visited.add(obj);
                for (const key of Object.keys(obj)) {
                  if (key === "children" || key === "stateNode" || key === "return" || key === "sibling") continue;
                  let val;
                  try { val = obj[key]; } catch (_e) { continue; }
                  if (typeof val === "string" && val.length >= 40) {
                    const low = key.toLowerCase();
                    if (
                      /(srcdoc|html|svg|mermaid|diagram|code|content|widget|markup|document)/i.test(low) ||
                      /<svg[\s>]|<!doctype\s+html|<html[\s>]|^\s*(?:flowchart|graph\s+(?:TD|TB|LR|RL|BT)|sequenceDiagram)\b/im.test(val)
                    ) {
                      found.push({ key, val: val.slice(0, 512000) });
                    }
                  } else if (val && typeof val === "object" && !Array.isArray(val) && depth < 4) {
                    if (/^(props|memoizedProps|pendingProps|data|widget|artifact|visual|diagram|payload|content)$/i.test(key)) {
                      scanObj(val, depth + 1);
                    }
                  }
                }
              };
              let cur = startEl;
              for (let up = 0; up < 8 && cur; up++) {
                const keys = Object.keys(cur).filter((k) => k.startsWith("__reactProps$") || k.startsWith("__reactFiber$"));
                for (const k of keys) {
                  scanObj(cur[k], 0);
                }
                if (found.length) break;
                cur = cur.parentElement;
              }
              return found;
            };
            return iframes.map((f) => ({
              src: f.getAttribute("src") || "",
              title: f.getAttribute("title") || f.getAttribute("aria-label") || "",
              payloads: extractFromReact(f),
            }));
          },
        });
        mainWorldPayloads = (mw && mw[0] && mw[0].result) || [];
      } catch (_mwErr) {}
    }

    const usedFrameIdx = new Set();
    const usedMwIdx = new Set();

    for (const iv of iframeVisuals) {
      const placeholder = iv && iv.placeholder;
      if (!placeholder || !markdown.includes(placeholder)) continue;

      let matchedFrame = null;
      if (iv.src) {
        const exactIdx = childFrames.findIndex((cf, idx) => !usedFrameIdx.has(idx) && cf.url === iv.src);
        if (exactIdx >= 0) {
          usedFrameIdx.add(exactIdx);
          matchedFrame = childFrames[exactIdx];
        }
      }
      if (!matchedFrame) {
        const nextUnused = childFrames.findIndex((_cf, idx) => !usedFrameIdx.has(idx));
        if (nextUnused >= 0) {
          usedFrameIdx.add(nextUnused);
          matchedFrame = childFrames[nextUnused];
        }
      }

      let replacement = "";
      if (matchedFrame) {
        const parts = [];
        if (matchedFrame.svgs && matchedFrame.svgs.length) {
          for (const s of matchedFrame.svgs) {
            const norm = normalizeSvgXmlWithCss(s.xml, s.css);
            if (!norm) continue;
            const label = extractVisualSvgLabel(norm, s.alt || iv.title || matchedFrame.title);
            const enc = encodeUtf8StringBase64(norm);
            parts.push(
              pushAsset({
                prefix: "svg",
                ext: "svg",
                label: label || "Flowchart Diagram",
                slugLabel: label,
                contentBase64: enc.contentBase64,
                fileSize: enc.fileSize,
                mime: "image/svg+xml",
                source: "iframe_svg",
              })
            );
          }
        } else if (matchedFrame.canvases && matchedFrame.canvases.length) {
          for (const cv of matchedFrame.canvases) {
            const label = cv.alt || iv.title || matchedFrame.title || "Flowchart Diagram";
            const byteLen = Math.floor((cv.base64.length * 3) / 4);
            parts.push(
              pushAsset({
                prefix: "diagram",
                ext: "png",
                label,
                slugLabel: label,
                contentBase64: cv.base64,
                fileSize: byteLen,
                mime: "image/png",
                source: "iframe_canvas_png",
              })
            );
          }
        } else if (matchedFrame.mermaid) {
          parts.push(`\`\`\`mermaid\n${matchedFrame.mermaid}\n\`\`\``);
        } else if (matchedFrame.text && matchedFrame.text.length >= 16) {
          const label = (iv.title || matchedFrame.title || matchedFrame.text.split("\n")[0] || "Visual Diagram").slice(0, 60);
          const quoted = matchedFrame.text
            .split(/\r?\n/)
            .map((l) => l.trim())
            .filter(Boolean)
            .slice(0, 80)
            .map((l) => `> ${l}`)
            .join("\n");
          let htmlLink = "";
          if (matchedFrame.html) {
            const enc = encodeUtf8StringBase64(matchedFrame.html);
            htmlLink = pushAsset({
              prefix: "visual",
              ext: "html",
              label: `Interactive Diagram: ${label}`,
              slugLabel: label,
              contentBase64: enc.contentBase64,
              fileSize: enc.fileSize,
              mime: "text/html",
              source: "iframe_html",
              linkOnly: true,
            });
          }
          parts.push(`${quoted}${htmlLink ? "\n\n" + htmlLink : ""}`);
        }
        replacement = parts.join("\n\n");
      } else if (mainWorldPayloads.length) {
        let mwIdx = iv.src
          ? mainWorldPayloads.findIndex((p, idx) => !usedMwIdx.has(idx) && p.src === iv.src && p.payloads && p.payloads.length)
          : -1;
        if (mwIdx < 0) {
          mwIdx = mainWorldPayloads.findIndex((p, idx) => !usedMwIdx.has(idx) && p.payloads && p.payloads.length);
        }
        if (mwIdx >= 0) {
          usedMwIdx.add(mwIdx);
          const best = mainWorldPayloads[mwIdx].payloads[0];
          const rawVal = String((best && best.val) || "").trim();
          const svgMatch = rawVal.match(/<svg\b[^>]*>[\s\S]*?<\/svg>/i);
          if (svgMatch) {
            const styleMatches = [];
            const sre = /<style\b[^>]*>([\s\S]*?)<\/style>/gi;
            let sm;
            while ((sm = sre.exec(rawVal)) !== null) styleMatches.push(sm[1]);
            const norm = normalizeSvgXmlWithCss(svgMatch[0], styleMatches.join("\n"));
            if (norm) {
              const label = extractVisualSvgLabel(norm, iv.title || mainWorldPayloads[mwIdx].title);
              const enc = encodeUtf8StringBase64(norm);
              replacement = pushAsset({
                prefix: "svg",
                ext: "svg",
                label: label || "Flowchart Diagram",
                slugLabel: label,
                contentBase64: enc.contentBase64,
                fileSize: enc.fileSize,
                mime: "image/svg+xml",
                source: "iframe_svg",
              });
            }
          } else if (/^\s*(?:flowchart|graph\s+(?:TD|TB|LR|RL|BT)|sequenceDiagram|stateDiagram|classDiagram|erDiagram)\b/i.test(rawVal)) {
            replacement = `\`\`\`mermaid\n${rawVal}\n\`\`\``;
          } else if (rawVal.length >= 20) {
            const summary = extractTextSummaryFromRawHtml(rawVal);
            if (summary.length >= 16) {
              const label = (iv.title || summary.split("\n")[0] || "Visual Diagram").slice(0, 60);
              const enc = encodeUtf8StringBase64(rawVal);
              const htmlLink = pushAsset({
                prefix: "visual",
                ext: "html",
                label: `Interactive Diagram: ${label}`,
                slugLabel: label,
                contentBase64: enc.contentBase64,
                fileSize: enc.fileSize,
                mime: "text/html",
                source: "iframe_html",
                linkOnly: true,
              });
              const quoted = summary
                .split("\n")
                .slice(0, 80)
                .map((l) => `> ${l}`)
                .join("\n");
              replacement = `${quoted}\n\n${htmlLink}`;
            }
          }
        }
      }

      markdown = markdown.split(placeholder).join(replacement);
    }
  }

  // 2) Resolve remote / blob diagram images silently in memory
  if (remoteImages.length) {
    for (const img of remoteImages) {
      const placeholder = img && img.placeholder;
      const src = String((img && img.src) || "");
      const alt = String((img && img.alt) || "Diagram Image").replace(/[\[\]\r\n]+/g, " ").trim();
      if (!placeholder || !markdown.includes(placeholder)) continue;

      let fetched = null;
      if (src.startsWith("blob:")) {
        fetched = await fetchImageBytesInTab(tabId, src);
      } else if (/^https?:\/\//i.test(src)) {
        try {
          const resp = await fetch(src, { credentials: "include", cache: "no-store" });
          if (resp.ok) {
            const mime = (resp.headers.get("content-type") || "").split(";")[0].trim().toLowerCase();
            const buf = await resp.arrayBuffer();
            if (buf.byteLength >= 256 && buf.byteLength <= 20 * 1024 * 1024 && mime.startsWith("image/")) {
              fetched = { ok: true, mime, base64: arrayBufferToBase64(buf), size: buf.byteLength };
            }
          }
        } catch (_swFetchErr) {}
        if (!fetched || !fetched.ok) {
          fetched = await fetchImageBytesInTab(tabId, src);
        }
      }

      let replacement = "";
      if (fetched && fetched.ok && fetched.base64 && String(fetched.mime || "").startsWith("image/")) {
        const mime = String(fetched.mime).toLowerCase();
        const ext = mime.includes("svg")
          ? "svg"
          : mime.includes("png")
          ? "png"
          : mime.includes("webp")
          ? "webp"
          : mime.includes("gif")
          ? "gif"
          : "jpg";
        replacement = pushAsset({
          prefix: ext === "svg" ? "svg" : "img",
          ext,
          label: alt,
          slugLabel: alt,
          contentBase64: fetched.base64,
          fileSize: fetched.size || Math.floor((fetched.base64.length * 3) / 4),
          mime,
          source: "inline_remote_img",
        });
      } else if (/^https?:\/\//i.test(src)) {
        replacement = `![${alt}](${src})`;
      }
      markdown = markdown.split(placeholder).join(replacement);
    }
  }

  markdown = markdown.replace(/\n{3,}/g, "\n\n").trim();
  return { markdown, assets };
}

// ─── Job Execution (Driven by Service Worker, immune to background tab throttling) ─

function refreshBadgeForJobs() {
  if (!wsConnected) {
    updateBadge("OFF", "#C62828");
    refreshTabBindingIndicators().catch(() => {});
    return;
  }
  let waitingHuman = false;
  for (const j of activeJobs.values()) {
    if (j.waitingHuman) waitingHuman = true;
  }
  if (waitingHuman) {
    updateBadge("!", "#EF6C00");
  } else if (activeJobs.size > 0) {
    updateBadge(String(activeJobs.size), "#1976D2");
  } else {
    updateBadge("ON", "#2E7D32");
  }
  refreshTabBindingIndicators().catch(() => {});
}

async function runRelayJob(msg) {
  const jobId = msg.job_id;
  const targetObj = msg.target || {};
  const ctx = {
    cancelled: false,
    waitingHuman: false,
    tabId: targetObj.tab_id != null ? Number(targetObj.tab_id) : null,
    site: targetObj.site || null,
    alias: targetObj.alias || null,
    threadUrl: targetObj.thread_url || null,
    title: "",
    kind: msg.kind || "send",
    state: "dispatching",
    startedAt: Date.now() / 1000,
    currentChars: 0,
    detail: "",
  };
  let unfocusedPrevTab = null;
  activeJobs.set(jobId, ctx);
  refreshBadgeForJobs();

  const emit = (payload) => {
    if (payload && payload.state) ctx.state = payload.state;
    if (payload && payload.thread_url) ctx.threadUrl = payload.thread_url;
    if (payload && payload.tab_id != null) ctx.tabId = Number(payload.tab_id);
    if (payload && payload.site) ctx.site = payload.site;
    if (payload && typeof payload.current_chars === "number") ctx.currentChars = payload.current_chars;
    if (payload && payload.detail) ctx.detail = String(payload.detail);
    sendWS({ type: "job_event", job_id: jobId, ...payload });
  };

  try {
    const tab = await resolveTargetTab(targetObj);
    ctx.tabId = tab.tab_id;
    ctx.site = tab.site;
    if (tab.url) ctx.threadUrl = tab.url;
    if (tab.title) ctx.title = tab.title;

    // Prevent Chrome from discarding this background tab while Pro thinks
    try {
      await chrome.tabs.update(tab.tab_id, { autoDiscardable: false });
    } catch (_e) {
      // ignore
    }

    // If tab was previously discarded, reload it cleanly in the background
    if (tab.discarded) {
      await chrome.tabs.reload(tab.tab_id);
      await waitTabComplete(tab.tab_id);
    }

    await ensureContentScript(tab.tab_id);

    // ── Mode 1: read_last (extract latest existing reply — or multi-turn / full conversation — without sending) ──
    if (msg.kind === "read_last") {
      let didReload = Boolean(tab.discarded);
      if (msg.reload && !tab.discarded) {
        emit({
          event: "progress",
          state: "generating",
          detail: "Reloading tab silently in background to sync latest messages",
          tab_id: tab.tab_id,
          site: tab.site,
          thread_url: tab.url,
        });
        await chrome.tabs.reload(tab.tab_id);
        await waitTabComplete(tab.tab_id, 30000);
        await ensureContentScript(tab.tab_id);
        didReload = true;
      }
      if (didReload) {
        // Wait for SPA thread hydration so assistant turns are mounted before scrolling/extracting
        const hydrateDeadline = Date.now() + 18000;
        let sawComposerAt = 0;
        while (!ctx.cancelled && Date.now() < hydrateDeadline) {
          try {
            const st = await chrome.tabs.sendMessage(tab.tab_id, { action: "check_state" });
            if (st && st.waiting_human) break;
            if (st && Number(st.assistant_count || 0) > 0) {
              await sleep(600);
              break;
            }
            if (st && st.composer_ready) {
              if (!sawComposerAt) sawComposerAt = Date.now();
              else if (Date.now() - sawComposerAt > 6000) break;
            }
          } catch (_e) {
            await ensureContentScript(tab.tab_id);
          }
          await sleep(500);
        }
      }
      if (ctx.cancelled) return;

      if (msg.all_turns || (msg.last_n_turns != null && Number(msg.last_n_turns) > 1)) {
        emit({
          event: "progress",
          state: "generating",
          detail: msg.all_turns
            ? "Scanning virtualized conversation turns top-to-bottom"
            : `Scanning latest ${msg.last_n_turns} conversation turns`,
          tab_id: tab.tab_id,
          site: tab.site,
          thread_url: tab.url,
        });
      }

      const res = await chrome.tabs.sendMessage(tab.tab_id, {
        action: "read_last",
        all_turns: Boolean(msg.all_turns),
        last_n_turns: msg.last_n_turns !== undefined ? msg.last_n_turns : null,
        turn_index: msg.turn_index !== undefined ? msg.turn_index : null,
        scroll_to_bottom: msg.scroll_to_bottom !== undefined ? Boolean(msg.scroll_to_bottom) : true,
      });
      if (!res || !res.ok) {
        if (res && res.waiting_human) {
          emit({ event: "failed", error: res.waiting_human, tab_id: tab.tab_id, site: tab.site });
        } else {
          emit({
            event: "failed",
            error: (res && res.error) || "Failed to read latest reply",
            tab_id: tab.tab_id,
            site: tab.site,
          });
        }
        return;
      }
      let downloadedFiles = [];
      let downloadDebug = [];
      let failedDownloads = [];
      const uploadedFilenames = Array.isArray(msg.uploaded_filenames) ? msg.uploaded_filenames : [];
      const resolvedVisuals = await resolveTurnVisualAssets(tab.tab_id, res);
      const finalMarkdown = resolvedVisuals.markdown;
      const inlineSvgs = resolvedVisuals.assets;
      if (msg.download_attachments) {
        emit({
          event: "progress",
          state: "generating",
          detail: "Downloading generated output attachments silently in background",
          tab_id: tab.tab_id,
          site: res.site || tab.site,
          thread_url: res.url || tab.url,
        });
        try {
          const dlRes = await captureTurnDownloads(tab.tab_id, jobId, res.site || tab.site, 60, uploadedFilenames);
          downloadedFiles = dlRes.files || [];
          downloadDebug = dlRes.debug || [];
          failedDownloads = dlRes.failedDownloads || [];
        } catch (dlErr) {
          downloadDebug = [{ error: String(dlErr && dlErr.message ? dlErr.message : dlErr) }];
        }
      }
      if (inlineSvgs.length) {
        downloadedFiles = [...downloadedFiles, ...inlineSvgs];
      }
      emit({
        event: "completed",
        markdown: finalMarkdown,
        thoughts: res.thoughts || "",
        downloaded_files: downloadedFiles,
        download_debug: downloadDebug,
        failed_downloads: failedDownloads,
        tab_id: tab.tab_id,
        site: res.site || tab.site,
        thread_url: res.url || tab.url,
        title: res.title || tab.title || "",
        model_label: res.model_label || null,
        turn_model_slug: res.turn_model_slug || null,
        thinking_sec: res.thinking_sec != null ? res.thinking_sec : null,
        downgrade_notice: res.downgrade_notice || null,
        thread_limit_reached: Boolean(res.thread_limit_reached),
        suggested_new_thread_url: res.suggested_new_thread_url || null,
        turns_count: res.turns_count != null ? res.turns_count : null,
        user_turns_count: res.user_turns_count != null ? res.user_turns_count : null,
        assistant_turns_count: res.assistant_turns_count != null ? res.assistant_turns_count : null,
        scroll_debug: res.scroll_debug || null,
        reloaded: didReload,
        delivery_mode: "read_last",
      });
      return;
    }

    // ── Mode 2: send (.md files + prompt -> wait -> extract Markdown) ──
    const deadline = Date.now() + (Number(msg.timeout_sec) || 2400) * 1000;
    const stableMs = Math.max(1000, (Number(msg.stable_sec) || 6) * 1000);

    // Wait passively if tab currently needs human login/verification or is busy
    let notifiedHuman = false;
    let lastCheckState = null;
    let preGenStartAt = 0;
    let preGenLastProgressAt = 0;
    let preGenSig = "";
    let didPreSendReload = false;
    const PRE_SEND_RELOAD_MS = 120000; // 2 min stuck pre-send -> silent reload saved thread
    const PRE_SEND_STUCK_HUMAN_MS = 180000; // +3 min after reload (or non-reloadable) -> waiting_human wakeup
    const PRE_SEND_GEMINI_POST_RELOAD_STUCK_MS = 60000; // +1 min after reload on Gemini -> fast-fail zombie Stop
    while (!ctx.cancelled && Date.now() < deadline) {
      const st = await chrome.tabs.sendMessage(tab.tab_id, { action: "check_state" });
      lastCheckState = st;
      if (st && st.thread_limit_reached) {
        const reason = st.thread_limit_reason || "Conversation has reached its maximum length.";
        notifyUser(
          `relay-limit-${jobId}`,
          "ARIS Web MD Relay: 对话已达长度上限",
          "请让 Agent 打包 Rollover 交接文档并在同 Project 新建线程接力。"
        );
        emit({
          event: "failed",
          error_code: "thread_limit_reached",
          thread_limit_reached: true,
          error: `Conversation length limit reached: ${reason}`,
          detail: "Thread reached length limit; call web_relay_rollover and send a rollover handoff brief.",
          model_label: st.model_label || null,
          suggested_new_thread_url: st.suggested_new_thread_url || null,
          tab_id: tab.tab_id,
          site: st.site || tab.site,
          thread_url: st.url || tab.url,
        });
        return;
      }
      if (st && st.waiting_human) {
        ctx.waitingHuman = true;
        refreshBadgeForJobs();
        emit({
          event: "progress",
          state: "waiting_human",
          waiting_reason: st.waiting_human,
          detail: st.waiting_human,
          tab_id: tab.tab_id,
          site: st.site || tab.site,
          thread_url: st.url || tab.url,
        });
        if (!notifiedHuman) {
          notifyUser(
            `relay-human-${jobId}`,
            "ARIS Web MD Relay 需要手动确认",
            st.waiting_human
          );
          notifiedHuman = true;
        }
        await sleep(4000);
        continue;
      }
      if (st && st.generating) {
        const nowTs = Date.now();
        const sig = `${Number(st.assistant_count || 0)}:${Number(st.last_chars || 0)}`;
        if (!preGenStartAt) {
          preGenStartAt = nowTs;
          preGenLastProgressAt = nowTs;
          preGenSig = sig;
        } else if (sig !== preGenSig) {
          preGenSig = sig;
          preGenLastProgressAt = nowTs;
        }
        const stalledMs = nowTs - preGenLastProgressAt;
        const waitedSec = Math.round((nowTs - preGenStartAt) / 1000);
        const curUrl = (st && st.url) || tab.url || "";
        const isPersistedThreadUrl = /\/(?:c|app)\/[A-Za-z0-9_-]{4,}/.test(curUrl);

        if (!didPreSendReload && isPersistedThreadUrl && stalledMs >= PRE_SEND_RELOAD_MS) {
          didPreSendReload = true;
          preGenLastProgressAt = Date.now();
          emit({
            event: "progress",
            state: "sending",
            detail: `Tab stuck in pre-send generating (${st.generating_detail || "active"}) for ${waitedSec}s; reloading thread silently in background`,
            tab_id: tab.tab_id,
            site: st.site || tab.site,
            thread_url: curUrl,
          });
          try {
            await chrome.tabs.reload(tab.tab_id);
            await waitTabComplete(tab.tab_id, 30000);
            await ensureContentScript(tab.tab_id);
            await sleep(2500);
          } catch (_reloadErr) {
            // Fall through to next check_state tick
          }
          continue;
        }

        if (
          (st.site || tab.site) === "gemini" &&
          didPreSendReload &&
          stalledMs >= PRE_SEND_GEMINI_POST_RELOAD_STUCK_MS
        ) {
          const zombieErr =
            `Gemini tab is wedged in a server-side zombie Stop state (${st.generating_detail || "stop active"}) ` +
            `for ${waitedSec}s even after page reload. Open a fresh Gemini thread (web_relay_rollover) and retry.`;
          emit({
            event: "failed",
            error_code: "gemini_stream_stalled",
            stream_stalled: true,
            stream_stall_reason: zombieErr,
            error: zombieErr,
            detail: zombieErr,
            tab_id: tab.tab_id,
            site: "gemini",
            thread_url: curUrl,
          });
          return;
        }

        if (stalledMs >= PRE_SEND_STUCK_HUMAN_MS && (didPreSendReload || !isPersistedThreadUrl)) {
          const stuckReason = `Pre-send tab stuck in generating state (${st.generating_detail || "unknown"}) for ${waitedSec}s with no output growth; inspect/refresh tab or cancel and re-send.`;
          ctx.waitingHuman = true;
          refreshBadgeForJobs();
          emit({
            event: "progress",
            state: "waiting_human",
            waiting_reason: stuckReason,
            detail: stuckReason,
            tab_id: tab.tab_id,
            site: st.site || tab.site,
            thread_url: curUrl,
          });
          if (!notifiedHuman) {
            notifyUser(
              `relay-human-${jobId}`,
              "ARIS Web MD Relay: 标签页发送前卡滞",
              stuckReason
            );
            notifiedHuman = true;
          }
          await sleep(4000);
          continue;
        }

        emit({
          event: "progress",
          state: "sending",
          detail: `Waiting for previous generation in this tab to finish (${st.generating_detail || "active"}, ${waitedSec}s)`,
          tab_id: tab.tab_id,
          site: st.site || tab.site,
          thread_url: curUrl,
        });
        await sleep(3000);
        continue;
      }
      ctx.waitingHuman = false;
      refreshBadgeForJobs();
      break;
    }
    if (ctx.cancelled) return;

    // Bound tabs can drift between jobs. Re-select before staging any files, then
    // have the content script verify again immediately before sending the turn.
    const expectedModel = msg.expected_model || null;
    if (ArisAstraPro.version(expectedModel)) {
      const ping = await chrome.tabs.sendMessage(tab.tab_id, { action: "ping" });
      if (!ping?.astra_pro_guard || ping.site !== "chatgpt") {
        emit({ event: "failed", error_code: "model_guard_unavailable",
          error: "Cannot verify the requested ChatGPT model. Reload the ChatGPT tab before retrying." });
        return;
      }
      let actual = lastCheckState?.model_label;
      if (!modelLabelsMatch(actual, expectedModel)) {
        const res = await chrome.tabs.sendMessage(tab.tab_id, {
          action: "select_model", model: expectedModel, effort: msg.select_effort || "max",
        });
        actual = res?.afterModel;
      }
      if (!modelLabelsMatch(actual, expectedModel)) {
        emit({ event: "failed", error_code: "model_mismatch", model_label: actual || null,
          error: "Requested " + expectedModel + ", active " + (actual || "unknown") + ". Nothing sent." });
        return;
      }
      if (ctx.cancelled) return;
    }

    // Chrome suspends requestAnimationFrame on hidden tabs (document.hidden === true),
    // which stalls Gemini's Angular upload preview and Send submission on inactive tabs.
    // When this tab's Chrome window is UNFOCUSED and not minimized (never stealing OS window focus
    // or interrupting a focused window!), temporarily select this tab inside that unfocused window
    // during any Gemini send job and restore the prior tab in finally().
    if (tab.site === "gemini") {
      try {
        const liveTab = await chrome.tabs.get(tab.tab_id);
        if (liveTab && !liveTab.active && liveTab.windowId != null) {
          const win = await chrome.windows.get(liveTab.windowId);
          if (win && !win.focused && win.state !== "minimized") {
            const activeInWin = await chrome.tabs.query({ windowId: liveTab.windowId, active: true });
            const prevTab = activeInWin && activeInWin[0] ? activeInWin[0] : null;
            await chrome.tabs.update(tab.tab_id, { active: true });
            if (prevTab && prevTab.id != null && prevTab.id !== tab.tab_id) {
              unfocusedPrevTab = { windowId: liveTab.windowId, prevTabId: prevTab.id, relayTabId: tab.tab_id };
            }
            await sleep(700);
          }
        }
      } catch (_visErr) {}
    }

    // Gemini zero-state background tab workaround:
    // On a brand-new never-focused `https://gemini.google.com/app` tab (0 turns),
    // submitting Turn 1 WITH file attachments triggers a Gemini SPA bug where StreamGenerate
    // stalls on `/app` with `PCck7e` retries and Stop stuck active. Submitting a tiny prompt-only
    // handshake first creates a persistent `/app/<id>` conversation, after which Turn 2 native
    // file uploads (.md/.pdf/.docx) succeed reliably in the background with zero focus stealing.
    const rawUrlForCheck = (lastCheckState && lastCheckState.url) || tab.url || "";
    let isBlankGeminiApp = false;
    try {
      isBlankGeminiApp =
        (tab.site === "gemini" || (lastCheckState && lastCheckState.site === "gemini")) &&
        Array.isArray(msg.attachments) &&
        msg.attachments.length > 0 &&
        Number((lastCheckState && lastCheckState.assistant_count) || 0) === 0 &&
        /^\/app\/?$/.test(new URL(rawUrlForCheck).pathname);
    } catch (_e) {}

    const looksLikeGeminiRefusal = (md) => {
      const compact = String(md || "").replace(/\s+/g, " ").trim();
      if (!compact || compact.length > 420) return false;
      return /((?:我只是|我是|身为)(?:一个)?(?:大型)?(?:文本|文字|语言|对话)?\s*(?:ai|人工智能|语言模型|模型|助手).{0,36}(?:理解不了|不具备|无法|不能|没法|没办法|帮不上|帮上忙|帮到你|帮不到|回答|协助|处理|超出.{0,12}(?:用途|能力|范围)|办不到|做不到)|(?:我(?:目前|现在|暂时)?(?:还)?(?:无法|不能|没法|没办法)(?:提供这方面的帮助|提供相关帮助|回答|协助|帮到你|帮上忙|处理|办到|做到)|请恕我爱莫能助).{0,24}(?:因为)?(?:我只是|我是|身为)(?:一个)?(?:大型)?(?:文本|文字|语言|人工智能|ai)?(?:语言)?模型|由于(?:程序)?代码的局限.{0,20}(?:无法|不能|没法|没办法|办不到|做不到|没法办到)|作为(?:一个)?(?:大型)?(?:人工智能|ai|文本|语言)模型.{0,30}(?:无法|不能|没法|没办法|帮不上|帮上忙|帮到你|帮不到)|(?:很?抱歉|对不起)[，,\s]*(?:我)?(?:目前|现在|暂时)?(?:还)?(?:无法|不能|没法|没办法)(?:回答|协助|提供|帮助|处理|帮上忙|帮到你)|(?:理解不了这个问题|没法帮上忙|在这方面没法帮到你|在这方面无法帮到你|无法回答这个问题|暂时无法回答)|\bi(?:'m| am)\s+(?:just\s+|only\s+)?a\s+(?:large\s+)?(?:text(?:-based)?\s+)?(?:ai|language\s+model)\b.{0,80}\b(?:can't|cannot|unable|not able)\b|\bi(?:'m| am)\s+having\s+(?:a\s+)?(?:hard|difficult|trouble)\s+time\s+(?:fulfilling|processing|completing|handling|answering)\b|\bi\s+(?:can't|cannot|am unable to|'m unable to)\s+(?:help|assist|answer|respond|fulfill)\s+(?:you\s+)?(?:with\s+)?(?:that|this|your request)\b|\bsomething\s+went\s+wrong\.?(?:\s+please\s+try\s+again\.?)?$)/i.test(
        compact
      );
    };

    if (isBlankGeminiApp) {
      emit({
        event: "progress",
        state: "sending",
        detail: "Initializing new Gemini conversation thread before native file upload",
        tab_id: tab.tab_id,
        site: "gemini",
        thread_url: rawUrlForCheck,
      });
      try {
        const bootSub = await chrome.tabs.sendMessage(tab.tab_id, {
          action: "submit_turn",
          prompt: "请仅回复“就绪”二字，我马上在同一对话中上传附件与正式指令。",
          attachments: [],
          mode: "auto",
        });
        if (bootSub && bootSub.waiting_human) {
          notifyUser(
            `relay-human-${jobId}`,
            "ARIS Web MD Relay 需要手动确认",
            bootSub.waiting_human
          );
          emit({
            event: "failed",
            error: bootSub.waiting_human,
            tab_id: tab.tab_id,
            site: "gemini",
            thread_url: bootSub.url || rawUrlForCheck,
          });
          return;
        }
        if (bootSub && bootSub.ok) {
          const bootDeadline = Math.min(deadline, Date.now() + 90000);
          let bootStableSince = null;
          while (!ctx.cancelled && Date.now() < bootDeadline) {
            await sleep(1500);
            let bp = null;
            try {
              bp = await chrome.tabs.sendMessage(tab.tab_id, {
                action: "poll_turn",
                baseline: bootSub.baseline,
              });
            } catch (_e) {
              continue;
            }
            if (bp && bp.url && /\/app\/[a-z0-9_-]+/i.test(bp.url)) {
              tab.url = bp.url;
            }
            if (bp && bp.phase === "idle_with_new_reply") {
              if (looksLikeGeminiRefusal(bp.markdown)) {
                emit({
                  event: "failed",
                  error_code: "gemini_refusal",
                  error: `Gemini refused bootstrap handshake (${String(bp.markdown || "").trim().slice(0, 120)})`,
                  detail: "Gemini account returned blanket refusal on handshake; failover to alternate Chrome profile recommended.",
                  tab_id: tab.tab_id,
                  site: "gemini",
                  thread_url: bp.url || tab.url,
                });
                return;
              }
              if (!bootStableSince) bootStableSince = Date.now();
              if (Date.now() - bootStableSince >= 2000) {
                await sleep(1200);
                break;
              }
            } else {
              bootStableSince = null;
            }
          }
        }
      } catch (_bootErr) {
        // Fall through cleanly and attempt normal submission
      }
      if (ctx.cancelled) return;
    }

    emit({
      event: "progress",
      state: "sending",
      detail: "Attaching files and submitting prompt in background tab",
      tab_id: tab.tab_id,
      site: tab.site,
      thread_url: tab.url,
    });

    const staged = await stageAttachmentsIfNeeded(tab.tab_id, msg.attachments || [], jobId, emit, tab);

    let sub;
    try {
      sub = await chrome.tabs.sendMessage(tab.tab_id, {
        action: "submit_turn",
        expected_model: expectedModel,
        prompt: msg.prompt || "",
        attachments: staged.attachments,
        transferId: staged.transferId,
        mode: msg.mode || "auto",
      });
    } finally {
      if (staged.transferId) {
        chrome.tabs
          .sendMessage(tab.tab_id, { action: "clear_staged_attachments", transferId: staged.transferId })
          .catch(() => {});
      }
    }

    if (!sub || !sub.ok) {
      if (sub && sub.waiting_human) {
        notifyUser(
          `relay-human-${jobId}`,
          "ARIS Web MD Relay 需要手动确认",
          sub.waiting_human
        );
      } else if (sub && sub.thread_limit_reached) {
        notifyUser(
          `relay-limit-${jobId}`,
          "ARIS Web MD Relay: 对话已达长度上限",
          "请让 Agent 打包 Rollover 交接文档并在同 Project 新建线程接力。"
        );
      }
      emit({
        event: "failed",
        error: (sub && (sub.waiting_human || sub.error)) || "Failed to submit turn",
        error_code: (sub && sub.error_code) || null,
        thread_limit_reached: Boolean(sub && sub.thread_limit_reached),
        model_label: (sub && sub.model_label) || null,
        suggested_new_thread_url: (sub && sub.suggested_new_thread_url) || null,
        tab_id: tab.tab_id,
        site: (sub && sub.site) || tab.site,
        thread_url: (sub && sub.url) || tab.url,
      });
      return;
    }

    const baseline = sub.baseline;
    const deliveryMode = sub.deliveryMode || "attach";
    const tabHiddenAtSubmit = Boolean(sub && sub.tabHidden);
    const visibilityAtSubmit = (sub && sub.visibilityState) || null;
    const isPermanentConvUrl = (u) =>
      isSpecificConversationUrl(u) && !/\/c\/local-chatgpt/i.test(String(u || ""));
    let expectedConvUrl = null;
    if (isPermanentConvUrl(msg.target && msg.target.thread_url)) {
      expectedConvUrl = normalizeThreadUrl(msg.target.thread_url);
    } else if (isPermanentConvUrl(sub.url)) {
      expectedConvUrl = normalizeThreadUrl(sub.url);
    } else if (isPermanentConvUrl(tab.url)) {
      expectedConvUrl = normalizeThreadUrl(tab.url);
    }

    emit({
      event: "progress",
      state: "generating",
      detail: "Prompt submitted; waiting for model response",
      delivery_mode: deliveryMode,
      tab_id: tab.tab_id,
      site: sub.site || tab.site,
      thread_url: expectedConvUrl || sub.url || tab.url,
    });

    // Poll loop driven from Service Worker (unaffected by background-tab timer throttling)
    let lastStableSig = null;
    let stableSince = null;
    let sendingSince = Date.now();
    let sawGenerating = false;
    let humanNotifiedDuringRun = false;
    let detachedRecoveryCount = 0;
    // Gemini mid-generation zombie-Stop detection (strictly Gemini-only; never interrupts ChatGPT 6 Pro deep thinking!)
    let genLastChars = -1;
    let genLastSig = "";
    let genLastGrowthAt = 0;
    let didMidGenReload = false;
    let didPostGenReload = false;
    const GEMINI_STREAM_FREEZE_MS = 180000; // 3 min frozen with >0 streamed chars
    const GEMINI_ZERO_CHAR_STALL_MS = 360000; // 6 min frozen with 0 chars & Stop stuck lit
    const GEMINI_POST_RELOAD_GRACE_MS = 90000; // 90s grace after reload to confirm server-side zombie Stop

    while (!ctx.cancelled && Date.now() < deadline) {
      await sleep(3000);
      if (ctx.cancelled) return;

      // Guard: if the user clicked a DIFFERENT chat in this same tab while Pro was thinking,
      // silently detach polling to an existing or fresh background tab holding expectedConvUrl
      // so we NEVER kill the job, NEVER read the wrong chat, and NEVER disturb the user's tab!
      if (expectedConvUrl) {
        let curTabUrl = null;
        try {
          const liveTab = await chrome.tabs.get(tab.tab_id);
          curTabUrl = normalizeThreadUrl(liveTab && liveTab.url);
        } catch (_e) {
          curTabUrl = null;
        }
        const onExpected =
          curTabUrl && (curTabUrl === expectedConvUrl || curTabUrl.startsWith(expectedConvUrl + "/"));
        if (!onExpected) {
          const allTabs = await listSupportedTabs();
          const matchTab = allTabs.find((t) => {
            const u = normalizeThreadUrl(t.url);
            return u === expectedConvUrl || u.startsWith(expectedConvUrl + "/");
          });
          if (matchTab) {
            tab.tab_id = matchTab.tab_id;
            tab.url = matchTab.url;
            ctx.tabId = matchTab.tab_id;
            await chrome.tabs.update(tab.tab_id, { autoDiscardable: false }).catch(() => {});
            await ensureContentScript(tab.tab_id);
          } else if (detachedRecoveryCount < 3) {
            detachedRecoveryCount += 1;
            const createOpts = { url: expectedConvUrl, active: false };
            const sameSite = allTabs.find((t) => t.site === (tab.site || "chatgpt"));
            if (sameSite && sameSite.window_id != null) createOpts.windowId = sameSite.window_id;
            const created = await chrome.tabs.create(createOpts);
            await chrome.tabs.update(created.id, { autoDiscardable: false }).catch(() => {});
            const ready = await waitTabComplete(created.id, 30000);
            tab.tab_id = ready.id;
            tab.url = ready.url || expectedConvUrl;
            ctx.tabId = ready.id;
            await ensureContentScript(tab.tab_id);
          }
          lastStableSig = null;
          stableSince = null;
          sendingSince = Date.now();
          continue;
        }
      }

      let poll;
      try {
        poll = await chrome.tabs.sendMessage(tab.tab_id, {
          action: "poll_turn",
          baseline,
          jobId,
        });
      } catch (_e) {
        // Tab may have navigated (e.g., from / to /c/<new-id>); re-inject cleanly
        try {
          await ensureContentScript(tab.tab_id);
          continue;
        } catch (err2) {
          if (expectedConvUrl && detachedRecoveryCount < 3) {
            // Tab was closed by user — re-open expectedConvUrl silently in background
            continue;
          }
          emit({
            event: "failed",
            error: `Lost target Chrome tab during generation: ${err2.message || err2}`,
            tab_id: tab.tab_id,
            site: tab.site,
          });
          return;
        }
      }

      if (!poll || !poll.ok) continue;

      if (!expectedConvUrl && isPermanentConvUrl(poll.url)) {
        expectedConvUrl = normalizeThreadUrl(poll.url);
      } else if (expectedConvUrl && poll.url) {
        const pNorm = normalizeThreadUrl(poll.url);
        if (pNorm !== expectedConvUrl && !pNorm.startsWith(expectedConvUrl + "/")) {
          // User navigated mid-poll; next loop iteration will silently detach to expectedConvUrl
          continue;
        }
      }

      if (poll.phase === "waiting_human") {
        ctx.waitingHuman = true;
        refreshBadgeForJobs();
        emit({
          event: "progress",
          state: "waiting_human",
          waiting_reason: poll.waiting_reason,
          detail: poll.waiting_reason,
          tab_id: tab.tab_id,
          site: poll.site || tab.site,
          thread_url: poll.url,
        });
        if (!humanNotifiedDuringRun) {
          notifyUser(
            `relay-human-${jobId}`,
            "ARIS Web MD Relay 需要手动确认",
            poll.waiting_reason || "Please check Chrome tab."
          );
          humanNotifiedDuringRun = true;
        }
        lastStableSig = null;
        stableSince = null;
        sendingSince = Date.now();
        continue;
      }

      ctx.waitingHuman = false;
      refreshBadgeForJobs();

      if (poll.phase === "error") {
        emit({
          event: "failed",
          error: poll.error || "Web model reported an error",
          tab_id: tab.tab_id,
          site: poll.site || tab.site,
          thread_url: poll.url,
        });
        return;
      }

      if (poll.phase === "generating") {
        sawGenerating = true;
        sendingSince = Date.now();
        didPostGenReload = false;
        lastStableSig = null;
        stableSince = null;

        const pollSite = poll.site || tab.site;
        const curChars = Number(poll.current_chars || 0);
        const curSig = String(poll.signature || curChars);
        if (genLastGrowthAt === 0 || curChars !== genLastChars || (curChars > 0 && curSig !== genLastSig)) {
          genLastChars = curChars;
          genLastSig = curSig;
          genLastGrowthAt = Date.now();
          didMidGenReload = false;
        } else if (pollSite === "gemini") {
          const stalledMs = Date.now() - genLastGrowthAt;
          const stallLimitMs = didMidGenReload
            ? GEMINI_POST_RELOAD_GRACE_MS
            : curChars > 0
            ? GEMINI_STREAM_FREEZE_MS
            : GEMINI_ZERO_CHAR_STALL_MS;
          if (stalledMs >= stallLimitMs) {
            const reloadableUrl = expectedConvUrl || (isPermanentConvUrl(poll.url) ? normalizeThreadUrl(poll.url) : null);
            if (!didMidGenReload && reloadableUrl) {
              didMidGenReload = true;
              genLastGrowthAt = Date.now();
              emit({
                event: "progress",
                state: "generating",
                detail: `Gemini output frozen at ${curChars} chars for ${Math.round(stalledMs / 1000)}s with Stop active; silently reloading thread once to verify server state`,
                current_chars: curChars,
                delivery_mode: deliveryMode,
                tab_id: tab.tab_id,
                site: "gemini",
                thread_url: reloadableUrl,
              });
              try {
                await chrome.tabs.reload(tab.tab_id);
                await waitTabComplete(tab.tab_id, 30000);
                await ensureContentScript(tab.tab_id);
                await sleep(2500);
              } catch (_midReloadErr) {}
              continue;
            }
            // Confirmed server-side zombie Stop button: rescue partial output if >0 chars, else fast-fail!
            if (curChars > 0) {
              let rescued = null;
              try {
                rescued = await chrome.tabs.sendMessage(tab.tab_id, {
                  action: "read_last",
                  scroll_to_bottom: true,
                });
              } catch (_rescueErr) {}
              if (rescued && rescued.ok && rescued.markdown) {
                const rescuedVisuals = await resolveTurnVisualAssets(tab.tab_id, rescued);
                const stallReason =
                  `Gemini server-side zombie Stop detected (stream froze at ${rescuedVisuals.markdown.length} chars ` +
                  `even after reload); saved rescued partial output cleanly. Inspect tail for truncation and open a fresh thread before next send.`;
                emit({
                  event: "completed",
                  markdown: rescuedVisuals.markdown,
                  thoughts: rescued.thoughts || "",
                  downloaded_files: rescuedVisuals.assets,
                  download_debug: [],
                  tab_id: tab.tab_id,
                  site: "gemini",
                  thread_url: rescued.url || poll.url || tab.url,
                  title: rescued.title || poll.title || "",
                  model_label: rescued.model_label || poll.model_label || null,
                  turn_model_slug: rescued.turn_model_slug || null,
                  thinking_sec: rescued.thinking_sec != null ? rescued.thinking_sec : null,
                  downgrade_notice: rescued.downgrade_notice || null,
                  thread_limit_reached: Boolean(rescued.thread_limit_reached),
                  suggested_new_thread_url: rescued.suggested_new_thread_url || null,
                  assistant_turns_count: rescued.assistant_turns_count != null ? rescued.assistant_turns_count : null,
                  reloaded: didMidGenReload,
                  stream_stalled: true,
                  stream_stall_reason: stallReason,
                  delivery_mode: deliveryMode,
                });
                return;
              }
            }
            const zeroErr =
              `Gemini server-side zombie Stop detected (${curChars} chars with Stop button stuck lit after reload); ` +
              `open a fresh Gemini thread (web_relay_rollover) and retry.`;
            emit({
              event: "failed",
              error_code: "gemini_stream_stalled",
              stream_stalled: true,
              stream_stall_reason: zeroErr,
              error: zeroErr,
              detail: zeroErr,
              tab_id: tab.tab_id,
              site: "gemini",
              thread_url: poll.url || tab.url,
            });
            return;
          }
        }

        emit({
          event: "progress",
          state: "generating",
          detail: poll.detail || "Generating response",
          current_chars: curChars,
          delivery_mode: deliveryMode,
          tab_id: tab.tab_id,
          site: pollSite,
          thread_url: poll.url,
        });
        continue;
      }

      if (poll.phase === "sending") {
        lastStableSig = null;
        stableSince = null;
        const pollSite = poll.site || tab.site;
        // Before generation ever starts: 90s grace. After Pro already started thinking:
        // allow 180s continuous transition, then on ChatGPT silently reload once to recover
        // any dropped SSE stream or mounted writing-block UI before allowing another 240s!
        const graceMs = sawGenerating ? (didPostGenReload ? 240000 : 180000) : 90000;
        if (Date.now() - sendingSince > graceMs) {
          const reloadableUrl = expectedConvUrl || (isPermanentConvUrl(poll.url) ? normalizeThreadUrl(poll.url) : null);
          if (sawGenerating && pollSite === "chatgpt" && !didPostGenReload && reloadableUrl) {
            didPostGenReload = true;
            sendingSince = Date.now();
            emit({
              event: "progress",
              state: "generating",
              detail: "ChatGPT spinner absent for 180s; silently reloading thread once to resync Pro thinking/reply state",
              tab_id: tab.tab_id,
              site: pollSite,
              thread_url: reloadableUrl,
            });
            try {
              await chrome.tabs.reload(tab.tab_id);
              await waitTabComplete(tab.tab_id, 30000);
              await ensureContentScript(tab.tab_id);
              await sleep(2500);
            } catch (_postReloadErr) {}
            continue;
          }
          emit({
            event: "failed",
            error: sawGenerating
              ? "Generation spinner disappeared without producing a new reply (even after reload). Check the Chrome tab."
              : "No response started within 90s after clicking Send. Check if the tab requires input or hit a limit.",
            tab_id: tab.tab_id,
            site: pollSite,
            thread_url: poll.url,
          });
          return;
        }
        emit({
          event: "progress",
          state: sawGenerating ? "generating" : "sending",
          detail: sawGenerating
            ? (didPostGenReload ? "Waiting after reload for ChatGPT Pro reply to settle" : "Waiting across thinking-step UI transition")
            : (poll.detail || "Waiting for generation to begin"),
          tab_id: tab.tab_id,
          site: pollSite,
          thread_url: poll.url,
        });
        continue;
      }

      if (poll.phase === "idle_with_new_reply") {
        if (poll.signature && poll.signature === lastStableSig) {
          if (Date.now() - stableSince >= stableMs) {
            let downloadedFiles = [];
            let downloadDebug = [];
            let failedDownloads = [];
            const uploadedFilenames = Array.isArray(msg.uploaded_filenames)
              ? msg.uploaded_filenames
              : Array.isArray(msg.attachments)
              ? msg.attachments.map((a) => a && a.name).filter(Boolean)
              : [];
            const resolvedVisuals = await resolveTurnVisualAssets(tab.tab_id, poll);
            const finalMarkdown = resolvedVisuals.markdown;
            const inlineSvgs = resolvedVisuals.assets;
            if (msg.download_attachments) {
              emit({
                event: "progress",
                state: "generating",
                detail: "Downloading generated output attachments silently in background",
                current_chars: poll.current_chars || 0,
                delivery_mode: deliveryMode,
                tab_id: tab.tab_id,
                site: poll.site || tab.site,
                thread_url: poll.url,
              });
              try {
                const dlRes = await captureTurnDownloads(
                  tab.tab_id,
                  jobId,
                  poll.site || tab.site,
                  60,
                  uploadedFilenames
                );
                downloadedFiles = dlRes.files || [];
                downloadDebug = dlRes.debug || [];
                failedDownloads = dlRes.failedDownloads || [];
              } catch (dlErr) {
                downloadDebug = [{ error: String(dlErr && dlErr.message ? dlErr.message : dlErr) }];
              }
            }
            if (inlineSvgs.length) {
              downloadedFiles = [...downloadedFiles, ...inlineSvgs];
            }
            emit({
              event: "completed",
              markdown: finalMarkdown,
              thoughts: poll.thoughts || "",
              downloaded_files: downloadedFiles,
              download_debug: downloadDebug,
              failed_downloads: failedDownloads,
              tab_id: tab.tab_id,
              site: poll.site || tab.site,
              thread_url: poll.url,
              title: poll.title || "",
              model_label: poll.model_label || null,
              turn_model_slug: poll.turn_model_slug || null,
              thinking_sec: poll.thinking_sec != null ? poll.thinking_sec : null,
              downgrade_notice: poll.downgrade_notice || null,
              thread_limit_reached: Boolean(poll.thread_limit_reached),
              suggested_new_thread_url: poll.suggested_new_thread_url || null,
              assistant_turns_count: poll.assistant_turns_count != null ? poll.assistant_turns_count : null,
              delivery_mode: deliveryMode,
              tab_hidden_at_submit: tabHiddenAtSubmit,
              visibility_at_submit: visibilityAtSubmit,
            });
            return;
          }
        } else {
          lastStableSig = poll.signature;
          stableSince = Date.now();
        }
        emit({
          event: "progress",
          state: "generating",
          detail: `Verifying output stability (${poll.current_chars || 0} chars)`,
          current_chars: poll.current_chars || 0,
          delivery_mode: deliveryMode,
          tab_id: tab.tab_id,
          site: poll.site || tab.site,
          thread_url: poll.url,
        });
      }
    }

    if (!ctx.cancelled) {
      emit({
        event: "failed",
        error: `Timed out after ${msg.timeout_sec || 2400}s waiting for web reply`,
        tab_id: ctx.tabId,
        site: ctx.site,
      });
    }
  } catch (err) {
    emit({
      event: "failed",
      error: String(err && err.message ? err.message : err),
      tab_id: ctx.tabId,
      site: ctx.site,
    });
  } finally {
    if (unfocusedPrevTab) {
      try {
        const win = await chrome.windows.get(unfocusedPrevTab.windowId);
        const curActive = await chrome.tabs.query({ windowId: unfocusedPrevTab.windowId, active: true });
        if (win && !win.focused && curActive && curActive[0] && curActive[0].id === unfocusedPrevTab.relayTabId) {
          await chrome.tabs.update(unfocusedPrevTab.prevTabId, { active: true });
        }
      } catch (_restoreErr) {}
    }
    activeJobs.delete(jobId);
    refreshBadgeForJobs();
  }
}

function modelLabelsMatch(actual, expected) {
  if (!expected) return true;
  if (!actual) return false;
  if (ArisAstraPro.version(expected)) return ArisAstraPro.matches(actual, expected);
  const norm = (s) =>
    String(s)
      .trim()
      .toLowerCase()
      .replace(/^(?:chatgpt|gpt|gemini)[\s-]+/i, "")
      .replace(/\s+/g, " ");
  const a = norm(actual);
  const e = norm(expected);
  if (!a) return false;
  if (a === e) return true;
  // Never let a standard effort label satisfy a Pro request.
  if (/\bpro\b/.test(e) && !/\bpro\b/.test(a)) return false;
  // Generic Astra requests still require an Astra label.
  if (/\bastra\b/.test(e) && !/\bastra\b/.test(a)) return false;
  // Enforce version boundary so "6.2 pro" never matches "6 pro"
  const esc = e.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const prefix = /^\d/.test(e) ? "(?<![.\\d])" : "(?<![a-z0-9])";
  const suffix = /\d$/.test(e) ? "(?![.\\d])" : "(?![a-z0-9])";
  try {
    return new RegExp(`${prefix}${esc}${suffix}`, "i").test(a);
  } catch (_e) {
    return a.includes(e);
  }
}

async function handleDaemonMessage(msg) {
  const type = msg.type;
  if (type === "hello_ack" || type === "bindings_sync") {
    cachedBindings = msg.bindings || {};
    if (msg.client_id) {
      cachedProfileId = String(msg.client_id);
    }
    await chrome.storage.local.set({ bindings: cachedBindings });
    await refreshTabBindingIndicators();
    return;
  }
  if (type === "pong") {
    lastPongAt = Date.now();
    return;
  }
  if (type === "rpc") {
    if (msg.action === "list_tabs") {
      const tabs = await listSupportedTabs();
      sendWS({ type: "rpc_result", req_id: msg.req_id, ok: true, tabs });
      return;
    }
    if (msg.action === "dom_probe") {
      try {
        const tab = await resolveTargetTab(msg.params || {});
        await ensureContentScript(tab.tab_id);
        const probe = await chrome.tabs.sendMessage(tab.tab_id, { action: "dom_probe" });
        sendWS({ type: "rpc_result", req_id: msg.req_id, ok: true, tab_id: tab.tab_id, probe });
      } catch (err) {
        sendWS({ type: "rpc_result", req_id: msg.req_id, ok: false, error: String(err) });
      }
      return;
    }
    if (msg.action === "select_model") {
      try {
        const p = msg.params || {};
        const tab = await resolveTargetTab(p);
        await ensureContentScript(tab.tab_id);
        const res = await chrome.tabs.sendMessage(tab.tab_id, {
          action: "select_model",
          model: p.model || null,
          effort: p.effort || null,
        });
        sendWS({ type: "rpc_result", req_id: msg.req_id, ok: Boolean(res && res.ok), tab_id: tab.tab_id, result: res });
      } catch (err) {
        sendWS({ type: "rpc_result", req_id: msg.req_id, ok: false, error: String(err) });
      }
      return;
    }
    if (msg.action === "close_tab") {
      try {
        const tid = Number((msg.params || {}).tab_id);
        if (!Number.isInteger(tid) || tid <= 0) {
          throw new Error("invalid tab_id");
        }
        await chrome.tabs.remove(tid);
        await broadcastTabs();
        sendWS({ type: "rpc_result", req_id: msg.req_id, ok: true, tab_id: tid });
      } catch (err) {
        sendWS({ type: "rpc_result", req_id: msg.req_id, ok: false, error: String(err) });
      }
      return;
    }
    if (msg.action === "open_new_thread") {
      try {
        const p = msg.params || {};
        const site = p.site || classifySite(p.url) || "chatgpt";
        const targetUrl = p.url || SITE_HOME[site] || SITE_HOME.chatgpt;
        const expectedModel = p.expected_model || null;
        const selectModel = p.select_model || null;
        const selectEffort = p.select_effort || null;

        // Open silently in background tab inside the SAME Chrome window as existing same-site tabs
        const existingTabs = await listSupportedTabs();
        const sameSiteTab = existingTabs.find((t) => t.site === site) || existingTabs[0] || null;
        const createOpts = { url: targetUrl, active: false };
        if (sameSiteTab && sameSiteTab.window_id != null) {
          createOpts.windowId = sameSiteTab.window_id;
        }
        const created = await chrome.tabs.create(createOpts);
        await chrome.tabs.update(created.id, { autoDiscardable: false });
        const ready = await waitTabComplete(created.id, 30000);
        await ensureContentScript(ready.id);

        // Wait briefly for SPA composer and model selector to finish mounting
        let st = null;
        const mountDeadline = Date.now() + 10000;
        while (Date.now() < mountDeadline) {
          try {
            st = await chrome.tabs.sendMessage(ready.id, { action: "check_state" });
            if (st && (st.composer_ready || st.waiting_human)) break;
          } catch (_e) {}
          await sleep(500);
        }

        // Automatically select requested model & reasoning effort if composer is ready
        let modelSelection = null;
        if (st && st.composer_ready && !st.waiting_human && (selectModel || selectEffort)) {
          try {
            modelSelection = await chrome.tabs.sendMessage(ready.id, {
              action: "select_model",
              model: selectModel,
              effort: selectEffort,
            });
            await sleep(400);
            st = await chrome.tabs.sendMessage(ready.id, { action: "check_state" });
          } catch (selErr) {
            modelSelection = { ok: false, error: String(selErr) };
          }
        }

        const actualModel = (st && st.model_label) || (modelSelection && modelSelection.afterModel) || null;
        const expCheck = expectedModel || selectModel || null;
        const matches = modelLabelsMatch(actualModel, expCheck);
        await broadcastTabs();

        sendWS({
          type: "rpc_result",
          req_id: msg.req_id,
          ok: true,
          tab_id: ready.id,
          site: (st && st.site) || classifySite(ready.url) || site,
          url: (st && st.url) || ready.url || targetUrl,
          title: (st && st.title) || ready.title || "",
          model_label: actualModel,
          expected_model: expCheck,
          model_matches: matches,
          model_selection: modelSelection,
          composer_ready: Boolean(st && st.composer_ready),
          waiting_human: (st && st.waiting_human) || null,
        });
      } catch (err) {
        sendWS({ type: "rpc_result", req_id: msg.req_id, ok: false, error: String(err) });
      }
      return;
    }
    sendWS({ type: "rpc_result", req_id: msg.req_id, ok: false, error: `unknown rpc: ${msg.action}` });
    return;
  }
  if (type === "run_job") {
    // Run asynchronously so concurrent jobs on different tabs do not block each other
    runRelayJob(msg);
    return;
  }
  if (type === "cancel_job") {
    const ctx = activeJobs.get(msg.job_id);
    if (ctx) {
      ctx.cancelled = true;
      refreshBadgeForJobs();
    }
    return;
  }
}

// ─── Popup & Lifecycle Events ────────────────────────────────────────────────

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg && msg.type === "sw_sleep") {
    const ms = Math.max(0, Math.min(Number(msg.ms) || 0, 15000));
    setTimeout(() => sendResponse({ ok: true }), ms);
    return true;
  }
  if (msg && msg.type === "arm_file_input_trap") {
    const tabId = sender && sender.tab && sender.tab.id;
    if (!tabId) {
      sendResponse({ ok: false, error: "missing sender tab id" });
      return false;
    }
    chrome.scripting
      .executeScript({
        target: { tabId },
        world: "MAIN",
        args: [String(msg.captureId || "")],
        func: (captureId) => {
          const w = window;
          if (!w.__arisOrigElClick) {
            w.__arisOrigElClick = HTMLElement.prototype.click;
          }
          if (!w.__arisOrigInputClick) {
            w.__arisOrigInputClick = HTMLInputElement.prototype.click;
          }
          if (!w.__arisOrigShowPicker && typeof HTMLInputElement.prototype.showPicker === "function") {
            w.__arisOrigShowPicker = HTMLInputElement.prototype.showPicker;
          }
          if (!w.__arisOrigDispatch) {
            w.__arisOrigDispatch = EventTarget.prototype.dispatchEvent;
          }
          if (!w.__arisOrigOpenPicker && typeof w.showOpenFilePicker === "function") {
            w.__arisOrigOpenPicker = w.showOpenFilePicker;
          }
          w.__arisCaptureId = captureId;
          w.__arisCaptureExpire = Date.now() + 20000;
          w.__arisOpenPickerCalled = false;
          const isTargetFileInput = (el) =>
            Boolean(
              el &&
              el.tagName === "INPUT" &&
              String(el.type || "").toLowerCase() === "file" &&
              w.__arisCaptureId === captureId &&
              Date.now() < w.__arisCaptureExpire
            );
          const markCaptured = (el) => {
            el.setAttribute("data-aris-captured-file-input", captureId);
            if (!el.isConnected) {
              el.setAttribute("data-aris-temp-attached", captureId);
              el.style.cssText =
                "display:none!important;position:fixed!important;left:-9999px!important;top:-9999px!important;";
              (document.body || document.documentElement).appendChild(el);
            }
          };
          HTMLElement.prototype.click = function () {
            if (isTargetFileInput(this)) {
              markCaptured(this);
              return;
            }
            return w.__arisOrigElClick.apply(this, arguments);
          };
          HTMLInputElement.prototype.click = function () {
            if (isTargetFileInput(this)) {
              markCaptured(this);
              return;
            }
            return w.__arisOrigInputClick.apply(this, arguments);
          };
          if (w.__arisOrigShowPicker) {
            HTMLInputElement.prototype.showPicker = function () {
              if (isTargetFileInput(this)) {
                markCaptured(this);
                return;
              }
              return w.__arisOrigShowPicker.apply(this, arguments);
            };
          }
          if (w.__arisOrigOpenPicker) {
            w.showOpenFilePicker = function () {
              if (w.__arisCaptureId === captureId && Date.now() < w.__arisCaptureExpire) {
                w.__arisOpenPickerCalled = true;
                return Promise.reject(new DOMException("Intercepted by ARIS relay", "AbortError"));
              }
              return w.__arisOrigOpenPicker.apply(this, arguments);
            };
          }
          EventTarget.prototype.dispatchEvent = function (ev) {
            if (ev && ev.type === "click" && isTargetFileInput(this)) {
              markCaptured(this);
              return true;
            }
            return w.__arisOrigDispatch.apply(this, arguments);
          };
          const restore = () => {
            if (w.__arisCaptureId === captureId) {
              if (w.__arisOrigElClick) HTMLElement.prototype.click = w.__arisOrigElClick;
              if (w.__arisOrigInputClick) HTMLInputElement.prototype.click = w.__arisOrigInputClick;
              if (w.__arisOrigShowPicker) HTMLInputElement.prototype.showPicker = w.__arisOrigShowPicker;
              if (w.__arisOrigOpenPicker) w.showOpenFilePicker = w.__arisOrigOpenPicker;
              if (w.__arisOrigDispatch) EventTarget.prototype.dispatchEvent = w.__arisOrigDispatch;
              w.__arisCaptureId = null;
            }
          };
          if (w.__arisCaptureTimer) clearTimeout(w.__arisCaptureTimer);
          w.__arisCaptureTimer = setTimeout(restore, 20000);
        },
      })
      .then(() => sendResponse({ ok: true }))
      .catch((err) => sendResponse({ ok: false, error: String(err) }));
    return true;
  }
  if (msg && msg.type === "main_world_click_marker") {
    const tabId = sender && sender.tab && sender.tab.id;
    if (!tabId) {
      sendResponse({ ok: false, error: "missing sender tab id" });
      return false;
    }
    chrome.scripting
      .executeScript({
        target: { tabId },
        world: "MAIN",
        args: [String(msg.marker || "")],
        func: (marker) => {
          const findDeep = (root) => {
            const direct = root.querySelector(`[data-aris-click-marker="${marker}"]`);
            if (direct) return direct;
            for (const n of root.querySelectorAll("*")) {
              if (n.shadowRoot) {
                const hit = findDeep(n.shadowRoot);
                if (hit) return hit;
              }
            }
            return null;
          };
          const el = findDeep(document);
          if (!el) return { ok: false, reason: "not_found" };
          const r = el.getBoundingClientRect();
          const opts = {
            bubbles: true,
            cancelable: true,
            composed: true,
            view: window,
            clientX: r.left + r.width / 2,
            clientY: r.top + r.height / 2,
          };
          try {
            el.dispatchEvent(new PointerEvent("pointerdown", opts));
            el.dispatchEvent(new MouseEvent("mousedown", opts));
            el.dispatchEvent(new PointerEvent("pointerup", opts));
            el.dispatchEvent(new MouseEvent("mouseup", opts));
          } catch (_e) {}
          el.click();
          if (typeof window.__arisRafPumpFlush === "function") {
            try { window.__arisRafPumpFlush(); } catch (_e) {}
          }
          return { ok: true, openPickerCalled: Boolean(window.__arisOpenPickerCalled) };
        },
      })
      .then((res) => sendResponse((res && res[0] && res[0].result) || { ok: true }))
      .catch((err) => sendResponse({ ok: false, error: String(err) }));
    return true;
  }
  if (msg && msg.type === "main_world_fire_file_change") {
    const tabId = sender && sender.tab && sender.tab.id;
    if (!tabId) {
      sendResponse({ ok: false, error: "missing sender tab id" });
      return false;
    }
    chrome.scripting
      .executeScript({
        target: { tabId },
        world: "MAIN",
        args: [String(msg.marker || "")],
        func: (marker) => {
          const findDeep = (root) => {
            const direct = root.querySelector(`[data-aris-file-target="${marker}"]`);
            if (direct) return direct;
            for (const n of root.querySelectorAll("*")) {
              if (n.shadowRoot) {
                const hit = findDeep(n.shadowRoot);
                if (hit) return hit;
              }
            }
            return null;
          };
          const el = findDeep(document);
          if (!el) return { ok: false, reason: "not_found" };
          const count = el.files ? el.files.length : 0;
          el.dispatchEvent(new Event("change", { bubbles: true, composed: true }));
          if (typeof window.__arisRafPumpFlush === "function") {
            try { window.__arisRafPumpFlush(); } catch (_e) {}
          }
          return { ok: true, filesCount: count };
        },
      })
      .then((res) => sendResponse((res && res[0] && res[0].result) || { ok: true }))
      .catch((err) => sendResponse({ ok: false, error: String(err) }));
    return true;
  }
  if (msg && msg.type === "main_world_raf_pump") {
    const tabId = sender && sender.tab && sender.tab.id;
    if (!tabId) {
      sendResponse({ ok: false, error: "missing sender tab id" });
      return false;
    }
    const mode = String(msg.mode || "flush");
    (async () => {
      try {
        if (mode === "start" || mode === "flush") {
          // Idempotently ensure gemini_raf_shim.js is installed in MAIN world (covers already-open tabs too)
          await chrome.scripting.executeScript({
            target: { tabId },
            world: "MAIN",
            files: ["gemini_raf_shim.js"],
          });
        }
        const res = await chrome.scripting.executeScript({
          target: { tabId },
          world: "MAIN",
          args: [mode],
          func: (m) => {
            const root = document.documentElement;
            if (m === "start") {
              if (root) root.setAttribute("data-aris-raf-pump", "1");
              try { window.dispatchEvent(new CustomEvent("aris-raf-pump-on")); } catch (_e) {}
            } else if (m === "flush") {
              if (typeof window.__arisRafPumpFlush === "function") {
                window.__arisRafPumpFlush();
              } else {
                try { window.dispatchEvent(new CustomEvent("aris-raf-flush")); } catch (_e) {}
              }
            } else if (m === "stop") {
              if (root) root.removeAttribute("data-aris-raf-pump");
              try { window.dispatchEvent(new CustomEvent("aris-raf-pump-off")); } catch (_e) {}
            }
            return {
              ok: true,
              shimInstalled: Boolean(window.__ARIS_RAF_SHIM_V1__),
              pumpActive: Boolean(root && root.getAttribute("data-aris-raf-pump") === "1"),
              flushed: Number(window.__ARIS_RAF_FLUSHED_COUNT__ || 0),
              pending: typeof window.__arisRafPendingCount === "function" ? window.__arisRafPendingCount() : 0,
              vis: document.visibilityState,
              hidden: Boolean(document.hidden),
            };
          },
        });
        sendResponse((res && res[0] && res[0].result) || { ok: true });
      } catch (err) {
        sendResponse({ ok: false, error: String(err) });
      }
    })();
    return true;
  }
  if (msg && msg.type === "main_world_composer_sync") {
    const tabId = sender && sender.tab && sender.tab.id;
    if (!tabId) {
      sendResponse({ ok: false, error: "missing sender tab id" });
      return false;
    }
    chrome.scripting
      .executeScript({
        target: { tabId },
        world: "MAIN",
        args: [
          String(msg.marker || ""),
          Boolean(msg.pressEnter),
          Boolean(msg.nudgeExecCommand),
          Boolean(msg.ctrlEnter),
        ],
        func: (marker, pressEnter, nudgeExecCommand, ctrlEnter) => {
          const findDeep = (root) => {
            const direct = root.querySelector(`[data-aris-composer-target="${marker}"]`);
            if (direct) return direct;
            for (const n of root.querySelectorAll("*")) {
              if (n.shadowRoot) {
                const hit = findDeep(n.shadowRoot);
                if (hit) return hit;
              }
            }
            return null;
          };
          const el = findDeep(document);
          if (!el) return { ok: false, reason: "not_found" };
          let execNudged = false;
          if (nudgeExecCommand && el.isContentEditable) {
            try {
              el.focus({ preventScroll: true });
              const sel = window.getSelection();
              if (sel) {
                const range = document.createRange();
                range.selectNodeContents(el);
                range.collapse(false);
                sel.removeAllRanges();
                sel.addRange(range);
              }
              if (document.execCommand("insertText", false, " ")) {
                document.execCommand("delete", false, null);
                execNudged = true;
              }
            } catch (_e) {}
          }
          try {
            el.dispatchEvent(new InputEvent("beforeinput", { bubbles: true, cancelable: true, composed: true, inputType: "insertText" }));
          } catch (_e) {}
          try {
            el.dispatchEvent(new InputEvent("input", { bubbles: true, cancelable: true, composed: true, inputType: "insertText" }));
          } catch (_e) {
            el.dispatchEvent(new Event("input", { bubbles: true, composed: true }));
          }
          el.dispatchEvent(new Event("change", { bubbles: true, composed: true }));
          if (typeof window.__arisRafPumpFlush === "function") {
            try { window.__arisRafPumpFlush(); } catch (_e) {}
          }
          if (pressEnter) {
            try { el.focus({ preventScroll: true }); } catch (_e) {}
            const kopts = {
              key: "Enter",
              code: "Enter",
              keyCode: 13,
              which: 13,
              ctrlKey: Boolean(ctrlEnter),
              bubbles: true,
              cancelable: true,
              composed: true,
            };
            el.dispatchEvent(new KeyboardEvent("keydown", kopts));
            el.dispatchEvent(new KeyboardEvent("keypress", kopts));
            el.dispatchEvent(new KeyboardEvent("keyup", kopts));
            if (typeof window.__arisRafPumpFlush === "function") {
              try { window.__arisRafPumpFlush(); } catch (_e) {}
            }
          }
          return { ok: true, textLen: (el.innerText || el.value || "").trim().length, execNudged };
        },
      })
      .then((res) => sendResponse((res && res[0] && res[0].result) || { ok: true }))
      .catch((err) => sendResponse({ ok: false, error: String(err) }));
    return true;
  }
  if (msg && msg.type === "disarm_file_input_trap") {
    const tabId = sender && sender.tab && sender.tab.id;
    if (!tabId) {
      sendResponse({ ok: true });
      return false;
    }
    chrome.scripting
      .executeScript({
        target: { tabId },
        world: "MAIN",
        args: [String(msg.captureId || "")],
        func: (captureId) => {
          const w = window;
          if (!captureId || w.__arisCaptureId === captureId) {
            if (w.__arisOrigElClick) HTMLElement.prototype.click = w.__arisOrigElClick;
            if (w.__arisOrigInputClick) HTMLInputElement.prototype.click = w.__arisOrigInputClick;
            if (w.__arisOrigShowPicker) HTMLInputElement.prototype.showPicker = w.__arisOrigShowPicker;
            if (w.__arisOrigOpenPicker) w.showOpenFilePicker = w.__arisOrigOpenPicker;
            if (w.__arisOrigDispatch) EventTarget.prototype.dispatchEvent = w.__arisOrigDispatch;
            w.__arisCaptureId = null;
            if (w.__arisCaptureTimer) {
              clearTimeout(w.__arisCaptureTimer);
              w.__arisCaptureTimer = null;
            }
          }
        },
      })
      .then(() => sendResponse({ ok: true }))
      .catch(() => sendResponse({ ok: true }));
    return true;
  }
  if (msg && msg.type === "content_get_tab_bindings") {
    const tab = sender && sender.tab;
    if (!tab || tab.id == null) {
      sendResponse({ ok: false, aliases: [], bindings: [] });
      return false;
    }
    (async () => {
      await ensureCachedBindingsLoaded();
      const matched = findBindingsForTab(tab, cachedBindings, cachedProfileId);
      const aliases = matched.map((b) => b.alias);
      applyTabBindingIndicator(tab).catch(() => {});
      sendResponse({
        ok: true,
        aliases,
        bindings: matched.map((b) => ({
          alias: b.alias,
          site: b.site || classifySite(tab.url),
          model_label: b.model_label || "",
          thread_url: b.thread_url || "",
        })),
      });
    })().catch(() => sendResponse({ ok: false, aliases: [], bindings: [] }));
    return true;
  }
  (async () => {
    if (msg.type === "popup_get_state") {
      await ensureCachedBindingsLoaded();
      const cfg = await loadConfig();
      const tabs = await listSupportedTabs();
      const [activeTab] = await chrome.tabs.query({ active: true, currentWindow: true });

      // Pull daemon-wide status (all Chrome profiles' active_jobs + binding_activity) with fast timeout
      let daemonStatus = null;
      if (wsConnected && cfg.token) {
        const ctrl = new AbortController();
        const timer = setTimeout(() => ctrl.abort(), 1500);
        try {
          const resp = await fetch(`http://127.0.0.1:${cfg.port}/api/status`, {
            method: "GET",
            headers: { "X-Relay-Token": cfg.token },
            cache: "no-store",
            signal: ctrl.signal,
          });
          if (resp.ok) {
            const data = await resp.json();
            if (data && data.ok) {
              daemonStatus = data;
              if (data.bindings && typeof data.bindings === "object") {
                cachedBindings = data.bindings;
              }
            }
          }
        } catch (_stErr) {
          // Graceful fallback to local cachedBindings & local activeJobs
        } finally {
          clearTimeout(timer);
        }
      }

      const activeMatched = activeTab ? findBindingsForTab(activeTab, cachedBindings, cachedProfileId) : [];

      // Merge daemon-wide active_jobs with local activeJobs (deduped by job_id)
      const mergedActiveJobs = [];
      const seenJobIds = new Set();
      if (daemonStatus && Array.isArray(daemonStatus.active_jobs)) {
        for (const j of daemonStatus.active_jobs) {
          if (!j || !j.job_id || seenJobIds.has(j.job_id)) continue;
          seenJobIds.add(j.job_id);
          mergedActiveJobs.push(j);
        }
      }
      const nowSec = Date.now() / 1000;
      for (const [jid, ctx] of activeJobs.entries()) {
        if (seenJobIds.has(jid)) continue;
        seenJobIds.add(jid);
        mergedActiveJobs.push({
          job_id: jid,
          kind: ctx.kind || "send",
          state: ctx.waitingHuman ? "waiting_human" : (ctx.state || "generating"),
          site: ctx.site || null,
          tab_id: ctx.tabId,
          thread_url: ctx.threadUrl || null,
          client_id: cachedProfileId || null,
          target: {
            alias: ctx.alias || null,
            site: ctx.site || null,
            tab_id: ctx.tabId,
            thread_url: ctx.threadUrl || null,
          },
          tab_title: ctx.title || "",
          elapsed_sec: Math.max(0, Math.round((nowSec - (ctx.startedAt || nowSec)) * 10) / 10),
          current_chars: Number(ctx.currentChars || 0),
          phase_detail: ctx.detail || "",
          created_at: ctx.startedAt || nowSec,
        });
      }

      sendResponse({
        connected: wsConnected,
        port: cfg.port,
        hasToken: Boolean(cfg.token),
        tokenPreview: cfg.token ? cfg.token.slice(0, 8) + "…" : "",
        profileId: cachedProfileId || null,
        bindings: cachedBindings,
        bindingActivity: (daemonStatus && daemonStatus.binding_activity) || {},
        activeJobs: mergedActiveJobs,
        tabs,
        activeTab: activeTab
          ? {
              tab_id: activeTab.id,
              site: classifySite(activeTab.url),
              url: activeTab.url || "",
              title: activeTab.title || "",
            }
          : null,
        activeTabBindings: activeMatched.map((b) => b.alias),
        activeJobCount: mergedActiveJobs.length,
        serverNow: nowSec,
      });
      return;
    }
    if (msg.type === "popup_focus_tab") {
      try {
        const tabs = await listSupportedTabs();
        let hit = null;
        if (msg.tab_id != null) {
          hit = tabs.find((t) => Number(t.tab_id) === Number(msg.tab_id)) || null;
        }
        if (!hit && msg.thread_url) {
          const want = normalizeThreadUrl(msg.thread_url);
          if (want && isSpecificConversationUrl(want)) {
            hit =
              tabs.find((t) => {
                const tu = normalizeThreadUrl(t.url);
                return tu === want || tu.startsWith(want + "/") || want.startsWith(tu + "/");
              }) || null;
          }
        }
        if (!hit) {
          sendResponse({ ok: false, reason: "not_in_this_profile" });
          return;
        }
        await chrome.tabs.update(hit.tab_id, { active: true });
        sendResponse({ ok: true, tab_id: hit.tab_id });
      } catch (err) {
        sendResponse({ ok: false, error: String(err) });
      }
      return;
    }
    if (msg.type === "popup_save_config") {
      await chrome.storage.local.set({
        port: Number(msg.port) || DEFAULT_PORT,
        token: String(msg.token || "").trim(),
      });
      if (ws) {
        try {
          ws.close();
        } catch (_e) {}
      }
      ws = null;
      await connectWS();
      sendResponse({ ok: true });
      return;
    }
    if (msg.type === "popup_bind_alias") {
      if (!wsConnected) {
        sendResponse({ ok: false, error: "Daemon not connected" });
        return;
      }
      sendWS({
        type: "bind_alias",
        alias: msg.alias,
        site: msg.site,
        tab_id: msg.tab_id,
        thread_url: msg.thread_url,
        title: msg.title || "",
        remove: Boolean(msg.remove),
      });
      if (!msg.remove && msg.tab_id != null) {
        try {
          await chrome.tabs.update(msg.tab_id, { autoDiscardable: false });
        } catch (_e) {}
      }
      sendResponse({ ok: true });
      return;
    }
    if (msg.type === "popup_test_extract") {
      await ensureContentScript(msg.tab_id);
      const res = await chrome.tabs.sendMessage(msg.tab_id, { action: "read_last" });
      sendResponse(res || { ok: false, error: "No response from content script" });
      return;
    }
    sendResponse({ ok: false, error: "Unknown popup request" });
  })().catch((err) => sendResponse({ ok: false, error: String(err) }));
  return true;
});

// Keep tab list updated when user opens/closes/navigates supported tabs
async function broadcastTabs() {
  if (!wsConnected) return;
  const tabs = await listSupportedTabs();
  sendWS({ type: "tabs_update", tabs });
}

chrome.tabs.onRemoved.addListener(() => broadcastTabs());
chrome.tabs.onActivated.addListener(({ tabId }) => {
  refreshTabBindingIndicators(tabId).catch(() => {});
});
chrome.tabs.onUpdated.addListener((tabId, changeInfo, tab) => {
  if ((changeInfo.status === "complete" || changeInfo.url) && classifySite(tab.url)) {
    broadcastTabs();
    applyTabBindingIndicator(tab).catch(() => {});
  }
});

// Alarm wakes MV3 service worker if idle and reconnects cleanly
chrome.alarms.create("relay-watchdog", { periodInMinutes: 1 });
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === "relay-watchdog") {
    connectWS();
  }
});

chrome.runtime.onStartup.addListener(() => connectWS());
chrome.runtime.onInstalled.addListener(() => connectWS());
connectWS();
