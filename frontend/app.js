"use strict";

const STATUS_LABEL = {
  new: "Новое",
  watch: "⭐ На контроле",
  authentic: "✓ Оригинал",
  bought: "🛒 Куплено",
  sold: "💰 Продано",
  fake: "✕ Паль",
  skipped: "Скип",
};

const TYPE_LABEL = {
  both: "👕+👟 Одежда и обувь",
  clothing: "👕 Только одежда",
  footwear: "👟 Только обувь",
};

const COND_OPTIONS = [
  { grade: "", label: "🤖 Авто-оценка (по тексту, параметрам и цене)" },
  { grade: "new_tag", label: "🏷️ Новое с биркой (10/10)" },
  { grade: "like_new", label: "✨ Как новое / Идеал (9–9.5/10)" },
  { grade: "excellent", label: "🟢 Отличное (8–8.5/10)" },
  { grade: "good", label: "🟡 Хорошее б/у (5.5–7.5/10)" },
  { grade: "fair", label: "🟠 С нюансами / под уход (2–5/10)" },
];

const PRESETS = {
  mix: { query: "Stone Island, Carhartt, New Balance, Nike", type: "both", max: "13000" },
  clothing: { query: "Stone Island куртка, Carhartt толстовка, Ralph Lauren свитер, CP Company", type: "clothing", max: "14000" },
  footwear: { query: "New Balance кроссовки, Nike Air, Salomon кроссовки, Asics", type: "footwear", max: "10000" },
  archive: { query: "Raf Simons, Rick Owens, Maison Margiela, Helmut Lang", type: "both", max: "30000" },
  gorp: { query: "Arc'teryx, The North Face, Salomon, Patagonia", type: "both", max: "16000" },
  casual: { query: "Ralph Lauren, Barbour, Lacoste, Fred Perry", type: "clothing", max: "9500" },
  lux: { query: "Prada, Balenciaga, Loro Piana, Burberry", type: "both", max: "28000" },
  drip: { query: "Barbour, Fred Perry, Lyle & Scott, Lacoste, Napapijri, Ellesse", type: "clothing", max: "1200" },
};

const SOURCE_META = {
  avito: { label: "Avito", emoji: "🟢" },
  youla: { label: "Юла", emoji: "🟣" },
  meshok: { label: "Мешок", emoji: "🟠" },
  manual: { label: "Вручную", emoji: "✍️" },
};
const ALL_SOURCES = ["avito", "youla", "meshok"];

let filtersCache = [];
let activeSource = "";
let onlyFatFeed = false;
let onlyAuctionFeed = false;
let hideFakesFeed = false;
let fatSource = "";
let fatSettings = { fat_min_profit: 4000, fat_min_roi: 40 };
let listingsById = new Map();
let activeCategory = "";
let onlyDeliveryFeed = false;
let onlyDropFeed = false;
let activeDealStatus = "watch";
let inspectState = { id: null, imgIdx: 0, images: [] };
let commissionPct = 7.0;
let progressTimer = null;
// v4.0
let appSettings = {};
let sizeOptions = { clothing: ["XS", "S", "M", "L", "XL", "XXL", "3XL"], footwear: ["38", "39", "40", "41", "42", "42.5", "43", "44", "45", "46"] };

// ---------- Тема оформления ----------
(function initTheme() {
  const btn = document.getElementById("theme-toggle");
  const meta = document.querySelector('meta[name="theme-color"]');
  const apply = (theme) => {
    document.documentElement.setAttribute("data-theme", theme);
    btn.textContent = theme === "dark" ? "🌙" : "☀️";
    if (meta) meta.setAttribute("content", theme === "dark" ? "#0a0d14" : "#f3f5fa");
  };
  apply(localStorage.getItem("auto_avito_theme") === "light" ? "light" : "dark");
  btn.addEventListener("click", () => {
    const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    localStorage.setItem("auto_avito_theme", next);
    apply(next);
  });
})();

// ---------- Утилиты ----------
async function api(method, path, body) {
  const opts = { method, headers: {} };
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  let res;
  try {
    res = await fetch(path, opts);
  } catch (_) {
    // «Failed to fetch» — сервер не запущен или окно start.bat закрыто
    throw new Error("Сервер Auto-Avito не отвечает — проверьте, что окно start.bat открыто, и обновите страницу");
  }
  if (!res.ok) {
    let msg = `Ошибка HTTP ${res.status}`;
    try {
      const d = await res.json();
      if (typeof d.detail === "string") msg = d.detail;
      else if (Array.isArray(d.detail) && d.detail.length) msg = `Неверные данные: ${d.detail[0].msg || msg}`;
    } catch (_) {}
    throw new Error(msg);
  }
  if (res.status === 204) return null;
  return res.json();
}

function toast(msg, isError = false) {
  const t = document.getElementById("toast");
  t.textContent = msg;
  t.style.borderColor = isError ? "var(--red)" : "var(--accent)";
  t.classList.remove("hidden");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.add("hidden"), 4000);
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])
  );
}

function scoreColor(s) {
  if (s >= 75) return "var(--green)";
  if (s >= 50) return "var(--yellow)";
  return "#60a5fa";
}

// v5.7: в href — только http(s)-ссылки (javascript:/data: из импорта или чужой страницы не пройдут)
function safeUrl(u) {
  const s = String(u || "").trim();
  return /^https?:\/\//i.test(s) ? s : "#";
}

function fmtPrice(p) {
  if (p == null) return "—";
  return new Intl.NumberFormat("ru-RU").format(p) + " ₽";
}

function valOrNull(elId) {
  // v5.9 💰: любая цена — «12 500», «12500.50», «0» → целые рубли; мусор/минус → без границы (а не ошибка 422)
  const v = String(document.getElementById(elId).value || "").replace(/[\s\u00a0]/g, "").replace(",", ".");
  if (v === "") return null;
  const n = Number(v);
  return Number.isFinite(n) && n >= 0 ? Math.round(n) : null;
}

// v5.4 🔎: виды вещей (чипы «Что ищем», бейдж на карточке, фильтр ленты)
const KIND_LABELS = {
  jackets: "🧥 Куртки", sweaters: "🧶 Кофты и худи", tshirts: "👕 Футболки", pants: "👖 Штаны",
  jeans: "👖 Джинсы", glasses: "🕶 Очки", accessories: "👜 Аксессуары", footwear: "👟 Обувь",
};

function debounce(fn, ms) {
  let timer;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
}

// Закрытие модалок по кнопке, фону и Esc
document.querySelectorAll("[data-close-modal]").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.getElementById(btn.dataset.closeModal).classList.add("hidden");
  });
});

document.querySelectorAll(".modal").forEach((m) => {
  m.addEventListener("click", (e) => {
    if (e.target === m) m.classList.add("hidden");
  });
});

// ---------- Навигация ----------
document.querySelectorAll(".nav-btn").forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});

function switchTab(tab) {
  document.querySelectorAll(".nav-btn").forEach((b) =>
    b.classList.toggle("active", b.dataset.tab === tab)
  );
  document.querySelectorAll(".tab").forEach((sec) =>
    sec.classList.toggle("active", sec.id === "tab-" + tab)
  );
  if (tab === "feed") {
    loadFeed();
    loadFeedBrands();
    refreshCounters();
  } else if (tab === "fat") {
    loadFat();
  } else if (tab === "review") {
    loadReview();
  } else if (tab === "deals") {
    loadDeals();
  } else if (tab === "cart") {
    loadCart();
  } else if (tab === "filters") {
    loadFilters();
  } else if (tab === "photo") {
    loadPhotoTab();
  } else if (tab === "logs") {
    loadScanLogs();
  } else if (tab === "settings") {
    loadSettings();
    refreshLocalAI();
    refreshOllama();
  } else if (tab === "stats") {
    loadStats();
  } else if (tab === "about") {
    loadAbout();
  }
}

let brandsBase = "";
async function initBrandsAutocomplete() {
  try {
    const r = await api("GET", "/api/brands");
    const dl = document.getElementById("brands-datalist");
    brandsBase = (r.brands || []).map((b) => `<option value="${esc(b)}"></option>`).join("");
    dl.innerHTML = brandsBase;
  } catch (_) {}
}
// v5.9 📚 подсказки из большой базы: бренды и модели по мере ввода (последняя часть после запятой)
let suggestTimer = null;
let suggestSeq = 0;
function catalogSuggest(input) {
  clearTimeout(suggestTimer);
  suggestTimer = setTimeout(async () => {
    const val = input.value;
    const cut = val.lastIndexOf(",");
    const head = cut >= 0 ? val.slice(0, cut + 1) + " " : "";
    const part = (cut >= 0 ? val.slice(cut + 1) : val).trim();
    const dl = document.getElementById("brands-datalist");
    if (part.length < 2) { if (brandsBase) dl.innerHTML = brandsBase; return; }
    const seq = ++suggestSeq;
    try {
      const r = await api("GET", `/api/catalog/suggest?q=${encodeURIComponent(part)}&limit=15`);
      if (seq !== suggestSeq) return;
      const opts = (r.items || []).map((x) => {
        const band = x.band && x.band[0] ? ` · б/у ${Math.round(x.band[0] / 1000)}–${Math.round(x.band[1] / 1000)} тыс. ₽` : "";
        return `<option value="${esc(head + x.query)}" label="${esc((x.kind === "model" ? "👟 модель" : "🏷 бренд") + band)}"></option>`;
      });
      if (opts.length) dl.innerHTML = opts.join("");
    } catch (_) { /* подсказки не обязательны */ }
  }, 180);
}
document.querySelectorAll('input[list="brands-datalist"]').forEach((el) => el.addEventListener("input", () => catalogSuggest(el)));

async function loadFeedBrands() {
  try {
    const r = await api("GET", "/api/feed-brands");
    const sel = document.getElementById("filter-brand");
    const cur = sel.value;
    sel.innerHTML =
      `<option value="">Все бренды</option>` +
      (r.brands || []).map((b) => `<option value="${esc(b)}">${esc(b)}</option>`).join("");
    if ((r.brands || []).includes(cur)) sel.value = cur;
  } catch (_) {}
}

async function refreshCounters() {
  try {
    const [st, sc] = await Promise.all([
      api("GET", "/api/stats"),
      api("GET", "/api/scan/status"),
    ]);
    document.getElementById("badge-total").textContent = st.total ?? 0;
    document.getElementById("badge-review").textContent = st.new_to_review ?? 0;
    // v4.0: бейдж совпадает с вкладками раздела (⭐ контроль + ✓ подлинные + 🛒 куплено + 💰 продано)
    const dealsCount =
      (st.by_status?.watch || 0) +
      (st.by_status?.authentic || 0) +
      (st.by_status?.bought || 0) +
      (st.by_status?.sold || 0);
    document.getElementById("badge-watch").textContent = dealsCount;
    document.getElementById("badge-fat").textContent = st.fat_count ?? 0;
    const cartBadge = document.getElementById("badge-cart");
    if (cartBadge) cartBadge.textContent = st.favorite_count ?? 0;

    const side = document.getElementById("side-status");
    if (sc.running) {
      side.textContent = `⏳ ${sc.progress_label || "Сканирование…"}`;
    } else if (appSettings.sniper_enabled && sc.sniper_last_at) {
      side.title = sc.sniper_phase_label || "";
      side.textContent = `🎯${sc.sniper_night ? "🌙" : sc.sniper_phase === "peak" ? "🔥" : ""} Снайпер: ${sc.sniper_last_at.slice(11, 19)} · новых +${sc.sniper_last_new || 0}${sc.sniper_next_sec ? ` · след. через ~${sc.sniper_next_sec} с` : ""}${sc.sniper_last_error ? " · ⚠️ " + sc.sniper_last_error : ""}`;
    } else if (sc.last_scan_at) {
      const eng = sc.last_engine && sc.last_engine.includes("browser") ? "Браузер" : "Chrome TLS";
      const fatTxt = sc.last_fat ? ` · 🔥 ${sc.last_fat}` : "";
      side.textContent = `Скан: +${sc.last_found} годных${fatTxt} (${eng})`;
    } else {
      side.textContent = sc.has_cookies
        ? `🟢 Гостевой режим (${sc.guest?.current || "p1"}) · готов`
        : `Готов: ${(sc.sources_enabled || ALL_SOURCES).map((x) => SOURCE_META[x]?.label || x).join(" · ")}`;
    }
  } catch (_) {}
}

// ---------- Карточка объявления ----------
function rememberListings(items) {
  items.forEach((it) => listingsById.set(String(it.id), it));
}

// ---------------------------------------------------------------------------
// v3.5 Smart Analyst: светофор легитности, сезонность, Decision Explainer, пробив фото
// ---------------------------------------------------------------------------
const LEGIT_META = {
  red: { cls: "legit-red", icon: "🔴", text: "Паль?" },
  yellow: { cls: "legit-yellow", icon: "🟡", text: "Проверить" },
  green: { cls: "legit-green", icon: "🟢", text: "Легит" },
};

function legitBadgeHtml(l) {
  const m = LEGIT_META[l.legit];
  if (!m) return "";
  const tip = [l.legit_label, ...(l.legit_reasons || []), l.tag_hint ? `Запроси: ${l.tag_hint}` : ""].filter(Boolean).join(" · ");
  return `<span class="legit-badge ${m.cls}" title="${esc(tip)}">${m.icon} ${m.text}</span>`;
}

// v3.6: 🤖 ИИ-антиреплика — вердикт, теги, объяснение
function aiEnabled(l) {
  return !!(l && l.ai && l.ai.enabled && l.ai.verdict);
}

function aiBadgeHtml(l) {
  if (!aiEnabled(l)) return "";
  const a = l.ai;
  const tip = [a.label, a.summary, `Уверенность ИИ: ${a.confidence}%`].filter(Boolean).join(" · ");
  return `<span class="ai-badge ai-${esc(a.verdict)}" title="${esc(tip)}">🤖 ${esc(a.label)} <b>${a.prob}%</b></span>`;
}

function aiTagsHtml(l, limit) {
  if (!aiEnabled(l)) return "";
  const tags = (l.ai.tags || []).filter((t) => t.id !== l.ai.verdict).slice(0, limit || 99);
  if (!tags.length) return "";
  return `<div class="ai-tags">${tags.map((t) =>
    `<span class="ai-tag tone-${esc(t.tone || "info")}" title="${esc(t.why || "")}">${esc(t.emoji)} ${esc(t.text)}</span>`).join("")}</div>`;
}

function aiBoxHtml(l) {
  if (!aiEnabled(l)) return "";
  const a = l.ai;
  const reasons = (a.reasons || []).map((r) =>
    `<li class="${r.weight > 0 ? "neg" : "pos"}"><span class="w">${r.weight > 0 ? "+" : ""}${r.weight}</span> ${esc(r.text)}</li>`).join("");
  const checklist = (a.checklist || []).map((c) => `<li>${esc(c)}</li>`).join("");
  const strictLbl = { max: "максимальная", high: "высокая", hunter: "⚖️ охотник", normal: "обычная" }[a.strictness] || a.strictness;
  return `<div class="ai-box ai-${esc(a.verdict)}">
    <div class="ai-head">
      <b>🤖 ИИ-проверка оригинальности: ${esc(a.label)}</b>
      <span class="muted">строгость: ${esc(strictLbl)}</span>
    </div>
    <div class="ai-meter" title="Вероятность реплики"><div class="ai-meter-fill" style="width:${Math.max(2, Math.min(100, a.prob))}%"></div></div>
    <div class="muted">Вероятность реплики <b>${a.prob}%</b> · уверенность ИИ <b>${a.confidence}%</b>${a.hard ? " · продавец сам признал копию" : ""}</div>
    ${aiTagsHtml(l)}
    ${a.summary ? `<div class="ai-summary">${esc(a.summary)}</div>` : ""}
    ${reasons ? `<details class="ai-details" open><summary>Почему так (вклад признаков)</summary><ul class="ai-reasons">${reasons}</ul></details>` : ""}
    ${visionBoxHtml(l)}
    ${checklist ? `<div class="ai-check-h">📋 Что запросить у продавца перед покупкой:</div><ul class="ai-checklist">${checklist}</ul>` : ""}
  </div>`;
}

// v5.2: 🧾 достоверность объявления — фото, противоречия, приманки, мошеннические схемы
function credBadgeHtml(l) {
  const c = l.cred || {};
  if (!c.label || c.level === "ok") return "";
  const tip = (c.issues || []).filter((i) => i.sev !== "info").map((i) => i.text).join(" · ");
  return `<span class="cred-badge cred-${esc(c.level)}" title="${esc(tip || c.label)}">🧾 ${c.level === "bad" ? "Недостоверно" : "Вопросы"} <b>${c.score}</b></span>`;
}

function credBoxHtml(l) {
  const c = l.cred || {};
  const issues = (c.issues || []);
  if (!c.label || !issues.length) return "";
  const sev = { hard: "neg", soft: "warn", info: "muted" };
  const photos = c.photos != null ? ` · фото: ${c.photos}${c.photos_known ? "" : " (не проверено)"}` : "";
  return `<div class="cred-box cred-${esc(c.level)}"><b>${esc(c.label)}</b><span class="muted">${photos}</span>
    <ul class="ai-reasons">${issues.map((i) => `<li class="${sev[i.sev] || ""}">${esc(i.text)}</li>`).join("")}</ul></div>`;
}

// v5.6 🎯 Авто-Охотник: что нашёл ИИ на фото, в интернете и в базе программы
function huntBoxHtml(l) {
  const r = (l.vision || {}).hunt;
  if (!r) return "";
  const d = r.decision || {};
  const look = r.look || {};
  const web = r.web || {};
  const comps = r.comps || {};
  const vcls = { брать: "pos", смотреть: "", мимо: "neg" }[d.verdict] || "";
  const lines = [];
  if (look.brand || look.item) {
    lines.push(`👁 На фото: <b>${esc([look.brand, look.model || look.item].filter(Boolean).join(" · ") || "—")}</b>${look.confidence ? ` (${look.confidence}%)` : ""}${look.tells ? ` — ${esc(look.tells)}` : ""}`);
  }
  if (r.info) lines.push(`ℹ️ ${esc(r.info)}`);
  if (web.retail) lines.push(`🏬 Розница в интернете: <b>~${fmtPrice(web.retail)}</b> (${web.retail_n} цен)`);
  if (web.resale) lines.push(`♻️ Б/у в интернете: <b>~${fmtPrice(web.resale)}</b> (${web.resale_n} цен)`);
  if (comps.n) lines.push(`🧩 Похожих в базе: ${comps.n}, медиана <b>${fmtPrice(comps.median)}</b>, от ${fmtPrice(comps.min)}`);
  if (!web.sources?.length && !r.info && r.brand) lines.push(`<span class="muted">🌐 Интернет не ответил — оценка по базе программы</span>`);
  const src = (web.sources || []).slice(0, 4).map((s) => {
    let host = s.url;
    try { host = new URL(s.url).hostname.replace(/^www\./, ""); } catch (e) { /* оставляем как есть */ }
    return `<a href="${esc(safeUrl(s.url))}" target="_blank" rel="noopener noreferrer" title="${esc(s.title)}">${esc(host)} · ${fmtPrice(s.price)}</a>`;
  }).join(" · ");
  const ex = (comps.examples || []).slice(0, 3).map((x) => `<a href="${esc(safeUrl(x.url))}" target="_blank" rel="noopener">${esc(String(x.title || "").slice(0, 40))} — ${fmtPrice(x.price)}</a>`).join(" · ");
  return `<div class="hunt-box">
    <b>🎯 ИИ-охотник: <span class="${vcls}">${esc(d.verdict || "—")}</span></b>
    ${d.resale ? ` · перепродажа ~<b>${fmtPrice(d.resale)}</b>` : ""}${d.profit != null && d.profit !== 0 ? ` · <span class="${d.profit > 0 ? "pos" : "neg"}">${d.profit > 0 ? "+" : ""}${fmtPrice(d.profit)}</span>` : ""}
    <span class="muted"> · ${esc(d.by || "")}${r.elapsed_sec ? ` · ${r.elapsed_sec} с` : ""}</span>
    ${d.summary ? `<div>${esc(d.summary)}</div>` : ""}
    ${d.risks ? `<div class="muted">⚠️ ${esc(d.risks)}</div>` : ""}
    ${lines.length ? `<ul class="ai-reasons">${lines.map((x) => `<li>${x}</li>`).join("")}</ul>` : ""}
    ${src ? `<div class="muted">🌐 Источники: ${src}</div>` : ""}
    ${ex ? `<div class="muted">🧩 Похожие: ${ex}</div>` : ""}
    ${r.error ? `<div class="muted">${esc(r.error)}</div>` : ""}
  </div>`;
}

// v4.3: 👁️ что увидело зрение — локальный осмотр всех фото и вердикт vision-модели
function visionBoxHtml(l) {
  const vis = l.vision || {};
  const loc = vis.local || {};
  const ai = vis.ai || {};
  const parts = [];
  if (loc.photos) {
    parts.push(`<div class="muted">🧪 Осмотр фото: ${(loc.notes || []).map(esc).join(" · ")}</div>`);
  }
  if (ai.error) {
    parts.push(`<div class="muted">👁️ ИИ-зрение: ${esc(ai.error)}</div>`);
  } else if (ai.verdict) {
    const lbl = { original: "✅ похоже на оригинал", replica: "⛔ признаки подделки", unclear: "❔ ключевые детали не видны" }[ai.verdict] || ai.verdict;
    const st = { ok: "✅", bad: "❌", unknown: "❔" };
    const checks = (ai.checks || []).map((c) => `<li>${st[c.status] || "❔"} <b>${esc(c.point)}</b>${c.note ? ` — ${esc(c.note)}` : ""}</li>`).join("");
    const flags = [...(ai.red_flags || []).map((x) => `<li class="neg">${esc(x)}</li>`), ...(ai.green_flags || []).map((x) => `<li class="pos">${esc(x)}</li>`)].join("");
    const yn = { yes: "✅", no: "❌", unknown: "❔" };
    const facts = [
      ai.item_match && ai.item_match !== "unknown" ? `${yn[ai.item_match]} та вещь, что заявлена` : "",
      ai.same_item && ai.same_item !== "unknown" ? `${yn[ai.same_item]} одна вещь на всех фото` : "",
      ai.brand_match && ai.brand_match !== "unknown" ? `${yn[ai.brand_match]} бренд${ai.brand_seen ? ` на фото: ${esc(ai.brand_seen)}` : ""}` : "",
      ai.stock_photos === true ? "❌ фото из интернета/каталога" : ai.stock_photos === false ? "✅ снимки продавца" : "",
      ai.size_on_tag ? `🏷️ размер на бирке: <b>${esc(ai.size_on_tag)}</b>` : "",
      ai.style_code ? `🔢 артикул: <b>${esc(ai.style_code)}</b>` : "",
      ai.condition_score ? `🧼 состояние по фото: <b>${ai.condition_score}/10</b>` : "",
      (ai.tags_seen || []).length ? `🏷️ видно: ${(ai.tags_seen || []).map(esc).join(", ")}` : "",
    ].filter(Boolean);
    const defects = (ai.defects || []).length ? `<div class="muted">Дефекты: ${(ai.defects || []).map(esc).join(" · ")}</div>` : "";
    const ask = (ai.ask_seller || []).length ? `<div class="muted">📸 Запросить: ${(ai.ask_seller || []).map(esc).join(" · ")}</div>` : "";
    parts.push(`<details class="ai-details" open><summary>👁️ ИИ-зрение (${esc(ai.model || "модель")}): <b>${lbl}</b>, уверенность ${ai.confidence ?? 0}%${ai.photos ? ` · ${ai.photos} фото` : ""}${ai.passes === 2 ? " · 2 захода" : ""}</summary>
      ${ai.item ? `<div class="muted">На фото: ${esc(ai.item)}${ai.condition ? ` · состояние: ${esc(ai.condition)}` : ""}</div>` : ""}
      ${facts.length ? `<div class="vai-facts">${facts.map((f) => `<span>${f}</span>`).join("")}</div>` : ""}
      ${defects}${ask}
      ${flags ? `<ul class="ai-reasons">${flags}</ul>` : ""}
      ${checks ? `<ul class="ai-checklist">${checks}</ul>` : ""}
    </details>`);
  }
  const tw = (l.ai || {}).vision ? l.ai.vision.text_weight : 1;
  if (parts.length && tw != null && tw < 1) {
    parts.push(`<div class="muted">Текст объявления и цена учтены с весом ${Math.round(tw * 100)}% — решает то, что видно на фото.</div>`);
  }
  return parts.join("");
}

function condDetailsHtml(l) {
  const sig = (l.condition_signals || []).map(esc).join(" · ");
  const conf = l.condition_confidence != null ? ` · уверенность ${l.condition_confidence}%` : "";
  const manual = Number(l.condition_manual || 0) ? " · выставлено вручную" : "";
  return `<div class="muted cond-details">🧠 ${esc(l.condition_label || "")}${conf}${manual}${sig ? `<br>Сигналы: ${sig}` : ""}</div>`;
}

function seasonBadgeHtml(l) {
  const s = l.season || {};
  if (!s.tag) return "";
  const cls = s.status === "in" ? "season-in" : s.status === "pre" ? "season-pre" : s.freeze ? "season-freeze" : "season-off";
  return `<span class="season-badge ${cls}" title="${esc(s.note || "")}">${esc(s.tag)}</span>`;
}

