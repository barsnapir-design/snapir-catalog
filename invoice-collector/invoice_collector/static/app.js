"use strict";

const $ = (s) => document.querySelector(s);
const $$ = (s) => [...document.querySelectorAll(s)];

const TYPE_HE = {
  tax_invoice: "חשבונית מס", tax_invoice_receipt: "חשבונית מס קבלה", receipt: "קבלה",
  transaction_invoice: "חשבון עסקה", credit_note: "חשבונית זיכוי", quote: "הצעת מחיר",
  order: "הזמנה", other: "אחר",
};
const CLASS_HE = { business: "עסקי", review: "לבדיקה", private: "פרטי", not_invoice: "לא חשבונית", income: "הכנסה (הוצאת אתה)" };
const SOURCE_HE = { attachment: "קובץ מצורף", link: "הורד מקישור במייל", email_body: "קבלה בגוף המייל" };

let state = null;
let docs = [];
let filter = "all";
let viewList = [];
let gridList = [];
let viewIdx = 0;
let quickMode = false;
let pollTimer = null;

async function api(path, opts = {}) {
  const init = { headers: { "X-App": "1" }, ...opts };
  if (opts.json !== undefined) {
    init.method = init.method || "POST";
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(opts.json);
  }
  const r = await fetch(path, init);
  if (!r.ok) throw new Error(`${r.status}`);
  return r.json();
}

