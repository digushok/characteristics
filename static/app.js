"use strict";
/* Характеристики Ozon — интерфейс. Без внешних библиотек. */

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = (n) => Number(n || 0).toLocaleString("ru-RU");

let APP = { profile: null, profiles: [], catalog: null, server: false, shop: null };   // shop — магазин этой вкладки (X-Shop)
let VIEW = null;          // категория: товары, варианты значений, партии, автоподбор
let CH = {};              // ручные изменения: pid → индекс варианта
// изменения других характеристик той же категории, ещё не записанные в Озон (1.16.0): «Изменить партию» заполняет сразу
// объём и модель, а на экране одна характеристика. attr_id → {name, mode, dups, items: {pid: {k, t, id, name, cur, batch}}}
let PEND = {};
let SEL = new Set();      // выбранные товары
let jobTimer = null;

/* ---------------- служебное ---------------- */
async function api(path, body) {
  const headers = { "Content-Type": "application/json" };
  if (APP.shop) headers["X-Shop"] = APP.shop;       // магазин этой вкладки, а не последний выбранный в браузере
  const r = await fetch(path, { method: "POST", headers, body: JSON.stringify(body || {}) });
  let js = {};
  try { js = await r.json(); } catch (e) { /* пусто */ }
  if (!r.ok) throw new Error(js.error || `Ошибка ${r.status}`);
  return js;
}
function toast(msg, err) {
  const t = $("#toast");
  t.textContent = msg; t.className = "toast" + (err ? " err" : "");
  clearTimeout(toast._t); toast._t = setTimeout(() => t.classList.add("hidden"), err ? 7000 : Math.max(3000, String(msg).length * 60));
}
function modal(html, yes = "Да", opts = {}) {
  return new Promise((res) => {
    const box = $(".modal-box");
    box.classList.toggle("wide", !!opts.wide);
    $("#modalBody").innerHTML = html; $("#modalYes").textContent = yes;
    $("#modalYes").classList.toggle("hidden", !yes);
    $("#modalNo").textContent = opts.no || "Отмена";
    $("#modalNo").classList.toggle("hidden", !!opts.okOnly);
    $("#modal").classList.remove("hidden");
    const done = (v) => { $("#modal").classList.add("hidden"); $("#modalYes").onclick = $("#modalNo").onclick = null; res(v); };
    $("#modalYes").onclick = () => done(true); $("#modalNo").onclick = () => done(false);
  });
}
function lsGet(k) { try { return JSON.parse(localStorage.getItem(k)); } catch (e) { return null; } }
function lsSet(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* нет хранилища */ } }
const debounce = (fn, ms) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };
const dt = (s) => { if (!s) return ""; const d = new Date(s); return isNaN(d) ? s : d.toLocaleString("ru-RU", { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit" }); };

/* задача на сервере: ждём окончания, показываем журнал шагов */
// Шкала задачи: проценты — по страницам товаров и ответам Озона, «осталось» — по скорости этой задачи.
const clock = (s) => { s = Math.max(0, Math.round(s || 0)); return Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0"); };
// ===== Единая шкала прогресса — одинаковая во всех программах Ozon (стили .pg в style.css) =====
// pgHtml({title, text, pct, elapsed, left, note, state, flat, stop}): pct — 0…100 или null (неизвестно: бегущая полоса);
// elapsed/left — секунды; state — "ok" | "err"; note — строка под полосой вместо «прошло…»; stop — HTML ссылки «Остановить».
const pgClock = (s) => { s = Math.max(0, Math.round(s || 0)); const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, x = s % 60; return (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(x).padStart(2, "0"); };
const pgEsc = (s) => String(s == null ? "" : s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
function pgHtml(o) {
  const known = o.pct != null && o.pct > 0 || o.state === "ok";
  const pct = o.state === "ok" ? 100 : Math.max(0, Math.min(100, o.pct || 0));
  const t = o.note != null ? o.note : o.elapsed == null ? "" : o.state === "ok" ? "заняло " + pgClock(o.elapsed)
    : "прошло " + pgClock(o.elapsed) + (o.state === "err" ? "" : o.left != null && known ? " · осталось ~" + pgClock(o.left) : known && o.elapsed > 3 && pct >= 3 ? " · осталось ~" + pgClock(o.elapsed * (100 - pct) / pct) : "");   // ошибка — без «осталось»
  return `<div class="pg${o.flat ? " flat" : ""}${o.state ? " " + o.state : ""}" role="progressbar" aria-valuemin="0" aria-valuemax="100"${known ? ` aria-valuenow="${Math.floor(pct)}"` : ""}>
    <div class="pg-h"><b>${pgEsc(o.title || "Работаю")}</b><span>${pgEsc(o.text || "")}</span>${known ? `<b class="pg-pct">${Math.floor(pct)}%</b>` : ""}${o.stop || ""}</div>
    <div class="pg-bar${known ? "" : " indet"}"><i style="width:${known ? Math.max(1.5, pct).toFixed(1) : 34}%"></i></div>${t ? `<div class="pg-t">${pgEsc(t)}</div>` : ""}</div>`;
}
// pgWait(el, title, promise, text): ожидание одного ответа без счёта. Шкала появляется через 0,4 с (быстрый ответ — без мигания),
// «прошло» идёт каждую секунду. Возвращает результат promise; содержимое el после — забота вызывающего.
async function pgWait(el, title, promise, text) {
  const el0 = typeof el === "string" ? document.querySelector(el) : el;
  const t0 = Date.now();
  const draw = () => {
    if (!el0) return;
    const h = pgHtml({ title, text, pct: null, elapsed: (Date.now() - t0) / 1000, flat: true });
    el0.innerHTML = el0.tagName === "TABLE" ? `<tbody><tr><td>${h}</td></tr></tbody>` : h;      // в таблице — строкой
  };
  const show = setTimeout(draw, 400), tick = setInterval(() => { if (Date.now() - t0 > 400) draw(); }, 1000);
  try { return await promise; } finally { clearTimeout(show); clearInterval(tick); }
}
// ===== конец единой шкалы =====
// Шкала задачи на сервере — та же .pg; место — .pg-slot рядом с журналом шагов, заголовок — data-title.
function showPct(box, j) {
  const slot = box && box.querySelector(".pg-slot");
  if (!slot) return;
  const last = (j.log || []).length ? j.log[j.log.length - 1] : "";
  slot.innerHTML = pgHtml({ flat: true, title: slot.dataset.title || "Выполняю", text: j.state === "run" ? last : "",
    pct: j.state === "done" ? 100 : j.pct || null, elapsed: j.elapsed, state: j.state === "done" ? "ok" : j.state === "error" ? "err" : "" });
}
function runJob(jid, logEl) {
  return new Promise((res, rej) => {
    const tick = async () => {
      try {
        const j = await api("/api/job", { id: jid });
        if (logEl) { logEl.innerHTML = j.log.map((l) => `<div>${esc(l)}</div>`).join(""); logEl.scrollTop = 1e9; }
        if (logEl) showPct(logEl.parentElement, j);
        if (j.state === "run") { jobTimer = setTimeout(tick, 600); return; }
        if (j.state === "error") rej(new Error(j.error)); else res(j.result);
      } catch (e) { rej(e); }
    };
    tick();
  });
}

/* ---------------- вкладки ---------------- */
function showTab(name) {
  $$(".tabs button").forEach((b) => b.classList.toggle("on", b.dataset.tab === name));
  $$(".tab").forEach((t) => t.classList.toggle("hidden", t.id !== "tab-" + name));
  $("#bar").classList.toggle("hidden", name !== "main" || !VIEW);
  lsSet("tab", name);
  if (name === "journal") loadJournal();
  if (name === "settings") renderSettings();
}
$$(".tabs button").forEach((b) => (b.onclick = () => showTab(b.dataset.tab)));

/* ---------------- состояние ---------------- */
async function loadState() {
  const s = await api("/api/state");
  APP = { ...APP, ...s, shop: s.profile.id };
  document.body.classList.toggle("server", !!s.server);
  $("#shopSel").innerHTML = s.profiles.map((p) => `<option value="${esc(p.id)}" ${p.id === s.profile.id ? "selected" : ""}>${esc(p.name)}${p.demo ? " (демо)" : ""}</option>`).join("");
  $("#demoNote").classList.toggle("hidden", !s.profile.demo);
  $("#keyNote").classList.toggle("hidden", !!(s.profile.demo || (s.profile.client_id && s.profile.api_key_set)));
  $("#verTxt").textContent = `Характеристики Ozon ${s.version.version} от ${s.version.date.split("-").reverse().join(".")}`;
  renderCatalog();
}
$("#shopSel").onchange = async (e) => {
  await api("/api/profile/select", { id: e.target.value }); APP.shop = e.target.value;
  VIEW = null; CH = {}; PEND = {}; SEL.clear(); $("#viewCard").classList.add("hidden");
  await init();
};

function renderCatalog() {
  const c = APP.catalog;
  $("#catSub").textContent = c.loaded_at ? `Товаров в магазине: ${fmt(c.count)} · загружено ${c.loaded_at}` : "Сначала загрузите товары магазина из Озона";
  $("#loadBtn").textContent = c.loaded_at ? "↻ Обновить из Озона" : "Загрузить товары из Озона";
  const saved = lsGet("cat:" + APP.profile.id);
  $("#catSel").innerHTML = c.categories.length
    ? c.categories.map((x) => `<option value="${esc(x.key)}" ${x.key === saved ? "selected" : ""}>${esc(x.title)} — ${x.count} шт${x.category ? " · " + esc(x.category) : ""}</option>`).join("")
    : `<option value="">— нет товаров —</option>`;
  $("#attrSel").innerHTML = "";
}

$("#loadBtn").onclick = async () => {
  const btn = $("#loadBtn"); btn.disabled = true;
  $("#jobBox").classList.remove("hidden");
  try {
    const { job } = await api("/api/catalog/load");
    const r = await runJob(job, $("#jobLog"));
    toast(`Загружено товаров: ${r.count}`);
    await loadState(); await loadAttrs();
    $("#jobBox").classList.add("hidden");
  } catch (e) { toast(e.message, true); }
  btn.disabled = false;
};

async function loadAttrs(refresh) {
  const key = $("#catSel").value;
  if (!key) return;
  lsSet("cat:" + APP.profile.id, key);
  try {
    const r = await api("/api/category/attrs", { key, refresh: !!refresh });
    APP.volId = r.vol_id || null; APP.modelId = r.model_id || null;
    ATTRS = r; ATTRS_ALL = false;
    renderAttrSel(r.chosen);
    if (r.chosen) await loadView();
  } catch (e) { toast(e.message, true); $("#attrSel").innerHTML = `<option value="">${esc(e.message)}</option>`; }
}
$("#catSel").onchange = () => { CH = {}; PEND = {}; SEL.clear(); loadAttrs(); };
let ATTRS = null, ATTRS_ALL = false;
// Меню «Характеристика»: сначала список из «Настроек» (по его порядку), остальные — по пункту «все характеристики»
function renderAttrSel(chosen) {
  const r = ATTRS; if (!r) return;
  const menu = new Set(r.menu || []);
  const all = ATTRS_ALL || !r.menu || !r.menu.length || r.menu.length === r.attrs.length;
  const show = r.attrs.filter((a) => all || menu.has(a.id) || a.id === chosen);
  const o = (a) => `<option value="${a.id}" ${a.id === chosen ? "selected" : ""}>${esc(a.name)}${a.kind === "price" ? "" : a.dictionary_id ? "" : " (свободный ввод)"}</option>`;
  const rest = r.attrs.length - show.length;
  $("#attrSel").innerHTML = `<option value="">— выберите —</option>` + show.map(o).join("")
    + (rest > 0 ? `<option value="__all">— все характеристики (ещё ${rest}) —</option>` : "");
}
$("#attrSel").onchange = () => {
  if ($("#attrSel").value === "__all") { ATTRS_ALL = true; renderAttrSel(VIEW ? VIEW.attr.id : null); return; }
  if (VIEW && !VIEW.price) pendSet(VIEW, VIEW.rows.map((r) => r.pid), CH);   // правки этой характеристики не теряются
  CH = {}; SEL.clear(); loadView();
};
$("#dictBtn").onclick = () => loadView(true);

async function loadView(refresh) {
  const key = $("#catSel").value, attr_id = +$("#attrSel").value;
  if (!key || !attr_id) { VIEW = null; $("#viewCard").classList.add("hidden"); $("#bar").classList.add("hidden"); return; }
  try {
    $("#viewSub").textContent = "";
    // ручные изменения помним по значению: после перезагрузки номера вариантов могут сдвинуться
    const keep = VIEW && VIEW.attr.id === attr_id ? Object.fromEntries(Object.entries(CH).map(([p, i]) => [p, opt(i) && opt(i).k])) : {};
    VIEW = await pgWait("#viewSub", refresh ? "Обновляю товары категории из Озона" : "Загружаю товары категории", api("/api/category/view", { key, attr_id, refresh: !!refresh }), $("#catSel").selectedOptions[0]?.textContent || "");
    const ix = new Map(VIEW.options.map((o, i) => [o.k, i]));
    CH = {};
    for (const [p, k] of Object.entries(keep)) if (ix.has(k)) CH[p] = ix.get(k);
    const pend = PEND[attr_id];        // заполнено раньше («Изменить партию» или другая характеристика) — снова на экран
    if (pend) {
      delete PEND[attr_id];
      for (const [p, it] of Object.entries(pend.items)) { const i = optIndex(VIEW, it); if (i !== null && rowBy(p)) CH[p] = i; }
    }
    // ручные изменения, которые уже совпали с текущим значением, не нужны
    for (const pid of Object.keys(CH)) { const r = rowBy(pid); if (!r || !isChange(r)) delete CH[pid]; }
    $("#dictBtn").textContent = VIEW.price ? "↻ Обновить цены" : "↻ Обновить справочник";
    $("#viewCard").classList.remove("hidden"); $("#bar").classList.toggle("hidden", !$("#tab-main") || $("#tab-main").classList.contains("hidden"));
    renderView();
  } catch (e) { toast(e.message, true); $("#viewSub").textContent = e.message; }
}

/* ---------------- расчёты ---------------- */
const isText = () => !!VIEW && VIEW.mode === "text";   // текстовая характеристика («Название модели»): выбор из списка или своё
const rowBy = (pid) => VIEW.rows.find((r) => String(r.pid) === String(pid));
const opt = (i) => VIEW.options[i];
// то же для любой характеристики (окно «Изменить партию» держит сразу объём и модель): V — экран, C — изменения
function finalOfV(V, C, r) {
  if (C[r.pid] !== undefined) { const o = V.options[C[r.pid]]; return { k: o.k, t: o.t, id: o.id }; }
  return { k: r.cur.k, t: r.cur.t };
}
function isChangeV(V, C, r) {
  if (C[r.pid] === undefined) return false;
  const o = V.options[C[r.pid]];
  return o.k !== r.cur.k || (o.id && !r.cur.raw.some((v) => v.dictionary_value_id === o.id));
}
const finalOf = (r) => finalOfV(VIEW, CH, r);
// индекс варианта по значению; своего значения текстовой характеристики в списке нет — добавляем
function optIndex(V, it) {
  const i = V.options.findIndex((o) => o.k === it.k);
  if (i >= 0) return i;
  if (V.mode !== "text") return null;
  V.options.push({ k: it.k, t: it.t, id: 0, n: 0, n_all: 0, own: true, r: null, rn: 0 });
  return V.options.length - 1;
}
// запомнить (до «Проверить и применить») изменения товаров pids характеристики экрана V; C — pid → индекс варианта
function pendSet(V, pids, C) {
  const aid = V.attr.id, P = PEND[aid] || { name: V.attr.name, mode: V.mode, items: {} };
  for (const pid of pids) {
    delete P.items[pid];
    const r = V.rows.find((x) => String(x.pid) === String(pid));
    if (!r || !isChangeV(V, C, r)) continue;
    const f = finalOfV(V, C, r);
    P.items[pid] = { k: f.k, t: f.t, id: f.id || 0, name: r.name, cur: r.cur.t, batch: r.batch };
  }
  if (V.mode === "vol") {        // повторы объёма с учётом всего заполненного
    const all = {}; for (const [p, it] of Object.entries(P.items)) { const i = V.options.findIndex((o) => o.k === it.k); if (i >= 0) all[p] = i; }
    const use = new Map();
    for (const r of V.rows) { const k = finalOfV(V, all, r).k; if (k) use.set(k, (use.get(k) || 0) + 1); }
    P.dups = V.rows.filter((r) => all[r.pid] !== undefined && (use.get(finalOfV(V, all, r).k) || 0) > 1).length;
  }
  if (Object.keys(P.items).length) PEND[aid] = P; else delete PEND[aid];
}
// C из ещё не записанного для характеристики V (кроме товаров skip)
function pendC(V, skip) {
  const C = {}, P = PEND[V.attr.id];
  if (P) for (const [p, it] of Object.entries(P.items)) if (!skip.has(String(p))) { const i = optIndex(V, it); if (i !== null) C[p] = i; }
  return C;
}
const pendList = () => Object.entries(PEND).filter(([aid, P]) => (!VIEW || +aid !== VIEW.attr.id) && Object.keys(P.items).length);
const isChange = (r) => isChangeV(VIEW, CH, r);
// рейтинг модели (= среднее арифметическое рейтингов всех её SKU): «★ 4,83 · 120 отз.»; null — у модели нет отзывов
const fmtR = (x) => Number(x).toLocaleString("ru-RU", { minimumFractionDigits: 1, maximumFractionDigits: 2 });
function rateHtml(o, V) {
  V = V || VIEW;
  if (!o || !V || !V.rating || !["ok", "demo"].includes(V.rating.state)) return "";
  const tip = `Рейтинг модели — среднее рейтингов всех её SKU: с отзывами ${o.rk || 0} из ${o.rm || 0}, отзывов ${o.rn || 0}`;
  return o.r ? `<span class="rate" title="${esc(tip)}">★ ${fmtR(o.r)} · ${fmt(o.rn)} отз.</span>` : `<span class="rate none" title="${esc(tip)}">нет отзывов</span>`;
}
// остаток на складах Озона (FBO): последний снимок «Статистики» минус заказы после него; null — неизвестно
function stockHtml(x) {
  if (!x) return `<span class="muted" title="${esc(VIEW.stock.note || "«Статистика Ozon» не знает остаток этого товара")}">—</span>`;
  const tip = [x.cl.length ? `По складам${x.at ? ` на ${x.at}` : ""}:\n` + x.cl.map(([n, q]) => `${n} — ${fmt(q)}`).join("\n") : "На складах Озона нет",
    x.sold ? `Продано после этого: ${fmt(x.sold)}` : "", x.way ? `Ещё едет на склады: ${fmt(x.way)}` : ""].filter(Boolean).join("\n");
  return `<span class="${x.q ? "" : "zero"}" title="${esc(tip)}">${fmt(x.q)}</span>${x.way ? `<div class="way" title="${esc(tip)}">+${fmt(x.way)} в пути</div>` : ""}`;
}
// сколько платит покупатель — по последним заказам из «Статистики»; null — заказов с ценой не было
function buyerHtml(x) {
  if (!x) return `<span class="muted" title="${esc(VIEW.buyer.note || "За последние 30 дней в «Статистике Ozon» нет заказов этого товара с ценой покупателя")}">—</span>`;
  const share = x.seller ? Math.round(x.p / x.seller * 100) : 0;
  const tip = [`Оплачено покупателем — медиана по заказам: ${x.n}${x.near ? ` (по Москве и СПб: ${x.near})` : ""}`,
    x.at ? `Последний заказ: ${x.at}` : "", `Цена продавца в этих заказах: ${fmt(x.seller)} ₽`].filter(Boolean).join("\n");
  return `<span title="${esc(tip)}">${fmt(x.p)} ₽</span>${share ? `<div class="way" title="${esc(tip)}">${share}%${x.at ? ` · ${esc(x.at.slice(0, 5))}` : ""}</div>` : ""}`;
}
// продано по FBO за всё время, что собрала «Статистика», без отмен; null — товара в ней нет
const ruDay = (d) => d ? d.split("-").reverse().join(".") : "";
const noSales = (r) => !!r.sales && !r.sales.q;
function salesHtml(x) {
  const since = VIEW.sales.since ? ` с ${ruDay(VIEW.sales.since)}` : "";
  if (!x) return `<span class="muted" title="${esc(VIEW.sales.note || "«Статистика Ozon» этот товар ещё не собрала")}">—</span>`;
  if (!x.q) return `<span class="zero" title="${esc(`По FBO не продавался${since} (отмены не в счёт)`)}">не было</span>`;
  return `<span title="${esc(`Продано по FBO${since}, без отмен`)}">${fmt(x.q)}</span>${x.last ? `<div class="way">${esc(ruDay(x.last).slice(0, 5))}</div>` : ""}`;
}
// продажи всей партии; «не продавалась» — только когда по каждому товару известно, что продаж не было
function salesSum(rows) {
  const known = rows.filter((r) => r.sales);
  if (!known.length) return "";
  const q = known.reduce((a, r) => a + r.sales.q, 0), miss = rows.length - known.length;
  if (!q && !miss) return "";
  return ` · продано FBO ${fmt(q)} шт${miss ? ` (у ${miss} неизвестно)` : ""}`;
}
const salesTag = (rows) => rows.length && rows.every(noSales) ? '<span class="chip warn nosale">не продавалась по FBO</span>' : "";
// остаток всей партии — по всем её товарам, даже если поиск показывает часть
function stockSum(rows) {
  const known = rows.filter((r) => r.stock);
  if (!known.length) return "";
  const miss = rows.length - known.length;
  return ` · остаток ${fmt(known.reduce((a, r) => a + r.stock.q, 0))} шт${miss ? ` (у ${miss} неизвестен)` : ""}`;
}
const optByK = (V, k) => k ? V.options.find((o) => o.k === k) : null;
function usage() {               // ключ значения → товары, у которых оно будет
  const m = new Map();
  if (isText()) return m;        // у текстовой повторы — норма, не проверяем
  for (const r of VIEW.rows) { const f = finalOf(r); if (!f.k) continue; if (!m.has(f.k)) m.set(f.k, []); m.get(f.k).push(r); }
  return m;
}
// вариант в списке «Станет»: только значение и наглядно — свободно или занято (без «та же цифра» и процентов)
// текущее значение товара — отдельной строкой «сейчас», серой и невыбираемой (выбрать его = «не менять»)
function candLabel(c, taken, now) {
  if (now) return `${opt(c[0]).t} — сейчас${taken ? ", занято" : ""}`;
  return `${taken ? "🔴" : "🟢"} ${opt(c[0]).t} — ${taken ? "занято" : "свободно"}`;
}

/* ---------------- таблица ---------------- */
function renderView() {
  const v = VIEW, use = usage();
  const q = $("#search").value.trim().toLowerCase(), only = $("#onlyCh").checked;
  const salesOk = v.sales.state !== "error";
  $("#onlyNsBox").classList.toggle("hidden", !salesOk);
  const ns = salesOk && $("#onlyNs").checked;
  const nb = v.batches.length;
  const nreal = v.batches.filter((b) => !b.none).length;
  const st = v.stat;
  const text = isText();
  $("#autoBtn").classList.toggle("hidden", text);
  $("#onlyChTxt").textContent = text ? "Только изменения" : "Только изменения и повторы";
  $$("#selBar .vol-only").forEach((x) => x.classList.toggle("hidden", text));
  $$("#selBar .text-only").forEach((x) => x.classList.toggle("hidden", !text));
  $("#viewSub").innerHTML = v.price ? esc(`«${v.attr.name}» · ${v.attr.id === -1 ? "цена без акций: выше неё Озон цену покупателю не поднимет" : "себестоимость товара в кабинете Озона"} · впишите число · партий: ${nreal}`)
    + (v.prices_loaded ? "" : ` · <span class="err-text">цены ещё не загружены — нажмите «↻ Обновить из Озона»</span>`) : esc(`«${v.attr.name}» · ${text ? `своё значение или из ${fmt(v.dict_size)} уже есть в магазине, повторы не проверяются` : v.attr.dictionary_id ? `значений в справочнике: ${fmt(v.dict_size)}` : "свободный ввод"} · партий: ${nreal}`)
    + (!v.price && v.rating && v.rating.state !== "ok" ? ` · <span class="muted">${esc(v.rating.note)}</span>` : "")
    + (st ? (st.error ? ` · <span class="err-text">партии не загружены: ${esc(st.error)}</span>` : ` · партии из «Статистики Ozon» (${esc(st.shop_name)})`) : " · партии по дате создания (демо)")
    + (v.stock.state === "error" ? (st && st.error ? "" : ` · <span class="err-text">остатки не загружены: ${esc(v.stock.note)}</span>`) : v.stock.at ? ` · остатки на ${esc(v.stock.at)}` : "")
    + (v.buyer.state === "error" && v.stock.state !== "error" && !(st && st.error) ? ` · <span class="err-text">цены покупателя не загружены: ${esc(v.buyer.note)}</span>` : "")
    + (salesOk ? ` · без продаж по FBO: ${fmt(v.rows.filter((r) => !r.hidden && noSales(r)).length)}${v.sales.since ? ` (с ${ruDay(v.sales.since)})` : ""}` : v.stock.state === "error" || (st && st.error) ? "" : ` · <span class="err-text">продажи не загружены: ${esc(v.sales.note)}</span>`);
  $("#moveBulk").classList.toggle("hidden", !!st || text);
  let html = `<thead><tr><th class="ck"><input type="checkbox" id="ckAll"></th><th>Товар</th><th style="width:90px">Объём</th><th style="width:90px" title="Доступно к продаже на складах Озона (FBO)">Остаток</th><th style="width:90px" title="Сколько продано по FBO за всё время, что собрала «Статистика Ozon», без отмен; ниже — день последнего заказа">Продано FBO</th><th style="width:100px" title="Сколько платил покупатель в последних заказах (по «Статистике Ozon»)">Для покупателя</th><th style="width:110px">Сейчас</th><th style="width:${text ? 300 : 240}px">Станет</th><th style="width:220px">Статус</th></tr></thead>`;
  const byBatch = new Map(v.batches.map((b) => [b.id, []]));
  for (const r of v.rows) { if (!byBatch.has(r.batch)) byBatch.set(r.batch, []); byBatch.get(r.batch).push(r); }
  let shown = 0;
  v.batches.forEach((b, bi) => {
    if (b.hidden) return;              // скрытая партия — не показываем (её значения всё равно заняты)
    const rows = byBatch.get(b.id).filter((r) => {
      if (q && !`${r.name} ${r.sku} ${r.offer_id} ${r.pid}`.toLowerCase().includes(q)) return false;
      if (ns && !noSales(r)) return false;
      if (only && !isChange(r) && (text || (use.get(finalOf(r).k) || []).length < 2)) return false;
      return true;
    });
    if (!rows.length) return;
    shown += rows.length;
    const allSel = rows.every((r) => SEL.has(r.pid));
    // партия без повторов и без правок свёрнута: сразу видно, где проблема (поиск разворачивает всё)
    const clean = !text && !q && !ns && rows.every((r) => !isChange(r) && (r.never || r.nobatch || (r.actual && r.cands.length)) && !(use.get(finalOf(r).k) || []).some((x) => x.pid !== r.pid));
    const folded = clean && !OPENB.has(b.id);
    html += `<tbody><tr class="bh"><td class="ck"><input type="checkbox" data-bsel="${esc(b.id)}" ${allSel ? "checked" : ""}></td><td colspan="8">${b.none ? `Без партии<span class="muted">${text ? "нет в «Статистике Ozon»" : "нет в «Статистике Ozon» — не меняются, пока она их не соберёт"} · ${b.count} шт${stockSum(byBatch.get(b.id))}${salesSum(byBatch.get(b.id))}</span>${salesTag(byBatch.get(b.id))}` : `Партия ${b.n}${b.name ? ` · ${esc(b.name)}` : ""}<span class="muted">${b.from === b.date ? b.date : b.from + " – " + b.date} · ${b.count} шт${stockSum(byBatch.get(b.id))}${salesSum(byBatch.get(b.id))}</span>${salesTag(byBatch.get(b.id))}${bi === 0 && !b.none ? '<span class="tag">самая свежая</span>' : ""}${b.manual ? '<span class="chip plain">своя</span>' : ""}<span class="vols">${esc(b.vols.join(" · "))}</span>`}${bi === 0 && !b.none && APP.volId && !b.hidden ? `<button class="btn primary sm bnew" data-bnew="1" title="Копии карточек этой партии: новые артикулы, свободные объёмы, новая модель и своя группа в «Статистике Ozon»">+ Новая партия…</button>` : ""}${!b.none && (APP.volId || APP.modelId) ? `<button class="btn soft sm bedit" data-bedit="${esc(b.id)}" title="Объём и название модели сразу для всех товаров партии">Изменить партию…</button>` : ""}${clean ? `<button class="btn ghost sm bfold" data-bfold="${esc(b.id)}" title="${folded ? "Показать товары партии" : "Свернуть партию"}">${folded ? `✓ без повторов · показать ${rows.length} шт ▾` : "свернуть ▴"}</button>` : ""}<button class="btn ghost sm bhide" data-bhide="${esc(b.id)}" title="Убрать партию с этой страницы: её товары не меняются, а их значения считаются занятыми">Скрыть партию</button></td></tr>`;
    if (!folded) for (const r of rows) html += rowHtml(r, use);
    html += `</tbody>`;
  });
  const hid = v.batches.filter((b) => b.hidden);
  if (hid.length) html += `<tbody><tr class="hidrow"><td></td><td colspan="8"><span class="muted">Скрытые партии (не меняются, их значения заняты):</span> ${hid.map((b) => `<span class="hidb">${b.none ? "Без партии" : `Партия ${b.n}${b.name ? ` · ${esc(b.name)}` : ""}`} · ${b.count} шт <button class="btn ghost sm" data-bshow="${esc(b.id)}">Показать</button></span>`).join(" ")}</td></tr></tbody>`;
  if (!shown) html += `<tbody><tr class="empty"><td colspan="9">${q || only || ns ? "Ничего не найдено" : "В категории нет товаров"}</td></tr></tbody>`;
  $("#vt").innerHTML = html;
  renderSummary(use);
}
// с кем повтор — коротко: «Партия 6» (полные названия — во всплывающей подсказке)
function batchName(x) {
  const r = (VIEW.rows || []).find((y) => y.pid === x.pid) || x;
  const b = (VIEW.batches || []).find((y) => y.id === r.batch);
  if (!b) return "товаром вне списка";
  return b.none ? "товаром без партии" : `Партией ${b.n}${b.name ? " · " + b.name : ""}`;
}
function rowHtml(r, use) {
  const f = finalOf(r), ch = isChange(r), who = (use.get(f.k) || []).filter((x) => x.pid !== r.pid);
  const dup = who.length > 0;
  if (isText()) return rowHtmlText(r, ch);
  let st;
  if (r.never) st = '<span class="chip">не трогать</span>';
  else if (r.nobatch) st = '<span class="chip plain">нет в «Статистике»</span>';
  else if (!r.actual) st = '<span class="chip warn">нет объёма в названии</span>';
  else if (!r.cands.length) st = '<span class="chip warn">нет подходящих значений</span>';
  else if (dup) st = `<span class="chip err">повтор</span><div class="dup-who" title="${esc(who.map((x) => x.name).join("\n"))}">с ${esc(batchName(who[0]))}${who.length > 1 ? ` и ещё ${who.length - 1}` : ""}</div>`;
  else if (ch) st = '<span class="chip run">изменится</span>';
  else st = '<span class="chip ok">без повторов</span>';
  let sel = "";
  if (!r.never && r.cands.length) {
    const cur = CH[r.pid];
    const opts = [`<option value="">не менять${r.cur.t ? " (сейчас " + esc(r.cur.t) + ")" : ""}</option>`];
    for (const c of r.cands) {
      const o = opt(c[0]);
      const taken = (use.get(o.k) || []).some((x) => x.pid !== r.pid);
      const now = !!r.cur.k && o.k === r.cur.k;
      opts.push(`<option value="${c[0]}" class="${now ? "o-cur" : taken ? "o-taken" : "o-free"}" ${now ? "disabled" : ""} ${cur === c[0] ? "selected" : ""}>${esc(candLabel(c, taken, now))}</option>`);
    }
    for (const m of r.missing || []) opts.push(`<option disabled class="o-cur">${esc(m.t)} — ${esc(m.why)}</option>`);
    sel = `<select data-pid="${r.pid}" class="${ch ? "chg" : ""} ${ch ? (dup ? "dup" : "free") : ""}">${opts.join("")}</select>`;
  } else sel = `<span class="muted small">—</span>`;
  return `<tr data-pid="${r.pid}" data-mk="v:${r.pid}" class="${r.never ? "never" : ""} ${SEL.has(r.pid) ? "sel" : ""}">
    <td class="ck"><input type="checkbox" data-sel="${r.pid}" ${SEL.has(r.pid) ? "checked" : ""}></td>
    <td class="nm"><div class="pname" title="${esc(r.name)}">${esc(r.name)}</div><div class="ids">SKU ${esc(r.sku || "—")} · <span class="offer" data-offer="${r.pid}" title="Изменить артикул">${esc(r.offer_id)} ✎</span> · создан ${esc(dt(r.created_at))}</div></td>
    <td class="vol" data-l="Объём">${r.actual ? esc(r.actual.t) : '<span class="muted">?</span>'}</td>
    <td class="stk" data-l="Остаток">${stockHtml(r.stock)}</td>
    <td class="stk" data-l="Продано FBO">${salesHtml(r.sales)}</td>
    <td class="stk buy" data-l="Платят">${buyerHtml(r.buyer)}</td>
    <td class="cur ${dup && !ch ? "dup" : ""}" data-l="Сейчас">${esc(r.cur.t || "—")}</td>
    <td class="nw" data-l="Станет">${sel}</td>
    <td class="st${/chip (ok|plain)"/.test(st) ? " st-ok" : ""}" data-l="Статус">${st}</td>
    <td class="m-more-td"><button type="button" class="m-row-btn">Ещё</button></td></tr>`;
}
const rub = (t) => VIEW && VIEW.price && t ? `${t} ₽` : t;     // цены — с рублём
function rowHtmlText(r, ch) {
  const f = finalOf(r);
  const st = r.never ? '<span class="chip">не трогать</span>' : ch ? '<span class="chip run">изменится</span>'
    : !f.t ? '<span class="chip warn">пусто</span>' : '<span class="chip ok">без изменений</span>';
  const sel = r.edit
    ? `<button type="button" class="pickf ${ch ? "chg" : ""} ${f.t ? "" : "empty"}" data-pick="${r.pid}"><span>${esc(rub(f.t) || (VIEW.price ? "вписать цену…" : "выбрать или вписать…"))}${f.t ? rateHtml(optByK(VIEW, f.k)) : ""}</span><i>▾</i></button>`
    : `<span class="muted small">—</span>`;
  return `<tr data-pid="${r.pid}" data-mk="v:${r.pid}" class="${r.never ? "never" : ""} ${SEL.has(r.pid) ? "sel" : ""}">
    <td class="ck"><input type="checkbox" data-sel="${r.pid}" ${SEL.has(r.pid) ? "checked" : ""}></td>
    <td class="nm"><div class="pname" title="${esc(r.name)}">${esc(r.name)}</div><div class="ids">SKU ${esc(r.sku || "—")} · <span class="offer" data-offer="${r.pid}" title="Изменить артикул">${esc(r.offer_id)} ✎</span> · создан ${esc(dt(r.created_at))}</div></td>
    <td class="vol" data-l="Объём">${r.actual ? esc(r.actual.t) : ""}</td>
    <td class="stk" data-l="Остаток">${stockHtml(r.stock)}</td>
    <td class="stk" data-l="Продано FBO">${salesHtml(r.sales)}</td>
    <td class="stk buy" data-l="Платят">${buyerHtml(r.buyer)}</td>
    <td class="cur cur-t" data-l="Сейчас">${esc(rub(r.cur.t) || "—")}${r.cur.t ? `<div>${rateHtml(optByK(VIEW, r.cur.k))}</div>` : ""}</td>
    <td class="nw" data-l="Станет">${sel}</td>
    <td class="st${/chip (ok|plain)"/.test(st) ? " st-ok" : ""}" data-l="Статус">${st}</td>
    <td class="m-more-td"><button type="button" class="m-row-btn">Ещё</button></td></tr>`;
}
function renderSummary(use) {
  use = use || usage();
  const rows = VIEW.rows.filter((r) => !r.hidden);
  $("#kCh").textContent = rows.filter(isChange).length;
  $("#kDupL").textContent = isText() ? "пустых" : "повторов";
  $("#kDup").textContent = isText() ? rows.filter((r) => !finalOf(r).t).length : rows.filter((r) => (use.get(finalOf(r).k) || []).length > 1).length;
  $("#kNever").textContent = rows.filter((r) => r.never).length;
  $("#kTotal").textContent = rows.length;
  const pl = pendList(), pn = pl.reduce((a, [, P]) => a + Object.keys(P.items).length, 0);
  $("#kPendBox").classList.toggle("hidden", !pn);
  $("#kPend").textContent = pn;
  $("#kPendL").textContent = "ещё заполнено: " + pl.map(([, P]) => `«${P.name}»`).join(", ");
  $("#kPendBox").title = "Заполнено в «Изменить партию» или в другой характеристике — запишется вместе по «Проверить и применить»";
  $("#applyBtn").disabled = !rows.some(isChange) && !pn;
  $("#selBar").classList.toggle("hidden", !SEL.size);
  $("#selCnt").textContent = `Выбрано: ${SEL.size}`;
}

$("#vt").addEventListener("change", (e) => {
  const t = e.target;
  if (t.matches("select[data-pid]")) {
    if (t.value === "") delete CH[t.dataset.pid]; else CH[t.dataset.pid] = +t.value;
    renderView();
  } else if (t.matches("[data-sel]")) {
    const pid = +t.dataset.sel; t.checked ? SEL.add(pid) : SEL.delete(pid); renderView();
  } else if (t.matches("[data-bsel]")) {
    for (const r of VIEW.rows) if (r.batch === t.dataset.bsel && (!t.checked || !$("#onlyNs").checked || VIEW.sales.state === "error" || noSales(r))) t.checked ? SEL.add(r.pid) : SEL.delete(r.pid);
    renderView();
  } else if (t.id === "ckAll") {
    const vis = $$("#vt [data-sel]").map((x) => +x.dataset.sel);
    for (const pid of vis) t.checked ? SEL.add(pid) : SEL.delete(pid);
    renderView();
  }
});
const OPENB = new Set();          // развёрнутые вручную партии без повторов
$("#vt").addEventListener("click", async (e) => {
  const fb = e.target.closest("[data-bfold]");
  if (fb) { const id = fb.dataset.bfold; if (OPENB.has(id)) OPENB.delete(id); else OPENB.add(id); return renderView(); }
  const pk = e.target.closest("[data-pick]");
  if (pk) {
    const r = rowBy(pk.dataset.pick);
    return openPicker(pk, { row: r, onPick: (i) => { if (i === null) delete CH[r.pid]; else CH[r.pid] = i; if (!isChange(r)) delete CH[r.pid]; renderView(); } });
  }
  const of = e.target.closest("[data-offer]");
  if (of) return openOffers([rowBy(of.dataset.offer)]);
  if (e.target.closest("[data-bnew]")) return openNewBatch();
  const be = e.target.closest("[data-bedit]");
  if (be) return openBatchEdit(be.dataset.bedit);
  const b = e.target.closest("[data-bhide],[data-bshow]"); if (!b) return;
  const on = !!b.dataset.bhide, batch = b.dataset.bhide || b.dataset.bshow;
  try {
    await api("/api/batch/hide", { key: VIEW.key, batch, on });
    for (const r of VIEW.rows) if (r.batch === batch) { delete CH[r.pid]; SEL.delete(r.pid); }
    toast(on ? "Партия скрыта. Вернуть — «Показать» внизу таблицы" : "Партия снова на странице");
    await loadView();
  } catch (err) { toast(err.message, true); }
});
$("#search").addEventListener("input", debounce(renderView, 200));
$("#onlyCh").onchange = renderView;
$("#onlyNs").onchange = renderView;
$("#selNone").onclick = () => { SEL.clear(); renderView(); };

$("#autoBtn").onclick = () => {
  CH = {};
  for (const [pid, oi] of Object.entries(VIEW.plan)) {
    if (oi === null) continue;
    CH[pid] = oi;
    if (!isChange(rowBy(pid))) delete CH[pid];
  }
  renderView();
  const n = Object.keys(CH).length;
  toast(n ? `Подобрано: изменится ${n} товаров. Проверьте и нажмите «Проверить и применить»` : "Всё уже в порядке — менять нечего");
};
$("#resetBtn").onclick = () => { CH = {}; PEND = {}; renderView(); };

/* действия для выбранных */
function sameNumberIn(r, unit, V) {
  V = V || VIEW;
  if (!r.actual) return null;
  const k = r.actual.k.split("|")[0] + "|" + unit;
  const c = r.cands.find((c) => V.options[c[0]].k === k);
  if (c) return c[0];
  const i = V.options.findIndex((o) => o.k === k);
  return i >= 0 ? i : null;
}
$("#selBar").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-bulk]"); if (!b) return;
  const act = b.dataset.bulk;
  const rows = VIEW.rows.filter((r) => SEL.has(r.pid));
  if (act === "never" || act === "unnever") {
    try {
      await api("/api/never", { on: act === "never", codes: rows.map((r) => String(r.sku || r.pid)) });
      for (const r of rows) delete CH[r.pid];
      toast(act === "never" ? "Добавлено в «Не трогать»" : "Убрано из «Не трогать»"); await loadView();
    } catch (err) { toast(err.message, true); }
    return;
  }
  if (act === "move") return moveBatch(rows);
  if (act === "offers") return openOffers(rows);
  const editable = rows.filter((r) => r.edit);
  if (act === "tset") {
    if (!editable.length) return toast("Среди выбранных нет товаров, которые можно менять", true);
    return openPicker(b, { count: editable.length, onPick: (i) => {
      for (const r of editable) { if (i === null) delete CH[r.pid]; else CH[r.pid] = i; if (!isChange(r)) delete CH[r.pid]; }
      renderView();
      if (i !== null) toast(`«${opt(i).t}» — для ${editable.length} товаров. Проверьте и нажмите «Проверить и применить»`);
    } });
  }
  let miss = 0;
  if (act === "keep") editable.forEach((r) => delete CH[r.pid]);
  else if (act === "exact") editable.forEach((r) => { const c = r.cands.find((c) => c[1] === 0); c ? (CH[r.pid] = c[0]) : miss++; });
  else if (act.startsWith("u:")) editable.forEach((r) => { const i = sameNumberIn(r, act.slice(2)); i !== null ? (CH[r.pid] = i) : miss++; });
  else if (act === "near") {
    // по порядку таблицы (свежие партии первыми), без повторов с остальными товарами
    const taken = new Set(VIEW.rows.filter((r) => !SEL.has(r.pid) || !editable.includes(r)).map((r) => finalOf(r).k).filter(Boolean));
    for (const r of editable) {
      const c = r.cands.find((c) => !taken.has(opt(c[0]).k));
      if (c) { CH[r.pid] = c[0]; taken.add(opt(c[0]).k); } else miss++;
    }
  }
  for (const r of editable) if (CH[r.pid] !== undefined && !isChange(r)) delete CH[r.pid];
  renderView();
  if (miss) toast(`У ${miss} товаров нет такого значения в справочнике Озона`, true);
});

async function moveBatch(rows) {
  const opts = VIEW.batches.map((b) => `<option value="${esc(b.id)}">Партия ${b.n} · ${b.date} · ${b.count} шт</option>`).join("");
  const ok = await modal(`<h3>Перенести в партию</h3><p>Выбрано товаров: ${rows.length}</p>
    <select id="mvSel" style="width:100%"><option value="new">+ Новая партия</option>${opts}<option value="">Как определит программа (по дате)</option></select>`, "Перенести");
  if (!ok) return;
  try {
    await api("/api/batch/move", { key: VIEW.key, pids: rows.map((r) => r.pid), target: $("#mvSel").value });
    await loadView();
  } catch (e) { toast(e.message, true); }
}

/* ---------------- партия целиком: объём и название модели ---------------- */
// Окно у заголовка партии: объём (точный, та же цифра в МБ/ГБ/ТБ/КБ, ближайшее свободное) и модель — сразу для всех
// товаров партии; ниже «было → станет» по каждому товару. «Заполнить» (1.16.0) только ставит значения в таблицу — в Озон
// они уходят по «Проверить и применить» (своя строка журнала у каждой характеристики).
let BE = null;
const BE_VOL = [["keep", "не менять"], ["exact", "точный (как в названии)"], ["u:МБ", "та же цифра в МБ"], ["u:ГБ", "та же цифра в ГБ"],
  ["u:ТБ", "та же цифра в ТБ"], ["u:КБ", "та же цифра в КБ"], ["near", "ближайшее свободное"]];
async function openBatchEdit(bid) {
  const b = VIEW.batches.find((x) => x.id === bid);
  const load = (aid) => !aid ? null : aid === VIEW.attr.id ? VIEW : api("/api/category/view", { key: VIEW.key, attr_id: aid, peek: true });
  let vv, mv;
  try { [vv, mv] = await Promise.all([load(APP.volId), load(APP.modelId)]); } catch (e) { return toast(e.message, true); }
  if (vv && vv.mode !== "vol") vv = null;
  if (mv && mv.mode !== "text") mv = null;
  if (!vv && !mv) return toast("В этой категории нет ни «Объёма», ни «Названия модели»", true);
  BE = { b, vv, mv, vmode: "keep", model: null };
  const title = `Партия ${b.n}${b.name ? " · " + b.name : ""}`;
  const html = `<h3>Изменить партию целиком</h3><p class="muted">${esc(title)} · ${b.count} шт · ${esc(b.vols.join(" · "))}</p>
    <div class="be-f">
      ${vv ? `<label><span>«${esc(vv.attr.name)}»</span><select id="beVol">${BE_VOL.map(([k, t]) => `<option value="${k}">${esc(t)}</option>`).join("")}</select></label>` : ""}
      ${mv ? `<label><span>«${esc(mv.attr.name)}»</span><button type="button" class="pickf" id="beModel"></button></label>` : `<div class="muted small">В категории нет «Названия модели»</div>`}
    </div>
    ${mv && mv.rating && !["ok", "demo"].includes(mv.rating.state) ? `<div class="muted small">${esc(mv.rating.note)}</div>` : ""}
    <div id="beSum"></div><div class="pv"><table class="grid pvt" id="beTbl"></table></div>`;
  const done = modal(html, "Заполнить", { wide: true });
  if (vv) $("#beVol").onchange = (e) => { BE.vmode = e.target.value; beRender(); };
  if (mv) $("#beModel").onclick = (e) => openPicker(e.currentTarget, {
    view: mv, ch: {}, cur: BE.model !== null ? mv.options[BE.model].k : null, title: `Модель для всей партии: ${b.count} шт`,
    onPick: (i) => { BE.model = i; beRender(); }, onDel: (i) => { if (BE.model === i) BE.model = null; else if (BE.model > i) BE.model--; beRender(); },
  });
  beRender();
  const ok = await done;
  const st = beCalc(); BE = null; closePicker();
  if (!ok) return;
  // в таблицу экрана — сразу, другая характеристика ждёт в PEND; в Озон — только по «Проверить и применить»
  for (const x of [st.vol, st.mod]) {
    if (!x) continue;
    if (x.V === VIEW) for (const r of x.rows) { delete CH[r.pid]; if (isChangeV(x.V, x.C, r)) CH[r.pid] = x.C[r.pid]; }
    else pendSet(x.V, x.rows.map((r) => r.pid), x.C);
  }
  OPENB.add(bid);
  renderView();
  toast(st.n ? `Партия заполнена: ${st.n} значений. Проверьте и нажмите «Проверить и применить»` : "В партии менять нечего");
}
function beCalc() {
  const out = { n: 0, miss: 0, dups: 0 };
  const inB = (r) => r.batch === BE.b.id && r.edit && !r.hidden;
  if (BE.vv) {
    const V = BE.vv, rows = V.rows.filter(inB), C = {};
    const inRows = new Set(rows.map((r) => String(r.pid)));
    if (V === VIEW) { for (const [p, i] of Object.entries(CH)) if (!inRows.has(p)) C[p] = i; }   // правки других партий на экране
    else Object.assign(C, pendC(V, inRows));                                                    // и заполненные раньше
    const m = BE.vmode;
    if (m === "exact") rows.forEach((r) => { const c = r.cands.find((c) => c[1] === 0); c ? (C[r.pid] = c[0]) : out.miss++; });
    else if (m.startsWith("u:")) rows.forEach((r) => { const i = sameNumberIn(r, m.slice(2), V); i !== null ? (C[r.pid] = i) : out.miss++; });
    else if (m === "near") {
      const taken = new Set(V.rows.filter((r) => !rows.includes(r)).map((r) => finalOfV(V, C, r).k).filter(Boolean));
      for (const r of rows) { const c = r.cands.find((c) => !taken.has(V.options[c[0]].k)); if (c) { C[r.pid] = c[0]; taken.add(V.options[c[0]].k); } else out.miss++; }
    }
    for (const r of rows) if (C[r.pid] !== undefined && !isChangeV(V, C, r)) delete C[r.pid];
    const use = new Map();
    for (const r of V.rows) { const k = finalOfV(V, C, r).k; if (k) use.set(k, (use.get(k) || 0) + 1); }
    out.vol = { V, rows, C, use };
    out.dups = rows.filter((r) => (use.get(finalOfV(V, C, r).k) || 0) > 1).length;
    out.n += rows.filter((r) => isChangeV(V, C, r)).length;
  }
  if (BE.mv) {
    const V = BE.mv, rows = V.rows.filter(inB), C = {};
    if (BE.model !== null) for (const r of rows) { C[r.pid] = BE.model; if (!isChangeV(V, C, r)) delete C[r.pid]; }
    out.mod = { V, rows, C };
    out.n += rows.filter((r) => isChangeV(V, C, r)).length;
  }
  return out;
}
function beRender() {
  if (!BE) return;
  const st = beCalc();
  if (BE.mv) {
    const o = BE.model !== null ? BE.mv.options[BE.model] : null;
    $("#beModel").innerHTML = `<span>${o ? esc(o.t) + rateHtml(o, BE.mv) : "не менять — выбрать или вписать…"}</span><i>▾</i>`;
    $("#beModel").classList.toggle("chg", !!o);
  }
  const pids = [...new Set([...(st.vol ? st.vol.rows : []), ...(st.mod ? st.mod.rows : [])].map((r) => r.pid))];
  const byV = new Map((st.vol ? st.vol.rows : []).map((r) => [r.pid, r])), byM = new Map((st.mod ? st.mod.rows : []).map((r) => [r.pid, r]));
  const cell = (x, V, C, rate, dupOf, lab) => {
    if (!x) return `<td class="muted" data-l="${lab}">—</td><td></td><td></td>`;
    const f = finalOfV(V, C, x), ch = isChangeV(V, C, x), dup = dupOf && (dupOf.get(f.k) || 0) > 1;
    const rt = (k) => rate ? rateHtml(optByK(V, k), V) : "";
    return `<td class="old" data-l="${lab}">${esc(x.cur.t || "—")}${ch ? "" : rt(x.cur.k)}</td><td class="arrow">${ch ? "→" : ""}</td><td class="new ${dup ? "dupv" : ""}">${ch ? esc(f.t) + rt(f.k) : '<span class="muted">не меняется</span>'}${dup ? " · повтор" : ""}</td>`;
  };
  let h = `<tr class="bh be-h"><td>Товар</td>${st.vol ? `<td colspan="3">${esc(st.vol.V.attr.name)}</td>` : ""}${st.mod ? `<td colspan="3">${esc(st.mod.V.attr.name)}</td>` : ""}</tr>`;
  for (const pid of pids) {
    const rv = byV.get(pid), rm = byM.get(pid), r = rv || rm;
    h += `<tr><td class="pname" title="${esc(r.name)}">${esc(r.name)}</td>${st.vol ? cell(rv, st.vol.V, st.vol.C, false, st.vol.use, "Объём") : ""}${st.mod ? cell(rm, st.mod.V, st.mod.C, true, null, "Модель") : ""}</tr>`;
  }
  if (!pids.length) h += `<tr><td class="muted">В партии нет товаров, которые можно менять</td></tr>`;
  $("#beTbl").innerHTML = h;
  $("#beSum").innerHTML = (st.miss ? `<div class="banner warn">У ${st.miss} товаров нет такого объёма в справочнике Озона — они не изменятся</div>` : "")
    + (st.dups ? `<div class="banner err">Будут повторы объёма у ${st.dups} товаров партии (с другими товарами категории)</div>` : "")
    + `<p>Изменится значений: <b>${st.n}</b>. «Заполнить» только ставит значения в таблицу — в Озон они уйдут по «Проверить и применить». Названия товаров не меняются, старые значения сохранятся в журнале — можно «Откатить».</p>`;
  $("#modalYes").textContent = st.n ? `Заполнить (${st.n})` : "Закрыть";
}

/* ---------------- новая партия (1.13.0) ---------------- */
// Копии карточек самой свежей партии: артикул (номер партии + 1), свободный объём, одна новая модель, цены.
// Всё правится в окне; перед созданием — проверка на сервере. Группа уходит в «Статистику Ozon» (stat_groups.json).
async function openNewBatch() {
  let d;
  try { d = await api("/api/newbatch/draft", { key: VIEW.key }); } catch (e) { return toast(e.message, true); }
  const it = d.items.map((x) => ({ ...x, vol_t: x.vol ? x.vol.t : "", vol_id: x.vol ? x.vol.id : 0 }));
  let model = d.model, group = d.group, errs = [];
  const src = `Партия ${d.source.n}${d.source.name ? " · " + d.source.name : ""} · ${d.source.count} шт`;
  for (;;) {
    const volSel = (x, i) => {
      const opts = x.cands.some((c) => c.t === x.vol_t) || !x.vol_t ? x.cands : [{ t: x.vol_t, id: x.vol_id }, ...x.cands];
      return `<select data-nv="${i}">${x.vol_t ? "" : '<option value="">— нет свободного —</option>'}${opts.map((c) => `<option value="${esc(c.t)}" data-id="${c.id || 0}" ${c.t === x.vol_t ? "selected" : ""}>${esc(c.t)}</option>`).join("")}</select>`;
    };
    const html = `<h3>Новая партия</h3>
      <p class="muted">Копия: ${esc(src)}${d.demo ? " · <b>демо-магазин</b>" : ""}. Название, фото, описание, размеры и остальные характеристики — как у образца; штрихкод не копируется — Озон сразу создаёт новый.</p>
      <div class="nb-f">
        ${d.model_attr ? `<label><span>«${esc(d.model_attr.name)}» — одна на всю партию</span><input id="nbModel" value="${esc(model)}" maxlength="200" placeholder="${esc(d.old_model ? "было: " + d.old_model : "впишите модель")}"></label>` : `<div class="muted small">В категории нет «Названия модели»</div>`}
        <label><span>Группа в «Статистике Ozon»</span><input id="nbGroup" value="${esc(group)}" maxlength="100" placeholder="например 8сд"></label>
      </div>
      ${d.notes.length ? `<div class="banner warn">${d.notes.map(esc).join("<br>")}</div>` : ""}
      ${errs.length ? `<div class="banner err">${errs.map(esc).join("<br>")}</div>` : ""}
      <div class="of-rep"><input id="nbA" placeholder="в артикулах заменить"><span>на</span><input id="nbB" placeholder="новый текст"><button class="btn soft sm" id="nbGo" type="button">Заменить во всех</button></div>
      <div class="pv"><table class="grid pvt nb-t"><tr class="bh be-h"><td>Товар</td><td>Артикул</td><td>«${esc(d.vol_attr.name)}»</td><td>Цена</td><td>Зачёркнутая</td></tr>
        ${it.map((x, i) => `<tr><td class="pname" title="${esc(x.name)}">${esc(x.name)}<div class="muted small">было: ${esc(x.offer_id)} · ${esc(x.vol_cur || "—")}</div></td>
          <td data-l="Артикул"><input data-no="${i}" value="${esc(x.new_offer)}" maxlength="50"></td>
          <td data-l="Объём">${volSel(x, i)}</td>
          <td data-l="Цена"><input data-np="${i}" value="${esc(x.price)}" inputmode="decimal" class="num"></td>
          <td data-l="Зачёркнутая"><input data-nop="${i}" value="${esc(x.old_price)}" inputmode="decimal" class="num"></td></tr>`).join("")}</table></div>
      <p class="muted small">Будет создано карточек: <b>${it.length}</b>. Создание попадёт в журнал; «Откатить» отправит новые карточки в архив. Методы создания на настоящем Озоне ещё не проверены — после первой партии загляните в кабинет.</p>`;
    const done = modal(html, `Создать (${it.length})`, { wide: true });
    const body = $("#modalBody");
    body.oninput = body.onchange = (e) => {
      const t = e.target, ds = t.dataset;
      if (ds.no !== undefined) it[ds.no].new_offer = t.value;
      else if (ds.np !== undefined) it[ds.np].price = t.value;
      else if (ds.nop !== undefined) it[ds.nop].old_price = t.value;
      else if (ds.nv !== undefined) { it[ds.nv].vol_t = t.value; it[ds.nv].vol_id = +(t.selectedOptions[0] && t.selectedOptions[0].dataset.id || 0); }
      else if (t.id === "nbModel") model = t.value;
      else if (t.id === "nbGroup") group = t.value;
    };
    $("#nbGo").onclick = () => {
      const a = $("#nbA").value, b = $("#nbB").value;
      if (!a) return toast("Впишите, какой текст заменить", true);
      it.forEach((x, i) => { x.new_offer = x.new_offer.split(a).join(b); const el = $(`[data-no="${i}"]`); if (el) el.value = x.new_offer; });
    };
    const ok = await done;
    body.oninput = body.onchange = null;
    if (!ok) return;
    const req = { key: VIEW.key, model, group, items: it.map((x) => ({ src_pid: x.src_pid, new_offer: x.new_offer, vol_t: x.vol_t, vol_id: x.vol_id, price: x.price, old_price: x.old_price, min_price: x.min_price })) };
    try { errs = (await api("/api/newbatch/create", { ...req, check: true })).errors; } catch (e) { errs = [e.message]; }
    if (errs.length) continue;
    await runInModal("Создаю карточки новой партии…", () => api("/api/newbatch/create", req));
    await loadView();
    return;
  }
}

/* ---------------- смена артикула ---------------- */
// Окно «было → станет» по артикулам: каждое поле можно поправить, «заменить часть текста во всех»; перед записью —
// проверка на сервере (не пусто, ≤ 50 знаков, без повторов в магазине). Запись — /v1/product/update/offer-id, журнал и откат.
async function openOffers(rows) {
  rows = rows.filter(Boolean);
  if (!rows.length) return;
  const val = Object.fromEntries(rows.map((r) => [r.pid, r.offer_id]));
  let errs = [];
  for (;;) {
    const html = `<h3>Изменить артикул${rows.length > 1 ? ` — ${rows.length} товаров` : ""}</h3>
      <div class="banner warn">SKU и карточка не меняются, «Поставки» и «Статистика» связывают товары по SKU. Но в уже созданных и не отгруженных заявках на поставку останется старый артикул — меняйте до создания поставки или после отгрузки.</div>
      ${rows.length > 1 ? `<div class="of-rep"><input id="ofA" placeholder="заменить текст"><span>на</span><input id="ofB" placeholder="новый текст"><button class="btn soft sm" id="ofGo" type="button">Заменить во всех</button></div>` : ""}
      ${errs.length ? `<div class="banner err">${errs.map(esc).join("<br>")}</div>` : ""}
      <div class="pv"><table class="grid pvt of-t">${rows.map((r) => `<tr><td class="pname" title="${esc(r.name)}">${esc(r.name)}</td><td class="old">${esc(r.offer_id)}</td><td class="arrow">→</td><td class="new"><input data-of="${r.pid}" value="${esc(val[r.pid])}" maxlength="50"></td></tr>`).join("")}</table></div>
      <p class="muted small">Изменится: <b id="ofN">0</b>. Старые артикулы сохранятся в журнале — можно «Откатить».</p>`;
    const done = modal(html, "Применить", { wide: true });
    const count = () => { const n = rows.filter((r) => val[r.pid].trim() && val[r.pid].trim() !== r.offer_id).length; $("#ofN").textContent = n; $("#modalYes").textContent = n ? `Применить (${n})` : "Применить"; };
    $("#modalBody").oninput = (e) => { if (e.target.dataset.of) { val[e.target.dataset.of] = e.target.value; count(); } };
    if ($("#ofGo")) $("#ofGo").onclick = () => {
      const a = $("#ofA").value, b = $("#ofB").value;
      if (!a) return toast("Впишите, какой текст заменить", true);
      for (const r of rows) { val[r.pid] = val[r.pid].split(a).join(b); const i = $(`[data-of="${r.pid}"]`); if (i) i.value = val[r.pid]; }
      count();
    };
    count();
    const ok = await done;
    $("#modalBody").oninput = null;
    if (!ok) return;
    const changes = rows.map((r) => ({ pid: r.pid, new: val[r.pid].replace(/\s+/g, " ").trim() })).filter((c) => c.new !== rowBy(c.pid).offer_id);
    if (!changes.length) return toast("Артикулы не изменились");
    try { errs = (await api("/api/offers", { key: VIEW.key, changes, check: true })).errors; } catch (e) { errs = [e.message]; }
    if (errs.length) continue;
    await runInModal("Меняю артикулы…", () => api("/api/offers", { key: VIEW.key, changes }));
    await loadView();
    return;
  }
}

/* ---------------- проверка и применение ---------------- */
$("#applyBtn").onclick = async () => {
  const use = usage();
  const ch = VIEW.rows.filter(isChange);
  const pl = pendList();               // заполнено в «Изменить партию» для других характеристик
  if (!ch.length && !pl.length) return;
  const dups = VIEW.rows.filter((r) => (use.get(finalOf(r).k) || []).length > 1);
  const batchN = new Map(VIEW.batches.map((b) => [b.id, b.n]));
  const tbl = (list) => {              // list: [{batch, name, cur, t}]
    let h = "", lastB = null;
    for (const x of list) {
      if (x.batch !== lastB) { h += `<tr class="bh"><td colspan="4">${batchN.get(x.batch) ? "Партия " + batchN.get(x.batch) : "Без партии"}</td></tr>`; lastB = x.batch; }
      h += `<tr><td class="pname" title="${esc(x.name)}">${esc(x.name)}</td><td class="old">${esc(x.cur || "—")}</td><td class="arrow">→</td><td class="new">${esc(x.t)}</td></tr>`;
    }
    return `<div class="pv"><table class="grid pvt">${h}</table></div>`;
  };
  const order = new Map(VIEW.rows.map((r, i) => [String(r.pid), i]));
  const total = ch.length + pl.reduce((a, [, P]) => a + Object.keys(P.items).length, 0);
  let html = `<h3>Проверка перед записью</h3>
    <p>Категория: <b>${esc($("#catSel").selectedOptions[0].textContent.split(" — ")[0])}</b>${APP.profile.demo ? " · <b>демо-магазин</b>" : ""}</p>
    <p>Изменится значений: <b>${total}</b>. Названия товаров не меняются. Старые значения сохранятся в журнале — их можно вернуть кнопкой «Откатить».</p>`;
  if (ch.length) html += `<h4>«${esc(VIEW.attr.name)}» · ${ch.length} шт</h4>
    ${VIEW.price ? `<div class="banner">Цена меняется в кабинете Озона сразу${VIEW.attr.id === -1 ? ", она должна быть ниже зачёркнутой — иначе Озон её не примет. Озон разрешает менять цену товара не чаще 10 раз в час" : ""}.</div>`
      : isText() ? `<div class="banner">Повторы для этой характеристики не проверяются: одинаковое значение у нескольких товаров — это нормально.</div>`
      : dups.length ? `<div class="banner err">После применения останутся повторы у ${dups.length} товаров: ${esc([...new Set(dups.map((r) => finalOf(r).t))].join(", "))}</div>` : `<div class="banner">Повторов в категории не будет.</div>`}
    ${tbl(ch.map((r) => ({ batch: r.batch, name: r.name, cur: r.cur.t, t: finalOf(r).t })))}`;
  for (const [, P] of pl) {
    const items = Object.entries(P.items).sort((x, y) => (order.get(x[0]) ?? 1e9) - (order.get(y[0]) ?? 1e9)).map(([, it]) => it);
    html += `<h4>«${esc(P.name)}» · ${items.length} шт</h4>
      ${P.mode === "text" ? `<div class="banner">Повторы для этой характеристики не проверяются.</div>`
        : P.dups ? `<div class="banner err">Будут повторы у ${P.dups} товаров</div>` : ""}
      ${tbl(items)}`;
  }
  if (!(await modal(html, `Применить (${total})`, { wide: true }))) return;
  const cur = ch.map((r) => { const f = finalOf(r); return { pid: r.pid, t: f.t, id: f.id || 0 }; });
  if (!pl.length) await runInModal("Меняю характеристики…", () => api("/api/apply", { key: VIEW.key, attr_id: VIEW.attr.id, changes: cur }));
  else {
    const parts = (cur.length ? [{ attr_id: VIEW.attr.id, changes: cur }] : [])
      .concat(pl.map(([aid, P]) => ({ attr_id: +aid, changes: Object.entries(P.items).map(([pid, it]) => ({ pid: +pid, t: it.t, id: P.mode === "text" ? 0 : it.id || 0 })) })));
    await runInModal("Меняю характеристики…", () => api("/api/apply_many", { key: VIEW.key, parts }));
  }
  CH = {}; PEND = {}; SEL.clear(); await loadView();
};

/* окно с ходом выполнения; по окончании — итог и кнопка «Журнал» */
async function runInModal(title, start) {
  $(".modal-box").classList.add("wide");
  $("#modalBody").innerHTML = `<h3>${esc(title)}</h3><div class="pg-slot" data-title="${esc(title)}">${pgHtml({ flat: true, title, pct: null })}</div><div class="log" id="mLog"></div>`;
  $("#modalYes").classList.add("hidden"); $("#modalNo").classList.add("hidden");
  $("#modal").classList.remove("hidden");
  let res = null, err = null;
  try { const { job } = await start(); res = await runJob(job, $("#mLog")); } catch (e) { err = e; }
  const p = $("#modalBody .pg-slot"); if (p) p.remove();
  const sum = err ? `<div class="banner err">${esc(err.message)}</div>`
    : res && res.total !== undefined ? `<div class="banner ${res.ok === res.total ? "" : "warn"}">Изменено ${res.ok} из ${res.total}${res.ok === res.total ? "" : " — подробности в журнале"}</div>`
    : res && res.same !== undefined ? `<div class="banner">Совпадает с Озоном: ${res.same} из ${res.total}</div>` : "";
  $("#modalBody").insertAdjacentHTML("beforeend", sum);
  return new Promise((ok) => {
    $("#modalYes").textContent = "Закрыть"; $("#modalYes").classList.remove("hidden");
    $("#modalNo").textContent = "Открыть журнал"; $("#modalNo").classList.toggle("hidden", !(res && res.entry));
    $("#modalYes").onclick = () => { $("#modal").classList.add("hidden"); ok(res); };
    $("#modalNo").onclick = () => { $("#modal").classList.add("hidden"); showTab("journal"); showEntry(res.entry); ok(res); };
  });
}

/* ---------------- выбор значения текстовой характеристики ---------------- */
// Список значений, которые уже есть в магазине (и свои добавленные), поиск, «+ Добавить своё».
// На компьютере — выпадает под полем, на телефоне — окно снизу во весь экран.
let PK = null;
function openPicker(anchor, o) {
  closePicker();
  PK = { anchor, view: VIEW, ch: CH, ...o };
  const el = $("#picker");
  const r = o.row;
  $("#pkTitle").textContent = r ? r.name : o.title || `Значение для выбранных: ${o.count} шт`;
  $("#pkQ").value = "";
  $("#pkQ").placeholder = PK.view.price ? "Впишите цену, например 1299" : "Поиск или новое значение";
  $("#pkQ").inputMode = PK.view.price ? "decimal" : "text";
  el.classList.remove("hidden");
  renderPicker();
  if (!matchMedia("(max-width: 700px)").matches) $("#pkQ").focus();
  else setTimeout(() => $("#pkQ").focus(), 50);
}
function closePicker() { PK = null; $("#picker").classList.add("hidden"); }
function placePicker() {
  const el = $("#picker");
  if (!PK || matchMedia("(max-width: 700px)").matches) { el.style.left = el.style.top = el.style.width = ""; return; }
  const a = PK.anchor.getBoundingClientRect(), w = Math.max(a.width, 340);
  el.style.width = w + "px";
  el.style.left = Math.max(8, Math.min(a.left, innerWidth - w - 8)) + "px";
  const below = innerHeight - a.bottom;
  el.style.top = (below > 330 || below > a.top ? a.bottom + 4 : Math.max(8, a.top - 4 - Math.min(380, el.offsetHeight))) + "px";
}
function liveCount(V, C) {      // сколько товаров категории будут с каждым значением (с учётом изменений)
  const m = new Map();
  for (const r of V.rows) { const k = finalOfV(V, C, r).k; if (k) m.set(k, (m.get(k) || 0) + 1); }
  return m;
}
function renderPicker() {
  if (!PK) return;
  const q = $("#pkQ").value.replace(/\s+/g, " ").trim(), ql = q.toLowerCase();
  const V = PK.view, C = PK.ch, cnt = liveCount(V, C), r = PK.row;
  if (V.price) {                     // цену только вписывают — без списка вариантов (1.16.1, просьба пользователя)
    const keep = !q ? `<div class="pk-it pk-keep ${r && C[r.pid] === undefined ? "on" : ""}" data-keep="1"><b>${r ? `не менять${r.cur.t ? ` (сейчас ${esc(rub(r.cur.t))})` : " (сейчас пусто)"}` : "не менять — убрать выбор"}</b></div>` : "";
    $("#pkList").innerHTML = (q ? `<div class="pk-it pk-add" data-add="1"><b>Цена ${esc(q)} ₽</b><span>Enter — поставить</span></div>` : `<div class="pk-more">Впишите цену в поле выше и нажмите Enter</div>`) + keep;
    placePicker();
    return;
  }
  const cur = r ? (C[r.pid] !== undefined ? V.options[C[r.pid]].k : r.cur.k) : PK.cur || null;
  const list = V.options.map((o, i) => ({ o, i, n: cnt.get(o.k) || 0 }))
    .filter((x) => !ql || x.o.t.toLowerCase().includes(ql))
    .sort((a, b) => b.n - a.n || (b.o.n_all || 0) - (a.o.n_all || 0) || a.o.t.localeCompare(b.o.t, "ru"));
  const exact = V.options.some((o) => o.t.toLowerCase() === ql);
  let h = "";
  // своё новое: сверху, если ничего не нашлось; иначе внизу (Enter выбирает первое найденное)
  const add = q && !exact ? `<div class="pk-it pk-add" data-add="1"><b>+ Добавить «${esc(q)}»</b><span>новое значение — сразу будет в списке и у других товаров</span></div>` : "";
  if (!list.length) h += add;
  if (!q) h += `<div class="pk-it pk-keep ${r && C[r.pid] === undefined ? "on" : ""}" data-keep="1"><b>${r ? `не менять${r.cur.t ? ` (сейчас ${esc(r.cur.t)})` : " (сейчас пусто)"}` : "не менять — убрать выбор"}</b></div>`;
  for (const x of list.slice(0, 300)) {
    const now = r && r.cur.k === x.o.k;
    const del = x.o.own && !x.n && !(x.o.n_all || 0);
    h += `<div class="pk-it ${cur === x.o.k ? "on" : ""}" data-i="${x.i}"><b>${esc(x.o.t)}</b>${rateHtml(x.o, V)}<span>${x.n ? `${x.n} шт в категории` : x.o.n_all ? `${x.o.n_all} шт в других категориях` : "своё, пока ни у кого"}${now ? " · сейчас" : ""}</span>${del ? `<button type="button" class="pk-del" data-del="${x.i}" title="Убрать из списка">✕</button>` : ""}</div>`;
  }
  if (list.length > 300) h += `<div class="pk-more">ещё ${list.length - 300} — уточните поиск</div>`;
  if (list.length) h += add;
  if (!list.length && !q) h += `<div class="pk-more">Значений пока нет — впишите первое в поле выше</div>`;
  $("#pkList").innerHTML = h;
  placePicker();
}
async function pickerAdd(t) {
  t = t.replace(/\s+/g, " ").trim();
  if (!t) return;
  const low = t.toLowerCase(), V = PK.view;
  if (V.price) {                     // цена: проверить число и не запоминать в списке магазина
    let r;
    try { r = await api("/api/text/value", { attr_id: V.attr.id, t, on: false }); } catch (e) { return toast(e.message, true); }
    let j = V.options.findIndex((o) => o.k === r.k);
    if (j < 0) { V.options.push({ k: r.k, t: r.t, id: 0, n: 0, n_all: 0, own: true, r: null, rn: 0 }); j = V.options.length - 1; }
    const p = PK; closePicker(); p.onPick(j);
    return;
  }
  let i = V.options.findIndex((o) => o.t.toLowerCase() === low);
  if (i < 0) {
    try {
      const r = await api("/api/text/value", { attr_id: V.attr.id, t, on: true });
      i = V.options.findIndex((o) => o.k === r.k);
      if (i < 0) { V.options.push({ k: r.k, t: r.t, id: 0, n: 0, n_all: 0, own: true, r: null, rn: 0 }); i = V.options.length - 1; }
      V.dict_size = V.options.length;
    } catch (e) { return toast(e.message, true); }
  }
  const p = PK; closePicker(); p.onPick(i);
}
$("#pkQ").addEventListener("input", renderPicker);
$("#pkQ").addEventListener("keydown", (e) => {
  if (e.key === "Escape") return closePicker();
  if (e.key !== "Enter") return;
  e.preventDefault();
  const first = $("#pkList .pk-add, #pkList [data-i]");
  if (!first) return;
  if (PK && PK.view.price) return pickerAdd($("#pkQ").value);
  if (first.dataset.add) pickerAdd($("#pkQ").value);
  else { const p = PK; closePicker(); p.onPick(+first.dataset.i); }
});
$("#pkList").addEventListener("click", async (e) => {
  if (!PK) return;
  const d = e.target.closest("[data-del]");
  if (d) {
    e.stopPropagation();
    const V = PK.view, o = V.options[+d.dataset.del];
    try {
      await api("/api/text/value", { attr_id: V.attr.id, t: o.t, on: false });
      V.options.splice(+d.dataset.del, 1);
      // номера вариантов после удалённого сдвинулись — пересчитать ручные изменения
      for (const C of new Set([PK.ch, V === VIEW ? CH : PK.ch]))
        for (const p of Object.keys(C)) { if (C[p] > +d.dataset.del) C[p]--; else if (C[p] === +d.dataset.del) delete C[p]; }
      if (PK.onDel) PK.onDel(+d.dataset.del);
      toast(`«${o.t}» убрано из списка`); renderPicker(); if (V === VIEW) renderView();
    } catch (err) { toast(err.message, true); }
    return;
  }
  const it = e.target.closest(".pk-it"); if (!it) return;
  if (it.dataset.add) return pickerAdd($("#pkQ").value);
  const p = PK; closePicker();
  p.onPick(it.dataset.keep ? null : +it.dataset.i);
});
$("#pkClose").onclick = closePicker;
document.addEventListener("mousedown", (e) => { if (PK && !e.target.closest("#picker") && !e.target.closest("[data-pick],[data-bulk=tset],#beModel")) closePicker(); });
window.addEventListener("resize", () => PK && placePicker());
window.addEventListener("scroll", () => PK && !matchMedia("(max-width: 700px)").matches && placePicker(), true);

/* ---------------- журнал ---------------- */
const STATUS = { ok: ["ok", "изменено"], failed: ["err", "ошибка"], pending: ["run", "Озон обрабатывает"], skipped: ["", "пропущено"], wait: ["warn", "не отправлено"] };
async function loadJournal() {
  $("#jOne").classList.add("hidden"); $("#jList").classList.remove("hidden");
  try {
    const r = await api("/api/journal");
    $("#jItems").innerHTML = r.items.length ? r.items.map((e) => `<div class="bitem j" data-id="${esc(e.id)}">
      <div><div class="t">${esc(dt(e.time.replace(" ", "T")))}</div><div class="m">${e.kind === "rollback" ? "откат" : e.kind === "create" ? "новая партия" : "изменение"}${e.demo ? " · демо" : ""}</div></div>
      <div><div class="t">${esc(e.category)}</div><div class="m">«${esc(e.attr_name)}»</div></div>
      <div><div class="t">${e.count}</div><div class="m">товаров</div></div>
      <div class="jstat">${Object.entries(e.stat).map(([k, n]) => `<span class="chip ${(STATUS[k] || [""])[0]}">${(STATUS[k] || ["", k])[1]}: ${n}</span>`).join("")}${e.rolled_back ? '<span class="chip plain">откачено</span>' : ""}</div>
      <div class="arrow">›</div></div>`).join("") : `<div class="empty-state">Изменений пока не было</div>`;
    $$("#jItems .bitem").forEach((el) => (el.onclick = () => showEntry(el.dataset.id)));
  } catch (e) { toast(e.message, true); }
}
async function showEntry(id) {
  let e;
  try { e = await api("/api/journal/get", { id }); } catch (err) { return toast(err.message, true); }
  $("#jList").classList.add("hidden"); $("#jOne").classList.remove("hidden");
  const val = (vs) => (vs || []).map((v) => v.value).filter(Boolean).join(", ") || "—";
  const created = e.attr_id === "create";      // «+ Новая партия»: откат — карточки в архив
  const canRb = !(created && e.kind === "rollback") && e.items.some((it) => it.status === "ok" || it.status === "pending");
  $("#jOne").innerHTML = `<div class="back" id="jBack">‹ Журнал</div>
    <div class="card"><div class="bhead"><h2>${e.kind === "rollback" ? "Откат" : e.kind === "create" ? "Новая партия" : "Изменение"} «${esc(e.attr_name)}» · ${esc(e.category)}</h2>
      <div class="actions"><button class="btn soft" id="jVerify">Сверить с Озоном</button>${canRb ? `<button class="btn danger" id="jRb">Откатить</button>` : ""}</div></div>
      <div class="meta"><div class="k"><span>Когда</span><b>${esc(dt(e.time.replace(" ", "T")))}</b></div><div class="k"><span>Товаров</span><b>${e.items.length}</b></div>
      ${e.group ? `<div class="k"><span>Группа «Статистики»</span><b>${esc(e.group)}</b></div>` : ""}${e.model ? `<div class="k"><span>Модель</span><b>${esc(e.model)}</b></div>` : ""}
      ${e.verified ? `<div class="k"><span>Сверено</span><b>${esc(dt(e.verified.replace(" ", "T")))}</b></div>` : ""}
      ${e.rollback_of ? `<div class="k"><span>Откат изменения</span><b class="link" id="jOrig">${esc(e.rollback_of)}</b></div>` : ""}
      ${e.rolled_back ? `<div class="k"><span>Откачено</span><b class="link" id="jRbLink">${esc(e.rolled_back)}</b></div>` : ""}</div>
      ${e.rolled_back ? `<div class="banner warn" style="margin-top:14px">Это изменение уже откатывали. Повторный откат снова вернёт старые значения.</div>` : ""}
    </div>
    <div class="card"><table class="grid jt"><thead><tr><th>Товар</th><th>Было</th><th></th><th>Стало</th><th>Статус</th></tr></thead><tbody>
      ${e.items.map((it) => `<tr><td class="nm"><div class="pname" title="${esc(it.name)}">${esc(it.name)}</div><div class="muted small">SKU ${esc(it.sku || "—")} · ${esc(it.offer_id)}</div></td>
        <td class="jo" data-l="Было">${esc(val(it.old))}</td><td class="muted ja">→</td><td class="jn" data-l="Стало"><b>${esc(val(it.new))}</b></td>
        <td class="js"><span class="chip ${(STATUS[it.status] || [""])[0]}">${(STATUS[it.status] || ["", it.status])[1]}</span>${it.error ? `<div class="err-text">${esc(it.error)}</div>` : ""}</td></tr>`).join("")}
    </tbody></table></div>`;
  $("#jBack").onclick = loadJournal;
  if ($("#jOrig")) $("#jOrig").onclick = () => showEntry(e.rollback_of);
  if ($("#jRbLink")) $("#jRbLink").onclick = () => showEntry(e.rolled_back);
  $("#jVerify").onclick = async () => { await runInModal("Сверяю с Озоном…", () => api("/api/journal/verify", { id })); showEntry(id); };
  if ($("#jRb")) $("#jRb").onclick = async () => {
    const n = e.items.filter((it) => it.status === "ok" || it.status === "pending").length;
    if (created && !(await modal(`<h3>Отправить новые карточки в архив?</h3><p>${n} карточек этой партии уйдут в архив Озона. Удалить их совсем можно в кабинете.</p>`, "В архив"))) return;
    if (!created && !(await modal(`<h3>Откатить изменение?</h3><p>${n} товарам вернутся значения «Было». Откат тоже попадёт в журнал — его можно отменить так же.</p>`, "Откатить"))) return;
    const r = await runInModal("Откатываю…", () => api("/api/journal/rollback", { id }));
    VIEW && loadView();
    if (r && r.entry) showEntry(r.entry); else showEntry(id);
  };
}

/* ---------------- настройки ---------------- */
let UNITS = [];
function renderSettings() {
  const p = APP.profile, s = p.settings;
  $("#sName").value = p.name || ""; $("#sClient").value = p.client_id || "";
  $("#sKey").value = ""; $("#sKey").placeholder = p.api_key_set ? "ключ сохранён — введите новый, чтобы заменить" : "";
  $("#sDemo").checked = !!p.demo;
  $("#keyHelp").open = !p.demo && !p.api_key_set;   // новый магазин — подсказка о ключе сразу открыта
  $("#sDb").value = p.ozon_data_db || "";
  statShops(p.ozon_data_shop || "");
  UNITS = s.units.map((u) => ({ u, on: !s.units_off.includes(u) }));
  renderUnits();
  $("#sSame").checked = !!s.same_number_first; $("#sErr").value = s.max_error;
  $("#sHours").value = s.batch_hours; $("#sMax").value = s.batch_max;
  $("#sNever").value = (p.never || []).join("\n");
  MENU = [...(p.menu_attrs || [])]; renderMenu();
  api("/api/attr_names").then((r) => { $("#menuNames").innerHTML = r.names.map((n) => `<option value="${esc(n)}">`).join(""); }).catch(() => {});
  $("#aboutSub").textContent = `Версия ${APP.version.version} от ${APP.version.date.split("-").reverse().join(".")}`;
  $("#changeLog").innerHTML = APP.version.changes.map(([v, d, items]) => `<div class="ver"><b>${esc(v)}</b><span>${d.split("-").reverse().join(".")}</span><ul>${items.map((i) => `<li>${esc(i)}</li>`).join("")}</ul></div>`).join("");
  $("#dataDir").textContent = APP.data_dir;
  $("#shops").innerHTML = APP.profiles.map((q) => `<div class="shop-row"><b>${esc(q.name)}</b>${q.demo ? '<span class="chip plain">демо</span>' : ""}${q.id === p.id ? '<span class="chip ok">выбран</span>' : ""}
    <div class="acts">${q.id !== p.id ? `<span class="link" data-pick="${esc(q.id)}">Выбрать</span>` : ""}<span class="link" data-del="${esc(q.id)}" style="color:var(--err)">Удалить</span></div></div>`).join("");
}
let MENU = [];
function renderMenu() {
  $("#menuList").innerHTML = MENU.length ? MENU.map((n, i) => `<div class="unit-r"><span class="n">${i + 1}</span><b>${esc(n)}</b>
    <div class="ud"><button data-mup="${i}" ${i === 0 ? "disabled" : ""}>▲</button><button data-mdn="${i}" ${i === MENU.length - 1 ? "disabled" : ""}>▼</button><button data-mdel="${i}" title="Убрать">✕</button></div></div>`).join("")
    : `<div class="muted small">Список пуст — в меню все характеристики категории</div>`;
}
$("#menuList").addEventListener("click", (e) => {
  const d = e.target.dataset;
  if (d.mup !== undefined) { const i = +d.mup; [MENU[i - 1], MENU[i]] = [MENU[i], MENU[i - 1]]; }
  else if (d.mdn !== undefined) { const i = +d.mdn; [MENU[i + 1], MENU[i]] = [MENU[i], MENU[i + 1]]; }
  else if (d.mdel !== undefined) MENU.splice(+d.mdel, 1);
  else return;
  renderMenu();
});
function menuAdd() {
  const n = $("#menuAdd").value.replace(/\s+/g, " ").trim();
  if (!n) return;
  if (!MENU.some((x) => x.toLowerCase() === n.toLowerCase())) MENU.push(n);
  $("#menuAdd").value = ""; renderMenu();
}
$("#menuAddBtn").onclick = menuAdd;
$("#menuAdd").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); menuAdd(); } });
$("#menuSave").onclick = async () => {
  try {
    await api("/api/settings/save", { menu_attrs: MENU });
    $("#menuMsg").textContent = "Сохранено"; setTimeout(() => ($("#menuMsg").textContent = ""), 2500);
    await loadState(); renderSettings(); if ($("#catSel").value) loadAttrs();
  } catch (e) { toast(e.message, true); }
};
function renderUnits() {
  $("#unitList").innerHTML = UNITS.map((x, i) => `<div class="unit-r ${x.on ? "" : "off"}"><span class="n">${i + 1}</span><b>${x.u}</b>
    <label class="switch"><input type="checkbox" data-uon="${i}" ${x.on ? "checked" : ""}><span class="sw"></span></label>
    <div class="ud"><button data-uup="${i}" ${i === 0 ? "disabled" : ""}>▲</button><button data-udn="${i}" ${i === UNITS.length - 1 ? "disabled" : ""}>▼</button></div></div>`).join("");
}
$("#unitList").addEventListener("click", (e) => {
  const up = e.target.dataset.uup, dn = e.target.dataset.udn;
  if (up !== undefined) { const i = +up; [UNITS[i - 1], UNITS[i]] = [UNITS[i], UNITS[i - 1]]; renderUnits(); }
  if (dn !== undefined) { const i = +dn; [UNITS[i + 1], UNITS[i]] = [UNITS[i], UNITS[i + 1]]; renderUnits(); }
});
$("#unitList").addEventListener("change", (e) => { if (e.target.dataset.uon !== undefined) { UNITS[+e.target.dataset.uon].on = e.target.checked; renderUnits(); } });
$("#vSave").onclick = async () => {
  try {
    await api("/api/settings/save", { settings: { units: UNITS.map((x) => x.u), units_off: UNITS.filter((x) => !x.on).map((x) => x.u), same_number_first: $("#sSame").checked, max_error: $("#sErr").value, batch_hours: $("#sHours").value, batch_max: $("#sMax").value }, never: $("#sNever").value });
    $("#vMsg").textContent = "Сохранено"; setTimeout(() => ($("#vMsg").textContent = ""), 2500);
    await loadState(); renderSettings(); if (VIEW) loadView();
  } catch (e) { toast(e.message, true); }
};
$("#sSave").onclick = async () => {
  try {
    await api("/api/profile/save", { name: $("#sName").value, client_id: $("#sClient").value, api_key: $("#sKey").value, demo: $("#sDemo").checked });
    $("#sMsg").textContent = "Сохранено"; setTimeout(() => ($("#sMsg").textContent = ""), 2500);
    await loadState(); renderSettings();
  } catch (e) { toast(e.message, true); }
};
async function statShops(sel, path) {
  const box = $("#sStatShop");
  try {
    const r = await api("/api/stat/shops", path === undefined ? {} : { path });
    box.innerHTML = `<option value="">по Client-Id${r.shop && !sel ? ": " + esc((r.shops.find((x) => x.code === r.shop) || {}).name || r.shop) : ""}</option>`
      + r.shops.map((x) => `<option value="${esc(x.code)}" ${x.code === sel ? "selected" : ""}>${esc(x.name)}${x.client_id ? " · " + esc(x.client_id) : ""}</option>`).join("");
    $("#dbMsg").innerHTML = r.error ? `<span class="err-text">${esc(r.error)}</span>` : `<span class="good">База читается:</span> ${esc(r.path)}`;
  } catch (e) { $("#dbMsg").innerHTML = `<span class="err-text">${esc(e.message)}</span>`; }
}
$("#dbCheck").onclick = () => statShops($("#sStatShop").value, $("#sDb").value);
$("#dbSave").onclick = async () => {
  try {
    await api("/api/profile/save", { ozon_data_db: $("#sDb").value, ozon_data_shop: $("#sStatShop").value });
    await loadState(); renderSettings(); if (VIEW) loadView();
  } catch (e) { toast(e.message, true); }
};
$("#sCheck").onclick = async () => {
  $("#sMsg").textContent = "";
  try {
    const r = await pgWait("#sMsg", "Проверяю ключ в Озоне", api("/api/check"));
    $("#sMsg").innerHTML = `<span class="good">Подключено.</span> Роли ключа: ${esc(r.roles.join(", ") || "—")}` + (r.expires_at ? `. Ключ действует до ${esc(String(r.expires_at).slice(0, 10).split("-").reverse().join("."))}` : "") + (r.missing.length ? `<div class="err-text">Ключу не хватает методов: ${esc(r.missing.join(", "))} — сделайте новый ключ с ролями из подсказки ниже (или Admin)</div>` : "");
  } catch (e) { $("#sMsg").innerHTML = `<span class="err-text">${esc(e.message)}</span>`; }
};
$("#shops").addEventListener("click", async (e) => {
  const pick = e.target.dataset.pick, del = e.target.dataset.del;
  if (pick) { await api("/api/profile/select", { id: pick }); APP.shop = pick; VIEW = null; CH = {}; PEND = {}; $("#viewCard").classList.add("hidden"); await init(); showTab("settings"); }
  if (del) {
    const q = APP.profiles.find((x) => x.id === del);
    if (!(await modal(`<h3>Удалить магазин «${esc(q.name)}»?</h3><p>Ключ и настройки магазина будут удалены из программы. В Озоне ничего не изменится.</p>`, "Удалить"))) return;
    await api("/api/profile/delete", { id: del }); if (APP.shop === del) APP.shop = null; VIEW = null; $("#viewCard").classList.add("hidden"); await init(); showTab("settings");
  }
});
$("#shopNew").onclick = async () => {
  if (!(await modal(`<h3>Новый магазин</h3><input id="newShop" placeholder="Название магазина">`, "Создать"))) return;
  APP.shop = (await api("/api/profile/new", { name: ($("#newShop") || {}).value || "" })).id;
  VIEW = null; $("#viewCard").classList.add("hidden"); await init(); showTab("settings");
};
$("#modalBody").addEventListener("input", (e) => { if (e.target.id === "newShop") $("#modalBody").dataset.v = e.target.value; });
$("#shopDemo").onclick = async () => {
  APP.shop = (await api("/api/profile/new", { name: "Демо-магазин", demo: true })).id;
  VIEW = null; $("#viewCard").classList.add("hidden"); await init(); showTab("main");
  $("#loadBtn").click();
};
$("#dExport").onclick = () => { const a = document.createElement("a"); a.href = "/export" + (APP.shop ? "?shop=" + encodeURIComponent(APP.shop) : ""); document.body.appendChild(a); a.click(); a.remove(); toast("Файл с настройками сохранён в «Загрузки»"); };
$("#dImport").onclick = () => $("#dFile").click();
$("#dFile").onchange = async (e) => {
  const f = e.target.files[0]; e.target.value = ""; if (!f) return;
  try { const data = JSON.parse(await f.text()); const r = await api("/api/import", { data }); toast(`Загружено магазинов: ${r.imported}`); await init(); showTab("settings"); }
  catch (err) { toast(err instanceof SyntaxError ? "Это не файл настроек" : err.message, true); }
};
$("#dOpen").onclick = () => api("/api/open").catch((e) => toast(e.message, true));
$("#quitBtn").onclick = async () => {
  if (!(await modal("<h3>Закрыть программу?</h3><p>Настройки и журнал сохранятся.</p>", "Закрыть"))) return;
  try { await api("/api/quit"); document.body.innerHTML = '<div style="display:grid;place-items:center;height:100vh;color:#7b8092;font:15px system-ui">Программа закрыта. Эту вкладку можно закрыть.</div>'; }
  catch (e) { toast(e.message, true); }
};