function verdictHtml(v, limit) {
  if (!v || (!(v.pros || []).length && !(v.cons || []).length)) return "";
  const n = limit || 99;
  const pros = (v.pros || []).slice(0, n).map((x) => `<li>${esc(x)}</li>`).join("");
  const cons = (v.cons || []).slice(0, n).map((x) => `<li>${esc(x)}</li>`).join("");
  return `<div class="verdict">
    ${pros ? `<div class="verdict-col pros"><div class="verdict-h">✅ ЗА</div><ul>${pros}</ul></div>` : ""}
    ${cons ? `<div class="verdict-col cons"><div class="verdict-h">⚠️ ПРОТИВ</div><ul>${cons}</ul></div>` : ""}
  </div>`;
}

function lensLinks(imgUrl) {
  if (!imgUrl || !/^https?:/i.test(imgUrl)) return null;
  const u = encodeURIComponent(imgUrl);
  return {
    google: `https://lens.google.com/uploadbyurl?url=${u}`,
    yandex: `https://yandex.ru/images/search?rpt=imageview&url=${u}`,
  };
}

function lensMenuHtml(imgUrl, lid) {
  const links = lensLinks(imgUrl);
  if (!links) return "";
  return `<details class="lens-menu">
    <summary class="btn sm" title="Найти это фото в интернете: если оно с Poizon/1688/Weidian или сайта бренда — это каталожная картинка перекупа">🔍 Пробить фото</summary>
    <div class="lens-pop">
      <a href="${esc(links.google)}" target="_blank" rel="noopener">Google Lens ↗</a>
      <a href="${esc(links.yandex)}" target="_blank" rel="noopener">Яндекс Картинки ↗</a>
      ${lid != null ? `<a href="#" data-similar="${lid}">📷 Похожие и тот же снимок в базе</a>` : ""}
    </div>
  </details>`;
}

// ---------------------------------------------------------------------------
// v4.0: траст продавца, единая размерная сетка, дубли фото, ступень 1
// ---------------------------------------------------------------------------
const TRUST_META = {
  red: { icon: "🔴", cls: "trust-red" },
  yellow: { icon: "🟡", cls: "trust-yellow" },
  green: { icon: "🟢", cls: "trust-green" },
};

function trustBadgeHtml(l) {
  const t = l.trust || {};
  const m = TRUST_META[t.level];
  if (!m || !t.known) return "";
  const tip = [t.label, ...(t.flags || []).map((f) => `${f.points > 0 ? "+" : ""}${f.points} ${f.text}`)].join(" · ");
  return `<span class="trust-badge ${m.cls}" title="${esc(tip)}">👤 ${m.icon} ${t.score}</span>`;
}

function trustBoxHtml(l) {
  const t = l.trust || {};
  if (!t.level || t.level === "unknown") {
    return `<div class="trust-box trust-unknown"><b>👤 Траст продавца: нет данных</b><br><span class="muted">Нажмите «🔎 Догрузить…» — подтянем возраст аккаунта, отзывы и профиль продавца.</span></div>`;
  }
  const flags = (t.flags || []).map((f) => `<li class="${f.points < 0 ? "neg" : "pos"}"><span class="w">${f.points > 0 ? "+" : ""}${f.points}</span> ${esc(f.text)}</li>`).join("");
  return `<div class="trust-box ${(TRUST_META[t.level] || {}).cls || ""}">
    <div class="ai-head"><b>👤 Траст продавца: ${t.score}/100</b><span class="muted">${esc(t.label || "")}</span></div>
    <div class="ai-meter trust-meter"><div class="ai-meter-fill" style="width:${Math.max(2, Math.min(100, t.score || 0))}%"></div></div>
    ${flags ? `<ul class="ai-reasons">${flags}</ul>` : `<div class="muted">Особых признаков нет (база 50).</div>`}
  </div>`;
}

function sizeBadgeHtml(l, long) {
  const n = l.size_norm || {};
  if (!l.size && !n.label) return "";
  const raw = l.size ? String(l.size) : "";
  const label = n.label || raw;
  const tip = n.label ? `Размер в объявлении: ${raw || "—"} → единая сетка: ${n.label}` : `Размер: ${raw}`;
  const mine = sizeIsMine(l);
  return `<span class="size-badge ${mine ? "size-mine" : ""}" title="${esc(tip)}">${mine ? "✅ " : ""}${long ? "Размер: " : ""}${esc(label)}${n.label && raw && n.label !== raw && long ? ` <span class="muted">(${esc(raw)})</span>` : ""}</span>`;
}

function sizeIsMine(l) {
  const n = l.size_norm || {};
  const mySize = appSettings.my_size || "";
  const myShoe = appSettings.my_shoe_size || "";
  if (n.kind === "shoe" && myShoe && n.eu_num) return Math.abs(Number(n.eu_num) - Number(myShoe)) <= 0.5;
  if (n.kind === "clothing" && mySize && (n.letters || []).length) return n.letters.includes(mySize);
  return false;
}

function stageBadgesHtml(l) {
  const out = [];
  if (l.stage1 && l.stage1.hit) out.push(`<span class="nuance-badge stage1" title="Ступень 1 антифейка (текст): ${esc(l.stage1.text)}">⛔ ${esc(l.stage1.text)}</span>`);
  if (l.photo_dupes > 0) out.push(`<span class="nuance-badge dup" title="Этот же снимок найден у других продавцов (pHash) — фото украдено или партия реплик">🪞 Фото у ${l.photo_dupes} др. продавц.</span>`);
  out.push(hunterBadgesHtml(l));
  return out.join("");
}

// v5.0: 🎯 Smart Hunter — бейджи триггеров
function hunterBadgesHtml(l) {
  const h = l.hunter || {};
  const b = [];
  // v5.4 🔎: совпадение с моделью из запроса
  const modelReason = (l.reasons || []).find((r) => String(r).startsWith("🎯 Модель") || String(r).startsWith("≈ "));
  if (l.model_match === "full") b.push(`<span class="nuance-badge hk-model" title="${esc(modelReason || "Все слова модели из запроса есть в объявлении")}">🎯 Точная модель</span>`);
  else if (l.model_match === "partial") b.push(`<span class="nuance-badge hk-model-part" title="${esc(modelReason || "Совпала только часть слов модели")}">≈ Похожая модель</span>`);
  const pct = (x) => Math.round((x || 0) * 100);
  if (h.instant) b.push(`<span class="nuance-badge hk-instant" title="Цена ${fmtPrice(l.price)} + доставка ${fmtPrice(h.ship || 0)} = ${fmtPrice(h.total || l.price)} · нижняя граница рынка (средняя ${h.floor_n || 5} самых дешёвых${h.floor_kind ? ", " + esc(h.floor_kind) : ""}): ${fmtPrice(h.floor)} — после комиссии дешевле на ${pct(h.discount)}%">⚡ Мгновенный выкуп −${pct(h.discount)}%</span>`);
  if (h.gem) b.push(`<span class="nuance-badge hk-gem" title="Hidden Gem: бренд написан как ${esc(h.gem)} — такие лоты видят немногие">💎 ${esc(h.gem)}</span>`);
  if (h.arbitrage) b.push(`<span class="nuance-badge hk-arb" title="Межсезонный арбитраж: несезонная вещь со скидкой ≥ 55 % к рынку. Не смешивается с «Жиром»: купить сейчас, продать в сезон">❄ Арбитраж</span>`);
  if (h.blind) b.push(`<span class="nuance-badge hk-blind" title="Слепая охота: бренд в объявлении не указан, vision-модель по крою, фурнитуре и биркам считает вещь архивом/люксом/редким стритвиром. Догадка: ${esc(h.blind)}.${h.blind_web ? ` ИИ-охотник в интернете: ${esc(h.blind_web)}.` : ""} Проверьте бирки сами!">👁 Находка ИИ: ${esc(String(h.blind).slice(0, 40))}${h.blind_web ? ` · 🌐 ${esc(String(h.blind_web).slice(0, 40))}` : ""}</span>`);
  if (h.household) b.push(`<span class="nuance-badge hk-good" title="В профиле бытовые вещи и 1–2 брендовые: гарантированный частник">🏠 Бытовой профиль</span>`);
  if (h.uninformed) b.push(`<span class="nuance-badge hk-good" title="Признак незнающего продавца: ${esc(h.uninformed)}">🙈 Частник</span>`);
  if (h.sliv) b.push(`<span class="nuance-badge hk-good" title="Короткое описание, мало фото и низкая цена: похоже на слив">🧾 Слив</span>`);
  if (h.geo) b.push(`<span class="nuance-badge hk-good" title="Регион (не Москва и не СПб) с Авито Доставкой: меньше конкуренции, чаще уступают">📍 Регион</span>`);
  if (h.reseller_desc) b.push(`<span class="nuance-badge hk-bad" title="Замеры по пунктам и идеальное оформление: почерк реселлера, маржа ниже">📏 Реселлер</span>`);
  if (h.reseller_profile) b.push(`<span class="nuance-badge hk-bad" title="В профиле много объявлений того же бренда или вида вещи: скрыт из «Жира»">🏪 Перекуп/Магазин</span>`);
  if (h.risk) b.push(`<span class="nuance-badge hk-bad" title="«Новое с биркой» сильно ниже рынка, а чека или Certilogo нет">⚠️ Новое за копейки</span>`);
  return b.join("");
}

function cardHtml(l) {
  const imgs = l.images && l.images.length ? l.images : (l.image_url ? [l.image_url] : []);
  const img = imgs.length
    ? `<img src="${esc(imgs[0])}" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.style.display='none'" />`
    : `<span>Нет фото</span>`;

  let catBadge = "";
  if (l.kind && KIND_LABELS[l.kind]) {
    catBadge = `<span class="cat-badge ${l.kind === "footwear" ? "cat-footwear" : l.category === "other" ? "cat-acc" : "cat-clothing"}">${KIND_LABELS[l.kind]}</span>`;
  } else if (l.category === "clothing") {
    catBadge = `<span class="cat-badge cat-clothing">👕 Одежда</span>`;
  } else if (l.category === "footwear") {
    catBadge = `<span class="cat-badge cat-footwear">👟 Обувь</span>`;
  }

  const dotsHtml = imgs.length > 1
    ? `<div class="slider-dots">` +
      imgs.slice(0, 6).map((_, i) => `<span class="slider-dot ${i === 0 ? "active" : ""}"></span>`).join("") +
      `</div>`
    : "";

  const photoCnt = imgs.length > 1 ? `<span class="photo-count-pill">📷 ${imgs.length}</span>` : "";
  const deliv = l.has_delivery ? `<span class="deliv-pill">📦 Доставка</span>` : "";
  const brand = l.brand ? `<span class="brand-badge">${esc(l.brand)}</span>` : "";
  const size = sizeBadgeHtml(l, false);

  const condGrade = l.condition_grade || "good";
  const condShort = l.condition_short || "🟡 Хор.";
  const condTip = [l.condition_label, ...(l.condition_signals || [])].filter(Boolean).join(" · ");
  const condBadge = `<span class="cond-pill cond-${esc(condGrade)} ${l.condition_estimated ? "is-estimated" : ""}" title="Авто-оценка состояния: ${esc(condTip)}">${esc(condShort)}</span>`;

  const drop = l.price_drop > 0
    ? `<span class="drop-badge${l.price_drop_fresh ? " drop-fresh" : ""}" title="Старая цена: ${fmtPrice(l.prev_price)}${l.initial_price && l.initial_price > l.prev_price ? ` · первая цена ${fmtPrice(l.initial_price)} (всего −${l.price_drop_total_pct}%)` : ""}${l.price_drop_fresh ? " · подешевел недавно — поднят наверх ленты" : ""}">📉 −${l.price_drop_pct}%</span>`
    : "";
  const localBadge = l.local_pickup
    ? `<span class="drop-badge" title="Лот в вашем городе (Настройки → Мой город): забираете сами, доставка до ПВЗ не учитывается">🏠 Мой город</span>`
    : "";

  let profitBadge = "";
  if (l.est_profit != null) {
    if (l.est_profit > 0) {
      profitBadge = `<span class="profit-badge" title="Ожид. продажа: ${fmtPrice(l.calc_target)} · Всего вложено (выкуп + уход + пересылка): ${fmtPrice(l.total_invested || l.prep_cost || 0)} · На руки после комиссии: ${fmtPrice(l.net_payout)}">💰 +${fmtPrice(l.est_profit)} · ${l.est_roi}%</span>`;
    } else {
      profitBadge = `<span class="profit-badge neg" title="Выше расчётного рынка (${fmtPrice(l.calc_target)}) — нужен торг!">⚠️ ${fmtPrice(l.est_profit)}</span>`;
    }
  }

  const isFast = (l.sell_days_max || 99) <= 7;
  const sellBadge = l.sell_time_label
    ? `<span class="sell-time-badge ${isFast ? "fast" : ""}" title="Прогноз экспозиции при перепродаже (${esc(l.liquidity_note || "")})">${esc(l.sell_time_label)}</span>`
    : "";

  const nuances = (l.nuances || []).slice(0, 2)
    .map((n) => `<span class="nuance-badge">⚠️ ${esc(n)}</span>`)
    .join("");

  const src = l.source || "avito";
  const srcMeta = SOURCE_META[src] || { label: l.source_label || src, emoji: "" };
  const srcBadge = `<span class="src-badge src-${esc(src)}">${srcMeta.emoji} ${esc(l.source_label || srcMeta.label)}</span>`;
  const auctionBadge = l.deal_type === "auction"
    ? `<span class="auction-badge" title="${esc(l.auction_note || "Аукцион: маржа посчитана от ожидаемой цены выкупа")}">🔨 Аукцион${l.bids ? ` · ${l.bids} ст.` : ""}${l.expected_buy && l.expected_buy > (l.price || 0) ? ` · выкуп ~${fmtPrice(l.expected_buy)}` : ""}</span>`
    : "";
  const fakeBadge = ["high", "medium"].includes(l.fake_level)
    ? `<span class="fake-badge ${esc(l.fake_level)}" title="${esc((l.fake_flags || []).join(" · "))}">${l.fake_level === "high" ? "🚩 Риск пали" : "⚠️ Проверить"} ${l.fake_risk}%</span>`
    : "";
  // v3.5: светофор легитности, сезон, «ЗА / ПРОТИВ», пробив фото
  const hasAi = aiEnabled(l);
  const legitBadge = hasAi ? aiBadgeHtml(l) : legitBadgeHtml(l);
  const aiTags = aiTagsHtml(l, 4);
  const seasonBadge = seasonBadgeHtml(l);
  const verdictBlock = verdictHtml(l.verdict, 3);
  const lensMenu = lensMenuHtml(imgs[0] || "", l.id);
  const valueTags = (l.value_tags || []).slice(0, 1)
    .map((t) => `<span class="value-badge" title="Поправка цены за линейку / материал (×${l.value_mult || 1})">💎 ${esc(t)}</span>`).join("");
  const fatRibbon = l.is_fat ? `<span class="fat-ribbon" title="${esc((l.fat_reasons || []).join(" · "))}">🔥 ЖИР ${l.fat_score}</span>` : "";

  const status = l.status || "new";
  const locParts = [l.location, l.posted_at].filter(Boolean).join(" · ");
  const desc = l.description ? `<div class="desc-snippet">${esc(l.description)}</div>` : "";
  const reasons = (l.reasons || []).slice(0, 3).map((r) => `<li>${esc(r)}</li>`).join("");

  const titleEl = l.url
    ? `<a class="title-link" href="${esc(safeUrl(l.url))}" target="_blank" rel="noopener">${esc(l.title || "Объявление")} ↗</a>`
    : `<div class="title-link">${esc(l.title || "(без названия)")}</div>`;

  return `
  <article class="card ${l.is_fat ? "is-fat" : ""} ${l.favorite ? "is-fav" : ""}" data-id="${l.id}">
    <div class="thumb" data-inspect="${l.id}" title="Наведите для листания фото · Кликните для осмотра и расчёта маржи">
      ${img}
      ${catBadge}
      ${fatRibbon}
      <span class="score-badge" style="color:${scoreColor(l.score)}">${l.score}</span>
      ${deliv}
      ${dotsHtml}
      ${photoCnt}
    </div>
    <div class="body">
      <div class="meta-row">
        ${srcBadge}
        ${auctionBadge}
        ${legitBadge}
        ${hasAi ? "" : fakeBadge}
        ${trustBadgeHtml(l)}
        ${credBadgeHtml(l)}
      </div>
      ${aiTags}
      ${titleEl}
      <div class="meta-row">
        <span class="price">${fmtPrice(l.price)}</span>
        ${drop}
        ${localBadge}
        ${profitBadge}
      </div>
      <div class="meta-row">
        ${condBadge}
        ${sellBadge}
        ${seasonBadge}
      </div>
      <div class="meta-row">
        ${brand}
        ${size}
        ${valueTags}
        ${nuances}
        ${stageBadgesHtml(l)}
      </div>
      <div class="meta-row">
        <span class="status-pill status-${status}">${STATUS_LABEL[status] || status}</span>
        ${locParts ? `<span class="loc-line">${esc(locParts)}</span>` : ""}
      </div>
      ${desc}
      ${verdictBlock || (reasons ? `<ul class="reasons">${reasons}</ul>` : "")}
      <input class="note-input" type="text" placeholder="Заметка (бирка, замеры, торг…)" value="${esc(l.note)}" data-note="${l.id}" />
      <div class="card-actions">
        <button type="button" class="btn sm" data-inspect="${l.id}" title="Галерея бирок, состояние и точная маржа">🔍 Осмотр</button>
        <button type="button" class="btn sm green ${status === "authentic" ? "is-active" : ""}" data-act="authentic">✓ Ориг</button>
        <button type="button" class="btn sm amber ${status === "watch" ? "is-active" : ""}" data-act="watch">⭐ Торг</button>
        <button type="button" class="btn sm purple ${status === "bought" ? "is-active" : ""}" data-act="bought" title="Отметить как выкупленное">🛒 Закуп</button>
        <button type="button" class="btn sm red ${status === "fake" ? "is-active" : ""}" data-act="fake">✕ Паль</button>
        <button type="button" class="btn sm fav-btn ${l.favorite ? "is-active" : ""}" data-fav="${l.id}" title="${l.favorite ? "Убрать из «На выкуп»" : "В избранное / на выкуп (калькулятор бюджета)"}">${l.favorite ? "★" : "☆"} Выкуп</button>
        ${lensMenu}
        <button type="button" class="btn sm danger-outline" data-ban="${l.id}" title="Забанить продавца${l.seller ? ` «${esc(l.seller)}»` : ""}: его лоты больше не появятся">🚫 В бан</button>
      </div>
    </div>
  </article>`;
}

function bindCardActions(root) {
  root.querySelectorAll("[data-inspect]").forEach((el) => {
    el.addEventListener("click", () => openInspectModal(el.dataset.inspect));
  });

  // Плавное переключение слайдов фото прямо при движении мыши по превью карточки!
  root.querySelectorAll(".card").forEach((card) => {
    const id = card.dataset.id;
    const item = listingsById.get(String(id));
    const thumb = card.querySelector(".thumb");
    const imgEl = thumb ? thumb.querySelector("img") : null;
    if (thumb && imgEl && item && item.images && item.images.length > 1) {
      const photos = item.images.slice(0, 6);
      const dots = thumb.querySelectorAll(".slider-dot");
      thumb.addEventListener("mousemove", (ev) => {
        const rect = thumb.getBoundingClientRect();
        const rel = Math.max(0, Math.min(0.999, (ev.clientX - rect.left) / Math.max(1, rect.width)));
        const idx = Math.floor(rel * photos.length);
        if (imgEl.dataset.curIdx !== String(idx)) {
          imgEl.dataset.curIdx = String(idx);
          imgEl.src = photos[idx];
          dots.forEach((d, di) => d.classList.toggle("active", di === idx));
        }
      });
      thumb.addEventListener("mouseleave", () => {
        imgEl.dataset.curIdx = "0";
        imgEl.src = photos[0];
        dots.forEach((d, di) => d.classList.toggle("active", di === 0));
      });
    }

    card.querySelectorAll("[data-act]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await changeListingStatus(id, btn.dataset.act);
      });
    });
    card.querySelectorAll("[data-fav]").forEach((btn) => {
      btn.addEventListener("click", () => toggleFavorite(id));
    });
    card.querySelectorAll("[data-ban]").forEach((btn) => {
      btn.addEventListener("click", () => banSellerOfListing(id));
    });
    card.querySelectorAll("[data-similar]").forEach((a) => {
      a.addEventListener("click", (ev) => {
        ev.preventDefault();
        findSimilarForListing(id);
      });
    });

    const note = card.querySelector("[data-note]");
    if (note) {
      note.addEventListener("change", async () => {
        try {
          const updated = await api("PATCH", `/api/listings/${id}`, { note: note.value });
          listingsById.set(String(id), updated);
          toast("Заметка сохранена");
        } catch (e) {
          toast(e.message, true);
        }
      });
    }
  });
}

function activeTabName() {
  const sec = document.querySelector(".tab.active");
  return sec ? sec.id.replace(/^tab-/, "") : "feed";
}

// v4.0: после любого действия с лотом перерисовываем ТЕКУЩУЮ вкладку (раньше «🔥 Весь жир», «⭐ На выкуп»
// и «Подбор по фото» не обновлялись — казалось, что кнопка «✕ Паль» не работает)
function reloadActiveTab() {
  const tab = activeTabName();
  if (tab === "review") loadReview();
  else if (tab === "deals") loadDeals();
  else if (tab === "feed") loadFeed();
  else if (tab === "fat") loadFat();
  else if (tab === "cart") loadCart();
  else if (tab === "stats") loadStats();
  else if (tab === "photo") refreshPhotoCards();
}

async function changeListingStatus(id, newStatus) {
  try {
    const updated = await api("PATCH", `/api/listings/${id}`, { status: newStatus });
    if (!updated || updated.status !== newStatus) throw new Error("Сервер не сохранил статус — обновите страницу");
    listingsById.set(String(id), updated);
    const hint = newStatus === "fake" && activeTabName() === "fat" ? " — убран из «Весь жир»" : "";
    toast(`Статус: ${STATUS_LABEL[newStatus] || newStatus}${hint}`);
    refreshCounters();
    reloadActiveTab();
  } catch (e) {
    toast(e.message, true);
  }
}

async function toggleFavorite(id) {
  try {
    const updated = await api("POST", `/api/listings/${id}/favorite`);
    listingsById.set(String(id), updated);
    toast(updated.favorite ? "⭐ Добавлено на выкуп" : "Убрано из «На выкуп»");
    refreshCounters();
    reloadActiveTab();
    return updated;
  } catch (e) {
    toast(e.message, true);
    return null;
  }
}

async function banSellerOfListing(id) {
  const l = listingsById.get(String(id)) || {};
  const who = l.seller ? `«${l.seller}»` : "этого лота";
  if (!confirm(`🚫 Забанить продавца ${who}? Его лоты удалятся из базы (кроме ⭐ избранного) и больше не появятся в скане.`)) return false;
  try {
    const res = await api("POST", "/api/blacklist-seller", { listing_id: Number(id), reason: "кнопка «В бан»" });
    toast(`🚫 Продавец ${res.seller || res.seller_id} в бане · удалено лотов: ${res.removed_listings}`);
    document.getElementById("inspect-modal").classList.add("hidden");
    refreshCounters();
    reloadActiveTab();
    return true;
  } catch (e) {
    toast(e.message, true);
    return false;
  }
}

// ---------- Модалка детального осмотра, оценки состояния и точной маржи ----------
async function openInspectModal(id) {
  let l = listingsById.get(String(id));
  if (!l) {
    try {
      l = await api("GET", `/api/listings/${id}`);
      listingsById.set(String(id), l);
    } catch (e) {
      toast(e.message, true);
      return;
    }
  }
  const imgs = l.images && l.images.length ? l.images : (l.image_url ? [l.image_url] : []);
  inspectState = { id: l.id, imgIdx: 0, images: imgs };
  renderInspectModal(l);
  document.getElementById("inspect-modal").classList.remove("hidden");
}

function estimateDynamicSellTime(l, targetPrice) {
  const baseMin = l.sell_days_min || 5;
  const baseMax = l.sell_days_max || 12;
  const market = l.market_est || l.calc_target || 0;
  if (!market || !targetPrice) {
    return `${l.sell_time_label || `~${baseMin}–${baseMax} дн.`} (${l.liquidity_note || "средний спрос"})`;
  }
  const ratio = targetPrice / market;
  let mult = 1.0;
  let note = l.liquidity_note || "рыночная цена";
  if (ratio <= 0.82) {
    mult = 0.6;
    note = "ниже рынка · быстрый флип ⚡";
  } else if (ratio <= 0.95) {
    mult = 0.85;
    note = "чуть ниже рынка · бодрый спрос";
  } else if (ratio >= 1.25) {
    mult = 1.65;
    note = "заметно выше рынка · дольше продажа";
  } else if (ratio >= 1.12) {
    mult = 1.28;
    note = "верх рынка · ожидание своего покупателя";
  }
  const d1 = Math.max(1, Math.round(baseMin * mult));
  const d2 = Math.max(d1 + 2, Math.round(baseMax * mult));
  return `${d2 <= 7 ? "⚡" : "⏱"} ~${d1}–${d2} дн. (${note})`;
}

