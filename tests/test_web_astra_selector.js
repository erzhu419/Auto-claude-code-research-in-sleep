// node tests/test_web_astra_selector.js
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const dir = path.join(__dirname, "../mcp-servers/web-md-relay/chrome-extension");
const source = name => fs.readFileSync(path.join(dir, name), "utf8");
const target = "6.3 Astra Pro";
const legacy = "6.2 Astra Pro";

// Drive the actual content message handler with local DOM fixtures. There is
// neither a network transport nor a running browser behind the fake Send button.
function page(active, rows = []) {
  let handle;
  const state = { active, sends: 0, open: false, buttons: true };
  const control = (innerText, click, role = "button") => ({
    tagName: "BUTTON", innerText, click,
    getAttribute(name) { return name === "role" ? role : null; },
    getBoundingClientRect: () => ({ width: 50, height: 14 }),
    closest: () => null, querySelectorAll: () => [],
  });
  const selector = control("", () => { state.open = true; });
  Object.defineProperty(selector, "innerText", { get: () => state.active });
  selector.getAttribute = k => k === "aria-label" ? state.aria : null;
  const menu = control("");
  menu.querySelectorAll = () => rows.map(label => control(label, () => {
    state.active = label === "Pro" ? state.active + " Pro" : label;
  }, "menuitemradio"));
  const composer = { ...control(""), tagName: "TEXTAREA", dispatchEvent(e) {
    if (e.type === "keydown") state.sends++;
    if (e.type === "input" && state.drift) state.active = legacy;
  }};
  const document = {
    body: control(""),
    querySelector: () => null,
    querySelectorAll(sel) {
      if (sel === "#prompt-textarea") return [composer];
      if (sel.includes("model-switcher-dropdown-button")) return [selector];
      if (sel.includes(".cdk-overlay-container") && state.open) return [menu];
      if (sel.includes("send-button") && state.buttons) return [control("", () => state.sends++)];
      return [];
    },
    dispatchEvent() { state.open = false; },
  };
  const ctx = vm.createContext({
    document, location: { hostname: "chatgpt.com", href: "https://chatgpt.com/" },
    chrome: { runtime: { onMessage: { addListener(fn) { handle = fn; } }, sendMessage(_, cb) { cb(); } } },
    window: { getComputedStyle: () => ({}), addEventListener() {} }, setInterval() {},
    Event, KeyboardEvent: Event, HTMLTextAreaElement: class {},
  });
  const scripts = JSON.parse(source("manifest.json")).content_scripts.find(s => s.js.includes("content.js"));
  for (const f of scripts.js) vm.runInContext(source(f), ctx);
  state.rpc = msg => new Promise(resolve => handle(msg, null, resolve));
  state.select = (model = target) => state.rpc({ action: "select_model", model, effort: "max" });
  state.submit = () => state.rpc({ action: "submit_turn", expected_model: target, prompt: "offline" });
  return state;
}

test("choose 6.3 Astra plus Pro over stale Pro and sibling families", async () => {
  const tab = page(legacy, [legacy, "6.3 Sol Pro", "GPT-6.3 Astra", "High", "Pro"]);
  const result = await tab.select();
  assert.equal(result.model_matches, true);
  assert.equal(result.afterModel, "GPT-6.3 Astra Pro");
  assert.equal((await tab.submit()).ok, true);
  assert.equal(tab.sends, 1);
  assert.equal((await tab.select(legacy)).afterModel, legacy);
});

test("detect a split accessible label and effort pill", async () => {
  const tab = page("Pro");
  tab.aria = "Model selector, current model is GPT-6.3 Astra";
  assert.equal((await tab.select()).ok, true);
  tab.aria = "选择 ChatGPT 模型，当前为 “6.2 Astra Pro”";
  tab.active = target;
  assert.equal((await tab.select()).ok, false);
});

test("an effort-only menu can raise the active Astra family to Pro", async () => {
  const tab = page("6.3 Astra", ["High", "Pro"]);
  assert.equal((await tab.select()).afterModel, target);
});

test("refuse unsupported or ambiguous models before submission", async () => {
  for (const label of [legacy, "6.30 Astra Pro", "6.3 Sol Pro", "6.3 Astra High", "6.3 Pro", ""]) {
    const tab = page(label, [legacy]);
    assert.equal((await tab.select()).ok, false, label);
    assert.equal((await tab.submit()).error_code, "model_mismatch", label);
    assert.equal(tab.sends, 0);
  }
});

test("late drift blocks both button and keyboard submission", async () => {
  for (const buttons of [true, false]) {
    const tab = page(target);
    tab.drift = true;
    tab.buttons = buttons;
    assert.equal((await tab.submit()).error_code, "model_mismatch");
    assert.equal(tab.sends, 0);
  }
});

test("worker checks content capability and reselects stale tabs before staging", async () => {
  const event = { addListener() {} };
  const sent = [], events = [];
  let supported = false, model = legacy;
  const worker = vm.createContext({
    importScripts: file => vm.runInContext(source(file), worker),
    chrome: {
      alarms: { create() {}, onAlarm: event },
      runtime: { onMessage: event, onStartup: event, onInstalled: event },
      storage: { local: { get: () => new Promise(() => {}) } },
      tabs: {
        onUpdated: event, onActivated: event, onRemoved: event, update() {},
        async sendMessage(_, msg) {
          if (msg.action === "ping") return { ok: true, site: "chatgpt", astra_pro_guard: supported };
          if (msg.action === "check_state") return { model_label: legacy };
          if (msg.action === "select_model") return { afterModel: model };
          sent.push(msg);
          return { ok: false, error_code: "test_stop" };
        },
      },
    },
  });
  vm.runInContext(source("background.js"), worker);
  worker.sendWS = msg => events.push(msg);
  worker.resolveTargetTab = async () => ({ tab_id: 12, site: "chatgpt" });
  worker.refreshBadgeForJobs = () => {};
  const run = () => worker.runRelayJob({ job_id: 1, expected_model: target, target: { tab_id: 12 } });
  await run();
  assert.equal(events.at(-1).error_code, "model_guard_unavailable");
  supported = true;
  await run();
  assert.equal(events.at(-1).error_code, "model_mismatch");
  assert.equal(sent.length, 0);
  model = target;
  await run();
  assert.equal(sent.length, 1);
  assert.equal(sent[0].action, "submit_turn");
  assert.equal(sent[0].expected_model, target);
});