async function checkUpdate(force, quiet) {
  try {
    const ask = api("/api/update", { force: !!force });
    const r = quiet ? await ask : await pgWait("#updRes", "Проверяю обновления", ask);
    const box = r.ok ? (r.newer
      ? `<div class="upd new"><b>Доступна версия ${esc(r.latest)}</b>${APP.server ? '<span class="muted">обновляется на сервере</span>' : `<a class="btn primary sm" href="${esc(r.url)}" target="_blank" rel="noopener">Скачать</a>`}<a class="link" href="${esc(r.page)}" target="_blank" rel="noopener">Что нового</a></div>`
      : `<div class="upd">У вас последняя версия (${esc(APP.version.version)})</div>`)
      : `<div class="upd">Не удалось проверить обновления: ${esc(r.error)}</div>`;
    if (!quiet || r.newer) $("#updRes").innerHTML = box;
    const f = $("#verUpd");
    if (r.ok && r.newer) { f.textContent = APP.server ? `доступна ${r.latest}` : `доступна ${r.latest} — скачать`; f.href = APP.server ? r.page : r.url; }
    else { f.textContent = ""; f.removeAttribute("href"); }
  } catch (e) { if (!quiet) $("#updRes").innerHTML = `<div class="upd">${esc(e.message)}</div>`; }
}
$("#updCheck").onclick = () => checkUpdate(true);