function renderInspectModal(l) {
  document.getElementById("ins-title").textContent = l.title || "Осмотр объявления";
  const imgs = inspectState.images;
  const curImg = imgs[inspectState.imgIdx] || "";

  const mainPhotoHtml = curImg
    ? `<img id="ins-main-img" src="${esc(curImg)}" alt="" referrerpolicy="no-referrer" />`
    : `<span class="muted">Фото отсутствует</span>`;

  const navBtns = imgs.length > 1
    ? `<button type="button" class="gal-nav prev" id="ins-prev" title="Предыдущее фото" aria-label="Предыдущее фото">‹</button>
       <button type="button" class="gal-nav next" id="ins-next" title="Следующее фото" aria-label="Следующее фото">›</button>`
    : "";

  const thumbsHtml = imgs.length > 1
    ? `<div class="gallery-thumbs">` +
      imgs.map((u, idx) =>
        `<img src="${esc(u)}" data-gidx="${idx}" class="${idx === inspectState.imgIdx ? "active" : ""}" referrerpolicy="no-referrer" />`
      ).join("") +
      `</div>`
    : "";

  const sellerLine = [l.seller, l.seller_rating ? `★ ${l.seller_rating}` : ""].filter(Boolean).join(" · ");
  const targetVal = l.calc_target || "";
  const prepVal = l.prep_cost ?? 0;

  const isManualCond = Number(l.condition_manual || 0) === 1;
  const condSelectOpts = COND_OPTIONS.map((o) => {
    const sel = isManualCond ? l.condition_grade === o.grade : o.grade === "";
    const lbl = o.grade === "" ? `${o.label}: ${l.condition_short || ""}` : o.label;
    return `<option value="${o.grade}" ${sel ? "selected" : ""}>${esc(lbl)}</option>`;
  }).join("");

  const statusButtons = ["new", "watch", "authentic", "bought", "sold", "fake", "skipped"]
    .map((st) =>
      `<button type="button" class="btn sm ${l.status === st ? "primary" : ""}" data-ins-status="${st}">${STATUS_LABEL[st]}</button>`
    ).join("");

  const box = document.getElementById("inspect-body");
  box.innerHTML = `
    <div>
      <div class="gallery-main">
        ${mainPhotoHtml}
        ${navBtns}
      </div>
      ${thumbsHtml}
      <div class="header-actions" style="margin-top:12px">
        <button type="button" class="btn sm primary" id="ins-enrich-btn">🔎 Догрузить все фото и описание с ${esc(l.source_label || "площадки")}</button>
        <button type="button" class="btn sm ${l.favorite ? "primary" : ""}" id="ins-fav">${l.favorite ? "★ На выкупе" : "☆ На выкуп"}</button>
        <button type="button" class="btn sm" id="ins-find-dups">📷 Похожие и тот же снимок в базе</button>
        ${appSettings.tg_enabled ? `<button type="button" class="btn sm" id="ins-tg">📲 В Telegram</button>` : ""}
        <button type="button" class="btn sm" id="ins-photo-check" title="Осмотр всех фото: каталожные/живые, бирки крупно, коллаж, тот же снимок у другого продавца">🧪 Осмотреть фото</button>
        <button type="button" class="btn sm" id="ins-vision-ai" title="Vision-модель смотрит на саму вещь: логотип, бирки, швы, фурнитуру (Настройки → 👁️ Зрение)">👁️ ИИ-зрение: проверить вещь</button>
        <button type="button" class="btn sm" id="ins-hunt-ai" title="Свой ИИ программы смотрит фото, ищет бренд, розничную цену и цены б/у в интернете и похожие лоты в базе → брать / смотреть / мимо">🎯 ИИ-охотник: пробить цену</button>
        ${lensLinks(curImg) ? `<a class="btn sm" href="${esc(lensLinks(curImg).google)}" target="_blank" rel="noopener">🔍 Пробить: Google Lens ↗</a>
        <a class="btn sm" href="${esc(lensLinks(curImg).yandex)}" target="_blank" rel="noopener">🔍 Пробить: Яндекс ↗</a>` : ""}
        ${l.url ? `<a class="btn sm" href="${esc(safeUrl(l.url))}" target="_blank" rel="noopener">Открыть: ${esc(l.source_label || "площадка")} ↗</a>` : ""}
      </div>
    </div>

    <div class="form-stack">
      <div class="meta-row">
        <span class="price" style="font-size:22px">${fmtPrice(l.price)}</span>
        ${l.price_drop > 0 ? `<span class="drop-badge">📉 Скидка −${l.price_drop_pct}% (было ${fmtPrice(l.prev_price)})</span>` : ""}
        ${l.brand ? `<span class="brand-badge">${esc(l.brand)}</span>` : ""}
        ${sizeBadgeHtml(l, true)}
        ${l.has_delivery ? `<span class="tag">📦 Доставка</span>` : ""}
        ${l.favorite ? `<span class="tag fav-tag">⭐ На выкуп</span>` : ""}
      </div>

      <div class="meta-row">
        <span class="src-badge src-${esc(l.source || "avito")}">${(SOURCE_META[l.source] || {}).emoji || ""} ${esc(l.source_label || "Avito")}</span>
        ${l.deal_type === "auction" ? `<span class="auction-badge">🔨 Аукцион${l.bids ? ` · ставок: ${l.bids}` : ""}</span>` : ""}
        ${l.inbound_cost ? `<span class="tag" title="${l.ship_cost ? "Пересылка с площадки" : "Доставка до вашего ПВЗ (Настройки)"}">🚚 Доставка ~${fmtPrice(l.inbound_cost)}</span>` : ""}
        ${l.packaging_cost ? `<span class="tag">📦 Упаковка ~${fmtPrice(l.packaging_cost)}</span>` : ""}
        ${seasonBadgeHtml(l)}
        ${(l.value_tags || []).map((t) => `<span class="value-badge">💎 ${esc(t)}</span>`).join("")}
      </div>
      ${l.auction_note ? `<div class="muted">🔨 ${esc(l.auction_note)}</div>` : ""}
      ${l.is_fat ? `<div class="fat-reasons"><b>🔥 Весь жир · ${l.fat_score}/100</b><br>${(l.fat_reasons || []).map(esc).join(" · ")}</div>` : ""}
      ${credBoxHtml(l)}
      ${aiBoxHtml(l)}
      ${huntBoxHtml(l)}
      ${l.brand ? `<div class="muted similar-line" id="ins-similar" aria-live="polite">🧩 Ищу похожие в базе…</div>` : ""}
      ${trustBoxHtml(l)}
      ${stageBadgesHtml(l) ? `<div class="meta-row">${stageBadgesHtml(l)}</div>` : ""}
      ${!aiEnabled(l) && ["high", "medium"].includes(l.fake_level) ? `<div class="fat-reasons" style="border-color:rgba(239,68,68,.4);background:rgba(239,68,68,.06)"><b>${l.fake_level === "high" ? "🚩" : "⚠️"} Риск подделки ${l.fake_risk}%</b><br>${(l.fake_flags || []).map(esc).join(" · ") || "Проверьте бирки, швы и фото"}</div>` : ""}
      ${l.legit ? `<div class="legit-box ${(LEGIT_META[l.legit] || {}).cls || ""}"><b>${esc(l.legit_label || "")}</b>${(l.legit_reasons || []).length ? `<br>${l.legit_reasons.map(esc).join(" · ")}` : ""}${l.tag_hint ? `<br>🏷️ Запроси у продавца: <b>${esc(l.tag_hint)}</b>` : ""}${l.catalog_photo === 1 ? "<br>🧪 Главное фото — каталожное (белый студийный фон)" : l.catalog_photo === 0 ? "<br>🏠 Главное фото — домашнее" : ""}${l.account_months != null ? `<br>👤 Аккаунту: ${l.account_months < 12 ? `${l.account_months} мес.` : `${Math.floor(l.account_months / 12)} г.`}${l.seller_reviews >= 0 ? ` · отзывов: ${l.seller_reviews}` : ""}` : ""}</div>` : ""}
      ${l.condition_downgraded ? `<div class="muted">🔁 ${esc(l.condition_downgraded)}</div>` : ""}
      ${verdictHtml(l.verdict)}

      ${l.location ? `<div class="muted">📍 ${esc(l.location)} ${l.posted_at ? "· " + esc(l.posted_at) : ""}</div>` : ""}

      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">
        <span class="muted">👤 Продавец: <b>${esc(sellerLine || "не указан — нажмите «Догрузить»")}</b>${l.seller_url ? ` · <a href="${esc(safeUrl(l.seller_url))}" target="_blank" rel="noopener">профиль ↗</a>` : ""}</span>
        ${l.seller || l.seller_id ? `<button type="button" class="btn sm danger-outline" id="ins-block-seller">🚫 В бан</button>` : ""}
      </div>

      ${(l.nuances || []).length ? `<div class="meta-row">${l.nuances.map((n) => `<span class="nuance-badge">⚠️ Нюанс в тексте: ${esc(n)}</span>`).join("")}</div>` : ""}

      <!-- Блок оценки состояния + Точный калькулятор маржи и срока продажи -->
      <div class="calc-card">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
          <div style="font-weight:700;font-size:13.5px">💎 Состояние, точная маржа и срок продажи</div>
          ${l.market_est ? `<span class="muted">Рынок для этого состояния: <b>~${fmtPrice(l.market_est)}</b></span>` : ""}
        </div>

        <div class="field">
          <label>Оценка состояния вещи (влияет на рыночную цену и срок продажи)</label>
          <select id="ins-cond-select">${condSelectOpts}</select>
          ${condDetailsHtml(l)}
        </div>

        <div class="form-grid-2">
          <div class="field">
            <label>Цена перепродажи, ₽ ${l.estimated_target ? "(авто-рынок)" : "(ваша цена)"}</label>
            <input type="number" id="ins-target-input" min="0" step="200" value="${esc(targetVal)}" placeholder="Напр.: 16000" />
          </div>
          <div class="field">
            <label>Вложения / химчистка / ремонт, ₽</label>
            <input type="number" id="ins-prep-input" min="0" step="100" value="${esc(prepVal)}" placeholder="0" />
          </div>
        </div>

        <div id="ins-calc-output" class="calc-breakdown"></div>

        <div style="display:flex;justify-content:flex-end">
          <button type="button" class="btn sm primary" id="ins-save-target">💾 Сохранить расчёт по лоту</button>
        </div>
      </div>

      <div class="field">
        <label>Описание и параметры объявления</label>
        <div style="max-height:130px;overflow-y:auto;background:var(--panel-2);border:1px solid var(--line);border-radius:9px;padding:9px 11px;font-size:12.8px;white-space:pre-wrap">${esc(
          [l.params, l.description].filter(Boolean).join("\n\n") || "Описание короткое — нажмите «Догрузить все фото и описание»."
        )}</div>
      </div>

      <div class="field">
        <label>Личная заметка</label>
        <input type="text" id="ins-note" value="${esc(l.note)}" placeholder="Замеры, бирка CLG, о чём договорились с продавцом…" />
      </div>

      <div class="field">
        <label>Статус объявления</label>
        <div class="header-actions">${statusButtons}</div>
      </div>
    </div>
  `;

  const refreshCalc = () => {
    const tVal = Number(document.getElementById("ins-target-input").value) || 0;
    const pVal = Number(document.getElementById("ins-prep-input").value) || 0;
    updateCalcPreview(l, tVal, pVal);
  };
  refreshCalc();

  document.getElementById("ins-target-input").addEventListener("input", refreshCalc);
  document.getElementById("ins-prep-input").addEventListener("input", refreshCalc);

  // Смена грейда состояния на сервере сразу пересчитывает рыночный ориентир и вложения
  document.getElementById("ins-cond-select").addEventListener("change", async (e) => {
    try {
      const updated = await api("PATCH", `/api/listings/${l.id}`, {
        condition_grade: e.target.value,
        // Если цена продажи не задавалась вручную, пересчитаем под новое состояние
        ...(l.estimated_target ? { target_price: null } : {}),
      });
      listingsById.set(String(l.id), updated);
      renderInspectModal(updated);
      loadFeed();
      toast(`Состояние обновлено: ${updated.condition_label}`);
    } catch (err) {
      toast(err.message, true);
    }
  });

  document.getElementById("ins-save-target").addEventListener("click", async () => {
    const val = document.getElementById("ins-target-input").value.trim();
    const prepRaw = document.getElementById("ins-prep-input").value.trim();
    const tPrice = val === "" ? null : Number(val);
    const pCost = prepRaw === "" ? 0 : Math.max(0, Number(prepRaw));
    try {
      const updated = await api("PATCH", `/api/listings/${l.id}`, {
        target_price: tPrice,
        prep_cost: pCost,
        // v3.6: «🤖 Авто» больше не превращается в ручную оценку при сохранении цены
        condition_grade: document.getElementById("ins-cond-select").value || "",
      });
      listingsById.set(String(l.id), updated);
      toast("Точный расчёт маржи сохранён");
      renderInspectModal(updated);
      loadFeed();
    } catch (e) {
      toast(e.message, true);
    }
  });

  document.getElementById("ins-note").addEventListener("change", async (e) => {
    try {
      const updated = await api("PATCH", `/api/listings/${l.id}`, { note: e.target.value });
      listingsById.set(String(l.id), updated);
      toast("Заметка сохранена");
    } catch (err) {
      toast(err.message, true);
    }
  });

  box.querySelectorAll("[data-ins-status]").forEach((b) => {
    b.addEventListener("click", async () => {
      await changeListingStatus(l.id, b.dataset.insStatus);
      const fresh = listingsById.get(String(l.id));
      if (fresh) renderInspectModal(fresh);
    });
  });

  box.querySelectorAll("[data-gidx]").forEach((th) => {
    th.addEventListener("click", () => {
      inspectState.imgIdx = Number(th.dataset.gidx);
      renderInspectModal(l);
    });
  });

  const prevBtn = document.getElementById("ins-prev");
  const nextBtn = document.getElementById("ins-next");
  if (prevBtn) {
    prevBtn.addEventListener("click", () => {
      inspectState.imgIdx = (inspectState.imgIdx - 1 + imgs.length) % imgs.length;
      renderInspectModal(l);
    });
  }
  if (nextBtn) {
    nextBtn.addEventListener("click", () => {
      inspectState.imgIdx = (inspectState.imgIdx + 1) % imgs.length;
      renderInspectModal(l);
    });
  }

  document.getElementById("ins-enrich-btn").addEventListener("click", async (ev) => {
    const btn = ev.currentTarget;
    btn.disabled = true;
    btn.textContent = `⏳ Загружаем карточку ${l.source_label || ""}…`;
    try {
      const enriched = await api("POST", `/api/listings/${l.id}/enrich`);
      listingsById.set(String(l.id), enriched);
      inspectState.images = enriched.images || [];
      inspectState.imgIdx = 0;
      renderInspectModal(enriched);
      toast(`Подгружено фото: ${inspectState.images.length}, состояние пересчитано`);
      loadFeed();
    } catch (err) {
      toast(err.message, true);
      btn.disabled = false;
      btn.textContent = `🔎 Догрузить все фото и описание с ${l.source_label || "площадки"}`;
    }
  });

  document.getElementById("ins-photo-check").addEventListener("click", async (ev) => {
    const btn = ev.currentTarget;
    btn.disabled = true;
    btn.textContent = "🧪 Проверяю фото…";
    try {
      const updated = await api("POST", `/api/listings/${l.id}/photo-check`);
      listingsById.set(String(l.id), updated);
      renderInspectModal(updated);
      loadFeed();
      const loc = (updated.vision || {}).local || {};
      toast(loc.photos ? `🧪 Осмотрено фото: ${loc.photos}. ${(loc.notes || []).slice(1, 3).join("; ")}`
        : updated.catalog_photo === 1 ? "🧪 Фото похоже на каталожное (белый студийный фон) — попросите живые фото" : "🏠 Фото выглядит домашним");
    } catch (err) {
      toast(err.message, true);
      btn.disabled = false;
      btn.textContent = "🧪 Осмотреть фото";
    }
  });

  document.getElementById("ins-vision-ai").addEventListener("click", async (ev) => {
    const btn = ev.currentTarget;
    btn.disabled = true;
    btn.textContent = "👁️ Модель смотрит на вещь… (до 1–2 мин)";
    try {
      const updated = await api("POST", `/api/listings/${l.id}/vision-ai`);
      listingsById.set(String(l.id), updated);
      renderInspectModal(updated);
      loadFeed();
      const v = ((updated.vision || {}).ai) || {};
      toast(`👁️ ИИ-зрение: ${{ original: "похоже на оригинал", replica: "признаки подделки", unclear: "деталей не видно" }[v.verdict] || "готово"} (${v.confidence ?? 0}%)`);
    } catch (err) {
      toast(err.message, true);
      btn.disabled = false;
      btn.textContent = "👁️ ИИ-зрение: проверить вещь";
    }
  });

  // v5.6 🧩 похожие лоты в базе: сколько стоят такие же вещи и насколько этот дешевле
  const simEl = document.getElementById("ins-similar");
  if (simEl) {
    api("GET", `/api/listings/${l.id}/similar?limit=6`).then((r) => {
      if (!document.body.contains(simEl)) return;
      if (!r.n) {
        simEl.textContent = "🧩 Похожих лотов этого бренда и типа в базе пока нет";
        return;
      }
      const ex = (r.items || []).slice(0, 4).map((x) => `<a href="${esc(safeUrl(x.url))}" target="_blank" rel="noopener" title="${esc(x.title || "")}">${fmtPrice(x.price)}</a>`).join(" · ");
      simEl.innerHTML = `🧩 В базе ${r.n} похожих: медиана <b>${fmtPrice(r.median)}</b>, от ${fmtPrice(r.min)}${r.cheaper_than_pct != null ? ` · этот дешевле ${r.cheaper_than_pct}% из них` : ""}${ex ? `<br>${ex}` : ""}`;
    }).catch(() => simEl.remove());
  }

  document.getElementById("ins-hunt-ai").addEventListener("click", async (ev) => {
    const btn = ev.currentTarget;
    btn.disabled = true;
    btn.textContent = "🎯 Смотрю фото и ищу цену в интернете… (до 1–3 мин)";
    try {
      const updated = await api("POST", `/api/listings/${l.id}/hunt-ai`);
      listingsById.set(String(l.id), updated);
      renderInspectModal(updated);
      const d = (((updated.vision || {}).hunt) || {}).decision || {};
      toast(`🎯 ИИ-охотник: ${d.verdict || "готово"}${d.resale ? ` · перепродажа ~${fmtPrice(d.resale)}` : ""}`);
    } catch (err) {
      toast(err.message, true);
      btn.disabled = false;
      btn.textContent = "🎯 ИИ-охотник: пробить цену";
    }
  });

  document.getElementById("ins-find-dups").addEventListener("click", () => {
    document.getElementById("inspect-modal").classList.add("hidden");
    findSimilarForListing(l.id);
  });

  document.getElementById("ins-fav").addEventListener("click", async () => {
    const upd = await toggleFavorite(l.id);
    if (upd) renderInspectModal(upd);
  });

  const tgBtn = document.getElementById("ins-tg");
  if (tgBtn) {
    tgBtn.addEventListener("click", async () => {
      try {
        await api("POST", `/api/telegram/send/${l.id}`);
        toast("📲 Отправлено в Telegram");
      } catch (err) {
        toast(err.message, true);
      }
    });
  }

  const blockBtn = document.getElementById("ins-block-seller");
  if (blockBtn) blockBtn.addEventListener("click", () => banSellerOfListing(l.id));
}

function updateCalcPreview(l, sellPrice, prepCost) {
  const el = document.getElementById("ins-calc-output");
  if (!el) return;
  const buyPrice = l.expected_buy || l.price || 0;
  // v3.5: входящая доставка (пересылка площадки или ПВЗ) + упаковка
  const ship = Number(l.inbound_cost ?? l.ship_cost ?? 0);
  const pack = Number(l.packaging_cost || 0);
  if (!buyPrice || !sellPrice) {
    el.innerHTML = `<span class="muted">Введите ожидаемую цену перепродажи для точного расчёта чистой прибыли и срока экспозиции.</span>`;
    return;
  }
  const commRub = Math.round(sellPrice * (commissionPct / 100));
  const net = sellPrice - commRub;
  const totalIn = buyPrice + prepCost + ship + pack;
  const profit = net - totalIn;
  const roi = totalIn > 0 ? Math.round((profit / totalIn) * 100) : 0;
  const color = profit > 0 ? "var(--green)" : "var(--red)";
  const sign = profit > 0 ? "+" : "";
  const sellForecast = estimateDynamicSellTime(l, sellPrice);

  el.innerHTML = `
    <div class="muted">
      ${l.deal_type === "auction" && buyPrice !== l.price ? `Ожид. выкуп на аукционе: <b>${fmtPrice(buyPrice)}</b> · ` : ""}Закуп + уход${ship ? ` + доставка ${fmtPrice(ship)}` : ""}${pack ? ` + упаковка ${fmtPrice(pack)}` : ""}: <b>${fmtPrice(totalIn)}</b> · Комиссия (${commissionPct}%): <b>−${fmtPrice(commRub)}</b> · На руки: <b>${fmtPrice(net)}</b>
    </div>
    <div class="calc-kpi-row">
      <span>Чистая маржа: <span style="color:${color}">${sign}${fmtPrice(profit)} (${sign}${roi}% ROI)</span></span>
      <span class="sell-time-badge">${esc(sellForecast)}</span>
    </div>
  `;
}

// ---------- Горячие клавиши ----------
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    document.querySelectorAll(".modal").forEach((m) => m.classList.add("hidden"));
    return;
  }

  const insModal = document.getElementById("inspect-modal");
  if (!insModal.classList.contains("hidden") && !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) {
    if (e.key === "ArrowRight" && inspectState.images.length > 1) {
      inspectState.imgIdx = (inspectState.imgIdx + 1) % inspectState.images.length;
      const cur = listingsById.get(String(inspectState.id));
      if (cur) renderInspectModal(cur);
      return;
    }
    if (e.key === "ArrowLeft" && inspectState.images.length > 1) {
      inspectState.imgIdx = (inspectState.imgIdx - 1 + inspectState.images.length) % inspectState.images.length;
      const cur = listingsById.get(String(inspectState.id));
      if (cur) renderInspectModal(cur);
      return;
    }
  }

  if (
    document.getElementById("tab-review").classList.contains("active") &&
    insModal.classList.contains("hidden") &&
    !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)
  ) {
    const firstCard = document.querySelector("#review .card");
    if (!firstCard) return;
    const cid = firstCard.dataset.id;
    if (e.key === "1") changeListingStatus(cid, "authentic");
    else if (e.key === "2") changeListingStatus(cid, "fake");
    else if (e.key === "3") changeListingStatus(cid, "watch");
    else if (e.key === "4") changeListingStatus(cid, "skipped");
    else if (e.key === " ") {
      e.preventDefault();
      openInspectModal(cid);
    } else if (e.key.toLowerCase() === "o" || e.key.toLowerCase() === "щ") {
      const l = listingsById.get(String(cid));
      if (l && l.url) window.open(l.url, "_blank", "noopener");
    }
  }
});

// ---------- Ручной скан Avito, сброс сессии и живой прогресс ----------
// v5.3: 💎 Архив и Люкс — скан строго по пулу (поле запроса не используется), 👁 Слепая охота
document.getElementById("archlux-scan-btn").addEventListener("click", () => {
  document.getElementById("m-type").value = "both";
  runScan("archive");
});

document.getElementById("blind-scan-btn").addEventListener("click", async (e) => {
  if (scanInFlight) {
    toast("Скан уже идёт — дождитесь завершения");
    return;
  }
  const btn = e.currentTarget;
  const old = btn.textContent;
  scanInFlight = true;
  btn.disabled = true;
  btn.textContent = "⏳ ИИ смотрит вещи без бренда…";
  startProgressPolling();
  try {
    const r = await api("POST", "/api/scan/blind", {});
    if (r.skipped || r.error) {
      const msg = r.message || r.error || "Слепая охота не запустилась";
      toast(msg, true);
      // v5.5: нет модели / Ollama не запущена → сразу открываем карточку «📥 Скачать модель»
      // v5.8: нет встроенного ИИ → карточка «🧠 Встроенный ИИ»
      if (/Скачать модель|Установить Ollama|Запустить Ollama|встроенный ИИ|нужен ИИ/.test(msg)) {
        switchTab("settings");
        setTimeout(() => document.getElementById("blind-model-btn").click(), 350);
      }
    } else {
      toast(`👁 Слепая охота: выдача ${r.raw_found}, без бренда на проверку ${r.candidates}, ИИ сказал «ДА» ${r.yes}, в ленту ${r.stored}`);
      if (r.warnings && r.warnings.length) setTimeout(() => toast(r.warnings[0], true), 1800);
      if (r.stored > 0) document.getElementById("filter-hunter").value = "blind";
      await Promise.all([loadFeed(), loadFeedBrands(), refreshCounters()]);
    }
  } catch (err) {
    toast(err.message, true);
  } finally {
    stopProgressPolling();
    scanInFlight = false;
    btn.disabled = false;
    btn.textContent = old;
  }
});

// ---------------------------------------------------------------------------
// v5.4 🔎 Любой бренд, любая модель, любая вещь: чипы «Что ищем» + подсказка «как понят запрос»
// ---------------------------------------------------------------------------
let selectedKinds = (() => {
  try {
    const v = JSON.parse(localStorage.getItem("auto_avito_kinds") || "[]");
    return Array.isArray(v) ? v.filter((k) => KIND_LABELS[k]) : [];
  } catch (_) { return []; }
})();

