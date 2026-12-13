/* Shared by the service worker and the isolated content script. A model menu
 * row is a candidate; only the active selector can confirm the requested Pro. */
globalThis.ArisAstraPro = (() => {
  function normalize(value) {
    return String(value || "").normalize("NFKC").toLowerCase()
      .replace(/\b(?:chat)?gpt[\s_-]*/g, "")
      .replace(/\b(\d+)[-_](\d+)(?!\d)/g, "$1.$2")
      .replace(/[-_()\s]+/g, " ").trim();
  }

  function version(target) {
    return normalize(target).match(/^(\d+\.\d+)\s+astra\s+pro\b/)?.[1] || null;
  }

  function compatible(label, wanted) {
    const versions = label.match(/\d+(?:\.\d+)*/g) || [];
    return Boolean(wanted && versions.length && versions.every((v) => v === wanted)) &&
      !/\b(?:sol|luna|terra|instant|mini|auto)\b/.test(label);
  }

  function hasFamily(label, target) {
    const wanted = version(target);
    const active = normalize(label);
    return compatible(active, wanted) && (active === wanted || active.startsWith(wanted + " astra"));
  }

  function matches(label, target) {
    const active = normalize(label);
    return hasFamily(active, target) && /^\d+\.\d+ astra pro\b/.test(active) &&
      !/(?:\b(?:low|medium|high|standard|light)\b|低|中|(?<!最)高)/.test(active);
  }

  function menuScore(item, target) {
    const wanted = version(target);
    const title = normalize((item.el?.innerText || item.text || "").split("\n")[0]);
    const aria = normalize(item.ariaLabel);
    if (!compatible(title + " " + aria, wanted)) return -1;
    // Some menus list the base family and expose Pro as a separate effort.
    if ([title, aria].some((s) => matches(s, target))) return 100;
    if ([title, aria].includes(wanted + " astra")) return 90;
    if ([title, aria].includes(wanted)) return 70;
    return -1;
  }

  return { version, matches, hasFamily, menuScore };
})();