const money = (n, cur = "ILS") =>
  n == null ? "" : (cur === "ILS" ? "₪" : cur + " ") + Number(n).toLocaleString("he-IL", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const fmtDate = (d) => (d ? d.split("-").reverse().join("/") : "");
const monthLabel = (m) => {
  const [y, mm] = m.split("-");
  return new Date(+y, +mm - 1, 1).toLocaleDateString("he-IL", { month: "long", year: "numeric" });
};
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

/* ---------- load ---------- */

async function loadState() {
  state = await api("/api/state");
  const sel = $("#month");
  const current = sel.value;
  sel.innerHTML = state.months.map((m) => `<option value="${m}">${monthLabel(m)}</option>`).join("");
  if (current && state.months.includes(current)) sel.value = current;
  else if (state.months_with_docs.length) sel.value = state.months_with_docs[0];
  renderSetup();
  renderProgress(state.status);
  if (state.status.running) startPolling();
}

async function loadDocs() {
  docs = await api(`/api/docs?month=${$("#month").value}`);
  const missing = await api(`/api/missing?month=${$("#month").value}`);
  state.missing = missing;
  render();
}

function renderSetup() {
  const b = $("#setup");
  const msgs = [];
  if (!state.gmail.configured)
    msgs.push(`צריך להגדיר חיבור לג'ימייל (פעם אחת). <button data-open-settings>להגדרות</button>`);
  else if (!state.gmail.signed_in)
    msgs.push(`צריך להתחבר לג'ימייל. <button id="setup-connect" class="primary small">התחבר עכשיו</button>`);
  if (!state.claude_ready) msgs.push(`חסר מפתח Claude API. <button data-open-settings>להגדרות</button>`);
  b.hidden = !msgs.length;
  b.innerHTML = msgs.join("<br>");
  $$("[data-open-settings]").forEach((x) => (x.onclick = openSettings));
  const c = $("#setup-connect");
  if (c) c.onclick = connectGmail;
}

/* ---------- main view ---------- */

const cls = (d) => d.final_class;

function render() {
  const visible = docs.filter((d) => !["not_invoice", "income"].includes(cls(d)) && !d.duplicate_of);
  const by = (c) => visible.filter((d) => cls(d) === c);
  const business = by("business");
  const ils = business.filter((d) => (d.currency || "ILS") === "ILS");
  const total = ils.reduce((a, d) => a + (d.total || 0), 0);
  const vat = ils.reduce((a, d) => a + (d.vat || 0), 0);
  $("#n-business").textContent = business.length;
  $("#sum-business").textContent = business.length ? `${money(total)} · מע"מ ${money(vat)}` : "";
  $("#n-review").textContent = by("review").length;
  $("#n-private").textContent = by("private").length;
  const m = state.missing || { recurring: [], blocked: [] };
  $("#n-missing").textContent = m.recurring.length + m.blocked.length;
  $("#btn-quick").hidden = !by("review").length;
  $$(".chip").forEach((c) => c.classList.toggle("active", c.dataset.filter === filter));

  const grid = $("#grid");
  const missingView = $("#missing-view");
  const empty = $("#empty");

  if (filter === "missing") {
    grid.hidden = true;
    missingView.hidden = false;
    empty.hidden = true;
    renderMissing(m);
    return;
  }
  grid.hidden = false;
  missingView.hidden = true;

  let list;
  if (filter === "all") {
    const order = { review: 0, business: 1, private: 2 };
    list = [...visible].sort((a, b) => order[cls(a)] - order[cls(b)] || (b.doc_date || "").localeCompare(a.doc_date || ""));
  } else list = by(filter);

  gridList = list;
  if ($("#viewer").hidden) viewList = list;
  grid.innerHTML = list.map((d, i) => card(d, i)).join("");
  $$(".card").forEach((el) => (el.onclick = () => openViewer(+el.dataset.i)));
  empty.hidden = list.length > 0;
  empty.textContent = docs.length ? "אין מסמכים בתצוגה הזאת" : "עוד אין מסמכים לחודש הזה. לחץ 'אסוף עכשיו'.";
}

function card(d, i) {
  const warn = d.warnings.length ? `<div class="flags">⚠ ${esc(d.warnings[0])}</div>` : "";
  return `<div class="card ${cls(d)}" data-i="${i}">
    <div class="thumb" style="background-image:url('/thumb/${d.id}')"></div>
    <div class="body">
      <div class="vendor" title="${esc(d.vendor)}">${esc(d.vendor)}</div>
      <div class="meta"><span>${fmtDate(d.doc_date)} · ${esc(TYPE_HE[d.doc_type] || "")}</span>
      <span class="amount">${money(d.total, d.currency)}</span></div>
      ${warn}
    </div></div>`;
}

function renderMissing(m) {
  const rec = m.recurring.map((r) => `<div class="missing-item"><span><b>${esc(r.vendor)}</b>
      <span class="muted"> · חשבונית אחרונה ${fmtDate(r.last_date)} ${money(r.last_total)}</span></span></div>`).join("");
  const blk = m.blocked.map((r) => `<div class="missing-item"><span><b>${esc(r.subject)}</b>
      <span class="muted"> · ${esc(r.sender)} · ${esc(r.note || "")}</span></span>
      ${r.link ? `<a href="${esc(r.link)}" target="_blank" rel="noopener">פתח את הקישור</a>` : ""}</div>`).join("");
  $("#missing-view").innerHTML =
    `<div class="missing-list"><h3>ספקים קבועים שעוד לא הגיעה מהם חשבונית החודש</h3>${rec || '<p class="muted">אין</p>'}</div>
     <div class="missing-list"><h3>מיילים עם חשבונית שלא הצלחתי להוריד (צריך התחברות לאתר)</h3>${blk || '<p class="muted">אין</p>'}
     <p class="muted small">את אלה אפשר להוריד ידנית ולשמור לתיקיית החודש. בשלב הבא נחבר את האתרים האלה אוטומטית.</p></div>`;
}

/* ---------- viewer ---------- */

function openViewer(i, quick = false) {
  quickMode = quick;
  if (!quick) viewList = gridList;
  viewIdx = i;
  $("#viewer").hidden = false;
  showDoc();
}

function showDoc() {
  const d = viewList[viewIdx];
  if (!d) return closeModal($("#viewer"));
  const pane = $("#v-pages");
  pane.innerHTML = "";
  pane.scrollTop = 0;
  pane.dataset.doc = d.id;
  api(`/api/docs/${d.id}/pages`).then(({ pages }) => {
    if (pane.dataset.doc != d.id) return;
    const n = Math.max(pages, 1);
    pane.innerHTML = Array.from({ length: n }, (_, i) =>
      pages ? `<img src="/page/${d.id}/${i}" alt="עמוד ${i + 1}">` : `<img src="/file/${d.id}" alt="מסמך">`).join("");
  });
  $("#v-open").href = `/file/${d.id}`;

  $("#v-pos").textContent = `${viewIdx + 1} מתוך ${viewList.length}${quickMode ? " · מעבר מהיר" : ""}`;
  $("#v-vendor").textContent = d.vendor || "";
  const badge = $("#v-badge");
  badge.className = `badge ${cls(d)}`;
  badge.textContent = CLASS_HE[cls(d)] + (d.user_class ? " (סימנת)" : d.auto_class === "business" ? ' (זוהה "בר סנפיר בע"מ")' : "");
  const rows = [
    ["סכום", money(d.total, d.currency)], ['מע"מ', money(d.vat, d.currency)],
    ["תאריך", fmtDate(d.doc_date)], ["סוג", TYPE_HE[d.doc_type] || ""], ["מספר", d.doc_number],
    ["לכבוד", d.customer_name], ["ח.פ. לקוח", d.customer_tax_id], ["ע.מ. ספק", d.vendor_tax_id], ["תיאור", d.description],
  ].filter(([, v]) => v);
  $("#v-details").innerHTML = rows.map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join("");
  $("#v-warnings").innerHTML = d.warnings.map((w) => `<li>${esc(w)}</li>`).join("");
  $$(".decide button").forEach((b) => b.classList.toggle("selected", b.dataset.cls === cls(d)));
  $("#v-remember").checked = false;
  $("#v-source").textContent = `${SOURCE_HE[d.source] || ""} · ${d.sender || ""} · "${d.subject || ""}"`;
  $("#e-vendor").value = d.vendor || "";
  $("#e-date").value = d.doc_date || "";
  $("#e-number").value = d.doc_number || "";
  $("#e-total").value = d.total ?? "";
  $("#e-vat").value = d.vat ?? "";
}

async function decide(c) {
  const d = viewList[viewIdx];
  if (!d) return;
  const remember = $("#v-remember").checked;
  await api(`/api/docs/${d.id}/class`, { json: { class: c, remember } });
  d.user_class = c;
  d.final_class = c;
  if (remember) {
    docs.forEach((x) => {
      if (!x.user_class && x.auto_class === "review" && x.vendor === d.vendor) { x.user_class = c; x.final_class = c; }
    });
  }
  if (quickMode) {
    viewList = docs.filter((x) => cls(x) === "review" && !x.duplicate_of);
    viewIdx = 0;
    if (!viewList.length) { closeModal($("#viewer")); return; }
    showDoc();
    return;
  }
  if (viewIdx < viewList.length - 1) viewIdx++;
  showDoc();
}

async function saveEdit() {
  const d = viewList[viewIdx];
  const body = {
    vendor: $("#e-vendor").value, doc_date: $("#e-date").value, doc_number: $("#e-number").value,
    total: $("#e-total").value === "" ? null : +$("#e-total").value,
    vat: $("#e-vat").value === "" ? null : +$("#e-vat").value,
  };
  await api(`/api/docs/${d.id}/edit`, { json: body });
  Object.assign(d, body, body.doc_date ? { month: body.doc_date.slice(0, 7) } : {});
  showDoc();
  render();
}

function startQuick() {
  viewList = docs.filter((d) => cls(d) === "review" && !d.duplicate_of);
  if (viewList.length) openViewer(0, true);
}

/* ---------- collect ---------- */

async function collect() {
  await api("/api/collect", { json: {} });
  startPolling();
}

function renderProgress(s) {
  $("#progress").hidden = !s.running && !s.stage;
  $("#btn-collect").disabled = s.running;
  $("#btn-collect").textContent = s.running ? "אוסף..." : "אסוף עכשיו";
  const pct = s.total ? Math.round((100 * s.done) / s.total) : s.running ? 5 : 100;
  $("#progress-fill").style.width = pct + "%";
  $("#progress-text").textContent =
    `${s.stage || ""}${s.total ? ` · ${s.done}/${s.total}` : ""}${s.added ? ` · נוספו ${s.added}` : ""}${s.errors ? ` · ${s.errors} שגיאות` : ""}`;
}

function startPolling() {
  if (pollTimer) return;
  let lastAdded = -1;
  pollTimer = setInterval(async () => {
    const s = await api("/api/status");
    renderProgress(s);
    if (s.added !== lastAdded) { lastAdded = s.added; await loadDocs(); }
    if (!s.running) {
      clearInterval(pollTimer);
      pollTimer = null;
      await loadState();
      await loadDocs();
    }
  }, 1500);
}

/* ---------- export ---------- */

async function openExport() {
  const month = $("#month").value;
  $("#x-month").textContent = monthLabel(month);
  $("#x-summary").innerHTML = '<p class="muted">מכין קבצים...</p>';
  $("#x-result").textContent = "";
  $("#export").hidden = false;
  const reviewCount = docs.filter((d) => cls(d) === "review" && !d.duplicate_of).length;
  const w = $("#x-review-warn");
  w.hidden = !reviewCount;
  w.textContent = `שים לב: ${reviewCount} מסמכים עוד מחכים לסימון ולא נכללו בייצוא.`;

  const { summary, mail } = await api("/api/export", { json: { month } });
  $("#x-summary").innerHTML = `<div class="stat">
      <div><b>${summary.count}</b>מסמכים עסקיים</div>
      <div><b>${money(summary.total)}</b>סה"כ</div>
      <div><b>${money(summary.vat)}</b>מע"מ</div></div>
    <p class="muted small">התיקייה מוכנה גם להעלאה לחשבונית ירוקה (גרור את הקבצים לעמוד ההוצאות).</p>`;
  $("#x-to").value = mail.to || "";
  $("#x-subject").value = mail.subject;
  $("#x-body").value = mail.body;
  $("#x-zip").textContent = `${summary.zip.split(/[\\/]/).pop()} (${summary.zip_size_mb}MB)`;
  $("#x-send").disabled = !summary.count;
}

async function sendToAccountant() {
  const to = $("#x-to").value.trim();
  if (!to) return ($("#x-result").textContent = "חסרה כתובת מייל");
  const ok = confirm(`לשלוח את חשבוניות ${monthLabel($("#month").value)} אל ${to}?`);
  if (!ok) return;
  $("#x-send").disabled = true;
  $("#x-result").textContent = "שולח...";
  const r = await api("/api/send", {
    json: { month: $("#month").value, to, subject: $("#x-subject").value, body: $("#x-body").value, confirmed: true },
  });
  $("#x-result").textContent = r.ok ? "נשלח ✓" : `לא נשלח: ${r.error}`;
  $("#x-send").disabled = false;
}

/* ---------- settings ---------- */

function openSettings() {
  const s = state.settings;
  $("#s-gmail-state").textContent = !state.gmail.configured
    ? "עוד לא הועלה קובץ credentials.json (ראה הוראות ב-README)."
    : state.gmail.signed_in ? "מחובר ✓" : "יש credentials.json, צריך להתחבר.";
  $("#s-names").value = s.company_names.join(", ");
  $("#s-ids").value = s.company_ids.join(", ");
  $("#s-acc").value = s.accountant_email;
  $("#s-key").value = s.anthropic_api_key;
  $("#s-gi-id").value = s.greeninvoice_id;
  $("#s-gi-secret").value = s.greeninvoice_secret;
  $("#s-months").value = s.months_back;
  $("#s-result").textContent = "";
  $("#s-acc-list").innerHTML = "";
  $("#settings").hidden = false;
}

async function saveSettings() {
  const body = {
    company_names: $("#s-names").value, company_ids: $("#s-ids").value,
    accountant_email: $("#s-acc").value.trim(), anthropic_api_key: $("#s-key").value,
    greeninvoice_id: $("#s-gi-id").value.trim(), greeninvoice_secret: $("#s-gi-secret").value,
    months_back: $("#s-months").value,
  };
  await api("/api/settings", { json: body });
  $("#s-result").textContent = "נשמר ✓";
  await loadState();
}

async function uploadCredentials(e) {
  const f = e.target.files[0];
  if (!f) return;
  const fd = new FormData();
  fd.append("file", f);
  await fetch("/api/gmail/credentials", { method: "POST", body: fd, headers: { "X-App": "1" } });
  await loadState();
  openSettings();
}

async function connectGmail() {
  await api("/api/gmail/connect", { json: {} });
  alert("נפתח חלון של גוגל בדפדפן. אשר את הגישה ואז חזור לכאן.");
  const t = setInterval(async () => {
    const s = await api("/api/gmail/connect");
    if (!s.running) {
      clearInterval(t);
      if (s.error) alert("החיבור נכשל: " + s.error);
      await loadState();
    }
  }, 2000);
}

async function findAccountant() {
  $("#s-acc-list").innerHTML = '<p class="muted small">מחפש במיילים ששלחת...</p>';
  const r = await api("/api/accountant/suggest");
  if (!r.ok) return ($("#s-acc-list").innerHTML = `<p class="muted small">${esc(r.error)}</p>`);
  if (!r.items.length) return ($("#s-acc-list").innerHTML = '<p class="muted small">לא נמצא</p>');
  $("#s-acc-list").innerHTML = r.items.map((i) =>
    `<button class="acc-option small" data-email="${esc(i.email)}">${esc(i.name || "")} &lt;${esc(i.email)}&gt; · ${i.count} מיילים</button>`).join("");
  $$(".acc-option").forEach((b) => (b.onclick = () => { $("#s-acc").value = b.dataset.email; }));
}

async function testGreenInvoice() {
  await saveSettings();
  $("#s-gi-result").textContent = "בודק...";
  const r = await api("/api/greeninvoice/test", { json: {} });
  $("#s-gi-result").textContent = r.ok ? `מחובר ✓ ${r.name || ""} · ח.פ. ${r.taxId || ""}` : `לא הצליח: ${r.error}`;
}

/* ---------- wiring ---------- */

function closeModal(m) {
  m.hidden = true;
  if (m.id === "viewer") { $("#v-pages").innerHTML = ""; quickMode = false; render(); }
}

function wire() {
  $("#month").onchange = loadDocs;
  $("#btn-collect").onclick = collect;
  $("#btn-export").onclick = openExport;
  $("#btn-settings").onclick = openSettings;
  $("#btn-folder").onclick = () => api("/api/open", { json: { which: "docs", month: $("#month").value } });
  $("#btn-quick").onclick = startQuick;
  $$(".chip").forEach((c) => (c.onclick = () => { filter = c.dataset.filter; render(); }));
  $$(".decide button").forEach((b) => (b.onclick = () => decide(b.dataset.cls)));
  $("#v-prev").onclick = () => { if (viewIdx > 0) { viewIdx--; showDoc(); } };
  $("#v-next").onclick = () => { if (viewIdx < viewList.length - 1) { viewIdx++; showDoc(); } };
  $("#e-save").onclick = saveEdit;
  $$("[data-close]").forEach((b) => (b.onclick = () => closeModal(b.closest(".modal"))));
  $$(".modal").forEach((m) => (m.onclick = (e) => { if (e.target === m) closeModal(m); }));
  $("#x-open").onclick = () => api("/api/open", { json: { which: "export", month: $("#month").value } });
  $("#x-send").onclick = sendToAccountant;
  $("#s-save").onclick = saveSettings;
  $("#s-cred").onchange = uploadCredentials;
  $("#s-connect").onclick = connectGmail;
  $("#s-acc-find").onclick = findAccountant;
  $("#s-gi-test").onclick = testGreenInvoice;

  document.addEventListener("keydown", (e) => {
    if ($("#viewer").hidden || ["INPUT", "TEXTAREA"].includes(e.target.tagName)) {
      if (e.key === "Escape") $$(".modal").forEach((m) => !m.hidden && closeModal(m));
      return;
    }
    const k = e.key.toLowerCase();
    if (k === "b" || k === "נ") decide("business");
    else if (k === "p" || k === "פ") decide("private");
    else if (k === "x" || k === "ס") decide("not_invoice");
    else if (e.key === "ArrowLeft") $("#v-next").click();
    else if (e.key === "ArrowRight") $("#v-prev").click();
    else if (e.key === "Escape") closeModal($("#viewer"));
  });
}

(async function init() {
  wire();
  await loadState();
  await loadDocs();
})();
