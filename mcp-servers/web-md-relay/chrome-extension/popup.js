let currentState = null;

async function refresh() {
  const st = await chrome.runtime.sendMessage({ type: "popup_get_state" });
  currentState = st;

  const pill = document.getElementById("connPill");
  if (st.connected) {
    pill.textContent = st.activeJobCount ? `BUSY (${st.activeJobCount})` : "ON";
    pill.className = "pill ok";
  } else {
    pill.textContent = st.hasToken ? "OFF" : "NO TOKEN";
    pill.className = "pill off";
  }

  document.getElementById("portInput").value = st.port || 18765;

  const activeCard = document.getElementById("activeCard");
  const activeInfo = document.getElementById("activeTabInfo");
  const tagStatus = document.getElementById("activeTabTagStatus");
  const aliasInput = document.getElementById("aliasInput");
  const bindBtn = document.getElementById("bindBtn");
  const testBtn = document.getElementById("testExtractBtn");
  const matchedAliases = Array.isArray(st.activeTabBindings) ? st.activeTabBindings : [];
  const matchedSet = new Set(matchedAliases);

  if (st.activeTab && st.activeTab.site) {
    activeInfo.textContent = `[${st.activeTab.site}] ${st.activeTab.title || st.activeTab.url}`;
    bindBtn.disabled = !st.connected;
    testBtn.disabled = false;
    tagStatus.style.display = "flex";
    tagStatus.innerHTML = "";
    if (matchedAliases.length > 0) {
      activeCard.classList.add("bound-active");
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
      aliasInput.placeholder = "已绑定（输入新别名可追加绑定）";
    } else {
      activeCard.classList.remove("bound-active");
      tagStatus.className = "status-row is-unbound";
      tagStatus.textContent = "○ 当前对话尚未添加标签";
      aliasInput.placeholder = "例如 myproj-code-gpt 或 thesis-paper-gemini";
    }
  } else {
    activeCard.classList.remove("bound-active");
    activeInfo.textContent = "当前标签页不是 ChatGPT 或 Gemini 网页";
    tagStatus.style.display = "none";
    bindBtn.disabled = true;
    testBtn.disabled = true;
  }

  const list = document.getElementById("bindingsList");
  const entries = Object.values(st.bindings || {});
  // Float current active tab's matched binding(s) to the top so user sees them immediately
  entries.sort((a, b) => {
    const aHit = matchedSet.has(a.alias) ? 1 : 0;
    const bHit = matchedSet.has(b.alias) ? 1 : 0;
    if (aHit !== bHit) return bHit - aHit;
    return String(a.alias || "").localeCompare(String(b.alias || ""));
  });
  document.getElementById("bindCount").textContent = String(entries.length);
  if (!entries.length) {
    list.textContent = "暂无绑定（打开 ChatGPT/Gemini 标签页后在上方一键绑定）";
    list.className = "muted";
  } else {
    list.className = "";
    list.innerHTML = "";
    for (const b of entries) {
      const isCurrent = matchedSet.has(b.alias);
      const row = document.createElement("div");
      row.className = isCurrent ? "binding-item current-match" : "binding-item";
      const left = document.createElement("div");
      const topLine = document.createElement("div");
      topLine.className = "mono";
      const bold = document.createElement("b");
      bold.textContent = b.alias || "";
      topLine.appendChild(bold);
      topLine.appendChild(document.createTextNode(` (${b.site || "?"})`));
      if (isCurrent) {
        const badge = document.createElement("span");
        badge.className = "current-pill";
        badge.textContent = "当前对话";
        topLine.appendChild(badge);
      }
      const subLine = document.createElement("div");
      subLine.className = "muted";
      subLine.textContent = b.title || b.thread_url || "";
      left.appendChild(topLine);
      left.appendChild(subLine);
      const rm = document.createElement("button");
      rm.className = "danger";
      rm.textContent = "解绑";
      rm.onclick = async () => {
        await chrome.runtime.sendMessage({ type: "popup_bind_alias", alias: b.alias, remove: true });
        setTimeout(refresh, 250);
      };
      row.appendChild(left);
      row.appendChild(rm);
      list.appendChild(row);
    }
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
