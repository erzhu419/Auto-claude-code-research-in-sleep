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
      "mermaid", "dot", "graphviz", "plantuml", "puml", "d2", "svg", "ascii", "flowchart",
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
    const seen = new Set();
    const addText = (raw) => {
      const t = String(raw || "").replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim();
      if (t && t.length > 1 && !seen.has(t)) {
        seen.add(t);
        texts.push(t);
      }
    };
    const reText = /<text\b[^>]*>([\s\S]*?)<\/text>/gi;
    let m;
    while ((m = reText.exec(svgXml)) !== null && texts.length < 3) {
      addText(m[1]);
    }
    if (texts.length < 3) {
      const reForeign = /<foreignObject\b[^>]*>([\s\S]*?)<\/foreignObject>/gi;
      while ((m = reForeign.exec(svgXml)) !== null && texts.length < 3) {
        addText(m[1]);
      }
    }
    return texts.join(" - ").slice(0, 60);
  }

  function isInsideUiChrome(el) {
    if (!el || typeof el.closest !== "function") return false;
    try {
      return Boolean(
        el.closest(
          'button, a, nav, [role="button"], [role="menuitem"], [role="tab"], ' +
            '[data-testid*="action"], .turn-action-controls, .katex, .code-block-decoration, .message-actions'
        )
      );
    } catch (_e) {
      return false;
    }
  }

  function parseSvgLength(raw) {
    if (raw == null) return 0;
    const s = String(raw).trim();
    if (!s || s.endsWith("%")) return 0;
    const n = parseFloat(s);
    return Number.isFinite(n) && n > 0 ? n : 0;
  }

  function measureElementBox(el) {
    let rectW = 0;
    let rectH = 0;
    if (el && typeof el.getBoundingClientRect === "function") {
      try {
        const r = el.getBoundingClientRect();
        if (r) {
          rectW = Number(r.width) || 0;
          rectH = Number(r.height) || 0;
        }
      } catch (_e) {}
    }
    const attrW = parseSvgLength(el && el.getAttribute && el.getAttribute("width"));
    const attrH = parseSvgLength(el && el.getAttribute && el.getAttribute("height"));
    let vbW = 0;
    let vbH = 0;
    const vb = (el && el.getAttribute && (el.getAttribute("viewBox") || el.getAttribute("viewbox"))) || "";
    if (vb) {
      const parts = vb.trim().split(/[\s,]+/).map(Number);
      if (parts.length === 4 && parts.every((x) => Number.isFinite(x)) && parts[2] > 0 && parts[3] > 0) {
        vbW = parts[2];
        vbH = parts[3];
      }
    }
    return {
      rectW,
      rectH,
      attrW,
      attrH,
      vbW,
      vbH,
      w: Math.max(rectW, attrW, vbW),
      h: Math.max(rectH, attrH, vbH),
    };
  }

  function countSvgElements(svgEl) {
    let textCount = 0;
    let primitives = 0;
    const textTags = new Set(["TEXT", "TSPAN", "FOREIGNOBJECT"]);
    const primTags = new Set(["PATH", "RECT", "CIRCLE", "ELLIPSE", "POLYGON", "POLYLINE", "LINE"]);
    const stack = Array.from((svgEl && svgEl.childNodes) || []);
    while (stack.length) {
      const n = stack.pop();
      if (!n || n.nodeType !== 1) continue;
      const t = (n.tagName || "").toUpperCase();
      if (textTags.has(t)) textCount++;
      else if (primTags.has(t)) primitives++;
      if (n.childNodes && n.childNodes.length) {
        for (const ch of Array.from(n.childNodes)) stack.push(ch);
      }
    }
    return { textCount, primitives };
  }

  function isDiagramSvg(svgEl) {
    if (!svgEl || svgEl.nodeType !== 1) return false;
    if (isInsideUiChrome(svgEl)) return false;
    const cls = typeof svgEl.className === "string" ? svgEl.className : (svgEl.getAttribute && svgEl.getAttribute("class")) || "";
    const par = svgEl.parentElement || null;
    const parCls = par && typeof par.className === "string" ? par.className : (par && par.getAttribute && par.getAttribute("class")) || "";
    const role = (svgEl.getAttribute && svgEl.getAttribute("role")) || "";
    const testid = (svgEl.getAttribute && svgEl.getAttribute("data-testid")) || "";
    const parTestid = (par && par.getAttribute && par.getAttribute("data-testid")) || "";
    const diagramHintRe = /\b(mermaid|diagram|flowchart|chart|graph|visual|svg-diagram|figure)\b/i;
    const explicitDiagram =
      role.toLowerCase() === "img" ||
      diagramHintRe.test(cls) ||
      diagramHintRe.test(parCls) ||
      diagramHintRe.test(testid) ||
      diagramHintRe.test(parTestid);

    if (svgEl.getAttribute && svgEl.getAttribute("aria-hidden") === "true" && !explicitDiagram) {
      return false;
    }

    const box = measureElementBox(svgEl);
    const { textCount, primitives } = countSvgElements(svgEl);

    if (box.w > 0 && box.h > 0 && (box.w <= 48 || box.h <= 48) && textCount === 0) {
      return false;
    }
    if (explicitDiagram && (primitives + textCount >= 2 || textCount >= 1)) {
      return true;
    }
    if (box.w >= 120 && box.h >= 60 && (primitives >= 2 || textCount >= 1)) {
      return true;
    }
    if (textCount >= 2 && (primitives >= 1 || box.w >= 80 || box.h >= 40 || (box.w === 0 && box.h === 0))) {
      return true;
    }
    return false;
  }

  function escapeXmlAttr(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/"/g, "&quot;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  }

  function syntheticOuterHtml(node) {
    if (!node) return "";
    if (node.nodeType === 3) {
      return String(node.nodeValue || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
    }
    if (node.nodeType !== 1) return "";
    const tag = String(node.tagName || "").toLowerCase();
    const attrs = [];
    if (node.attributes && node.attributes.length != null) {
      for (const a of Array.from(node.attributes)) {
        if (a && a.name) attrs.push(`${a.name}="${escapeXmlAttr(a.value)}"`);
      }
    } else if (node._attrs && typeof node._attrs === "object") {
      for (const [k, v] of Object.entries(node._attrs)) {
        attrs.push(`${k}="${escapeXmlAttr(v)}"`);
      }
    }
    const open = attrs.length ? `<${tag} ${attrs.join(" ")}>` : `<${tag}>`;
    const inner = Array.from(node.childNodes || []).map(syntheticOuterHtml).join("");
    return `${open}${inner}</${tag}>`;
  }

  function normalizeStandaloneSvgXml(rawXml, box, extraCss) {
    let xml = String(rawXml || "").trim();
    if (!xml || !/<svg[\s>]/i.test(xml)) return null;
    if (!/\bxmlns\s*=/i.test(xml.slice(0, xml.indexOf(">") + 1))) {
      xml = xml.replace(/<svg\b/i, '<svg xmlns="http://www.w3.org/2000/svg"');
    }
    const openEnd = xml.indexOf(">");
    if (openEnd > 0 && box && box.rectW >= 60 && box.rectH >= 40 && !/\bviewBox\s*=/i.test(xml.slice(0, openEnd + 1))) {
      const w = Math.round(box.rectW);
      const h = Math.round(box.rectH);
      xml = xml.replace(/<svg\b/i, `<svg viewBox="0 0 ${w} ${h}"`);
    }
    if (extraCss && extraCss.trim()) {
      const safeCss = extraCss.replace(/]]>/g, "]]]]><![CDATA[>");
      const openClose = xml.indexOf(">");
      if (openClose > 0) {
        xml =
          xml.slice(0, openClose + 1) +
          `<defs><style><![CDATA[\n${safeCss}\n]]></style></defs>` +
          xml.slice(openClose + 1);
      }
    }
    return xml;
  }

  function serializeSvgElement(svgEl, extraCss) {
    let rawXml = "";
    if (typeof XMLSerializer !== "undefined" && typeof Node !== "undefined" && svgEl instanceof Node) {
      try {
        rawXml = new XMLSerializer().serializeToString(svgEl);
      } catch (_e) {}
    }
    if (!rawXml && typeof svgEl.outerHTML === "string" && svgEl.outerHTML) {
      rawXml = svgEl.outerHTML;
    }
    if (!rawXml) {
      rawXml = syntheticOuterHtml(svgEl);
    }
    const box = measureElementBox(svgEl);
    return normalizeStandaloneSvgXml(rawXml, box, extraCss);
  }

  function findAltHint(el) {
    if (!el) return "";
    const direct =
      (el.getAttribute &&
        (el.getAttribute("alt") ||
          el.getAttribute("aria-label") ||
          el.getAttribute("title"))) ||
      "";
    if (direct.trim()) return direct.trim();
    if (typeof el.closest === "function") {
      try {
        const fig = el.closest("figure");
        const cap = fig && fig.querySelector && fig.querySelector("figcaption");
        if (cap && cap.textContent && cap.textContent.trim()) {
          return cap.textContent.trim().slice(0, 80);
        }
      } catch (_e) {}
    }
    return "";
  }

  function emitCollectedAsset(context, opts) {
    const label = opts.label || opts.defaultLabel || "Diagram";
    const safeAlt = String(label).replace(/[\[\]\r\n]+/g, " ").trim() || "Diagram";
    if (Array.isArray(context.svgCollector)) {
      const maxSvgs = Number(context.maxInlineSvgs) || 100;
      if (context.svgCollector.length < maxSvgs) {
        const idx = context.svgCollector.length + 1;
        const slug = sanitizeSvgSlug(opts.slugLabel !== undefined ? opts.slugLabel : label);
        const prefix = opts.prefix || "svg";
        const ext = opts.ext || "svg";
        const filename = `${prefix}_${String(idx).padStart(2, "0")}${slug ? "_" + slug : ""}.${ext}`;
        const placeholder = `{{ARIS_SVG_LINK:${filename}}}`;
        context.svgCollector.push({
          index: idx,
          filename,
          placeholder,
          alt: safeAlt,
          contentBase64: opts.contentBase64,
          fileSize: opts.fileSize,
          mime: opts.mime || "image/svg+xml",
          source: opts.source || "inline_data_svg",
        });
        if (opts.linkOnly) {
          return context.inlineOnly
            ? `[${safeAlt}](${placeholder})`
            : `\n\n[${safeAlt}](${placeholder})\n\n`;
        }
        return context.inlineOnly
          ? `![${safeAlt}](${placeholder})`
          : `\n\n![${safeAlt}](${placeholder})\n\n`;
      }
    }
    if (opts.fallbackSrc) {
      return context.inlineOnly ? `![${safeAlt}](${opts.fallbackSrc})` : `\n\n![${safeAlt}](${opts.fallbackSrc})\n\n`;
    }
    return "";
  }

  function extractTextSummaryFromHtml(htmlStr) {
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

  function isDiagramSvgMarkup(svgXml) {
    if (!svgXml || !/<svg[\s>]/i.test(svgXml)) return false;
    const textMatches = svgXml.match(/<(?:text|tspan|foreignObject)\b/gi) || [];
    const primMatches = svgXml.match(/<(?:path|rect|circle|ellipse|polygon|polyline|line)\b/gi) || [];
    const vbMatch = svgXml.match(/\bviewBox\s*=\s*["']([^"']+)["']/i);
    let vbW = 0;
    let vbH = 0;
    if (vbMatch) {
      const p = vbMatch[1].trim().split(/[\s,]+/).map(Number);
      if (p.length === 4 && p.every(Number.isFinite)) {
        vbW = p[2];
        vbH = p[3];
      }
    }
    if (vbW > 0 && vbH > 0 && (vbW <= 48 || vbH <= 48) && textMatches.length === 0) return false;
    return textMatches.length >= 1 || primMatches.length >= 2 || (vbW >= 120 && vbH >= 60);
  }

  function extractDiagramFromHtmlString(htmlStr, titleHint, context) {
    const raw = String(htmlStr || "").trim();
    if (!raw) return "";
    const styles = [];
    const styleRe = /<style\b[^>]*>([\s\S]*?)<\/style>/gi;
    let sm;
    while ((sm = styleRe.exec(raw)) !== null) {
      const css = (sm[1] || "").trim();
      if (css) styles.push(css);
    }
    const combinedCss = styles.join("\n");

    const svgMatches = [];
    const svgRe = /<svg\b[^>]*>[\s\S]*?<\/svg>/gi;
    let m;
    while ((m = svgRe.exec(raw)) !== null) {
      const candidate = m[0];
      if (isDiagramSvgMarkup(candidate)) {
        svgMatches.push(candidate);
      }
    }

    const parts = [];
    if (svgMatches.length) {
      for (const svgRaw of svgMatches) {
        const needsCss = /\bclass\s*=|var\(--/i.test(svgRaw) ? combinedCss : "";
        const norm = normalizeStandaloneSvgXml(svgRaw, null, needsCss);
        if (!norm) continue;
        const label = extractInlineSvgLabel(norm, titleHint);
        const enc = encodeUtf8Base64(norm);
        const mdLink = emitCollectedAsset(context, {
          prefix: "svg",
          ext: "svg",
          label: label || "SVG Diagram",
          slugLabel: label,
          contentBase64: enc.contentBase64,
          fileSize: enc.fileSize,
          mime: "image/svg+xml",
          source: "iframe_svg",
        });
        if (mdLink) parts.push(mdLink.trim());
      }
    } else {
      const summary = extractTextSummaryFromHtml(raw);
      if (summary && summary.length >= 16) {
        const label = (titleHint || summary.split("\n")[0] || "Visual Diagram").slice(0, 60);
        const enc = encodeUtf8Base64(raw);
        const htmlLink = emitCollectedAsset(context, {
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
        parts.push(`${quoted}${htmlLink ? "\n\n" + htmlLink.trim() : ""}`);
      }
    }
    return parts.length ? `\n\n${parts.join("\n\n")}\n\n` : "";
  }

  function serializeChildren(el, ctx) {
    let out = "";
    for (const child of Array.from((el && el.childNodes) || [])) {
      out += serializeNode(child, ctx);
    }
    if (el && el.shadowRoot && el.shadowRoot.childNodes && el.shadowRoot.childNodes.length) {
      for (const sChild of Array.from(el.shadowRoot.childNodes)) {
        out += serializeNode(sChild, ctx);
      }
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

    // 2.5 Inline diagram <svg>, <canvas>, and <iframe> visual widgets (ChatGPT / Gemini flowcharts)
    if (tag === "SVG") {
      if (!isDiagramSvg(el)) return "";
      const svgXml = serializeSvgElement(el, "");
      if (!svgXml) return "";
      const altHint = findAltHint(el);
      const label = extractInlineSvgLabel(svgXml, altHint);
      const enc = encodeUtf8Base64(svgXml);
      return emitCollectedAsset(context, {
        prefix: "svg",
        ext: "svg",
        label: label || "SVG Diagram",
        slugLabel: label,
        contentBase64: enc.contentBase64,
        fileSize: enc.fileSize,
        mime: "image/svg+xml",
        source: "inline_dom_svg",
      });
    }
    if (tag === "CANVAS") {
      if (isInsideUiChrome(el)) return "";
      const box = measureElementBox(el);
      const cw = Number(el.width) || box.w;
      const ch = Number(el.height) || box.h;
      if (cw < 120 || ch < 60) return "";
      if (typeof el.toDataURL === "function") {
        try {
          const dataUrl = el.toDataURL("image/png");
          const m = String(dataUrl || "").match(/^data:image\/png;base64,(.+)$/i);
          if (m && m[1]) {
            const b64 = m[1];
            const byteLen = Math.floor((b64.length * 3) / 4);
            const label = findAltHint(el) || "Canvas Diagram";
            return emitCollectedAsset(context, {
              prefix: "diagram",
              ext: "png",
              label,
              slugLabel: label,
              contentBase64: b64,
              fileSize: byteLen,
              mime: "image/png",
              source: "inline_canvas_png",
            });
          }
        } catch (_e) {}
      }
      return "";
    }
    if (tag === "IFRAME") {
      const src = (el.getAttribute && el.getAttribute("src")) || "";
      if (/(challenges\.cloudflare\.com|recaptcha|hcaptcha|turnstile|doubleclick|googlesyndication)/i.test(src)) {
        return "";
      }
      const box = measureElementBox(el);
      if (box.w > 0 && box.h > 0 && (box.w <= 48 || box.h <= 48)) {
        return "";
      }
      const titleHint = findAltHint(el);
      const srcdoc = (el.getAttribute && el.getAttribute("srcdoc")) || "";
      if (srcdoc && srcdoc.trim()) {
        const extracted = extractDiagramFromHtmlString(srcdoc, titleHint, context);
        if (extracted) return extracted;
      }
      try {
        const doc = el.contentDocument;
        if (doc && doc.documentElement) {
          const docStyles = Array.from(doc.querySelectorAll ? doc.querySelectorAll("style") : [])
            .map((s) => (s.textContent || "").trim())
            .filter(Boolean)
            .join("\n");
          const docSvgs = Array.from(doc.querySelectorAll ? doc.querySelectorAll("svg") : []).filter(isDiagramSvg);
          if (docSvgs.length) {
            const parts = [];
            for (const sEl of docSvgs) {
              const xml = serializeSvgElement(sEl, docStyles);
              if (!xml) continue;
              const label = extractInlineSvgLabel(xml, titleHint || doc.title || "");
              const enc = encodeUtf8Base64(xml);
              const mdLink = emitCollectedAsset(context, {
                prefix: "svg",
                ext: "svg",
                label: label || "SVG Diagram",
                slugLabel: label,
                contentBase64: enc.contentBase64,
                fileSize: enc.fileSize,
                mime: "image/svg+xml",
                source: "iframe_svg",
              });
              if (mdLink) parts.push(mdLink.trim());
            }
            if (parts.length) return `\n\n${parts.join("\n\n")}\n\n`;
          }
          const htmlOut = doc.documentElement.outerHTML || "";
          if (htmlOut) {
            const extracted = extractDiagramFromHtmlString(htmlOut, titleHint || doc.title || "", context);
            if (extracted) return extracted;
          }
        }
      } catch (_crossOriginErr) {}
      if (Array.isArray(context.iframeCollector)) {
        const idx = context.iframeCollector.length + 1;
        const placeholder = `{{ARIS_IFRAME_VISUAL:${idx}}}`;
        context.iframeCollector.push({
          index: idx,
          placeholder,
          src,
          title: titleHint,
          width: Math.round(box.w),
          height: Math.round(box.h),
        });
        return `\n\n${placeholder}\n\n`;
      }
      return "";
    }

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
      const altAttr = findAltHint(el);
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
      // Inline raster data-URI diagrams (png/jpeg/webp/gif), skipping tiny icons/avatars
      const rasterMatch = src.match(/^data:image\/(png|jpeg|jpg|webp|gif);base64,([A-Za-z0-9+/=\s]+)$/i);
      if (rasterMatch && !isInsideUiChrome(el)) {
        const box = measureElementBox(el);
        if (!(box.w > 0 && box.h > 0 && (box.w <= 48 || box.h <= 48))) {
          const fmt = rasterMatch[1].toLowerCase() === "jpg" ? "jpeg" : rasterMatch[1].toLowerCase();
          const ext = fmt === "jpeg" ? "jpg" : fmt;
          const b64 = rasterMatch[2].replace(/\s+/g, "");
          const byteLen = Math.floor((b64.length * 3) / 4);
          if (byteLen >= 256) {
            return emitCollectedAsset(context, {
              prefix: "img",
              ext,
              label: altAttr || "Diagram Image",
              slugLabel: altAttr,
              contentBase64: b64,
              fileSize: byteLen,
              mime: `image/${fmt}`,
              source: "inline_data_img",
            });
          }
        }
      }
      // Remote / blob diagram images (generated charts, flowcharts, visual outputs)
      if (/^(?:blob:|https?:\/\/)/i.test(src) && !isInsideUiChrome(el)) {
        const box = measureElementBox(el);
        const looksAvatar = /\b(avatar|profile|favicon|icon|emoji|logo)\b/i.test(`${altAttr} ${cls} ${src}`);
        const trustedVisualHost = /(oaiusercontent\.com|googleusercontent\.com|blob\.core\.windows\.net|azureedge\.net|^blob:)/i.test(src);
        const largeEnough = (box.w >= 100 && box.h >= 60) || (box.w === 0 && box.h === 0 && trustedVisualHost);
        if (!looksAvatar && largeEnough) {
          if (Array.isArray(context.imageCollector)) {
            const idx = context.imageCollector.length + 1;
            const placeholder = `{{ARIS_IMG_ASSET:${idx}}}`;
            context.imageCollector.push({
              index: idx,
              placeholder,
              src,
              alt: altAttr || `Diagram Image ${idx}`,
              width: Math.round(box.w),
              height: Math.round(box.h),
            });
            return context.inlineOnly ? placeholder : `\n\n${placeholder}\n\n`;
          }
          const safeAlt = (altAttr || "Diagram Image").replace(/[\[\]\r\n]+/g, " ").trim();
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
    if (!rootEl) return { markdown: "", inlineSvgs: [], iframeVisuals: [], remoteImages: [] };
    const options = opts || {};
    const svgCollector = Array.isArray(options.svgCollector) ? options.svgCollector : [];
    const iframeCollector = Array.isArray(options.iframeCollector) ? options.iframeCollector : null;
    const imageCollector = Array.isArray(options.imageCollector) ? options.imageCollector : null;
    const maxInlineSvgs = Number(options.maxInlineSvgs) || 100;
    const raw = serializeNode(rootEl, {
      depth: 0,
      inlineOnly: false,
      svgCollector,
      iframeCollector,
      imageCollector,
      maxInlineSvgs,
    });
    const markdown = raw
      .replace(/\u00A0/g, " ")
      .replace(/[ \t]+\n/g, "\n")
      .replace(/\n{3,}/g, "\n\n")
      .trim();
    return {
      markdown,
      inlineSvgs: svgCollector,
      iframeVisuals: iframeCollector || [],
      remoteImages: imageCollector || [],
    };
  }

  function domToMarkdown(rootEl, opts) {
    if (!rootEl) return "";
    if (
      opts &&
      (Array.isArray(opts.svgCollector) ||
        Array.isArray(opts.iframeCollector) ||
        Array.isArray(opts.imageCollector))
    ) {
      return domToMarkdownWithAssets(rootEl, opts).markdown;
    }
    const raw = serializeNode(rootEl, { depth: 0, inlineOnly: false });
    return raw
      .replace(/\u00A0/g, " ")
      .replace(/[ \t]+\n/g, "\n")
      .replace(/\n{3,}/g, "\n\n")
      .trim();
  }

  const api = {
    domToMarkdown,
    domToMarkdownWithAssets,
    decodeDataSvgUri,
    extractInlineSvgLabel,
    sanitizeSvgSlug,
    isDiagramSvg,
    extractDiagramFromHtmlString,
  };
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  } else {
    root.ARIS_MD_EXTRACT = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : this);
