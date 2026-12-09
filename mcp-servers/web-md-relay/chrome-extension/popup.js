let currentState = null;
let refreshInFlight = false;

function normalizeThreadUrl(raw) {
  return String(raw || "").split("?")[0].split("#")[0].replace(/\/+$/, "").toLowerCase();
}

function isSpecificConversationUrl(url) {
  return /\/(?:c|app)\/[a-z0-9_-]{4,}/i.test(String(url || ""));
}

function pad2(n) {
  return String(n).padStart(2, "0");
}

function formatExactTimestamp(tsSec) {
  if (!tsSec || !Number.isFinite(Number(tsSec))) return "";
  const d = new Date(Number(tsSec) * 1000);
  if (Number.isNaN(d.getTime())) return "";
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
}

function formatLastActivity(tsSec, nowSec) {
  if (!tsSec || !Number.isFinite(Number(tsSec))) return "上次未知";
  const ts = Number(tsSec);
  const now = Number(nowSec || Date.now() / 1000);
  const diff = Math.max(0, Math.floor(now - ts));
  const d = new Date(ts * 1000);
  const nd = new Date(now * 1000);
  const hm = `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  const md = `${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;

  if (diff < 60) return "刚刚";
  if (diff < 3600) return `${Math.floor(diff / 60)}分钟前 (${hm})`;

  const sameDay =
    d.getFullYear() === nd.getFullYear() &&
    d.getMonth() === nd.getMonth() &&
    d.getDate() === nd.getDate();
  if (sameDay) return `${Math.floor(diff / 3600)}小时前 (${hm})`;

  const yest = new Date(nd.getFullYear(), nd.getMonth(), nd.getDate() - 1);
  const isYesterday =
    d.getFullYear() === yest.getFullYear() &&
    d.getMonth() === yest.getMonth() &&
    d.getDate() === yest.getDate();
  if (isYesterday) return `昨天 ${hm}`;

  const days = Math.floor(diff / 86400);
  if (days < 7) return `${days}天前 (${md} ${hm})`;
  return `${md} ${hm}`;
}

function formatDuration(sec) {
  const s = Math.max(0, Math.round(Number(sec) || 0));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${m}m${pad2(r)}s`;
}

function formatBusyStateLabel(job) {
  const st = String((job && job.state) || "").toLowerCase();
  const elapsed = formatDuration(job && job.elapsed_sec);
  if (st === "waiting_human") return `等待人工 ${elapsed}`;
  if (st === "generating") return `生成中 ${elapsed}`;
  if (st === "sending") return `发送中 ${elapsed}`;
  if (st === "queued" || st === "dispatching") return `派发中 ${elapsed}`;
  return `进行中 ${elapsed}`;
}

function jobMatchesBinding(job, binding) {
  if (!job || !binding) return false;
  const jAlias = (job.target && job.target.alias) || null;
  if (jAlias && binding.alias && jAlias === binding.alias) return true;

  const jUrl = normalizeThreadUrl(job.thread_url || (job.target && job.target.thread_url));
  const bUrl = normalizeThreadUrl(binding.thread_url);
  if (jUrl && bUrl && isSpecificConversationUrl(jUrl) && isSpecificConversationUrl(bUrl)) {
    if (jUrl === bUrl || jUrl.startsWith(bUrl + "/") || bUrl.startsWith(jUrl + "/")) return true;
  }

  const jTab = job.tab_id != null ? Number(job.tab_id) : (job.target && job.target.tab_id != null ? Number(job.target.tab_id) : null);
  const bTab = binding.tab_id != null ? Number(binding.tab_id) : null;
  if (jTab != null && bTab != null && jTab === bTab) {
    const jCid = job.client_id || (job.target && job.target.client_id) || "";
    const bCid = binding.client_id || "";
    if (!jCid || !bCid || jCid === bCid) return true;
  }
  return false;
}

function jobMatchesActiveTab(job, activeTab, profileId) {
  if (!job || !activeTab) return false;
  const jUrl = normalizeThreadUrl(job.thread_url || (job.target && job.target.thread_url));
  const aUrl = normalizeThreadUrl(activeTab.url);
  if (jUrl && aUrl && isSpecificConversationUrl(jUrl) && isSpecificConversationUrl(aUrl)) {
    if (jUrl === aUrl || jUrl.startsWith(aUrl + "/") || aUrl.startsWith(jUrl + "/")) return true;
  }
  const jTab = job.tab_id != null ? Number(job.tab_id) : (job.target && job.target.tab_id != null ? Number(job.target.tab_id) : null);
  const jCid = job.client_id || (job.target && job.target.client_id) || "";
  if (jTab != null && activeTab.tab_id != null && jTab === Number(activeTab.tab_id)) {
    if (!jCid || !profileId || jCid === profileId) return true;
  }
  return false;
}

async function refresh() {
  if (refreshInFlight) return;
  refreshInFlight = true;
  try {
    const st = await chrome.runtime.sendMessage({ type: "popup_get_state" });
    if (!st) return;
    currentState = st;

    const activeJobsList = Array.isArray(st.activeJobs) ? st.activeJobs : [];
    const totalBusy = activeJobsList.length;
    const nowSec = Number(st.serverNow || Date.now() / 1000);
    const activityMap = (st.bindingActivity && typeof st.bindingActivity === "object") ? st.bindingActivity : {};
    const localTabIds = new Set((st.tabs || []).map((t) => Number(t.tab_id)));
    const localTabUrls = new Set(
      (st.tabs || [])
        .map((t) => normalizeThreadUrl(t.url))
        .filter((u) => isSpecificConversationUrl(u))
    );

    const pill = document.getElementById("connPill");
    if (st.connected) {
      if (totalBusy > 0) {
        pill.textContent = `BUSY (${totalBusy})`;
        pill.className = "pill busy";
      } else {
        pill.textContent = "ON";
        pill.className = "pill ok";
      }
    } else {
      pill.textContent = st.hasToken ? "OFF" : "NO TOKEN";
      pill.className = "pill off";
    }

    const portEl = document.getElementById("portInput");
    if (document.activeElement !== portEl) {
      portEl.value = st.port || 18765;
    }

    const activeCard = document.getElementById("activeCard");
    const activeInfo = document.getElementById("activeTabInfo");
    const tagStatus = document.getElementById("activeTabTagStatus");
    const aliasInput = document.getElementById("aliasInput");
    const bindBtn = document.getElementById("bindBtn");
    const testBtn = document.getElementById("testExtractBtn");
    const matchedAliases = Array.isArray(st.activeTabBindings) ? st.activeTabBindings : [];
    const matchedSet = new Set(matchedAliases);
    const activeTabBusyJob = activeJobsList.find((j) => jobMatchesActiveTab(j, st.activeTab, st.profileId)) || null;

    if (st.activeTab && st.activeTab.site) {
      activeInfo.textContent = `[${st.activeTab.site}] ${st.activeTab.title || st.activeTab.url}`;
      bindBtn.disabled = !st.connected;
      testBtn.disabled = false;
      tagStatus.style.display = "flex";
      tagStatus.innerHTML = "";
      activeCard.classList.toggle("busy-card", Boolean(activeTabBusyJob));
      if (matchedAliases.length > 0) {
        activeCard.classList.toggle("bound-active", !activeTabBusyJob);
        tagStatus.className = "status-row is-bound";
        const lbl = document.createElement("span");
        lbl.textContent = "● 当前对话已添加标签：";
        tagStatus.appendChild(lbl);
        for (const a of matchedAliases) {
          const chip = document.createElement("span");
          chip.className = "tag-chip";
          chip.textContent = a;
          tagStatus.appendChild(chip);
        }
        if (activeTabBusyJob) {
          const bp = document.createElement("span");
          bp.className = "busy-pill";
          bp.textContent = `BUSY · ${formatBusyStateLabel(activeTabBusyJob)}`;
          tagStatus.appendChild(bp);
        }
        aliasInput.placeholder = "已绑定（输入新别名可追加绑定）";
      } else {
        activeCard.classList.remove("bound-active");
        tagStatus.className = "status-row is-unbound";
        const lbl = document.createElement("span");
        lbl.textContent = "○ 当前对话尚未添加标签";
        tagStatus.appendChild(lbl);
        if (activeTabBusyJob) {
          const bp = document.createElement("span");
          bp.className = "busy-pill";
          bp.textContent = `BUSY · ${formatBusyStateLabel(activeTabBusyJob)}`;
          tagStatus.appendChild(bp);
        }
        aliasInput.placeholder = "例如 myproj-code-gpt 或 thesis-paper-gemini";
      }
    } else {
      activeCard.classList.remove("bound-active", "busy-card");
      activeInfo.textContent = "当前标签页不是 ChatGPT 或 Gemini 网页";
      tagStatus.style.display = "none";
      bindBtn.disabled = true;
      testBtn.disabled = true;
    }

    // Build unified list: bound sessions + any unbound busy conversations across ALL Chrome profiles
    const matchedJobIds = new Set();
    const rawBindings = Object.values(st.bindings || {});
    const rows = rawBindings.map((b) => {
      const busyJob = activeJobsList.find((j) => jobMatchesBinding(j, b)) || null;
      if (busyJob && busyJob.job_id) matchedJobIds.add(busyJob.job_id);
      const act = activityMap[b.alias] || {};
      const lastTs = Math.max(
        Number(act.last_activity_at || 0),
        Number(b.last_used_at || 0),
        Number(b.updated_at || 0)
      );
      const isCurrent = matchedSet.has(b.alias);
      const bNorm = normalizeThreadUrl(b.thread_url);
      const canJump =
        (b.tab_id != null && localTabIds.has(Number(b.tab_id)) && (!b.client_id || !st.profileId || b.client_id === st.profileId)) ||
        (bNorm && localTabUrls.has(bNorm));
      return {
        kind: "bound",
        alias: b.alias || "",
        site: b.site || "?",
        modelLabel: (busyJob && (busyJob.model_label || busyJob.expected_model)) || b.model_label || "",
        title: (busyJob && busyJob.tab_title) || b.title || b.thread_url || "",
        tabId: (busyJob && busyJob.tab_id != null) ? busyJob.tab_id : b.tab_id,
        threadUrl: (busyJob && busyJob.thread_url) || b.thread_url || "",
        isCurrent,
        busyJob,
        lastTs,
        canJump,
      };
    });

    // Add unbound / ad-hoc busy conversations so ALL busy chats are visible together in blue
    for (const j of activeJobsList) {
      if (!j || matchedJobIds.has(j.job_id)) continue;
      const jNorm = normalizeThreadUrl(j.thread_url || (j.target && j.target.thread_url));
      const jTab = j.tab_id != null ? Number(j.tab_id) : (j.target && j.target.tab_id != null ? Number(j.target.tab_id) : null);
      const jCid = j.client_id || (j.target && j.target.client_id) || "";
      const canJump =
        (jTab != null && localTabIds.has(jTab) && (!jCid || !st.profileId || jCid === st.profileId)) ||
        (jNorm && localTabUrls.has(jNorm));
      const isCurrent = jobMatchesActiveTab(j, st.activeTab, st.profileId);
      const fallbackAlias = (j.target && j.target.alias) || j.tab_title || `临时会话 #${String(j.job_id || "").slice(0, 6)}`;
      rows.push({
        kind: "unbound_busy",
        alias: fallbackAlias,
        site: j.site || (j.target && j.target.site) || "?",
        modelLabel: j.model_label || j.expected_model || "",
        title: j.tab_title || j.thread_url || (j.target && j.target.thread_url) || "运行中会话",
        tabId: jTab,
        threadUrl: j.thread_url || (j.target && j.target.thread_url) || "",
        isCurrent,
        busyJob: j,
        lastTs: Number(j.created_at || nowSec),
        canJump,
      });
    }

    // Sort: 1) Busy+Current -> 2) Busy (newest first) -> 3) Current (idle) -> 4) Most recently used first
    rows.sort((a, b) => {
      const aBusy = a.busyJob ? 1 : 0;
      const bBusy = b.busyJob ? 1 : 0;
      if (aBusy !== bBusy) return bBusy - aBusy;
      const aCur = a.isCurrent ? 1 : 0;
      const bCur = b.isCurrent ? 1 : 0;
      if (aCur !== bCur) return bCur - aCur;
      if (a.lastTs !== b.lastTs) return b.lastTs - a.lastTs;
      return String(a.alias || "").localeCompare(String(b.alias || ""));
    });

    document.getElementById("bindCount").textContent = String(rawBindings.length);
    const busyCountPill = document.getElementById("busyCountPill");
    if (totalBusy > 0) {
      busyCountPill.textContent = `${totalBusy} 进行中`;
      busyCountPill.style.display = "inline-block";
    } else {
      busyCountPill.style.display = "none";
    }

    const list = document.getElementById("bindingsList");
    if (!rows.length) {
      list.textContent = "暂无绑定（打开 ChatGPT/Gemini 标签页后在上方一键绑定）";
      list.className = "muted";
    } else {
      list.className = "";
      list.innerHTML = "";
      for (const item of rows) {
        const row = document.createElement("div");
        const cls = ["binding-item"];
        if (item.busyJob) {
          cls.push("busy-active");
        } else if (item.isCurrent) {
          cls.push("current-match");
        }
        if (item.canJump) cls.push("clickable");
        row.className = cls.join(" ");

        const left = document.createElement("div");
        left.className = "item-left";
        if (item.canJump) {
          left.title = "点击跳转到该标签页";
          left.onclick = async () => {
            await chrome.runtime.sendMessage({
              type: "popup_focus_tab",
              tab_id: item.tabId,
              thread_url: item.threadUrl,
            });
          };
        }

        const topLine = document.createElement("div");
        topLine.className = "mono";
        const bold = document.createElement("b");
        bold.textContent = item.alias;
        topLine.appendChild(bold);
        topLine.appendChild(document.createTextNode(` (${item.site})`));

        if (item.busyJob) {
          const bp = document.createElement("span");
          bp.className = "busy-pill";
          bp.textContent = `BUSY · ${formatBusyStateLabel(item.busyJob)}`;
          topLine.appendChild(bp);
        }
        if (item.kind === "unbound_busy") {
          const up = document.createElement("span");
          up.className = "unbound-pill";
          up.textContent = "未绑定";
          topLine.appendChild(up);
        }
        if (item.isCurrent) {
          const badge = document.createElement("span");
          badge.className = "current-pill";
          badge.textContent = "当前对话";
          topLine.appendChild(badge);
        }

        const subLine = document.createElement("div");
        subLine.className = "muted";
        subLine.textContent = item.title;
        subLine.title = item.title;

        const metaLine = document.createElement("div");
        metaLine.className = "meta-line";
        const metaParts = [];
        if (item.modelLabel) metaParts.push(item.modelLabel);
        if (item.busyJob) {
          const ch = Number(item.busyJob.current_chars || 0);
          if (ch > 0) metaParts.push(`已输出 ${ch.toLocaleString()} 字`);
          const startStr = formatLastActivity(item.busyJob.created_at, nowSec);
          metaParts.push(`开始于 ${startStr}`);
          metaLine.title = [
            item.busyJob.phase_detail || "",
            item.busyJob.created_at ? `开始时间: ${formatExactTimestamp(item.busyJob.created_at)}` : "",
          ].filter(Boolean).join("\n");
        } else {
          metaParts.push(`上次 ${formatLastActivity(item.lastTs, nowSec)}`);
          if (item.lastTs) {
            metaLine.title = `上次活动: ${formatExactTimestamp(item.lastTs)}`;
          }
        }
        metaLine.textContent = metaParts.join(" · ");

        left.appendChild(topLine);
        left.appendChild(subLine);
        left.appendChild(metaLine);
        row.appendChild(left);

        if (item.kind === "bound") {
          const rm = document.createElement("button");
          rm.className = "danger";
          rm.textContent = "解绑";
          rm.onclick = async (ev) => {
            ev.stopPropagation();
            await chrome.runtime.sendMessage({ type: "popup_bind_alias", alias: item.alias, remove: true });
            setTimeout(refresh, 250);
          };
          row.appendChild(rm);
        } else if (item.canJump) {
          const jmp = document.createElement("button");
          jmp.className = "jump";
          jmp.textContent = "跳转";
          jmp.onclick = async (ev) => {
            ev.stopPropagation();
            await chrome.runtime.sendMessage({
              type: "popup_focus_tab",
              tab_id: item.tabId,
              thread_url: item.threadUrl,
            });
          };
          row.appendChild(jmp);
        }

        list.appendChild(row);
      }
    }
  } finally {
    refreshInFlight = false;
  }
}

