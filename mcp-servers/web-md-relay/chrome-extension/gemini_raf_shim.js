(() => {
  if (window.__ARIS_RAF_SHIM_V1__) return;
  window.__ARIS_RAF_SHIM_V1__ = true;

  const origRAF = window.requestAnimationFrame.bind(window);
  const origCAF = window.cancelAnimationFrame.bind(window);
  const hiddenDesc = Object.getOwnPropertyDescriptor(Document.prototype, "hidden");
  const visDesc = Object.getOwnPropertyDescriptor(Document.prototype, "visibilityState");

  const isPumpActive = () =>
    Boolean(document.documentElement && document.documentElement.getAttribute("data-aris-raf-pump") === "1");

  const isNativelyHidden = () => {
    try {
      return Boolean(hiddenDesc && hiddenDesc.get ? hiddenDesc.get.call(document) : false);
    } catch (_e) {
      return false;
    }
  };

  try {
    if (hiddenDesc && hiddenDesc.configurable) {
      Object.defineProperty(Document.prototype, "hidden", {
        configurable: true,
        enumerable: hiddenDesc.enumerable,
        get() {
          if (isPumpActive()) return false;
          return hiddenDesc.get ? hiddenDesc.get.call(this) : false;
        },
      });
    }
  } catch (_e) {}

  try {
    if (visDesc && visDesc.configurable) {
      Object.defineProperty(Document.prototype, "visibilityState", {
        configurable: true,
        enumerable: visDesc.enumerable,
        get() {
          if (isPumpActive()) return "visible";
          return visDesc.get ? visDesc.get.call(this) : "visible";
        },
      });
    }
  } catch (_e) {}

  const pending = new Map();
  const MAX_PENDING = 512;
  let nextHandle = 100000000;
  window.__ARIS_RAF_FLUSHED_COUNT__ = 0;

  function fireEntry(id, ts) {
    const entry = pending.get(id);
    if (!entry || entry.fired) return;
    entry.fired = true;
    pending.delete(id);
    if (entry.timerId) {
      try { clearTimeout(entry.timerId); } catch (_e) {}
      entry.timerId = 0;
    }
    if (entry.origId) {
      try { origCAF(entry.origId); } catch (_e) {}
      entry.origId = 0;
    }
    window.__ARIS_RAF_FLUSHED_COUNT__ = (window.__ARIS_RAF_FLUSHED_COUNT__ || 0) + 1;
    try {
      entry.cb(ts);
    } catch (err) {
      setTimeout(() => { throw err; }, 0);
    }
  }

  function flushPending() {
    if (!pending.size) return 0;
    // Snapshot current frame keys only so recursive rAF loops advance 1 frame per flush
    const ids = Array.from(pending.keys());
    const now = typeof performance !== "undefined" && performance.now ? performance.now() : Date.now();
    let count = 0;
    for (const id of ids) {
      if (pending.has(id)) {
        fireEntry(id, now);
        count += 1;
      }
    }
    return count;
  }

  window.requestAnimationFrame = function arisRequestAnimationFrame(cb) {
    if (typeof cb !== "function") {
      return origRAF(cb);
    }
    const pumping = isPumpActive();
    if (!pumping && !isNativelyHidden()) {
      // Zero-overhead native pass-through for visible foreground tabs
      return origRAF(cb);
    }
    const id = nextHandle++;
    if (pending.size >= MAX_PENDING) {
      const oldestKey = pending.keys().next().value;
      if (oldestKey !== undefined) {
        const old = pending.get(oldestKey);
        if (old) {
          old.fired = true;
          if (old.timerId) try { clearTimeout(old.timerId); } catch (_e) {}
          if (old.origId) try { origCAF(old.origId); } catch (_e) {}
        }
        pending.delete(oldestKey);
      }
    }
    const entry = { cb, fired: false, origId: 0, timerId: 0 };
    pending.set(id, entry);
    try {
      entry.origId = origRAF((ts) => fireEntry(id, ts));
    } catch (_e) {}
    if (pumping) {
      entry.timerId = setTimeout(() => {
        const now = typeof performance !== "undefined" && performance.now ? performance.now() : Date.now();
        fireEntry(id, now);
      }, 16);
    }
    return id;
  };

  window.cancelAnimationFrame = function arisCancelAnimationFrame(id) {
    const entry = pending.get(id);
    if (entry) {
      entry.fired = true;
      pending.delete(id);
      if (entry.timerId) try { clearTimeout(entry.timerId); } catch (_e) {}
      if (entry.origId) try { origCAF(entry.origId); } catch (_e) {}
      return;
    }
    return origCAF(id);
  };

  window.__arisRafPumpFlush = flushPending;
  window.__arisRafPendingCount = () => pending.size;

  window.addEventListener("aris-raf-pump-on", () => {
    try {
      document.dispatchEvent(new Event("visibilitychange"));
    } catch (_e) {}
    flushPending();
  });

  window.addEventListener("aris-raf-flush", () => {
    flushPending();
  });
})();
