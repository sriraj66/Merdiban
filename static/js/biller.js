/* Billing screen. The server (local Biller, 127.0.0.1) does all the maths via /api/preview,
   so the screen always shows exactly what will be saved. */
(function () {
  "use strict";
  const M = window.Merdiban;
  const root = document.getElementById("bill");
  const urls = JSON.parse(root.dataset.urls);
  const $ = (id) => document.getElementById(id);
  const VTYPE = root.dataset.vtype;
  // PURCHASE = the party is a supplier (purchase, purchase return); STOCK_IN = goods come in
  const PURCHASE = VTYPE === "PURCHASE" || VTYPE === "PURCHASE_RETURN";
  const STOCK_IN = VTYPE === "PURCHASE" || VTYPE === "SALE_RETURN";
  const RETURN = VTYPE === "SALE_RETURN" || VTYPE === "PURCHASE_RETURN";
  const NEW_TITLE = root.dataset.newTitle;
  const EWAY_LIMIT = Number(root.dataset.ewayLimit || 0);
  const WARN_COST = root.dataset.warnCost === "1";
  const val = (id) => { const el = document.getElementById(id); return el ? el.value : ""; };
  const setVal = (id, v) => { const el = document.getElementById(id); if (el) el.value = v || ""; };
  const NOBODY = PURCHASE ? "Cash purchase" : "Cash bill";
  const NOBODY_INFO = PURCHASE ? "no supplier selected" : "walk-in · no customer";

  const state = {
    editId: null,
    againstId: null,        // return: the original bill
    party: null,            // {id, name, ...} or null = cash bill
    lines: [],              // [{item_id, code, name, qty, rate|null, rate1|null, stock_override, stock_seen}]
    preview: null,          // last server preview
    payments: null,         // null = all cash; else {cash, bank, credit, ledger_id, reference}
    current: null,          // item fetched in the entry row
    editingIndex: null,     // line being changed in the entry row
    selected: null,         // selected line index (keyboard)
    busy: false,
    savingCustomer: false,
  };
  let previewSeq = 0, previewing = Promise.resolve();

  const fmt = (n) => Number(n || 0).toFixed(2);
  // Quantities are kept to 3 decimals like the database. Do stock maths in whole thousandths so
  // 3.3 − 1.1 − 2.2 is exactly 0, not -4.44e-16 (which falsely said "stock not enough").
  const K = (x) => Math.round(Number(x || 0) * 1000);
  const unK = (k) => k / 1000;
  const qtyFmt = (n) => String(unK(K(n)));
  const todayISO = () => { const d = new Date(); d.setMinutes(d.getMinutes() - d.getTimezoneOffset()); return d.toISOString().slice(0, 10); };
  const anyModalOpen = () => !!document.querySelector(".modal-back.open");

  // ------------------------------------------------------------------ header controls
  $("include-tax").checked = root.dataset.includeTax === "1";
  $("round-off").checked = root.dataset.roundOff === "1";
  $("include-tax").addEventListener("change", refresh);
  $("round-off").addEventListener("change", refresh);
  if ($("estimate")) $("estimate").addEventListener("change", () => { $("bill-no").textContent = $("estimate").checked ? "New estimate" : NEW_TITLE; });
  $("cust-btn").addEventListener("click", pickCustomer);

  function showError(msg) {
    const box = $("bill-error");
    box.textContent = msg || "";
    box.hidden = !msg;
  }
  function toast(msg) {
    const t = $("toast");
    t.textContent = msg; t.hidden = false;
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => { t.hidden = true; }, 3500);
  }

  function payload() {
    const p = state.payments;
    const payments = p ? [
      { mode: "CASH", amount: p.cash || "0" },
      { mode: "BANK", amount: p.bank || "0", ledger_id: p.ledger_id, reference: p.reference },
      { mode: "CREDIT", amount: p.credit || "0" },
    ] : [];
    return {
      vtype: VTYPE,
      edit_id: state.editId,
      supplier_invoice_no: val("sup-inv-no"),
      supplier_invoice_date: val("sup-inv-date"),
      discount: val("t-disc-in"), other_charges: val("t-other-in"),
      vehicle_no: val("vehicle-no"), eway_bill_no: val("eway-no"), tcs_amount: val("t-tcs-in"),
      is_estimate: !!(document.getElementById("estimate") && document.getElementById("estimate").checked),
      against_id: state.againstId,
      date: $("bill-date").value,
      party_id: state.party ? state.party.id : null,
      include_tax: $("include-tax").checked,
      round_off: $("round-off").checked,
      lines: state.lines.map((l) => ({ item_id: l.item_id, qty: l.qty, rate: l.rate, rate1: l.rate1,
                                       rule: l.rule, frozen: !!l.frozen,
                                       stock_override: l.stock_override, stock_seen: l.stock_seen })),
      payments,
    };
  }

  // ------------------------------------------------------------------ render
  function refresh() {
    const my = ++previewSeq;
    previewing = (async () => {
      showError("");
      if (!state.lines.length) { state.preview = null; render(); return; }
      try {
        const pv = await M.json(urls.preview, payload());
        if (my !== previewSeq) return;  // an older answer arriving late must not overwrite a newer one
        state.preview = pv;
      } catch (e) {
        if (my !== previewSeq) return;
        state.preview = null;  // never show old totals against new lines
        showError(e.message);
      }
      checkPayments();
      render();
    })();
    return previewing;
  }

  /** A payment split made for another total is no longer valid: back to all cash, and say so. */
  function checkPayments() {
    const p = state.payments;
    if (!p || !state.preview) return;
    const paid = (Number(p.cash) || 0) + (Number(p.bank) || 0) + (Number(p.credit) || 0);
    if (Math.abs(paid - Number(state.preview.totals.total)) >= 0.005) {
      if (RETURN && !Number(p.cash) && !Number(p.bank)) {  // all adjusted in their account: follow the new total
        p.credit = fmt(state.preview.totals.total);
        return;
      }
      state.payments = null;
      toast("Total changed — payment set back to all cash. Press F8 to split again.");
    }
  }

  function render() {
    const pv = state.preview;
    const body = $("lines");
    const used = {};  // running qty per item down the bill
    body.innerHTML = state.lines.map((l, i) => {
      const s = pv && pv.lines[i];
      used[l.item_id] = (used[l.item_id] || 0) + K(l.qty);
      // stock left after this line (sale takes away, purchase adds), in thousandths
      const stock = s ? unK(K(s.stock) + (STOCK_IN ? 1 : -1) * used[l.item_id]) : null;
      return `<tr data-i="${i}" class="${i === state.selected ? "sel" : ""}">
        <td class="num">${i + 1}</td><td>${M.esc(l.code)}</td>
        <td>${M.esc(l.name)} ${s ? `<span class="tag">${M.esc(s.rule)}</span>` : ""}${l.stock_override ? ' <span class="tag warn">stock override</span>' : ""}</td>
        <td class="num">${s ? Number(s.gst_pct) : ""}</td><td class="num">${qtyFmt(l.qty)}</td>
        <td class="num">${s ? fmt(s.rate) : ""}</td><td class="num">${s ? fmt(s.rate1) : ""}</td>
        <td class="num"><strong>${s ? fmt(s.amount) : ""}</strong></td>
        <td class="num ${!STOCK_IN && stock !== null && stock < 0 ? "neg" : ""}">${stock === null ? "" : qtyFmt(stock)}</td>
        <td><button class="x" type="button" data-del="${i}" aria-label="Remove line ${i + 1}">✕</button></td></tr>`;
    }).join("");
    $("entry-sno").textContent = state.editingIndex !== null ? state.editingIndex + 1 : state.lines.length + 1;
    const t = pv ? pv.totals : { taxable: 0, cgst: 0, sgst: 0, igst: 0, round_off: 0, total: 0 };
    $("t-taxable").textContent = fmt(t.taxable);
    $("t-cgst").textContent = fmt(t.cgst);
    $("t-sgst").textContent = fmt(t.sgst);
    $("t-igst").textContent = fmt(t.igst);
    $("t-round").textContent = fmt(t.round_off);
    if ($("row-tcs")) { $("row-tcs").hidden = !Number(t.tcs_amount); $("t-tcs").textContent = fmt(t.tcs_amount); }
    if (pv && $("t-disc-in") && document.activeElement !== $("t-disc-in") && Number(t.discount)) $("t-disc-in").value = fmt(t.discount);
    $("t-total").textContent = fmt(t.total);
    const inter = pv && pv.inter_state;
    $("row-igst").hidden = !inter; $("row-cgst").hidden = !!inter; $("row-sgst").hidden = !!inter;
    renderPaySummary();
  }

  function renderPaySummary() {
    const p = state.payments;
    const PAYWORD = RETURN ? "Refund: " : "Payment: ";
    if (!p) { $("pay-summary").textContent = PAYWORD + "all cash"; return; }
    const parts = [["Cash", p.cash], ["Bank", p.bank], ["Credit", p.credit]].filter((x) => Number(x[1]) > 0)
      .map((x) => `${x[0]} ₹${fmt(x[1])}`);
    $("pay-summary").textContent = PAYWORD + (parts.join(" + ") || "—");
  }

  $("lines").addEventListener("click", (e) => {
    const del = e.target.closest("[data-del]");
    if (del) { removeLine(+del.dataset.del); return; }
    const tr = e.target.closest("tr[data-i]");
    if (tr) editLine(+tr.dataset.i);
  });

  // ------------------------------------------------------------------ customer
  async function pickCustomer() {
    const v = await M.picker({
      title: (PURCHASE ? "Supplier" : "Customer") + "  (F3)  —  type name / mobile / code",
      placeholder: "Name, mobile, code or city…  (+ to add new)",
      fetcher: async (q) => {
        if (q === "+") return [{ label: `➕ Add new ${PURCHASE ? "supplier" : "customer"}`, sub: "", value: "__new__" }];
        const r = await M.json(`${urls.parties}?q=${encodeURIComponent(q)}`);
        return r.results.map((x) => (x.value === null ? { ...x, label: NOBODY, value: "__cash__" } : x))
          .concat(q ? [{ label: `➕ Add new ${PURCHASE ? "supplier" : "customer"}`, sub: q, value: "__new__:" + q }] : []);
      },
    });
    if (v === null) { $("e-code").focus(); return; }
    if (typeof v === "string" && v.startsWith("__new__")) { newCustomer(v.split(":").slice(1).join(":")); return; }
    setParty(v === "__cash__" ? null : v);
    $("e-code").focus();
  }

  function showParty(p) {
    $("cust-name").textContent = p ? p.name : NOBODY;
    $("cust-info").textContent = p
      ? [p.mobile, p.city, p.group && `group: ${p.group}`, p.balance !== null && p.balance !== undefined ? `balance ₹${p.balance} (as of ${p.balance_as_of})` : "no balance info"].filter(Boolean).join(" · ")
      : NOBODY_INFO;
  }

  function setParty(p) {
    state.party = p;
    showParty(p);
    // prices may change with the customer
    state.lines.forEach((l) => { if (!l.manualRate) { l.rate = null; l.rate1 = null; } });
    refresh();
  }

  function newCustomer(prefill) {
    const modal = $("cust-modal");
    const isMobile = /^\d{6,}$/.test(prefill || "");
    $("n-name").value = isMobile ? "" : (prefill || "");
    $("n-mobile").value = isMobile ? prefill : "";
    ["n-city", "n-gstin", "n-addr"].forEach((id) => { $(id).value = ""; });
    $("n-error").hidden = true;
    openModal(modal, $("n-name"));
  }
  $("n-save").addEventListener("click", saveCustomer);
  async function saveCustomer() {
    if (state.savingCustomer) return;  // Enter pressed twice must not create the customer twice
    state.savingCustomer = true; $("n-save").disabled = true;
    try {
      const r = await M.json(urls.party, { name: $("n-name").value, mobile: $("n-mobile").value, city: $("n-city").value,
                                           gstin: $("n-gstin").value, address1: $("n-addr").value, supplier: PURCHASE });
      closeModal($("cust-modal"));
      setParty(r.party);
      if (r.existing) toast(`Mobile already belongs to ${r.party.name} — selected`);
      $("e-code").focus();
    } catch (e) {
      $("n-error").textContent = e.message; $("n-error").hidden = false; $("n-name").focus();
    } finally {
      state.savingCustomer = false; $("n-save").disabled = false;
    }
  }

  // ------------------------------------------------------------------ entry row
  const code = $("e-code"), qty = $("e-qty"), rate = $("e-rate"), rate1 = $("e-rate1");
  let rateSrc = null;  // which box the biller typed in last: "rate" (with tax) or "rate1" (without tax)

  function clearEntry() {
    state.current = null; state.editingIndex = null;
    code.value = ""; qty.value = ""; rate.value = ""; rate1.value = ""; rateSrc = null;
    $("e-name").textContent = "Type a code, part no or name · F4 to search"; $("e-name").className = "muted";
    $("e-avail").hidden = true;
    $("e-gst").textContent = ""; $("e-stock").textContent = "";
    $("entry-sno").textContent = state.lines.length + 1;
    hideSuggest();
  }

  // ------------------------------------------------------------------ availability
  const LOW_STOCK = 10;  // "only N left" below this

  /** Badge text + colour for what can still be billed. `after` = stock left after the qty being typed. */
  function availHtml(avail, uom, after) {
    const u = M.esc(uom || "");
    let cls, text;
    if (STOCK_IN) { cls = "info"; text = `In stock: ${qtyFmt(avail)} ${u}`; }
    else if (avail <= 0) { cls = "out"; text = `Out of stock${avail < 0 ? ` (${qtyFmt(avail)})` : ""}`; }
    else if (avail < LOW_STOCK) { cls = "low"; text = `Only ${qtyFmt(avail)} ${u} left`; }
    else { cls = "ok"; text = `Available: ${qtyFmt(avail)} ${u}`; }
    let tail = "";
    if (after !== null && after !== undefined) {
      const label = STOCK_IN ? "after this entry" : "after this line";
      tail = ` <span class="after ${!STOCK_IN && after < 0 ? "neg" : ""}">· ${label}: ${qtyFmt(after)}</span>`;
    }
    return { cls, html: text + tail };
  }

  function showAvail(avail, uom, after) {
    const el = $("e-avail"), a = availHtml(avail, uom, after);
    // billing more than is available: the whole badge turns red, not just the "after" part
    const cls = !STOCK_IN && after !== null && after !== undefined && after < 0 ? "out" : a.cls;
    el.className = "avail " + cls; el.innerHTML = a.html; el.hidden = false;
  }

  function currentAvail() {
    return state.current ? unK(K(state.current.stock) - otherQtyK(state.current.id, state.editingIndex)) : null;
  }

  function refreshAvail() {
    const item = state.current;
    if (!item) return;
    const avail = currentAvail();
    const q = K(qty.value);
    showAvail(avail, item.uom, q > 0 ? unK(K(avail) + (STOCK_IN ? q : -q)) : null);
  }

  // ------------------------------------------------------------------ live suggestions under the code box
  const sugg = $("code-suggest");
  let suggItems = [], suggSel = -1, suggSeq = 0, suggTimer = null;

  function hideSuggest() { sugg.hidden = true; suggItems = []; suggSel = -1; }

  function placeSuggest() {
    const r = code.getBoundingClientRect();
    sugg.style.left = `${Math.max(8, r.left)}px`;
    sugg.style.top = `${r.bottom + 4}px`;
  }

  function renderSuggest() {
    if (!suggItems.length || document.activeElement !== code) { sugg.hidden = true; return; }
    sugg.innerHTML = suggItems.map((it, i) => {
      const avail = unK(K(it.stock) - otherQtyK(it.id, state.editingIndex));
      const a = availHtml(avail, it.uom, null);
      return `<li role="option" data-i="${i}" class="${i === suggSel ? "sel" : ""}" aria-selected="${i === suggSel}">
        <span class="c">${M.esc(it.code)}</span><span class="n">${M.esc(it.name)}</span>
        <span class="avail ${a.cls}">${a.html}</span></li>`;
    }).join("");
    placeSuggest();
    sugg.hidden = false;
    const el = sugg.querySelector(".sel");
    if (el) el.scrollIntoView({ block: "nearest" });
  }

  async function liveLookup() {
    const q = code.value.trim();
    const my = ++suggSeq;
    if (!q) { resetEntryItem(); hideSuggest(); return; }
    const edit = state.editId ? `&edit=${state.editId}` : "";
    const r = await M.json(`${urls.items}?q=${encodeURIComponent(q)}&limit=8${edit}`).catch(() => null);
    if (my !== suggSeq || !r) return;
    suggItems = r.results; suggSel = -1;
    // exact code / part no: show the item and its stock in the entry row right away
    const exact = suggItems.find((x) => x.exact);
    if (exact) {
      $("e-name").textContent = exact.name; $("e-name").className = "";
      showAvail(unK(K(exact.stock) - otherQtyK(exact.id, state.editingIndex)), exact.uom, null);
      suggSel = suggItems.indexOf(exact);
    } else if (!state.current) {
      $("e-name").textContent = suggItems.length ? `${suggItems.length} match${suggItems.length > 1 ? "es" : ""} — ↓ to choose`
                                                 : "No item with this code — F4 to search";
      $("e-name").className = "muted"; $("e-avail").hidden = true;
    }
    renderSuggest();
  }

  /** The code box changed: wipe the previous item's name, stock badge, GST and rates. */
  function resetEntryItem() {
    state.current = null;
    $("e-name").textContent = "Type a code, part no or name · F4 to search"; $("e-name").className = "muted";
    $("e-avail").hidden = true;
    $("e-gst").textContent = ""; $("e-stock").textContent = "";
    rate.value = ""; rate1.value = ""; rateSrc = null;
  }

  code.addEventListener("input", () => {
    resetEntryItem();  // typing a new code: forget the previous item
    hideSuggest(); suggSeq++;  // and its suggestions — Enter must not pick an item for the old text
    clearTimeout(suggTimer);
    suggTimer = setTimeout(liveLookup, 120);
  });
  code.addEventListener("blur", () => setTimeout(() => { sugg.hidden = true; }, 150));
  code.addEventListener("focus", () => { if (suggItems.length) renderSuggest(); });
  window.addEventListener("resize", () => { if (!sugg.hidden) placeSuggest(); });
  sugg.addEventListener("mousedown", (e) => {
    const li = e.target.closest("li[data-i]");
    if (!li) return;
    e.preventDefault();
    code.value = suggItems[+li.dataset.i].code;
    pickCode();
  });
  qty.addEventListener("input", refreshAvail);

  /** Qty of this item already on other lines of the bill, in thousandths. */
  function otherQtyK(itemId, exceptIndex) {
    return state.lines.reduce((s, l, i) => s + (l.item_id === itemId && i !== exceptIndex ? K(l.qty) : 0), 0);
  }

  async function fetchItem(c) {
    const party = state.party ? `&party=${state.party.id}` : "";
    try {
      const edit = state.editId ? `&edit=${state.editId}` : "";
      return await M.json(`${urls.item}?code=${encodeURIComponent(c)}${party}&vtype=${VTYPE}${edit}`);
    } catch (e) { return null; }
  }

  function showItem(item) {
    state.current = item;
    $("e-name").textContent = item.name + (item.tamil_name ? `  ·  ${item.tamil_name}` : "");
    $("e-name").className = "";
    $("e-gst").textContent = Number(item.gst_pct);
    rate.value = fmt(item.rate);
    rate1.value = fmt(item.rate1);
    rateSrc = null;
    const avail = unK(K(item.stock) - otherQtyK(item.id, state.editingIndex));
    $("e-stock").innerHTML = `<span class="${!STOCK_IN && avail <= 0 ? "neg" : ""}">${qtyFmt(avail)} ${M.esc(item.uom)}</span>`;
    refreshAvail();
  }

  /** Enter on the code box (or a click on a suggestion): fetch the full item and move to qty. */
  async function pickCode() {
    const c = code.value.trim();
    hideSuggest();
    const item = await fetchItem(c);
    if (!item) { searchItems(c); return; }
    code.value = item.code;
    showItem(item);
    qty.focus(); qty.select();
  }

  code.addEventListener("keydown", async (e) => {
    const suggOpen = !sugg.hidden && suggItems.length;
    if (suggOpen && (e.key === "ArrowDown" || e.key === "ArrowUp")) {  // move in the suggestion list
      e.preventDefault();
      suggSel = e.key === "ArrowDown" ? Math.min(suggSel + 1, suggItems.length - 1) : Math.max(suggSel - 1, 0);
      renderSuggest();
      return;
    }
    if (suggOpen && e.key === "Escape") { e.preventDefault(); e.stopPropagation(); hideSuggest(); return; }
    if (e.key === "Enter") {
      e.preventDefault();
      clearTimeout(suggTimer);
      if (suggOpen && suggSel >= 0) code.value = suggItems[suggSel].code;
      const c = code.value.trim();
      if (!c) {
        if (state.selected !== null) editLine(state.selected);
        else if (state.lines.length) openPayment();
        return;
      }
      pickCode();
    } else if (e.key === "ArrowUp" && state.lines.length) {
      e.preventDefault();
      state.selected = state.selected === null ? state.lines.length - 1 : Math.max(0, state.selected - 1);
      render();
    } else if (e.key === "ArrowDown" && state.selected !== null) {
      e.preventDefault();
      state.selected = state.selected >= state.lines.length - 1 ? null : state.selected + 1;
      render();
    } else if (e.key === "Delete" && state.selected !== null) {
      e.preventDefault(); removeLine(state.selected);
    }
  });

  qty.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); addLine(); }
    else if (e.key === "Escape") { e.preventDefault(); code.focus(); code.select(); }
  });
  const gstOf = () => (state.current ? Number(state.current.gst_pct) : 0);
  rate.addEventListener("input", () => {
    rateSrc = "rate";
    if (rate.value.trim() !== "") rate1.value = fmt(Number(rate.value) / (1 + gstOf() / 100));
  });
  rate1.addEventListener("input", () => {
    rateSrc = "rate1";
    if (rate1.value.trim() !== "") rate.value = fmt(Number(rate1.value) * (1 + gstOf() / 100));
  });
  rate1.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); addLine(); }
    else if (e.key === "Escape") { e.preventDefault(); rate.focus(); }
  });
  rate.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); addLine(); }
    else if (e.key === "Escape") { e.preventDefault(); qty.focus(); }
  });

  async function searchItems(initial) {
    const v = await M.picker({
      title: "Items  (F4)  —  code, name, thanglish or Tamil",
      placeholder: "e.g. nallennai, 101, groundnut…",
      initial: initial || "",
      fetcher: (q) => {
        const extra = (state.editId ? `&edit=${state.editId}` : "") + (state.party ? `&party=${state.party.id}` : "");
        return M.json(`${urls.items}?q=${encodeURIComponent(q)}&vtype=${VTYPE}${extra}`).then((r) => r.results.map((it) => {
          const avail = unK(K(it.stock) - otherQtyK(it.id, state.editingIndex));
          return { ...it, sub: `available ${qtyFmt(avail)} ${it.uom} · ₹${fmt(it.rate)}` };
        }));
      },
    });
    if (!v) { code.focus(); return; }
    code.value = v;
    code.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter" }));
  }

  async function addLine() {
    const item = state.current;
    if (!item) { code.focus(); return; }
    const q = unK(K(qty.value));
    if (!(q > 0)) { qty.focus(); qty.select(); return; }
    if (Number(item.decimals) === 0 && !Number.isInteger(q)) {
      showError(`${item.name} is sold in whole units`); qty.focus(); qty.select(); return;
    }
    const box = rateSrc === "rate1" ? rate1 : rate;
    const typedRate = box.value.trim();
    if (typedRate !== "" && !(Number(typedRate) >= 0)) { showError("Rate can't be negative"); box.focus(); return; }
    const defaultRate = Number(rateSrc === "rate1" ? item.rate1 : item.rate);
    const manual = rateSrc !== null && typedRate !== "" && Math.abs(Number(typedRate) - defaultRate) > 0.004;
    const avail = unK(K(item.stock) - otherQtyK(item.id, state.editingIndex));
    let override = false;
    if (!STOCK_IN && K(q) > K(avail)) {
      const ok = await confirmStock(item, avail, q);
      if (!ok) { qty.focus(); qty.select(); return; }
      override = true;
    }
    // below cost: the rate without tax this line will get, against the item's cost (sales only)
    if (WARN_COST && VTYPE === "SALE" && Number(item.cost) > 0) {
      const g = Number(item.gst_pct) || 0;
      let r1 = Number(item.rate1);
      if (manual) r1 = rateSrc === "rate1" ? Number(typedRate) : Number(typedRate) / (1 + g / 100);
      if (r1 < Number(item.cost) - 0.004 &&
          !window.confirm(`${item.name}: rate ₹${fmt(r1)} (without tax) is below cost ₹${fmt(item.cost)}.\n\nBill at this rate?`)) {
        box.focus(); box.select(); return;
      }
    }
    const old = state.editingIndex !== null ? state.lines[state.editingIndex] : null;
    let line = { item_id: item.id, code: item.code, name: item.name, qty: String(q),
                 rate: manual && rateSrc === "rate" ? typedRate : null, rate1: manual && rateSrc === "rate1" ? typedRate : null,
                 manualRate: manual, stock_override: override, stock_seen: String(avail) };
    if (old && old.frozen && old.item_id === item.id && rateSrc === null) {
      // a line of the bill being edited whose rate wasn't touched keeps the bill's own price and rule
      line = { ...line, rate: old.rate, rate1: old.rate1, rule: old.rule, frozen: true, manualRate: true };
    }
    if (state.editingIndex !== null) state.lines[state.editingIndex] = line;
    else state.lines.push(line);
    state.selected = null;
    clearEntry();
    code.focus();
    refresh();
  }

  async function editLine(i) {
    const l = state.lines[i];
    const item = await fetchItem(l.code);
    if (!item) return;
    state.editingIndex = i; state.selected = null;
    code.value = l.code;
    showItem(item);
    const g = Number(item.gst_pct);
    // exact stored value in the box (no rounding to 2 places); a kept (frozen) price stays untouched
    if (l.rate) { rate.value = l.rate; rate1.value = fmt(Number(l.rate) / (1 + g / 100)); rateSrc = l.frozen ? null : "rate"; }
    if (l.rate1) { rate1.value = l.rate1; rate.value = fmt(Number(l.rate1) * (1 + g / 100)); rateSrc = l.frozen ? null : "rate1"; }
    qty.value = l.qty;
    render();
    qty.focus(); qty.select();
  }

  function removeLine(i) {
    state.lines.splice(i, 1);
    state.selected = null;
    clearEntry();
    code.focus();
    refresh();
  }

  // ------------------------------------------------------------------ modals
  function openModal(el, focusEl) {
    el.classList.add("open");
    el._prevFocus = document.activeElement;
    setTimeout(() => (focusEl || el.querySelector("input,button")).focus(), 0);
  }
  function closeModal(el) {
    el.classList.remove("open");
    if (el._prevFocus) el._prevFocus.focus();
  }
  document.querySelectorAll("[data-close]").forEach((b) => b.addEventListener("click", () => closeModal(b.closest(".modal-back"))));

  function confirmStock(item, avail, q) {
    return new Promise((resolve) => {
      const m = $("stock-modal");
      $("stock-text").innerHTML = `<strong>${M.esc(item.name)}</strong><br>Stock: <strong>${qtyFmt(avail)}</strong> · Billing: <strong>${qtyFmt(q)}</strong><br>Stock will become <strong class="neg">${qtyFmt(avail - q)}</strong>`;
      openModal(m, $("stock-yes"));
      function done(v) {
        m.classList.remove("open");
        $("stock-yes").removeEventListener("click", yes); $("stock-no").removeEventListener("click", no);
        m.removeEventListener("keydown", key);
        resolve(v);
      }
      const yes = () => done(true), no = () => done(false);
      const key = (e) => { if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); no(); } };
      $("stock-yes").addEventListener("click", yes); $("stock-no").addEventListener("click", no);
      m.addEventListener("keydown", key);
    });
  }

  // payment
  const pm = $("pay-modal");
  function total() { return state.preview ? Number(state.preview.totals.total) : 0; }
  async function openPayment() {
    if (!state.lines.length) { code.focus(); return; }
    await previewing;  // the total shown must be the latest one
    if (!state.preview) return;
    $("pay-total").textContent = fmt(total());
    const p = state.payments || { cash: fmt(total()), bank: "", credit: "", ledger_id: root.dataset.defaultBank, reference: "" };
    $("p-cash").value = p.cash; $("p-bank").value = p.bank; $("p-credit").value = p.credit; $("p-ref").value = p.reference || "";
    if (p.ledger_id) $("p-bank-ledger").value = p.ledger_id;
    payBalance();
    openModal(pm, $("p-cash"));
    $("p-cash").select();
  }
  function readPayment() {
    return { cash: $("p-cash").value, bank: $("p-bank").value, credit: $("p-credit").value,
             ledger_id: $("p-bank-ledger").value, reference: $("p-ref").value };
  }
  function payBalance() {
    const p = readPayment();
    const diff = total() - (Number(p.cash) || 0) - (Number(p.bank) || 0) - (Number(p.credit) || 0);
    const el = $("pay-balance");
    el.textContent = Math.abs(diff) < 0.005 ? "✔ Fully allocated" : (diff > 0 ? `Still to allocate ₹${fmt(diff)}` : `Over by ₹${fmt(-diff)}`);
    el.className = "pay-balance " + (Math.abs(diff) < 0.005 ? "good" : "bad");
    return Math.abs(diff) < 0.005;
  }
  ["p-cash", "p-bank", "p-credit"].forEach((id) => $(id).addEventListener("input", payBalance));
  pm.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); closeModal(pm); return; }
    if (e.key === "Enter" && e.target.id !== "p-ref") { e.preventDefault(); paySave(); return; }
    const k = e.key.toLowerCase();
    const inNumber = ["p-cash", "p-bank", "p-credit"].includes(e.target.id);
    if (inNumber && ["c", "b", "r"].includes(k)) {
      e.preventDefault();
      const t = fmt(total());
      $("p-cash").value = k === "c" ? t : ""; $("p-bank").value = k === "b" ? t : ""; $("p-credit").value = k === "r" ? t : "";
      payBalance();
    }
  });
  function paySave() {
    if (!payBalance()) return;
    state.payments = readPayment();
    closeModal(pm);
    save();
  }
  $("pay-save").addEventListener("click", paySave);
  $("btn-pay").addEventListener("click", openPayment);
  $("btn-save").addEventListener("click", save);

  // ------------------------------------------------------------------ save & print
  async function save() {
    if (state.busy) return;
    if (!state.lines.length) { showError("Add at least one item"); code.focus(); return; }
    if (VTYPE === "SALE" && EWAY_LIMIT > 0 && total() > EWAY_LIMIT && !val("eway-no").trim() &&
        !window.confirm(`Bill ₹${fmt(total())} is above ₹${fmt(EWAY_LIMIT)}.\n** PLEASE RAISE AN E-WAY BILL ** if the goods are transported.\n\nSave without an e-way bill no?`)) {
      const e = $("eway-no"); if (e) e.focus(); return;
    }
    state.busy = true; $("btn-save").disabled = true;
    try {
      await previewing;  // save exactly what the screen shows
      const r = await M.json(urls.save, payload());
      if (!r.printed) {  // sales only; purchases come back printed=true
        $("print-frame").src = r.print_url + "?auto=1";
      }
      document.dispatchEvent(new Event("merdiban:saved"));  // header shows "1 waiting" at once
      const wasEdit = !!state.editId;
      toast(`${wasEdit ? "Updated" : "Saved"} ${r.number} · ₹${fmt(r.total)}`);
      if (wasEdit) { setTimeout(() => { location.href = urls.bills; }, 900); return; }
      resetBill();
    } catch (e) {
      showError(e.message);
      if (e.data && e.data.field === "party") pickCustomer();
    } finally {
      state.busy = false; $("btn-save").disabled = false;
    }
  }

  function resetBill() {
    state.editId = null; state.lines = []; state.preview = null; state.payments = null; state.selected = null;
    $("bill-date").value = todayISO();  // a back-dated bill must not make the next one back-dated too
    $("bill-no").textContent = NEW_TITLE;
    ["sup-inv-no", "sup-inv-date", "t-disc-in", "t-other-in", "t-tcs-in", "vehicle-no", "eway-no", "against"].forEach((id) => setVal(id, ""));
    if ($("estimate")) { $("estimate").checked = false; $("estimate").disabled = false; }
    state.againstId = null;
    if ($("against-info")) $("against-info").textContent = "optional · loads its items";
    setParty(null);
    clearEntry();
    code.focus();
  }

  // ------------------------------------------------------------------ discount / other charges / return against
  let extraTimer = null;
  document.querySelectorAll("input.extra").forEach((el) => {
    el.addEventListener("input", () => { clearTimeout(extraTimer); extraTimer = setTimeout(refresh, 350); });
    el.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); refresh(); code.focus(); } });
  });
  const against = $("against");
  if (against) {
    against.addEventListener("keydown", async (e) => {
      if (e.key !== "Enter") return;
      e.preventDefault();
      const n = against.value.trim();
      if (!n) { state.againstId = null; $("against-info").textContent = "optional · loads its items"; refresh(); return; }
      try {
        const b = await M.json(`${urls.bill}?number=${encodeURIComponent(n)}&vtype=${VTYPE}`);
        if (!b.lines.length) { showError(`Everything on ${b.number} has already been returned`); return; }
        state.againstId = b.id;
        against.value = b.number;
        $("against-info").textContent = `${b.date} · ₹${fmt(b.total)} · ${b.lines.length} item(s) — remove what is not returned`;
        setParty(b.party);
        $("include-tax").checked = b.include_tax;
        state.lines = b.lines.map((l) => ({ item_id: l.item_id, code: l.code, name: l.name, qty: l.qty,
                                            rate: b.include_tax ? l.rate : null, rate1: b.include_tax ? null : l.rate1,
                                            rule: l.rule, frozen: true, manualRate: true, stock_override: false, stock_seen: null }));
        await refresh();
        if (b.on_credit && b.party && state.preview) {  // a credit bill's return is adjusted in their account
          state.payments = { cash: "", bank: "", credit: fmt(total()), ledger_id: root.dataset.defaultBank, reference: "" };
          renderPaySummary();
        }
        code.focus();
      } catch (err) { showError(err.message); }
    });
  }

  // ------------------------------------------------------------------ keyboard
  document.addEventListener("keydown", (e) => {
    if (anyModalOpen() && e.ctrlKey && ["r", "t", "s"].includes(e.key.toLowerCase())) { e.preventDefault(); return; }
    if (anyModalOpen()) {
      if (e.key === "Escape") {
        const open = document.querySelector(".modal-back.open");
        if (open && open.id === "cust-modal") { e.preventDefault(); closeModal(open); }
      }
      if (e.key === "Enter" && $("cust-modal").classList.contains("open")) { e.preventDefault(); saveCustomer(); }
      return;
    }
    if (e.key === "F3") { e.preventDefault(); pickCustomer(); }
    else if (e.key === "F4") { e.preventDefault(); searchItems(code.value.trim()); }
    else if (e.key === "F8") { e.preventDefault(); openPayment(); }
    else if (e.key === "F10" || (e.ctrlKey && e.key.toLowerCase() === "s")) { e.preventDefault(); save(); }
    else if (e.ctrlKey && e.key.toLowerCase() === "t") { e.preventDefault(); $("include-tax").click(); }
    else if (e.ctrlKey && e.key.toLowerCase() === "r") { e.preventDefault(); $("round-off").click(); }
    else if (e.ctrlKey && e.key.toLowerCase() === "e" && $("estimate") && !$("estimate").disabled) { e.preventDefault(); $("estimate").click(); }
    else if (e.key === "Escape") { e.preventDefault(); clearEntry(); state.selected = null; render(); code.focus(); }
  });

  // ------------------------------------------------------------------ edit mode
  const edit = JSON.parse(document.getElementById("edit-data").textContent);
  if (edit) {
    state.editId = edit.id;
    $("bill-no").textContent = `Editing ${edit.number}`;
    $("bill-date").value = edit.date; $("bill-date").disabled = true;
    $("include-tax").checked = edit.include_tax; $("round-off").checked = edit.round_off;
    if (edit.party_id) state.party = edit.party || { id: edit.party_id, name: edit.party_name };
    showParty(state.party);
    setVal("sup-inv-no", edit.supplier_invoice_no); setVal("sup-inv-date", edit.supplier_invoice_date);
    setVal("vehicle-no", edit.vehicle_no); setVal("eway-no", edit.eway_bill_no);
    setVal("t-disc-in", Number(edit.discount) ? edit.discount : ""); setVal("t-other-in", Number(edit.other_charges) ? edit.other_charges : "");
    if (edit.against_id) { state.againstId = edit.against_id; setVal("against", edit.against_number); }
    setVal("t-tcs-in", PURCHASE && Number(edit.tcs_amount) ? edit.tcs_amount : "");
    if ($("estimate")) { $("estimate").checked = !!edit.is_estimate; $("estimate").disabled = true; }  // series is fixed once saved
    (async () => {
      state.lines = edit.lines.map((l) => ({ item_id: l.item_id, code: "", name: "", qty: l.qty, rate: l.rate, rate1: l.rate1,
                                              rule: l.rule, frozen: !!l.frozen, manualRate: true,
                                              stock_override: l.stock_override, stock_seen: null }));
      const p = { cash: "", bank: "", credit: "", ledger_id: root.dataset.defaultBank, reference: "" };
      edit.payments.forEach((x) => {
        if (x.mode === "CASH") p.cash = x.amount;
        if (x.mode === "BANK") { p.bank = x.amount; p.ledger_id = x.ledger_id; p.reference = x.reference; }
        if (x.mode === "CREDIT") p.credit = x.amount;
      });
      state.payments = p;
      await refresh();
      if (state.preview) state.preview.lines.forEach((s, i) => { state.lines[i].code = s.code; state.lines[i].name = s.name; });
      render();
    })();
  }

  window.addEventListener("beforeunload", (e) => {
    if (state.lines.length && !state.busy && !state.leaving) { e.preventDefault(); e.returnValue = ""; }
  });
  const markSaved = () => { state.leaving = true; };
  document.addEventListener("merdiban:saved", () => { if (state.editId) markSaved(); });

  clearEntry();
  code.focus();
})();