function kindsItemType(kinds = selectedKinds) {
  if (!kinds.length) return document.getElementById("m-type").value;
  if (kinds.some((k) => k === "glasses" || k === "accessories")) return "all";
  const fw = kinds.includes("footwear");
  const cl = kinds.some((k) => k !== "footwear");
  return fw && cl ? "both" : fw ? "footwear" : "clothing";
}

function renderKindChips() {
  document.querySelectorAll("#kind-chips .chip-kind").forEach((b) => b.classList.toggle("active", selectedKinds.includes(b.dataset.kind)));
  document.getElementById("kind-clear").classList.toggle("hidden", !selectedKinds.length);
  const typeSel = document.getElementById("m-type");
  typeSel.disabled = selectedKinds.length > 0;
  typeSel.title = selectedKinds.length ? "Выбраны виды вещей («Что ищем») — категория определяется по ним" : "";
  localStorage.setItem("auto_avito_kinds", JSON.stringify(selectedKinds));
}

document.querySelectorAll("#kind-chips .chip-kind").forEach((b) => {
  b.addEventListener("click", () => {
    const k = b.dataset.kind;
    selectedKinds = selectedKinds.includes(k) ? selectedKinds.filter((x) => x !== k) : [...selectedKinds, k];
    renderKindChips();
    updateQueryHint();
  });
});
document.getElementById("kind-clear").addEventListener("click", () => {
  selectedKinds = [];
  renderKindChips();
  updateQueryHint();
});

let queryHintSeq = 0;
async function updateQueryHint() {
  const el = document.getElementById("query-hint");
  const q = document.getElementById("m-query").value.trim();
  const seq = ++queryHintSeq;
  if (!q && !selectedKinds.length) { el.innerHTML = ""; return; }
  if (!q) {
    el.innerHTML = `🔎 Пустой запрос: брендовые запросы вида <b>${selectedKinds.map((k) => esc(KIND_LABELS[k])).join(", ")}</b> по кругу — каждый скан берёт следующие бренды`;
    return;
  }
  try {
    const r = await api("GET", `/api/query/parse?q=${encodeURIComponent(q)}&kinds=${encodeURIComponent(selectedKinds.join(","))}`);
    if (seq !== queryHintSeq) return;
    const parts = (r.parts || []).map((p) => {
      const fx = (p.fixes || []).length ? ` <span class="qh-fix" title="Исправлено автоматически">✎ ${esc(p.fixes.join(", "))}</span>` : "";
      return `<span class="qh-part${p.strict ? " qh-strict" : ""}">${esc(p.label)}</span>${fx}`;
    });
    let tail = "";
    if (r.strict) tail = ` · <span class="muted">в ленту — только совпадения${selectedKinds.length ? " выбранных видов" : ""}</span>`;
    else tail = ` · <span class="muted">любые вещи бренда</span>`;
    el.innerHTML = `🔎 ${parts.join(" · ")}${tail}${r.query && r.query !== q ? ` · ищем: <b>${esc(r.query)}</b>` : ""}`;
  } catch (_) {
    if (seq === queryHintSeq) el.innerHTML = "";
  }
}
document.getElementById("m-query").addEventListener("input", debounce(updateQueryHint, 350));
renderKindChips();
updateQueryHint();

document.querySelectorAll("[data-preset]").forEach((chip) => {
  chip.addEventListener("click", () => {
    const p = PRESETS[chip.dataset.preset];
    if (!p) return;
    document.getElementById("m-query").value = p.query;
    document.getElementById("m-type").value = p.type;
    document.getElementById("m-max").value = p.max;
    if (selectedKinds.length) {
      selectedKinds = [];  // подборка задаёт свою категорию — виды вещей сбрасываем
      renderKindChips();
    }
    updateQueryHint();
    toast("Подборка подставлена — нажмите «Сканировать площадки» или «🔥 Весь ЖИР»");
  });
});

function startProgressPolling() {
  const wrap = document.getElementById("scan-progress-wrap");
  const lbl = document.getElementById("scan-progress-label");
  const pctEl = document.getElementById("scan-progress-pct");
  const bar = document.getElementById("scan-progress-bar");
  wrap.classList.remove("hidden");
  lbl.textContent = "Подключение к площадкам…";
  pctEl.textContent = "10%";
  bar.style.width = "10%";

  clearInterval(progressTimer);
  let inFlight = false; // v5.4.1: медленный ответ не копит параллельные запросы статуса
  progressTimer = setInterval(async () => {
    if (inFlight) return;
    inFlight = true;
    try {
      const s = await api("GET", "/api/scan/status");
      if (s.running) {
        const p = s.progress_pct || 15;
        lbl.textContent = s.progress_label || "Сканируем…";
        pctEl.textContent = `${p}%`;
        bar.style.width = `${p}%`;
      }
    } catch (_) {
    } finally {
      inFlight = false;
    }
  }, 850);
}

function stopProgressPolling() {
  clearInterval(progressTimer);
  progressTimer = null;
  document.getElementById("scan-progress-wrap").classList.add("hidden");
}

const ENGINE_SRC_LABEL = { avito: "Avito", youla: "Юла", meshok: "Мешок" };
function engineOne(e) {
  if (!e || e === "—") return "—";
  if (e === "timeout") return "таймаут";
  if (e === "api") return "API площадки";
  if (e === "skipped") return "пропущено";
  return e.includes("browser") ? `Браузер (${e.replace("chrome_tls+", "").replace("browser:", "")})` : "Chrome TLS";
}
// v5.6: общий скан пишет движки по площадкам — «avito:chrome_tls · youla:api»
function engineLabel(engRaw) {
  const e = engRaw || "chrome_tls";
  const parts = e.split(" · ").filter(Boolean);
  return parts.map((p) => {
    const m = p.match(/^(avito|youla|meshok):(.*)$/);
    return m ? `${ENGINE_SRC_LABEL[m[1]]}: ${engineOne(m[2])}` : engineOne(p);
  }).join(" · ") || "—";
}

// v4.0: отчёт антифейк-конвейера (3 ступени + двухступенчатый парсинг)
const STAGE1_RULE_LABEL = { size_run: "размерные ряды", china: "«под заказ / из Китая»", bait: "цены-приманки", stuffing: "спам брендами", new_cheap: "«новое» за копейки", replica_words: "слова «реплика/копия/люкс»" };

// v5.0: 🎯 Smart Hunter — настройки (все поля с data-hk; data-pct — доля 0..1 показывается в %)
function fillHunterForm(s) {
  document.querySelectorAll("[data-hk]").forEach((el) => {
    const v = s[el.dataset.hk];
    if (v === undefined || v === null) return;
    if (el.type === "checkbox") el.checked = v !== false;
    else if (el.dataset.pct) el.value = Math.round(Number(v) * 100);
    else el.value = v;
  });
}
function hunterFormValues() {
  const out = {};
  document.querySelectorAll("[data-hk]").forEach((el) => {
    const k = el.dataset.hk;
    if (el.type === "checkbox") out[k] = el.checked;
    else if (el.tagName === "TEXTAREA" || el.type === "text") out[k] = el.value.trim();
    else if (el.value !== "" && !Number.isNaN(Number(el.value))) out[k] = el.dataset.pct ? Number(el.value) / 100 : Number(el.value);
  });
  return out;
}
function hunterPills(p) {
  const st = p.hunter || {};
  const lbl = p.hunter_labels || {};
  const order = ["instant", "gems", "household", "arbitrage", "uninformed", "sliv", "geo", "pf_parts", "pf_size_grid", "pf_emoji", "pf_retail_price", "reseller_profile", "reseller_desc", "risk", "instant_tg", "instant_vision"];
  const keys = order.filter((k) => st[k]).concat(Object.keys(st).filter((k) => st[k] && !order.includes(k)));
  if (!keys.length) return "";
  return keys.map((k) => `<span class="metric-pill hk-pill">${esc(lbl[k] || k)}: <b>${st[k]}</b></span>`).join("");
}

function pipelineHtml(p, replicas) {
  if (!p) return "";
  const rules = Object.entries(p.stage1_rules || {}).map(([k, v]) => `${STAGE1_RULE_LABEL[k] || k}: ${v}`).join(", ");
  const ex = (p.stage1_examples || []).slice(0, 4).map((x) => `<li>${esc(x)}</li>`).join("");
  return `<div class="pipeline-row">
    <span class="metric-pill pipe-1" title="${esc(rules || "Текстовые паттерны: размерные ряды, «цена для привлечения», спам брендами, «новое» люкс за <25% рынка")}">⛔ Ступень 1 (текст): <b>${p.stage1 || 0}</b></span>
    <span class="metric-pill pipe-2" title="ИИ-антиреплика с учётом траста продавца">🤖 Ступень 2 (ИИ + продавец): <b>${replicas || p.stage2_ai || 0}</b></span>
    <span class="metric-pill pipe-3" title="Одинаковые снимки у разных объявлений — оставлен самый дешёвый">🪞 Ступень 3 (дубли фото): <b>${p.stage3_photo_dupes || 0}</b></span>
    ${p.deep_fetched ? `<span class="metric-pill" title="Страницы открыты только у кандидатов (из ${p.candidates})">🔎 Догружено: <b>${p.deep_fetched}</b> из ${p.candidates}</span>` : ""}
    ${p.resellers ? `<span class="metric-pill" title="После догрузки профиля: продавец — перекуп/магазин (скрыто)">🏪 Перекупов скрыто: <b>${p.resellers}</b></span>` : ""}
    ${p.unreliable ? `<span class="metric-pill" title="${esc(Object.entries(p.unreliable_by || {}).map(([k, v]) => `${(p.unreliable_labels || {})[k] || (k === "low_score" ? "низкий балл доверия" : k)}: ${v}`).join(" · "))}">🧾 Недостоверных скрыто: <b>${p.unreliable}</b></span>` : ""}
    ${p.few_photos ? `<span class="metric-pill" title="Точно известно, что фото меньше минимума (страница открыта или площадка сообщила число фото)">📷 Меньше 2 фото: <b>${p.few_photos}</b></span>` : ""}
    ${p.trust_red ? `<span class="metric-pill" style="color:var(--red)" title="Сохранено с низким доверием к продавцу — проверяйте вручную">🔴 Низкое доверие: <b>${p.trust_red}</b></span>` : ""}
    ${p.banned ? `<span class="metric-pill">🚫 Забаненные продавцы: <b>${p.banned}</b></span>` : ""}
    ${p.notified ? `<span class="metric-pill">📲 В Telegram: <b>${p.notified}</b></span>` : ""}
    ${p.price_drops ? `<span class="metric-pill" title="Уже найденные лоты подешевели на порог и больше: прибыль пересчитана, лоты подняты наверх ленты${p.drop_notified ? `, в Telegram ушло ${p.drop_notified}` : ""}">📉 Подешевели: <b>${p.price_drops}</b></span>` : ""}
    ${p.blind_found ? `<span class="metric-pill" title="Вещи без бренда, которые vision-модель признала архивом / люксом / редким стритвиром">👁 Находки ИИ: <b>${p.blind_found}</b></span>` : ""}
    ${hunterPills(p)}
  </div>${ex ? `<details class="pipe-ex"><summary class="muted">Что отсеяла ступень 1</summary><ul>${ex}</ul></details>` : ""}`;
}

// метрики загрузки выдачи (v5.1: + «⛏ дожим» и потоки, где выдача закончилась)
function fetchPills(f) {
  if (!f || !f.pages_total) return "";
  const parts = [
    `<span class="metric-pill" title="Обязательных страниц выдачи загружено">📄 Страниц: <b>${f.first_try || 0}</b>/${f.pages_total}</span>`,
  ];
  if (f.bonus_pages) parts.push(`<span class="metric-pill" style="color:var(--green)" title="⛏ Дожим: пока у скана оставалось время, загружены глубокие страницы, другие опечатки и «народные» запросы">⛏ Дожим: <b>+${f.bonus_pages}</b></span>`);
  if (f.exhausted) parts.push(`<span class="metric-pill" title="Запросов, где выдача закончилась раньше — их больше не листали, время ушло на другие">🏁 Выдача кончилась: <b>${f.exhausted}</b></span>`);
  if (f.captchas) parts.push(`<span class="metric-pill" style="color:var(--yellow)" title="Капчи / тихие блоки — нажмите «🔓 Капча / Куки»">🛡️ Капч: <b>${f.captchas}</b></span>`);
  return parts.join("");
}

function fetchLine(f) {
  if (!f || !f.pages_total) return "";
  const bits = [`📄 ${f.first_try || 0}/${f.pages_total}`];
  if (f.bonus_pages) bits.push(`⛏ +${f.bonus_pages}`);
  if (f.captchas) bits.push(`🛡️ капч ${f.captchas}`);
  if (f.elapsed_sec) bits.push(`${f.elapsed_sec} с`);
  return `<div class="muted" title="HTTP + браузер, основной профиль">${bits.join(" · ")}</div>`;
}

function renderScanReport(r) {
  const box = document.getElementById("scan-report");
  box.classList.remove("hidden", "blocked");
  if (r.blocked) box.classList.add("blocked");

  const crossTxt = r.cross_posts_collapsed ? `<span class="metric-pill">Кросс-постов схлопнуто: <b>${r.cross_posts_collapsed}</b></span>` : "";
  const metrics = `
    <div class="report-metrics">
      ${r.mode === "fat" ? `<span class="metric-pill" style="border-color:var(--fat);color:var(--fat)">🔥 Режим «Весь жир»</span>` : ""}
      ${SEARCH_MODES[r.search_mode] ? `<span class="metric-pill" title="${esc(SEARCH_MODES[r.search_mode].short)}">${esc(SEARCH_MODES[r.search_mode].label)}</span>` : ""}
      ${r.filters_run != null ? `<span class="metric-pill">Фильтров: <b>${r.filters_run}</b></span>` : ""}
      <span class="metric-pill">Найдено: <b>${r.raw_found ?? 0}</b></span>
      <span class="metric-pill">Отсеяно мусора: <b>${r.junk_filtered ?? 0}</b></span>
      ${r.replicas_filtered ? `<span class="metric-pill" style="border-color:var(--red);color:var(--red)" title="🤖 ИИ-антиреплика отсеяла явные реплики ещё до записи в ленту (Настройки → ИИ)">🤖 ИИ отсеял реплик: <b>${r.replicas_filtered}</b></span>` : ""}
      ${r.relaxed ? `<span class="metric-pill" title="Вещей выбранного типа не нашлось — показаны ближайшие совпадения">🧭 Ближайшие совпадения</span>` : ""}
      <span class="metric-pill">Годных: <b>${r.stored ?? 0}</b> (новых: <b>+${r.newly_added ?? r.stored ?? 0}</b>)</span>
      <span class="metric-pill">👕 <b>${r.clothing_count ?? 0}</b> · 👟 <b>${r.footwear_count ?? 0}</b></span>
      <span class="metric-pill" style="color:var(--fat)">🔥 Жир: <b>${r.fat_count ?? 0}</b></span>
      ${crossTxt}
      ${fetchPills(r.fetch_metrics)}
      ${r.elapsed_sec ? `<span class="metric-pill" title="Общее время скана: загрузка + оценка + сохранение">⏱️ <b>${r.elapsed_sec}</b> с</span>` : ""}
    </div>
  `;

  const bySrc = r.by_source || {};
  const srcCards = Object.entries(bySrc).map(([k, v]) => `
    <div class="src-break-card ${v.blocked ? "blocked" : ""}">
      <div class="src-name"><span class="src-badge src-${esc(k)}">${(SOURCE_META[k] || {}).emoji || ""} ${esc(v.label || (SOURCE_META[k] || {}).label || k)}</span>
        <span class="muted">${esc(engineLabel(v.engine))}</span></div>
      <div>Найдено <b>${v.raw_found ?? 0}</b> · мусор <b>${v.junk_filtered ?? 0}</b> · годных <b>${v.stored ?? v.found ?? 0}</b></div>
      ${v.clones_collapsed ? `<div class="muted">Клонов схлопнуто: ${v.clones_collapsed}</div>` : ""}
      ${fetchLine(v.fetch)}
      ${(v.junk_reasons || []).length ? `<div class="muted" title="Почему отсеяно">🧹 ${v.junk_reasons.map((j) => `${esc(j.reason)}: ${j.count}`).join(" · ")}</div>` : ""}
      ${v.blocked ? `<div style="color:var(--yellow)">⚠️ Капча / блок</div>` : ""}
    </div>`).join("");
  const breakdown = srcCards ? `<div class="src-breakdown">${srcCards}</div>` : "";

  const topFat = (r.top_fat || []).length
    ? `<div class="top-fat-list">${r.top_fat.slice(0, 6).map((x) => `
        <div class="top-fat-item" data-open-id="${x.id}">
          <span class="src-badge src-${esc(x.source || "avito")}">${(SOURCE_META[x.source] || {}).emoji || ""}</span>
          <span class="t">${esc(x.title)}</span>
          <span>${fmtPrice(x.price)}</span>
          <span class="p">+${fmtPrice(x.est_profit)} · ${x.est_roi}%</span>
          <span class="fat-ribbon" style="position:static">🔥 ${x.fat_score}</span>
        </div>`).join("")}</div>`
    : "";

  let warnHtml = "";
  if (r.warnings && r.warnings.length) {
    warnHtml = `<div class="muted" style="color:var(--yellow);margin-top:6px">⚠️ ${esc(r.warnings.join(" "))}</div>`;
  }
  if (r.blocked) {
    warnHtml += `
      <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-top:4px">
        <button type="button" class="btn sm warn-outline" id="report-unlock-btn">
          🔓 Открыть браузер Chrome/Edge и пройти капчу
        </button>
        <span class="muted">После разового прохождения куки сохранятся автоматически.</span>
      </div>
    `;
  }

  box.innerHTML = metrics + pipelineHtml(r.pipeline, r.replicas_filtered) + breakdown + topFat + warnHtml;
  const unlockBtn = document.getElementById("report-unlock-btn");
  if (unlockBtn) unlockBtn.addEventListener("click", triggerBrowserUnlock);
  box.querySelectorAll("[data-open-id]").forEach((el) => el.addEventListener("click", () => openInspectModal(el.dataset.openId)));
}

function resetRestrictiveFeedFiltersIfNeeded(mode = "normal", itemType = "both") {
  // Чтобы после нового скана другого бренда (например, Raf Simons) старый фильтр ленты не прятал результаты!
  // v4.1: сбрасываем ВСЕ фильтры ленты, которые могли спрятать свежие лоты (площадка, жир, аукционы,
  // статус, траст, ИИ, состояние, размер, категория) — и говорим, что именно сбросили.
  const reset = [];
  const setVal = (id, label, keep = []) => {
    const el = document.getElementById(id);
    if (el && el.value !== "" && !keep.includes(el.value)) { el.value = ""; reset.push(label); }
  };
  setVal("filter-brand", "бренд");
  setVal("search", "поиск");
  setVal("filter-status", "статус");
  setVal("filter-trust", "траст");
  setVal("filter-hunter", "Smart Hunter");
  setVal("filter-kind", "вид вещи", ["model"]);
  setVal("filter-cred", "достоверность");
  setVal("filter-ai", "ИИ");
  setVal("filter-condition", "состояние");
  setVal("filter-size", "размер", ["__mine__"]);
  if (onlyDropFeed) {
    onlyDropFeed = false;
    document.getElementById("toggle-drop-feed").classList.remove("active");
    reset.push("снижение цены");
  }
  if (onlyFatFeed && mode !== "fat") {
    onlyFatFeed = false;
    document.getElementById("toggle-fat-feed").classList.remove("active");
    reset.push("только жир");
  }
  if (onlyAuctionFeed) {
    onlyAuctionFeed = false;
    document.getElementById("toggle-auction-feed").classList.remove("active");
    reset.push("аукционы");
  }
  if (activeSource) {
    activeSource = "";
    document.querySelectorAll("#src-tabs .seg-btn").forEach((b) => b.classList.toggle("active", !b.dataset.src));
    reset.push("площадка");
  }
  if (activeCategory && (itemType === "both" || itemType !== activeCategory)) {
    activeCategory = "";
    document.querySelectorAll("#cat-tabs .seg-btn").forEach((b) => b.classList.toggle("active", !b.dataset.cat));
    reset.push("категория");
  }
  return reset;
}

function selectedSources() {
  const picked = [...document.querySelectorAll('#source-pills input[data-src]')].filter((x) => x.checked).map((x) => x.dataset.src);
  return picked;
}

// v3.6: ни одна площадка не отмечена (или выбор разошёлся с Настройками) → просто отмечаем все и ищем
function ensureSourcesSelected() {
  const boxes = [...document.querySelectorAll('#source-pills input[data-src]')];
  if (boxes.some((b) => b.checked)) return false;
  boxes.forEach((b) => { b.checked = true; });
  localStorage.setItem("auto_avito_sources", JSON.stringify(selectedSources()));
  return true;
}

function buildScanPayload(mode) {
  return {
    query: document.getElementById("m-query").value.trim(),
    item_type: document.getElementById("m-type").value,
    region: document.getElementById("m-region").value,
    min_price: valOrNull("m-min"),
    max_price: valOrNull("m-max"),
    size: document.getElementById("m-size").value.trim(),
    exclude_keywords: document.getElementById("m-exc").value.trim(),
    sort_avito: document.getElementById("m-sort").value,
    pages: Number(document.getElementById("m-pages").value) || 2,
    only_delivery: document.getElementById("m-delivery").checked,
    expand_cyrillic: document.getElementById("m-cyrillic").checked,
    sources: selectedSources(),
    kinds: mode === "normal" ? selectedKinds.slice() : [],
    mode,
    search_mode: currentSearchMode(),
  };
}

let scanInFlight = false;

async function runScan(mode) {
  if (scanInFlight) {
    toast("Скан уже идёт — дождитесь завершения");
    return;
  }
  if (ensureSourcesSelected()) toast("Площадки не были выбраны — ищем на всех: Avito, Юла и Мешок");
  const payload = buildScanPayload(mode);
  const btns = ["manual-scan-btn", "fat-scan-btn", "fat-scan-btn-2"].map((id) => document.getElementById(id));
  const oldTexts = btns.map((b) => b.textContent);
  scanInFlight = true;
  btns.forEach((b) => { b.disabled = true; });
  const active = mode === "fat" ? btns[1] : btns[0];
  active.textContent = mode === "fat" ? "⏳ Ищем жир…" : mode === "archive" ? "⏳ 💎 Архив и Люкс…" : "⏳ Идёт сканирование…";
  const archBtn = document.getElementById("archlux-scan-btn");
  const archOld = archBtn.textContent;
  archBtn.disabled = true;
  if (mode === "archive") archBtn.textContent = "⏳ Сканируем пул архива и люкса…";
  if (mode === "fat") btns[2].textContent = "⏳ Ищем жир на всех площадках…";
  startProgressPolling();

  try {
    const r = await api("POST", "/api/scan/manual", payload);
    if (r.skipped) {
      toast(r.message || "Скан уже выполняется");
    } else {
      renderScanReport(r);
      if (r.stored > 0) {
        const wasReset = resetRestrictiveFeedFiltersIfNeeded(mode, mode === "normal" ? kindsItemType() : payload.item_type);
        if (wasReset.length) setTimeout(() => toast(`Фильтры ленты сброшены (${wasReset.join(", ")}), чтобы показать новые лоты. ⭐ «На выкуп» и статусы сохранены`), 1600);
      }
      if (mode === "fat") {
        toast(`🔥 Найдено жирных сделок: ${r.fat_count} из ${r.stored} годных`);
        if (document.getElementById("tab-fat").classList.contains("active")) await loadFat();
      } else if (mode === "archive") {
        toast(`💎 Архив и Люкс: годных ${r.stored} (👕 ${r.clothing_count}, 👟 ${r.footwear_count}). Запросы: ${r.query_used || "пул"}`);
        document.getElementById("archlux-hint").textContent = r.query_used ? `последний скан: ${r.query_used}` : "";
      } else {
        const extra = [];
        if (r.model_full) extra.push(`🎯 точная модель: ${r.model_full}`);
        if (r.intent_dropped) extra.push(`🔎 отсеяно других моделей/вещей: ${r.intent_dropped}`);
        toast(`Готово: годных ${r.stored} (👕 ${r.clothing_count}, 👟 ${r.footwear_count}, 🔥 ${r.fat_count ?? 0})${extra.length ? " · " + extra.join(" · ") : ""}`);
        if (r.model_full && r.stored) {
          const fk = document.getElementById("filter-kind");
          if (fk && !fk.value) setTimeout(() => toast("Подсказка: «🎯 Точная модель» в фильтре ленты покажет только точные совпадения"), 2600);
        }
      }
      await Promise.all([loadFeed(), loadFeedBrands(), refreshCounters()]);
    }
  } catch (err) {
    toast(err.message, true);
  } finally {
    stopProgressPolling();
    scanInFlight = false;
    btns.forEach((b, i) => { b.disabled = false; b.textContent = oldTexts[i]; });
    archBtn.disabled = false;
    archBtn.textContent = archOld;
  }
}

document.getElementById("manual-scan-form").addEventListener("submit", (e) => {
  e.preventDefault();
  runScan("normal");
});
document.getElementById("fat-scan-btn").addEventListener("click", () => runScan("fat"));
document.getElementById("fat-scan-btn-2").addEventListener("click", () => runScan("fat"));

document.querySelectorAll('#source-pills input[data-src]').forEach((cb) => {
  cb.addEventListener("change", () => {
    localStorage.setItem("auto_avito_sources", JSON.stringify(selectedSources()));
  });
});

