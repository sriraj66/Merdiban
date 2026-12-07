/* Shared: Ctrl+K command palette, F2 company switch, small helpers. */
(function () {
  "use strict";

  const M = (window.Merdiban = window.Merdiban || {});

  M.csrf = function () {
    const m = document.cookie.match(/csrftoken=([^;]+)/);
    return m ? m[1] : "";
  };

  M.json = async function (url, body) {
    const opts = body === undefined ? {} : {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": M.csrf() },
      body: JSON.stringify(body),
    };
    const resp = await fetch(url, opts);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw Object.assign(new Error(data.error || resp.statusText), { data });
    return data;
  };

  M.esc = function (s) {
    return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  };

  /**
   * Generic searchable list modal (used by Ctrl+K, customer search, item search).
   * fetcher(q) -> Promise<[{label, sub, value}]>; resolves with the chosen value or null.
   */
  M.picker = function ({ title, placeholder, fetcher, initial = "" }) {
    return new Promise((resolve) => {
      const back = document.createElement("div");
      back.className = "modal-back open";
      back.innerHTML = `<div class="modal palette" role="dialog" aria-modal="true" aria-label="${M.esc(title)}">
          <header>${M.esc(title)}</header>
          <input type="search" placeholder="${M.esc(placeholder || "Type to search…")}" aria-label="Search" autocomplete="off">
          <ul class="results" role="listbox"></ul>
          <footer class="muted" style="justify-content:flex-start"><span><kbd>↑</kbd> <kbd>↓</kbd> move</span>
          <span><kbd>Enter</kbd> choose</span><span><kbd>Esc</kbd> close</span></footer></div>`;
      document.body.appendChild(back);
      const input = back.querySelector("input");
      const list = back.querySelector(".results");
      let items = [], sel = 0, timer = null, seq = 0;

      function render() {
        if (!items.length) { list.innerHTML = `<li class="empty">No match</li>`; return; }
        // results may carry a "group" (Menus, Ledgers, Items…): a heading starts each group
        let last = null;
        list.innerHTML = items.map((it, i) => {
          const head = it.group !== undefined && it.group !== last && it.group
            ? `<li class="group" role="presentation">${M.esc(it.group)}</li>` : "";
          last = it.group;
          return head + `<li role="option" data-i="${i}" class="${i === sel ? "sel" : ""}${it.all ? " all" : ""}" aria-selected="${i === sel}">
             <span>${M.esc(it.label)}</span><span class="sub">${M.esc(it.sub || "")}</span></li>`;
        }).join("");
        const el = list.querySelector(".sel");
        if (el) el.scrollIntoView({ block: "nearest" });
      }
      async function load() {
        const my = ++seq;
        const res = await fetcher(input.value.trim()).catch(() => []);
        if (my !== seq) return;
        items = res; sel = 0; render();
      }
      function close(value) { back.remove(); resolve(value); }

      input.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(load, 120); });
      input.addEventListener("keydown", (e) => {
        if (e.key === "ArrowDown") { sel = Math.min(sel + 1, items.length - 1); render(); e.preventDefault(); }
        else if (e.key === "ArrowUp") { sel = Math.max(sel - 1, 0); render(); e.preventDefault(); }
        else if (e.key === "Enter") {
          // stop here: the same Enter must not also reach whatever opens next (e.g. the new-customer form)
          e.preventDefault(); e.stopPropagation();
          if (items[sel]) close(items[sel].value);
        }
        else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(null); }
      });
      list.addEventListener("click", (e) => {
        const li = e.target.closest("li[data-i]");
        if (li) close(items[+li.dataset.i].value);
      });
      back.addEventListener("mousedown", (e) => { if (e.target === back) close(null); });
      input.value = initial;
      input.focus();
      load();
    });
  };

  async function openPalette(initial) {
    const url = document.body.dataset.searchUrl;
    if (!url || document.querySelector(".modal-back.open")) return;
    const value = await M.picker({
      title: "Search everything  (Ctrl+K)",
      placeholder: "Menu, customer / supplier, mobile, item, bill number, amount…",
      initial: typeof initial === "string" ? initial : "",
      fetcher: (q) => M.json(`${url}?q=${encodeURIComponent(q)}`).then((r) => r.results),
    });
    if (value) window.location.href = value;
  }
  M.openPalette = openPalette;

  document.addEventListener("click", (e) => {
    if (e.target.closest("[data-open-search]")) { e.preventDefault(); openPalette(); }
  });
  document.addEventListener("keydown", (e) => {
    const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName) || e.target.isContentEditable;
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); openPalette(); }
    else if (e.key === "/" && !typing && !e.ctrlKey && !e.altKey) { e.preventDefault(); openPalette(); }
    else if (e.key === "F2" && document.body.dataset.companyUrl) {
      e.preventDefault(); window.location.href = document.body.dataset.companyUrl;
    }
  });

  // Light / dark mode: follows the computer's setting until the toggle is used, then remembered per browser.
  M.theme = function () {
    const set = document.documentElement.dataset.theme;
    if (set === "light" || set === "dark") return set;
    return window.matchMedia && matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  };
  document.addEventListener("click", (e) => {
    if (!e.target.closest("#theme-toggle")) return;
    const next = M.theme() === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem("merdiban-theme", next); } catch (err) { /* not remembered */ }
    document.dispatchEvent(new CustomEvent("merdiban:theme", { detail: next }));
  });

  // Remember zoom per browser (Ctrl +/-) — users can make everything bigger.
  try {
    const z = localStorage.getItem("merdiban-zoom");
    if (z) document.documentElement.style.fontSize = z;
    document.addEventListener("keydown", (e) => {
      if (!e.ctrlKey || !["=", "+", "-"].includes(e.key)) return;
      e.preventDefault();
      const cur = parseFloat(getComputedStyle(document.documentElement).fontSize);
      const next = Math.min(28, Math.max(14, cur + (e.key === "-" ? -1 : 1))) + "px";
      document.documentElement.style.fontSize = next;
      localStorage.setItem("merdiban-zoom", next);
    });
  } catch (err) { /* storage blocked: zoom just isn't remembered */ }
})();
