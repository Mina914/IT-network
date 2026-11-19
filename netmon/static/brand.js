/* Theme (light/dark), compact mode and company branding. Runs before the page script. */
(() => {
  "use strict";
  const get = (k, d) => { try { const v = localStorage.getItem(k); return v === null ? d : v; } catch { return d; } };
  const root = document.documentElement;
  root.dataset.theme = get("netmon.theme", "dark");
  if (get("netmon.compact", "0") === "1") document.addEventListener("DOMContentLoaded", () => document.body.classList.add("compact"));

  const hexRgb = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16));
  const ink = (h) => { const [r, g, b] = hexRgb(h).map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.45 ? "#0f172a" : "#ffffff"; };

  window.NetMonBrand = fetch("/api/branding").then((r) => r.json()).then((b) => {
    const set = (id, v) => { const el = document.getElementById(id); if (el && v) el.textContent = v; };
    const apply = () => {
      set("brandName", b.name);
      set("brandSub", b.subtitle);
      if (b.has_logo) {
        const el = document.getElementById("brandLogo");
        if (el) { const img = new Image(); img.src = "/brand/logo"; img.alt = b.name; img.className = "brand-logo"; el.replaceWith(img); }
      }
      document.title = document.title.replace("NetMon", b.name);
    };
    if (/^#[0-9a-fA-F]{6}$/.test(b.accent || "")) {
      const [r, g, bl] = hexRgb(b.accent);
      for (const [k, v] of [["--accent", b.accent], ["--primary", b.accent], ["--primary-hover", b.accent],
        ["--primary-ink", ink(b.accent)], ["--accent-soft", `rgba(${r},${g},${bl},.15)`],
        ["--accent-soft2", `rgba(${r},${g},${bl},.18)`], ["--row-sel", `rgba(${r},${g},${bl},.12)`],
        ["--seg-active", `rgba(${r},${g},${bl},.18)`]]) root.style.setProperty(k, v);
    }
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", apply); else apply();
    return b;
  }).catch(() => ({ name: "NetMon" }));
})();