document.getElementById("reset-session-btn").addEventListener("click", async () => {
  try {
    await api("POST", "/api/scan/reset", { clear_cookies: false });
    toast("Сессия Chrome TLS и контекст браузера перезапущены — готово к скану!");
    refreshCounters();
  } catch (e) {
    toast(e.message, true);
  }
});

document.getElementById("clear-cookies-btn").addEventListener("click", async () => {
  try {
    await api("POST", "/api/scan/reset", { clear_cookies: true });
    toast("Куки очищены, сетевой и браузерный движки сброшены!");
    refreshCounters();
  } catch (e) {
    toast(e.message, true);
  }
});

document.getElementById("save-as-filter-btn").addEventListener("click", async () => {
  const q = document.getElementById("m-query").value.trim();
  const itemType = document.getElementById("m-type").value;
  const kindsTxt = selectedKinds.map((k) => KIND_LABELS[k].replace(/^\S+\s/, "").toLowerCase()).join(", ");
  const name = q
    ? `${q.slice(0, 38)} (${kindsTxt || (itemType === "clothing" ? "одежда" : itemType === "footwear" ? "обувь" : "всё")})`
    : (kindsTxt ? `Брендовые: ${kindsTxt}` : "Авто-подборка брендов (одежда и обувь)");
  const payload = {
    name,
    brands: q,
    include_keywords: "",
    exclude_keywords: document.getElementById("m-exc").value.trim() || "реплика, копия, паль, под заказ",
    item_type: itemType,
    min_price: valOrNull("m-min"),
    max_price: valOrNull("m-max"),
    size: document.getElementById("m-size").value.trim(),
    region: document.getElementById("m-region").value || "all",
    only_delivery: document.getElementById("m-delivery").checked,
    condition: "any",
    sources: (selectedSources().length ? selectedSources() : ALL_SOURCES).join(","),
    kinds: selectedKinds.join(","),
    enabled: true,
  };
  try {
    await api("POST", "/api/filters", payload);
    toast(`Фильтр «${name}» сохранён`);
  } catch (e) {
    toast(e.message, true);
  }
});

async function runAllSavedFilters(triggerBtn) {
  const oldText = triggerBtn.textContent;
  triggerBtn.disabled = true;
  triggerBtn.textContent = "⏳ Сканируем…";
  startProgressPolling();
  try {
    const r = await api("POST", "/api/scan/now");
    if (r.skipped) {
      toast(r.message || "Сканирование уже идёт");
    } else {
      renderScanReport(r);
      toast(`Фильтров проверено: ${r.filters_run}, годных: ${r.stored}, 🔥 ${r.fat_count ?? 0}`);
      await Promise.all([loadFeed(), loadFeedBrands(), refreshCounters()]);
      if (document.getElementById("tab-filters").classList.contains("active")) loadFilters();
    }
  } catch (e) {
    toast(e.message, true);
  } finally {
    stopProgressPolling();
    triggerBtn.disabled = false;
    triggerBtn.textContent = oldText;
  }
}

document.getElementById("run-all-filters").addEventListener("click", (e) => runAllSavedFilters(e.currentTarget));
document.getElementById("run-filters-tab").addEventListener("click", (e) => runAllSavedFilters(e.currentTarget));

async function triggerBrowserUnlock() {
  toast("Открываем Chrome/Edge… Пройдите капчу на Avito (если появится), окно закроется само.");
  try {
    const r = await api("POST", "/api/avito/unlock");
    if (r.ok) {
      toast(r.message || "Доступ подтверждён, куки сохранены!");
      refreshCounters();
    } else {
      toast(r.error || "Не удалось подтвердить доступ", true);
    }
  } catch (e) {
    toast(e.message, true);
  }
}

document.getElementById("unlock-avito-top").addEventListener("click", triggerBrowserUnlock);
document.getElementById("unlock-avito-settings").addEventListener("click", triggerBrowserUnlock);

// ---------- Лента и сводная аналитика ----------
document.querySelectorAll("#cat-tabs .seg-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("#cat-tabs .seg-btn").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    activeCategory = btn.dataset.cat || "";
    loadFeed();
  });
});

document.querySelectorAll("#src-tabs .seg-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("#src-tabs .seg-btn").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    activeSource = btn.dataset.src || "";
    loadFeed();
  });
});

document.getElementById("toggle-fat-feed").addEventListener("click", (e) => {
  onlyFatFeed = !onlyFatFeed;
  e.currentTarget.classList.toggle("active", onlyFatFeed);
  loadFeed();
});

document.getElementById("toggle-auction-feed").addEventListener("click", (e) => {
  onlyAuctionFeed = !onlyAuctionFeed;
  e.currentTarget.classList.toggle("active", onlyAuctionFeed);
  loadFeed();
});

document.getElementById("toggle-nofake-feed").addEventListener("click", (e) => {
  hideFakesFeed = !hideFakesFeed;
  e.currentTarget.classList.toggle("active", hideFakesFeed);
  loadFeed();
});

document.getElementById("toggle-delivery-feed").addEventListener("click", (e) => {
  onlyDeliveryFeed = !onlyDeliveryFeed;
  e.currentTarget.classList.toggle("active", onlyDeliveryFeed);
  loadFeed();
});

document.getElementById("toggle-drop-feed").addEventListener("click", (e) => {
  onlyDropFeed = !onlyDropFeed;
  e.currentTarget.classList.toggle("active", onlyDropFeed);
  loadFeed();
});

function renderFeedSummary(items) {
  const bar = document.getElementById("feed-summary");
  if (!items.length) {
    bar.classList.add("hidden");
    return;
  }
  const cCnt = items.filter((x) => x.category === "clothing").length;
  const fCnt = items.filter((x) => x.category === "footwear").length;
  const profItems = items.filter((x) => x.est_profit != null && x.est_profit > 0);
  const avgProf = profItems.length
    ? Math.round(profItems.reduce((acc, x) => acc + x.est_profit, 0) / profItems.length)
    : 0;
  const fastCnt = items.filter((x) => (x.sell_days_max || 99) <= 7).length;
  const excCnt = items.filter((x) => ["new_tag", "like_new", "excellent"].includes(x.condition_grade)).length;
  const fatCnt = items.filter((x) => x.is_fat).length;
  const srcCnt = ALL_SOURCES.map((k) => [k, items.filter((x) => (x.source || "avito") === k).length]).filter(([, n]) => n > 0);

  bar.classList.remove("hidden");
  bar.innerHTML = `
    <span>Показано: <b>${items.length}</b> (👕 ${cCnt} · 👟 ${fCnt})</span>
    ${srcCnt.length > 1 ? `<span>${srcCnt.map(([k, n]) => `${SOURCE_META[k].emoji} ${SOURCE_META[k].label}: <b>${n}</b>`).join(" · ")}</span>` : ""}
    <span style="color:var(--fat)">🔥 Жир: <b>${fatCnt}</b></span>
    <span>🟢 Состояние ≥8/10: <b>${excCnt}</b></span>
    <span>💰 Плюсовая маржа: <b>${profItems.length} шт.</b> ${avgProf > 0 ? `(ср. <b>+${fmtPrice(avgProf)}</b>)` : ""}</span>
    <span>⚡ Быстрый флип (≤7 дн.): <b>${fastCnt} шт.</b></span>
  `;
}

async function loadFeed() {
  const status = document.getElementById("filter-status").value;
  const brand = document.getElementById("filter-brand").value;
  const minCond = document.getElementById("filter-condition").value;
  const sort = document.getElementById("sort").value;
  const q = document.getElementById("search").value.trim();

  const params = new URLSearchParams({ sort });
  if (status) params.set("status", status);
  if (brand) params.set("brand", brand);
  if (minCond) params.set("min_condition", minCond);
  if (activeCategory) params.set("category", activeCategory);
  if (onlyDeliveryFeed) params.set("only_delivery", "true");
  if (onlyDropFeed) params.set("only_price_drop", "true");
  if (q) params.set("q", q);
  if (activeSource) params.set("source", activeSource);
  if (onlyFatFeed) params.set("fat_only", "true");
  if (onlyAuctionFeed) params.set("deal_type", "auction");
  const aiSel = document.getElementById("filter-ai");
  const aiVal = aiSel ? aiSel.value : "";
  if (hideFakesFeed && aiVal !== "replica") params.set("hide_fakes", "true");
  if (aiVal) params.set("ai", aiVal);
  const sizeVal = resolveSizeFilter(document.getElementById("filter-size").value);
  if (sizeVal) params.set("size", sizeVal);
  const trustVal = document.getElementById("filter-trust").value;
  if (trustVal) params.set("trust", trustVal);
  const hunterVal = document.getElementById("filter-hunter").value;
  if (hunterVal) params.set("hunter", hunterVal);
  const kindVal = document.getElementById("filter-kind").value;
  if (kindVal) params.set("kind", kindVal);
  const credEl = document.getElementById("filter-cred");
  if (credEl && credEl.value) params.set("cred", credEl.value);

  const feed = document.getElementById("feed");
  try {
    const items = await api("GET", `/api/listings?${params.toString()}`);
    rememberListings(items);
    renderFeedSummary(items);
    if (!items.length) {
      feed.innerHTML = `
        <div class="empty">
          По текущим условиям объявлений нет. Выберите подборку выше или введите бренд (например, <b>Raf Simons</b>, <b>Stone Island</b>) и нажмите
          <b>«🔍 Сканировать площадки»</b> или <b>«🔥 Весь ЖИР»</b>.
        </div>`;
      return;
    }
    feed.innerHTML = items.map(cardHtml).join("");
    bindCardActions(feed);
  } catch (e) {
    feed.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
  }
}

document.getElementById("search").addEventListener("input", debounce(loadFeed, 250));
document.getElementById("filter-brand").addEventListener("change", loadFeed);
document.getElementById("filter-condition").addEventListener("change", loadFeed);
document.getElementById("filter-ai").addEventListener("change", loadFeed);
document.getElementById("filter-status").addEventListener("change", loadFeed);
document.getElementById("filter-size").addEventListener("change", loadFeed);
document.getElementById("filter-trust").addEventListener("change", loadFeed);
document.getElementById("filter-hunter").addEventListener("change", loadFeed);
document.getElementById("filter-kind").addEventListener("change", loadFeed);
document.getElementById("filter-cred").addEventListener("change", loadFeed);
document.getElementById("sort").addEventListener("change", loadFeed);

// v4.0: «мой размер» — берём из Настроек (одежда или обувь — по выбранной категории ленты)
function resolveSizeFilter(v) {
  if (v !== "__mine__") return v;
  if (activeCategory === "footwear") return appSettings.my_shoe_size || "";
  if (activeCategory === "clothing") return appSettings.my_size || "";
  return appSettings.my_size || appSettings.my_shoe_size || "";
}

function fillSizeSelects() {
  const sel = document.getElementById("filter-size");
  const cur = sel.value;
  const mine = [appSettings.my_size, appSettings.my_shoe_size].filter(Boolean).join(" / ");
  sel.innerHTML = `<option value="">📏 Любой размер</option>` +
    (mine ? `<option value="__mine__">✅ Мой размер (${esc(mine)})</option>` : "") +
    `<optgroup label="👕 Одежда">${(sizeOptions.clothing || []).map((x) => `<option value="${esc(x)}">${esc(x)}</option>`).join("")}</optgroup>` +
    `<optgroup label="👟 Обувь, EU">${(sizeOptions.footwear || []).map((x) => `<option value="${esc(x)}">EU ${esc(x)}</option>`).join("")}</optgroup>`;
  if ([...sel.options].some((o) => o.value === cur)) sel.value = cur;
  const my = document.getElementById("set-my-size");
  const myShoe = document.getElementById("set-my-shoe");
  if (my) {
    my.innerHTML = `<option value="">—</option>` + (sizeOptions.clothing || []).map((x) => `<option value="${esc(x)}">${esc(x)}</option>`).join("");
    my.value = appSettings.my_size || "";
  }
  if (myShoe) {
    myShoe.innerHTML = `<option value="">—</option>` + (sizeOptions.footwear || []).map((x) => `<option value="${esc(x)}">EU ${esc(x)}</option>`).join("");
    myShoe.value = appSettings.my_shoe_size || "";
  }
}

async function loadSizeOptions() {
  try {
    const r = await api("GET", "/api/sizes");
    sizeOptions = { clothing: r.clothing || sizeOptions.clothing, footwear: r.footwear || sizeOptions.footwear };
  } catch (_) {}
  fillSizeSelects();
}

document.getElementById("export-csv").addEventListener("click", () => {
  window.location.href = "/api/export/listings.csv";
});

document.getElementById("clear-feed").addEventListener("click", async () => {
  const st = document.getElementById("filter-status").value;
  const label = st ? `все объявления со статусом «${STATUS_LABEL[st]}»` : "ленту объявлений";
  if (!confirm(`Удалить ${label}?\n\n⭐ «На выкуп» и лоты со статусами «Закуп / Слежу / Оригинал / Продано» сохранятся.`)) return;
  try {
    const url = st ? `/api/listings?status=${encodeURIComponent(st)}` : "/api/listings";
    const r = await api("DELETE", url);
    toast(`Удалено объявлений: ${r.deleted}${r.kept ? ` · сохранено ⭐/статусов: ${r.kept}` : ""}`);
    loadFeed();
    loadFeedBrands();
    refreshCounters();
  } catch (e) {
    toast(e.message, true);
  }
});

// ---------- 🔥 Весь жир ----------
async function loadFat() {
  const grid = document.getElementById("fat-grid");
  const summary = document.getElementById("fat-summary");
  const params = new URLSearchParams({ fat_only: "true", sort: "fat", limit: "200" });
  if (fatSource) params.set("source", fatSource);
  document.getElementById("fat-criteria").textContent =
    `Чистая маржа ≥ ${fmtPrice(fatSettings.fat_min_profit)} и ROI ≥ ${fatSettings.fat_min_roi}% · известный бренд · без серьёзных нюансов · низкий/средний риск пали · продажа ≤ 3 недель (пороги — в Настройках)`;
  try {
    const items = await api("GET", `/api/listings?${params.toString()}`);
    rememberListings(items);
    if (!items.length) {
      summary.classList.add("hidden");
      grid.innerHTML = `
        <div class="empty fat-scan-hero">
          <div class="big">🔥</div>
          Жирных сделок пока нет. Нажмите <b>«🔥 Прочесать все площадки»</b> — сканер пройдёт Avito, Юлу и Мешок
          по самым ликвидным брендам (или по вашему запросу в поле поиска на вкладке «Скан») и оставит только лоты с крупной маржой.
        </div>`;
      return;
    }
    const totalProfit = items.reduce((acc, x) => acc + (x.est_profit || 0), 0);
    const avgRoi = Math.round(items.reduce((acc, x) => acc + (x.est_roi || 0), 0) / items.length);
    const srcCnt = ALL_SOURCES.map((k) => [k, items.filter((x) => (x.source || "avito") === k).length]).filter(([, n]) => n > 0);
    summary.classList.remove("hidden");
    summary.innerHTML = `
      <span>🔥 Жирных лотов: <b>${items.length}</b></span>
      <span>💰 Суммарная чистая маржа: <b>+${fmtPrice(totalProfit)}</b></span>
      <span>📈 Средний ROI: <b>${avgRoi}%</b></span>
      <span>${srcCnt.map(([k, n]) => `${SOURCE_META[k].emoji} ${SOURCE_META[k].label}: <b>${n}</b>`).join(" · ")}</span>
    `;
    grid.innerHTML = items.map(cardHtml).join("");
    bindCardActions(grid);
  } catch (e) {
    grid.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
  }
}

document.querySelectorAll("#fat-src-tabs .seg-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("#fat-src-tabs .seg-btn").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    fatSource = btn.dataset.src || "";
    loadFat();
  });
});

// ---------- Проверка и Сделки ----------
async function loadReview() {
  const box = document.getElementById("review");
  try {
    const items = await api("GET", "/api/listings?status=new&sort=score");
    rememberListings(items);
    document.getElementById("review-count").textContent = `К проверке: ${items.length}`;
    if (!items.length) {
      box.innerHTML = `<div class="empty">Все новые лоты проверены. Запустите скан для поиска свежих объявлений!</div>`;
      return;
    }
    box.innerHTML = items.map(cardHtml).join("");
    bindCardActions(box);
  } catch (e) {
    box.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
  }
}

document.querySelectorAll("#deals-tabs .seg-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("#deals-tabs .seg-btn").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    activeDealStatus = btn.dataset.dstatus;
    loadDeals();
  });
});

async function loadDeals() {
  const box = document.getElementById("deals-grid");
  try {
    const items = await api("GET", `/api/listings?status=${encodeURIComponent(activeDealStatus)}&sort=profit`);
    rememberListings(items);
    if (!items.length) {
      box.innerHTML = `<div class="empty">В разделе «${STATUS_LABEL[activeDealStatus]}» пока пусто.</div>`;
      return;
    }
    box.innerHTML = items.map(cardHtml).join("");
    bindCardActions(box);
  } catch (e) {
    box.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
  }
}

// ---------- Фильтры ----------
async function loadFilters() {
  const box = document.getElementById("filters");
  try {
    filtersCache = await api("GET", "/api/filters");
    if (!filtersCache.length) {
      box.innerHTML = `<div class="empty">Сохранённых фильтров нет. Нажмите «+ Создать фильтр».</div>`;
      return;
    }
    box.innerHTML = filtersCache.map(filterCardHtml).join("");
    bindFilterActions(box);
  } catch (e) {
    box.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
  }
}

function filterCardHtml(f) {
  const tags = [`<span class="tag">${esc(TYPE_LABEL[f.item_type] || TYPE_LABEL.both)}</span>`];
  if (f.brands) tags.push(`<span class="tag">Бренды: ${esc(f.brands)}</span>`);
  if (f.include_keywords) tags.push(`<span class="tag">+ ${esc(f.include_keywords)}</span>`);
  if (f.exclude_keywords) tags.push(`<span class="tag">− ${esc(f.exclude_keywords)}</span>`);
  if (f.min_price) tags.push(`<span class="tag">от ${fmtPrice(f.min_price)}</span>`);
  if (f.max_price) tags.push(`<span class="tag">до ${fmtPrice(f.max_price)}</span>`);
  if (f.size) tags.push(`<span class="tag">р-р: ${esc(f.size)}</span>`);
  if (f.condition && f.condition !== "any") tags.push(`<span class="tag">сост: ${f.condition === "new" ? "Новое/Идеал" : "Отл.+"}</span>`);
  if (f.only_delivery) tags.push(`<span class="tag">📦 Доставка</span>`);
  if (f.region) tags.push(`<span class="tag">регион: ${esc(f.region)}</span>`);
  const fsrc = String(f.sources || ALL_SOURCES.join(",")).split(",").filter(Boolean);
  tags.unshift(fsrc.map((k) => `<span class="src-badge src-${esc(k)}">${(SOURCE_META[k] || {}).emoji || ""} ${esc((SOURCE_META[k] || {}).label || k)}</span>`).join(" "));

  const lastRun = f.last_run_at
    ? `Последний скан: ${esc(f.last_run_at)} · сохранено ${f.last_run_found}`
    : "Ещё не запускался";

  return `
  <div class="filter-card" data-id="${f.id}">
    <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
      <h3>${esc(f.name)}</h3>
      <span class="status-pill ${f.enabled ? "status-authentic" : "status-skipped"}">
        ${f.enabled ? "Активен" : "Выкл"}
      </span>
    </div>
    <div class="ftags">${tags.join("")}</div>
    <div class="muted">${lastRun}</div>
    <div class="factions">
      <button type="button" class="btn sm primary" data-run="${f.id}">▶ Сканировать</button>
      <button type="button" class="btn sm" data-edit="${f.id}">Изменить</button>
      <button type="button" class="btn sm" data-toggle="${f.id}">${f.enabled ? "Выключить" : "Включить"}</button>
      <button type="button" class="btn sm red" data-del="${f.id}">Удалить</button>
    </div>
  </div>`;
}

function bindFilterActions(box) {
  box.querySelectorAll("[data-run]").forEach((b) =>
    b.addEventListener("click", async () => {
      const old = b.textContent;
      b.disabled = true;
      b.textContent = "⏳ Скан…";
      try {
        const r = await api("POST", `/api/filters/${b.dataset.run}/run`);
        if (r.skipped) {
          toast(r.message || "Сканирование уже выполняется");
          return;
        }
        toast(`«${r.filter}»: годных ${r.stored} (👕 ${r.clothing_count}, 👟 ${r.footwear_count}, 🔥 ${r.fat_count ?? 0})${r.replicas_filtered ? ` · 🤖 отсеяно реплик: ${r.replicas_filtered}` : ""}`);
        if (r.warnings && r.warnings.length) setTimeout(() => toast(r.warnings.join(" "), true), 2500);
        loadFilters();
        refreshCounters();
      } catch (e) {
        toast(e.message, true);
      } finally {
        b.disabled = false;
        b.textContent = old;
      }
    })
  );
  box.querySelectorAll("[data-edit]").forEach((b) =>
    b.addEventListener("click", () => openFilterModal(b.dataset.edit))
  );
  box.querySelectorAll("[data-toggle]").forEach((b) =>
    b.addEventListener("click", async () => {
      const f = filtersCache.find((x) => String(x.id) === String(b.dataset.toggle));
      if (!f) return;
      await api("PUT", `/api/filters/${f.id}`, { enabled: !f.enabled });
      loadFilters();
    })
  );
  box.querySelectorAll("[data-del]").forEach((b) =>
    b.addEventListener("click", async () => {
      if (!confirm("Удалить этот фильтр?")) return;
      await api("DELETE", `/api/filters/${b.dataset.del}`);
      toast("Фильтр удалён");
      loadFilters();
    })
  );
}

const filterModal = document.getElementById("filter-modal");
document.getElementById("new-filter").addEventListener("click", () => openFilterModal());

function openFilterModal(id) {
  const f = id ? filtersCache.find((x) => String(x.id) === String(id)) : null;
  document.getElementById("filter-modal-title").textContent = f ? "Изменить фильтр" : "Новый фильтр";
  document.getElementById("f-id").value = f ? f.id : "";
  document.getElementById("f-name").value = f ? f.name : "";
  document.getElementById("f-type").value = f && f.item_type ? f.item_type : "both";
  document.getElementById("f-region").value = f && f.region ? f.region : "all";
  document.getElementById("f-brands").value = f ? f.brands : "";
  document.getElementById("f-inc").value = f ? f.include_keywords : "";
  document.getElementById("f-exc").value = f ? f.exclude_keywords : "реплика, копия, паль, под заказ";
  document.getElementById("f-min").value = f && f.min_price != null ? f.min_price : "";
  document.getElementById("f-max").value = f && f.max_price != null ? f.max_price : "";
  document.getElementById("f-size").value = f ? f.size : "";
  document.getElementById("f-cond").value = f ? f.condition : "any";
  document.getElementById("f-delivery").checked = !!(f && f.only_delivery);
  const fsrc = String((f && f.sources) || ALL_SOURCES.join(",")).split(",");
  ALL_SOURCES.forEach((k) => { document.getElementById(`f-src-${k}`).checked = fsrc.includes(k); });
  const fk = String((f && f.kinds) || "").split(",").filter(Boolean);
  document.querySelectorAll("#f-kinds input[data-fkind]").forEach((cb) => { cb.checked = fk.includes(cb.dataset.fkind); });
  filterModal.classList.remove("hidden");
}

document.getElementById("filter-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const id = document.getElementById("f-id").value;
  const payload = {
    name: document.getElementById("f-name").value.trim(),
    item_type: document.getElementById("f-type").value,
    region: document.getElementById("f-region").value.trim() || "all",
    brands: document.getElementById("f-brands").value.trim(),
    include_keywords: document.getElementById("f-inc").value.trim(),
    exclude_keywords: document.getElementById("f-exc").value.trim(),
    min_price: valOrNull("f-min"),
    max_price: valOrNull("f-max"),
    size: document.getElementById("f-size").value.trim(),
    condition: document.getElementById("f-cond").value,
    only_delivery: document.getElementById("f-delivery").checked,
    sources: ALL_SOURCES.filter((k) => document.getElementById(`f-src-${k}`).checked).join(",") || ALL_SOURCES.join(","),
    kinds: [...document.querySelectorAll("#f-kinds input[data-fkind]:checked")].map((cb) => cb.dataset.fkind).join(","),
  };
  try {
    if (id) await api("PUT", `/api/filters/${id}`, payload);
    else await api("POST", "/api/filters", payload);
    filterModal.classList.add("hidden");
    toast("Фильтр сохранён");
    loadFilters();
  } catch (err) {
    toast(err.message, true);
  }
});

// ---------- 🔍 Подбор по фото (Drag&Drop + Ctrl+V) ----------
let lastPhotoData = null;

async function loadPhotoTab() {
  // v4.0: фильтр базы больше не нужен — сравниваем со всеми лотами, у которых есть отпечаток фото
}

document.getElementById("photo-threshold").addEventListener("input", (e) => {
  document.getElementById("photo-threshold-val").textContent = e.target.value;
});

const dropZone = document.getElementById("drop");
const photoFileInput = document.getElementById("photo-file");

function showPhotoPreviewFile(file) {
  const prev = document.getElementById("photo-preview");
  if (!file) {
    prev.classList.add("hidden");
    prev.removeAttribute("src");
    return;
  }
  const reader = new FileReader();
  reader.onload = (ev) => {
    prev.src = ev.target.result;
    prev.classList.remove("hidden");
  };
  reader.readAsDataURL(file);
}