/* ================= старт ================= */
async function init() {
  await loadState();
  if (APP.catalog.loaded_at) await loadAttrs();
  const tab = lsGet("tab") || "main";
  showTab(tab);
}
init().then(() => checkUpdate(false, true)).catch((e) => toast(e.message, true));
if ("serviceWorker" in navigator) navigator.serviceWorker.register("sw.js").catch(() => {});

/* ── Удобства интерфейса (общие для программ Ozon) ──
   1) шапка длинной таблицы остаётся на экране при прокрутке страницы;
   2) длинное пояснение под заголовком карточки — первая фраза и «?» (по нажатию — весь текст). */
window.UIX_BARS = ".top, .selbar";
(function () {
  const topH = () => {
    let h = 0;
    for (const el of document.querySelectorAll(window.UIX_BARS || ".top, header.top, .topbar")) {
      const cs = getComputedStyle(el), r = el.getBoundingClientRect();
      // закреплённая полоса считается, только когда она и правда прижата к верху экрана
      if ((cs.position === "sticky" || cs.position === "fixed") && r.height && r.top <= (parseFloat(cs.top) || 0) + 1) h = Math.max(h, r.bottom);
    }
    return Math.max(0, h);
  };
  let queued = false;
  function stick() {
    queued = false;
    const off = topH();
    for (const t of document.querySelectorAll(window.UIX_TABLES || "table.grid")) {
      const head = t.tHead;
      if (!head || !t.offsetParent) continue;
      const box = t.parentElement;      // таблица в своей прокрутке по высоте — там шапка уже своя
      if (box && box.clientHeight + 2 < t.offsetHeight && getComputedStyle(box).overflowY !== "visible") continue;
      const r = t.getBoundingClientRect(), hh = head.getBoundingClientRect().height;
      const tall = r.height > hh * 6 && r.height > 320;
      const y = tall ? Math.min(Math.max(0, off - r.top), r.height - hh * 3) : 0;
      if (y > 0) {
        head.classList.add("stuck");
        head.style.transform = "translateY(" + y + "px)";
      } else if (head.classList.contains("stuck")) {
        head.classList.remove("stuck");
        head.style.transform = "";
      }
    }
  }
  const later = () => { if (!queued) { queued = true; requestAnimationFrame(stick); } };
  addEventListener("scroll", later, { passive: true });
  addEventListener("resize", later);
  document.addEventListener("click", () => setTimeout(later, 50), true);

  const LIMIT = 120;
  function firstSentence(s) {
    const m = s.match(/^(.{20,}?[.!?])\s+(?=[А-ЯЁA-Z«(])/);
    return m && m[1].length < s.length - 15 ? m[1] : null;
  }
  function fold(p) {
    if (p.dataset.fold || p.id || p.children.length) return;
    const full = p.textContent.trim();
    if (full.length <= LIMIT) return;
    const first = firstSentence(full);
    if (!first) return;
    p.dataset.fold = "1";
    p.textContent = "";
    const short = document.createElement("span");
    short.textContent = first;
    const rest = document.createElement("span");
    rest.className = "fold-rest";
    rest.textContent = " " + full.slice(first.length).trim();
    rest.hidden = true;
    const q = document.createElement("button");
    q.type = "button";
    q.className = "fold-q";
    q.textContent = "?";
    q.title = "Подробнее";
    q.setAttribute("aria-expanded", "false");
    q.onclick = (e) => {
      e.preventDefault(); e.stopPropagation();
      rest.hidden = !rest.hidden;
      q.textContent = rest.hidden ? "?" : "×";
      q.title = rest.hidden ? "Подробнее" : "Свернуть";
      q.setAttribute("aria-expanded", String(!rest.hidden));
    };
    p.append(short, rest, " ", q);
  }
  function foldAll() { document.querySelectorAll(window.UIX_FOLD || "p.sub, .card-h p").forEach(fold); }
  let foldQueued = false;
  const foldLater = () => { if (!foldQueued) { foldQueued = true; setTimeout(() => { foldQueued = false; foldAll(); later(); }, 60); } };
  function start() { foldAll(); new MutationObserver(foldLater).observe(document.body, { childList: true, subtree: true }); }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start); else start();
  window.uixFold = foldAll;
  window.uixStick = later;
})();