document.getElementById("bindBtn").addEventListener("click", async () => {
  const alias = document.getElementById("aliasInput").value.trim();
  if (!alias || !currentState || !currentState.activeTab || !currentState.activeTab.site) return;
  const t = currentState.activeTab;
  await chrome.runtime.sendMessage({
    type: "popup_bind_alias",
    alias,
    site: t.site,
    tab_id: t.tab_id,
    thread_url: t.url,
    title: t.title,
  });
  document.getElementById("aliasInput").value = "";
  setTimeout(refresh, 300);
});

document.getElementById("testExtractBtn").addEventListener("click", async () => {
  if (!currentState || !currentState.activeTab) return;
  const pre = document.getElementById("extractPreview");
  pre.style.display = "block";
  pre.textContent = "提取中...";
  const res = await chrome.runtime.sendMessage({
    type: "popup_test_extract",
    tab_id: currentState.activeTab.tab_id,
  });
  if (res && res.ok) {
    pre.textContent = `[OK ${res.markdown.length} chars]\n` + res.markdown.slice(0, 600);
  } else {
    pre.textContent = `[FAIL] ${(res && (res.waiting_human || res.error)) || "unknown error"}`;
  }
});

document.getElementById("saveCfgBtn").addEventListener("click", async () => {
  const port = Number(document.getElementById("portInput").value) || 18765;
  const token = document.getElementById("tokenInput").value.trim();
  const stored = await chrome.storage.local.get(["token"]);
  await chrome.runtime.sendMessage({
    type: "popup_save_config",
    port,
    token: token || stored.token || "",
  });
  document.getElementById("tokenInput").value = "";
  setTimeout(refresh, 600);
});

refresh();
const liveRefreshTimer = setInterval(refresh, 3000);
window.addEventListener("unload", () => clearInterval(liveRefreshTimer));