photoFileInput.addEventListener("change", (e) => showPhotoPreviewFile(e.target.files[0]));

["dragenter", "dragover"].forEach((evName) => {
  dropZone.addEventListener(evName, (e) => {
    e.preventDefault();
    dropZone.classList.add("dragover");
  });
});
["dragleave", "drop"].forEach((evName) => {
  dropZone.addEventListener(evName, () => dropZone.classList.remove("dragover"));
});
dropZone.addEventListener("drop", (e) => {
  e.preventDefault();
  if (e.dataTransfer?.files?.length) {
    photoFileInput.files = e.dataTransfer.files;
    showPhotoPreviewFile(e.dataTransfer.files[0]);
    runPhotoSearch();
  }
});

document.addEventListener("paste", (e) => {
  if (!document.getElementById("tab-photo").classList.contains("active")) return;
  const items = e.clipboardData?.items || [];
  for (const item of items) {
    if (item.type.startsWith("image/")) {
      const file = item.getAsFile();
      if (file) {
        try {
          const dt = new DataTransfer();
          dt.items.add(file);
          photoFileInput.files = dt.files;
        } catch (_) {
          photoFileInput._pasted = file;
        }
        showPhotoPreviewFile(file);
        toast("Скриншот вставлен из буфера обмена — подбираем!");
        runPhotoSearch();
      }
      break;
    }
  }
});

function lensButtonsHtml(lens) {
  if (!lens) return "";
  const note = lens.by_url ? "" : `<div class="muted">Фото загружено файлом — в открывшемся Google Lens / Яндексе перетащите его в окно поиска.</div>`;
  return `<div class="header-actions">
      <a class="btn sm" href="${esc(lens.google_lens)}" target="_blank" rel="noopener">🔍 Google Lens ↗</a>
      <a class="btn sm" href="${esc(lens.yandex)}" target="_blank" rel="noopener">🔍 Яндекс Картинки ↗</a>
    </div>${note}`;
}

function renderPhotoAnalysis(data) {
  const box = document.getElementById("photo-analysis");
  const ref = data.ref || {};
  const g = data.guess || {};
  const colors = (ref.colors || []).map((c) => `<span class="color-chip">${esc(c.name)} ${c.pct}%</span>`).join("");
  const catalog = ref.catalog_photo === 1
    ? `<div class="legit-box legit-red">🧪 <b>Студийный фон</b> (рамка ${Math.round((ref.white_border || 0) * 100)}% белого/серого) — похоже на каталожное фото Poizon/1688/Weidian</div>`
    : ref.catalog_photo === 0 ? `<div class="legit-box legit-green">🏠 Живое фото (не каталожный фон)</div>` : "";
  const warns = (data.warnings || []).map((w) => `<div class="warn">⚠️ ${esc(w)}</div>`).join("");
  const guessParts = [
    g.brand ? `<b>${esc(g.brand)}</b>${g.brand_confidence ? ` <span class="muted">(${g.brand_confidence}%)</span>` : ""}` : "",
    g.kind ? esc(g.kind) : "",
    g.color ? esc(g.color) : "",
  ].filter(Boolean).join(" · ");
  const queries = (data.queries || []).map((q) =>
    `<button type="button" class="chip" data-photo-q="${esc(q)}" title="Открыть «Скан» с этим запросом и запустить">🔎 ${esc(q)}</button>`).join("");
  box.classList.remove("hidden");
  box.innerHTML = `
    <h3 class="section-title">🧠 Что на фото</h3>
    ${catalog}
    ${colors ? `<div class="meta-row">🎨 ${colors}</div>` : ""}
    <div>${guessParts ? `Похоже на: ${guessParts}` : `<span class="muted">Бренд по базе не угадан — добавьте подсказку или пробейте фото через Lens/Яндекс.</span>`}</div>
    ${g.price_median ? `<div class="muted">Похожие лоты в базе стоят около <b>${fmtPrice(g.price_median)}</b></div>` : ""}
    ${(g.alt_brands || []).length ? `<div class="muted">Ещё варианты: ${g.alt_brands.map(esc).join(", ")}</div>` : ""}
    ${warns}
    ${queries ? `<div class="field"><label>Найти на площадках (Avito · Юла · Мешок):</label><div class="preset-bar">${queries}</div></div>` : ""}
    <div class="field"><label>Пробить по всему интернету:</label>${lensButtonsHtml(data.lens)}</div>`;
  box.querySelectorAll("[data-photo-q]").forEach((b) => b.addEventListener("click", () => scanFromPhotoQuery(b.dataset.photoQ, g)));
}

function scanFromPhotoQuery(q, g) {
  switchTab("feed");
  document.getElementById("m-query").value = q;
  if (g && g.category && ["clothing", "footwear"].includes(g.category)) document.getElementById("m-type").value = g.category;
  toast(`Сканируем площадки: «${q}»`);
  runScan("normal");
}

function photoMatchCardsHtml(matches) {
  return matches.map((m) => {
    const label = m.same_shot
      ? `<span class="status-pill status-fake" title="Тот же снимок (pHash dist ${m.distance}) — фото повторяется у разных объявлений">🪞 Тот же снимок</span>`
      : `<span class="status-pill status-authentic" title="Форма/композиция + цвет${m.distance != null ? ` · pHash dist ${m.distance}` : ""}">Сходство ${m.score ?? m.similarity}%</span>`;
    const color = m.color_match != null ? `<span class="muted">🎨 цвет ${m.color_match}%</span>` : "";
    const badge = `<div class="meta-row">${label}${color}</div>`;
    return cardHtml(m.listing).replace('<div class="body">', `<div class="body">${badge}`);
  }).join("");
}

function renderPhotoMatches(data) {
  lastPhotoData = data;
  const same = data.same_shot || 0;
  document.getElementById("photo-result").innerHTML =
    `<span class="ok">Сравнено с лотами базы: ${data.scanned} · Похожих: ${data.count}${same ? ` · 🪞 тот же снимок: ${same}` : ""}</span>`;
  renderPhotoAnalysis(data);
  const box = document.getElementById("photo-cards");
  if (!data.matches || !data.matches.length) {
    box.innerHTML = `<div class="empty">Похожих вещей среди собранных лотов нет${data.scanned ? "" : " (в базе ещё нет отпечатков фото — нажмите «🔄 Досчитать фото в базе» или запустите скан)"}.
      Попробуйте запросы справа — они ищут такую вещь прямо на площадках — или пробейте фото через Google Lens / Яндекс.</div>`;
    return;
  }
  rememberListings(data.matches.map((m) => m.listing));
  box.innerHTML = photoMatchCardsHtml(data.matches);
  bindCardActions(box);
}

function renderPhotoError(msg, imageUrl) {
  // v4.0: ошибки больше не «молчат» — показываем причину и запасной путь через Google Lens / Яндекс
  const lens = lensLinks(imageUrl || "");
  document.getElementById("photo-result").innerHTML = `
    <div class="warn">⚠️ ${esc(msg)}</div>
    ${lensButtonsHtml(lens ? { google_lens: lens.google, yandex: lens.yandex, by_url: true } : { google_lens: "https://lens.google.com/", yandex: "https://yandex.ru/images/", by_url: false })}`;
}

function refreshPhotoCards() {
  if (!lastPhotoData || !lastPhotoData.matches) return;
  lastPhotoData.matches = lastPhotoData.matches.map((m) => ({ ...m, listing: listingsById.get(String(m.listing.id)) || m.listing }));
  const box = document.getElementById("photo-cards");
  box.innerHTML = photoMatchCardsHtml(lastPhotoData.matches);
  bindCardActions(box);
}

async function runPhotoSearch() {
  const btn = document.getElementById("photo-search-btn");
  const url = document.getElementById("photo-url").value.trim();
  const file = photoFileInput.files.length ? photoFileInput.files[0] : photoFileInput._pasted;

  if (!file && !url) {
    renderPhotoError("Выберите файл, вставьте скриншот (Ctrl+V) или укажите ссылку на картинку");
    toast("Нет фото для подбора", true);
    return;
  }

  const fd = new FormData();
  if (file) fd.append("file", file);
  if (url) fd.append("image_url", url);
  fd.append("min_score", document.getElementById("photo-threshold").value);
  fd.append("hint", document.getElementById("photo-hint").value.trim());

  btn.disabled = true;
  btn.textContent = "⏳ Анализируем фото…";
  document.getElementById("photo-result").innerHTML = `<span class="muted">Отпечаток формы и цвета, проверка фона, сравнение с базой…</span>`;

  try {
    const res = await fetch("/api/photo-search", { method: "POST", body: fd });
    let data = null;
    try {
      data = await res.json();
    } catch (_) {
      data = null;
    }
    if (!res.ok) throw new Error((data && data.detail) || `Ошибка подбора по фото (HTTP ${res.status})`);
    renderPhotoMatches(data);
  } catch (e) {
    toast(e.message, true);
    renderPhotoError(e.message, url);
    document.getElementById("photo-analysis").classList.add("hidden");
  } finally {
    btn.disabled = false;
    btn.textContent = "🔍 Подобрать по фото";
  }
}

async function findSimilarForListing(id) {
  switchTab("photo");
  const l = listingsById.get(String(id)) || {};
  const prev = document.getElementById("photo-preview");
  if (l.image_url) {
    prev.src = l.image_url;
    prev.classList.remove("hidden");
  }
  document.getElementById("photo-url").value = l.image_url || "";
  document.getElementById("photo-result").innerHTML = `<span class="muted">Ищем похожие и тот же снимок для лота #${id}…</span>`;
  try {
    const data = await api("POST", `/api/listings/${id}/similar-photos?min_score=${document.getElementById("photo-threshold").value}`);
    renderPhotoMatches(data);
  } catch (err) {
    toast(err.message, true);
    renderPhotoError(err.message, l.image_url);
  }
}

document.getElementById("photo-search-btn").addEventListener("click", runPhotoSearch);

document.getElementById("photo-clear-btn").addEventListener("click", () => {
  photoFileInput.value = "";
  photoFileInput._pasted = null;
  document.getElementById("photo-url").value = "";
  document.getElementById("photo-hint").value = "";
  showPhotoPreviewFile(null);
  document.getElementById("photo-result").innerHTML = "";
  document.getElementById("photo-analysis").classList.add("hidden");
  document.getElementById("photo-cards").innerHTML = "";
  lastPhotoData = null;
});

