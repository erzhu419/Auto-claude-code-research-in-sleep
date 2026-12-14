/* Non-intrusive background-tab content driver for chatgpt.com and gemini.google.com.
 *
 * Design guarantees:
 *   - NEVER calls window.focus() or steals active tab/window focus.
 *   - NEVER reads or writes the user's OS clipboard.
 *   - NEVER attempts to click or bypass login prompts, CAPTCHAs, or anti-bot gates;
 *     when detected, reports waiting_human cleanly so the user can resolve manually.
 */
(function () {
  "use strict";

  if (window.__ARIS_WEB_MD_RELAY_LOADED__) {
    return;
  }
  window.__ARIS_WEB_MD_RELAY_LOADED__ = true;

  function detectSite() {
    const host = (location.hostname || "").toLowerCase();
    if (host.includes("chatgpt.com") || host.includes("chat.openai.com")) return "chatgpt";
    if (host.includes("gemini.google.com")) return "gemini";
    return "unknown";
  }

  function isVisible(el) {
    if (!el || !el.getBoundingClientRect) return false;
    const style = window.getComputedStyle(el);
    if (!style || style.display === "none" || style.visibility === "hidden" || style.opacity === "0") {
      return false;
    }
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  }

  function queryFirstVisible(selectors, root) {
    const scope = root || document;
    for (const sel of selectors) {
      const nodes = scope.querySelectorAll(sel);
      for (const n of nodes) {
        if (isVisible(n)) return n;
      }
    }
    return null;
  }

  function simpleHash(str) {
    let h = 2166136261;
    const s = str || "";
    for (let i = 0; i < s.length; i++) {
      h ^= s.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return `${s.length}:${(h >>> 0).toString(16)}`;
  }

  function sleep(ms) {
    // Delegate timers to the MV3 Service Worker so hidden background tabs are NEVER
    // stalled by Chrome's intensive background-tab setTimeout throttling (up to 60s!).
    const delay = Math.max(0, Math.min(Number(ms) || 0, 15000));
    if (delay > 0 && typeof chrome !== "undefined" && chrome.runtime && chrome.runtime.sendMessage) {
      return new Promise((resolve) => {
        let settled = false;
        const finish = () => {
          if (!settled) {
            settled = true;
            resolve();
          }
        };
        try {
          chrome.runtime.sendMessage({ type: "sw_sleep", ms: delay }, () => {
            void chrome.runtime.lastError;
            finish();
          });
        } catch (_e) {
          setTimeout(finish, delay);
        }
      });
    }
    return new Promise((resolve) => setTimeout(resolve, delay));
  }

  // ─── Thread Length Limit & Project URL Derivation ────────────────────────

  const THREAD_LIMIT_RE =
    /(你已达到此对话的长度上限|已达到此对话的长度上限|此对话已达到.{0,8}上限|对话已达到.{0,8}长度上限|达到对话长度上限|你可以开始新聊天以继续|reached the maximum length for this conversation|maximum length for this conversation|this conversation has reached its maximum length|conversation is too long|start a new chat to continue)/i;

  function deriveNewChatUrl(site, rawUrl) {
    const u = String(rawUrl || location.href || "").split("?")[0].split("#")[0].replace(/\/+$/, "");
    if (site === "chatgpt" || /chatgpt\.com|chat\.openai\.com/i.test(u)) {
      // Preserve ChatGPT Project container: /g/g-p-.../c/... -> /g/g-p-.../project
      const mProj = u.match(/^(https:\/\/(?:chatgpt\.com|chat\.openai\.com)\/g\/[^/]+)(?:\/.*)?$/i);
      if (mProj) {
        return `${mProj[1]}/project`;
      }
      return "https://chatgpt.com/";
    }
    if (site === "gemini" || /gemini\.google\.com/i.test(u)) {
      const mGem = u.match(/^(https:\/\/gemini\.google\.com(?:\/u\/\d+)?\/gem\/[^/]+)(?:\/.*)?$/i);
      if (mGem) return mGem[1];
      const mApp = u.match(/^(https:\/\/gemini\.google\.com(?:\/u\/\d+)?)\/(?:app|chat)(?:\/.*)?$/i);
      if (mApp) return `${mApp[1]}/app`;
      return "https://gemini.google.com/app";
    }
    return u || "https://chatgpt.com/";
  }

  function detectThreadLengthLimit(site) {
    const main = findActiveMain(site);
    const turns = findAssistantTurnContainers(site);
    const isInsideTurn = (el) => turns.some((t) => t === el || t.contains(el));

    // 1. Check visible banners/alerts/footers/composer-replacement containers outside assistant prose
    const candidates = Array.from(
      main.querySelectorAll('[role="alert"], [role="status"], footer, form, div, p, span')
    );
    for (let i = candidates.length - 1; i >= 0; i--) {
      const el = candidates[i];
      if (!isVisible(el)) continue;
      if (isInsideTurn(el)) continue;
      // Only inspect compact leaf/banner containers (not huge wrapper divs)
      if (el.children.length > 6) continue;
      const txt = (el.innerText || "").replace(/\s+/g, " ").trim();
      if (!txt || txt.length > 260) continue;
      if (THREAD_LIMIT_RE.test(txt)) {
        return txt;
      }
    }

    // 2. If composer is gone/disabled and a visible "开始新聊天" / "Start a new chat" CTA is shown in main
    const composer = findComposer(site);
    const composerDisabled =
      !composer ||
      composer.getAttribute("contenteditable") === "false" ||
      composer.getAttribute("aria-disabled") === "true" ||
      Boolean(composer.disabled);
    if (composerDisabled) {
      const tailText = (main.innerText || "").slice(-1200);
      const m = tailText.match(THREAD_LIMIT_RE);
      if (m) {
        return m[0];
      }
    }
    return null;
  }

  // ─── Auth / Human-Verification Detection (passive, never bypasses) ────────

  function detectHumanGate(site) {
    // Thread length limit is NOT a login/CAPTCHA gate; handle separately so rollover triggers cleanly
    if (detectThreadLengthLimit(site)) {
      return null;
    }
    const title = (document.title || "").toLowerCase();
    const url = (location.href || "").toLowerCase();

    if (
      title.includes("just a moment") ||
      title.includes("attention required") ||
      document.querySelector("#challenge-running, #challenge-stage, iframe[src*='challenges.cloudflare.com'], iframe[src*='recaptcha']")
    ) {
      return "Human verification / anti-bot challenge detected in browser tab. Please complete it manually in Chrome.";
    }

    if (
      url.includes("accounts.google.com") ||
      url.includes("auth.openai.com") ||
      url.includes("/auth/login")
    ) {
      return "Sign-in required in browser tab. Please log in manually in Chrome.";
    }

    if (site === "gemini") {
      const dialogs = Array.from(
        document.querySelectorAll(
          '.cdk-overlay-pane .mat-mdc-dialog-panel, .cdk-overlay-pane [role="dialog"], mat-dialog-container'
        )
      );
      for (const dlg of dialogs) {
        if (!isVisible(dlg)) continue;
        const txt = (dlg.innerText || "").replace(/\s+/g, " ").trim();
        if (
          txt &&
          /(根据图片和文件生成内容|上传的所有图片或文件均拥有必要权利|generate content from images|necessary rights to|before you continue|terms of service|使用条款)/i.test(
            txt
          )
        ) {
          return `Gemini one-time consent/terms dialog is blocking this Chrome profile ("${txt.slice(0, 90)}"). Please click Agree/同意 once manually in Chrome.`;
        }
      }
    }

    // If neither composer nor assistant messages exist, check for explicit login banners
    const composer = findComposer(site);
    if (!composer) {
      const bodyText = (document.body && document.body.innerText || "").slice(0, 1500);
      if (/verify you are human|unusual traffic|confirm you're not a robot/i.test(bodyText)) {
        return "Verification prompt visible in browser tab. Please complete it manually in Chrome.";
      }
      if (/log in|sign in|登录/i.test(bodyText) && !findAssistantNodes(site).length) {
        return "Chat composer not available (likely logged out). Please verify login state in Chrome.";
      }
    }
    return null;
  }

  // ─── Site-Specific Selectors ──────────────────────────────────────────────

  function isChatGPTEmbeddedEditor(el) {
    if (!el) return false;
    const cls = typeof el.className === "string" ? el.className : "";
    if (/\b(cm-content|writing-block-open-link)\b/.test(cls)) return true;
    if (
      el.closest &&
      el.closest(
        '[data-testid="chatgpt-writing-block"], [data-testid*="writing-block"], [data-testid*="canvas"], [data-message-author-role="assistant"]'
      )
    ) {
      return true;
    }
    const aria = (el.getAttribute && el.getAttribute("aria-label") ? el.getAttribute("aria-label") : "").trim();
    if (/^(开始写作|start writing|write|document|canvas|editor)$/i.test(aria)) return true;
    return false;
  }

  function findComposer(site) {
    if (site === "chatgpt") {
      // Strictly avoid .cm-content (CodeMirror) AND div[data-testid="chatgpt-writing-block"]
      // inline ProseMirror editors inside assistant replies! Always prefer the real bottom chat composer.
      const prioritized = [
        "#prompt-textarea",
        'div[contenteditable="true"][aria-label*="ChatGPT" i]',
        'div[contenteditable="true"][aria-label*="询问"]',
        'div[contenteditable="true"][aria-label*="Ask" i]',
        'form div.ProseMirror[role="textbox"]',
        'form div.ProseMirror[contenteditable="true"]',
        'form div[contenteditable="true"]',
        "form textarea",
      ];
      for (const sel of prioritized) {
        const nodes = Array.from(document.querySelectorAll(sel)).reverse();
        for (const el of nodes) {
          if (isChatGPTEmbeddedEditor(el)) continue;
          if (isVisible(el)) return el;
        }
      }
      // Generic ProseMirror fallback: scan bottom-up (real bottom composer sits below all turns)
      for (const sel of ['div.ProseMirror[role="textbox"]', 'div.ProseMirror[contenteditable="true"]']) {
        const nodes = Array.from(document.querySelectorAll(sel)).reverse();
        for (const el of nodes) {
          if (isChatGPTEmbeddedEditor(el)) continue;
          if (isVisible(el)) return el;
        }
      }
      return null;
    }
    if (site === "gemini") {
      return queryFirstVisible([
        'rich-textarea .ql-editor[contenteditable="true"]',
        '.ql-editor[contenteditable="true"]',
        'div[role="textbox"][contenteditable="true"]',
        'div[contenteditable="true"][aria-label*="prompt" i]',
        'div[contenteditable="true"][aria-label*="Gemini" i]',
        'div[contenteditable="true"][aria-label*="输入"]',
      ]);
    }
    return null;
  }

  function findModelSelectorButton(site) {
    if (site === "chatgpt") {
      return queryFirstVisible([
        'button[aria-label*="选择 ChatGPT 模型"]',
        'button[aria-label*="Model selector" i]',
        'button[data-testid="model-switcher-dropdown-button"]',
      ]);
    }
    if (site === "gemini") {
      return queryFirstVisible([
        'button[aria-label*="打开模式选择器"]',
        'button[aria-label*="mode picker" i]',
        'button[aria-label*="model picker" i]',
        'bard-mode-switcher button',
        'button[data-test-id*="bard-mode"]',
        'button[aria-label*="model" i]',
        'button[aria-label*="模型"]',
      ]);
    }
    return null;
  }

  function detectModelLabel(site) {
    const btn = findModelSelectorButton(site);
    if (!btn) return null;
    const txt = (btn.innerText || "").trim().replace(/\s+/g, " ");
    const lbl = (btn.getAttribute("aria-label") || "").trim();
    const quoted = lbl.match(/[“"]([^”"]+)[”"]/);
    let ariaModel = quoted ? quoted[1].trim() : "";

    if (site === "chatgpt") {
      // Some switchers expose an unquoted accessible name and only show "Pro".
      if (!ariaModel) {
        ariaModel = lbl.match(/(?:^|当前(?:为|模型)[：:\s]*|current(?:ly)?(?: model)?(?: is)?[：:\s]+)((?:(?:chat)?gpt[-\s]*)?\d+\.\d+\s+astra\b.*)$/i)?.[1] || "";
      }
      // On 2026 ChatGPT UI, the switcher button text can show only the effort pill (e.g. "中"/"高")
      // while aria-label holds the real model name (e.g. '选择 ChatGPT 模型，当前为 “6 Pro”').
      const isEffortOnly = /^(低|中|高|最高|极高|标准|light|medium|high|max|extended|standard)$/i.test(txt);
      if (ariaModel && (!txt || isEffortOnly)) {
        return txt ? `${ariaModel} (${txt})` : ariaModel;
      }
      if (ariaModel && txt && !txt.toLowerCase().includes(ariaModel.toLowerCase())) {
        return `${ariaModel} ${txt}`;
      }
    }
    if (txt) return txt;
    return ariaModel || lbl || null;
  }

  function collectVisibleOverlayControls() {
    const containers = Array.from(
      document.querySelectorAll(
        '.cdk-overlay-container, [role="menu"], [role="listbox"], [role="dialog"], [data-radix-popper-content-wrapper], [data-radix-menu-content], .mat-mdc-menu-panel, [popover]:popover-open'
      )
    );
    const seen = new Set();
    const controls = [];
    const pushIfControl = (el) => {
      if (!el || seen.has(el) || !isVisible(el)) return;
      if (el.closest && el.closest('[data-aris-overlay="1"]')) return;
      const disabled = Boolean(el.disabled || el.getAttribute("aria-disabled") === "true");
      const text = (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim();
      const ariaLabel = (el.getAttribute("aria-label") || "").trim();
      const role = (el.getAttribute("role") || el.tagName.toLowerCase()).toLowerCase();
      if (!text && !ariaLabel && role !== "slider" && el.tagName !== "INPUT") return;
      seen.add(el);
      controls.push({ el, text, ariaLabel, role, disabled });
    };

    for (const c of containers) {
      if (!isVisible(c)) continue;
      for (const el of c.querySelectorAll(
        'button, [role="menuitem"], [role="menuitemradio"], [role="option"], [role="radio"], [role="tab"], [role="slider"], input[type="range"], a[role="menuitem"]'
      )) {
        pushIfControl(el);
      }
    }
    return controls;
  }

  function escapeRegex(str) {
    return String(str).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  }

  function versionBoundaryContains(haystack, needle) {
    const h = String(haystack || "").toLowerCase();
    const n = String(needle || "").toLowerCase().trim();
    if (!n) return false;
    const prefix = /^\d/.test(n) ? "(?<![.\\d])" : "(?<![a-z0-9])";
    const suffix = /\d$/.test(n) ? "(?![.\\d])" : "(?![a-z0-9])";
    try {
      return new RegExp(`${prefix}${escapeRegex(n)}${suffix}`, "i").test(h);
    } catch (_e) {
      return h.includes(n);
    }
  }

  function parseChatGptTarget(targetModel, targetEffort) {
    const raw = String(targetModel || "").trim();
    const hasPro = /\bpro\b/i.test(raw);
    const hasMaxWord = /(最高|极高|超高|\bmax\b|\bultra\b|\bxhigh\b)/i.test(raw);
    let baseCore = raw
      .replace(/\b(pro|thinking|max|highest|ultra|xhigh|extra[\s-]*high|high|medium|standard|low|light)\b/gi, " ")
      .replace(/(最高|极高|超高|超强|高强度|中等|中强度|低强度|高|中|低)/g, " ")
      .replace(/\s+/g, " ")
      .trim();
    let baseNeedle = baseCore;
    if (/^\d+(?:\.\d+)?$/.test(baseCore)) {
      baseNeedle = `GPT-${baseCore}`;
    } else if (/^(?:chat)?gpt\s+(\d+(?:\.\d+)?)$/i.test(baseCore)) {
      baseNeedle = `GPT-${baseCore.replace(/^(?:chat)?gpt\s+/i, "")}`;
    }
    const effectiveEffort = targetEffort || (hasPro || hasMaxWord ? "max" : null);
    return {
      raw,
      baseNeedle: baseNeedle || raw,
      wantPro: hasPro,
      effectiveEffort,
    };
  }

  function isUtilityModelMenuItem(item) {
    const a = (item.ariaLabel || "").trim();
    if (/^(选择模型|重置为默认|强度|reset\s+to\s+default|select\s+model|effort|reasoning\s+effort)$/i.test(a)) {
      return true;
    }
    return false;
  }

  function matchScoreForText(item, needle) {
    const n = String(needle || "").trim().toLowerCase().replace(/\s+/g, " ");
    if (!n) return -1;
    const t = (item.text || "").toLowerCase();
    const a = (item.ariaLabel || "").toLowerCase();
    const combined = `${t} ${a}`.trim();
    if (!combined) return -1;
    if (t === n || a === n) return 100;
    // Match line 1 / title of a multi-line menu item (e.g. "Neon\n最强的推理与创作模型")
    const firstLine = (item.el && item.el.innerText ? item.el.innerText.split("\n")[0] : item.text || "")
      .trim()
      .toLowerCase();
    if (firstLine === n) return 95;
    if (versionBoundaryContains(firstLine, n)) return 88 - Math.min(20, Math.max(0, firstLine.length - n.length));
    if (versionBoundaryContains(combined, n)) return 72 - Math.min(30, combined.length / 5);
    // Token match (e.g. "gpt 6 pro" -> ["6", "pro"] with strict version boundaries so "6" never matches "6.2")
    const tokens = n
      .replace(/gpt-/g, "gpt ")
      .split(/\s+/)
      .filter((tok) => tok && tok !== "gpt" && tok !== "chatgpt" && tok !== "gemini");
    if (tokens.length && tokens.every((tok) => versionBoundaryContains(combined, tok))) {
      return 60 - Math.min(20, combined.length / 10);
    }
    return -1;
  }

  function pickEffortControl(controls, targetEffort, wantPro = false) {
    const raw = String(targetEffort || "").trim().toLowerCase();
    if (!raw) return null;
    const wantMax = /^(max|highest|ultra|xhigh|heavy|extended|最高|极高|超强|最大)$/.test(raw);
    const enabled = controls.filter((c) => !c.disabled);

    // 1. Slider control (e.g. reasoning effort range slider)
    const slider = enabled.find((c) => c.role === "slider" || (c.el.tagName === "INPUT" && c.el.type === "range"));
    if (slider) {
      return { kind: "slider", control: slider };
    }

    if (wantPro && wantMax) {
      const pro = enabled.find((c) => [c.text, c.ariaLabel].some((s) => /^pro$/i.test((s || "").trim())));
      if (pro) return { kind: "click", control: pro };
    }

    // 2. Explicit keyword match by priority tier (test first line first, then full text/ariaLabel)
    const firstLineOf = (c) =>
      ((c.el && c.el.innerText ? c.el.innerText.split("\n")[0] : c.text) || "").trim();

    const tiers = wantMax
      ? [
          /^(最高|极高|超高|超强|深度思考|ultra|max|maximum|extra[\s-]*high|xhigh|heavy|deep\s*think)$/i,
          /(最高|极高|超高|超强|\bultra\b|\bmax\b|extra[\s-]*high|\bxhigh\b|\bheavy\b|\bextended\b|深度思考|deep\s*think)/i,
          /^(高|high)(\s|$)/i,
          /(\bhigh\b|高强度|高\s*$)/i,
        ]
      : [
          new RegExp(`^${raw.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(\\s|$)`, "i"),
          new RegExp(raw.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "i"),
        ];

    for (const re of tiers) {
      const hits = enabled.filter((c) => re.test(firstLineOf(c)) || re.test(c.text) || re.test(c.ariaLabel));
      if (hits.length) {
        hits.sort((a, b) => a.text.length - b.text.length);
        return { kind: "click", control: hits[0] };
      }
    }

    // 3. Ordered effort group fallback: pick last enabled option in a sibling effort radio/button list
    if (wantMax) {
      const effortLike = enabled.filter((c) =>
        /^(自动|低|中|高|极高|超高|最高|快速|平衡|深度|auto|low|medium|standard|high|extended|heavy|max|ultra)(\s|$)/i.test(
          firstLineOf(c)
        )
      );
      if (effortLike.length >= 2) {
        return { kind: "click", control: effortLike[effortLike.length - 1] };
      }
    }
    return null;
  }

  async function applySliderMax(initialEl, site, wantPro) {
    try {
      if (initialEl && initialEl.tagName === "INPUT") {
        const maxVal = initialEl.max !== "" ? initialEl.max : "100";
        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
        if (setter) setter.call(initialEl, maxVal);
        else initialEl.value = maxVal;
        initialEl.dispatchEvent(new Event("input", { bubbles: true }));
        initialEl.dispatchEvent(new Event("change", { bubbles: true }));
        await sleep(160);
        return true;
      }

      const findLiveSlider = () => {
        const ctrls = collectVisibleOverlayControls();
        const found = ctrls.find(
          (c) => !c.disabled && (c.role === "slider" || (c.el.tagName === "INPUT" && c.el.type === "range"))
        );
        return found ? found.el : (initialEl && document.contains(initialEl) ? initialEl : null);
      };

      const readHeaderLabel = () => {
        const ctrls = collectVisibleOverlayControls();
        const hdr = ctrls.find((c) => /^(选择模型|select\s+model)$/i.test(c.ariaLabel || ""));
        return (hdr && hdr.text) || detectModelLabel(site) || "";
      };

      const fireKey = (target, key, code, keyCode) => {
        try { target.focus(); } catch (_e) {}
        target.dispatchEvent(new KeyboardEvent("keydown", { key, code, keyCode, which: keyCode, bubbles: true, cancelable: true }));
        target.dispatchEvent(new KeyboardEvent("keyup", { key, code, keyCode, which: keyCode, bubbles: true, cancelable: true }));
      };

      const clickTrackRightEdge = (target) => {
        const track = target.closest('[data-orientation="horizontal"], [role="group"]') || target.parentElement || target;
        const rect = track.getBoundingClientRect();
        if (rect.width > 4 && rect.height > 2) {
          const clientX = Math.max(rect.left + 1, rect.right - 2);
          const clientY = rect.top + rect.height / 2;
          for (const evType of ["pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
            track.dispatchEvent(new MouseEvent(evType, { bubbles: true, cancelable: true, clientX, clientY }));
          }
        }
      };

      let el = findLiveSlider();
      if (!el) return false;

      // 1. Try End key first (some Radix sliders jump straight to max), then yield for React commit
      fireKey(el, "End", "End", 35);
      await sleep(160);

      // 2. Step ArrowRight asynchronously (1 tick per React render) so multi-notch sliders
      //    (e.g. ChatGPT GPT-6: 6 轻 -> 6 中 -> 6 高 -> 6 极高 -> 6 Pro) reach true max in ONE call!
      let unchangedStreak = 0;
      for (let step = 0; step < 8; step++) {
        el = findLiveSlider();
        if (!el) break;
        const curRaw = el.getAttribute("aria-valuenow");
        const maxRaw = el.getAttribute("aria-valuemax");
        const beforeHdr = readHeaderLabel();
        if (
          curRaw !== null &&
          maxRaw !== null &&
          Number.isFinite(Number(curRaw)) &&
          Number.isFinite(Number(maxRaw)) &&
          Number(curRaw) >= Number(maxRaw)
        ) {
          break;
        }
        if (wantPro && /\bpro\b/i.test(beforeHdr)) {
          break;
        }

        fireKey(el, "ArrowRight", "ArrowRight", 39);
        await sleep(160);

        el = findLiveSlider();
        if (!el) break;
        const afterRaw = el.getAttribute("aria-valuenow");
        const afterHdr = readHeaderLabel();
        if (afterRaw === curRaw && afterHdr === beforeHdr) {
          unchangedStreak += 1;
          if (unchangedStreak === 1) {
            clickTrackRightEdge(el);
            await sleep(160);
          } else {
            break;
          }
        } else {
          unchangedStreak = 0;
        }
      }
      return true;
    } catch (_e) {
      return false;
    }
  }

  function closeOpenOverlays() {
    try {
      document.dispatchEvent(
        new KeyboardEvent("keydown", { key: "Escape", code: "Escape", keyCode: 27, bubbles: true, cancelable: true })
      );
      const backdrop = document.querySelector(".cdk-overlay-backdrop");
      if (backdrop && isVisible(backdrop)) {
        backdrop.click();
      }
    } catch (_e) {}
  }

  async function selectModelAndEffort(site, targetModel, targetEffort) {
    if (site === "gemini") {
      await startGeminiRafPump();
      await dismissGeminiPromoDialog();
    }
    try {
      return await selectModelAndEffortInner(site, targetModel, targetEffort);
    } finally {
      if (site === "gemini") {
        scheduleStopGeminiRafPump(800);
      }
    }
  }

  async function selectModelAndEffortInner(site, targetModel, targetEffort) {
    const beforeModel = detectModelLabel(site);
    const btn = findModelSelectorButton(site);
    if (!btn) {
      return {
        ok: false,
        error: `Model selector button not found on ${site}`,
        beforeModel,
        afterModel: beforeModel,
      };
    }

    let clickedModelText = null;
    let clickedEffortText = null;
    let menuSnapshot = [];
    let effortMenuSnapshot = [];

    // Helper: open model dropdown if overlay not currently visible
    const ensureMenuOpen = async () => {
      if (collectVisibleOverlayControls().length === 0) {
        const curBtn = findModelSelectorButton(site) || btn;
        curBtn.click();
        await sleep(500);
      }
      return collectVisibleOverlayControls();
    };

    const cgParsed = site === "chatgpt" ? parseChatGptTarget(targetModel, targetEffort) : null;
    const effectiveEffort = cgParsed ? cgParsed.effectiveEffort : targetEffort;
    const wantPro = Boolean(cgParsed && cgParsed.wantPro);
    const astraTarget = site === "chatgpt" && ArisAstraPro.version(targetModel);
    const pickEffort = (controls) => pickEffortControl(controls, effectiveEffort, wantPro);

    // 1. Select target model if specified and not already active
    const alreadyOnTargetModel = astraTarget
      ? ArisAstraPro.matches(beforeModel, targetModel)
      : Boolean(targetModel && beforeModel) &&
      matchScoreForText({ text: beforeModel, ariaLabel: "", el: null }, targetModel) >= 60 &&
      (!wantPro || /\bpro\b/i.test(beforeModel));

    if (targetModel && !alreadyOnTargetModel) {
      const controls = await ensureMenuOpen();
      menuSnapshot = controls.slice(0, 30).map((c) => ({
        text: c.text.slice(0, 80),
        ariaLabel: c.ariaLabel.slice(0, 80),
        role: c.role,
        disabled: c.disabled,
      }));
      const modelCandidates = controls.filter((c) => !c.disabled && !isUtilityModelMenuItem(c));
      let scored = modelCandidates
        .map((c) => ({ c, score: astraTarget ? ArisAstraPro.menuScore(c, targetModel) : matchScoreForText(c, targetModel) }))
        .filter((x) => x.score > 0)
        .sort((a, b) => b.score - a.score);

      // ChatGPT 2026 UI lists base families (e.g. "GPT-6", "GPT-6.3") as menuitemradio while
      // "Pro" is the maximum notch on the intensity slider. Fall back to exact base family match!
      if (!astraTarget && !scored.length && cgParsed && cgParsed.baseNeedle && cgParsed.baseNeedle !== targetModel) {
        const radiosFirst = modelCandidates.filter((c) => c.role === "menuitemradio");
        const pool = radiosFirst.length ? radiosFirst : modelCandidates;
        scored = pool
          .map((c) => ({ c, score: matchScoreForText(c, cgParsed.baseNeedle) }))
          .filter((x) => x.score > 0)
          .sort((a, b) => b.score - a.score);
      }

      if (scored.length) {
        const best = scored[0].c;
        clickedModelText = best.text || best.ariaLabel;
        best.el.click();
        await sleep(550);
      }
    }

    // 2. Pro may be a dedicated model row or the highest notch of the selected family.
    const current = astraTarget ? detectModelLabel(site) : beforeModel;
    const alreadySatisfiesEffort = astraTarget
      ? ArisAstraPro.matches(current, targetModel)
      : alreadyOnTargetModel && (!effectiveEffort || (wantPro && /\bpro\b/i.test(beforeModel || "")));
    const familySelected = !astraTarget || clickedModelText || ArisAstraPro.hasFamily(current, targetModel);
    if (familySelected && effectiveEffort && !alreadySatisfiesEffort) {
      // First check if effort controls are already visible in the open overlay OR right inside composer area
      let controls = collectVisibleOverlayControls();
      let picked = pickEffort(controls);

      if (!picked) {
        // Also check visible buttons/pills in the composer scope (e.g. a sibling thinking/effort toggle)
        const scope = findComposerScope(site);
        const scopeBtns = scope
          ? Array.from(scope.querySelectorAll('button, [role="radio"], [role="button"]'))
              .filter((el) => isVisible(el) && el !== findModelSelectorButton(site))
              .map((el) => ({
                el,
                text: (el.innerText || "").replace(/\s+/g, " ").trim(),
                ariaLabel: (el.getAttribute("aria-label") || "").trim(),
                role: (el.getAttribute("role") || "button").toLowerCase(),
                disabled: Boolean(el.disabled || el.getAttribute("aria-disabled") === "true"),
              }))
          : [];
        // Look for an effort trigger button in composer bar (e.g. "思考强度"/"Reasoning"/"Thinking effort")
        const effortTrigger = scopeBtns.find(
          (c) =>
            !c.disabled &&
            /(思考|推理|强度|effort|thinking|reasoning|pro\s*thinking)/i.test(`${c.text} ${c.ariaLabel}`)
        );
        if (effortTrigger) {
          effortTrigger.el.click();
          await sleep(450);
          controls = collectVisibleOverlayControls();
          picked = pickEffort(controls);
        }
      }

      if (!picked) {
        // Re-open the model selector menu: Gemini ("思考等级") & ChatGPT ("强度" slider)
        // expose effort controls either inline or inside a submenu item inside the model menu.
        controls = await ensureMenuOpen();
        picked = pickEffort(controls);

        // Check for a dedicated effort submenu trigger inside the open menu (e.g. Gemini "思考等级")
        if (!picked) {
          const submenuTrigger = controls.find(
            (c) =>
              !c.disabled &&
              /(思考等级|思考强度|思考时间|推理等级|推理强度|thinking\s*level|thinking\s*time|reasoning\s*effort|thinking\s*effort|effort\s*level)/i.test(
                `${c.text} ${c.ariaLabel}`
              )
          );
          if (submenuTrigger) {
            const parentEls = new Set(controls.map((c) => c.el));
            submenuTrigger.el.dispatchEvent(new MouseEvent("mouseenter", { bubbles: true }));
            submenuTrigger.el.dispatchEvent(new MouseEvent("mouseover", { bubbles: true }));
            submenuTrigger.el.click();
            await sleep(550);
            const allNow = collectVisibleOverlayControls();
            const subControls = allNow.filter((c) => !parentEls.has(c.el));
            controls = subControls.length ? subControls : allNow;
            picked = pickEffort(controls);
          }
        }

        // Fallback: hover the active model row in case effort options appear in a flyout submenu
        if (!picked && targetModel) {
          const activeRow = controls.find(
            (c) =>
              !c.disabled &&
              !isUtilityModelMenuItem(c) &&
              (astraTarget ? ArisAstraPro.menuScore(c, targetModel) > 0 : matchScoreForText(c, targetModel) >= 60 ||
                (cgParsed && matchScoreForText(c, cgParsed.baseNeedle) >= 60))
          );
          if (activeRow) {
            const parentEls = new Set(controls.map((c) => c.el));
            activeRow.el.dispatchEvent(new MouseEvent("mouseenter", { bubbles: true }));
            activeRow.el.dispatchEvent(new MouseEvent("mouseover", { bubbles: true }));
            await sleep(450);
            const allNow = collectVisibleOverlayControls();
            const subControls = allNow.filter((c) => !parentEls.has(c.el));
            controls = subControls.length ? subControls : allNow;
            picked = pickEffort(controls);
          }
        }
      }

      effortMenuSnapshot = controls.slice(0, 30).map((c) => ({
        text: c.text.slice(0, 80),
        ariaLabel: c.ariaLabel.slice(0, 80),
        role: c.role,
        disabled: c.disabled,
      }));

      if (picked) {
        if (picked.kind === "slider") {
          await applySliderMax(picked.control.el, site, wantPro);
          clickedEffortText = "slider:max";
        } else {
          clickedEffortText = picked.control.text || picked.control.ariaLabel;
          picked.control.el.click();
        }
        await sleep(500);
      }
    }

    if (collectVisibleOverlayControls().length > 0) {
      closeOpenOverlays();
      await sleep(250);
    }

    const afterModel = detectModelLabel(site);
    const matches = !astraTarget || ArisAstraPro.matches(afterModel, targetModel);
    return {
      ok: matches,
      ...(astraTarget ? { model_matches: matches } : {}),
      ...(!matches ? { error: "Cannot confirm " + targetModel + " in active model selector" } : {}),
      site,
      beforeModel,
      afterModel,
      clickedModelText,
      clickedEffortText,
      menuSnapshot,
      effortMenuSnapshot,
    };
  }

  function findSendButton(site) {
    if (site === "chatgpt") {
      return queryFirstVisible([
        'button[data-testid="send-button"]',
        'button[aria-label*="Send prompt" i]',
        'button[aria-label*="Send message" i]',
        'button[aria-label*="Send" i]',
        'button[aria-label*="发送"]',
        'button[aria-label*="提交"]',
      ]);
    }
    if (site === "gemini") {
      return queryFirstVisible([
        "button.send-button",
        'button[aria-label*="Send message" i]',
        'button[aria-label*="Send" i]',
        'button[aria-label*="发送"]',
        'button[mattooltip*="Send" i]',
        'button[mattooltip*="发送"]',
      ]);
    }
    return null;
  }

  const STRICT_STOP_LABEL_RE =
    /^(?:stop(?:\s+(?:streaming|generating|response|thinking|answering))?|停止(?:流式传输|流式输出|生成|回答|回复|思考)?)$/i;

  function isExcludedStopAncestor(el) {
    return Boolean(
      el &&
        el.closest(
          'user-query, model-response, message-content, .conversation-turn, article, [data-message-author-role], [class*="resource-card"], nav, aside, [data-aris-overlay="1"]'
        )
    );
  }

  function findActiveStopButton(site) {
    if (site === "chatgpt") {
      const canonical = queryFirstVisible(['button[data-testid="stop-button"]']);
      if (canonical && !isExcludedStopAncestor(canonical)) return canonical;
      const scope = findComposerScope("chatgpt");
      if (scope && scope !== document.body) {
        for (const btn of scope.querySelectorAll("button[aria-label]")) {
          if (!isVisible(btn) || isExcludedStopAncestor(btn)) continue;
          const label = String(btn.getAttribute("aria-label") || "").trim();
          if (STRICT_STOP_LABEL_RE.test(label)) return btn;
        }
      }
      // Fallback across document (bottom-up) in case composer wrapper changed or writing-block mounted
      const allBtns = Array.from(document.querySelectorAll("button[aria-label]")).reverse();
      for (const btn of allBtns) {
        if (!isVisible(btn) || isExcludedStopAncestor(btn)) continue;
        if (btn.closest && btn.closest('[data-testid*="writing-block"]')) continue;
        const label = String(btn.getAttribute("aria-label") || "").trim();
        if (STRICT_STOP_LABEL_RE.test(label)) return btn;
      }
      return null;
    }
    if (site === "gemini") {
      const canonical = queryFirstVisible(["button.stop-button"]);
      if (canonical && !isExcludedStopAncestor(canonical)) return canonical;
      const scope = findComposerScope("gemini");
      if (scope && scope !== document.body) {
        const icon = queryFirstVisible(['mat-icon[fonticon="stop"]'], scope);
        if (icon && !isExcludedStopAncestor(icon)) return icon;
        for (const btn of scope.querySelectorAll("button[aria-label]")) {
          if (!isVisible(btn) || isExcludedStopAncestor(btn)) continue;
          const label = String(btn.getAttribute("aria-label") || "").trim();
          if (STRICT_STOP_LABEL_RE.test(label)) return btn;
        }
      }
      return null;
    }
    return null;
  }

  function isGenerating(site) {
    if (site === "chatgpt") {
      const stopBtn = findActiveStopButton("chatgpt");
      if (stopBtn) return { active: true, detail: "ChatGPT generating / thinking (stop button active)" };
      const turns = findAssistantTurnContainers(site);
      const lastTurn = turns.length ? turns[turns.length - 1] : null;
      const streamScope = lastTurn || document;
      const streaming = queryFirstVisible([".result-streaming", "[data-is-streaming='true']"], streamScope);
      if (streaming) return { active: true, detail: "ChatGPT streaming response" };
      if (lastTurn) {
        const text = (lastTurn.innerText || "").trim();
        if (/^(Thinking|Pro thinking|Searching|Reasoning|正在思考|思考中)/i.test(text) && text.length < 180) {
          const md = extractMarkdownFromTurn(site, lastTurn);
          if (!md || md.length < 40) {
            return { active: true, detail: "ChatGPT Pro thinking in progress" };
          }
        }
      }
      return { active: false, detail: "" };
    }

    if (site === "gemini") {
      const stopBtn = findActiveStopButton("gemini");
      if (stopBtn) return { active: true, detail: "Gemini generating / thinking (stop button active)" };
      const turns = findAssistantTurnContainers("gemini");
      const lastTurn = turns.length ? turns[turns.length - 1] : null;
      const scope = lastTurn || document;
      const progressBar = queryFirstVisible(["mat-progress-bar"], scope);
      if (progressBar) return { active: true, detail: "Gemini progress bar active" };
      const avatarSpinner = queryFirstVisible([".avatar_spinner_animation"], scope);
      if (avatarSpinner) {
        const st = getComputedStyle(avatarSpinner);
        if (st && st.animationName && st.animationName !== "none" && st.animationPlayState !== "paused") {
          return { active: true, detail: "Gemini avatar spinner animating" };
        }
      }
      // Note: On background tabs Chrome throttles Gemini's `.md-content.animate` fade-in,
      // leaving `aria-busy="true"` permanently on `.markdown-main-panel` even AFTER the
      // reply is finished and Stop disappeared! Only treat `aria-busy="true"` as active
      // when the last turn has NOT yet rendered any answer text.
      const busyEl = queryFirstVisible(["[aria-busy='true']"], scope);
      if (busyEl) {
        const renderedText = lastTurn ? (extractMarkdownFromTurn("gemini", lastTurn) || "").trim() : "";
        if (!renderedText.length) {
          return { active: true, detail: "Gemini thinking spinner active (empty turn)" };
        }
      }
      return { active: false, detail: "" };
    }
    return { active: false, detail: "" };
  }

  function lowestCommonAncestor(nodes) {
    if (!nodes || !nodes.length) return null;
    const ancestorChain = (n) => {
      const chain = [];
      let cur = n;
      while (cur) {
        chain.push(cur);
        cur = cur.parentElement;
      }
      return chain;
    };
    let common = ancestorChain(nodes[0]);
    for (let i = 1; i < nodes.length; i++) {
      const set = new Set(ancestorChain(nodes[i]));
      common = common.filter((el) => set.has(el));
      if (!common.length) return null;
    }
    return common[0];
  }

  function isLaidOut(el) {
    if (!el || !el.getBoundingClientRect) return false;
    const style = window.getComputedStyle(el);
    if (!style || style.display === "none" || style.visibility === "hidden") {
      return false;
    }
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  }

  function findActiveMain(site) {
    const composer = findComposer(site);
    if (composer) {
      const m = composer.closest("main");
      if (m) return m;
    }
    const mains = Array.from(document.querySelectorAll("main"));
    const visibleMains = mains.filter((m) => isLaidOut(m));
    if (visibleMains.length) {
      visibleMains.sort((a, b) => (b.innerText || "").length - (a.innerText || "").length);
      return visibleMains[0];
    }
    return document.body;
  }

  function findChatGPTAssistantTurnsByActionBar() {
    const main = findActiveMain("chatgpt");
    const composer = findComposer("chatgpt");
    // Locate exact turn-level Copy buttons (NOT "复制代码"/"复制表格"/"Copy code"/"Copy table").
    // Use isLaidOut (allows opacity-0 hover-revealed action bars on older turns, skips display:none SPA caches).
    const copyBtns = Array.from(main.querySelectorAll("button[aria-label]")).filter((b) => {
      if (!isLaidOut(b)) return false;
      if (b.closest && b.closest('[data-testid*="writing-block"]')) return false;
      const lbl = (b.getAttribute("aria-label") || "").trim();
      return /^(copy|copy response|copy message|复制|复制消息|复制回复)$/i.test(lbl);
    });
    if (!copyBtns.length) return [];

    // Assistant action bars always sit next to assistant-only buttons (朗读/分享/来源/更多操作/重新生成/点赞)
    const assistantSiblingRe =
      /^(read aloud|share|sources|more actions|regenerate|switch model|good response|bad response|try again|朗读|分享|来源|更多操作|重新生成|切换模型|好回复|坏回复|赞|踩)$/i;

    const assistantBars = [];
    const allTurnAnchors = [];

    for (const copyBtn of copyBtns) {
      // Walk up at most 3 levels to get the button row container
      let bar = copyBtn.parentElement;
      for (let up = 0; up < 3 && bar && bar.parentElement; up++) {
        const btns = Array.from(bar.querySelectorAll("button[aria-label]"));
        if (btns.length >= 2) break;
        bar = bar.parentElement;
      }
      if (!bar) continue;
      if (composer && bar.contains(composer)) continue;
      allTurnAnchors.push(bar);
      const siblingLabels = Array.from(bar.querySelectorAll("button[aria-label]")).map((b) =>
        (b.getAttribute("aria-label") || "").trim()
      );
      if (siblingLabels.some((lbl) => assistantSiblingRe.test(lbl))) {
        assistantBars.push(bar);
      }
    }
    if (!assistantBars.length) return [];

    // From each assistant action bar, climb UP and stop at the FIRST ancestor
    // that merges the action bar with actual assistant prose (<p>, headings, tables,
    // lists, code blocks) — this lands cleanly on the AssistantMessage component
    // and NEVER climbs up into an outer User+Assistant exchange wrapper!
    const nonButtonTextLen = (el) => {
      if (!el) return 0;
      const clone = el.cloneNode(true);
      for (const b of clone.querySelectorAll("button, svg, script, style")) {
        b.remove();
      }
      return (clone.textContent || "").replace(/\s+/g, " ").trim().length;
    };
    const hasProseContent = (el) => {
      if (!el) return false;
      for (const n of el.querySelectorAll("p, h1, h2, h3, h4, h5, h6, table, ul, ol, pre, .cm-editor")) {
        if (!n.closest("button") && (n.textContent || "").trim().length > 0) {
          return true;
        }
      }
      return nonButtonTextLen(el) >= 120;
    };

    const turns = [];
    const seen = new Set();

    for (const bar of assistantBars) {
      let cur = bar;
      let turnEl = null;
      while (cur && cur.parentElement && cur.parentElement !== main && cur.parentElement !== document.body) {
        const par = cur.parentElement;
        if (composer && par.contains(composer)) break;
        if (assistantBars.some((other) => other !== bar && par.contains(other))) break;
        cur = par;
        if (hasProseContent(cur)) {
          turnEl = cur;
          break;
        }
      }
      if (!turnEl) turnEl = cur;
      if (turnEl && !seen.has(turnEl)) {
        seen.add(turnEl);
        turns.push(turnEl);
      }
    }
    return turns;
  }

  function findAssistantTurnContainers(site) {
    if (site === "chatgpt") {
      // Legacy ChatGPT selectors first (still used on some surfaces)
      const byRole = Array.from(
        document.querySelectorAll('[data-message-author-role="assistant"]')
      );
      if (byRole.length) return byRole;
      const byArticle = Array.from(
        document.querySelectorAll('article[data-testid^="conversation-turn-"]')
      ).filter((art) => !art.querySelector('[data-message-author-role="user"]'));
      if (byArticle.length) return byArticle;
      // 2026 ChatGPT selectorless / Tailwind DOM: anchor cleanly from assistant action bars via LCA
      return findChatGPTAssistantTurnsByActionBar();
    }
    if (site === "gemini") {
      const resps = Array.from(document.querySelectorAll("model-response"));
      if (resps.length) return resps;
      return Array.from(document.querySelectorAll("message-content"));
    }
    return [];
  }

  function findAssistantNodes(site) {
    return findAssistantTurnContainers(site);
  }

  function isChatGPTUserBlock(el) {
    if (!el) return false;
    // Check sr-only speaker heading ("你说：" / "You said:")
    for (const h of el.querySelectorAll("h1, h2, h3, h4, h5, h6, .sr-only, [class*='sr-only']")) {
      const t = (h.textContent || "").trim();
      if (/^(你说|you said)\s*[:：]?$/i.test(t)) return true;
    }
    const head = (el.innerText || "").trim().slice(0, 40);
    if (/^(你说：|you said:)/i.test(head)) return true;
    // Check for user-message Edit button (exclude CodeMirror "编辑代码")
    for (const b of el.querySelectorAll("button[aria-label]")) {
      const lbl = (b.getAttribute("aria-label") || "").trim();
      if (/^(编辑|编辑消息|edit|edit message)$/i.test(lbl)) return true;
    }
    return false;
  }

  function isChatGPTThoughtSummaryBlock(el) {
    if (!el) return false;
    if (el.querySelector("table, h1, h2, h3, pre, .cm-editor")) return false;
    const txt = (el.innerText || "").trim();
    if (!txt) return true;
    if (txt.length < 400 && /^(已思考|思考了|思考过程|thought for|reasoned for|worked for|pro thinking|activity|活动)/i.test(txt)) {
      return true;
    }
    return false;
  }

  function findChatGPTAllTurnsByActionBar() {
    const main = findActiveMain("chatgpt");
    const composer = findComposer("chatgpt");
    const copyBtns = Array.from(main.querySelectorAll("button[aria-label]")).filter((b) => {
      if (!isLaidOut(b)) return false;
      if (b.closest && b.closest('[data-testid*="writing-block"]')) return false;
      const lbl = (b.getAttribute("aria-label") || "").trim();
      return /^(copy|copy response|copy message|复制|复制消息|复制回复)$/i.test(lbl);
    });
    if (!copyBtns.length) return [];

    const assistantSiblingRe =
      /^(read aloud|share|sources|more actions|regenerate|switch model|good response|bad response|try again|朗读|分享|来源|更多操作|重新生成|切换模型|好回复|坏回复|赞|踩)$/i;

    const anchors = [];
    const seenBars = new Set();
    for (const copyBtn of copyBtns) {
      let bar = copyBtn.parentElement;
      for (let up = 0; up < 3 && bar && bar.parentElement; up++) {
        const btns = Array.from(bar.querySelectorAll("button[aria-label]"));
        if (btns.length >= 2) break;
        bar = bar.parentElement;
      }
      if (!bar || seenBars.has(bar)) continue;
      if (composer && bar.contains(composer)) continue;
      seenBars.add(bar);
      const siblingLabels = Array.from(bar.querySelectorAll("button[aria-label]")).map((b) =>
        (b.getAttribute("aria-label") || "").trim()
      );
      const role = siblingLabels.some((lbl) => assistantSiblingRe.test(lbl)) ? "assistant" : "user";
      anchors.push({ role, bar });
    }
    if (!anchors.length) return [];

    const allBars = anchors.map((a) => a.bar);
    const nonButtonTextLen = (el) => {
      if (!el) return 0;
      const clone = el.cloneNode(true);
      for (const b of clone.querySelectorAll("button, svg, script, style")) {
        b.remove();
      }
      return (clone.textContent || "").replace(/\s+/g, " ").trim().length;
    };
    const hasProseContent = (el) => {
      if (!el) return false;
      for (const n of el.querySelectorAll("p, h1, h2, h3, h4, h5, h6, table, ul, ol, pre, .cm-editor")) {
        if (!n.closest("button") && (n.textContent || "").trim().length > 0) {
          return true;
        }
      }
      return nonButtonTextLen(el) >= 120;
    };

    const items = [];
    const seenEls = new Set();
    for (const anchor of anchors) {
      let cur = anchor.bar;
      let turnEl = null;
      while (cur && cur.parentElement && cur.parentElement !== main && cur.parentElement !== document.body) {
        const par = cur.parentElement;
        if (composer && par.contains(composer)) break;
        if (allBars.some((other) => other !== anchor.bar && par.contains(other))) break;
        cur = par;
        if (anchor.role === "assistant") {
          if (hasProseContent(cur)) {
            turnEl = cur;
            break;
          }
        } else {
          if (nonButtonTextLen(cur) > 0) {
            turnEl = cur;
          }
        }
      }
      if (!turnEl) turnEl = cur;
      if (turnEl && !seenEls.has(turnEl)) {
        seenEls.add(turnEl);
        items.push({ role: anchor.role, el: turnEl });
      }
    }
    return items;
  }

  function findAllConversationTurns(site) {
    if (site === "chatgpt") {
      const main = findActiveMain("chatgpt");
      const assistantEls = findAssistantTurnContainers("chatgpt");
      let userEls = Array.from(main.querySelectorAll('[data-message-author-role="user"]'));
      if (!userEls.length) {
        const byBars = findChatGPTAllTurnsByActionBar();
        userEls = byBars.filter((t) => t.role === "user").map((t) => t.el);
      }
      if (!userEls.length) {
        for (const aEl of assistantEls) {
          const stack = aEl.querySelector && aEl.querySelector('[data-spacing="activity"]');
          if (stack && stack.children.length > 0) {
            for (const child of Array.from(stack.children)) {
              if (isChatGPTUserBlock(child)) userEls.push(child);
            }
          }
        }
      }
      const combined = [
        ...userEls.map((el) => ({ role: "user", el })),
        ...assistantEls.map((el) => ({ role: "assistant", el })),
      ];
      combined.sort((a, b) => {
        if (a.el === b.el) return a.role === "user" ? -1 : 1;
        // If an assistant wrapper contains a user block (2026 activityStack), user always precedes assistant
        if (a.el.contains && a.el.contains(b.el) && a.role === "assistant" && b.role === "user") return 1;
        if (b.el.contains && b.el.contains(a.el) && b.role === "assistant" && a.role === "user") return -1;
        if (a.el.compareDocumentPosition) {
          const pos = a.el.compareDocumentPosition(b.el);
          if (pos & Node.DOCUMENT_POSITION_FOLLOWING) return -1;
          if (pos & Node.DOCUMENT_POSITION_PRECEDING) return 1;
        }
        return 0;
      });
      return combined;
    }
    if (site === "gemini") {
      const both = Array.from(document.querySelectorAll("user-query, model-response"));
      if (both.length) {
        return both.map((el) => ({
          role: el.tagName.toUpperCase() === "USER-QUERY" ? "user" : "assistant",
          el,
        }));
      }
      return findAssistantTurnContainers(site).map((el) => ({ role: "assistant", el }));
    }
    return [];
  }

  function extractUserTurnMarkdown(site, turnEl, svgCollector, maxInlineSvgs) {
    if (!turnEl) return "";
    const extractor = window.ARIS_MD_EXTRACT;
    let target = turnEl;
    if (site === "chatgpt") {
      const preWrap = turnEl.querySelector && (turnEl.querySelector(".whitespace-pre-wrap") || turnEl.querySelector(".markdown"));
      if (preWrap) target = preWrap;
    } else if (site === "gemini") {
      const q = turnEl.querySelector && (turnEl.querySelector(".query-text") || turnEl.querySelector(".query-content"));
      if (q) target = q;
    }
    let md = "";
    if (extractor && typeof extractor.domToMarkdown === "function") {
      md = svgCollector
        ? extractor.domToMarkdown(target, { svgCollector, maxInlineSvgs: maxInlineSvgs || 300 })
        : extractor.domToMarkdown(target);
    } else {
      md = (target.innerText || "").trim();
    }
    md = md.replace(/^(?:\*{0,2}(?:你说|You said)\s*[:：]?\*{0,2}\s*\n+)+/i, "").trim();
    return md;
  }

  function findConversationScrollContainer(site) {
    const main = findActiveMain(site);
    const turns = findAssistantTurnContainers(site);
    const isScrollable = (el) => {
      if (!el) return false;
      if (el === document.scrollingElement || el === document.documentElement || el === document.body) {
        return el.scrollHeight > (el.clientHeight || window.innerHeight || 0) + 40;
      }
      const st = window.getComputedStyle(el);
      if (!st) return false;
      const oy = (st.overflowY || "").toLowerCase();
      if (!(oy === "auto" || oy === "scroll" || oy === "overlay")) return false;
      return el.scrollHeight > el.clientHeight + 40 && el.clientHeight >= 180;
    };

    const candidates = [];
    const seen = new Set();
    const consider = (el) => {
      if (!el || seen.has(el)) return;
      seen.add(el);
      if (!isScrollable(el)) return;
      if (turns.length && !turns.every((t) => el.contains(t))) return;
      candidates.push(el);
    };

    // 1. Collect ALL scrollable ancestors from the last mounted turn up to documentElement
    if (turns.length) {
      let cur = turns[turns.length - 1].parentElement;
      while (cur) {
        consider(cur);
        cur = cur.parentElement;
      }
    }

    // 2. Also inspect <main> and its direct scrollable containers + document.scrollingElement
    if (main && main.querySelectorAll) {
      consider(main);
      for (const el of main.querySelectorAll("div, section")) {
        consider(el);
      }
    }
    consider(document.scrollingElement || document.documentElement);

    if (candidates.length) {
      // Pick the scroller enclosing ALL mounted turns with the largest scrollable span (scrollHeight - clientHeight)
      candidates.sort((a, b) => {
        const spanA = a.scrollHeight - (a.clientHeight || window.innerHeight || 0);
        const spanB = b.scrollHeight - (b.clientHeight || window.innerHeight || 0);
        if (spanB !== spanA) return spanB - spanA;
        return b.scrollHeight - a.scrollHeight;
      });
      return candidates[0];
    }

    return document.scrollingElement || document.documentElement || document.body;
  }

  function clickScrollToBottomButton(site) {
    const scopes = [findActiveMain(site), document];
    for (const scope of scopes) {
      if (!scope || !scope.querySelectorAll) continue;
      for (const btn of scope.querySelectorAll("button[aria-label], button[data-testid]")) {
        if (!isVisible(btn) || btn.disabled) continue;
        const lbl = (btn.getAttribute("aria-label") || "").trim();
        const tid = (btn.getAttribute("data-testid") || "").trim();
        if (
          /^(scroll to bottom|滚动到底部|回到底部|跳到底部)$/i.test(lbl) ||
          /scroll.*bottom/i.test(tid)
        ) {
          try {
            btn.click();
            return true;
          } catch (_e) {}
        }
      }
    }
    return false;
  }

  function dispatchScrollEvent(scroller) {
    try {
      scroller.dispatchEvent(new Event("scroll", { bubbles: true }));
    } catch (_e) {}
    try {
      window.dispatchEvent(new Event("scroll"));
    } catch (_e) {}
  }

  async function scrollConversationToBottom(site, maxPasses) {
    const passes = Number(maxPasses) || 8;
    let scroller = findConversationScrollContainer(site);
    let clickedBtn = false;
    let lastSig = "";
    let stableCount = 0;

    for (let i = 0; i < passes; i++) {
      if (clickScrollToBottomButton(site)) {
        clickedBtn = true;
        await sleep(320);
      }
      scroller = findConversationScrollContainer(site);
      if (scroller) {
        const targetTop = Math.max(0, scroller.scrollHeight - scroller.clientHeight);
        if (Math.abs(scroller.scrollTop - targetTop) > 4) {
          scroller.scrollTop = scroller.scrollHeight;
          dispatchScrollEvent(scroller);
        }
      }
      await sleep(320);
      const turns = findAssistantTurnContainers(site);
      const lastTurn = turns.length ? turns[turns.length - 1] : null;
      const sig = `${scroller ? scroller.scrollHeight : 0}|${turns.length}|${
        lastTurn ? simpleHash((lastTurn.innerText || "").slice(0, 400)) : ""
      }`;
      const atBottom =
        !scroller || scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight <= 24;
      if (sig === lastSig && atBottom) {
        stableCount += 1;
        if (stableCount >= 2) break;
      } else {
        stableCount = 0;
        lastSig = sig;
      }
    }
    return {
      scrollerTag: scroller ? `${scroller.tagName.toLowerCase()}` : "none",
      scrollHeight: scroller ? scroller.scrollHeight : 0,
      scrollTop: scroller ? scroller.scrollTop : 0,
      clickedBtn,
    };
  }

  function normalizeForFingerprint(md) {
    return String(md || "")
      .replace(/\{\{ARIS_SVG_LINK:[^}]+\}\}/g, "<SVG>")
      .replace(/\s+/g, " ")
      .trim();
  }

  function buildExchangeFingerprint(userMd, asstMd) {
    const u = normalizeForFingerprint(userMd);
    const a = normalizeForFingerprint(asstMd);
    return simpleHash(`${u.slice(0, 260)}||${a.slice(0, 320)}||${a.slice(-180)}`);
  }

  function extractMountedExchanges(site) {
    const exchanges = [];

    if (site === "chatgpt") {
      const main = findActiveMain("chatgpt");
      // Case A: Legacy explicit data-message-author-role DOM
      const roleNodes = Array.from(
        main.querySelectorAll('[data-message-author-role="user"], [data-message-author-role="assistant"]')
      );
      if (roleNodes.length) {
        let pendingUser = null;
        for (const el of roleNodes) {
          const role = el.getAttribute("data-message-author-role");
          if (role === "user") {
            if (pendingUser) {
              const key = buildExchangeFingerprint(pendingUser.md, "");
              exchanges.push({
                key,
                userMd: pendingUser.md,
                asstMd: "",
                userSvgs: pendingUser.svgs,
                asstSvgs: [],
                thoughts: "",
                modelSlug: null,
                thinkingSec: null,
                charLen: pendingUser.md.length,
              });
            }
            const uSvgs = [];
            const uMd = extractUserTurnMarkdown(site, el, uSvgs, 200);
            pendingUser = uMd ? { md: uMd, svgs: uSvgs } : null;
          } else {
            const ext = extractTurnContent(site, el, { collectSvgs: true, maxInlineSvgs: 200 });
            const uMd = pendingUser ? pendingUser.md : "";
            const uSvgs = pendingUser ? pendingUser.svgs : [];
            pendingUser = null;
            const aMd = ext.markdown || "";
            if (!uMd && !aMd) continue;
            const thoughts = extractThoughtsFromTurn(site, el);
            exchanges.push({
              key: buildExchangeFingerprint(uMd, aMd),
              userMd: uMd,
              asstMd: aMd,
              userSvgs: uSvgs,
              asstSvgs: ext.inlineSvgs || [],
              thoughts,
              modelSlug: extractTurnModelSlug(site, el),
              thinkingSec: extractThinkingDurationSec(site, el, thoughts),
              charLen: uMd.length + aMd.length,
            });
          }
        }
        if (pendingUser) {
          exchanges.push({
            key: buildExchangeFingerprint(pendingUser.md, ""),
            userMd: pendingUser.md,
            asstMd: "",
            userSvgs: pendingUser.svgs,
            asstSvgs: [],
            thoughts: "",
            modelSlug: null,
            thinkingSec: null,
            charLen: pendingUser.md.length,
          });
        }
        return exchanges;
      }

      // Case B: 2026 ChatGPT selectorless / activityStack DOM
      // Each container from findAssistantTurnContainers() wraps [userBlock, thoughtBlock?, assistantBlock]
      // inside div[data-spacing="activity"], guaranteeing 100% parity with single-turn extractTurnContent()!
      const assistantEls = findAssistantTurnContainers("chatgpt");
      const allByBars = findChatGPTAllTurnsByActionBar();
      const orphanUserEls = allByBars
        .filter((t) => t.role === "user")
        .map((t) => t.el)
        .filter((uEl) => !assistantEls.some((aEl) => aEl === uEl || aEl.contains(uEl)));

      const pairedOrphans = new Set();
      for (const turnEl of assistantEls) {
        let userMd = "";
        const userSvgs = [];
        const activityStack = turnEl.querySelector('[data-spacing="activity"]');
        if (activityStack && activityStack.children.length > 0) {
          const uParts = [];
          for (const child of Array.from(activityStack.children)) {
            if (isChatGPTUserBlock(child)) {
              const part = extractUserTurnMarkdown(site, child, userSvgs, 200);
              if (part) uParts.push(part);
            }
          }
          userMd = uParts.join("\n\n").trim();
        }
        if (!userMd && orphanUserEls.length) {
          // Find the closest preceding orphan user block in document order
          let bestPrev = null;
          for (const uEl of orphanUserEls) {
            if (pairedOrphans.has(uEl)) continue;
            if (uEl.compareDocumentPosition && (uEl.compareDocumentPosition(turnEl) & Node.DOCUMENT_POSITION_FOLLOWING)) {
              bestPrev = uEl;
            }
          }
          if (bestPrev) {
            pairedOrphans.add(bestPrev);
            userMd = extractUserTurnMarkdown(site, bestPrev, userSvgs, 200);
          }
        }
        const ext = extractTurnContent(site, turnEl, { collectSvgs: true, maxInlineSvgs: 200 });
        const asstMd = ext.markdown || "";
        if (!userMd && !asstMd) continue;
        const thoughts = extractThoughtsFromTurn(site, turnEl);
        exchanges.push({
          key: buildExchangeFingerprint(userMd, asstMd),
          userMd,
          asstMd,
          userSvgs,
          asstSvgs: ext.inlineSvgs || [],
          thoughts,
          modelSlug: extractTurnModelSlug(site, turnEl),
          thinkingSec: extractThinkingDurationSec(site, turnEl, thoughts),
          charLen: userMd.length + asstMd.length,
        });
      }
      return exchanges;
    }

    if (site === "gemini") {
      const both = Array.from(document.querySelectorAll("user-query, model-response"));
      if (both.length) {
        let pendingUser = null;
        for (const el of both) {
          const isUser = el.tagName.toUpperCase() === "USER-QUERY";
          if (isUser) {
            if (pendingUser) {
              exchanges.push({
                key: buildExchangeFingerprint(pendingUser.md, ""),
                userMd: pendingUser.md,
                asstMd: "",
                userSvgs: pendingUser.svgs,
                asstSvgs: [],
                thoughts: "",
                modelSlug: null,
                thinkingSec: null,
                charLen: pendingUser.md.length,
              });
            }
            const uSvgs = [];
            const uMd = extractUserTurnMarkdown(site, el, uSvgs, 200);
            pendingUser = uMd ? { md: uMd, svgs: uSvgs } : null;
          } else {
            const ext = extractTurnContent(site, el, { collectSvgs: true, maxInlineSvgs: 200 });
            const uMd = pendingUser ? pendingUser.md : "";
            const uSvgs = pendingUser ? pendingUser.svgs : [];
            pendingUser = null;
            const aMd = ext.markdown || "";
            if (!uMd && !aMd) continue;
            const thoughts = extractThoughtsFromTurn(site, el);
            exchanges.push({
              key: buildExchangeFingerprint(uMd, aMd),
              userMd: uMd,
              asstMd: aMd,
              userSvgs: uSvgs,
              asstSvgs: ext.inlineSvgs || [],
              thoughts,
              modelSlug: null,
              thinkingSec: null,
              charLen: uMd.length + aMd.length,
            });
          }
        }
        if (pendingUser) {
          exchanges.push({
            key: buildExchangeFingerprint(pendingUser.md, ""),
            userMd: pendingUser.md,
            asstMd: "",
            userSvgs: pendingUser.svgs,
            asstSvgs: [],
            thoughts: "",
            modelSlug: null,
            thinkingSec: null,
            charLen: pendingUser.md.length,
          });
        }
        return exchanges;
      }
      for (const el of findAssistantTurnContainers(site)) {
        const ext = extractTurnContent(site, el, { collectSvgs: true, maxInlineSvgs: 200 });
        if (!ext.markdown) continue;
        const thoughts = extractThoughtsFromTurn(site, el);
        exchanges.push({
          key: buildExchangeFingerprint("", ext.markdown),
          userMd: "",
          asstMd: ext.markdown,
          userSvgs: [],
          asstSvgs: ext.inlineSvgs || [],
          thoughts,
          modelSlug: null,
          thinkingSec: null,
          charLen: ext.markdown.length,
        });
      }
    }

    return exchanges;
  }

  function mergeExchangesSnapshot(orderedKeys, byKey, snapshot, direction) {
    if (!snapshot || !snapshot.length) return 0;
    let added = 0;

    // First, upgrade any existing entry if the new viewport mounted a fuller copy
    for (const ex of snapshot) {
      const prev = byKey.get(ex.key);
      if (prev) {
        const prevSvgs = (prev.userSvgs || []).length + (prev.asstSvgs || []).length;
        const nextSvgs = (ex.userSvgs || []).length + (ex.asstSvgs || []).length;
        if (ex.charLen > prev.charLen || nextSvgs > prevSvgs) {
          byKey.set(ex.key, ex);
        }
      }
    }

    if (orderedKeys.length === 0) {
      for (const ex of snapshot) {
        if (!byKey.has(ex.key)) {
          byKey.set(ex.key, ex);
          orderedKeys.push(ex.key);
          added += 1;
        }
      }
      return added;
    }

    if (direction === "up") {
      // Snapshot is top-to-bottom; find the FIRST key already known to anchor prepending cleanly
      let firstKnownSnapIdx = -1;
      let firstKnownOrdIdx = -1;
      for (let i = 0; i < snapshot.length; i++) {
        const ordIdx = orderedKeys.indexOf(snapshot[i].key);
        if (ordIdx !== -1) {
          firstKnownSnapIdx = i;
          firstKnownOrdIdx = ordIdx;
          break;
        }
      }
      if (firstKnownSnapIdx === -1) {
        // No overlap (large jump upward): prepend the entire snapshot at index 0 in DOM order
        const fresh = [];
        for (const ex of snapshot) {
          if (!byKey.has(ex.key)) {
            byKey.set(ex.key, ex);
            fresh.push(ex.key);
            added += 1;
          }
        }
        if (fresh.length) orderedKeys.splice(0, 0, ...fresh);
        return added;
      }
      // Insert everything before firstKnownSnapIdx right before firstKnownOrdIdx
      const beforeFresh = [];
      for (let i = 0; i < firstKnownSnapIdx; i++) {
        const ex = snapshot[i];
        if (!byKey.has(ex.key)) {
          byKey.set(ex.key, ex);
          beforeFresh.push(ex.key);
          added += 1;
        }
      }
      if (beforeFresh.length) {
        orderedKeys.splice(firstKnownOrdIdx, 0, ...beforeFresh);
      }
      // Also merge any new keys appearing between/after known keys
      let anchorOrdIdx = orderedKeys.indexOf(snapshot[firstKnownSnapIdx].key);
      for (let i = firstKnownSnapIdx + 1; i < snapshot.length; i++) {
        const ex = snapshot[i];
        const existingIdx = orderedKeys.indexOf(ex.key);
        if (existingIdx !== -1) {
          anchorOrdIdx = existingIdx;
        } else {
          byKey.set(ex.key, ex);
          anchorOrdIdx += 1;
          orderedKeys.splice(anchorOrdIdx, 0, ex.key);
          added += 1;
        }
      }
      return added;
    }

    // Default direction === "down" (top-to-bottom sweep)
    let anchorOrdIdx = -1;
    for (let i = 0; i < snapshot.length; i++) {
      const ex = snapshot[i];
      const existingIdx = orderedKeys.indexOf(ex.key);
      if (existingIdx !== -1) {
        anchorOrdIdx = existingIdx;
      } else {
        byKey.set(ex.key, ex);
        if (anchorOrdIdx !== -1) {
          anchorOrdIdx += 1;
          orderedKeys.splice(anchorOrdIdx, 0, ex.key);
        } else {
          // Check if a LATER item in this snapshot is already known; if so, insert before it
          let nextKnownOrd = -1;
          for (let j = i + 1; j < snapshot.length; j++) {
            const idx = orderedKeys.indexOf(snapshot[j].key);
            if (idx !== -1) {
              nextKnownOrd = idx;
              break;
            }
          }
          if (nextKnownOrd !== -1) {
            orderedKeys.splice(nextKnownOrd, 0, ex.key);
            anchorOrdIdx = nextKnownOrd;
          } else {
            orderedKeys.push(ex.key);
            anchorOrdIdx = orderedKeys.length - 1;
          }
        }
        added += 1;
      }
    }
    return added;
  }

  function sanitizeSvgSlugForMerge(label) {
    if (!label) return "";
    return String(label)
      .replace(/[^\w\u4e00-\u9fff-]+/g, "_")
      .replace(/^_+|_+$/g, "")
      .slice(0, 40);
  }

  function finalizeExchangesOutput(selectedExchanges, maxTotalSvgs) {
    const limit = Number(maxTotalSvgs) || 500;
    const finalSvgs = [];
    const sections = [];
    let userCount = 0;
    let asstCount = 0;
    let nextSvgIdx = 1;

    const rewriteExchangeText = (text, localSvgs) => {
      let out = text || "";
      for (const svg of localSvgs || []) {
        if (!svg || !svg.placeholder) continue;
        if (finalSvgs.length >= limit) continue;
        const newIdx = nextSvgIdx++;
        const slug = sanitizeSvgSlugForMerge(svg.alt || "");
        const newFilename = `svg_${String(newIdx).padStart(2, "0")}${slug ? "_" + slug : ""}.svg`;
        const newPlaceholder = `{{ARIS_SVG_LINK:${newFilename}}}`;
        if (out.includes(svg.placeholder)) {
          out = out.split(svg.placeholder).join(newPlaceholder);
        }
        finalSvgs.push(
          Object.assign({}, svg, {
            index: newIdx,
            filename: newFilename,
            placeholder: newPlaceholder,
          })
        );
      }
      return out;
    };

    for (let i = 0; i < selectedExchanges.length; i++) {
      const ex = selectedExchanges[i];
      const turnNum = i + 1;
      const parts = [];
      if (ex.userMd) {
        const uFixed = rewriteExchangeText(ex.userMd, ex.userSvgs);
        userCount += 1;
        parts.push(`## User (Turn ${turnNum})\n\n${uFixed}`);
      }
      if (ex.asstMd) {
        const aFixed = rewriteExchangeText(ex.asstMd, ex.asstSvgs);
        asstCount += 1;
        parts.push(`## Assistant (Turn ${turnNum})\n\n${aFixed}`);
      }
      if (parts.length) {
        sections.push(parts.join("\n\n"));
      }
    }

    const rawTitle = (document.title || "").replace(/\s*[-|–—]\s*(ChatGPT|Google Gemini)$/i, "").trim();
    const header = rawTitle && !/^(ChatGPT|Google Gemini)$/i.test(rawTitle) ? `# ${rawTitle}\n\n` : "";
    const fullMd = header + sections.join("\n\n---\n\n");
    return {
      markdown: fullMd,
      inlineSvgs: finalSvgs,
      turnsCount: selectedExchanges.length,
      userTurnsCount: userCount,
      assistantTurnsCount: asstCount,
    };
  }

  async function scanVirtualizedExchanges(site, opts) {
    const allTurns = Boolean(opts && opts.allTurns);
    const lastNTurns = opts && opts.lastNTurns != null ? Math.max(1, Number(opts.lastNTurns)) : null;
    const orderedKeys = [];
    const byKey = new Map();
    let scroller = findConversationScrollContainer(site);
    let scrollSteps = 0;

    if (allTurns) {
      // Scroll cleanly to the very top (repeating while ChatGPT lazy-prepends earlier turns)
      for (let up = 0; up < 8; up++) {
        scroller = findConversationScrollContainer(site);
        if (!scroller) break;
        scroller.scrollTop = 0;
        dispatchScrollEvent(scroller);
        await sleep(340);
        if (scroller.scrollTop <= 5) {
          // Confirm no new prepended history shifted scrollTop away from 0
          await sleep(220);
          if (scroller.scrollTop <= 5) break;
        }
      }

      mergeExchangesSnapshot(orderedKeys, byKey, extractMountedExchanges(site), "down");

      let stalledSteps = 0;
      const maxSteps = 150;
      for (let step = 0; step < maxSteps; step++) {
        scroller = findConversationScrollContainer(site);
        if (!scroller) break;
        const maxTop = Math.max(0, scroller.scrollHeight - scroller.clientHeight);
        if (scroller.scrollTop >= maxTop - 8) {
          break;
        }
        const delta = Math.max(360, Math.floor((scroller.clientHeight || 700) * 0.7));
        const prevTop = scroller.scrollTop;
        scroller.scrollTop = Math.min(maxTop, prevTop + delta);
        dispatchScrollEvent(scroller);
        scrollSteps += 1;
        await sleep(300);

        mergeExchangesSnapshot(orderedKeys, byKey, extractMountedExchanges(site), "down");

        if (Math.abs(scroller.scrollTop - prevTop) < 3) {
          stalledSteps += 1;
          if (stalledSteps >= 3) break;
        } else {
          stalledSteps = 0;
        }
      }

      // Final settle at true bottom to ensure latest turn + SVGs are 100% mounted
      await scrollConversationToBottom(site, 4);
      mergeExchangesSnapshot(orderedKeys, byKey, extractMountedExchanges(site), "down");
    } else if (lastNTurns != null) {
      // Fast bottom-up scan: start at true bottom, walk upward ONLY until >= lastNTurns exchanges captured!
      await scrollConversationToBottom(site, 6);
      mergeExchangesSnapshot(orderedKeys, byKey, extractMountedExchanges(site), "up");

      let stalledSteps = 0;
      const maxUpSteps = 60;
      for (let step = 0; step < maxUpSteps; step++) {
        const asstCount = orderedKeys.filter((k) => byKey.get(k) && byKey.get(k).asstMd).length;
        if (asstCount >= lastNTurns) break;
        scroller = findConversationScrollContainer(site);
        if (!scroller || scroller.scrollTop <= 2) break;

        const delta = Math.max(360, Math.floor((scroller.clientHeight || 700) * 0.7));
        const prevTop = scroller.scrollTop;
        scroller.scrollTop = Math.max(0, prevTop - delta);
        dispatchScrollEvent(scroller);
        scrollSteps += 1;
        await sleep(320);

        mergeExchangesSnapshot(orderedKeys, byKey, extractMountedExchanges(site), "up");

        if (Math.abs(scroller.scrollTop - prevTop) < 3) {
          stalledSteps += 1;
          if (stalledSteps >= 3) break;
        } else {
          stalledSteps = 0;
        }
      }

      // Park back at the bottom so the tab stays synchronized on the latest turn
      if (scrollSteps > 0) {
        await scrollConversationToBottom(site, 4);
      }
    }

    let selected = orderedKeys.map((k) => byKey.get(k)).filter(Boolean);
    if (!allTurns && lastNTurns != null && selected.length > lastNTurns) {
      selected = selected.slice(selected.length - lastNTurns);
    }

    return {
      exchanges: selected,
      scrollDebug: {
        mode: allTurns ? "all_turns_sweep" : `last_n_turns_${lastNTurns}`,
        scrollSteps,
        totalDiscovered: orderedKeys.length,
        exportedExchanges: selected.length,
        scrollerTag: scroller ? scroller.tagName.toLowerCase() : "none",
        scrollHeight: scroller ? scroller.scrollHeight : 0,
      },
    };
  }

  function extractTurnContent(site, turnEl, opts) {
    if (!turnEl) return { markdown: "", inlineSvgs: [], iframeVisuals: [], remoteImages: [] };
    const extractor = window.ARIS_MD_EXTRACT;
    const collectSvgs = Boolean(opts && (opts.collectSvgs || Array.isArray(opts.svgCollector)));
    const svgCollector = Array.isArray(opts && opts.svgCollector)
      ? opts.svgCollector
      : collectSvgs
      ? []
      : null;
    const collectCrossFrame = Boolean(opts && opts.collectCrossFrame);
    const iframeCollector = Array.isArray(opts && opts.iframeCollector)
      ? opts.iframeCollector
      : collectCrossFrame
      ? []
      : null;
    const imageCollector = Array.isArray(opts && opts.imageCollector)
      ? opts.imageCollector
      : collectCrossFrame
      ? []
      : null;
    const maxInlineSvgs = Number(opts && opts.maxInlineSvgs) || 100;
    const extractOne = (el) => {
      if (!el) return "";
      if (extractor && typeof extractor.domToMarkdown === "function") {
        return svgCollector || iframeCollector || imageCollector
          ? extractor.domToMarkdown(el, {
              svgCollector,
              iframeCollector,
              imageCollector,
              maxInlineSvgs,
            })
          : extractor.domToMarkdown(el);
      }
      return (el.innerText || "").trim();
    };

    let contentRoot = turnEl;

    if (site === "chatgpt") {
      // 1) 2026 ChatGPT: turnEl wraps [div[data-spacing="activity"], ..., div.turn-action-controls]
      //    where data-spacing="activity" holds [userBlock, thoughtBlock?, assistantBlock].
      const activityStack = turnEl.querySelector('[data-spacing="activity"]');
      if (activityStack && activityStack.children.length > 0) {
        const assistantParts = [];
        for (const child of Array.from(activityStack.children)) {
          if (isChatGPTUserBlock(child)) continue;
          if (isChatGPTThoughtSummaryBlock(child)) continue;
          // Skip pure action bar if nested
          if (child.classList && child.classList.contains("turn-action-controls")) continue;
          const md = extractOne(child);
          if (md) assistantParts.push(md);
        }
        if (assistantParts.length) {
          return {
            markdown: assistantParts.join("\n\n").trim(),
            inlineSvgs: svgCollector || [],
            iframeVisuals: iframeCollector || [],
            remoteImages: imageCollector || [],
          };
        }
      }

      // 2) Legacy ChatGPT: .markdown / .prose containers
      const mdNodes = Array.from(turnEl.querySelectorAll(".markdown, .prose")).filter((el) => {
        return !el.closest("[data-testid*='thought'], [class*='thought'], details");
      });
      if (mdNodes.length) {
        const topMd = mdNodes.filter(
          (n) => !mdNodes.some((other) => other !== n && other.contains(n))
        );
        if (topMd.length === 1) {
          contentRoot = topMd[0];
        } else {
          return {
            markdown: topMd.map((n) => extractOne(n)).filter(Boolean).join("\n\n").trim(),
            inlineSvgs: svgCollector || [],
            iframeVisuals: iframeCollector || [],
            remoteImages: imageCollector || [],
          };
        }
      }
    } else if (site === "gemini") {
      // Gemini puts answer in message-content / .markdown, separate from <model-thoughts>
      const mc =
        turnEl.querySelector("message-content .markdown") ||
        turnEl.querySelector("message-content") ||
        turnEl.querySelector(".markdown");
      if (mc) contentRoot = mc;
    }

    return {
      markdown: extractOne(contentRoot),
      inlineSvgs: svgCollector || [],
      iframeVisuals: iframeCollector || [],
      remoteImages: imageCollector || [],
    };
  }

  function extractMarkdownFromTurn(site, turnEl) {
    return extractTurnContent(site, turnEl, { collectSvgs: false }).markdown;
  }

  function extractThoughtsFromTurn(site, turnEl) {
    if (!turnEl) return "";
    if (site === "chatgpt") {
      const activityStack = turnEl.querySelector('[data-spacing="activity"]');
      if (activityStack) {
        const parts = [];
        for (const child of Array.from(activityStack.children)) {
          if (!isChatGPTUserBlock(child) && isChatGPTThoughtSummaryBlock(child)) {
            const t = (child.innerText || "").trim();
            if (t) parts.push(t);
          }
        }
        return parts.join("\n\n");
      }
      return "";
    }
    if (site === "gemini") {
      const th = turnEl.querySelector("model-thoughts, .thoughts-container");
      return th ? (th.innerText || "").trim() : "";
    }
    return "";
  }

  function detectTurnError(site, turnEl) {
    if (!turnEl) return null;
    const text = (turnEl.innerText || "").trim();
    if (text.length < 300) {
      if (
        /something went wrong|network error|there was an error generating a response|too many requests|usage cap|rate limit|出错了|请求过多/i.test(
          text
        ) &&
        turnEl.querySelector("button[data-testid*='regenerate'], .text-red-500, [role='alert']")
      ) {
        return text;
      }
    }
    return null;
  }

  function extractTurnModelSlug(site, turnEl) {
    if (!turnEl || site !== "chatgpt") return null;
    const attrNodes = [
      turnEl,
      ...Array.from(turnEl.querySelectorAll("[data-message-model-slug], [data-model-slug]")),
    ];
    for (const n of attrNodes) {
      if (!n || typeof n.getAttribute !== "function") continue;
      const slug =
        (n.getAttribute("data-message-model-slug") || n.getAttribute("data-model-slug") || "").trim();
      if (slug) return slug;
    }
    return null;
  }

  function extractThinkingDurationSec(site, turnEl, thoughtsText) {
    const candidates = [];
    if (thoughtsText) candidates.push(String(thoughtsText).slice(0, 400));
    if (turnEl && site === "chatgpt") {
      const activityStack = turnEl.querySelector('[data-spacing="activity"]');
      if (activityStack) {
        for (const child of Array.from(activityStack.children)) {
          if (!isChatGPTUserBlock(child) && isChatGPTThoughtSummaryBlock(child)) {
            candidates.push((child.innerText || "").slice(0, 400));
          }
        }
      }
      for (const btn of Array.from(turnEl.querySelectorAll("button, summary"))) {
        const t = (btn.innerText || "").trim();
        if (t && t.length <= 120 && /(thought for|reasoned for|思考|推理)/i.test(t)) {
          candidates.push(t);
        }
      }
    }
    for (const raw of candidates) {
      const s = String(raw || "").replace(/\s+/g, " ");
      // English: "Thought for 21m 14s", "Thought for 2m", "Thought for 48 seconds", "Reasoned for 1h 2m"
      const mEn = s.match(
        /(?:thought|reasoned)\s+for\s+(?:(\d+)\s*h(?:ours?|rs?)?\s*)?(?:(\d+)\s*m(?:in(?:ute)?s?)?\s*)?(?:(\d+)\s*s(?:ec(?:ond)?s?)?)?/i
      );
      if (mEn && (mEn[1] || mEn[2] || mEn[3])) {
        const total =
          (Number(mEn[1] || 0) * 3600) +
          (Number(mEn[2] || 0) * 60) +
          Number(mEn[3] || 0);
        if (total > 0) return total;
      }
      // Chinese: "已思考 21 分 14 秒", "思考了 2 分钟", "思考了 45 秒", "已思考 1 小时 3 分"
      const mZh = s.match(
        /(?:已思考|思考了?|已推理|推理了?)\s*(?:(\d+)\s*(?:小时|时)\s*)?(?:(\d+)\s*(?:分钟|分)\s*)?(?:(\d+)\s*秒)?/
      );
      if (mZh && (mZh[1] || mZh[2] || mZh[3])) {
        const total =
          (Number(mZh[1] || 0) * 3600) +
          (Number(mZh[2] || 0) * 60) +
          Number(mZh[3] || 0);
        if (total > 0) return total;
      }
    }
    return null;
  }

  function detectRateLimitOrDowngradeNotice(site) {
    if (site !== "chatgpt") return null;
    const patterns = [
      /you(?:'ve| have)\s+(?:reached|hit)\s+(?:your|the)\s+[^\n.]{0,80}(?:limit|cap)/i,
      /responses?\s+will\s+use\s+another\s+model/i,
      /(?:switched|switching|falling back)\s+to\s+(?:another|a\s+different|gpt-|mini|instant)/i,
      /temporarily\s+using\s+another\s+model/i,
      /pro\s+(?:plan\s+)?(?:usage\s+)?(?:limit|cap)\s+reached/i,
      /已达到[^\n。]{0,40}(?:上限|限制|额度)/,
      /将使用另一个模型|暂时使用[^\n。]{0,20}模型|已切换(?:至|为)[^\n。]{0,30}模型|模型已降级/,
    ];
    // Strictly inspect UI alerts/toasts/banners/composer-adjacent notices (NEVER assistant markdown prose!)
    const selectors = [
      '[role="alert"]',
      '[role="status"]',
      '[data-testid*="limit" i]',
      '[data-testid*="banner" i]',
      '[data-testid*="toast" i]',
      '[class*="toast" i]',
      "form > div",
    ];
    const seen = new Set();
    for (const sel of selectors) {
      for (const el of Array.from(document.querySelectorAll(sel))) {
        if (seen.has(el) || !isVisible(el)) continue;
        seen.add(el);
        if (el.closest(".markdown, .prose")) continue;
        const txt = (el.innerText || "").replace(/\s+/g, " ").trim();
        if (!txt || txt.length > 400) continue;
        for (const pat of patterns) {
          if (pat.test(txt)) {
            return txt.slice(0, 220);
          }
        }
      }
    }
    return null;
  }

  function snapshotBaseline(site) {
    const turns = findAssistantTurnContainers(site);
    const last = turns.length ? turns[turns.length - 1] : null;
    const lastMd = last ? extractMarkdownFromTurn(site, last) : "";
    return {
      assistantCount: turns.length,
      lastSignature: simpleHash(lastMd),
      url: location.href,
    };
  }

  // ─── File Attachment (Zero-Popup, Background-Tab Safe) ───────────────────

  function base64ToUint8Array(b64) {
    const bin = atob(b64);
    const arr = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) {
      arr[i] = bin.charCodeAt(i);
    }
    return arr;
  }

  // Staged chunk store for large (>6MB / >30MB PDF) attachments streamed from background.js
  const stagedAttachmentStore = new Map();

  function stageAttachmentChunk(msg) {
    const tid = String(msg.transferId || "");
    const idx = Number(msg.attIndex);
    if (!tid || !Number.isFinite(idx)) return false;
    let bucket = stagedAttachmentStore.get(tid);
    if (!bucket) {
      bucket = new Map();
      stagedAttachmentStore.set(tid, bucket);
    }
    let rec = bucket.get(idx);
    if (!rec) {
      rec = {
        name: msg.name || "attachment.bin",
        mimeType: msg.mimeType || "application/octet-stream",
        sizeBytes: Number(msg.sizeBytes) || 0,
        totalChunks: Math.max(1, Number(msg.totalChunks) || 1),
        chunks: new Array(Math.max(1, Number(msg.totalChunks) || 1)),
      };
      bucket.set(idx, rec);
    }
    const cIdx = Number(msg.chunkIndex) || 0;
    rec.chunks[cIdx] = base64ToUint8Array(msg.chunkBase64 || "");
    return true;
  }

  function clearStagedTransfer(transferId) {
    if (!transferId) return;
    stagedAttachmentStore.delete(String(transferId));
  }

  function buildFileFromAttachment(att) {
    if (att && att.staged && att.transferId != null) {
      const bucket = stagedAttachmentStore.get(String(att.transferId));
      const rec = bucket && bucket.get(Number(att.attIndex));
      if (!rec) {
        throw new Error(`Missing staged attachment data for ${att.name}`);
      }
      const parts = rec.chunks.filter(Boolean);
      const blob = new Blob(parts, { type: att.mimeType || rec.mimeType || "application/octet-stream" });
      return new File([blob], att.name || rec.name, {
        type: att.mimeType || rec.mimeType || "application/octet-stream",
        lastModified: Date.now(),
      });
    }
    const bytes = base64ToUint8Array(att.contentBase64 || "");
    return new File([bytes], att.name, {
      type: att.mimeType || "text/plain",
      lastModified: Date.now(),
    });
  }

  function buildDataTransfer(attachments) {
    const dt = new DataTransfer();
    for (const att of attachments) {
      dt.items.add(buildFileFromAttachment(att));
    }
    return dt;
  }

  function querySelectorAllDeep(selector, root = document) {
    const out = [];
    const seen = new Set();
    const visit = (node) => {
      if (!node || !node.querySelectorAll) return;
      for (const el of node.querySelectorAll(selector)) {
        if (!seen.has(el)) {
          seen.add(el);
          out.push(el);
        }
      }
      for (const el of node.querySelectorAll("*")) {
        if (el.shadowRoot) visit(el.shadowRoot);
      }
    };
    visit(root);
    return out;
  }

  function findComposerScope(site) {
    const composer = findComposer(site);
    if (!composer) return document.querySelector("form, input-area-v2") || document.body;
    const form = composer.closest(
      "form, input-area-v2, input-container, .input-area-container, fieldset, .input-area"
    );
    if (form) return form;
    // Walk up 7 levels from visible composer without crossing into <main> message list
    let cur = composer;
    for (let i = 0; i < 7 && cur.parentElement; i++) {
      const p = cur.parentElement;
      if (p.tagName === "MAIN" || p.tagName === "BODY") break;
      if (p.querySelector('button[aria-label="朗读"], button[aria-label="Read aloud"]')) break;
      cur = p;
    }
    return cur;
  }

  function isInsideChatHistory(el) {
    return Boolean(
      el &&
        el.closest(
          'user-query, model-response, message-content, .conversation-turn, article, [data-testid*="writing-block"]'
        )
    );
  }

  function countAttachmentChips(site, filenames) {
    const composerArea = findComposerScope(site);
    const outerArea =
      site === "gemini"
        ? (findComposer(site)?.closest("input-container, .input-area-container, fieldset, chat-window-content") || composerArea)
        : composerArea;
    if (!outerArea) return 0;
    const txt = outerArea.innerText || "";
    const outerAriaText = Array.from(outerArea.querySelectorAll("[aria-label]"))
      .filter((el) => !isInsideChatHistory(el))
      .map((el) => el.getAttribute("aria-label") || "")
      .join(" ");
    let nameMatches = 0;
    for (const name of filenames) {
      const stem = name.replace(/\.[^.]+$/, "");
      if (
        txt.includes(name) ||
        outerAriaText.includes(name) ||
        (stem.length >= 4 && (txt.includes(stem) || outerAriaText.includes(stem)))
      ) {
        nameMatches += 1;
      }
    }
    const chipSel =
      '[data-testid*="file"], [data-test-id*="file-preview"], [data-test-id*="upload-file-preview"], [data-testid*="attachment"], uploader-file-preview, uploader-file-preview-container, gem-attachment, .file-preview, button[aria-label^="close " i], button[aria-label*="Remove file" i], button[aria-label*="移除"], button[aria-label*="删除"]';
    const localChips = Array.from(outerArea.querySelectorAll(chipSel)).filter((el) => !isInsideChatHistory(el));
    let globalChips = 0;
    if (site === "gemini") {
      globalChips = Array.from(
        document.querySelectorAll(
          'uploader-file-preview, uploader-file-preview-container, gem-attachment, [data-test-id*="file-preview"], button[aria-label^="close " i], button[aria-label*="移除文件"], button[aria-label*="Remove file" i]'
        )
      ).filter((el) => !isInsideChatHistory(el) && isVisible(el)).length;
    }
    return Math.max(nameMatches, localChips.length, globalChips);
  }

  // Live Gemini upload network tracker via PerformanceObserver — never hits Chrome's
  // 250-entry performance.getEntriesByType("resource") buffer cap on long-lived tabs.
  const geminiNetCounters = { uploadStarts: 0, processOk: 0 };
  if (typeof PerformanceObserver !== "undefined") {
    try {
      const obs = new PerformanceObserver((list) => {
        for (const e of list.getEntries()) {
          const u = String((e && e.name) || "");
          if (/push\.clients6\.google\.com\/upload/i.test(u)) {
            geminiNetCounters.uploadStarts += 1;
          } else if (/BardFrontendService\/ProcessFile/i.test(u) && (!e.responseStatus || e.responseStatus === 200)) {
            geminiNetCounters.processOk += 1;
          }
        }
      });
      obs.observe({ type: "resource", buffered: false });
    } catch (_e) {}
  }

  function countGeminiUploadNet() {
    return {
      uploadStarts: geminiNetCounters.uploadStarts,
      processOk: geminiNetCounters.processOk,
    };
  }

  function hasAttachmentChips(site, filenames) {
    return countAttachmentChips(site, filenames) > 0;
  }

  function isUploadInProgress(site) {
    const composerArea = findComposerScope(site);
    const outerArea =
      site === "gemini"
        ? (findComposer(site)?.closest("input-container, .input-area-container, fieldset, chat-window-content") || composerArea)
        : composerArea;
    const sel =
      '[data-testid*="upload-progress"], uploader-file-preview mat-progress-spinner, uploader-file-preview mat-progress-bar, mat-progress-spinner, mat-progress-bar, .file-preview .animate-spin, [role="progressbar"], .upload-progress';
    if (outerArea) {
      const hits = Array.from(outerArea.querySelectorAll(sel)).filter((el) => !isInsideChatHistory(el) && isVisible(el));
      if (hits.length) return true;
    }
    if (site === "gemini") {
      const globalSpinners = Array.from(
        document.querySelectorAll(
          "uploader-file-preview mat-progress-spinner, uploader-file-preview mat-progress-bar, uploader-file-preview-container [role='progressbar']"
        )
      ).filter((el) => !isInsideChatHistory(el) && isVisible(el));
      if (globalSpinners.length) return true;
    }
    return false;
  }

  function simulateUserClick(el) {
    if (!el) return;
    try {
      const r = el.getBoundingClientRect();
      const opts = {
        bubbles: true,
        cancelable: true,
        composed: true,
        view: window,
        clientX: r.left + r.width / 2,
        clientY: r.top + r.height / 2,
      };
      el.dispatchEvent(new PointerEvent("pointerdown", opts));
      el.dispatchEvent(new MouseEvent("mousedown", opts));
      el.dispatchEvent(new PointerEvent("pointerup", opts));
      el.dispatchEvent(new MouseEvent("mouseup", opts));
    } catch (_e) {}
    el.click();
  }

  async function sendSwMessage(payload) {
    return new Promise((resolve) => {
      try {
        chrome.runtime.sendMessage(payload, (resp) => {
          if (chrome.runtime.lastError) {
            resolve({ ok: false, error: chrome.runtime.lastError.message });
          } else {
            resolve(resp || { ok: false });
          }
        });
      } catch (e) {
        resolve({ ok: false, error: String(e) });
      }
    });
  }

  let geminiRafStopTimer = null;

  async function startGeminiRafPump() {
    if (geminiRafStopTimer) {
      clearTimeout(geminiRafStopTimer);
      geminiRafStopTimer = null;
    }
    try {
      if (document.documentElement) {
        document.documentElement.setAttribute("data-aris-raf-pump", "1");
      }
    } catch (_e) {}
    return await sendSwMessage({ type: "main_world_raf_pump", mode: "start" });
  }

  async function flushGeminiRafPump() {
    try {
      window.dispatchEvent(new CustomEvent("aris-raf-flush"));
    } catch (_e) {}
    return await sendSwMessage({ type: "main_world_raf_pump", mode: "flush" });
  }

  function scheduleStopGeminiRafPump(delayMs = 2500) {
    if (geminiRafStopTimer) {
      clearTimeout(geminiRafStopTimer);
      geminiRafStopTimer = null;
    }
    geminiRafStopTimer = setTimeout(() => {
      geminiRafStopTimer = null;
      try {
        if (document.documentElement) {
          document.documentElement.removeAttribute("data-aris-raf-pump");
        }
      } catch (_e) {}
      sendSwMessage({ type: "main_world_raf_pump", mode: "stop" }).catch(() => {});
    }, Math.max(0, Number(delayMs) || 0));
  }

  const GEMINI_PROMO_DISMISS_BTN_RE =
    /^(以后再说|暂不|不了[，,]?谢谢|跳过|关闭|知道了|稍后再说|不用了|not\s+now|maybe\s+later|no\s+thanks|skip|dismiss|got\s+it|close)$/i;

  async function dismissGeminiPromoDialog() {
    // Never auto-dismiss genuine human-consent / login / captcha gates
    if (detectHumanGate("gemini")) return false;
    const panes = Array.from(
      document.querySelectorAll('.cdk-overlay-pane, [role="dialog"], mat-dialog-container')
    ).filter((el) => isVisible(el));
    let dismissed = false;
    for (const pane of panes) {
      // Skip model/upload dropdown menus (they contain menuitem/option controls, not promo dialogs)
      if (pane.querySelector('[role="menu"], [role="menuitem"], [role="menuitemradio"], [role="listbox"]')) {
        continue;
      }
      const btns = Array.from(pane.querySelectorAll('button, [role="button"]')).filter((b) => isVisible(b));
      for (const b of btns) {
        const txt = (b.innerText || b.textContent || "").replace(/\s+/g, " ").trim();
        const aria = (b.getAttribute("aria-label") || "").trim();
        if (GEMINI_PROMO_DISMISS_BTN_RE.test(txt) || GEMINI_PROMO_DISMISS_BTN_RE.test(aria)) {
          const dm = `pd_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`;
          b.setAttribute("data-aris-click-marker", dm);
          const mw = await sendSwMessage({ type: "main_world_click_marker", marker: dm });
          try { b.removeAttribute("data-aris-click-marker"); } catch (_e) {}
          if (!mw || !mw.ok) {
            simulateUserClick(b);
          }
          await flushGeminiRafPump();
          await sleep(300);
          dismissed = true;
          break;
        }
      }
    }
    return dismissed;
  }

  function findGeminiUploadTriggerButton() {
    const scope = findComposerScope("gemini") || document;
    const selectors = [
      'button[aria-label*="上传和工具"]',
      'button[aria-label*="上传文件"]',
      'button[aria-label*="添加文件"]',
      'button[aria-label*="Open upload" i]',
      'button[aria-label*="Add files" i]',
      'button[aria-label*="Upload" i]',
      'button.upload-card-button',
      '[data-test-id="upload-file-button"]',
      'uploader button',
    ];
    for (const sel of selectors) {
      for (const root of [scope, document]) {
        const el = root.querySelector(sel);
        if (el && isVisible(el)) return el;
      }
    }
    return null;
  }

  function findGeminiLocalUploadMenuItem(triggerBtn) {
    const overlayRoots = Array.from(
      document.querySelectorAll('.cdk-overlay-container, .cdk-overlay-pane, [role="menu"], .mat-mdc-menu-panel')
    ).filter((r) => isVisible(r));
    const searchRoots = [...overlayRoots, document];
    const pat = /^(上传文件|上传本地文件|从电脑上传|从设备上传|本地文件|照片和文件|添加文件|upload\s+files?|upload\s+from\s+(your\s+)?(computer|device)|add\s+files?)$/i;
    const loosePat = /(上传文件|上传本地|本地文件|从电脑上传|从设备上传|照片和文件|upload\s+files?|upload\s+from\s+(your\s+)?(computer|device))/i;
    const candSelector =
      '[xapfileselectortrigger], [data-test-id*="local-images-files-uploader"], [data-test-id*="local-file"], [data-test-id*="upload-file"], [role="menuitem"], [role="option"], [role="button"], button, .mat-mdc-menu-item, mat-list-item';

    const pickInnermost = (arr) => {
      if (!arr.length) return null;
      // Prefer innermost clickable element (e.g. inner <button xapfileselectortrigger> over outer wrapper)
      const scored = arr.map((el) => {
        const hasTrigger = el.hasAttribute("xapfileselectortrigger") ? 40 : 0;
        const tid = (el.getAttribute("data-test-id") || "").toLowerCase();
        const hasTid = tid.includes("local-images-files-uploader") || tid.includes("local-file") ? 30 : 0;
        const isBtn = el.tagName === "BUTTON" ? 10 : 0;
        const isInner = arr.some((other) => other !== el && other.contains(el)) ? 15 : 0;
        const containsOther = arr.some((other) => other !== el && el.contains(other)) ? -15 : 0;
        return { el, score: hasTrigger + hasTid + isBtn + isInner + containsOther };
      });
      scored.sort((a, b) => b.score - a.score);
      return scored[0].el;
    };

    const seenTexts = [];
    for (const root of searchRoots) {
      const items = querySelectorAllDeep(candSelector, root).filter((el) => {
        if (!isVisible(el)) return false;
        if (triggerBtn && (el === triggerBtn || triggerBtn.contains(el) || el.contains(triggerBtn))) return false;
        if (isInsideChatHistory(el)) return false;
        return true;
      });
      const tier1 = [];
      const tier2 = [];
      const tier3 = [];
      for (const el of items) {
        const txt = (el.innerText || el.textContent || "").trim().replace(/\s+/g, " ");
        const aria = (el.getAttribute("aria-label") || "").trim();
        const tid = (el.getAttribute("data-test-id") || "").toLowerCase();
        const hasXap = el.hasAttribute("xapfileselectortrigger");
        if (root !== document && seenTexts.length < 15 && (txt || aria || tid || hasXap)) {
          seenTexts.push(`${el.tagName.toLowerCase()}:${txt || aria}${tid ? `[${tid}]` : ""}${hasXap ? "{xap}" : ""}`);
        }
        if (hasXap || tid.includes("local-images-files-uploader") || tid.includes("local-file")) {
          tier1.push(el);
        } else if (pat.test(txt) || pat.test(aria)) {
          tier2.push(el);
        } else if (loosePat.test(txt) || loosePat.test(aria)) {
          tier3.push(el);
        }
      }
      const chosen = pickInnermost(tier1) || pickInnermost(tier2) || pickInnermost(tier3);
      if (chosen) {
        return { el: chosen, seenTexts };
      }
    }
    return { el: null, seenTexts };
  }

  async function tryGeminiUploadMenuAttach(attachments) {
    const filenames = attachments.map((a) => a.name);
    const totalBytes = attachments.reduce((acc, a) => acc + (Number(a.sizeBytes) || 0), 0);
    const hasNonImage = attachments.some((a) => !/^image\//i.test(a.mimeType || ""));
    const triggerBtn = findGeminiUploadTriggerButton();
    const diag = { triggerFound: Boolean(triggerBtn) };
    if (!triggerBtn) return { ok: false, method: "gemini_menu_no_trigger", debug: JSON.stringify(diag) };

    const summarizeInput = (el, idx) => ({
      idx,
      tag: el.tagName.toLowerCase(),
      name: el.getAttribute("name") || "",
      id: el.id || "",
      multiple: Boolean(el.multiple),
      dir: Boolean(el.webkitdirectory || el.hasAttribute("webkitdirectory")),
      accept: (el.getAttribute("accept") || "").slice(0, 60),
      parent: el.parentElement ? `${el.parentElement.tagName.toLowerCase()}.${String(el.parentElement.className || "").slice(0, 30)}` : "",
      tid: el.getAttribute("data-test-id") || (el.closest("[data-test-id]") ? el.closest("[data-test-id]").getAttribute("data-test-id") : "") || "",
    });

    const rankGeminiFileInputs = (inputs, trappedEl, freshSet) => {
      const seen = new Set();
      const unique = [];
      for (const el of inputs) {
        if (!el || seen.has(el)) continue;
        seen.add(el);
        unique.push(el);
      }
      const score = (el) => {
        let s = 0;
        if (trappedEl && el === trappedEl) s += 500;
        if (freshSet.has(el)) s += 100;
        if (el.webkitdirectory || el.hasAttribute("webkitdirectory")) s -= 400;
        const acc = (el.getAttribute("accept") || "").toLowerCase();
        if (hasNonImage && /^image\//.test(acc) && !acc.includes("pdf") && !acc.includes("txt")) s -= 300;
        if (acc.includes(".pdf") || acc.includes("application/pdf") || acc.includes(".txt")) s += 80;
        if (!acc) s += 40;
        if (el.multiple) s += 20;
        const ctxTid = ((el.closest("[data-test-id]") && el.closest("[data-test-id]").getAttribute("data-test-id")) || "").toLowerCase();
        if (ctxTid.includes("local") || ctxTid.includes("upload")) s += 50;
        if (ctxTid.includes("code") || ctxTid.includes("repo") || ctxTid.includes("folder")) s -= 150;
        return s;
      };
      unique.sort((a, b) => score(b) - score(a));
      return unique;
    };

    const dismissGeminiOverlay = async () => {
      const backdrop = document.querySelector(".cdk-overlay-backdrop-showing, .cdk-overlay-backdrop");
      if (backdrop && isVisible(backdrop)) {
        const bm = `bd_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`;
        backdrop.setAttribute("data-aris-click-marker", bm);
        const res = await sendSwMessage({ type: "main_world_click_marker", marker: bm });
        try { backdrop.removeAttribute("data-aris-click-marker"); } catch (_e) {}
        if (!res || !res.ok) {
          simulateUserClick(backdrop);
        }
        document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", code: "Escape", bubbles: true }));
        await sleep(250);
      }
    };

    const assignAndDispatchOnInput = async (inputEl, batchAtts, captureId) => {
      const marker = `ft_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`;
      const dt = buildDataTransfer(batchAtts);
      inputEl.setAttribute("data-aris-file-target", marker);
      try {
        inputEl.files = dt.files;
        const assignedCount = inputEl.files ? inputEl.files.length : 0;
        // Fire strictly ONCE in MAIN world (Angular Zone.js); fallback to ISOLATED only if MAIN failed.
        // Never fire both — firing change twice causes Gemini to upload every file twice!
        const mwRes = await sendSwMessage({ type: "main_world_fire_file_change", marker });
        if (!mwRes || !mwRes.ok) {
          inputEl.dispatchEvent(new Event("change", { bubbles: true, composed: true }));
        }
        return { assignedCount, mwRes };
      } finally {
        try { inputEl.removeAttribute("data-aris-file-target"); } catch (_e) {}
        if (captureId && inputEl.getAttribute("data-aris-captured-file-input") === captureId) {
          try { inputEl.removeAttribute("data-aris-captured-file-input"); } catch (_e) {}
        }
      }
    };

    const netBeforeAll = countGeminiUploadNet();

    const waitChipOrUpload = async (timeoutMs, netBefore) => {
      const deadline = Date.now() + timeoutMs;
      while (Date.now() < deadline) {
        await flushGeminiRafPump();
        const netNow = countGeminiUploadNet();
        if (
          hasAttachmentChips("gemini", filenames) ||
          isUploadInProgress("gemini") ||
          netNow.uploadStarts > netBefore.uploadStarts ||
          netNow.processOk > netBefore.processOk
        ) {
          return true;
        }
        await sleep(250);
      }
      await flushGeminiRafPump();
      const netEnd = countGeminiUploadNet();
      return (
        hasAttachmentChips("gemini", filenames) ||
        isUploadInProgress("gemini") ||
        netEnd.uploadStarts > netBefore.uploadStarts ||
        netEnd.processOk > netBefore.processOk
      );
    };

    const waitGeminiProcessFiles = async (targetProcessOk, budgetMs) => {
      const deadline = Date.now() + budgetMs;
      const startTs = Date.now();
      while (Date.now() < deadline) {
        await flushGeminiRafPump();
        const cur = countGeminiUploadNet();
        if (cur.processOk >= targetProcessOk) {
          return true;
        }
        // If chips are visible and zero uploadStarts happened after 6s, don't stall forever
        if (
          Date.now() - startTs > 6000 &&
          cur.uploadStarts === netBeforeAll.uploadStarts &&
          hasAttachmentChips("gemini", filenames) &&
          !isUploadInProgress("gemini")
        ) {
          return true;
        }
        await sleep(300);
      }
      return countGeminiUploadNet().processOk >= targetProcessOk;
    };

    const attachBatchOnce = async (batchAtts) => {
      await dismissGeminiPromoDialog();
      const captureId = `cap_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
      const beforeInputs = new Set(querySelectorAllDeep('input[type="file"]'));
      const armRes = await sendSwMessage({ type: "arm_file_input_trap", captureId });
      diag.armOk = Boolean(armRes && armRes.ok);
      if (armRes && armRes.error) diag.armErr = armRes.error;
      try {
        // Click upload trigger in MAIN world (Zone.js-safe) with fallback to ISOLATED click
        const trigMarker = `tr_${captureId}`;
        triggerBtn.setAttribute("data-aris-click-marker", trigMarker);
        const trigMw = await sendSwMessage({ type: "main_world_click_marker", marker: trigMarker });
        try { triggerBtn.removeAttribute("data-aris-click-marker"); } catch (_e) {}
        if (!trigMw || !trigMw.ok) {
          simulateUserClick(triggerBtn);
        }
        await sleep(500);

        const afterOpenInputs = querySelectorAllDeep('input[type="file"]').filter((el) => !beforeInputs.has(el));
        diag.afterOpenInputsCount = afterOpenInputs.length;

        let captured = querySelectorAllDeep(`input[data-aris-captured-file-input="${captureId}"]`)[0] || null;
        if (captured) {
          diag.captureStage = "after_open_trap";
        }

        if (!captured) {
          let menuItem = null;
          let lastSeen = [];
          for (let i = 0; i < 10; i++) {
            const found = findGeminiLocalUploadMenuItem(triggerBtn);
            lastSeen = found.seenTexts;
            if (found.el) {
              menuItem = found.el;
              break;
            }
            await sleep(200);
          }
          diag.menuFound = Boolean(menuItem);
          diag.menuOverlayItems = lastSeen.slice(0, 10);
          if (menuItem) {
            diag.menuText = (menuItem.innerText || menuItem.getAttribute("aria-label") || "").trim().slice(0, 40);
            diag.menuTag = menuItem.tagName.toLowerCase();
            // Click menu item from MAIN world so Angular/xapfileselectortrigger runs natively inside Zone.js
            const itemMarker = `mi_${captureId}`;
            menuItem.setAttribute("data-aris-click-marker", itemMarker);
            const itemMw = await sendSwMessage({ type: "main_world_click_marker", marker: itemMarker });
            try { menuItem.removeAttribute("data-aris-click-marker"); } catch (_e) {}
            diag.menuMwClick = itemMw || null;
            if (!itemMw || !itemMw.ok) {
              simulateUserClick(menuItem);
            }
            for (let i = 0; i < 15; i++) {
              await sleep(200);
              captured = querySelectorAllDeep(`input[data-aris-captured-file-input="${captureId}"]`)[0] || null;
              if (captured) {
                diag.captureStage = "after_menu_trap";
                break;
              }
            }
          }
        }

        const allInputsNow = querySelectorAllDeep('input[type="file"]');
        const freshSet = new Set(allInputsNow.filter((el) => !beforeInputs.has(el)));
        for (const el of afterOpenInputs) freshSet.add(el);
        const candidates = rankGeminiFileInputs(
          [captured, ...Array.from(freshSet), ...allInputsNow].filter(Boolean),
          captured,
          freshSet
        );
        diag.candidateInputs = candidates.slice(0, 6).map((el, i) => summarizeInput(el, i));

        if (!candidates.length) {
          diag.totalFileInputsNow = 0;
          document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", code: "Escape", bubbles: true }));
          return { ok: false, inputMultiple: true, chipConfirmed: false };
        }

        diag.triedInputs = [];
        for (let ci = 0; ci < candidates.length; ci++) {
          const inp = candidates[ci];
          // Skip directory-only inputs
          if (inp.webkitdirectory || inp.hasAttribute("webkitdirectory")) continue;
          const canMulti = Boolean(inp.multiple) || batchAtts.length === 1;
          const toSend = canMulti ? batchAtts : [batchAtts[0]];
          const stageName = captured && inp === captured ? (diag.captureStage || "trap") : `candidate_${ci}`;
          const netBeforeTry = countGeminiUploadNet();
          const { assignedCount, mwRes } = await assignAndDispatchOnInput(inp, toSend, captureId);
          diag.triedInputs.push({
            ci,
            stage: stageName,
            assignedCount,
            mwOk: Boolean(mwRes && mwRes.ok),
            mwFiles: mwRes ? mwRes.filesCount : null,
            accept: (inp.getAttribute("accept") || "").slice(0, 40),
          });
          if (assignedCount <= 0) continue;

          // Wait up to 5s (10s for trap-captured input) for chip, spinner, OR real Google upload HTTP request
          const appeared = await waitChipOrUpload(captured && inp === captured ? 10000 : 5000, netBeforeTry);
          if (appeared) {
            diag.matchedInputIdx = ci;
            diag.captureStage = stageName;
            // Cleanly dismiss leftover menu backdrop ONLY after chip/upload started
            await dismissGeminiOverlay();
            if (inp.getAttribute("data-aris-temp-attached") === captureId) {
              const refEl = inp;
              setTimeout(() => {
                try { if (refEl.parentNode) refEl.parentNode.removeChild(refEl); } catch (_e) {}
              }, 8000);
            }
            return { ok: true, inputMultiple: canMulti, sentCount: toSend.length, chipConfirmed: true };
          }
        }

        // Cleanly dismiss overlay before returning failure so fallback paste/drop sees a clean composer
        await dismissGeminiOverlay();
        return { ok: false, inputMultiple: true, chipConfirmed: false };
      } finally {
        await sendSwMessage({ type: "disarm_file_input_trap", captureId });
      }
    };

    const first = await attachBatchOnce(attachments);
    if (!first.ok) {
      diag.chipsAfterWait = countAttachmentChips("gemini", filenames);
      const toastEl = document.querySelector('[role="alert"], [role="status"], .mat-mdc-snack-bar-label, simple-snack-bar');
      if (toastEl && (toastEl.innerText || "").trim()) {
        diag.toast = (toastEl.innerText || "").trim().slice(0, 120);
      }
      return { ok: false, method: "gemini_menu_no_chip", debug: JSON.stringify(diag) };
    }

    // If the input did not have `multiple`, upload remaining files sequentially
    if (!first.inputMultiple && attachments.length > 1) {
      for (let i = 1; i < attachments.length; i++) {
        await sleep(500);
        const nxt = await attachBatchOnce([attachments[i]]);
        if (!nxt.ok) {
          return { ok: false, method: `gemini_menu_file_${i}_failed`, debug: JSON.stringify(diag) };
        }
      }
    }

    // Wait for Google ProcessFile 200 OK for all uploaded files + spinners to clear
    const netBudgetMs = Math.max(45000, Math.min(300000, 45000 + Math.ceil((Number(totalBytes) || 0) / (512 * 1024)) * 1000));
    await waitGeminiProcessFiles(netBeforeAll.processOk + attachments.length, netBudgetMs);
    await waitUploadFinish("gemini", totalBytes, attachments.length);
    const netAfterAll = countGeminiUploadNet();
    const processedDelta = netAfterAll.processOk - netBeforeAll.processOk;
    if (hasAttachmentChips("gemini", filenames) || processedDelta >= attachments.length) {
      // Brief settle so Angular updates send-button state after final ProcessFile 200
      await sleep(500);
      return { ok: true, method: "gemini_menu_file_input" };
    }
    diag.chipsAfterWait = countAttachmentChips("gemini", filenames);
    diag.processedDelta = processedDelta;
    const toastEl = document.querySelector('[role="alert"], [role="status"], .mat-mdc-snack-bar-label, simple-snack-bar');
    if (toastEl && (toastEl.innerText || "").trim()) {
      diag.toast = (toastEl.innerText || "").trim().slice(0, 120);
    }
    return { ok: false, method: "gemini_menu_no_chip", debug: JSON.stringify(diag) };
  }

  async function tryAttachFiles(site, attachments) {
    if (!attachments || !attachments.length) {
      return { ok: true, method: "none" };
    }
    const filenames = attachments.map((a) => a.name);
    const totalBytes = attachments.reduce((acc, a) => acc + (Number(a.sizeBytes) || 0), 0);

    // Strategy 1: direct <input type="file"> (including Shadow DOM)
    // Prefer the general-purpose file input (e.g. aria-label="附加文件", accept=null)
    // located nearest to the VISIBLE composer (ChatGPT mounts a hidden duplicate composer too!).
    const composer = findComposer(site);
    const composerContainer = findComposerScope(site);

    const fileInputs = querySelectorAllDeep('input[type="file"]');
    const scoreFileInput = (inp) => {
      let score = 0;
      const inVisibleComposer = composerContainer && composerContainer.contains(inp);
      if (inVisibleComposer) score -= 100;
      else if (inp.closest("form, input-area-v2, input-container, .input-area-container")) score -= 20;
      const accept = (inp.getAttribute("accept") || "").toLowerCase();
      const label = (inp.getAttribute("aria-label") || "").toLowerCase();
      if (!accept) score -= 40;
      if (/附加文件|attach|upload|file/.test(label)) score -= 30;
      if (/^image\//.test(accept) || /拍照|照片|视频|photo|camera|video/.test(label)) score += 200;
      return score;
    };
    fileInputs.sort((a, b) => scoreFileInput(a) - scoreFileInput(b));

    for (const input of fileInputs) {
      // Never dump a .md/.pdf file into a directory-only or image-only camera/photo input
      if (input.webkitdirectory || input.hasAttribute("webkitdirectory")) {
        continue;
      }
      const acc = (input.getAttribute("accept") || "").toLowerCase();
      if (/^image\//.test(acc) && attachments.some((a) => !/^image\//i.test(a.mimeType || ""))) {
        continue;
      }
      try {
        const gemNetBefore = site === "gemini" ? countGeminiUploadNet() : null;
        const dt = buildDataTransfer(attachments);
        input.files = dt.files;
        if (site === "gemini") {
          const s1Marker = `s1_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`;
          input.setAttribute("data-aris-file-target", s1Marker);
          let mwOk = false;
          try {
            const mwRes = await sendSwMessage({ type: "main_world_fire_file_change", marker: s1Marker });
            mwOk = Boolean(mwRes && mwRes.ok);
          } finally {
            try { input.removeAttribute("data-aris-file-target"); } catch (_e) {}
          }
          if (!mwOk) {
            input.dispatchEvent(new Event("change", { bubbles: true, composed: true }));
          }
        } else {
          input.dispatchEvent(new Event("input", { bubbles: true }));
          input.dispatchEvent(new Event("change", { bubbles: true }));
        }
        for (let i = 0; i < 16; i++) {
          await sleep(250);
          const gemNetNow = gemNetBefore ? countGeminiUploadNet() : null;
          const gemNetHit = Boolean(
            gemNetNow &&
              (gemNetNow.uploadStarts > gemNetBefore.uploadStarts || gemNetNow.processOk > gemNetBefore.processOk)
          );
          if (hasAttachmentChips(site, filenames) || isUploadInProgress(site) || gemNetHit) {
            if (site === "gemini" && gemNetBefore) {
              const netBudgetMs = Math.max(45000, Math.min(300000, 45000 + Math.ceil((Number(totalBytes) || 0) / (512 * 1024)) * 1000));
              const dl = Date.now() + netBudgetMs;
              while (Date.now() < dl) {
                if (countGeminiUploadNet().processOk >= gemNetBefore.processOk + attachments.length) break;
                if (hasAttachmentChips(site, filenames) && !isUploadInProgress(site) && countGeminiUploadNet().uploadStarts === gemNetBefore.uploadStarts && Date.now() > dl - netBudgetMs + 6000) break;
                await sleep(300);
              }
            }
            await waitUploadFinish(site, totalBytes, attachments.length);
            const gemProcessDone = Boolean(
              gemNetBefore && countGeminiUploadNet().processOk >= gemNetBefore.processOk + attachments.length
            );
            if (hasAttachmentChips(site, filenames) || gemProcessDone) {
              if (site === "gemini") await sleep(400);
              return { ok: true, method: "file_input" };
            }
            break;
          }
        }
      } catch (_e) {
        // try next input
      }
    }

    // Strategy 2 on Gemini: open "上传和工具 → 上传文件" with MAIN-world click trap (zero OS picker, supports >30MB PDFs!)
    let geminiDiag = "";
    if (site === "gemini") {
      try {
        const gemRes = await tryGeminiUploadMenuAttach(attachments);
        if (gemRes.ok) {
          return gemRes;
        }
        geminiDiag = ` [${gemRes.method}: ${gemRes.debug || ""}]`;
      } catch (e) {
        geminiDiag = ` [gemini_exc: ${String(e)}]`;
      }
    }

    // Strategy 3 on Gemini: synthetic ClipboardEvent('paste')
    if (site === "gemini" && composer) {
      try {
        const dt = buildDataTransfer(attachments);
        const pasteEv = new ClipboardEvent("paste", {
          bubbles: true,
          cancelable: true,
          clipboardData: dt,
        });
        composer.dispatchEvent(pasteEv);
        for (let i = 0; i < 12; i++) {
          await sleep(250);
          if (hasAttachmentChips(site, filenames)) {
            await waitUploadFinish(site, totalBytes, attachments.length);
            return { ok: true, method: "synthetic_paste" };
          }
        }
      } catch (_e) {
        // fall through to drag_drop
      }
    }

    // Strategy 4: synthetic DragEvent drop on composer / dropzone (zero file-picker popup)
    const dropTargets = [
      composer && composer.closest("form"),
      composer && composer.closest("input-area-v2, input-container, .input-area-container, [xapfileselectortrigger], uploader"),
      composer,
      document.querySelector("chat-window, bard-sidenav-content, main"),
      document.body,
    ].filter(Boolean);

    for (const target of dropTargets) {
      try {
        const dt = buildDataTransfer(attachments);
        target.dispatchEvent(new DragEvent("dragenter", { bubbles: true, cancelable: true, dataTransfer: dt }));
        target.dispatchEvent(new DragEvent("dragover", { bubbles: true, cancelable: true, dataTransfer: dt }));
        target.dispatchEvent(new DragEvent("drop", { bubbles: true, cancelable: true, dataTransfer: dt }));
        for (let i = 0; i < 12; i++) {
          await sleep(250);
          if (hasAttachmentChips(site, filenames)) {
            await waitUploadFinish(site, totalBytes, attachments.length);
            return { ok: true, method: "drag_drop" };
          }
        }
      } catch (_e) {
        // try next target
      }
    }

    // Strategy 5: synthetic ClipboardEvent('paste') on composer (does NOT touch OS clipboard)
    if (composer && site !== "gemini") {
      try {
        const dt = buildDataTransfer(attachments);
        const pasteEv = new ClipboardEvent("paste", {
          bubbles: true,
          cancelable: true,
          clipboardData: dt,
        });
        composer.dispatchEvent(pasteEv);
        for (let i = 0; i < 10; i++) {
          await sleep(250);
          if (hasAttachmentChips(site, filenames)) {
            await waitUploadFinish(site, totalBytes, attachments.length);
            return { ok: true, method: "synthetic_paste" };
          }
        }
      } catch (_e) {
        // fall through
      }
    }

    return { ok: false, method: "none", debug: geminiDiag };
  }

  async function waitUploadFinish(site, totalBytes = 0, _expectedCount = 1) {
    // Allow generous upload window for large (>30MB / multi-PDF) uploads: 45s base up to 5 min
    const budgetMs = Math.max(45000, Math.min(300000, 45000 + Math.ceil((Number(totalBytes) || 0) / (512 * 1024)) * 1000));
    const deadline = Date.now() + budgetMs;
    // Brief initial grace period so Angular/React mounts progress spinners
    await sleep(600);
    let clearStreak = 0;
    while (Date.now() < deadline) {
      if (!isUploadInProgress(site)) {
        clearStreak += 1;
        if (clearStreak >= 3) return;
        await sleep(450);
      } else {
        clearStreak = 0;
        await sleep(500);
      }
    }
  }

  // ─── Prompt Insertion (Zero-Focus, Zero-Clipboard) ────────────────────────

  function setComposerText(site, composer, text) {
    if (!composer) throw new Error("Composer input element not found");
    const tag = (composer.tagName || "").toUpperCase();

    if (tag === "TEXTAREA" || tag === "INPUT") {
      const proto = tag === "TEXTAREA" ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
      if (setter) {
        setter.call(composer, text);
      } else {
        composer.value = text;
      }
      composer.dispatchEvent(new Event("input", { bubbles: true }));
      composer.dispatchEvent(new Event("change", { bubbles: true }));
      return;
    }

    // ContentEditable (ProseMirror on ChatGPT, Quill on Gemini)
    // Build clean <p> nodes without touching window focus or clipboard
    while (composer.firstChild) {
      composer.removeChild(composer.firstChild);
    }
    const lines = (text || "").replace(/\r\n/g, "\n").split("\n");
    for (const line of lines) {
      const p = document.createElement("p");
      if (line.length === 0) {
        p.appendChild(document.createElement("br"));
      } else {
        p.textContent = line;
      }
      composer.appendChild(p);
    }
    // Notify React / ProseMirror / Angular Quill reactive forms
    try {
      composer.dispatchEvent(
        new InputEvent("input", {
          bubbles: true,
          cancelable: true,
          inputType: "insertText",
          data: text.slice(0, 64),
        })
      );
    } catch (_e) {
      composer.dispatchEvent(new Event("input", { bubbles: true }));
    }
    composer.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function isButtonEnabled(btn) {
    if (!btn) return false;
    if (btn.disabled) return false;
    if (btn.getAttribute("aria-disabled") === "true") return false;
    if (btn.classList && (btn.classList.contains("disabled") || btn.classList.contains("mat-mdc-button-disabled"))) {
      return false;
    }
    try {
      if (getComputedStyle(btn).pointerEvents === "none") return false;
    } catch (_e) {}
    return true;
  }

  async function syncComposerMainWorld(composer, pressEnter = false, nudgeExecCommand = false, ctrlEnter = false) {
    if (!composer) return { ok: false };
    const marker = `cs_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`;
    composer.setAttribute("data-aris-composer-target", marker);
    try {
      return await sendSwMessage({
        type: "main_world_composer_sync",
        marker,
        pressEnter,
        nudgeExecCommand,
        ctrlEnter,
      });
    } finally {
      try { composer.removeAttribute("data-aris-composer-target"); } catch (_e) {}
    }
  }

  let lastSendDiag = "";

  async function clickSend(site, composer, hasAttachments = false, attachmentNames = [], canSend = () => true) {
    lastSendDiag = "";
    const beforeUrl = location.href;
    const beforeTurns = findAssistantTurnContainers(site).length;
    const beforeUserCount = site === "gemini" ? document.querySelectorAll("user-query").length : 0;

    const didSubmissionStart = () => {
      if (isGenerating(site).active) return true;
      if (location.href !== beforeUrl) return true;
      if (findAssistantTurnContainers(site).length > beforeTurns) return true;
      if (site === "gemini" && document.querySelectorAll("user-query").length > beforeUserCount) return true;
      const curText = composer ? (composer.innerText || composer.value || "").trim() : "";
      const curChips = attachmentNames.length ? countAttachmentChips(site, attachmentNames) : 0;
      if (curText.length === 0 && curChips === 0) return true;
      return false;
    };

    const waitSubmissionStart = async (waitMs) => {
      const dl = Date.now() + waitMs;
      while (Date.now() < dl) {
        if (site === "gemini") {
          await flushGeminiRafPump();
        }
        if (didSubmissionStart()) return true;
        await sleep(250);
      }
      if (site === "gemini") {
        await flushGeminiRafPump();
      }
      return didSubmissionStart();
    };

    const clickSendBtnOnce = async (btn, attemptIdx = 0) => {
      if (site === "gemini") {
        // First dismiss any promotional upsell modal (e.g. "解锁更多模型 -> 以后再说")
        await dismissGeminiPromoDialog();
        // Then dismiss any stray CDK menu overlay backdrop before clicking Send
        const bd = document.querySelector(".cdk-overlay-backdrop-showing, .cdk-overlay-backdrop");
        if (bd && isVisible(bd)) {
          const bm = `sbd_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`;
          bd.setAttribute("data-aris-click-marker", bm);
          await sendSwMessage({ type: "main_world_click_marker", marker: bm });
          try { bd.removeAttribute("data-aris-click-marker"); } catch (_e) {}
          await flushGeminiRafPump();
          await sleep(250);
        }
        let targetEl = btn;
        if (attemptIdx === 1) {
          targetEl = btn.closest("gem-icon-button") || btn;
        } else if (attemptIdx === 2) {
          targetEl = btn.querySelector("mat-icon, gem-icon") || btn;
        }
        const sm = `snd_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`;
        targetEl.setAttribute("data-aris-click-marker", sm);
        const mwRes = await sendSwMessage({ type: "main_world_click_marker", marker: sm });
        try { targetEl.removeAttribute("data-aris-click-marker"); } catch (_e) {}
        if (!mwRes || !mwRes.ok) {
          simulateUserClick(targetEl);
        }
        await flushGeminiRafPump();
      } else {
        btn.click();
      }
    };

    // Wait up to 8s (or 30s when large attachments were just uploaded) for send button to enable
    const maxLoops = hasAttachments ? 120 : 32;
    const maxAttempts = site === "gemini" ? 4 : 1;
    let lastRafStatus = null;
    for (let attempt = 0; attempt < maxAttempts; attempt++) {
      if (site === "gemini") {
        await dismissGeminiPromoDialog();
        lastRafStatus = await flushGeminiRafPump();
        if (attempt === 1 && composer) {
          // Nudge Quill/Angular FormControl via native MAIN-world execCommand before 2nd click
          await syncComposerMainWorld(composer, false, true, false);
          await sleep(250);
        }
      }
      let clickedBtn = false;
      for (let i = 0; i < maxLoops; i++) {
        if (site === "gemini" && i % 4 === 0) {
          await flushGeminiRafPump();
        }
        const btn = findSendButton(site);
        if (btn && isButtonEnabled(btn) && !isUploadInProgress(site)) {
          if (!canSend()) return false;
          await clickSendBtnOnce(btn, attempt);
          clickedBtn = true;
          break;
        }
        await sleep(250);
      }
      if (site !== "gemini") {
        if (clickedBtn) return true;
        break;
      }
      if (clickedBtn) {
        // Verify Gemini actually started submitting; if not, re-sync Quill in MAIN world and retry!
        if (await waitSubmissionStart(3500)) {
          return true;
        }
        if (composer) {
          await syncComposerMainWorld(composer, attempt >= maxAttempts - 2, attempt >= 1, attempt >= maxAttempts - 1);
          if (await waitSubmissionStart(2000)) {
            return true;
          }
        }
        await sleep(600);
      }
    }
    // Fallback: Enter & Ctrl+Enter key events directly on composer (does not steal OS focus)
    if (composer) {
      if (!canSend()) return false;
      if (site === "gemini") {
        await syncComposerMainWorld(composer, true, true, false);
        if (await waitSubmissionStart(2500)) return true;
        await syncComposerMainWorld(composer, true, false, true);
        if (await waitSubmissionStart(2000)) return true;
      }
      composer.dispatchEvent(
        new KeyboardEvent("keydown", {
          key: "Enter",
          code: "Enter",
          keyCode: 13,
          which: 13,
          bubbles: true,
          cancelable: true,
        })
      );
      const ok = site !== "gemini" ? true : await waitSubmissionStart(2000);
      if (ok) return true;
    }
    if (site === "gemini") {
      const btnNow = findSendButton("gemini");
      const overlays = Array.from(document.querySelectorAll(".cdk-overlay-pane, .cdk-overlay-backdrop-showing"))
        .filter((el) => isVisible(el))
        .map((el) => (el.innerText || el.className || "").replace(/\s+/g, " ").trim().slice(0, 40))
        .slice(0, 3);
      lastSendDiag = ` [vis=${document.visibilityState} hidden=${document.hidden} focus=${document.hasFocus()} btn=${Boolean(btnNow)} enabled=${isButtonEnabled(btnNow)} uploading=${isUploadInProgress("gemini")} rafFlushed=${lastRafStatus ? lastRafStatus.flushed : "?"} overlays=${JSON.stringify(overlays)}]`;
    }
    return false;
  }

  function inlineBundlePrompt(prompt, attachments) {
    const parts = [];
    if (prompt && prompt.trim()) parts.push(prompt.trim());
    for (const att of attachments) {
      if (typeof att.textContent === "string") {
        parts.push(
          `\n\n===== BEGIN FILE: ${att.name} =====\n${att.textContent}\n===== END FILE: ${att.name} =====`
        );
      }
    }
    return parts.join("").trim();
  }

  // ─── Message Handler (called by background.js) ────────────────────────────

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    (async () => {
      const site = detectSite();
      const action = msg && msg.action;

      if (action === "ping") {
        sendResponse({ ok: true, site, url: location.href, title: document.title, astra_pro_guard: true });
        return;
      }

      if (action === "sync_binding_badge") {
        renderArisBindingBadge(msg.aliases || [], msg.bindings || []);
        sendResponse({ ok: true });
        return;
      }

      if (action === "stage_attachment_chunk") {
        const ok = stageAttachmentChunk(msg);
        sendResponse({ ok });
        return;
      }

      if (action === "clear_staged_attachments") {
        clearStagedTransfer(msg.transferId);
        sendResponse({ ok: true });
        return;
      }

      if (action === "select_model") {
        const selRes = await selectModelAndEffort(site, msg.model || null, msg.effort || null);
        sendResponse(selRes);
        return;
      }

      if (action === "dom_probe") {
        const root = findActiveMain(site);
        const collectAttrCounts = (attr) => {
          const map = {};
          for (const el of root.querySelectorAll(`[${attr}]`)) {
            const val = (el.getAttribute(attr) || "").slice(0, 80);
            const key = `${el.tagName.toLowerCase()}[${attr}="${val}"]`;
            map[key] = (map[key] || 0) + 1;
          }
          return Object.entries(map)
            .sort((a, b) => b[1] - a[1])
            .slice(0, 40);
        };
        const mdCandidates = Array.from(
          root.querySelectorAll(
            '.markdown, .prose, [class*="markdown"], [class*="prose"], article, model-response, message-content, [data-turn], [data-message-id], [data-message-author-role]'
          )
        );
        const tailSummary = mdCandidates.slice(-15).map((el) => ({
          tag: el.tagName.toLowerCase(),
          cls: (typeof el.className === "string" ? el.className : "").slice(0, 100),
          testid: el.getAttribute("data-testid"),
          roleAttr: el.getAttribute("data-message-author-role") || el.getAttribute("data-turn") || el.getAttribute("role"),
          textLen: (el.innerText || "").trim().length,
          hasCopyBtn: Boolean(el.querySelector('button[aria-label*="Copy" i], button[aria-label*="复制"], button[data-testid*="copy" i]')),
        }));
        const editors = Array.from(
          document.querySelectorAll('[contenteditable="true"], textarea, input[type="file"]')
        ).map((el) => ({
          tag: el.tagName.toLowerCase(),
          id: el.id || null,
          type: el.getAttribute("type"),
          accept: el.getAttribute("accept"),
          role: el.getAttribute("role"),
          ariaLabel: el.getAttribute("aria-label"),
          cls: (typeof el.className === "string" ? el.className : "").slice(0, 80),
          visible: isVisible(el),
        }));
        const buttons = Array.from(document.querySelectorAll("button"))
          .filter((b) => isVisible(b) && !(b.closest && b.closest('[data-aris-overlay="1"]')))
          .slice(-40)
          .map((b) => ({
            testid: b.getAttribute("data-testid"),
            ariaLabel: b.getAttribute("aria-label"),
            disabled: Boolean(b.disabled || b.getAttribute("aria-disabled") === "true"),
            text: (b.innerText || "").trim().slice(0, 30),
          }));
        const shadowHosts = Array.from(root.querySelectorAll("*"))
          .filter((el) => Boolean(el.shadowRoot))
          .slice(0, 15)
          .map((el) => el.tagName.toLowerCase());
        const detectedTurns = findAssistantTurnContainers(site);
        const composerEl = findComposer(site);
        const lastTurn = detectedTurns.slice(-1)[0] || null;
        const turnTree = lastTurn
          ? {
              tag: lastTurn.tagName.toLowerCase(),
              cls: String(lastTurn.className || "").slice(0, 120),
              textLen: (lastTurn.innerText || "").trim().length,
              children: Array.from(lastTurn.children).map((ch, idx) => ({
                idx,
                tag: ch.tagName.toLowerCase(),
                cls: String(ch.className || "").slice(0, 120),
                attrs: Array.from(ch.attributes || [])
                  .filter((a) => /^(data-|role|aria-|dir|id)/.test(a.name))
                  .map((a) => `${a.name}=${a.value.slice(0, 40)}`),
                childCount: ch.children.length,
                textLen: (ch.innerText || "").trim().length,
                hasTable: Boolean(ch.querySelector("table")),
                hasCode: Boolean(ch.querySelector("pre, .cm-editor")),
                hasReadAloud: Boolean(ch.querySelector('button[aria-label="朗读"], button[aria-label="Read aloud"]')),
                hasEditBtn: Boolean(ch.querySelector('button[aria-label*="编辑"], button[aria-label*="Edit" i]')),
                head: (ch.innerText || "").replace(/\s+/g, " ").trim().slice(0, 45),
              })),
            }
          : null;
        const limitReason = detectThreadLengthLimit(site);
        const genDiag = isGenerating(site);
        const sendBtnEl = findSendButton(site);
        let sendBtnInfo = null;
        if (sendBtnEl) {
          const r = sendBtnEl.getBoundingClientRect();
          const cx = r.left + r.width / 2;
          const cy = r.top + r.height / 2;
          const stack = (document.elementsFromPoint ? document.elementsFromPoint(cx, cy) : [])
            .slice(0, 5)
            .map((e) => `${e.tagName.toLowerCase()}.${String(e.className || "").slice(0, 40)}`);
          sendBtnInfo = {
            tag: sendBtnEl.tagName.toLowerCase(),
            cls: String(sendBtnEl.className || "").slice(0, 120),
            ariaLabel: sendBtnEl.getAttribute("aria-label"),
            disabled: Boolean(sendBtnEl.disabled),
            ariaDisabled: sendBtnEl.getAttribute("aria-disabled"),
            enabledCheck: isButtonEnabled(sendBtnEl),
            pointerEvents: getComputedStyle(sendBtnEl).pointerEvents,
            rect: { x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height) },
            topAtCenter: stack,
            wrapperHtml: ((sendBtnEl.closest("gem-icon-button") || sendBtnEl).outerHTML || "").slice(0, 900),
          };
        }
        const genSelectors = [
          'button[data-testid="stop-button"]',
          "button.stop-button",
          'mat-icon[fonticon="stop"]',
          ".result-streaming",
          "[data-is-streaming='true']",
          "model-response .avatar_spinner_animation",
          "model-response mat-progress-bar",
          "model-response [aria-busy='true']",
        ];
        const genMatched = [];
        for (const sel of genSelectors) {
          for (const el of document.querySelectorAll(sel)) {
            if (isVisible(el)) {
              const st = getComputedStyle(el);
              genMatched.push({
                sel,
                tag: el.tagName.toLowerCase(),
                cls: String(el.className || "").slice(0, 100),
                ariaLabel: el.getAttribute("aria-label"),
                ariaBusy: el.getAttribute("aria-busy"),
                opacity: st.opacity,
                anim: st.animationName,
              });
              break;
            }
          }
        }
        const filePreviews = Array.from(
          document.querySelectorAll('uploader-file-preview, uploader-file-preview-container, [data-test-id*="file-preview"]')
        ).slice(0, 6).map((el) => {
          const descIds = Array.from(el.querySelectorAll("[aria-describedby]"))
            .map((n) => n.getAttribute("aria-describedby"))
            .filter(Boolean);
          const descTexts = descIds
            .map((id) => {
              const d = document.getElementById(id);
              return d ? (d.innerText || d.textContent || "").trim() : "";
            })
            .filter(Boolean);
          return {
            tag: el.tagName.toLowerCase(),
            cls: String(el.className || "").slice(0, 100),
            text: (el.innerText || "").replace(/\s+/g, " ").trim().slice(0, 120),
            visible: isVisible(el),
            descTexts,
            html: (el.outerHTML || "").slice(0, 1000),
          };
        });
        const recentNet = (performance && performance.getEntriesByType
          ? performance.getEntriesByType("resource")
          : []
        )
          .filter((e) => /upload|StreamGenerate|BardFrontendService|content-push|batchexecute/i.test(e.name || ""))
          .slice(-15)
          .map((e) => ({
            url: String(e.name || "").slice(0, 160),
            status: e.responseStatus,
            durMs: Math.round(e.duration || 0),
            tSec: Math.round((e.startTime || 0) / 100) / 10,
          }));
        const cdkOverlays = Array.from(
          document.querySelectorAll(".cdk-overlay-pane, .cdk-overlay-backdrop, .cdk-overlay-backdrop-showing")
        ).filter((el) => isVisible(el)).slice(0, 6).map((el) => ({
          cls: String(el.className || "").slice(0, 100),
          text: (el.innerText || "").replace(/\s+/g, " ").trim().slice(0, 80),
        }));
        const toasts = Array.from(
          document.querySelectorAll('[role="alert"], [role="status"], .mat-mdc-snack-bar-label, simple-snack-bar')
        ).map((el) => (el.innerText || "").trim()).filter(Boolean).slice(0, 5);
        sendResponse({
          ok: true,
          site,
          url: location.href,
          title: document.title,
          modelLabel: detectModelLabel(site),
          threadLimitReached: Boolean(limitReason),
          threadLimitReason: limitReason,
          suggestedNewThreadUrl: deriveNewChatUrl(site, location.href),
          detectedAssistantTurns: detectedTurns.length,
          composerFound: Boolean(composerEl),
          composerClass: composerEl ? String(composerEl.className || "").slice(0, 60) : null,
          composerText: composerEl ? (composerEl.innerText || composerEl.value || "").slice(0, 120) : null,
          composerDebug: {
            visibilityState: document.visibilityState,
            hidden: Boolean(document.hidden),
            hasFocus: document.hasFocus(),
            rafPumpAttr: document.documentElement ? document.documentElement.getAttribute("data-aris-raf-pump") : null,
            generating: genDiag,
            genMatched,
            uploadInProgress: isUploadInProgress(site),
            sendBtn: sendBtnInfo,
            filePreviews,
            recentNet,
            cdkOverlays,
            toasts,
          },
          turnTree,
          mainTag: root.tagName.toLowerCase(),
          dataTestIds: collectAttrCounts("data-testid"),
          dataTurnAttrs: collectAttrCounts("data-turn"),
          authorRoles: collectAttrCounts("data-message-author-role"),
          mdCandidateCount: mdCandidates.length,
          tailSummary,
          editors,
          buttons,
          shadowHosts,
        });
        return;
      }

      if (action === "check_state") {
        const limitReason = detectThreadLengthLimit(site);
        const gate = limitReason ? null : detectHumanGate(site);
        const composer = findComposer(site);
        const gen = isGenerating(site);
        const turns = findAssistantTurnContainers(site);
        const lastTurn = turns.length ? turns[turns.length - 1] : null;
        const lastChars = lastTurn ? (lastTurn.innerText || "").trim().length : 0;
        sendResponse({
          ok: true,
          site,
          url: location.href,
          title: document.title,
          model_label: detectModelLabel(site),
          waiting_human: gate,
          thread_limit_reached: Boolean(limitReason),
          thread_limit_reason: limitReason,
          suggested_new_thread_url: deriveNewChatUrl(site, location.href),
          composer_ready: Boolean(composer) && !limitReason,
          generating: gen.active,
          generating_detail: gen.detail,
          assistant_count: turns.length,
          last_chars: lastChars,
        });
        return;
      }

      if (action === "silent_fetch_url") {
        const url = msg && msg.url;
        if (!url) {
          sendResponse({ ok: false, error: "missing url" });
          return;
        }
        try {
          const creds = msg.credentials === "omit" ? "omit" : "include";
          const resp = await fetch(url, { credentials: creds });
          if (!resp.ok) {
            sendResponse({ ok: false, error: `HTTP ${resp.status}` });
            return;
          }
          const buf = await resp.arrayBuffer();
          const bytes = new Uint8Array(buf);
          let binary = "";
          const chunk = 0x8000;
          for (let i = 0; i < bytes.length; i += chunk) {
            binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
          }
          sendResponse({
            ok: true,
            contentBase64: btoa(binary),
            sizeBytes: bytes.length,
            mime: resp.headers.get("content-type") || "",
            contentDisposition: resp.headers.get("content-disposition") || "",
          });
        } catch (err) {
          sendResponse({ ok: false, error: String(err) });
        }
        return;
      }

      if (action === "trigger_downloads") {
        const gate = detectHumanGate(site);
        if (gate) {
          sendResponse({ ok: false, waiting_human: gate, site, url: location.href });
          return;
        }
        const turns = findAssistantTurnContainers(site);
        if (!turns.length) {
          sendResponse({
            ok: true,
            clickedCount: 0,
            clickedHints: [],
            directUrls: [],
            sandboxLinks: [],
            toastErrors: [],
            hints: [],
            site,
          });
          return;
        }
        const lastTurn = turns[turns.length - 1];
        const maxFiles = Math.min(Number(msg.max_files) || 25, 40);

        const normFilename = (raw) => {
          let s = String(raw || "").trim();
          s = s.replace(/^打开\s+/, "").replace(/\s+的预览$/, "");
          s = s.replace(/^preview\s+/i, "").replace(/^download\s+/i, "");
          s = s.split(/[\\/]/).pop() || s;
          s = s.split(/[?#]/)[0].trim();
          // Normalize ChatGPT "(1)" duplicate upload suffix: foo(1).md -> foo.md
          s = s.replace(/\(\d+\)(?=\.[a-z0-9]{1,8}$)/i, "");
          return s.toLowerCase();
        };
        const uploadedSet = new Set(
          (Array.isArray(msg.uploaded_filenames) ? msg.uploaded_filenames : [])
            .map((f) => normFilename(f))
            .filter(Boolean)
        );
        const isUploadedEcho = (raw) => {
          const n = normFilename(raw);
          return Boolean(n && uploadedSet.has(n));
        };
        const inferCardFilename = (btn) => {
          const card = btn.closest('[data-testid*="attachment"], [data-testid*="file"], li, div') || btn.parentElement;
          const prev =
            (btn.parentElement &&
              btn.parentElement.querySelector('button[aria-label*="预览"], button[aria-label*="Preview" i]')) ||
            (card && card.querySelector('button[aria-label*="预览"], button[aria-label*="Preview" i]'));
          if (prev) {
            const raw = String(prev.getAttribute("aria-label") || "").trim();
            const cleaned = raw.replace(/^打开\s+/, "").replace(/\s+的预览$/, "").replace(/^preview\s+/i, "").trim();
            if (cleaned) return cleaned;
          }
          const cardTxt = (card && card.innerText) ? card.innerText : "";
          const m = cardTxt.match(/([A-Za-z0-9_\u4e00-\u9fff.\-()]+\.(?:md|zip|tex|csv|tsv|json|txt|py|pdf|docx|xlsx|png|svg))/i);
          return m ? m[1] : "";
        };

        // Restrict strictly to assistant block(s) — never re-download user-uploaded inputs!
        const roots = [];
        if (site === "chatgpt") {
          const activityStack = lastTurn.querySelector('[data-spacing="activity"]');
          if (activityStack && activityStack.children.length > 0) {
            for (const ch of Array.from(activityStack.children)) {
              if (!isChatGPTUserBlock(ch)) roots.push(ch);
            }
          }
        }
        if (!roots.length) roots.push(lastTurn);

        // 1. Expand collapsed file card list ("另有 N 个" / "N more") if present
        for (const r of roots) {
          for (const btn of Array.from(r.querySelectorAll("button"))) {
            const txt = (btn.innerText || "").trim();
            if (/^(另有\s*\d+\s*个|\+?\d+\s*more|show\s+all\s+\d+|展开全部)/i.test(txt) && isVisible(btn)) {
              try {
                btn.click();
                await sleep(500);
              } catch (_e) {}
            }
          }
        }

        // 2. Collect direct URLs (no click needed!), dead sandbox links, and button targets
        const directUrls = [];
        const sandboxLinks = [];
        const seenSandbox = new Set();
        const targets = [];
        const targetHints = [];
        const seen = new Set();
        const hints = [];
        const fileExtRe = /\.(?:md|zip|tex|csv|tsv|json|txt|py|pdf|docx|xlsx|tar\.gz|tgz)$/i;
        for (const r of roots) {
          for (const a of Array.from(r.querySelectorAll("a[href]"))) {
            const rawHref = a.getAttribute("href") || "";
            const href = a.href || rawHref || "";
            const aText = (a.innerText || "").trim();
            if (/^sandbox:/i.test(rawHref) || /^sandbox:/i.test(href)) {
              const sbName = (rawHref || href).replace(/^sandbox:/i, "").split(/[?#]/)[0].split("/").pop() || aText;
              const key = normFilename(sbName || aText);
              if (key && !seenSandbox.has(key) && !isUploadedEcho(sbName)) {
                seenSandbox.add(key);
                sandboxLinks.push({ filename: sbName || aText, href: rawHref || href, reason: "dead_sandbox_link" });
              }
              continue;
            }
            if (!href || /\/library\b/i.test(href)) continue;
            if ((rawHref === "" || rawHref === "#") && fileExtRe.test(aText) && !isUploadedEcho(aText)) {
              const key = normFilename(aText);
              if (key && !seenSandbox.has(key)) {
                seenSandbox.add(key);
                sandboxLinks.push({ filename: aText, href: rawHref, reason: "dead_file_link" });
              }
              continue;
            }
            const isDirectDl =
              a.hasAttribute("download") ||
              /\/backend-api\/estuary\/content|\/backend-api\/files\/[^/]+\/download|oaiusercontent\.com/i.test(href);
            if (isDirectDl && !seen.has(href)) {
              const fn = a.getAttribute("download") || aText;
              if (isUploadedEcho(fn)) continue;
              seen.add(href);
              directUrls.push({
                url: href,
                filename: fn,
                source: "direct_anchor",
              });
            }
          }
          for (const btn of Array.from(r.querySelectorAll("button[aria-label]"))) {
            const lbl = (btn.getAttribute("aria-label") || "").trim();
            if (/^(下载文件|download file|download)$/i.test(lbl) && !seen.has(btn)) {
              const inferred = inferCardFilename(btn);
              // Skip user-uploaded file reference cards echoed at the bottom of assistant turns
              if (inferred && isUploadedEcho(inferred)) continue;
              seen.add(btn);
              targets.push(btn);
              const card = btn.parentElement;
              const prev = card && card.querySelector('button[aria-label*="预览"], button[aria-label*="Preview" i]');
              const hint = inferred || (prev ? (prev.getAttribute("aria-label") || "") : lbl);
              hints.push(hint);
              targetHints.push(inferred || hint);
            }
          }
        }

        const toClick = targets.slice(0, maxFiles);
        const clickedHints = [];
        let clickedCount = 0;
        for (let i = 0; i < toClick.length; i++) {
          const el = toClick[i];
          try {
            el.click();
            clickedCount += 1;
            clickedHints.push(targetHints[i] || `attachment_${i + 1}`);
            await sleep(750);
          } catch (_e) {}
        }

        // 3. Check for visible ChatGPT download error toasts right after clicking
        const toastErrors = [];
        if (clickedCount > 0) {
          await sleep(450);
          const dlErrRe =
            /(文件未找到|找不到文件|无法下载|下载失败|链接已失效|会话已过期|file\s+not\s+found|failed\s+to\s+download|cannot\s+download|unable\s+to\s+download|download\s+failed|session\s+expired|not\s+available|expired)/i;
          for (const el of Array.from(document.querySelectorAll('[role="alert"], [role="status"]'))) {
            const t = (el.innerText || "").replace(/\s+/g, " ").trim();
            if (t && t.length < 240 && dlErrRe.test(t) && !toastErrors.includes(t)) {
              toastErrors.push(t);
            }
          }
        }

        sendResponse({
          ok: true,
          site,
          clickedCount,
          clickedHints,
          directUrls: directUrls.slice(0, maxFiles),
          sandboxLinks: sandboxLinks.slice(0, maxFiles),
          toastErrors,
          totalFound: targets.length + directUrls.length + sandboxLinks.length,
          hints: hints.slice(0, maxFiles),
        });
        return;
      }

      if (action === "read_last") {
        const limitReason = detectThreadLengthLimit(site);
        const gate = limitReason ? null : detectHumanGate(site);
        if (gate) {
          sendResponse({ ok: false, waiting_human: gate, site, url: location.href });
          return;
        }

        const wantAllTurns = Boolean(msg.all_turns);
        const rawLastN = msg.last_n_turns !== undefined && msg.last_n_turns !== null ? Number(msg.last_n_turns) : null;
        const wantLastN = rawLastN !== null && Number.isInteger(rawLastN) && rawLastN >= 1 ? rawLastN : null;
        if (rawLastN !== null && wantLastN === null) {
          sendResponse({ ok: false, error: `Invalid last_n_turns: ${msg.last_n_turns}`, site, url: location.href });
          return;
        }
        const wantScrollToBottom = msg.scroll_to_bottom !== false;

        // Multi-turn virtualized scan mode (`all_turns=true` or `last_n_turns >= 1`)
        if (wantAllTurns || wantLastN !== null) {
          const scan = await scanVirtualizedExchanges(site, {
            allTurns: wantAllTurns,
            lastNTurns: wantLastN,
          });
          if (!scan.exchanges.length) {
            sendResponse({
              ok: false,
              error: "No non-empty turns extracted from conversation.",
              scroll_debug: scan.scrollDebug,
              site,
              url: location.href,
            });
            return;
          }
          const finalized = finalizeExchangesOutput(scan.exchanges, wantAllTurns ? 500 : 300);
          const newestEx = scan.exchanges[scan.exchanges.length - 1];
          const turnsNow = findAssistantTurnContainers(site);
          const lastEl = turnsNow.length ? turnsNow[turnsNow.length - 1] : null;
          sendResponse({
            ok: true,
            site,
            url: location.href,
            title: document.title,
            model_label: detectModelLabel(site),
            turn_model_slug: (newestEx && newestEx.modelSlug) || (lastEl ? extractTurnModelSlug(site, lastEl) : null),
            thinking_sec:
              newestEx && newestEx.thinkingSec != null
                ? newestEx.thinkingSec
                : lastEl
                ? extractThinkingDurationSec(site, lastEl, newestEx ? newestEx.thoughts : "")
                : null,
            downgrade_notice: detectRateLimitOrDowngradeNotice(site),
            thread_limit_reached: Boolean(limitReason),
            thread_limit_reason: limitReason,
            suggested_new_thread_url: deriveNewChatUrl(site, location.href),
            markdown: finalized.markdown,
            inline_svgs: finalized.inlineSvgs,
            turns_count: finalized.turnsCount,
            user_turns_count: finalized.userTurnsCount,
            assistant_turns_count: finalized.assistantTurnsCount,
            scroll_debug: scan.scrollDebug,
            thoughts: (newestEx && newestEx.thoughts) || "",
          });
          return;
        }

        // Single-turn mode: auto-scroll to true bottom first (unless explicit non-negative turn_index or scroll_to_bottom=false)
        const hasExplicitIndex = msg.turn_index !== undefined && msg.turn_index !== null;
        const parsedIdx = hasExplicitIndex ? Number(msg.turn_index) : null;
        if (hasExplicitIndex && !Number.isInteger(parsedIdx)) {
          sendResponse({ ok: false, error: `Invalid turn_index: ${msg.turn_index}`, site, url: location.href });
          return;
        }

        let scrollDebug = null;
        if (wantScrollToBottom && (!hasExplicitIndex || parsedIdx < 0)) {
          scrollDebug = await scrollConversationToBottom(site, 6);
        }

        const turns = findAssistantTurnContainers(site);
        if (!turns.length) {
          sendResponse({
            ok: false,
            error: "No assistant replies found in this tab yet.",
            thread_limit_reached: Boolean(limitReason),
            thread_limit_reason: limitReason,
            suggested_new_thread_url: deriveNewChatUrl(site, location.href),
            model_label: detectModelLabel(site),
            scroll_debug: scrollDebug,
            site,
            url: location.href,
          });
          return;
        }

        const last = turns[turns.length - 1];
        const thoughts = extractThoughtsFromTurn(site, last);

        // If caller asked for a negative turn_index deeper than currently mounted virtualized turns (e.g. -5),
        // seamlessly scan upward to retrieve that exact historical assistant reply!
        if (hasExplicitIndex && parsedIdx < 0 && Math.abs(parsedIdx) > turns.length) {
          const needN = Math.abs(parsedIdx);
          const scan = await scanVirtualizedExchanges(site, { allTurns: false, lastNTurns: needN });
          const asstExs = scan.exchanges.filter((ex) => ex.asstMd);
          if (asstExs.length < needN) {
            sendResponse({
              ok: false,
              error: `turn_index ${msg.turn_index} out of range (discovered assistant turns: ${asstExs.length})`,
              scroll_debug: scan.scrollDebug,
              site,
              url: location.href,
            });
            return;
          }
          const picked = asstExs[asstExs.length - needN];
          const fin = finalizeExchangesOutput([Object.assign({}, picked, { userMd: "", userSvgs: [] })], 200);
          // Strip synthetic "## Assistant (Turn 1)" header for single-turn compatibility
          const singleMd = fin.markdown
            .replace(/^# [^\n]+\n\n/, "")
            .replace(/^## Assistant \(Turn \d+\)\n\n/, "")
            .trim();
          sendResponse({
            ok: true,
            site,
            url: location.href,
            title: document.title,
            model_label: detectModelLabel(site),
            turn_model_slug: picked.modelSlug || null,
            thinking_sec: picked.thinkingSec != null ? picked.thinkingSec : null,
            downgrade_notice: detectRateLimitOrDowngradeNotice(site),
            thread_limit_reached: Boolean(limitReason),
            thread_limit_reason: limitReason,
            suggested_new_thread_url: deriveNewChatUrl(site, location.href),
            markdown: singleMd,
            inline_svgs: fin.inlineSvgs,
            turns_count: 1,
            assistant_turns_count: asstExs.length,
            scroll_debug: scan.scrollDebug,
            thoughts: picked.thoughts || "",
          });
          return;
        }

        let targetTurn = last;
        if (hasExplicitIndex) {
          let idx = parsedIdx;
          if (idx < 0) idx = turns.length + idx;
          if (idx < 0 || idx >= turns.length) {
            sendResponse({
              ok: false,
              error: `turn_index ${msg.turn_index} out of range (mounted assistant turns: ${turns.length})`,
              scroll_debug: scrollDebug,
              site,
              url: location.href,
            });
            return;
          }
          targetTurn = turns[idx];
        }

        const extracted = extractTurnContent(site, targetTurn, {
          collectSvgs: true,
          collectCrossFrame: true,
          maxInlineSvgs: 200,
        });
        const md = extracted.markdown;
        const inlineSvgs = extracted.inlineSvgs || [];
        const iframeVisuals = extracted.iframeVisuals || [];
        const remoteImages = extracted.remoteImages || [];
        const targetThoughts = targetTurn === last ? thoughts : extractThoughtsFromTurn(site, targetTurn);
        if (!md) {
          sendResponse({ ok: false, error: "Selected assistant reply is empty.", scroll_debug: scrollDebug, site, url: location.href });
          return;
        }
        sendResponse({
          ok: true,
          site,
          url: location.href,
          title: document.title,
          model_label: detectModelLabel(site),
          turn_model_slug: extractTurnModelSlug(site, targetTurn),
          thinking_sec: extractThinkingDurationSec(site, targetTurn, targetThoughts),
          downgrade_notice: detectRateLimitOrDowngradeNotice(site),
          thread_limit_reached: Boolean(limitReason),
          thread_limit_reason: limitReason,
          suggested_new_thread_url: deriveNewChatUrl(site, location.href),
          markdown: md,
          inline_svgs: inlineSvgs,
          iframe_visuals: iframeVisuals,
          remote_images: remoteImages,
          turns_count: 1,
          assistant_turns_count: turns.length,
          scroll_debug: scrollDebug,
          thoughts: targetThoughts,
        });
        return;
      }

      if (action === "submit_turn") {
        const tabHiddenAtSubmit = Boolean(document.hidden);
        const visAtSubmit = String(document.visibilityState || "");
        if (site === "gemini") {
          await startGeminiRafPump();
          await dismissGeminiPromoDialog();
        }
        try {
          const limitReason = detectThreadLengthLimit(site);
          if (limitReason) {
            sendResponse({
              ok: false,
              error_code: "thread_limit_reached",
              thread_limit_reached: true,
              error: `Conversation length limit reached: ${limitReason}`,
              model_label: detectModelLabel(site),
              suggested_new_thread_url: deriveNewChatUrl(site, location.href),
              site,
              url: location.href,
            });
            return;
          }
          const gate = detectHumanGate(site);
          if (gate) {
            sendResponse({ ok: false, waiting_human: gate, site, url: location.href });
            return;
          }
          const composer = findComposer(site);
          if (!composer) {
            sendResponse({ ok: false, error: `Chat composer not found on ${site} (${location.href})`, site });
            return;
          }
          const gen = isGenerating(site);
          if (gen.active) {
            sendResponse({ ok: false, busy: true, error: "Tab is currently generating another reply.", site });
            return;
          }

          // The active tab may change models during an attachment upload or
          // while waiting for Send to enable. Check both button and Enter paths.
          let mismatch = null;
          const canSend = () => {
            if (!ArisAstraPro.version(msg.expected_model)) return true;
            const active = detectModelLabel(site);
            if (site === "chatgpt" && ArisAstraPro.matches(active, msg.expected_model)) return true;
            mismatch = {
              ok: false, site, model_label: active, error_code: "model_mismatch",
              error: "Requested " + msg.expected_model + ", active " + (active || "unknown") + ". Nothing sent.",
            };
            return false;
          };
          if (!canSend()) {
            sendResponse(mismatch);
            return;
          }
          const baseline = snapshotBaseline(site);
          const attachments = msg.attachments || [];
          const mode = msg.mode || "auto";
          let finalPrompt = msg.prompt || "";
          let deliveryMode = attachments.length ? "attach" : "prompt_only";

          if (attachments.length) {
            const attRes = await tryAttachFiles(site, attachments);
            const totalInlineChars = attachments.reduce(
              (acc, a) => acc + (typeof a.textContent === "string" ? a.textContent.length : 0),
              0
            );
            const MAX_AUTO_INLINE_FALLBACK_CHARS = 12000;
            if (attRes.ok) {
              deliveryMode = `attach:${attRes.method}`;
            } else if (
              mode === "auto" &&
              attachments.every((a) => typeof a.textContent === "string") &&
              totalInlineChars <= MAX_AUTO_INLINE_FALLBACK_CHARS
            ) {
              finalPrompt = inlineBundlePrompt(finalPrompt, attachments);
              deliveryMode = "inline_fallback";
            } else {
              const sizeHint =
                mode === "auto" && totalInlineChars > MAX_AUTO_INLINE_FALLBACK_CHARS
                  ? ` Refusing silent inline_fallback because text payload is ${totalInlineChars} chars (> ${MAX_AUTO_INLINE_FALLBACK_CHARS}) which would flood/stall the chat box.`
                  : "";
              sendResponse({
                ok: false,
                error: `Failed to attach files in ${site} composer (mode=${mode}).${attRes.debug || ""}${sizeHint}`,
                site,
              });
              return;
            }
          }

          const activeComposer = findComposer(site) || composer;
          setComposerText(site, activeComposer, finalPrompt);
          if (site === "gemini") {
            await syncComposerMainWorld(activeComposer, false, false, false);
            await flushGeminiRafPump();
          }
          await sleep(400);
          const clicked = await clickSend(
            site,
            activeComposer,
            attachments.length > 0 && deliveryMode !== "inline_fallback",
            attachments.map((a) => a.name),
            canSend
          );
          if (msg.transferId) clearStagedTransfer(msg.transferId);
          if (!clicked) {
            if (mismatch) {
              sendResponse(mismatch);
              return;
            }
            const postGate = detectHumanGate(site);
            if (postGate) {
              sendResponse({ ok: false, waiting_human: postGate, error: postGate, site, url: location.href });
              return;
            }
            sendResponse({ ok: false, error: `Could not trigger Send button on ${site}${lastSendDiag}`, site });
            return;
          }
          // Brief wait to verify submission took effect
          if (site === "gemini") {
            await flushGeminiRafPump();
          }
          await sleep(800);
          sendResponse({
            ok: true,
            site,
            url: location.href,
            baseline,
            deliveryMode,
            tabHidden: tabHiddenAtSubmit,
            visibilityState: visAtSubmit,
          });
          return;
        } finally {
          if (site === "gemini") {
            scheduleStopGeminiRafPump(3000);
          }
        }
      }

      if (action === "poll_turn") {
        const gate = detectHumanGate(site);
        if (gate) {
          sendResponse({ ok: true, phase: "waiting_human", waiting_reason: gate, site, url: location.href });
          return;
        }
        const baseline = msg.baseline || { assistantCount: 0, lastSignature: "" };
        const turns = findAssistantTurnContainers(site);
        const gen = isGenerating(site);
        const lastTurn = turns.length ? turns[turns.length - 1] : null;
        const lastMd = lastTurn ? extractMarkdownFromTurn(site, lastTurn) : "";
        const lastSig = simpleHash(lastMd);
        const hasNewTurn =
          turns.length > baseline.assistantCount ||
          (turns.length > 0 && lastSig !== baseline.lastSignature && lastMd.length > 0);

        if (gen.active) {
          sendResponse({
            ok: true,
            phase: "generating",
            detail: gen.detail,
            current_chars: hasNewTurn ? lastMd.length : 0,
            signature: hasNewTurn ? lastSig : "",
            site,
            url: location.href,
          });
          return;
        }

        if (!hasNewTurn) {
          // Might still be transitioning between send click and spinner appearing
          sendResponse({
            ok: true,
            phase: "sending",
            detail: "Waiting for model response turn to start",
            current_chars: 0,
            site,
            url: location.href,
          });
          return;
        }

        const errText = detectTurnError(site, lastTurn);
        if (errText) {
          sendResponse({
            ok: true,
            phase: "error",
            error: errText,
            site,
            url: location.href,
          });
          return;
        }

        if (!lastMd) {
          sendResponse({
            ok: true,
            phase: "generating",
            detail: "Assistant turn created, waiting for answer text",
            current_chars: 0,
            site,
            url: location.href,
          });
          return;
        }

        const extracted = extractTurnContent(site, lastTurn, {
          collectSvgs: true,
          collectCrossFrame: true,
        });
        const finalMd = extracted.markdown || lastMd;
        const inlineSvgs = extracted.inlineSvgs || [];
        const iframeVisuals = extracted.iframeVisuals || [];
        const remoteImages = extracted.remoteImages || [];
        const thoughts = extractThoughtsFromTurn(site, lastTurn);
        const limitReason = detectThreadLengthLimit(site);
        sendResponse({
          ok: true,
          phase: "idle_with_new_reply",
          markdown: finalMd,
          inline_svgs: inlineSvgs,
          iframe_visuals: iframeVisuals,
          remote_images: remoteImages,
          thoughts,
          signature: lastSig,
          current_chars: finalMd.length,
          model_label: detectModelLabel(site),
          turn_model_slug: extractTurnModelSlug(site, lastTurn),
          thinking_sec: extractThinkingDurationSec(site, lastTurn, thoughts),
          downgrade_notice: detectRateLimitOrDowngradeNotice(site),
          thread_limit_reached: Boolean(limitReason),
          thread_limit_reason: limitReason,
          suggested_new_thread_url: deriveNewChatUrl(site, location.href),
          assistant_turns_count: turns.length,
          site,
          url: location.href,
          title: document.title,
        });
        return;
      }

      sendResponse({ ok: false, error: `Unknown content action: ${action}` });
    })().catch((err) => {
      sendResponse({ ok: false, error: String(err && err.message ? err.message : err) });
    });
    return true; // keep async message channel open
  });

  // ─── In-Page Bound-Tag Highlight Pill (Zero-Click Visibility for Bound Chats) ───

  const ARIS_BADGE_ID = "aris-relay-binding-badge";
  let arisBadgeDismissedKey = "";
  let arisLastAliasesKey = "";

  function removeArisBindingBadge() {
    const existing = document.getElementById(ARIS_BADGE_ID);
    if (existing && existing.parentNode) {
      existing.parentNode.removeChild(existing);
    }
  }

  function renderArisBindingBadge(aliases, bindings) {
    const cleanAliases = Array.isArray(aliases)
      ? aliases.map((a) => String(a || "").trim()).filter(Boolean)
      : [];
    const aliasesKey = cleanAliases.join("|");
    const curKey = `${location.href}::${aliasesKey}`;

    if (!cleanAliases.length) {
      arisLastAliasesKey = "";
      removeArisBindingBadge();
      return;
    }

    // If aliases changed (e.g. user just added/updated a tag), re-show even if previously dismissed
    if (aliasesKey !== arisLastAliasesKey) {
      arisBadgeDismissedKey = "";
      arisLastAliasesKey = aliasesKey;
    }
    if (arisBadgeDismissedKey === curKey) {
      removeArisBindingBadge();
      return;
    }

    let host = document.getElementById(ARIS_BADGE_ID);
    if (!host) {
      host = document.createElement("div");
      host.id = ARIS_BADGE_ID;
      host.setAttribute("data-aris-overlay", "1");
      host.setAttribute("data-markdown-copy", "exclude");
      Object.assign(host.style, {
        position: "fixed",
        top: "8px",
        left: "50%",
        transform: "translateX(-50%)",
        zIndex: "2147483000",
        pointerEvents: "none",
        fontFamily: 'system-ui, -apple-system, "Segoe UI", sans-serif',
      });
      (document.body || document.documentElement).appendChild(host);
    }

    while (host.firstChild) host.removeChild(host.firstChild);

    const pill = document.createElement("div");
    pill.setAttribute("data-aris-overlay", "1");
    Object.assign(pill.style, {
      display: "inline-flex",
      alignItems: "center",
      gap: "6px",
      padding: "4px 10px 4px 9px",
      borderRadius: "999px",
      background: "rgba(10, 29, 25, 0.90)",
      border: "1.5px solid #34d399",
      boxShadow: "0 2px 14px rgba(16, 185, 129, 0.36), 0 0 0 1px rgba(52, 211, 153, 0.22)",
      color: "#ecfdf5",
      fontSize: "12px",
      lineHeight: "1.2",
      fontWeight: "600",
      backdropFilter: "blur(8px)",
      WebkitBackdropFilter: "blur(8px)",
      pointerEvents: "auto",
      maxWidth: "70vw",
      whiteSpace: "nowrap",
      overflow: "hidden",
    });

    const detailTitle = Array.isArray(bindings) && bindings.length
      ? bindings.map((b) => `${b.alias}${b.model_label ? ` (${b.model_label})` : ""}`).join(" · ")
      : cleanAliases.join(" · ");
    pill.title = `ARIS Web MD Relay — 当前对话已绑定标签: ${detailTitle}`;

    const dot = document.createElement("span");
    Object.assign(dot.style, {
      width: "8px",
      height: "8px",
      borderRadius: "50%",
      background: "#34d399",
      boxShadow: "0 0 8px #34d399",
      flexShrink: "0",
    });
    pill.appendChild(dot);

    const prefix = document.createElement("span");
    prefix.textContent = "已绑定标签";
    Object.assign(prefix.style, {
      color: "#a7f3d0",
      fontSize: "11px",
      fontWeight: "600",
      flexShrink: "0",
    });
    pill.appendChild(prefix);

    for (const alias of cleanAliases) {
      const chip = document.createElement("span");
      chip.textContent = alias;
      Object.assign(chip.style, {
        fontFamily: 'ui-monospace, Consolas, "SFMono-Regular", monospace',
        fontSize: "11.5px",
        fontWeight: "700",
        padding: "1px 7px",
        borderRadius: "999px",
        background: "rgba(16, 185, 129, 0.28)",
        border: "1px solid rgba(52, 211, 153, 0.65)",
        color: "#ffffff",
        maxWidth: "280px",
        overflow: "hidden",
        textOverflow: "ellipsis",
      });
      pill.appendChild(chip);
    }

    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.textContent = "×";
    closeBtn.setAttribute("aria-label", "隐藏 ARIS 标签提示");
    closeBtn.title = "暂时隐藏（切换对话或更新标签后会重新显示）";
    Object.assign(closeBtn.style, {
      marginLeft: "2px",
      padding: "0 3px",
      border: "none",
      background: "transparent",
      color: "#a7f3d0",
      fontSize: "14px",
      lineHeight: "1",
      cursor: "pointer",
      flexShrink: "0",
    });
    closeBtn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      arisBadgeDismissedKey = curKey;
      removeArisBindingBadge();
    });
    pill.appendChild(closeBtn);

    host.appendChild(pill);
  }

  let arisLastObservedHref = location.href;

  function requestCurrentTabBindingBadge() {
    if (!detectSite()) return;
    sendSwMessage({ type: "content_get_tab_bindings" }).then((res) => {
      if (res && res.ok) {
        renderArisBindingBadge(res.aliases || [], res.bindings || []);
      }
    });
  }

  if (detectSite()) {
    requestCurrentTabBindingBadge();
    window.addEventListener("popstate", () => {
      arisLastObservedHref = location.href;
      requestCurrentTabBindingBadge();
    });
    // Lightweight SPA URL watcher (ChatGPT/Gemini use history.pushState on sidebar conversation clicks)
    setInterval(() => {
      if (location.href !== arisLastObservedHref) {
        arisLastObservedHref = location.href;
        arisBadgeDismissedKey = "";
        requestCurrentTabBindingBadge();
      }
    }, 1200);
  }
})();
