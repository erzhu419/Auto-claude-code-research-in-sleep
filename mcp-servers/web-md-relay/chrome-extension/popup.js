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

  const activeInfo = document.getElementById("activeTabInfo");
  const bindBtn = document.getElementById("bindBtn");
  const testBtn = document.getElementById("testExtractBtn");
  if (st.activeTab && st.activeTab.site) {
    activeInfo.textContent = `[${st.activeTab.site}] ${st.activeTab.title || st.activeTab.url}`;
    bindBtn.disabled = !st.connected;
    testBtn.disabled = false;
  } else {
    activeInfo.textContent = "当前标签页不是 ChatGPT 或 Gemini 网页";
    bindBtn.disabled = true;
    testBtn.disabled = true;
  }

  const list = document.getElementById("bindingsList");
  const entries = Object.values(st.bindings || {});
  document.getElementById("bindCount").textContent = String(entries.length);
  if (!entries.length) {
    list.textContent = "暂无绑定（打开 ChatGPT/Gemini 标签页后在上方一键绑定）";
    list.className = "muted";
  } else {
    list.className = "";
    list.innerHTML = "";
    for (const b of entries) {
      const row = document.createElement("div");
      row.className = "binding-item";
      const left = document.createElement("div");
      const topLine = document.createElement("div");
      topLine.className = "mono";
      const bold = document.createElement("b");
      bold.textContent = b.alias || "";
      topLine.appendChild(bold);
      topLine.appendChild(document.createTextNode(` (${b.site || "?"})`));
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