document.getElementById("recompute-btn").addEventListener("click", async () => {
  const btn = document.getElementById("recompute-btn");
  btn.disabled = true;
  btn.textContent = "⏳ Анализируем фото…";
  try {
    const r = await api("POST", "/api/recompute-hashes");
    const d = r.dupes || {};
    toast(`Фото проанализировано: ${r.done}, без отпечатка: ${r.remaining}${d.copies ? ` · 🪞 копий чужих снимков: ${d.copies}` : ""}`);
  } catch (e) {
    toast(e.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "🔄 Досчитать фото в базе";
  }
});

// ---------- ⭐ Избранное / На выкуп ----------
async function loadCart() {
  const grid = document.getElementById("cart-grid");
  const sumBox = document.getElementById("cart-summary");
  const budgetInput = document.getElementById("cart-budget");
  const params = new URLSearchParams();
  if (budgetInput.value.trim() !== "") params.set("budget", budgetInput.value.trim());
  try {
    const r = await api("GET", `/api/cart?${params.toString()}`);
    const s = r.summary;
    if (budgetInput.value.trim() === "") budgetInput.value = s.budget;
    rememberListings(r.items);
    if (!r.items.length) {
      sumBox.innerHTML = "";
      grid.innerHTML = `<div class="empty">Пока пусто. Нажмите «☆ Выкуп» на карточке в ленте, «🔥 Весь жир» или «Проверке» — лот появится здесь, а калькулятор посчитает бюджет.</div>`;
      return;
    }
    const pct = s.budget > 0 ? Math.min(100, Math.round((s.total / s.budget) * 100)) : 100;
    const over = s.over > 0;
    sumBox.innerHTML = `
      <div class="cart-calc ${over ? "over" : ""}">
        <div class="cart-row"><span>Вещей: <b>${s.count}</b></span><span>Цены: <b>${fmtPrice(s.items_sum)}</b></span>
          <span>🚚 Доставка до ПВЗ: <b>${fmtPrice(s.delivery_sum)}</b> <span class="muted">(${fmtPrice(s.pvz_cost)} × ${s.count - (s.local_count || 0)}${s.local_count ? ` · 🏠 ${s.local_count} в моём городе — 0 ₽` : ""})</span></span>
          <span>📦 Упаковка: <b>${fmtPrice(s.packaging_sum)}</b></span></div>
        <div class="cart-total">Итого к выкупу: <b>${fmtPrice(s.total)}</b> из бюджета ${fmtPrice(s.budget)}
          ${over ? `<span class="neg"> · не хватает ${fmtPrice(s.over)}</span>` : `<span class="pos"> · остаётся ${fmtPrice(s.left)}</span>`}</div>
        <div class="progress-track"><div class="progress-fill ${over ? "over" : ""}" style="width:${pct}%"></div></div>
        <div class="cart-row"><span>📈 Ожидаемая прибыль после перепродажи: <b class="pos">+${fmtPrice(s.expected_profit)}</b></span>
          <span>💰 Вернётся с продаж: <b>${fmtPrice(s.expected_revenue)}</b></span></div>
        ${over && s.fit_ids.length ? `<div class="muted">💡 В бюджет влезает ${s.fit_ids.length} из ${s.count} (самая выгодная прибыль на рубль): ${fmtPrice(s.fit_total)}, прибыль +${fmtPrice(s.fit_profit)}. Такие лоты подсвечены.</div>` : ""}
      </div>`;
    grid.innerHTML = r.items.map((it) => {
      const fit = over && s.fit_ids.includes(it.id);
      const row = (s.rows || []).find((x) => x.id === it.id) || {};
      const badge = `<div class="meta-row"><span class="status-pill ${fit ? "status-authentic" : ""}">${fit ? "✅ Влезает в бюджет · " : ""}к выкупу ${fmtPrice(row.cost)}</span>${row.local ? `<span class="status-pill status-authentic" title="Лот в вашем городе (Настройки → Мой город): доставка до ПВЗ не считается">🏠 Самовывоз</span>` : ""}</div>`;
      return cardHtml(it).replace('<div class="body">', `<div class="body">${badge}`);
    }).join("");
    bindCardActions(grid);
  } catch (e) {
    grid.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
  }
}

document.getElementById("cart-budget").addEventListener("change", loadCart);
document.getElementById("cart-save-budget").addEventListener("click", async () => {
  const v = Number(document.getElementById("cart-budget").value) || 0;
  try {
    appSettings = await api("POST", "/api/settings", { buy_budget: v });
    toast(`Бюджет сохранён: ${fmtPrice(v)}`);
    loadCart();
  } catch (e) {
    toast(e.message, true);
  }
});

// ---------- Импорт ----------
document.getElementById("import-btn").addEventListener("click", async () => {
  const text = document.getElementById("import-text").value;
  const btn = document.getElementById("import-btn");
  btn.disabled = true;
  btn.textContent = "⏳ Загружаем…";
  try {
    const r = await api("POST", "/api/import", { text });
    document.getElementById("import-result").innerHTML =
      `<div class="ok">Импортировано объявлений: ${r.inserted}</div>` +
      (r.warnings.length ? `<div class="warn">${esc(r.warnings.join("; "))}</div>` : "");
    toast(`Импортировано: ${r.inserted}`);
    refreshCounters();
  } catch (e) {
    toast(e.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "⬇️ Загрузить, подтянуть фото и оценить";
  }
});

// ---------- Журнал сканов ----------
async function loadScanLogs() {
  const box = document.getElementById("scan-logs-box");
  try {
    const logs = await api("GET", "/api/scan/logs");
    if (!logs.length) {
      box.innerHTML = `<div class="muted" style="padding:18px 4px">Журнал пока пуст — запустите первый скан.</div>`;
      return;
    }
    const rows = logs.map((lg) => `
      <tr>
        <td class="muted">${esc(lg.created_at)}</td>
        <td>${lg.mode === "fat" ? "🔥 " : ""}<b>${esc(lg.query_label)}</b>${lg.sources ? `<div class="muted">${String(lg.sources).split(",").map((k) => (SOURCE_META[k] || {}).label || k).join(" · ")}</div>` : ""}</td>
        <td>${esc(lg.engine)}</td>
        <td>${lg.raw_found}</td>
        <td>${lg.junk_filtered}</td>
        <td><b>${lg.stored}</b> (👕 ${lg.clothing_count} / 👟 ${lg.footwear_count})${lg.fat_count ? ` · <span style="color:var(--fat)">🔥 ${lg.fat_count}</span>` : ""}${lg.hunter_stats ? `<div class="muted hk-log" title="🎯 Smart Hunter: сработавшие триггеры">🎯 ${esc(lg.hunter_stats)}</div>` : ""}</td>
        <td>${lg.blocked ? `<span style="color:var(--yellow)">Капча/Блок</span>` : `<span style="color:var(--green)">OK</span>`}</td>
      </tr>
    `).join("");
    box.innerHTML = `
      <table class="logs-table">
        <thead>
          <tr>
            <th>Время (UTC)</th>
            <th>Запрос / Фильтр</th>
            <th>Движок</th>
            <th>Найдено</th>
            <th>Отсеяно</th>
            <th>Годных</th>
            <th>Статус</th>
          </tr>
        </thead>
        <tbody>${rows}</tbody>
      </table>
    `;
  } catch (e) {
    box.innerHTML = `<div class="muted">${esc(e.message)}</div>`;
  }
}

document.getElementById("refresh-logs-btn").addEventListener("click", loadScanLogs);

// ---------- Настройки ----------
async function loadSettings() {
  try {
    const s = await api("GET", "/api/settings");
    appSettings = s;
    commissionPct = Number(s.commission_pct ?? 7.0);
    document.getElementById("set-region").value = s.region || "all";
    document.getElementById("set-pages").value = s.max_pages ?? 2;
    document.getElementById("set-dmin").value = s.delay_min ?? 1.4;
    document.getElementById("set-dmax").value = s.delay_max ?? 3.2;
    document.getElementById("set-commission").value = commissionPct;
    document.getElementById("set-interval").value = s.scan_interval_min ?? 15;
    document.getElementById("set-engine").value = s.engine_mode || "auto";
    document.getElementById("set-strict").checked = s.strict_junk_filter !== false;
    document.getElementById("set-cyrillic").checked = !!s.expand_cyrillic_brands;
    document.getElementById("m-cyrillic").checked = !!s.expand_cyrillic_brands;
    if (s.region && document.querySelector(`#m-region option[value="${CSS.escape(s.region)}"]`)) {
      document.getElementById("m-region").value = s.region;
    }
    document.getElementById("set-autoscan").checked = !!s.auto_scan;
    document.getElementById("set-proxies").value = (s.proxies || []).join("\n");
    // v4.0
    document.getElementById("set-deep").checked = s.deep_fetch !== false;
    document.getElementById("set-deep-limit").value = s.deep_fetch_limit ?? 8;
    document.getElementById("set-fast-browser").checked = s.browser_block_media !== false;
    document.getElementById("set-sniper").checked = !!s.sniper_enabled;
    document.getElementById("set-sniper-interval").value = s.sniper_interval_sec ?? 45;
    document.getElementById("set-sniper-night").checked = s.sniper_night_mode !== false;
    loadGuestStatus();
    document.getElementById("set-sniper-max").value = s.sniper_max_price ?? 1500;
    document.getElementById("set-sniper-queries").value = s.sniper_queries || "";
    document.getElementById("set-sniper-delivery").checked = s.sniper_only_delivery !== false;
    document.getElementById("set-tg").checked = !!s.tg_enabled;
    document.getElementById("set-tg-token").value = s.tg_token || "";
    document.getElementById("set-tg-chat").value = s.tg_chat_id || "";
    document.getElementById("set-tg-profit").value = s.tg_min_profit ?? 2000;
    document.getElementById("set-tg-green").checked = s.tg_only_green !== false;
    document.getElementById("set-budget").value = s.buy_budget ?? 5000;
    document.getElementById("set-my-city").value = s.my_city || "";
    fillSizeSelects();
    loadBanList();
    const enabled = s.sources_enabled || ALL_SOURCES;
    ALL_SOURCES.forEach((k) => {
      document.getElementById(`set-src-${k}`).checked = enabled.includes(k);
      document.getElementById(`set-ship-${k}`).value = s[`ship_cost_${k}`] ?? 0;
      // v3.6: площадки в Настройках — только выбор ПО УМОЛЧАНИЮ. Галочки над формой больше не блокируются
      // и не снимаются (раньше несовпадение снимало все галочки, и скан не запускался).
      const pill = document.querySelector(`#source-pills input[data-src="${k}"]`);
      if (pill) {
        pill.disabled = false;
        pill.closest(".src-pill").title = enabled.includes(k) ? "" : "Выключена по умолчанию в Настройках, но можно отметить для этого скана";
      }
    });
    if (!localStorage.getItem("auto_avito_sources")) {
      document.querySelectorAll('#source-pills input[data-src]').forEach((cb) => { cb.checked = enabled.includes(cb.dataset.src); });
    }
    ensureSourcesSelected();
    document.getElementById("set-fat-profit").value = s.fat_min_profit ?? 4000;
    document.getElementById("set-fat-roi").value = s.fat_min_roi ?? 40;
    document.getElementById("set-hide-fake").checked = !!s.hide_high_fake;
    document.getElementById("set-pvz-cost").value = s.pvz_cost ?? 180;
    document.getElementById("set-packaging-cost").value = s.packaging_cost ?? 30;
    document.getElementById("set-season").checked = s.season_enabled !== false;
    document.getElementById("set-photo-check").checked = s.photo_check_scan !== false;
    document.getElementById("set-ai-enabled").checked = s.replica_ai_enabled !== false;
    document.getElementById("set-ai-drop").checked = s.replica_ai_drop !== false;
    document.getElementById("set-hide-resellers").checked = s.hide_resellers !== false;
    document.getElementById("set-price-cap").checked = s.smart_price_cap !== false;
    document.getElementById("set-default-min").value = s.default_min_price ?? 300;
    document.getElementById("set-folk").checked = s.folk_queries === true;
    document.getElementById("set-ai-strictness").value = s.replica_ai_strictness || "max";
    // v4.3: профиль скорости и 👁️ зрение
    document.getElementById("set-speed-profile").value = s.speed_profile || "balanced";
    document.getElementById("set-parallel").value = s.parallel_per_site ?? 2;
    document.getElementById("set-photo-limit").value = s.photo_check_limit ?? 24;
    document.getElementById("set-extra-pages").value = s.extra_pages ?? 14;
    document.getElementById("set-vision-local").checked = s.vision_local !== false;
    document.getElementById("set-vai-enabled").checked = !!s.vision_ai_enabled;
    document.getElementById("set-vai-provider").value = s.vision_ai_provider || "builtin";
    document.getElementById("set-vai-url").value = s.vision_ai_base_url || "";
    document.getElementById("set-vai-model").value = s.vision_ai_model || "";
    document.getElementById("set-vai-key").value = s.vision_ai_key || "";
    syncProviderFields();
    document.getElementById("set-vai-auto").value = s.vision_ai_auto ?? 5;
    document.getElementById("set-vai-photos").value = s.vision_ai_photos ?? 6;
    document.getElementById("set-vai-second").checked = s.vision_ai_second_pass !== false;
    document.getElementById("set-vai-hide").checked = s.vision_ai_hide !== false;
    document.getElementById("set-cred").checked = s.cred_enabled !== false;
    // v5.3
    document.getElementById("set-drop-tg").checked = s.price_drop_tg !== false;
    document.getElementById("set-drop-pct").value = s.price_drop_pct ?? 10;
    document.getElementById("set-drop-hours").value = s.price_drop_top_hours ?? 24;
    document.getElementById("set-sniper-peak").checked = s.sniper_peak_mode !== false;
    document.getElementById("set-blind").checked = !!s.blind_hunt_enabled;
    document.getElementById("set-blind-queries").value = s.blind_queries || "";
    document.getElementById("set-blind-max").value = s.blind_max_price ?? 6000;
    document.getElementById("set-blind-limit").value = s.blind_vision_limit ?? 8;
    document.getElementById("set-blind-interval").value = s.blind_interval_min ?? 30;
    document.getElementById("set-hunt-web").checked = s.hunt_ai_web !== false;
    document.getElementById("set-blind-youla").checked = s.blind_youla !== false;
    document.getElementById("set-blind-double").checked = s.blind_double_check !== false;
    document.getElementById("set-search-mode").value = SEARCH_MODES[s.search_mode] ? s.search_mode : "v5";
    setSearchMode(s.search_mode, false);
    setHuntDuration(s.hunt_duration, false);
    document.getElementById("set-min-photos").value = s.min_photos ?? 2;
    document.getElementById("set-cred-min").value = s.cred_min_score ?? 45;
    fillHunterForm(s);
    fatSettings = { fat_min_profit: s.fat_min_profit ?? 4000, fat_min_roi: s.fat_min_roi ?? 40 };
    if (s.hide_high_fake && !hideFakesFeed) {
      hideFakesFeed = true;
      document.getElementById("toggle-nofake-feed").classList.add("active");
    }
  } catch (e) {
    toast(e.message, true);
  }
}

// ---------- v4.3: профиль скорости и ИИ-зрение ----------
let settingsPresets = null;
const SPEED_FIELDS = {
  delay_min: "set-dmin", delay_max: "set-dmax", parallel_per_site: "set-parallel", max_pages: "set-pages",
  deep_fetch_limit: "set-deep-limit", sniper_interval_sec: "set-sniper-interval", photo_check_limit: "set-photo-limit",
  extra_pages: "set-extra-pages",
};
async function loadPresets() {
  if (settingsPresets) return settingsPresets;
  try {
    settingsPresets = await api("GET", "/api/settings/presets");
  } catch (_) {
    settingsPresets = { speed: {}, vision: {} };
  }
  return settingsPresets;
}
document.getElementById("set-speed-profile").addEventListener("change", async (e) => {
  const p = (await loadPresets()).speed[e.target.value];
  if (!p) return;
  for (const [k, id] of Object.entries(SPEED_FIELDS)) {
    const el = document.getElementById(id);
    if (el && p[k] !== undefined) el.value = p[k];
  }
});
for (const id of Object.values(SPEED_FIELDS)) {
  const el = document.getElementById(id);
  if (el) el.addEventListener("input", () => { document.getElementById("set-speed-profile").value = "custom"; });
}
document.getElementById("set-vai-provider").addEventListener("change", async (e) => {
  syncProviderFields();
  const p = (await loadPresets()).vision[e.target.value];
  if (!p || e.target.value === "custom") return;
  document.getElementById("set-vai-url").value = p.base_url || "";
  document.getElementById("set-vai-model").value = p.model || "";
});
function visionFormValues() {
  return {
    vision_ai_enabled: document.getElementById("set-vai-enabled").checked,
    vision_ai_provider: document.getElementById("set-vai-provider").value || "builtin",
    vision_ai_base_url: document.getElementById("set-vai-url").value.trim(),
    vision_ai_model: document.getElementById("set-vai-model").value.trim(),
    vision_ai_key: document.getElementById("set-vai-key").value.trim(),
  };
}
document.getElementById("vai-test-btn").addEventListener("click", async () => {
  const out = document.getElementById("vai-test-result");
  out.textContent = "⏳ Отправляю тестовую картинку…";
  try {
    const r = await api("POST", "/api/vision-ai/test", visionFormValues());
    out.textContent = r.ok ? `✅ Модель ${r.model || ""} ответила за ${r.sec} с` : `❌ ${r.error || "нет ответа"}`;
  } catch (e) {
    out.textContent = `❌ ${e.message}`;
  }
});

// ---------- v5.5 📥 Модель для 👁 Слепой охоты и ИИ-зрения: скачать прямо из программы ----------
const ollamaUI = { status: null, timer: null, inFlight: false, lastPhase: "" };
function fmtGB(bytes) {
  return (bytes / 1e9).toFixed(bytes >= 1e10 ? 0 : 1) + " ГБ";
}
function fmtEta(sec) {
  if (sec == null) return "";
  if (sec < 60) return `${sec} с`;
  if (sec < 3600) return `${Math.round(sec / 60)} мин`;
  return `${Math.floor(sec / 3600)} ч ${Math.round((sec % 3600) / 60)} мин`;
}
function ollamaChosenModel() {
  const custom = document.getElementById("ollama-model-custom").value.trim().toLowerCase();
  return custom || document.getElementById("ollama-model").value || "auto-hunter";
}
function ollamaInstalled(st, model) {
  const norm = (x) => (String(x || "").toLowerCase().includes(":") ? String(x).toLowerCase() : String(x || "").toLowerCase() + ":latest");
  return (st.models || []).some((m) => norm(m.name) === norm(model));
}
function fillOllamaModels(st) {
  const sel = document.getElementById("ollama-model");
  const prev = sel.value;
  const opts = (st.catalog || []).map((m) => {
    const mark = m.installed ? "✅ " : m.fits ? "" : "⚠️ ";
    const rec = m.id === st.recommended ? " ★ рекомендуем для этого ПК" : "";
    return `<option value="${esc(m.id)}">${mark}${esc(m.label)} · ~${m.size_gb} ГБ${rec}</option>`;
  });
  // уже скачанные модели не из каталога — тоже в список (например, своя vision-модель)
  const known = new Set((st.catalog || []).map((m) => m.id));
  for (const m of st.models || []) {
    if (!known.has(m.name)) opts.push(`<option value="${esc(m.name)}">✅ ${esc(m.name)} · ${m.size_gb} ГБ (уже скачана)</option>`);
  }
  const html = opts.join("");
  if (sel.dataset.html !== html) {
    sel.innerHTML = html;
    sel.dataset.html = html;
  }
  const want = prev || (st.current_model && ollamaInstalled(st, st.current_model) ? st.current_model : st.recommended);
  if ([...sel.options].some((o) => o.value === want)) sel.value = want;
  else if ([...sel.options].some((o) => o.value === st.recommended)) sel.value = st.recommended;
  updateOllamaNote();
}
function updateOllamaNote() {
  const st = ollamaUI.status;
  const note = document.getElementById("ollama-model-note");
  if (!st) return;
  const model = ollamaChosenModel();
  const m = (st.catalog || []).find((x) => x.id === model);
  let txt = m ? `${m.note}. Размер ~${m.size_gb} ГБ, памяти нужно от ${m.ram_gb} ГБ.` : "Своя модель: она должна понимать картинки (vision), иначе ИИ-зрение не заработает.";
  if (st.ram_gb) txt += ` У этого ПК ${st.ram_gb} ГБ ОЗУ.`;
  if (m && !m.fits) txt += " ⚠️ Может не хватить памяти — лучше взять модель полегче.";
  note.textContent = txt;
  renderOllamaButtons();
}
function renderOllamaButtons() {
  const st = ollamaUI.status;
  if (!st) return;
  const job = st.job || {};
  const busy = ["installer", "installing", "starting", "pulling"].includes(job.phase);
  const model = ollamaChosenModel();
  const have = st.running && ollamaInstalled(st, model);
  const show = (id, on) => document.getElementById(id).classList.toggle("hidden", !on);
  const pull = document.getElementById("ollama-pull-btn");
  pull.textContent = have ? "🔁 Докачать / обновить" : "📥 Скачать модель";
  show("ollama-pull-btn", !busy && (st.installed || !st.can_auto_install));
  pull.disabled = !st.installed;
  pull.title = st.installed ? "" : "Сначала установите Ollama";
  show("ollama-install-btn", !busy && !st.installed && st.can_auto_install);
  show("ollama-start-btn", !busy && st.installed && !st.running);
  const isCurrent = st.provider === "ollama" && st.vision_enabled && String(st.current_model).toLowerCase() === model;
  show("ollama-use-btn", !busy && have && !isCurrent);
  show("ollama-cancel-btn", busy);
}
function renderOllamaStatus(st) {
  ollamaUI.status = st;
  const box = document.getElementById("ollama-status");
  const parts = [];
  if (st.running) parts.push(`<span class="ok">● Ollama ${esc(st.version)} работает</span>`);
  else if (st.installed) parts.push(`<span class="warn">● Ollama установлена, но не запущена</span> — нажмите «▶ Запустить Ollama»`);
  else if (st.can_auto_install) parts.push(`<span class="bad">● Ollama не установлена</span> — кнопка ниже скачает её (~1–2 ГБ) с ollama.com и установит без лишних окон`);
  else parts.push(`<span class="bad">● Ollama не найдена</span> — установите с ollama.com/download и нажмите 🔄`);
  if (st.running) {
    const vis = (st.catalog || []).filter((m) => m.installed).map((m) => m.id);
    parts.push(vis.length ? `скачаны: ${vis.map(esc).join(", ")}` : "vision-моделей пока нет");
  }
  if (st.ready) parts.push(`<span class="ok">✅ ИИ-зрение и 👁 Слепая охота готовы: ${esc(st.current_model)}</span>`);
  const hu = st.hunter || {};
  if (st.running && hu.installed && !hu.up_to_date) parts.push(`<span class="warn">🎯 У «Авто-Охотника» новые знания — нажмите «🔁 Докачать / обновить» (без скачивания, пара секунд)</span>`);
  else if (st.running && !hu.installed) parts.push(`🎯 Свой ИИ «Авто-Охотник» ещё не собран — выберите его в списке и нажмите «📥 Скачать модель» (~1,9 ГБ)`);
  else if (st.provider === "builtin" && st.vision_enabled) parts.push("сейчас ИИ-зрение работает на встроенном ИИ — Ollama не нужна");
  else if (st.provider && st.provider !== "ollama" && st.vision_enabled) parts.push(`сейчас ИИ-зрение работает через облако (${esc(st.provider)})`);
  box.innerHTML = parts.join(" · ");
  fillOllamaModels(st);

  renderBlindLine();

  // прогресс
  const job = st.job || {};
  const prog = document.getElementById("ollama-progress");
  const busy = ["installer", "installing", "starting", "pulling"].includes(job.phase);
  prog.classList.toggle("hidden", !busy);
  if (busy) {
    const what = job.phase === "installer" ? "Установщик Ollama" : job.phase === "installing" ? "Установка Ollama" : job.model || "Модель";
    document.getElementById("ollama-progress-label").textContent = `${what}: ${job.status || "…"}`;
    document.getElementById("ollama-progress-pct").textContent = job.total ? `${job.pct}%` : "";
    document.getElementById("ollama-progress-fill").style.width = `${job.total ? job.pct : job.phase === "installing" ? 100 : 3}%`;
    const sub = [];
    if (job.total) sub.push(`${fmtGB(job.completed)} из ${fmtGB(job.total)}`);
    if (job.speed_bps > 0) sub.push(`${(job.speed_bps / 1e6).toFixed(1)} МБ/с`);
    if (job.eta_sec != null) sub.push(`осталось ~${fmtEta(job.eta_sec)}`);
    sub.push("можно закрыть настройки — скачивание идёт в фоне");
    document.getElementById("ollama-progress-sub").textContent = sub.join(" · ");
  }
  // завершение задачи → тост и обновление формы ИИ-зрения (иначе «Сохранить» затёр бы включённую модель)
  if (ollamaUI.lastPhase && ["installer", "installing", "starting", "pulling"].includes(ollamaUI.lastPhase) && !busy) {
    if (job.phase === "done") {
      toast(`✅ ${job.message || "Готово"}`);
      if (job.applied) syncVisionForm(st);
    } else if (job.phase === "error") toast(`❌ ${job.error}`, true);
    else if (job.phase === "cancelled") toast("Скачивание остановлено — потом продолжится с того же места");
  }
  ollamaUI.lastPhase = job.phase || "";
  renderOllamaButtons();
  if (busy) scheduleOllamaPoll(1500);
}
function syncVisionForm(st) {
  document.getElementById("set-vai-enabled").checked = true;
  document.getElementById("set-vai-provider").value = "ollama";
  document.getElementById("set-vai-url").value = st.root || "http://localhost:11434";
  document.getElementById("set-vai-model").value = st.current_model || ollamaChosenModel();
  document.getElementById("vai-test-result").textContent = "";
  syncProviderFields();
}
function scheduleOllamaPoll(ms) {
  clearTimeout(ollamaUI.timer);
  ollamaUI.timer = setTimeout(() => refreshOllama(), ms);
}
async function refreshOllama() {
  if (ollamaUI.inFlight) return;
  ollamaUI.inFlight = true;
  try {
    renderOllamaStatus(await api("GET", "/api/vision-ai/ollama"));
  } catch (e) {
    document.getElementById("ollama-status").textContent = `Не удалось проверить Ollama: ${e.message}`;
  } finally {
    ollamaUI.inFlight = false;
  }
}
async function ollamaAction(path, body) {
  try {
    await api("POST", path, body);
    ollamaUI.lastPhase = "starting";
    scheduleOllamaPoll(400);
  } catch (e) {
    toast(e.message, true);
  }
}
function ollamaApplyConfirmed() {
  const st = ollamaUI.status || {};
  if (st.provider && st.provider !== "ollama" && st.vision_enabled) {
    return confirm(`Сейчас ИИ-зрение работает через «${st.provider}». После скачивания переключить его на бесплатную локальную модель Ollama?`);
  }
  return true;
}
document.getElementById("ollama-model").addEventListener("change", () => {
  document.getElementById("ollama-model-custom").value = "";
  updateOllamaNote();
});
document.getElementById("ollama-model-custom").addEventListener("input", updateOllamaNote);
document.getElementById("ollama-refresh-btn").addEventListener("click", refreshOllama);
document.getElementById("ollama-pull-btn").addEventListener("click", () =>
  ollamaAction("/api/vision-ai/ollama/pull", { model: ollamaChosenModel(), apply: ollamaApplyConfirmed() })
);
document.getElementById("ollama-install-btn").addEventListener("click", () =>
  ollamaAction("/api/vision-ai/ollama/install", { model: ollamaChosenModel(), apply: ollamaApplyConfirmed() })
);
document.getElementById("ollama-start-btn").addEventListener("click", () => ollamaAction("/api/vision-ai/ollama/start"));
document.getElementById("ollama-cancel-btn").addEventListener("click", () => ollamaAction("/api/vision-ai/ollama/cancel"));
document.getElementById("ollama-use-btn").addEventListener("click", async () => {
  try {
    const r = await api("POST", "/api/vision-ai/ollama/use", { model: ollamaChosenModel() });
    toast(`✅ ИИ-зрение включено: Ollama · ${r.model}`);
    await refreshOllama();
    refreshLocalAI();
    syncVisionForm(ollamaUI.status || {});
    document.getElementById("set-vai-model").value = r.model;
  } catch (e) {
    toast(e.message, true);
  }
});
// ---------- v5.8 🧠 Встроенный ИИ: без Ollama — движок llama.cpp и модель скачиваются в data\ai ----------
const localUI = { status: null, timer: null, inFlight: false, lastPhase: "" };
const LOCAL_BUSY = ["downloading", "extracting", "starting"];
function renderLocalAI(st) {
  localUI.status = st;
  const job = st.job || {};
  const busy = LOCAL_BUSY.includes(job.phase);
  const box = document.getElementById("local-ai-status");
  const parts = [];
  if (!st.supported) parts.push(`<span class="bad">● Для этого ПК (${esc(st.os)}) нет готовой сборки</span> — используйте Ollama или облако`);
  else if (st.installed) {
    const ml = st.model_label ? ` (${esc(st.model_label)})` : "";
    parts.push(st.running ? `<span class="ok">● Встроенный ИИ работает${ml}</span>` : `<span class="ok">● Встроенный ИИ скачан${ml}</span> — запустится сам при первой проверке`);
    if (st.ready) parts.push(`<span class="ok">✅ ИИ-зрение и 👁 Слепая охота работают на нём</span>`);
    else if (st.provider !== "builtin") parts.push(`сейчас выбран другой ИИ (${esc(st.provider || "—")}) — нажмите «✅ Включить встроенный ИИ»`);
    else if (!st.vision_enabled) parts.push(`ИИ-зрение выключено — нажмите «✅ Включить встроенный ИИ»`);
    if (st.download_left > 0) parts.push(`для выбранного ускорения докачается ещё ${fmtGB(st.download_left)}`);
  } else {
    const got = (st.files || []).reduce((a, f) => a + (f.installed ? f.size : f.partial || 0), 0);
    parts.push(`<span class="warn">● Ещё не скачан</span> — нужно ${fmtGB(st.download_left || st.size_total)}${got ? ` (часть уже есть: ${fmtGB(got)})` : ""}`);
    if (st.ram_gb && st.ram_gb < 6) parts.push(`<span class="warn">на ПК ${st.ram_gb} ГБ ОЗУ — будет медленно, закройте лишние программы</span>`);
  }
  box.innerHTML = parts.join(" · ");
  const sel = document.getElementById("local-ai-backend");
  document.getElementById("local-ai-backend-row").classList.toggle("hidden", !st.gpu_option);
  if (document.activeElement !== sel) sel.value = st.backend || "cpu";
  // v5.9 🧠 выбор модели: 2B (быстрая) / 4B (умнее)
  const msel = document.getElementById("local-ai-model");
  if (document.activeElement !== msel && !localUI.modelTouched) msel.value = st.model_size || "2b";
  const want = (st.model_sizes || []).find((m) => m.id === msel.value) || {};
  const switching = msel.value !== (st.model_size || "2b");
  const mnote = document.getElementById("local-ai-model-note");
  mnote.textContent = want.note ? `${want.note}${want.installed ? " · уже скачана" : ""}` : mnote.textContent;
  if (want.ram_gb && st.ram_gb && st.ram_gb < want.ram_gb) mnote.textContent += ` · на ПК ${st.ram_gb} ГБ ОЗУ — может не хватить`;
  const show = (id, on) => document.getElementById(id).classList.toggle("hidden", !on);
  const inst = document.getElementById("local-ai-install-btn");
  show("local-ai-install-btn", st.supported && !busy && (!st.installed || st.download_left > 0 || sel.value !== st.backend || switching));
  if (switching) inst.textContent = want.installed && !want.download_left ? `🔁 Переключить на ${want.short || msel.value}` : `📥 Скачать ${want.short || msel.value} (~${fmtGB(want.download_left || want.size)})`;
  else inst.textContent = st.installed ? "📥 Докачать / сменить ускорение" : `📥 Скачать встроенный ИИ (~${fmtGB(st.download_left || st.size_total)})`;
  show("local-ai-use-btn", !busy && st.installed && !st.ready);
  show("local-ai-start-btn", !busy && st.installed && !st.running);
  show("local-ai-stop-btn", !busy && st.running);
  show("local-ai-cancel-btn", busy && job.phase !== "starting");
  show("local-ai-remove-btn", !busy && (st.installed || st.models_installed || st.runtime_installed));
  const prog = document.getElementById("local-ai-progress");
  prog.classList.toggle("hidden", !busy);
  if (busy) {
    document.getElementById("local-ai-progress-label").textContent = job.status || "…";
    const pct = job.phase === "downloading" ? job.pct : 100;
    document.getElementById("local-ai-progress-pct").textContent = job.phase === "downloading" && job.total ? `${job.pct}%` : "";
    document.getElementById("local-ai-progress-fill").style.width = `${job.total || job.phase !== "downloading" ? pct : 3}%`;
    const sub = [];
    if (job.phase === "downloading" && job.total) sub.push(`${fmtGB(job.completed)} из ${fmtGB(job.total)}`);
    if (job.speed_bps > 0) sub.push(`${(job.speed_bps / 1e6).toFixed(1)} МБ/с`);
    if (job.eta_sec != null) sub.push(`осталось ~${fmtEta(job.eta_sec)}`);
    sub.push("можно закрыть настройки — всё идёт в фоне");
    document.getElementById("local-ai-progress-sub").textContent = sub.join(" · ");
  }
  if (localUI.lastPhase && LOCAL_BUSY.includes(localUI.lastPhase) && !busy) {
    if (job.phase === "done") {
      toast(`✅ ${job.message || "Готово"}`);
      if (job.applied) syncLocalVisionForm();
    } else if (job.phase === "error") toast(`❌ ${job.error}`, true);
    else if (job.phase === "cancelled") toast("Скачивание остановлено — потом продолжится с того же места");
  }
  localUI.lastPhase = job.phase || "";
  renderBlindLine();
  if (busy) scheduleLocalPoll(1500);
}
function syncLocalVisionForm() {
  document.getElementById("set-vai-enabled").checked = true;
  document.getElementById("set-vai-provider").value = "builtin";
  document.getElementById("set-vai-url").value = "http://127.0.0.1:9931";
  document.getElementById("set-vai-model").value = "auto-hunter";
  document.getElementById("set-vai-key").value = "";
  document.getElementById("vai-test-result").textContent = "";
  syncProviderFields();
}
function scheduleLocalPoll(ms) {
  clearTimeout(localUI.timer);
  localUI.timer = setTimeout(() => refreshLocalAI(), ms);
}
async function refreshLocalAI() {
  if (localUI.inFlight) return;
  localUI.inFlight = true;
  try {
    renderLocalAI(await api("GET", "/api/vision-ai/local"));
  } catch (e) {
    document.getElementById("local-ai-status").textContent = `Не удалось проверить встроенный ИИ: ${e.message}`;
  } finally {
    localUI.inFlight = false;
  }
}
async function localAction(path, body) {
  try {
    const r = await api("POST", path, body);
    localUI.lastPhase = "starting";
    scheduleLocalPoll(400);
    return r;
  } catch (e) {
    toast(e.message, true);
    return null;
  }
}
// «Слепая охота»: готова, если работает любой ИИ — встроенный, Ollama или облако
function renderBlindLine() {
  const line = document.getElementById("blind-model-line");
  const lst = document.getElementById("blind-model-status");
  const btn = document.getElementById("blind-model-btn");
  const loc = localUI.status || {};
  const oll = ollamaUI.status || {};
  const provider = loc.provider || oll.provider || "";
  const enabled = loc.vision_enabled ?? oll.vision_enabled;
  let ready = false;
  let text = "👁 ИИ для слепой охоты: ❌ ещё не скачан — нажмите «📥 Скачать встроенный ИИ» (без Ollama)";
  if (provider === "builtin" && enabled && loc.installed) { ready = true; text = "👁 ИИ для слепой охоты: ✅ встроенный «Авто-Охотник» (без Ollama)"; }
  else if (provider === "ollama" && oll.ready) { ready = true; text = `👁 ИИ для слепой охоты: ✅ Ollama · ${oll.current_model}`; }
  else if (provider === "ollama" && enabled && oll.status !== undefined && !oll.running) text = "👁 ИИ для слепой охоты: ⚠️ выбрана Ollama, но она не запущена — или переключитесь на встроенный ИИ";
  else if (provider && !["builtin", "ollama"].includes(provider) && enabled) { ready = true; text = `👁 ИИ для слепой охоты: ✅ облако (${provider})`; }
  else if (loc.installed && !enabled) text = "👁 ИИ для слепой охоты: ⚠️ встроенный ИИ скачан, но ИИ-зрение выключено — нажмите «✅ Включить встроенный ИИ»";
  line.classList.toggle("ready", ready);
  lst.textContent = text;
  btn.textContent = ready ? "⚙️ Настроить ИИ" : loc.installed ? "✅ Включить ИИ" : "📥 Скачать встроенный ИИ";
}
function syncProviderFields() {
  const builtin = document.getElementById("set-vai-provider").value === "builtin";
  for (const id of ["set-vai-url", "set-vai-model", "set-vai-key"]) {
    const el = document.getElementById(id);
    el.readOnly = builtin;
    el.classList.toggle("readonly", builtin);
  }
}
document.getElementById("local-ai-refresh-btn").addEventListener("click", refreshLocalAI);
document.getElementById("local-ai-backend").addEventListener("change", () => localUI.status && renderLocalAI(localUI.status));
document.getElementById("local-ai-install-btn").addEventListener("click", () => {
  const st = localUI.status || {};
  let apply = true;
  if (st.provider && st.provider !== "builtin" && st.vision_enabled) {
    apply = confirm(`Сейчас ИИ-зрение работает через «${st.provider}». После скачивания переключить его на встроенный ИИ (бесплатно, без Ollama)?`);
  }
  localUI.modelTouched = false;
  localAction("/api/vision-ai/local/install", {
    apply,
    backend: document.getElementById("local-ai-backend").value || "cpu",
    model: document.getElementById("local-ai-model").value || "2b",
  });
});
document.getElementById("local-ai-model").addEventListener("change", () => {
  localUI.modelTouched = true;
  if (localUI.status) renderLocalAI(localUI.status);
});
document.getElementById("local-ai-start-btn").addEventListener("click", () => localAction("/api/vision-ai/local/start"));
document.getElementById("local-ai-cancel-btn").addEventListener("click", () => localAction("/api/vision-ai/local/cancel"));
document.getElementById("local-ai-stop-btn").addEventListener("click", async () => {
  try {
    await api("POST", "/api/vision-ai/local/stop");
    toast("Встроенный ИИ выгружен из памяти — при следующей проверке запустится сам");
  } catch (e) {
    toast(e.message, true);
  }
  refreshLocalAI();
});
document.getElementById("local-ai-use-btn").addEventListener("click", async () => {
  try {
    await api("POST", "/api/vision-ai/local/use");
    toast("✅ ИИ-зрение включено: встроенный «Авто-Охотник» (без Ollama)");
    syncLocalVisionForm();
  } catch (e) {
    toast(e.message, true);
  }
  refreshLocalAI();
  refreshOllama();
});
document.getElementById("local-ai-remove-btn").addEventListener("click", async () => {
  if (!confirm("Удалить скачанный встроенный ИИ (~1,6 ГБ)? Потом его можно скачать заново той же кнопкой.")) return;
  try {
    const r = await api("POST", "/api/vision-ai/local/remove");
    toast(`🗑 Удалено, освобождено ${fmtGB(r.freed || 0)}`);
  } catch (e) {
    toast(e.message, true);
  }
  refreshLocalAI();
});

document.getElementById("blind-model-btn").addEventListener("click", () => {
  const useOllama = (ollamaUI.status || {}).provider === "ollama" && !(localUI.status || {}).installed;
  if (useOllama) document.getElementById("ollama-details").open = true;
  const card = document.getElementById(useOllama ? "ollama-card" : "local-ai-card");
  card.scrollIntoView({ behavior: "smooth", block: "center" });
  card.classList.remove("flash");
  void card.offsetWidth;
  card.classList.add("flash");
});

// Пустое поле -> значение по умолчанию, но «0» — это осознанный ноль (а не «по умолчанию»)
function numOr(raw, def) {
  const v = String(raw ?? "").trim();
  if (v === "") return def;
  const n = Number(v);
  return Number.isFinite(n) && n >= 0 ? n : def;
}

document.getElementById("save-settings").addEventListener("click", async () => {
  const commRaw = document.getElementById("set-commission").value.trim();
  const payload = {
    region: document.getElementById("set-region").value.trim() || "all",
    max_pages: Number(document.getElementById("set-pages").value) || 2,
    delay_min: Number(document.getElementById("set-dmin").value) || 1.4,
    delay_max: Number(document.getElementById("set-dmax").value) || 3.2,
    commission_pct: commRaw === "" ? 7.0 : Math.max(0, Number(commRaw)),
    scan_interval_min: Number(document.getElementById("set-interval").value) || 15,
    engine_mode: document.getElementById("set-engine").value,
    strict_junk_filter: document.getElementById("set-strict").checked,
    expand_cyrillic_brands: document.getElementById("set-cyrillic").checked,
    auto_scan: document.getElementById("set-autoscan").checked,
    proxies: document.getElementById("set-proxies").value.split("\n").map((x) => x.trim()).filter(Boolean),
    // v4.0
    folk_queries: document.getElementById("set-folk").checked,
    deep_fetch: document.getElementById("set-deep").checked,
    deep_fetch_limit: numOr(document.getElementById("set-deep-limit").value, 8),
    browser_block_media: document.getElementById("set-fast-browser").checked,
    sniper_enabled: document.getElementById("set-sniper").checked,
    sniper_interval_sec: numOr(document.getElementById("set-sniper-interval").value, 45),
    sniper_night_mode: document.getElementById("set-sniper-night").checked,
    sniper_max_price: numOr(document.getElementById("set-sniper-max").value, 1500),
    sniper_queries: document.getElementById("set-sniper-queries").value.trim(),
    sniper_only_delivery: document.getElementById("set-sniper-delivery").checked,
    tg_enabled: document.getElementById("set-tg").checked,
    tg_token: document.getElementById("set-tg-token").value.trim(),
    tg_chat_id: document.getElementById("set-tg-chat").value.trim(),
    tg_min_profit: numOr(document.getElementById("set-tg-profit").value, 2000),
    tg_only_green: document.getElementById("set-tg-green").checked,
    my_size: document.getElementById("set-my-size").value,
    my_shoe_size: document.getElementById("set-my-shoe").value,
    buy_budget: numOr(document.getElementById("set-budget").value, 5000),
    my_city: document.getElementById("set-my-city").value.trim(),
    sources_enabled: ALL_SOURCES.filter((k) => document.getElementById(`set-src-${k}`).checked),
    ship_cost_avito: numOr(document.getElementById("set-ship-avito").value, 0),
    ship_cost_youla: numOr(document.getElementById("set-ship-youla").value, 0),
    ship_cost_meshok: numOr(document.getElementById("set-ship-meshok").value, 0),
    fat_min_profit: Number(document.getElementById("set-fat-profit").value) || 4000,
    fat_min_roi: Number(document.getElementById("set-fat-roi").value) || 40,
    hide_high_fake: document.getElementById("set-hide-fake").checked,
    pvz_cost: numOr(document.getElementById("set-pvz-cost").value, 180),
    packaging_cost: numOr(document.getElementById("set-packaging-cost").value, 30),
    season_enabled: document.getElementById("set-season").checked,
    photo_check_scan: document.getElementById("set-photo-check").checked,
    replica_ai_enabled: document.getElementById("set-ai-enabled").checked,
    replica_ai_drop: document.getElementById("set-ai-drop").checked,
    hide_resellers: document.getElementById("set-hide-resellers").checked,
    smart_price_cap: document.getElementById("set-price-cap").checked,
    default_min_price: numOr(document.getElementById("set-default-min").value, 300),
    replica_ai_strictness: document.getElementById("set-ai-strictness").value || "max",
    // v4.3
    speed_profile: document.getElementById("set-speed-profile").value || "balanced",
    parallel_per_site: numOr(document.getElementById("set-parallel").value, 2),
    photo_check_limit: numOr(document.getElementById("set-photo-limit").value, 24),
    extra_pages: numOr(document.getElementById("set-extra-pages").value, 14),
    vision_local: document.getElementById("set-vision-local").checked,
    ...visionFormValues(),
    ...hunterFormValues(),
    vision_ai_auto: numOr(document.getElementById("set-vai-auto").value, 5),
    vision_ai_photos: numOr(document.getElementById("set-vai-photos").value, 6),
    vision_ai_second_pass: document.getElementById("set-vai-second").checked,
    vision_ai_hide: document.getElementById("set-vai-hide").checked,
    cred_enabled: document.getElementById("set-cred").checked,
    min_photos: numOr(document.getElementById("set-min-photos").value, 2),
    cred_min_score: numOr(document.getElementById("set-cred-min").value, 45),
    // v5.3
    price_drop_tg: document.getElementById("set-drop-tg").checked,
    price_drop_pct: numOr(document.getElementById("set-drop-pct").value, 10),
    price_drop_top_hours: numOr(document.getElementById("set-drop-hours").value, 24),
    sniper_peak_mode: document.getElementById("set-sniper-peak").checked,
    blind_hunt_enabled: document.getElementById("set-blind").checked,
    blind_queries: document.getElementById("set-blind-queries").value.trim(),
    blind_max_price: numOr(document.getElementById("set-blind-max").value, 6000),
    blind_vision_limit: numOr(document.getElementById("set-blind-limit").value, 8),
    blind_interval_min: numOr(document.getElementById("set-blind-interval").value, 30),
    hunt_ai_web: document.getElementById("set-hunt-web").checked,
    blind_youla: document.getElementById("set-blind-youla").checked,
    blind_double_check: document.getElementById("set-blind-double").checked,
    search_mode: document.getElementById("set-search-mode").value,
    hunt_duration: document.getElementById("set-hunt-duration").value,
  };
  if (!payload.sources_enabled.length) {
    toast("Оставьте включённой хотя бы одну площадку", true);
    return;
  }
  try {
    const saved = await api("POST", "/api/settings", payload);
    commissionPct = Number(saved.commission_pct ?? 7.0);
    document.getElementById("m-cyrillic").checked = !!saved.expand_cyrillic_brands;
    toast("Настройки сохранены — оценки «жира» и маржи пересчитаны");
    await loadSettings();
    refreshOllama();
    loadFeed();
    refreshCounters();
  } catch (e) {
    toast(e.message, true);
  }
});

// ---------- v4.0: бан-лист, Telegram, снайпер ----------
async function loadBanList() {
  const box = document.getElementById("ban-list");
  if (!box) return;
  try {
    const r = await api("GET", "/api/blacklist");
    const list = r.sellers || [];
    if (!list.length) {
      box.innerHTML = `<div class="muted">Список пуст.</div>`;
      return;
    }
    box.innerHTML = list.map((e) => `
      <div class="ban-row">
        <span><b>${esc(e.seller || e.seller_id)}</b>${e.source ? ` <span class="src-badge src-${esc(e.source)}">${esc((SOURCE_META[e.source] || {}).label || e.source)}</span>` : ""}
          <span class="muted">${esc(e.added_at || "")}${e.reason ? " · " + esc(e.reason) : ""}</span></span>
        <button type="button" class="btn sm" data-unban="${esc(e.key)}">Разбанить</button>
      </div>`).join("");
    box.querySelectorAll("[data-unban]").forEach((b) => b.addEventListener("click", async () => {
      try {
        await api("DELETE", `/api/blacklist?key=${encodeURIComponent(b.dataset.unban)}`);
        toast("Продавец разбанен (его новые лоты снова появятся при скане)");
        loadBanList();
      } catch (e) {
        toast(e.message, true);
      }
    }));
  } catch (e) {
    box.innerHTML = `<div class="warn">${esc(e.message)}</div>`;
  }
}

document.getElementById("ban-add-btn").addEventListener("click", async () => {
  const name = document.getElementById("ban-name").value.trim();
  if (!name) {
    toast("Введите ник продавца", true);
    return;
  }
  try {
    const r = await api("POST", "/api/blacklist-seller", { seller: name, reason: "добавлен вручную" });
    document.getElementById("ban-name").value = "";
    toast(`🚫 «${name}» в бане · удалено лотов: ${r.removed_listings}`);
    loadBanList();
    refreshCounters();
  } catch (e) {
    toast(e.message, true);
  }
});

document.getElementById("tg-test-btn").addEventListener("click", async () => {
  try {
    await api("POST", "/api/telegram/test", {
      tg_token: document.getElementById("set-tg-token").value.trim(),
      tg_chat_id: document.getElementById("set-tg-chat").value.trim(),
      tg_min_profit: numOr(document.getElementById("set-tg-profit").value, 2000),
    });
    toast("📨 Тестовое сообщение отправлено — проверьте Telegram");
  } catch (e) {
    toast(e.message, true);
  }
});

async function loadGuestStatus() {
  const box = document.getElementById("guest-status");
  if (!box) return;
  try {
    const sc = await api("GET", "/api/scan/status");
    const g = sc.guest || {};
    if (g.main) {
      const m = g.main || {};
      box.innerHTML = `<span class="metric-pill" title="data/avito_profile + data/avito_cookies.json">🧑 Основной профиль (как в 4.1) · страниц: <b>${m.ok_pages || 0}</b> · капч: <b>${m.blocks || 0}</b></span>
        ${m.blocks ? `<span class="metric-pill" style="color:var(--yellow)">Была капча — нажмите «🔓 Капча / Куки» и пройдите её один раз</span>` : ""}`;
    } else {
      box.textContent = "";
    }
  } catch (_) {
    box.textContent = "";
  }
}

document.getElementById("sniper-run-btn").addEventListener("click", async (ev) => {
  const btn = ev.currentTarget;
  const st = document.getElementById("sniper-status");
  btn.disabled = true;
  st.textContent = "🎯 Стреляем…";
  try {
    const r = await api("POST", "/api/sniper/run");
    if (r.skipped) st.textContent = r.message || "Идёт другой скан";
    else if (r.error) st.textContent = `⚠️ ${r.error}`;
    else st.textContent = `Запросы: ${(r.queries || []).join(", ")} · найдено ${r.raw_found} · новых +${r.newly_added}${(r.warnings || []).length ? " · ⚠️ " + r.warnings.join(" ") : ""}`;
    refreshCounters();
  } catch (e) {
    st.textContent = `⚠️ ${e.message}`;
  } finally {
    btn.disabled = false;
  }
});

document.getElementById("test-proxies").addEventListener("click", async () => {
  const box = document.getElementById("proxy-result");
  box.innerHTML = `<span class="muted">Проверяем прокси…</span>`;
  try {
    const r = await api("POST", "/api/test-proxies");
    if (!r.results.length) {
      box.innerHTML = `<span class="warn">Список прокси пуст (сначала нажмите «Сохранить настройки»).</span>`;
      return;
    }
    box.innerHTML = r.results
      .map((x) => `<div class="${x.ok ? "ok" : "warn"}">${esc(x.proxy)} → ${x.ok ? "OK (HTTP 200)" : "Ошибка: " + esc(x.error || "HTTP " + x.status)}</div>`)
      .join("");
  } catch (e) {
    toast(e.message, true);
  }
});

// ---------- Статистика и маржа ----------
async function loadStats() {
  const box = document.getElementById("stats");
  try {
    const s = await api("GET", "/api/stats");
    const byStatus = s.by_status || {};
    const statusRows = Object.entries(byStatus)
      .map(([k, v]) => `<div class="srow"><span>${STATUS_LABEL[k] || k}</span><b>${v}</b></div>`)
      .join("");

    const brandRows = (s.top_brands || [])
      .map((b) => `<div class="srow"><span>${esc(b.brand)}</span><b>${b.count}</b></div>`)
      .join("");

    const srcRows = Object.entries(s.by_source || {})
      .map(([k, v]) => `<div class="srow"><span><span class="src-badge src-${esc(k)}">${(SOURCE_META[k] || {}).emoji || ""} ${esc((SOURCE_META[k] || {}).label || k)}</span></span><b>${v}${(s.fat_by_source || {})[k] ? ` <span style="color:var(--fat)">· 🔥 ${s.fat_by_source[k]}</span>` : ""}</b></div>`)
      .join("");
    const profitColor = (s.realized_profit || 0) >= 0 ? "var(--green)" : "var(--red)";
    const potColor = (s.potential_bought_profit || 0) >= 0 ? "var(--teal)" : "var(--red)";

    box.innerHTML = `
      <div class="stat-card"><div class="num">${s.total}</div><div class="lbl">Всего лотов в базе</div></div>
      <div class="stat-card"><div class="num" style="color:#60a5fa">👕 ${s.clothing ?? 0}</div><div class="lbl">Одежда</div></div>
      <div class="stat-card"><div class="num" style="color:var(--teal)">👟 ${s.footwear ?? 0}</div><div class="lbl">Обувь</div></div>
      <div class="stat-card"><div class="num" style="color:var(--fat)">🔥 ${s.fat_count ?? 0}</div><div class="lbl">Жирных сделок (≈ +${fmtPrice(s.fat_profit_sum ?? 0)})</div></div>
      <div class="stat-card"><div class="num">${s.price_drops ?? 0}</div><div class="lbl">Лотов со скидкой 📉</div></div>
      <div class="stat-card"><div class="num" style="color:var(--yellow)">⭐ ${s.favorite_count ?? 0}</div><div class="lbl">На выкуп (избранное)</div></div>
      <div class="stat-card"><div class="num">${fmtPrice(s.bought_sum)}</div><div class="lbl">Вложено в закуп</div></div>
      <div class="stat-card"><div class="num" style="color:${potColor}">${fmtPrice(s.potential_bought_profit ?? 0)}</div><div class="lbl">Ожид. прибыль со склада («Куплено»)</div></div>
      <div class="stat-card"><div class="num" style="color:${profitColor}">${fmtPrice(s.realized_profit)}</div><div class="lbl">Чистая прибыль («Продано»)</div></div>
      <div class="stat-card" style="grid-column:span 2">
        <div class="lbl">Лоты по площадкам</div>
        <div class="stat-bar">${srcRows || `<span class="muted">Нет данных</span>`}</div>
      </div>
      <div class="stat-card" style="grid-column:span 2">
        <div class="lbl">Статусы объявлений</div>
        <div class="stat-bar">${statusRows || `<span class="muted">Нет данных</span>`}</div>
      </div>
      <div class="stat-card" style="grid-column:span 2">
        <div class="lbl">Топ брендов в вашей базе</div>
        <div class="stat-bar">${brandRows || `<span class="muted">Нет данных</span>`}</div>
      </div>
    `;
  } catch (e) {
    box.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
  }
}

// ---------- Инициализация ----------
(function restoreSourcePills() {
  try {
    const saved = JSON.parse(localStorage.getItem("auto_avito_sources") || "null");
    const valid = Array.isArray(saved) ? saved.filter((x) => ALL_SOURCES.includes(x)) : [];
    if (valid.length) {
      document.querySelectorAll('#source-pills input[data-src]').forEach((cb) => { cb.checked = valid.includes(cb.dataset.src); });
    } else {
      localStorage.removeItem("auto_avito_sources");
    }
  } catch (_) {
    localStorage.removeItem("auto_avito_sources");
  }
  ensureSourcesSelected();
})();
// v5.7 🔀 Режим поиска объявлений: v2 «Классика» / v3 «Мульти-площадки» / v5 «Smart Hunter»
const SEARCH_MODES = {
  v2: { label: "🧭 v2 · Классика", short: "только Avito, запрос как есть — быстро и почти без капч" },
  v3: { label: "🛒 v3 · Мульти-площадки", short: "Avito + Юла + Мешок параллельно, латиница + кириллица" },
  v5: { label: "🎯 v5 · Smart Hunter", short: "все площадки, матрица запросов и дожим — максимум находок" },
};
function currentSearchMode() {
  const r = document.querySelector('input[name="search-mode"]:checked');
  return r && SEARCH_MODES[r.value] ? r.value : "v5";
}
function setSearchMode(mode, save) {
  const m = SEARCH_MODES[mode] ? mode : "v5";
  document.querySelectorAll('input[name="search-mode"]').forEach((r) => { r.checked = r.value === m; });
  const hint = document.getElementById("search-mode-hint");
  if (hint) hint.textContent = SEARCH_MODES[m].short;
  // v2 ищет только на Avito — Юла и Мешок в этом режиме приглушены
  document.querySelectorAll("#source-pills .src-pill").forEach((p) => {
    const inp = p.querySelector("input[data-src]");
    p.classList.toggle("mode-off", m === "v2" && inp && inp.dataset.src !== "avito");
  });
  const sel = document.getElementById("set-search-mode");
  if (sel) sel.value = m;
  if (save) {
    api("POST", "/api/settings", { search_mode: m })
      .then(() => toast(`Режим поиска: ${SEARCH_MODES[m].label}`))
      .catch((e) => toast(e.message, true));
  }
}
document.getElementById("set-search-mode").addEventListener("change", (e) => setSearchMode(e.target.value, false));

// v5.10 💛 Поддержать разработчика — карта ЮMoney
document.getElementById("nav-support").addEventListener("click", () => {
  switchTab("about");
  const el = document.getElementById("about-support");
  if (el) el.scrollIntoView({ behavior: "smooth", block: "start" });
});
document.getElementById("support-copy-btn").addEventListener("click", async () => {
  const num = (document.getElementById("support-card-num").textContent || "").replace(/\s+/g, "");
  try {
    await navigator.clipboard.writeText(num);
    toast("Номер карты ЮMoney скопирован — спасибо за поддержку! 💛");
  } catch (_) {
    // браузер запретил буфер обмена (не https / нет разрешения) — выделяем номер, чтобы скопировать Ctrl+C
    const r = document.createRange();
    r.selectNodeContents(document.getElementById("support-card-num"));
    const sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(r);
    toast("Номер выделен — нажмите Ctrl+C, чтобы скопировать");
  }
});

// v5.10 ⏱ Длительность охоты — сколько времени на скан, догрузку карточек и проверку ИИ «Слепой охоты»
const HUNT_DURATIONS = {
  normal: { label: "⚡ Обычная", short: "как раньше: скан ~3,5 мин, ИИ слепой охоты — до 4 мин" },
  long: { label: "⏱ Долгая", short: "скан до ~7 мин, вдвое больше страниц успевает догрузиться, ИИ слепой охоты — до 20 мин" },
  xlong: { label: "🕰 Очень долгая", short: "скан до ~11 мин, ИИ слепой охоты — до 45 мин" },
  max: { label: "🌙 Без спешки", short: "скан до ~14 мин, ИИ слепой охоты — до 2 ч: на ночь или для слабого ПК" },
};
function setHuntDuration(v, save) {
  const d = HUNT_DURATIONS[v] ? v : "long";
  for (const id of ["hunt-duration", "set-hunt-duration"]) {
    const el = document.getElementById(id);
    if (el) el.value = d;
  }
  const hint = document.getElementById("hunt-duration-hint");
  if (hint) hint.textContent = HUNT_DURATIONS[d].short;
  if (save) {
    api("POST", "/api/settings", { hunt_duration: d })
      .then(() => toast(`Длительность охоты: ${HUNT_DURATIONS[d].label}`))
      .catch((e) => toast(e.message, true));
  }
}
document.getElementById("hunt-duration").addEventListener("change", (e) => setHuntDuration(e.target.value, true));
document.getElementById("set-hunt-duration").addEventListener("change", (e) => setHuntDuration(e.target.value, false));
document.querySelectorAll('input[name="search-mode"]').forEach((r) => {
  r.addEventListener("change", () => { if (r.checked) setSearchMode(r.value, true); });
});

// v5.7 ℹ️ О программе: версия и ссылки берутся с сервера (репозиторий — ветка main, ZIP — рабочая ветка, v5.8)
async function loadAbout() {
  try {
    const a = await api("GET", "/api/about");
    document.getElementById("about-version").textContent = a.version || "";
    const set = (id, url) => { const el = document.getElementById(id); if (el && /^https:\/\//.test(url || "")) el.href = url; };
    set("about-tg", a.telegram_url);
    set("about-repo", a.repo_branch_url);
    set("about-zip", a.repo_zip_url);
    const sup = a.support || {};
    if (sup.card_display) document.getElementById("support-card-num").textContent = sup.card_display;
    const cat = a.catalog || {};
    const catEl = document.getElementById("about-catalog");
    if (catEl && cat.brands) catEl.textContent = `📚 Встроенная база вещей: ${cat.brands} брендов в справочнике (всего программа знает ${cat.brands_total || cat.brands}), ${cat.models} моделей и линеек с ценами б/у, ${cat.aliases} русских и народных написаний`;
    const ul = document.getElementById("about-modes");
    if (ul && (a.search_modes || []).length) {
      ul.innerHTML = a.search_modes.map((m) => `<li${m.id === a.search_mode ? ' class="pos"' : ""}>${esc(m.icon)} <b>${esc(m.label)}</b>${m.id === a.search_mode ? " · выбран" : ""} — ${esc(m.desc)}</li>`).join("");
    }
  } catch (e) {
    toast(e.message, true);
  }
}

initBrandsAutocomplete();
loadSizeOptions();
loadSettings();
loadFeed();
loadFeedBrands();
refreshCounters();
setInterval(() => { if (!document.hidden) refreshCounters(); }, 20000); // v5.4.1: свёрнутая вкладка не опрашивает сервер
document.addEventListener("visibilitychange", () => { if (!document.hidden) refreshCounters(); });

// v5.6 🔎 Пробить цену: бренд/вещь → розница и б/у из интернета + похожие лоты в базе
document.getElementById("lookup-toggle-btn").addEventListener("click", (e) => {
  const panel = document.getElementById("lookup-panel");
  const open = panel.classList.toggle("hidden") === false;
  e.currentTarget.setAttribute("aria-expanded", String(open));
  if (open) document.getElementById("lookup-q").focus();
});
function lookupHtml(r) {
  const web = r.web || {};
  const comps = r.comps || {};
  const rows = [];
  rows.push(`<b>${esc(r.brand || r.query)}</b>${r.what ? ` · ${esc(r.what)}` : ""}${r.brand ? "" : ` <span class="muted">(бренд не узнан — ищу по тексту запроса)</span>`}`);
  if (r.info) rows.push(`ℹ️ ${esc(r.info)}`);
  rows.push(web.retail ? `🏬 Розница: <b>~${fmtPrice(web.retail)}</b> (по ${web.retail_n} ценам)` : "🏬 Розница: в выдаче цен не нашлось");
  rows.push(web.resale ? `♻️ Б/у: <b>~${fmtPrice(web.resale)}</b> (по ${web.resale_n} ценам)` : "♻️ Б/у: в выдаче цен не нашлось");
  if (comps.n) rows.push(`🧩 В вашей базе: ${comps.n} похожих, медиана <b>${fmtPrice(comps.median)}</b>, самый дешёвый ${fmtPrice(comps.min)}`);
  if (r.resale) rows.push(`🎯 Ориентир перепродажи: <b>~${fmtPrice(r.resale)}</b> <span class="muted">(${esc(r.resale_source || "")})</span>`);
  const cat = r.catalog;
  if (cat) {
    const band = cat.band && cat.band[0] ? ` · б/у обычно <b>${fmtPrice(cat.band[0])}–${fmtPrice(cat.band[1])}</b>${cat.band_of && cat.band_of !== r.brand ? ` (${esc(cat.band_of)})` : ""}` : "";
    rows.push(`📚 Справочник: ${esc(cat.segment || "")}${band}`);
    if ((cat.models || []).length) rows.push(`<span class="muted">Модели: ${cat.models.map(esc).join(", ")}</span>`);
    if (cat.tells) rows.push(`🔍 Оригинал: ${esc(cat.tells)}`);
  }
  if (!r.internet) rows.push(`<span class="muted">🌐 Интернет не ответил (нет сети или поисковик временно ограничил запросы) — показаны данные базы</span>`);
  const src = (web.sources || []).slice(0, 6).map((s) => {
    let host = s.url;
    try { host = new URL(s.url).hostname.replace(/^www\./, ""); } catch (e) { /* как есть */ }
    return `<li>${s.kind === "б/у" ? "♻️" : "🏬"} <a href="${esc(safeUrl(s.url))}" target="_blank" rel="noopener noreferrer">${esc(host)}</a> — ${fmtPrice(s.price)} · ${esc(s.title)}</li>`;
  }).join("");
  const ex = (comps.examples || []).slice(0, 4).map((x) => `<li>🧩 <a href="${esc(safeUrl(x.url))}" target="_blank" rel="noopener">${esc(String(x.title || "").slice(0, 60))}</a> — ${fmtPrice(x.price)}</li>`).join("");
  return rows.join("<br>") + (src || ex ? `<ul>${src}${ex}</ul>` : "");
}
document.getElementById("lookup-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const q = document.getElementById("lookup-q").value.trim();
  const out = document.getElementById("lookup-result");
  if (!q) {
    out.textContent = "Введите бренд и вещь, например «Stone Island куртка»";
    return;
  }
  const btn = document.getElementById("lookup-btn");
  btn.disabled = true;
  out.textContent = "🔎 Ищу цены в интернете и в базе…";
  try {
    out.innerHTML = lookupHtml(await api("GET", `/api/hunt-ai/lookup?q=${encodeURIComponent(q)}`));
  } catch (err) {
    out.textContent = `Не получилось: ${err.message}`;
  } finally {
    btn.disabled = false;
  }
});
