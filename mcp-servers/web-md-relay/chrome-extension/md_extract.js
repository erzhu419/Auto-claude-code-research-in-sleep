/* Pure DOM-to-Markdown serializer tuned for ChatGPT and Gemini rendered output.
 * Preserves KaTeX / Gemini LaTeX math, fenced code blocks with language tags,
 * GFM tables, headings, blockquotes, and nested lists without touching the clipboard.
 * Works both in browser content scripts and in Node.js unit tests.
 */
(function (root) {
  "use strict";

  const SKIP_TAGS = new Set([
    "SCRIPT",
    "STYLE",
    "NOSCRIPT",
    "TEMPLATE",
    "SVG",
    "CANVAS",
    "BUTTON",
    "INPUT",
    "TEXTAREA",
    "SELECT",
    "MODEL-THOUGHTS",
  ]);

  function isSkippedElement(el) {
    if (!el || el.nodeType !== 1) return false;
    const tag = (el.tagName || "").toUpperCase();
    if (SKIP_TAGS.has(tag)) return true;
    const cls = typeof el.className === "string" ? el.className : "";
    // Skip thinking/reasoning drawers and UI action bars
    if (
      /\b(thoughts-container|thought-content|model-thoughts|response-footer|message-actions|copy-button|code-block-decoration|sr-only|visually-hidden)\b/i.test(
        cls
      )
    ) {
      return true;
    }
    const testid = el.getAttribute && el.getAttribute("data-testid");
    if (
      testid &&
      /^(copy-turn-action-button|good-response|bad-response|voice-play|regenerate|model-switcher)/i.test(
        testid
      )
    ) {
      return true;
    }
    if (el.getAttribute && el.getAttribute("aria-hidden") === "true") {
      // Allow katex wrappers even if inner html has aria-hidden; we intercept .katex before descending.
      if (!/\bkatex\b/i.test(cls)) return true;
    }
    return false;
  }

  function extractTexFromKatex(el) {
    if (!el || !el.querySelector) return null;
    const ann = el.querySelector('annotation[encoding="application/x-tex"]');
    if (ann && ann.textContent) {
      return ann.textContent.trim();
    }
    return null;
  }

  function detectCodeLang(preEl, codeEl) {
    const clsList = [
      (codeEl && typeof codeEl.className === "string" ? codeEl.className : ""),
      (preEl && typeof preEl.className === "string" ? preEl.className : ""),
    ].join(" ");
    const m = clsList.match(/\blanguage-([A-Za-z0-9_+#.-]+)\b/i);
    if (m) return m[1].toLowerCase();

    // Check explicit code-block header bar (never descend into .cm-content code tokens!)
    const knownLangs = new Set([
      "python", "py", "bash", "sh", "shell", "zsh", "powershell", "ps1", "json", "yaml", "yml",
      "toml", "xml", "html", "css", "js", "javascript", "ts", "typescript", "jsx", "tsx",
      "c", "cpp", "c++", "csharp", "cs", "java", "go", "rust", "rs", "ruby", "php", "swift",
      "kotlin", "sql", "r", "matlab", "latex", "tex", "markdown", "md", "diff", "text", "plaintext",
      "dockerfile", "makefile", "lean", "lean4", "lua",
    ]);
    if (preEl && preEl.querySelectorAll) {
      for (const hdr of preEl.querySelectorAll(".code-block-decoration span, [class*='header'] span, div > span")) {
        if (hdr.closest && hdr.closest(".cm-content, code")) continue;
        const cand = (hdr.textContent || "").trim().toLowerCase();
        if (knownLangs.has(cand)) return cand;
      }
    }
    return "";
  }

  function fenceCode(codeText, lang) {
    const clean = (codeText || "").replace(/\r\n/g, "\n").replace(/\n+$/, "");
    let fence = "```";
    while (clean.includes(fence)) {
      fence += "`";
    }
    return `\n\n${fence}${lang || ""}\n${clean}\n${fence}\n\n`;
  }

  function serializeTable(tableEl, ctx) {
    const rows = Array.from(tableEl.querySelectorAll("tr"));
    if (!rows.length) return "";
    const cellCtx = Object.assign({}, ctx || {}, { inlineOnly: true });
    const matrix = [];
    for (const row of rows) {
      const cells = Array.from(row.children).filter(
        (c) => c.tagName && /^(TH|TD)$/i.test(c.tagName)
      );
      if (!cells.length) continue;
      matrix.push(
        cells.map((cell) =>
          serializeChildren(cell, cellCtx)
            .replace(/\s*\n+\s*/g, " ")
            .replace(/\|/g, "\\|")
            .trim()
        )
      );
    }
    if (!matrix.length) return "";
    const colCount = Math.max(...matrix.map((r) => r.length));
    const norm = matrix.map((r) => {
      const copy = r.slice();
      while (copy.length < colCount) copy.push("");
      return copy;
    });
    const header = "| " + norm[0].join(" | ") + " |";
    const sep = "| " + norm[0].map(() => "---").join(" | ") + " |";
    const body = norm.slice(1).map((r) => "| " + r.join(" | ") + " |");
    return "\n\n" + [header, sep, ...body].join("\n") + "\n\n";
  }

  function serializeList(listEl, depth, ordered, ctx) {
    const items = Array.from(listEl.children).filter(
      (c) => c.tagName && c.tagName.toUpperCase() === "LI"
    );
    if (!items.length) return "";
    const startNum = ordered ? parseInt(listEl.getAttribute("start") || "1", 10) || 1 : 1;
    const indent = "  ".repeat(depth);
    const childCtx = Object.assign({}, ctx || {}, { depth: depth + 1, inlineOnly: false });
    const out = [];
    items.forEach((li, idx) => {
      const marker = ordered ? `${startNum + idx}. ` : "- ";
      const parts = [];
      const subLists = [];
      for (const child of Array.from(li.childNodes)) {
        if (child.nodeType === 1 && /^(UL|OL)$/i.test(child.tagName)) {
          subLists.push(
            serializeList(child, depth + 1, child.tagName.toUpperCase() === "OL", ctx)
          );
        } else {
          parts.push(serializeNode(child, childCtx));
        }
      }
      const mainText = parts
        .join("")
        .replace(/^\n+|\n+$/g, "")
        .replace(/\n{2,}/g, "\n" + indent + "  ");
      let line = indent + marker + mainText;
      if (subLists.length) {
        line += "\n" + subLists.map((s) => s.replace(/^\n+|\n+$/g, "")).join("\n");
      }
      out.push(line);
    });
    return (depth === 0 ? "\n\n" : "\n") + out.join("\n") + (depth === 0 ? "\n\n" : "");
  }

  function decodeDataSvgUri(src) {
    if (typeof src !== "string") return null;
    const m = src.match(/^data:image\/svg\+xml([^,]*),(.*)$/is);
    if (!m) return null;
    const meta = (m[1] || "").toLowerCase();
    const payload = m[2] || "";
    if (!payload) return null;
    let svgText = "";
    try {
      if (/;base64\b/i.test(meta)) {
        const cleaned = payload.replace(/\s+/g, "");
        if (typeof Buffer !== "undefined") {
          svgText = Buffer.from(cleaned, "base64").toString("utf8");
        } else if (typeof atob === "function") {
          const bin = atob(cleaned);
          const bytes = new Uint8Array(bin.length);
          for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
          svgText = typeof TextDecoder !== "undefined" ? new TextDecoder("utf-8").decode(bytes) : bin;
        }
      } else {
        try {
          svgText = decodeURIComponent(payload);
        } catch (_e) {
          svgText = payload
            .replace(/%3C/gi, "<")
            .replace(/%3E/gi, ">")
            .replace(/%22/g, '"')
            .replace(/%27/g, "'")
            .replace(/%20/g, " ")
            .replace(/%0A/gi, "\n")
            .replace(/%23/g, "#")
            .replace(/%25/g, "%");
        }
      }
    } catch (_err) {
      return null;
    }
    const trimmed = (svgText || "").trim();
    if (!trimmed || !/<svg[\s>]/i.test(trimmed)) return null;
    return trimmed;
  }

  function encodeUtf8Base64(text) {
    if (typeof Buffer !== "undefined") {
      const buf = Buffer.from(text, "utf8");
      return { contentBase64: buf.toString("base64"), fileSize: buf.length };
    }
    const bytes =
      typeof TextEncoder !== "undefined"
        ? new TextEncoder().encode(text)
        : new Uint8Array(Array.from(unescape(encodeURIComponent(text))).map((c) => c.charCodeAt(0)));
    let binary = "";
    const chunk = 0x8000;
    for (let i = 0; i < bytes.length; i += chunk) {
      binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
    }
    return { contentBase64: btoa(binary), fileSize: bytes.length };
  }

  function sanitizeSvgSlug(label) {
    if (!label) return "";
    const cleaned = String(label)
      .replace(/[^\w\u4e00-\u9fff-]+/g, "_")
      .replace(/^_+|_+$/g, "")
      .slice(0, 40);
    return cleaned;
  }

  function extractInlineSvgLabel(svgXml, fallbackAlt) {
    if (fallbackAlt && fallbackAlt.trim()) return fallbackAlt.trim();
    const titleMatch = svgXml.match(/<title[^>]*>([^<]+)<\/title>/i);
    if (titleMatch && titleMatch[1] && titleMatch[1].trim()) {
      return titleMatch[1].trim();
    }
    const texts = [];
    const re = /<text\b[^>]*>([\s\S]*?)<\/text>/gi;
    let m;
    while ((m = re.exec(svgXml)) !== null && texts.length < 3) {
      const t = m[1].replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim();
      if (t && t.length > 1) texts.push(t);
    }
    return texts.join(" - ").slice(0, 60);
  }

  function serializeChildren(el, ctx) {
    let out = "";
    for (const child of Array.from(el.childNodes || [])) {
      out += serializeNode(child, ctx);
    }
    return out;
  }

  function serializeNode(node, ctx) {
    const context = ctx || { depth: 0, inlineOnly: false };
    if (!node) return "";
    if (node.nodeType === 3) {
      // Text node
      return node.nodeValue || "";
    }
    if (node.nodeType !== 1) return "";

    const el = node;
    const cls = typeof el.className === "string" ? el.className : "";
    const tag = (el.tagName || "").toUpperCase();

    // 1. Gemini custom math nodes (data-math attribute)
    const dataMath = el.getAttribute && el.getAttribute("data-math");
    if (dataMath) {
      const isBlock =
        /\bmath-block\b/i.test(cls) || tag === "DIV" || tag === "SECTION";
      const clean = dataMath.trim();
      return isBlock ? `\n\n$$\n${clean}\n$$\n\n` : `$${clean}$`;
    }

    // 2. KaTeX display / inline math (ChatGPT & Gemini)
    if (/\bkatex-display\b/i.test(cls)) {
      const tex = extractTexFromKatex(el);
      if (tex) return `\n\n$$\n${tex}\n$$\n\n`;
    }
    if (/\bkatex\b/i.test(cls)) {
      const tex = extractTexFromKatex(el);
      if (tex) return `$${tex}$`;
    }
    if (tag === "MATH") {
      const tex = extractTexFromKatex(el);
      if (tex) {
        const display = el.getAttribute && el.getAttribute("display") === "block";
        return display ? `\n\n$$\n${tex}\n$$\n\n` : `$${tex}$`;
      }
    }

    if (isSkippedElement(el)) return "";

    // 3. Code blocks (<pre><code> AND CodeMirror 6 .cm-editor used by 2026 ChatGPT)
    if (/\bcm-editor\b/i.test(cls) || /\bcm-content\b/i.test(cls)) {
      const contentEl = /\bcm-content\b/i.test(cls)
        ? el
        : el.querySelector && el.querySelector(".cm-content");
      if (contentEl) {
        const lines = contentEl.querySelectorAll
          ? Array.from(contentEl.querySelectorAll(".cm-line"))
          : [];
        const rawCode = lines.length
          ? lines.map((ln) => ln.textContent || "").join("\n")
          : contentEl.textContent || "";
        // Try to detect language from nearest wrapper header if any
        const lang = detectCodeLang(el.parentElement || el, contentEl);
        return fenceCode(rawCode, lang);
      }
    }
    if (tag === "PRE") {
      const codeEl = el.querySelector ? el.querySelector("code") : null;
      const lang = detectCodeLang(el, codeEl);
      const rawCode = codeEl ? codeEl.textContent : el.textContent;
      return fenceCode(rawCode, lang);
    }
    if (tag === "CODE") {
      const raw = (el.textContent || "").replace(/\r\n/g, "\n");
      if (raw.includes("`")) {
        return `\`\` ${raw} \`\``;
      }
      return `\`${raw}\``;
    }

    // 4. Headings
    if (/^H[1-6]$/.test(tag)) {
      const level = parseInt(tag[1], 10);
      const text = serializeChildren(el, Object.assign({}, context, { inlineOnly: true })).trim();
      if (!text) return "";
      return `\n\n${"#".repeat(level)} ${text}\n\n`;
    }

    // 5. Tables
    if (tag === "TABLE") {
      return serializeTable(el, context);
    }

    // 6. Lists
    if (tag === "UL") {
      return serializeList(el, context.depth || 0, false, context);
    }
    if (tag === "OL") {
      return serializeList(el, context.depth || 0, true, context);
    }

    // 7. Blockquotes
    if (tag === "BLOCKQUOTE") {
      const inner = serializeChildren(el, context).trim();
      if (!inner) return "";
      const quoted = inner
        .split("\n")
        .map((l) => (l.trim() ? `> ${l}` : ">"))
        .join("\n");
      return `\n\n${quoted}\n\n`;
    }

    // 8. Inline formatting & links
    if (tag === "STRONG" || tag === "B") {
      const inner = serializeChildren(el, context).trim();
      return inner ? `**${inner}**` : "";
    }
    if (tag === "EM" || tag === "I") {
      const inner = serializeChildren(el, context).trim();
      return inner ? `*${inner}*` : "";
    }
    if (tag === "DEL" || tag === "S") {
      const inner = serializeChildren(el, context).trim();
      return inner ? `~~${inner}~~` : "";
    }
    if (tag === "A") {
      const href = (el.getAttribute && el.getAttribute("href")) || "";
      const text = serializeChildren(el, Object.assign({}, context, { inlineOnly: true })).trim();
      if (!text && !href) return "";
      if (!href || href.startsWith("javascript:") || text === href) return text || href;
      return `[${text || href}](${href})`;
    }
    if (tag === "IMG") {
      const src = (el.getAttribute && el.getAttribute("src")) || "";
      const altAttr = (el.getAttribute && (el.getAttribute("alt") || el.getAttribute("aria-label") || el.getAttribute("title"))) || "";
      if (/^data:image\/svg\+xml\b/i.test(src)) {
        const svgXml = decodeDataSvgUri(src);
        if (svgXml) {
          const label = extractInlineSvgLabel(svgXml, altAttr);
          if (Array.isArray(context.svgCollector)) {
            const maxSvgs = Number(context.maxInlineSvgs) || 100;
            if (context.svgCollector.length < maxSvgs) {
              const idx = context.svgCollector.length + 1;
              const slug = sanitizeSvgSlug(label);
              const filename = `svg_${String(idx).padStart(2, "0")}${slug ? "_" + slug : ""}.svg`;
              const placeholder = `{{ARIS_SVG_LINK:${filename}}}`;
              const enc = encodeUtf8Base64(svgXml);
              context.svgCollector.push({
                index: idx,
                filename,
                placeholder,
                alt: label || `SVG Diagram ${idx}`,
                contentBase64: enc.contentBase64,
                fileSize: enc.fileSize,
                mime: "image/svg+xml",
                source: "inline_data_svg",
              });
              const safeAlt = (label || `SVG Diagram ${idx}`).replace(/[\[\]\r\n]+/g, " ").trim();
              return context.inlineOnly
                ? `![${safeAlt}](${placeholder})`
                : `\n\n![${safeAlt}](${placeholder})\n\n`;
            }
          }
          const safeAlt = (label || "SVG Diagram").replace(/[\[\]\r\n]+/g, " ").trim();
          return context.inlineOnly ? `![${safeAlt}](${src})` : `\n\n![${safeAlt}](${src})\n\n`;
        }
      }
      return "";
    }
    if (tag === "BR") return "\n";
    if (tag === "HR") return "\n\n---\n\n";

    // 9. Paragraphs & generic containers
    if (tag === "P") {
      const inner = serializeChildren(el, context).trim();
      if (!inner) return "";
      return context.inlineOnly ? inner : `\n\n${inner}\n\n`;
    }

    const inner = serializeChildren(el, context);
    if (!context.inlineOnly && /^(DIV|SECTION|ARTICLE|HEADER|MAIN)$/.test(tag)) {
      if (inner.trim() && !inner.startsWith("\n") && !inner.endsWith("\n")) {
        return `\n${inner}\n`;
      }
    }
    return inner;
  }

  function domToMarkdownWithAssets(rootEl, opts) {
    if (!rootEl) return { markdown: "", inlineSvgs: [] };
    const options = opts || {};
    const svgCollector = Array.isArray(options.svgCollector) ? options.svgCollector : [];
    const maxInlineSvgs = Number(options.maxInlineSvgs) || 100;
    const raw = serializeNode(rootEl, {
      depth: 0,
      inlineOnly: false,
      svgCollector,
      maxInlineSvgs,
    });
    const markdown = raw
      .replace(/\u00A0/g, " ")
      .replace(/[ \t]+\n/g, "\n")
      .replace(/\n{3,}/g, "\n\n")
      .trim();
    return { markdown, inlineSvgs: svgCollector };
  }

  function domToMarkdown(rootEl, opts) {
    if (!rootEl) return "";
    if (opts && Array.isArray(opts.svgCollector)) {
      return domToMarkdownWithAssets(rootEl, opts).markdown;
    }
    const raw = serializeNode(rootEl, { depth: 0, inlineOnly: false });
    return raw
      .replace(/\u00A0/g, " ")
      .replace(/[ \t]+\n/g, "\n")
      .replace(/\n{3,}/g, "\n\n")
      .trim();
  }

  const api = { domToMarkdown, domToMarkdownWithAssets, decodeDataSvgUri };
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  } else {
    root.ARIS_MD_EXTRACT = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : this);
